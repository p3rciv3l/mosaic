"""Visual grace on a controlled stream of synthetic detections, without a camera."""

import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from mirror_live import follow
from mirror_presence import Config, Person


PERSON = Person(.18, .18, .35, .62)
BOB = Person(.26, .10, .40, .68)
OTHER = Person(.65, .14, .32, .62)


class VisualAbsenceTests(unittest.TestCase):
    def stream(self, observations, *, clear_after=10, leave=2.5, stop_on=None, monitor=None):
        args = SimpleNamespace(
            capture=Config(dwell=.1, interval=.1, shots=1, dropout=.25, leave=leave),
            source='synthetic', detector=None, fps=10, upload_count=1,
            clear_after=clear_after, monitor=monitor)
        stop = threading.Event()
        events = []

        def frames():
            yield 0., None, [PERSON]
            yield .1, None, [PERSON]
            for index, people in enumerate(observations):
                if isinstance(people, Exception):
                    raise people
                if people is None:  # A frame was never delivered.
                    continue
                yield (index + 2) / 10, None, people

        def update(event, *unused):
            events.append(event)
            if event == stop_on:
                stop.set()

        with (patch('mirror_live.observations', return_value=frames()),
              patch('mirror_live.FaceDetector'),
              patch('mirror_live.score_sample', return_value=(None, {'face': True})),
              patch('mirror_live.best_frames', return_value=[b'synthetic'])):
            follow(args, stop, update)
        return events[events.index('selected') + 1:]

    def test_clear_deadline_independent_of_rearm_setting(self):
        for leave in (.5, 25):
            with self.subTest(leave=leave):
                events = self.stream([[]] * 101 + [[PERSON]] * 3, leave=leave)
                self.assertEqual(events, ['absent'] * 100 +
                                 ['cleared', 'steady', 'selected', 'present'])

    def test_ordinary_movement_and_repeat_gaps_reset_the_timer(self):
        events = self.stream([[]] * 99 + [[BOB]] + [[]] * 99 + [[PERSON]])
        self.assertEqual(events, (['absent'] * 99 + ['present']) * 2)

    def test_arrival_at_the_deadline_does_not_reveal_old_visit(self):
        for dropped in (0, 2):
            with self.subTest(dropped=dropped):
                events = self.stream([[]] * (100 - dropped) + [None] * dropped + [[PERSON]] * 5)
                self.assertEqual(events[-5:], ['cleared', 'steady', 'selected', 'present', 'present'])

    def test_ambiguous_arrival_interrupts_and_prevents_reuse(self):
        for people in ([OTHER], [PERSON, OTHER], [Person(.28, .28, .16, .18)]):
            with self.subTest(people=people):
                events = self.stream([[]] * 20 + [people] + [[PERSON]] * 5)
                self.assertEqual(events[-6:], ['interrupted'] + ['wait_clear'] * 5)

    def test_interruption_needs_continuous_absence_before_fresh_dwell(self):
        events = self.stream([[OTHER]] + [[]] * 99 + [[PERSON]] + [[]] * 101 + [[OTHER]] * 2)
        self.assertEqual(events, ['interrupted'] + ['wait_clear'] * 200 +
                         ['cleared', 'steady', 'selected'])

    def test_operator_sees_why_one_bad_frame_cleared_the_reveal(self):
        for trigger, reason in (([[PERSON, OTHER]], 'multiple'), ([[OTHER]], 'jump'),
                                ([None] * 8 + [[PERSON]], 'stall')):
            with self.subTest(reason=reason):
                reports = []
                events = self.stream([[PERSON]] * 5 + trigger + [[]] * 50,
                                     monitor=lambda *values: reports.append(values))
                self.assertEqual(events[5], 'interrupted')
                self.assertEqual(events[-1], 'wait_clear')
                self.assertEqual(reports[-1][0], reason)
                self.assertAlmostEqual(reports[-1][1], 4.9)
                self.assertEqual(reports[-1][2], 0)

    def test_grace_does_not_delay_cancellation_or_suppress_camera_failure(self):
        self.assertEqual(self.stream([[]] * 110, stop_on='absent'), ['absent'])
        with self.assertRaisesRegex(RuntimeError, 'stalled'):
            self.stream([[], RuntimeError('Camera stalled')])

    def test_unobserved_time_interrupts_instead_of_counting_as_absence(self):
        events = self.stream([[]] + [None] * 101 + [[PERSON]] * 2)
        self.assertEqual(events, ['absent', 'interrupted', 'wait_clear'])

    def test_legacy_mode_retains_hide_and_depart_behavior(self):
        self.assertEqual(self.stream([[]] * 26, clear_after=None),
                         ['hidden'] * 25 + ['departed'])
