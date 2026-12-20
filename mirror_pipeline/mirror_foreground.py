"""Wireless visitor tracking by face geometry, with no identity comparison."""

from collections import deque
from contextlib import closing
from dataclasses import dataclass, field, replace
import math
import threading
import time

from mirror_capture import PersonDetector, jpeg
from mirror_presence import Person, PresenceGate


@dataclass
class PhotoRetry:
    """A pending retry tracks departures immediately but only accepts later frames."""

    ready_at: float | None = None
    reset: threading.Event = field(default_factory=threading.Event)

    def schedule(self, now):
        self.ready_at = now + 3.0

    def clear(self):
        self.ready_at = None

    def is_set(self):
        return self.ready_at is not None

    def ready(self, now):
        deadline = self.ready_at
        return deadline is not None and now >= deadline

    def remaining(self, now):
        deadline = self.ready_at
        return max(0, deadline - now) if deadline is not None else 0


@dataclass(frozen=True)
class Face(Person):
    frontal: bool = True

    @property
    def prominence(self):
        x, y = self.center
        return math.sqrt(self.w*self.h) * (1 - .85*math.hypot(x-.5, y-.45)) * (1 if self.frontal else .7)

    def tracks(self, other):
        # The same foreground box may move and change size between frames.
        size = min(self.w*self.h, other.w*other.h)
        if max(self.w*self.h, other.w*other.h) > 5*size:
            return False
        return all(abs(a-b) <= .78*max(u,v) for a,b,u,v in
                   zip(self.center, other.center, (self.w,self.h), (other.w,other.h)))


def primary(faces, shape, *, live=False):
    h,w = shape[:2]
    candidates = sorted((p for p in faces if .14 <= p.center[0] <= .86
                         and .10 <= p.center[1] <= .90
                         and min(p.w*w,p.h*h) >= max(72, .15*min(w,h))),
                        key=lambda p:p.prominence, reverse=True)
    if not candidates:
        return None, 'position'
    if len(candidates)>1 and candidates[0].prominence < 1.22*candidates[1].prominence:
        return None, 'multiple'
    winner = candidates[0]
    if live and min(winner.w*w,winner.h*h) < 120:
        return None, 'low_resolution'
    return (winner, 'steady') if winner.frontal else (None, 'face_camera')


def isolated_crop(frame, target, faces):
    """Include chin and forehead where possible. Never include another detected face."""
    import cv2
    h,w = frame.shape[:2]
    p = target
    for margin in (.32,.17,.06,0):
        left, top = max(0,p.x-p.w*margin), max(0,p.y-p.h*1.4*margin)
        right, bottom = min(1,p.x+p.w*(1+margin)), min(1,p.y+p.h*(1+.8*margin))
        if any(b is not p and b.x < right and b.x+b.w > left and b.y < bottom and b.y+b.h > top
               for b in faces):
            continue
        focus = frame[int(p.y*h):int((p.y+p.h)*h),int(p.x*w):int((p.x+p.w)*w)]
        gray = cv2.cvtColor(cv2.resize(focus,(128,128)), cv2.COLOR_BGR2GRAY)
        quality = cv2.Laplacian(gray,cv2.CV_64F).var()
        if quality < 10 or gray.std() < 7:
            return None
        return quality, frame[math.ceil(top*h):int(bottom*h),math.ceil(left*w):int(right*w)].copy()
    return None


def faces_in_frame(tracker, frame):
    import cv2
    h,w = frame.shape[:2]
    scale = min(1,640/max(h,w))
    small = cv2.resize(frame,(round(w*scale),round(h*scale)))
    boxes = tracker.rectangles(small)
    if boxes or h == w:
        return [Face(**box) for box in boxes]
    # A tall portrait frame is letterboxed by BlazeFace. Try the middle square
    # at full detector resolution before declaring that a face disappeared.
    h,w = small.shape[:2]
    side = min(h,w)
    left,top = (w-side)//2,(h-side)//2
    boxes = tracker.rectangles(small[top:top+side,left:left+side])
    return [Face((left+b['x']*side)/w,(top+b['y']*side)/h,b['w']*side/w,b['h']*side/h,
                 frontal=b.get('frontal',True)) for b in boxes]


def camera_crop(tracker, frame, expected):
    """Reject a delayed camera still if the person moved or another face took over."""
    if frame is None or frame.shape[0]*frame.shape[1] > 4_000_000:
        return None
    faces = faces_in_frame(tracker,frame)
    current, _ = primary(faces,frame.shape,live=True)
    if not current or not expected.tracks(current):
        return None
    crop = isolated_crop(frame,current,faces)
    if crop is None or crop[0] < 24:
        return None
    return crop[1]


def associated_body(face, people):
    """Assign the selected face to the closest plausible upper body."""
    x, y = face.center
    candidates = [p for p in people if p.confidence >= .32 and p.w >= face.w*.82
                  and p.h >= face.h*1.2 and p.x <= x <= p.x+p.w
                  and p.y-.14*p.h <= y <= p.y+.55*p.h]
    return min(candidates, key=lambda p: math.hypot(x-p.center[0],y-p.y-.23*p.h),
               default=None)


def follow_body(previous, people):
    """Follow a moving torso by overlap. A separate bystander cannot take over."""
    def overlap(p):
        dx = min(p.x+p.w,previous.x+previous.w) - max(p.x,previous.x)
        dy = min(p.y+p.h,previous.y+previous.h) - max(p.y,previous.y)
        common = max(dx,0)*max(dy,0)
        return common/(p.w*p.h+previous.w*previous.h-common)
    best = max(people, key=overlap, default=None)
    return best if best and overlap(best) >= .24 else None


def follow_foreground(args, stop, update, tracker):
    with closing(PersonDetector(args.detector, args.capture.exit_confidence)) as bodies:
        _track(args, stop, update, tracker, bodies)


def _track(args, stop, update, tracker, bodies):
    config = replace(args.capture, min_area=.006, center_shift=.10, scale_ratio=1.7)
    gate = PresenceGate(config, rolling=True)
    samples = deque(maxlen=config.shots)
    reader = args.source
    monitor = getattr(args,'monitor',None)
    active = body = missing = vacant = last = None
    timeout = args.clear_after or config.leave
    next_detect = 0
    next_body = 0
    retry = getattr(args, 'retry', None)
    snapshot = getattr(args, 'snapshot', None)
    while not stop.is_set():
        offset,frame = reader.read()
        if retry and retry.reset.is_set():
            retry.reset.clear()
            retry.clear()
            gate.reset()
            samples.clear()
            active = body = missing = vacant = last = None
            next_body = next_detect = 0
            update('cleared')
            continue
        now = reader.origin+offset
        if now+.002 < next_detect:
            continue
        next_detect = now+1/args.fps
        faces = faces_in_frame(tracker,frame)
        if stop.is_set() or time.monotonic()-now > config.dropout:
            continue
        if active is not None:
            # A returning face on the deadline must start a new visit. A
            # stalled feed, in contrast, cannot prove continuous absence.
            # WebRTC can deliver a static, empty scene at 1 fps. Allow a
            # little jitter but never count a paused link or a long gap.
            if now-last > 1.5 or getattr(reader, 'paused', False):
                missing = vacant = None
                samples.clear()
                gate.reset()
                update('uncertain')
                if getattr(reader, 'paused', False):
                    continue
            # An arrival can interrupt the failure notice only after the prior
            # face and torso have both gone. A head turn still keeps the visit.
            # A competing foreground face throughout a retry is not an empty room.
            gap = missing if getattr(reader, 'failed_visit', False) else (
                vacant if retry is not None and retry.is_set() else None)
            fresh_arrival = (gap is not None and now-gap >= .6
                             and primary(faces, frame.shape)[0] is not None)
            if fresh_arrival or (missing is not None and now-missing + 1e-9 >= timeout):
                gate.reset()
                samples.clear()
                active = body = missing = vacant = last = None
                update('cleared' if args.clear_after else 'departed')
                if retry is not None:
                    retry.clear()
                if monitor:
                    monitor(None, 0, len(faces))
                continue
            # Keep following the person's body even while the face is turned
            # away or cropped. A competing face is never a handoff signal.
            matching = [f for f in faces if active.tracks(f)]
            face = min(matching, key=lambda f:math.dist(f.center, active.center), default=None)
            if now >= next_body:
                people = bodies.detect(frame)
                next_body = now + .10
                tracked = follow_body(body, people) if body else None
                if not tracked and face:
                    # A step can move the torso outside the old box. Only a
                    # matching face may anchor a replacement.
                    tracked = associated_body(face, people)
                if tracked:
                    body = tracked
                body_seen = tracked is not None
            if face and (not body_seen or associated_body(face,[body]) is not None):
                active = face
            if body_seen or face:
                missing = vacant = None
                update('present')
            else:
                if primary(faces, frame.shape)[0] is not None:
                    vacant = None
                elif vacant is None:
                    vacant = now
                if missing is None:
                    missing = now
                if now-missing < .55:
                    update('present')
                else:
                    update('absent' if args.clear_after else 'hidden')
            if monitor:
                tracking = 'face' if face else 'body' if body_seen else 'away'
                monitor(None, now-missing if missing is not None else 0, len(faces), tracking)
            last = now
            if retry is None or not retry.ready(now):
                continue
        if getattr(reader, 'paused', False):
            samples.clear()
            gate.reset()
            update('position')
            continue
        target,phase = primary(faces,frame.shape,live=getattr(args,'live',False) and not snapshot)
        # During a retry, the leading face must be this frame's match for the
        # tracked subject. A bystander or a missed match resets only the dwell.
        if active is not None and target is not active:
            gate.reset()
            samples.clear()
            continue
        if monitor and active is None:
            monitor(None, 0, len(faces))
        if target is None:
            if (phase != 'multiple' and gate.last_seen is not None and
                    now - gate.last_seen <= .14 and samples):
                # Do not append a bad frame or lose a good burst over a blink.
                update('steady')
                continue
            samples.clear()
            gate.reset()
            update(phase)
            continue
        decision = gate.update(now,[target])
        if decision.clear:
            samples.clear()
        if decision.capture:
            sample = isolated_crop(frame,target,faces)
            if sample is None:
                samples.clear()
                gate.reset()
                update('face_camera')
                continue
            samples.append(sample)
            del sample
        if not decision.complete:
            update('steady')
            continue
        if snapshot:
            update('capturing')
            native = camera_crop(tracker, snapshot(), target)
            if native is None or time.monotonic()-now > 1.4:
                del native
                samples.clear()
                gate.reset()
                update('low_resolution')
                continue
            image = jpeg(native)
            print(f'Camera crop {native.shape[1]} × {native.shape[0]}', flush=True)
            del native
        else:
            image = jpeg(max(samples,key=lambda item:item[0])[1])
        samples.clear()
        phase = 'retake' if active is not None else 'selected'
        if phase == 'selected':
            body = associated_body(target, bodies.detect(frame))
            body_seen = body is not None
            next_body = now + .10
        active, last = target, now
        update(phase,[image],round(gate.dwell_elapsed*1000),now-gate.dwell_elapsed)
        if phase == 'retake':
            retry.clear()
        gate.reset()
        del image
