#!/usr/bin/env python3
"""Camera and burst primitives for the mirror, plus a standalone capture recorder."""

import argparse
from dataclasses import asdict
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import threading
import time
import urllib.request
import uuid

from mirror_capture_dummy import handle_capture
from mirror_presence import Config, Person, PresenceGate
from mirror_queue import put_json

MODEL_URL = ('https://storage.googleapis.com/mediapipe-models/object_detector/'
             'efficientdet_lite0/float32/latest/efficientdet_lite0.tflite')
MODEL_SHA256 = '40338edf5ec70d43e318b0a716a84d4564cd1802759a7a07170c7e43796dbf58'
DEFAULT_MODEL = Path(__file__).with_name('models') / 'efficientdet_lite0.tflite'
FACE_MODEL = DEFAULT_MODEL.with_name('blaze_face_short_range.tflite')
FACE_URL = ('https://storage.googleapis.com/mediapipe-models/face_detector/'
            'blaze_face_short_range/float16/1/blaze_face_short_range.tflite')
FACE_SHA256 = 'b4578f35940bf5a1a655214a1cce5cab13eba73c1297cd78e1a04c2380b0152f'


class LatestFrame:
    """Drain a live camera continuously; inference always receives its newest frame."""
    def __init__(self, camera):
        self.camera = camera
        self.condition = threading.Condition()
        self.stopping = threading.Event()
        self.frame = None
        self.timestamp = None
        self.sequence = 0
        self.consumed = 0
        self.failed = False
        self.origin = time.monotonic()
        self.thread = threading.Thread(target=self._read, daemon=True)
        self.thread.start()

    def _read(self):
        try:
            while not self.stopping.is_set():
                ok, frame = self.camera.read()
                with self.condition:
                    if not ok:
                        self.failed = True
                        self.condition.notify_all()
                        return
                    self.frame = frame
                    self.timestamp = time.monotonic() - self.origin
                    self.sequence += 1
                    self.condition.notify_all()
        finally:
            with self.condition:
                self.failed = True
                self.condition.notify_all()
            self.camera.release()

    def read(self, timeout=3):
        with self.condition:
            available = self.condition.wait_for(
                lambda: self.failed or self.sequence > self.consumed, timeout=timeout)
            if not available or self.failed:
                raise RuntimeError('camera/feed stalled')
            self.consumed = self.sequence
            return self.timestamp, self.frame

    def close(self):
        self.stopping.set()
        self.thread.join(timeout=2)


def download_model(path, url=MODEL_URL, checksum=MODEL_SHA256):
    path.parent.mkdir(parents=True, exist_ok=True)
    staging = path.with_suffix('.download')
    try:
        with urllib.request.urlopen(url, timeout=60) as response:
            staging.write_bytes(response.read())
        if hashlib.sha256(staging.read_bytes()).hexdigest() != checksum:
            raise ValueError('model checksum changed; verify the new model before using it')
        os.replace(staging, path)
    finally:
        staging.unlink(missing_ok=True)


class PersonDetector:
    def __init__(self, model=DEFAULT_MODEL, confidence=0.4):
        import mediapipe as mp
        self.mp = mp
        options = mp.tasks.vision.ObjectDetectorOptions(
            base_options=mp.tasks.BaseOptions(model_asset_path=str(model)),
            running_mode=mp.tasks.vision.RunningMode.IMAGE,
            score_threshold=confidence,
            category_allowlist=['person'],
            max_results=10,
        )
        self.detector = mp.tasks.vision.ObjectDetector.create_from_options(options)

    def detect(self, frame):
        import cv2
        # Bound preprocessing cost; burst images retain original camera resolution.
        height, width = frame.shape[:2]
        scale = min(1.0, 640 / max(width, height))
        small = cv2.resize(frame, (round(width * scale), round(height * scale)))
        image = self.mp.Image(image_format=self.mp.ImageFormat.SRGB,
                              data=cv2.cvtColor(small, cv2.COLOR_BGR2RGB))
        result = self.detector.detect(image)
        height, width = small.shape[:2]
        people = []
        for detection in result.detections:
            box = detection.bounding_box
            x1, y1 = max(0, box.origin_x), max(0, box.origin_y)
            x2, y2 = min(width, box.origin_x + box.width), min(height, box.origin_y + box.height)
            if x2 > x1 and y2 > y1:
                people.append(Person(x1 / width, y1 / height, (x2 - x1) / width,
                                     (y2 - y1) / height, detection.categories[0].score))
        return people

    def close(self):
        self.detector.close()


class FaceDetector:
    """MediaPipe BlazeFace provides a focus region and pose cues, without identification."""
    def __init__(self):
        import mediapipe as mp
        self.mp = mp
        self.detector = mp.tasks.vision.FaceDetector.create_from_model_path(str(FACE_MODEL))

    def close(self):
        self.detector.close()

    def rectangles(self, frame):
        import cv2
        h, w = frame.shape[:2]
        image = self.mp.Image(image_format=self.mp.ImageFormat.SRGB,
                              data=cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
        boxes = []
        for face in self.detector.detect(image).detections:
            b = face.bounding_box
            x, y = max(0, b.origin_x), max(0, b.origin_y)
            width, height = min(w, b.origin_x + b.width) - x, min(h, b.origin_y + b.height) - y
            if min(width, height) < 4:
                continue
            left, right, nose = face.keypoints[:3]
            span = abs(left.x - right.x)
            centered = abs(nose.x - (left.x + right.x) / 2) <= .28 * span
            level = abs(left.y - right.y) * h <= .35 * span * w
            boxes.append(dict(x=x/w, y=y/h, w=width/w, h=height/h, frontal=centered and level))
        return boxes


class MultipleFaces(ValueError):
    pass


def score_sample(frame, person, timestamp, *, tracker=None):
    import cv2
    height, width = frame.shape[:2]
    x1, y1 = max(0, int(person.x * width)), max(0, int(person.y * height))
    x2, y2 = min(width, int((person.x + person.w) * width)), min(height, int((person.y + person.h) * height))
    crop = frame[y1:y2, x1:x2]
    focus = crop
    metadata = {}
    if tracker is not None:
        # Live searches use only the selected person's region of the camera frame.
        frame = crop
        height, width = frame.shape[:2]
        scale = min(1.0, 640 / max(height, width))
        boxes = tracker.rectangles(cv2.resize(frame, (round(width * scale), round(height * scale))))
        if len(boxes) > 1:
            raise MultipleFaces('multiple faces in the selected region')
        metadata['frontal'] = bool(boxes and boxes[0].get('frontal', True))
        metadata['face'] = bool(boxes)
        if boxes:
            box = boxes[0]
            focus = crop[int(box['y'] * height):int((box['y'] + box['h']) * height),
                         int(box['x'] * width):int((box['x'] + box['w']) * width)]
    gray = cv2.cvtColor(focus, cv2.COLOR_BGR2GRAY)
    sharpness = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    return frame, {
        'timestamp': timestamp, 'capturedAt': datetime.now(timezone.utc).isoformat(),
        'person': asdict(person), 'width': width, 'height': height,
        'sharpness': sharpness, **metadata,
    }


def jpeg(frame):
    import cv2
    ok, image = cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, 95])
    if not ok:
        raise OSError('could not encode camera frame')
    return image.tobytes()


def encode_sample(frame, person, timestamp, *, tracker=None):
    pixels, metadata = score_sample(frame, person, timestamp, tracker=tracker)
    return jpeg(pixels), metadata


def sample_rank(item):
    return bool(item.get('frontal')), bool(item.get('face')), item['sharpness']


def save_burst(root, samples, config, capture_context=None, status='complete', reason=None):
    """Publish a complete directory atomically. Incomplete bursts never reach handoff."""
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    capture_id = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ-') + uuid.uuid4().hex[:12]
    staging, final = root / ('.partial-' + capture_id), root / capture_id
    staging.mkdir(mode=0o700)
    try:
        frames = []
        for index, (image, metadata) in enumerate(samples):
            name = f'frame-{index + 1:02d}.jpg'
            with (staging / name).open('xb') as stream:
                stream.write(image)
                stream.flush()
                os.fsync(stream.fileno())
            frames.append({**metadata, 'file': name, 'sha256': hashlib.sha256(image).hexdigest()})
        if not frames or (status == 'complete' and len(frames) != config.shots):
            raise ValueError('refusing to publish an incomplete burst')
        best = max(frames, key=sample_rank)
        put_json(staging / 'manifest.json', {
            'schemaVersion': 1, 'captureId': capture_id,
            'status': status, 'reason': reason,
            'createdAt': datetime.now(timezone.utc).isoformat(),
            'detector': 'mediapipe-efficientdet-lite0',
            'settings': asdict(config), 'frames': frames, 'bestImage': best['file'],
            'timestampBasis': 'seconds since source start',
            'captureContext': capture_context or {},
        })
        os.replace(staging, final)
        return final / 'manifest.json'
    finally:
        if staging.exists():
            shutil.rmtree(staging)


def dispatch_pending(root, handler=handle_capture, notify=None):
    """At-least-once dispatch. Consumers must deduplicate by captureId."""
    for manifest in sorted(Path(root).glob('*/manifest.json')):
        if manifest.parent.name.startswith('.') or (manifest.parent / 'handoff.json').exists():
            continue
        try:
            data = json.loads(manifest.read_text('utf-8'))
            if data.get('status', 'complete') != 'complete':
                continue
            receipt = handler(manifest)
            put_json(manifest.parent / 'handoff.json', {
                'captureId': manifest.parent.name, 'status': 'delivered', 'receipt': receipt,
            })
            (notify or emit)('capture_ready', manifest=str(manifest.resolve()), receipt=receipt)
        except Exception as exc:
            (notify or emit)('handoff_pending', manifest=str(manifest.resolve()), error=str(exc))


def emit(event, **data):
    print(json.dumps({'event': event, **data}), flush=True)


class EventLog:
    def __init__(self, path):
        self.path = path

    def __call__(self, event, **data):
        payload = {'event': event, 'at': datetime.now(timezone.utc).isoformat(), **data}
        with self.path.open('a', encoding='utf-8') as stream:
            stream.write(json.dumps(payload) + '\n')
        print(json.dumps(payload), flush=True)


def write_presence(root, gate=None, people=(), source_time=None, capture_id=None):
    """Latest live state, separate from saved data. A stale heartbeat must hide text."""
    absent = 0.0
    if gate and gate.absent_since is not None and source_time is not None:
        absent = max(0, source_time - gate.absent_since)
    put_json(Path(root) / 'presence.json', {
        'schemaVersion': 1, 'ts': time.time(), 'phase': gate.phase if gate else 'offline',
        'occupied': bool(gate and gate.phase == 'latched'),
        'captureId': capture_id, 'absenceSeconds': absent,
        'personCount': len(people),
    }, durable=False)


def preview(frame, people, decision, gate):
    import cv2
    display = frame.copy()
    height, width = display.shape[:2]
    x1, y1, x2, y2 = gate.config.roi
    cv2.rectangle(display, (int(x1 * width), int(y1 * height)),
                  (int(x2 * width), int(y2 * height)), (160, 160, 160), 2)
    for person in people:
        cv2.rectangle(display, (int(person.x * width), int(person.y * height)),
                      (int((person.x + person.w) * width), int((person.y + person.h) * height)),
                      (0, 220, 0), 2)
    text = f'{decision.phase} | {gate.dwell_elapsed:.1f}s | {gate.count}/{gate.config.shots} | Q quits'
    cv2.putText(display, text, (15, 35), cv2.FONT_HERSHEY_SIMPLEX, .65, (0, 255, 255), 2)
    cv2.putText(display, decision.reason, (15, 65), cv2.FONT_HERSHEY_SIMPLEX, .6, (0, 255, 255), 2)
    cv2.imshow('Mirror presence', display)
    return cv2.waitKey(1) & 0xff not in (ord('q'), 27)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', default='0', help='camera number, video file, or stream URL')
    parser.add_argument('--output', type=Path, default=Path('captures'))
    parser.add_argument('--model', type=Path, default=DEFAULT_MODEL)
    parser.add_argument('--download-model', action='store_true', help='download verified model and exit')
    parser.add_argument('--preview', action='store_true', help='show local camera + gate status; Q quits')
    parser.add_argument('--confidence', type=float, default=.4)
    parser.add_argument('--exit-confidence', type=float, default=.25,
                        help='weaker detections still count as present after capture')
    parser.add_argument('--fps', type=float, default=10, help='maximum detection frequency')
    parser.add_argument('--dwell', type=float, default=2)
    parser.add_argument('--dropout', type=float, default=.6)
    parser.add_argument('--leave', type=float, default=2.5)
    parser.add_argument('--shots', type=int, default=5)
    parser.add_argument('--interval', type=float, default=.35)
    parser.add_argument('--burst-timeout', type=float, default=5)
    parser.add_argument('--min-area', type=float, default=.08)
    parser.add_argument('--center-shift', type=float, default=.12)
    parser.add_argument('--roi', type=float, nargs=4, default=(.1, .05, .9, .95),
                        metavar=('X1', 'Y1', 'X2', 'Y2'))
    args = parser.parse_args(argv)
    try:
        config = Config(dwell=args.dwell, dropout=args.dropout, leave=args.leave,
                        shots=args.shots, interval=args.interval, burst_timeout=args.burst_timeout,
                        min_area=args.min_area, center_shift=args.center_shift, roi=tuple(args.roi),
                        enter_confidence=args.confidence, exit_confidence=args.exit_confidence)
        if not 0 < args.confidence <= 1 or not 1 <= args.fps <= 60:
            raise ValueError('confidence must be (0,1] and fps must be 1–60')
        if 1 / args.fps > config.dropout:
            raise ValueError('dropout tolerance must be at least one detection interval (1/fps)')
        if args.download_model:
            download_model(args.model)
            download_model(FACE_MODEL, FACE_URL, FACE_SHA256)
            emit('model_ready', path=str(args.model), face=str(FACE_MODEL))
            return 0
        if not args.model.is_file():
            raise ValueError('model missing; run `uv run python mirror_capture.py --download-model`')
        return run(args, config)
    except (OSError, ValueError, RuntimeError) as exc:
        print(f'Capture failed: {exc}', file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 0


def observations(source, model, config, fps, stop, *, realtime=False):
    """Yield relative recorder times, or monotonic frame times for the live mirror."""
    import cv2
    if isinstance(source, str) and source.isdecimal():
        source = int(source)
    is_file = isinstance(source, str) and Path(source).is_file()
    detector = PersonDetector(model, config.exit_confidence)
    camera = reader = None
    try:
        if isinstance(source, (str, int)):
            camera = cv2.VideoCapture(source)
            if not camera.isOpened():
                raise RuntimeError('cannot open camera/feed; check source and macOS camera permission')
            source_fps = camera.get(cv2.CAP_PROP_FPS)
            if is_file and not 0 < source_fps <= 1000:
                raise RuntimeError('video has no usable FPS; convert it to constant frame rate first')
            if not is_file:
                reader = LatestFrame(camera)
        else:
            # A WebRTC source already drains incoming video on its own event loop.
            reader = source
        frame_index, next_detect = 0, None
        period = 1 / fps
        # A nominal 30 Hz camera can alternate between 33 and 34 ms.
        # Keep the target cadence through these small variations.
        jitter = min(.002, period * .05) if reader and realtime else 0
        origin = time.monotonic()
        while not stop.is_set():
            if is_file:
                ok, frame = camera.read()
                if not ok:
                    return
                now = frame_index / source_fps
                frame_index += 1
                if realtime and stop.wait(max(0, origin + now - time.monotonic())):
                    return
            else:
                now, frame = reader.read()
            if next_detect is not None and now + jitter + 1e-9 < next_detect:
                continue
            # Reset the cadence after a delay to avoid a catch-up burst.
            next_detect = (now if next_detect is None else max(now - jitter, next_detect)) + period
            # Timestamp the frame before inference. Include the cost of both
            # detectors, frame ranking and encoding in the live measurement.
            stamp = now + (origin if is_file else reader.origin) if realtime else now
            people = detector.detect(frame)
            if realtime and reader and time.monotonic() - stamp > config.dropout:
                # The inference took longer than a continuous observation
                # allows. The live reader has kept draining in the meantime.
                continue
            yield stamp, frame, people
    finally:
        if reader:
            reader.close()
        elif camera is not None:
            camera.release()
        detector.close()


def run(args, config):
    import cv2
    args.output.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (args.output / '.worker.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError('a capture worker already owns this output directory') from None
        log = EventLog(args.output / 'events.jsonl')
        write_presence(args.output)
        dispatch_pending(args.output, notify=log)
        is_file = not args.source.isdecimal() and Path(args.source).is_file()
        samples, capture_id = [], None
        gate = PresenceGate(config)
        frames = observations(args.source, args.model, config, args.fps, threading.Event())
        try:
            log('ready', output=str(args.output.resolve()), settings=asdict(config))
            last_dispatch = time.monotonic()
            last_state = None
            for now, frame, people in frames:
                decision = gate.update(now, people)
                state = (decision.phase, decision.reason)
                if state != last_state:
                    log('presence', phase=decision.phase, reason=decision.reason)
                    last_state = state
                if decision.clear and samples:
                    path = save_burst(args.output, samples, config, status='aborted', reason=decision.reason)
                    log('burst_aborted', manifest=str(path.resolve()), reason=decision.reason)
                    samples.clear()
                if decision.capture:
                    samples.append(encode_sample(frame, decision.person, now))
                    log('shot', index=len(samples), total=config.shots)
                if decision.complete:
                    manifest = save_burst(args.output, samples, config, {
                        'confidenceThreshold': args.confidence, 'maxDetectionFps': args.fps,
                        'sourceKind': 'file' if is_file else 'live',
                    })
                    samples.clear()
                    capture_id = manifest.parent.name
                    log('burst_saved', manifest=str(manifest.resolve()))
                    dispatch_pending(args.output, notify=log)
                if decision.departed:
                    log('departed', captureId=capture_id, action='clear_display_keep_data')
                    capture_id = None
                write_presence(args.output, gate, people, now, capture_id)
                if time.monotonic() - last_dispatch >= 5:
                    dispatch_pending(args.output, notify=log)
                    last_dispatch = time.monotonic()
                if args.preview and not preview(frame, people, decision, gate):
                    break
            else:
                log('end_of_video')
        finally:
            write_presence(args.output)
            frames.close()
            if samples:
                path = save_burst(args.output, samples, config, status='aborted', reason='source stopped')
                log('burst_aborted', manifest=str(path.resolve()), reason='source stopped')
            samples.clear()
            if args.preview:
                cv2.destroyAllWindows()
    return 0


if __name__ == '__main__':
    sys.exit(main())
