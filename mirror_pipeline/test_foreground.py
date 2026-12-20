"""Wireless foreground selection with bystanders, swaps and synthetic pixels."""

import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from mirror_live import follow
from mirror_foreground import PhotoRetry
from mirror_presence import Config

MAIN = dict(x=.32, y=.26, w=.34, h=.34, frontal=True)
SIDE = dict(x=.82, y=.17, w=.15, h=.15, frontal=True)
OTHER = dict(x=.01, y=.18, w=.27, h=.27, frontal=True)


class ForegroundTests(unittest.TestCase):
    def test_camera_resolution_still_requires_same_position_and_sharp_face(self):
        from mirror_foreground import Face, camera_crop
        tracker = Mock()
        expected = Face(**MAIN)
        frame = np.random.default_rng(5).integers(0, 256, (1280, 720, 3), dtype=np.uint8)
        tracker.rectangles.return_value = [MAIN]
        crop = camera_crop(tracker, frame, expected)
        self.assertGreater(crop.shape[0], 640)
        self.assertIsNone(camera_crop(tracker, np.zeros_like(frame), expected))
        self.assertIsNone(camera_crop(tracker, None, expected))
        tracker.rectangles.return_value = [dict(MAIN, x=.63)]
        self.assertIsNone(camera_crop(tracker, frame, expected))

    def test_live_waits_for_detail_during_webrtc_warmup(self):
        from mirror_foreground import Face, primary
        face = Face(.33,.22,.28,.16)
        self.assertEqual(primary([face],(640,360,3),live=True),(None,'low_resolution'))
        self.assertEqual(primary([face],(1280,720,3),live=True),(face,'steady'))

    def stream(self, boxes, bodies=(), *, retry_at=None, snapshot=None, pause_until=0,
               timestamps=None, failed=False):
        stop = threading.Event()
        retry = PhotoRetry()
        frame = np.random.default_rng(1).integers(80, 170, (500, 500, 3), dtype=np.uint8)
        frame[85:160,410:485] = (0, 0, 255)
        frames = iter(enumerate(boxes))
        def read():
            i, faces = next(frames)
            clock.return_value = timestamps[i] if timestamps else i/30
            reader.paused = i < pause_until
            tracker.return_value.rectangles.return_value = faces
            detector.return_value.detect.return_value = bodies(i) if callable(bodies) else list(bodies)
            if i == retry_at:
                retry.schedule(clock.return_value)
            if i == len(boxes)-1:
                stop.set()
            return clock.return_value, frame
        reader = SimpleNamespace(read=read, origin=0, close=lambda:None, failed_visit=failed)
        args = SimpleNamespace(foreground=True, source=reader, detector=None, clear_after=10,
                               capture=Config(dwell=.24, interval=.03, shots=5, dropout=.2),
                               fps=30, upload_count=1, retry=retry, snapshot=snapshot)
        log = []
        with (patch('mirror_live.FaceDetector') as tracker,
              patch('mirror_foreground.PersonDetector') as detector,
              patch('mirror_live.time.monotonic', return_value=0, create=True) as clock):
            follow(args, stop, lambda *event: log.append(event))
        return log

    def test_link_pause_blocks_selection_and_rejected_stills_retry_next_steady_frame(self):
        import time
        requests = []
        self.stream([[MAIN]]*420, pause_until=60, snapshot=lambda: requests.append(time.monotonic()))
        self.assertGreater(len(requests), 3)
        self.assertGreaterEqual(requests[0], 2.24)
        self.assertTrue(all(.24 <= b-a < .6 for a,b in zip(requests, requests[1:])))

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

    def test_different_face_cannot_steal_current_visit(self):
        left, right = dict(MAIN,x=.12), dict(MAIN,x=.56)
        events = self.stream([[left]]*15 + [[right]]*5 + [[left]]*12 + [[right]]*60)
        self.assertEqual([e[0] for e in events if e[0] in ('selected','cleared')], ['selected'])

    def test_retry_only_samples_frames_after_three_full_seconds(self):
        events = self.stream([[MAIN]] * 140, retry_at=18)
        first, retry = [e for e in events if e[0] in ('selected', 'retake')]
        self.assertEqual(first[0], 'selected')
        self.assertLess(first[3], .1)
        self.assertEqual(retry[0], 'retake')
        self.assertAlmostEqual(retry[3], 18/30 + 3, places=5)
        self.assertGreaterEqual(retry[2], 240)

    def test_gap_before_retake_discards_the_old_sample_burst(self):
        stamps = [i/30 for i in range(114)] + [6+i/30 for i in range(15)]
        events = self.stream([[MAIN]] * len(stamps), timestamps=stamps, retry_at=18)
        self.assertEqual([e[0] for e in events if e[0] in ('uncertain', 'selected', 'retake')],
                         ['selected', 'uncertain', 'retake'])
        retake, = [e for e in events if e[0] == 'retake']
        self.assertGreaterEqual(retake[3], 6)

    def test_retry_waits_for_a_new_dwell_by_the_tracked_face(self):
        left, right = dict(MAIN,x=.12), dict(MAIN,x=.56)
        events = self.stream([[left]]*16 + [[right]]*120 + [[left]]*30, retry_at=16)
        self.assertEqual([e[0] for e in events if e[0] in ('selected','cleared','retake')],
                         ['selected', 'retake'])
        retry_pick, = [e for e in events if e[0] == 'retake']
        self.assertGreaterEqual(retry_pick[3], 136/30 - .001)
        self.assertGreaterEqual(retry_pick[2], 240)

    def test_retry_expires_after_departure_and_does_not_reselect_the_next_visit(self):
        events = self.stream([[MAIN]]*16 + [[]]*320 + [[MAIN]]*60, retry_at=20)
        self.assertNotIn('cleared', [e[0] for e in events[:300]])
        self.assertEqual([e[0] for e in events if e[0] in ('selected','cleared')],
                         ['selected', 'cleared', 'selected'])

    def test_a_new_arrival_cannot_inherit_a_pending_retry_after_an_empty_frame(self):
        for gap, expected in [(8, ['selected', 'retake']), (24, ['selected', 'cleared', 'selected']),
                              (300, ['selected', 'cleared', 'selected'])]:
            with self.subTest(gap=gap):
                events = self.stream([[MAIN]]*16 + [[]]*gap + [[MAIN]]*120, retry_at=20)
                self.assertEqual([e[0] for e in events if e[0] in ('selected', 'cleared', 'retake')],
                                 expected)

    def test_matched_face_reacquires_torso_after_a_step_then_head_turn(self):
        from mirror_presence import Person
        before, after = Person(.1,.12,.35,.85), Person(.44,.12,.35,.85)
        left, middle = dict(MAIN,x=.12), dict(MAIN,x=.34)
        events = self.stream([[left]]*16 + [[middle]]*18 + [[]]*360,
                             lambda i: [before if i < 16 else after])
        self.assertNotIn('cleared', [e[0] for e in events])
        self.assertEqual(events[-1][0], 'present')

    def test_other_face_while_participant_turns_for_20_seconds(self):
        from mirror_presence import Person
        left, right = dict(MAIN,x=.12), dict(MAIN,x=.56)
        events = self.stream([[left]]*15 + [[right]]*600 + [[left]]*16,
                             [Person(.02,.12,.55,.87), Person(.55,.14,.45,.84)])
        self.assertEqual([e[0] for e in events if e[0] in ('selected','cleared')], ['selected'])

    def test_torso_can_move_sideways_even_when_head_is_out_of_view(self):
        from mirror_presence import Person
        from mirror_foreground import follow_body
        body = Person(.14,.1,.44,.8)
        for i in range(8):
            current = Person(.14+i*.06,.18,.45,.82)
            match = follow_body(body,[current, Person(.02,.1,.1,.2)])
            self.assertEqual(match,current)
            body = match

    def test_looking_away_during_search_does_not_repeat_or_end_the_visit(self):
        from mirror_presence import Person
        events = self.stream([[MAIN]]*16 + [[]]*360 + [[MAIN]]*16,
                             [Person(.12,.16,.75,.82)])
        self.assertEqual([e[0] for e in events if e[0] in ('selected','cleared')], ['selected'])

    def test_one_fps_empty_room_clears_but_a_transport_gap_does_not_count(self):
        for gap, clears in [(1, 1), (4, 0)]:
            with self.subTest(gap=gap):
                stamps = [i/30 for i in range(16)] + [1+i*gap for i in range(12)]
                events = self.stream([[MAIN]]*16 + [[]]*12, timestamps=stamps)
                self.assertEqual(sum(e[0]=='cleared' for e in events), clears)

    def test_failed_visit_allows_a_fresh_arrival_without_waiting_ten_seconds(self):
        shapes = [[MAIN]]*20 + [[]]*24 + [[MAIN]]*30
        for failed, picks in [(True, ['selected','cleared','selected']), (False, ['selected'])]:
            events = self.stream(shapes, failed=failed)
            self.assertEqual([e[0] for e in events if e[0] in ('selected','cleared')], picks)

    def test_failure_does_not_restart_for_a_blink_or_a_head_turn(self):
        from mirror_presence import Person
        for gap, bodies in [(8, []), (75, [Person(.12,.16,.75,.82)])]:
            events = self.stream([[MAIN]]*20 + [[]]*gap + [[MAIN]]*30, bodies, failed=True)
            self.assertEqual([e[0] for e in events if e[0] in ('selected','cleared')], ['selected'])

    def test_a_bystander_cannot_hold_the_departed_visit(self):
        from mirror_presence import Person
        events = self.stream([[MAIN]]*16 + [[]]*330, [Person(.77,.12,.22,.8)])
        self.assertIn('cleared', [e[0] for e in events])

    def test_restless_participant_can_turn_bob_lean_and_look_back(self):
        frames = [[dict(MAIN,x=.28 if i%2 else .36)] if i%5 else [] for i in range(40)]
        frames += [[dict(MAIN, frontal=False),SIDE]]*35 + [[]]*45
        close = dict(x=.16,y=.1,w=.67,h=.67,frontal=True)
        frames += [[close,SIDE]]*72 + [[MAIN]]*60
        events = self.stream(frames)
        self.assertIn('selected', [e[0] for e in events[:40]])
        self.assertEqual([e[0] for e in events if e[0] in ('selected','cleared','interrupted')],
                         ['selected'])
