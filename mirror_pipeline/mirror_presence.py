"""Temporal presence gate. Geometry only; never recognizes an individual."""

from dataclasses import dataclass
import math


@dataclass(frozen=True)
class Person:
    x: float
    y: float
    w: float
    h: float
    confidence: float = 1.0

    @property
    def center(self):
        return self.x + self.w / 2, self.y + self.h / 2


@dataclass(frozen=True)
class Config:
    dwell: float = 2.0
    dropout: float = 0.6
    leave: float = 2.5
    shots: int = 5
    interval: float = 0.35
    burst_timeout: float = 5.0
    min_area: float = 0.08
    center_shift: float = 0.12
    scale_ratio: float = 1.8
    enter_confidence: float = 0.4
    exit_confidence: float = 0.25
    roi: tuple = (0.1, 0.05, 0.9, 0.95)  # normalized x1,y1,x2,y2

    def __post_init__(self):
        values = (self.dwell, self.dropout, self.leave, self.interval, self.burst_timeout,
                  self.min_area, self.center_shift, self.scale_ratio,
                  self.enter_confidence, self.exit_confidence, *self.roi)
        if not all(math.isfinite(v) for v in values):
            raise ValueError('all thresholds must be finite')
        if min(self.dwell, self.dropout, self.leave, self.interval) <= 0:
            raise ValueError('timing thresholds must be positive')
        if not isinstance(self.shots, int) or not 1 <= self.shots <= 30:
            raise ValueError('shots must be an integer from 1 to 30')
        if self.burst_timeout <= (self.shots - 1) * self.interval:
            raise ValueError('burst timeout must exceed the planned burst duration')
        if not 0 < self.min_area <= 1 or not 0 < self.center_shift <= 1 or self.scale_ratio <= 1:
            raise ValueError('invalid geometry thresholds')
        if not 0 < self.exit_confidence <= self.enter_confidence <= 1:
            raise ValueError('confidence thresholds must be 0 < exit <= enter <= 1')
        x1, y1, x2, y2 = self.roi
        if not (0 <= x1 < x2 <= 1 and 0 <= y1 < y2 <= 1):
            raise ValueError('ROI must be normalized x1,y1,x2,y2 inside the frame')


@dataclass
class Decision:
    phase: str
    reason: str
    person: Person | None = None
    capture: bool = False
    complete: bool = False
    clear: bool = False
    departed: bool = False


class PresenceGate:
    def __init__(self, config=Config(), *, rolling=False):
        self.config = config
        self.rolling = rolling
        self.last_update = None
        self.reset()

    def reset(self):
        self.phase = 'idle'
        self.anchor = None
        self.last_seen = None
        self.previous_good = False
        self.dwell_elapsed = 0.0
        self.absent_since = None
        self.burst_started = None
        self.last_shot = None
        self.count = 0

    def candidates(self, people):
        x1, y1, x2, y2 = self.config.roi
        return [p for p in people if p.w * p.h >= self.config.min_area
                and p.confidence >= self.config.enter_confidence
                and x1 <= p.center[0] <= x2 and y1 <= p.center[1] <= y2]

    def occupied(self, people):
        # Exit is deliberately less demanding than entry: a weak/small detection
        # anywhere in frame can keep an already-captured visit alive.
        return any(p.confidence >= self.config.exit_confidence
                   and p.w * p.h >= self.config.min_area / 4 for p in people)

    def _steady(self, person):
        old = self.anchor
        shift = math.dist(old.center, person.center)
        ratio = person.w * person.h / (old.w * old.h)
        return shift <= self.config.center_shift and 1 / self.config.scale_ratio <= ratio <= self.config.scale_ratio

    def update(self, now, people):
        if not math.isfinite(now) or (self.last_update is not None and now < self.last_update):
            raise ValueError('timestamps must be finite and monotonic')
        delta = 0 if self.last_update is None else now - self.last_update
        self.last_update = now
        candidates = self.candidates(people)
        c = self.config
        if self.phase == 'latched':
            # Multiple people still count as occupied; they cannot rearm the camera.
            if self.occupied(people):
                self.absent_since = None
            else:
                if delta > c.dropout:
                    # A time jump or camera stall is not observed continuous absence.
                    self.absent_since = None
                if self.absent_since is None:
                    self.absent_since = now
                if now - self.absent_since >= c.leave:
                    self.reset()
                    return Decision('idle', 'departure; ready for next visit', clear=True, departed=True)
            return Decision('latched', 'burst saved; waiting for departure')

        if len(candidates) > 1:
            self.reset()
            return Decision('idle', 'multiple people in capture zone', clear=True)
        if not candidates:
            self.previous_good = False
            if self.last_seen is not None and (self.rolling or now - self.last_seen > c.dropout):
                self.reset()
                return Decision('idle', 'presence lost', clear=True)
            return Decision(self.phase, 'brief detection dropout' if self.anchor else 'waiting for a person')

        person = candidates[0]
        interrupted = (self.anchor is not None and
                       (now - self.last_seen > c.dropout or not self._steady(person)))
        expired = self.burst_started is not None and now - self.burst_started > c.burst_timeout
        if interrupted or expired:
            self.reset()
        fresh = self.anchor is None
        if fresh:
            self.anchor = person
            self.phase = 'dwelling'
        elif self.phase == 'dwelling' and self.previous_good:
            self.dwell_elapsed += delta
        self.last_seen = now
        self.previous_good = True
        if self.rolling:
            # A sliding in-memory window overlaps the stability check. The
            # standalone recorder still starts a durable burst only after dwell.
            capture = self.last_shot is None or now - self.last_shot + 1e-9 >= c.interval
            if capture:
                self.count = min(c.shots, self.count + 1)
                self.last_shot = now
            complete = self.count == c.shots and self.dwell_elapsed + 1e-9 >= c.dwell
            if complete:
                self.phase = 'latched'
            return Decision(self.phase, 'steady window' if complete else 'hold steady',
                            person, capture, complete, fresh)
        if self.phase == 'dwelling' and self.dwell_elapsed + 1e-9 >= c.dwell:
            self.phase = 'capturing'
            self.burst_started = now

        capture = self.phase == 'capturing' and (
            self.last_shot is None or now - self.last_shot + 1e-9 >= c.interval)
        if capture:
            self.last_shot = now
            self.count += 1
        complete = capture and self.count == c.shots
        if complete:
            self.phase = 'latched'
        reason = 'hold steady' if self.phase == 'dwelling' else 'taking burst'
        if complete:
            reason = 'burst complete'
        return Decision(self.phase, reason, person, capture, complete, fresh)
