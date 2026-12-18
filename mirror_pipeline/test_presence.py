"""Presence timing and durable handoff tests; no camera, model download, or network."""

import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest

import cv2
import numpy as np

from mirror_capture import dispatch_pending, encode_sample, save_burst
from mirror_capture_dummy import handle_capture
from mirror_presence import Config, Person, PresenceGate
from mirror_queue import put_json
from mirror_state import Presenter
from mirror_visit_cache import VisitCache


P = Person(.25, .1, .5, .8, .8)


class PresenceTests(unittest.TestCase):
    def setUp(self):
        self.config = Config(dwell=1, dropout=.35, leave=.5, shots=3,
                             interval=.2, burst_timeout=1.5)
        self.gate = PresenceGate(self.config)

    def feed(self, start, stop, people=(P,)):
        return [self.gate.update(round(i / 10, 2), people) for i in range(start, stop)]

    def test_passerby_does_not_capture(self):
        events = self.feed(0, 5) + self.feed(5, 12, [])
        self.assertFalse(any(e.capture for e in events))
        self.assertEqual(self.gate.phase, 'idle')

    def test_one_burst_per_occupied_visit(self):
        events = self.feed(0, 40)
        self.assertEqual(sum(e.capture for e in events), 3)
        self.assertEqual(sum(e.complete for e in events), 1)
        self.assertEqual(self.gate.phase, 'latched')
        self.feed(40, 47, [])
        events = self.feed(47, 70)
        self.assertEqual(sum(e.complete for e in events), 1)

    def test_brief_dropout_pauses_dwell_without_losing_progress(self):
        self.feed(0, 7)
        self.gate.update(.7, [])
        self.gate.update(.8, [P])
        self.assertAlmostEqual(self.gate.dwell_elapsed, .6)
        self.assertFalse(self.gate.update(.9, [P]).capture)
        events = self.feed(10, 20)
        self.assertEqual(sum(e.capture for e in events), 3)

    def test_long_dropout_resets_dwell(self):
        self.feed(0, 7)
        self.assertTrue(self.gate.update(1.1, []).clear)
        self.gate.update(1.2, [P])
        self.assertEqual(self.gate.dwell_elapsed, 0)

    def test_slow_or_stalled_feed_does_not_count_as_dwell(self):
        self.gate.update(0, [P])
        decision = self.gate.update(10, [P])
        self.assertFalse(decision.capture)
        self.assertEqual(self.gate.dwell_elapsed, 0)

    def test_motion_during_burst_discards_partial(self):
        self.feed(0, 11)
        self.assertEqual(self.gate.count, 1)
        decision = self.gate.update(1.1, [Person(.5, .1, .5, .8)])
        self.assertTrue(decision.clear)
        self.assertFalse(decision.capture)
        self.assertEqual(self.gate.count, 0)

    def test_scale_change_requires_new_dwell(self):
        self.feed(0, 7)
        self.gate.update(.7, [Person(.4, .35, .2, .3)])  # too small: ignored
        self.gate.update(.8, [Person(.35, .3, .3, .4)])
        self.assertEqual(self.gate.dwell_elapsed, 0)

    def test_multiple_people_abort_and_cannot_rearm_latched_gate(self):
        self.feed(0, 11)
        other = Person(.6, .1, .3, .7)
        decision = self.gate.update(1.1, [P, other])
        self.assertTrue(decision.clear)
        self.assertEqual(self.gate.phase, 'idle')
        self.feed(12, 30)
        self.feed(30, 50, [P, other])
        self.assertEqual(self.gate.phase, 'latched')

    def test_small_and_off_zone_detections_do_not_trigger(self):
        people = [Person(0, .1, .1, .9), Person(.4, .4, .1, .1)]
        self.assertFalse(any(e.capture for e in self.feed(0, 40, people)))

    def test_burst_timeout_discards_partial(self):
        self.gate = PresenceGate(Config(dwell=.6, dropout=.35, shots=5,
                                       interval=.4, burst_timeout=1.7))
        self.feed(0, 7)
        # Sparse detections stay within grace, but stretch the five-shot burst
        # beyond its deadline. None of its partial images may be handed off.
        for i in range(7, 24):
            self.gate.update(i / 10, [P] if i % 3 == 0 else [])
        decision = self.gate.update(2.4, [P])
        self.assertTrue(decision.clear)
        self.assertEqual(self.gate.phase, 'dwelling')

    def test_bad_configuration_and_backwards_time(self):
        for kwargs in ({'dwell':-1}, {'shots':0}, {'roi':(1, 0, 0, 1)},
                       {'burst_timeout':.1}, {'dropout':float('nan')}):
            with self.assertRaises(ValueError):
                Config(**kwargs)
        self.gate.update(2, [])
        with self.assertRaises(ValueError):
            self.gate.update(1, [])

    def test_exit_hysteresis_keeps_weak_edge_detection(self):
        self.feed(0, 20)
        weak = Person(0, .1, .1, .5, .3)
        self.assertEqual(self.gate.candidates([weak]), [])
        self.feed(20, 40, [weak])
        self.assertEqual(self.gate.phase, 'latched')
        self.assertFalse(self.gate.update(4.0, []).departed)
        self.feed(41, 45, [])
        self.assertTrue(self.gate.update(4.5, []).departed)

    def test_interrupted_absence_does_not_clear(self):
        self.feed(0, 20)
        self.feed(20, 24, [])
        self.gate.update(2.4, [P])
        self.feed(25, 29, [])
        self.assertEqual(self.gate.phase, 'latched')

    def test_camera_time_jump_is_not_evidence_of_departure(self):
        self.feed(0, 20)
        self.gate.update(2.0, [])
        self.assertFalse(self.gate.update(8, []).departed)


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.config = Config(shots=2)
        checker = ((np.indices((120, 160)).sum(axis=0) // 4) % 2 * 255).astype('uint8')
        self.frame = cv2.cvtColor(checker, cv2.COLOR_GRAY2BGR)
        self.samples = [encode_sample(cv2.GaussianBlur(self.frame, (11, 11), 4), P, 1),
                        encode_sample(self.frame, P, 1.5)]

    def test_atomic_manifest_and_sharpest_frame(self):
        path = save_burst(self.root, self.samples, self.config)
        data = json.loads(path.read_text())
        self.assertEqual(data['bestImage'], 'frame-02.jpg')
        self.assertEqual(len(data['frames']), 2)
        self.assertEqual(len(list(self.root.glob('.partial-*'))), 0)
        for frame in data['frames']:
            self.assertIsNotNone(cv2.imread(str(path.parent / frame['file'])))
            self.assertEqual(len(frame['sha256']), 64)

    def test_incomplete_burst_never_publishes(self):
        with self.assertRaises(ValueError):
            save_burst(self.root, self.samples[:1], self.config)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_aborted_burst_is_retained_but_not_dispatched(self):
        path = save_burst(self.root, self.samples[:1], self.config,
                         status='aborted', reason='movement')
        dispatch_pending(self.root, lambda p: self.fail('dispatched aborted burst'))
        self.assertTrue((path.parent / 'frame-01.jpg').exists())
        self.assertEqual(json.loads(path.read_text())['status'], 'aborted')

    def test_failed_handoff_is_retried_and_success_is_not_repeated(self):
        path = save_burst(self.root, self.samples, self.config)
        calls = []
        def fail(manifest):
            calls.append(manifest)
            raise RuntimeError('fake outage')
        with contextlib.redirect_stdout(io.StringIO()):
            dispatch_pending(self.root, fail)
            self.assertFalse((path.parent / 'handoff.json').exists())
            dispatch_pending(self.root)
            dispatch_pending(self.root, fail)
        self.assertEqual(len(calls), 1)
        receipt = json.loads((path.parent / 'dummy-receipt.json').read_text())
        self.assertEqual(receipt['status'], 'awaiting_participant_information')
        self.assertEqual(receipt, handle_capture(path))


class RetentionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.now = 100.0
        self.signal = self.root / 'presence.json'
        self.subject = 'c' * 64
        self.profile = {'name':'Test visitor','facts':['An approved line']}
        self.presenter = Presenter(self.root, clock=lambda:self.now, dwell=0,
                                   presence_file=self.signal)
        (self.root / 'results').mkdir()
        put_json(self.root / 'results' / f'{self.subject}.json', {'inputId':self.subject})

    def signal_state(self, occupied=True, capture_id='visit-one'):
        put_json(self.signal, {'ts':self.now,'occupied':occupied,'captureId':capture_id})

    def test_departure_clears_screen_but_keeps_profile_and_result(self):
        self.signal_state()
        self.presenter.present(self.subject, self.profile)
        self.assertEqual(self.presenter.snapshot()['phase'], 'shown')
        self.signal_state(occupied=False)
        self.assertNotEqual(self.presenter.snapshot()['phase'], 'shown')
        self.assertTrue((self.root / 'profiles' / f'{self.subject}.json').exists())
        self.assertTrue((self.root / 'results' / f'{self.subject}.json').exists())
        self.signal_state(capture_id='visit-two')
        self.assertNotEqual(self.presenter.snapshot()['phase'], 'shown')
        self.presenter.present(self.subject, self.profile)
        self.assertEqual(self.presenter.snapshot()['phase'], 'shown')

    def test_stale_camera_heartbeat_clears(self):
        self.signal_state()
        self.presenter.present(self.subject, self.profile)
        self.now += 3.1
        self.assertNotEqual(self.presenter.snapshot()['phase'], 'shown')

    def test_changed_visit_cannot_inherit_previous_text(self):
        self.signal_state()
        self.presenter.present(self.subject, self.profile)
        self.signal_state(capture_id='different-visit')
        self.assertNotEqual(self.presenter.snapshot()['phase'], 'shown')

    def test_no_active_presence_rejects_checkin(self):
        with self.assertRaises(ValueError):
            self.presenter.present(self.subject, self.profile)

    def test_return_id_loads_latest_and_preserves_research_history(self):
        cache = VisitCache(self.root / 'cache')
        first = cache.save('visitor-17', self.profile, {'facts':[{'text':'First','source':'https://example.org'}]})
        second = cache.save('visitor-17', {'name':'Test visitor','facts':['A new line']})
        self.assertEqual(cache.latest('visitor-17'), second)
        self.assertEqual(cache.history('visitor-17'), [first, second])
        with self.assertRaises(ValueError):
            cache.latest('visitor-18')
        self.assertTrue(cache.folder('../../outside').is_relative_to(self.root / 'cache'))


if __name__ == '__main__':
    unittest.main()
