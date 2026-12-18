"""Wireless foreground selection with bystanders, swaps and synthetic pixels."""

import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from mirror_live import follow
from mirror_presence import Config

MAIN = dict(x=.32, y=.26, w=.34, h=.34, frontal=True)
SIDE = dict(x=.82, y=.17, w=.15, h=.15, frontal=True)
OTHER = dict(x=.01, y=.18, w=.27, h=.27, frontal=True)


class ForegroundTests(unittest.TestCase):
    def stream(self, boxes):
        stop = threading.Event()
        frame = np.random.default_rng(1).integers(80, 170, (500, 500, 3), dtype=np.uint8)
        frame[85:160,410:485] = (0, 0, 255)
        frames = iter(enumerate(boxes))
        def read():
            i, faces = next(frames)
            tracker.return_value.rectangles.return_value = faces
            if i == len(boxes)-1:
                stop.set()
            return i/30, frame
        reader = SimpleNamespace(read=read, origin=0, close=lambda:None)
        args = SimpleNamespace(foreground=True, source=reader, detector=None, clear_after=10,
                               capture=Config(dwell=.24, interval=.03, shots=5, dropout=.2),
                               fps=30, upload_count=1)
        log = []
        with (patch('mirror_live.FaceDetector') as tracker,
              patch('mirror_live.time.monotonic', return_value=0, create=True)):
            follow(args, stop, lambda *event: log.append(event))
        return log

    def test_crop_excludes_background_and_does_not_reselect_during_a_visit(self):
        events = self.stream([[MAIN, SIDE]]*15 + [[MAIN, OTHER]]*32 + [[MAIN]]*20)
        picks = [e for e in events if e[0] == 'selected']
        self.assertEqual(len(picks), 1)
        photo = cv2.imdecode(np.frombuffer(picks[0][1][0], dtype=np.uint8), 1)
        self.assertLess(photo.shape[1], 330)
        self.assertGreater(photo.shape[1], 175)
        self.assertLess(photo[:,:,2].max(), 220)
        self.assertNotIn('interrupted', [e[0] for e in events])
        self.assertEqual(events[-1][0], 'present')

    def test_similarly_prominent_faces_wait_and_an_overlap_never_uploads(self):
        left = dict(MAIN, x=.08)
        right = dict(MAIN, x=.58)
        events = self.stream([[left, right]]*16+[[MAIN, dict(SIDE, x=.5, y=.37)]]*16)
        self.assertNotIn('selected', [e[0] for e in events])

    def test_new_foreground_after_departure_with_background_still_visible(self):
        events = self.stream([[MAIN, SIDE]]*13 + [[SIDE]]*315 + [[MAIN, SIDE]]*16)
        self.assertEqual([e[0] for e in events if e[0] in ('selected','cleared')],
                         ['selected','cleared','selected'])

    def test_direct_handoff_requires_a_distinct_stable_new_face(self):
        left, right = dict(MAIN,x=.12), dict(MAIN,x=.56)
        events = self.stream([[left]]*15 + [[right]]*5 + [[left]]*12 + [[right]]*60)
        self.assertEqual([e[0] for e in events if e[0] in ('selected','cleared')],
                         ['selected','cleared','selected'])
