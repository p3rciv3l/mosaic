"""Wireless visitor tracking by face geometry, with no identity comparison."""

from collections import deque
from dataclasses import dataclass, replace
import math
import time

from mirror_capture import jpeg
from mirror_presence import Person, PresenceGate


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
        if max(self.w*self.h, other.w*other.h) > 3*size:
            return False
        return all(abs(a-b) <= .62*max(u,v) for a,b,u,v in
                   zip(self.center, other.center, (self.w,self.h), (other.w,other.h)))


def primary(faces, shape):
    h,w = shape[:2]
    candidates = sorted((p for p in faces if .14 <= p.center[0] <= .86
                         and .10 <= p.center[1] <= .90
                         and min(p.w*w,p.h*h) >= max(72, .15*min(w,h))),
                        key=lambda p:p.prominence, reverse=True)
    if not candidates:
        return None, 'position'
    if len(candidates)>1 and candidates[0].prominence < 1.22*candidates[1].prominence:
        return None, 'multiple'
    return (candidates[0], 'steady') if candidates[0].frontal else (None, 'face_camera')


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
    return [Face(**box) for box in tracker.rectangles(small)]


def follow_foreground(args, stop, update, tracker):
    config = replace(args.capture, min_area=.006, center_shift=.06, scale_ratio=1.5)
    gate = PresenceGate(config, rolling=True)
    samples = deque(maxlen=config.shots)
    reader = args.source
    monitor = getattr(args,'monitor',None)
    active = missing = replacement = replacing_since = last = None
    timeout = args.clear_after or config.leave
    next_detect = 0
    while not stop.is_set():
        offset,frame = reader.read()
        now = reader.origin+offset
        if now+.002 < next_detect:
            continue
        next_detect = now+1/args.fps
        faces = faces_in_frame(tracker,frame)
        if stop.is_set() or time.monotonic()-now > config.dropout:
            continue
        target,phase = primary(faces,frame.shape)
        if active is not None:
            matching = [f for f in faces if active.tracks(f)]
            if matching:
                active = min(matching,key=lambda f:math.dist(f.center,active.center))
                missing = replacement = replacing_since = None
                update('present')
            else:
                # A background face does not keep a departed visitor latched.
                # Require sustained evidence before switching to a different box.
                if missing is None or now-last > .6:
                    missing = now
                    replacement = None
                if target is None:
                    replacement = replacing_since = None
                else:
                    if replacement is None or not replacement.tracks(target):
                        replacing_since = now
                    replacement = target
                elapsed = now-missing
                if elapsed >= timeout or (replacement and now-replacing_since >= 1.2):
                    gate.reset()
                    active = missing = replacement = replacing_since = None
                    update('cleared' if args.clear_after else 'departed')
                elif replacement and elapsed >= .35:
                    update('hidden')
                else:
                    update('absent' if args.clear_after else 'hidden')
            if monitor:
                monitor(None, now-missing if missing is not None else 0, len(faces))
            last = now
            continue
        if monitor:
            monitor(None, 0, len(faces))
        if target is None:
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
        image = jpeg(max(samples,key=lambda item:item[0])[1])
        samples.clear()
        active, last = target, now
        update('selected',[image],round(gate.dwell_elapsed*1000),now-gate.dwell_elapsed)
        del image
