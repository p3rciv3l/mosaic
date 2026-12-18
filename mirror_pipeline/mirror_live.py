"""Local frame selection on one continuously drained camera."""

from collections import deque
from contextlib import closing
from dataclasses import replace
import json
import re
import time

from mirror_capture import FaceDetector, MultipleFaces, jpeg, observations, sample_rank, score_sample
from mirror_presence import PresenceGate
from mirror_queue import sha256_image


def current_capture(path):
    """Bind to a stable, current capture from an already running recorder."""
    try:
        info = json.loads(path.read_text('utf-8'))
        if (info['occupied'] is True and -1 <= time.time() - float(info['ts']) <= 3 and
                info.get('personCount') == 1 and re.fullmatch(r'[\w-]+', info['captureId'])):
            return info['captureId']
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        pass
    return None


def select_burst(manifest, count):
    """Validate the completed burst and return only the highest-ranked distinct images."""
    folder = manifest.parent
    if manifest.is_symlink() or folder.is_symlink():
        raise ValueError('unexpected capture path')
    data = json.loads(manifest.read_text('utf-8'))
    if (data['status'] != 'complete' or data['captureId'] != folder.name or
            len(data['frames']) != data['settings']['shots']):
        raise ValueError('incomplete or mismatched burst')
    photos, seen = [], set()
    for entry in sorted(data['frames'], key=sample_rank, reverse=True):
        if not re.fullmatch(r'frame-\d{2}\.jpg', entry['file']):
            raise ValueError('unexpected burst filename')
        image = folder / entry['file']
        digest = sha256_image(image)
        if digest != entry['sha256']:
            raise ValueError('capture changed during handoff')
        if digest not in seen:
            seen.add(digest)
            photos.append(image)
        if len(photos) == count:
            break
    if not photos or photos[0].name != data['bestImage']:
        raise ValueError('no valid best image')
    return photos


def best_frames(samples, count):
    """Encode only the winners, never the entire sliding window."""
    chosen = []
    for pixels, meta in sorted(samples, key=lambda item: sample_rank(item[1]), reverse=True):
        if not meta['face']:
            break
        image = jpeg(pixels)
        if image not in chosen:
            chosen.append(image)
        if len(chosen) == count:
            break
    return chosen


def _compatible_boxes(previous, current):
    """Reject abrupt jumps while tolerating movement. Geometry cannot verify identity."""
    dx = min(previous.x + previous.w, current.x + current.w) - max(previous.x, current.x)
    dy = min(previous.y + previous.h, current.y + current.h) - max(previous.y, current.y)
    small, large = sorted((previous.w * previous.h, current.w * current.h))
    return large <= 4 * small and max(0, dx) * max(0, dy) >= .25 * small


def follow(args, stop, update):
    """Keep detectors warm across visits. Require a fresh dwell after each clear."""
    if getattr(args, 'foreground', False):
        from mirror_foreground import follow_foreground
        with closing(args.source), closing(FaceDetector()) as tracker:
            return follow_foreground(args, stop, update, tracker)
    config = args.capture
    clear_after = getattr(args, 'clear_after', None)
    if clear_after is not None:
        # Use the gate's continuous absence clock without changing recorder rearming.
        config = replace(config, leave=clear_after)
    gate = PresenceGate(config, rolling=True)
    interruption = None
    monitor = getattr(args, 'monitor', None)
    previous = None
    samples = deque(maxlen=config.shots)
    feed = observations(args.source, args.detector, config, args.fps, stop, realtime=True)
    with closing(feed), closing(FaceDetector()) as tracker:
        for now, frame, people in feed:
            if stop.is_set():
                return
            visible = [p for p in people if gate.occupied([p])]
            if gate.phase == 'latched':
                # A return at the deadline resets absent_since inside update().
                gap = now - gate.absent_since if gate.absent_since is not None else 0
                delta = now - gate.last_update
                stalled = delta > max(.6, config.dropout)
                decision = gate.update(now, people)
                if clear_after is not None:
                    # A slightly late returning frame must not revive the old visit.
                    # Count empty frames only while the gate still sees a continuous gap.
                    overdue = gap + 1e-9 >= clear_after
                    if decision.departed or (overdue and not stalled and (visible or delta <= config.dropout)):
                        gate.reset()
                        previous = None
                        interruption = None
                        update('cleared')
                    elif interruption:
                        update('wait_clear')
                    elif (stalled or len(visible) > 1 or
                          (visible and not _compatible_boxes(previous, visible[0]))):
                        # Keep the gate latched until the space clears, so we
                        # can't reuse this visit or submit a new selection early.
                        interruption = 'stall' if stalled else 'multiple' if len(visible) > 1 else 'jump'
                        update('interrupted')
                    elif not visible:
                        update('absent')
                    else:
                        previous = visible[0]
                        update('present')
                    if monitor:
                        empty = 0. if gate.absent_since is None else now - gate.absent_since
                        monitor(interruption, empty, len(visible))
                elif decision.departed:
                    update('departed')
                elif stalled or len(visible) > 1 or (visible and gap > .6):
                    # A new arrival inside the departure grace period must not
                    # inherit an earlier selection. Wait for the space to clear.
                    update('interrupted')
                else:
                    update('present' if visible else 'hidden')
                continue
            if len(visible) > 1:
                samples.clear()
                gate.reset()
                update('multiple')
                continue
            decision = gate.update(now, people)
            if decision.clear:
                samples.clear()
            if decision.person is None:
                update('position')
                continue
            if decision.capture:
                try:
                    sample = score_sample(frame, decision.person, now, tracker=tracker)
                except MultipleFaces:
                    samples.clear()
                    gate.reset()
                    update('multiple')
                    continue
                samples.append(sample)
                del sample
            if not decision.complete:
                update('steady' if samples and samples[-1][1]['face'] else 'face_camera')
                continue
            images = best_frames(samples, args.upload_count)
            samples.clear()
            if not images:
                gate.reset()
                update('face_camera')
                continue
            # A rolling gate resets on every interruption. Its elapsed dwell
            # covers exactly the uninterrupted window that won selection.
            previous = decision.person
            update('selected', images, round(gate.dwell_elapsed * 1000), now - gate.dwell_elapsed)
            del images
