"""Run the integrated mirror locally, without a camera, network research or paid calls."""

from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import numpy as np
from pypdf import PdfWriter
from pypdf.annotations import Link

from mirror_presence import Person
import mirror_reveal as mirror
from mirror_live import best_frames
from reveal_research import ShownFacts, Visit
from reveal_sources import Page

FIRST = '1' * 32
SECOND = '2' * 32
NAME = 'Mara Vale'
LINE = 'Built a harp from discarded gutters.'
SOURCE = 'https://example.org/people/mara-vale'


class RevealTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.camera = self.stub('mirror_live.observations')
        self.tracker = self.stub('mirror_live.FaceDetector').return_value
        self.tracker.rectangles.return_value = [dict(x=.2, y=.1, w=.6, h=.6, frontal=True)]
        self.stub('mirror_reveal.FACE_MODEL', new=Path(__file__))
        self.job = self.stub('reveal_codex.execute', side_effect=AssertionError('Unexpected Codex call'))
        self.stub('reveal_codex.find_sources', return_value=[])
        self.web = self.stub('reveal_sources.get_html', side_effect=AssertionError('Unexpected fetch'))

    def stub(self, target, **kwargs):
        stub = patch(target, **kwargs)
        self.addCleanup(stub.stop)
        return stub.start()

    def serve(self, *args):
        self.app = mirror.Installation(mirror.settings([*args, '--downloads', str(self.root)]))
        hosts = set()
        server = ThreadingHTTPServer(('127.0.0.1', 0), mirror.handler(self.app, hosts))
        host = '127.0.0.1:' + str(server.server_port)
        hosts.add(host)
        self.url = 'http://' + host
        mirror.background(server.serve_forever, .03)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.addCleanup(self.stop)

    def stop(self):
        self.app.close()

    def stream(self, display):
        response = urlopen(self.url + '/events?display=' + display, timeout=4)
        self.addCleanup(response.close)
        return response

    def event(self, response, field=None):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            line = response.readline()
            self.assertTrue(line.startswith(b'data: '))
            response.readline()
            state = json.loads(line[6:])
            if field is None or state.get(field):
                return state
        self.fail(f'Missing event with {field}')

    def send(self, path, display, **payload):
        request = Request(self.url + path, json.dumps(dict(payload, display=display)).encode(),
                          {'Content-Type': 'application/json'})
        try:
            with urlopen(request, timeout=3) as response:
                return response.status, json.load(response)
        except HTTPError as error:
            with error:
                return error.code, json.load(error)

    def phase(self, stream, expected):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            state = self.event(stream)
            if state.get('phase') == expected:
                return state
        self.fail(f'Missing phase {expected}. Last event {state}')

    def test_hands_free_selects_once_per_arrival_in_memory_only(self):
        self.serve('--select-only', '--detector', __file__)
        leave, again = threading.Event(), threading.Event()
        self.addCleanup(leave.set)
        self.addCleanup(again.set)
        frame = np.zeros((96, 128, 3), dtype=np.uint8)
        person = Person(.2, .1, .6, .8)

        def frames(source, detector, config, fps, stop, **kwargs):
            for i in range(90):
                yield i / 30, frame, [person]
            leave.wait(4)
            for i in range(90, 180):
                yield i / 30, frame, []
            again.wait(4)
            for i in range(180, 200):
                yield i / 30, frame, [person]
            stop.wait(4)

        self.camera.side_effect = frames
        screen = self.stream(FIRST)
        entry = self.event(screen)
        self.assertNotIn('ready', entry)
        self.assertEqual(self.send('/camera', FIRST, **entry)[0], 200)
        selected = self.phase(screen, 'locked')
        run = self.app.current
        self.assertTrue(240 <= run.timings['steadyMs'] < 300)
        self.assertEqual(len(run.selected), 1)
        self.assertFalse(run.consent or run.scratch or run.photos)
        self.assertEqual(self.send('/start', FIRST, agreed=True, id=selected['visit'])[0], 400)
        self.assertEqual(self.send('/camera', FIRST, **entry)[0], 400)
        self.assertEqual(self.event(self.stream(SECOND)), {'phase': 'busy'})
        leave.set()
        self.phase(screen, 'position')
        self.assertFalse(run.selected)
        self.assertTrue(run.cancel.is_set())
        again.set()
        self.assertNotEqual(self.phase(screen, 'locked')['visit'], selected['visit'])
        self.camera.assert_called_once()
        self.job.assert_not_called()
        self.web.assert_not_called()
        self.assertEqual(list(self.root.iterdir()), [])

    def test_selection_ranks_frontality_then_sharpness_and_skips_missing_faces(self):
        options = [(np.full((32, 32, 3), i, dtype=np.uint8), dict(face=face, frontal=front, sharpness=score))
                   for i, (face, front, score) in enumerate([(True, False, 60), (True, True, 4),
                                                              (True, True, 10), (False, False, 90)])]
        from mirror_capture import jpeg
        self.assertEqual(best_frames(options, 1), [jpeg(options[2][0])])
        self.assertEqual(best_frames(options[-1:], 1), [])

    def test_self_test_stops_after_one_requested_search(self):
        self.serve('--live', '--once', '--detector', __file__)

        def frames(source, detector, config, fps, stop, **kwargs):
            for i in range(20):
                yield i/30, np.zeros((96, 128, 3), dtype=np.uint8), [Person(.2, .1, .6, .8)]
            stop.wait(5)

        self.camera.side_effect = frames
        browser = self.stub('reveal_codex.browser', return_value={'status': 'no_match'})
        screen = self.stream(FIRST)
        entry = self.event(screen)
        self.assertEqual(self.send('/camera', FIRST, **entry)[0], 200)
        selected = self.phase(screen, 'selected')
        browser.assert_not_called()
        self.assertFalse(self.app.consumed)
        payload = dict(id=selected['visit'], agreed=True)
        self.assertEqual(self.send('/start', FIRST, **payload)[0], 200)
        self.phase(screen, 'no_match')
        self.assertTrue(self.app.consumed)
        self.assertTrue(self.app.current.consent['selfTest'])
        self.assertEqual(self.send('/start', FIRST, **payload)[0], 400)
        self.assertEqual(self.send('/leave', FIRST, id=selected['visit'])[0], 200)
        self.phase(screen, 'finished')
        self.assertIsNone(self.app.camera_stop)
        self.assertEqual(self.send('/camera', FIRST, **entry)[0], 400)
        browser.assert_called_once()
        self.job.assert_not_called()
        self.web.assert_not_called()

    def test_assisted_test_processes_only_its_own_completed_report(self):
        self.serve('--live', '--once', '--assisted', '--detector', __file__)
        def frames(source, detector, config, fps, stop, **kwargs):
            for i in range(15):
                yield i/30, np.zeros((96, 128, 3), dtype=np.uint8), [Person(.2, .1, .6, .8)]
            stop.wait(5)

        self.camera.side_effect = frames
        report = PdfWriter()
        report.add_blank_page(400, 400)
        report.add_annotation(0, Link(rect=(0, 0, 160, 60), url=SOURCE))
        report.write(self.root / 'previous.pdf')
        screen = self.stream(FIRST)
        self.assertEqual(self.send('/camera', FIRST, **self.event(screen))[0], 200)
        visit = self.phase(screen, 'selected')['visit']
        self.assertEqual(self.send('/start', FIRST, id=visit, agreed=True)[0], 200)
        self.phase(screen, 'browser')
        run = self.app.current
        image, = run.photos
        self.assertTrue(image.exists())
        report.write(self.root / 'unrelated.pdf')
        self.assertFalse(run.cancel.wait(.25))
        self.assertIsNone(run.pdf_hash)
        self.web.assert_not_called()
        self.web.side_effect = ValueError('Offline source')
        report.write(self.root / f'mirror-{visit}.pdf')
        self.phase(screen, 'complete')
        self.web.assert_called_once_with(SOURCE, run.research.closed)
        self.assertTrue(run.pdf_hash)
        self.assertFalse(image.exists())
        self.job.assert_not_called()

    def hands_free(self, authorization='--authorize-chrome-self-test'):
        self.serve('--live','--once','--desktop',authorization,'--detector',__file__)
        worker = self.stub('mirror_desktop.AppServer').return_value
        worker.pending = None
        worker.closed.is_set.return_value = False
        self.app.desktop.prepare(self.app.args.browser_model, self.app.shutdown)
        worker.finish_access.assert_called_once()
        self.camera.assert_not_called()
        return worker

    def test_prearranged_participant_uses_one_fresh_frame_without_a_switch(self):
        worker = self.hands_free('--participant-visit')
        received = threading.Event()
        def frames(source, detector, config, fps, stop, **kwargs):
            start = time.monotonic() - .4
            yield start-.03, np.zeros((96,128,3),dtype=np.uint8), [
                Person(.1,.1,.4,.8), Person(.55,.1,.4,.8)]
            for i in range(12):
                yield start+i/30, np.full((96,128,3),i,dtype=np.uint8), [Person(.2,.1,.6,.8)]
            stop.wait(4)
        def search(payload, run):
            self.assertFalse(run.consent['selfTest'])
            self.assertEqual(run.consent['source'], 'participant opt-in before launch')
            self.assertEqual(run.photos, [self.app.desktop.photo])
            self.assertTrue(self.app.desktop.photo.is_file())
            received.set()
            return dict(status='no_match')
        self.camera.side_effect = frames
        worker.search.side_effect = search
        screen = self.stream(FIRST)
        entry = self.event(screen)
        self.assertTrue(entry['handsFree'])
        self.assertEqual(self.send('/camera', FIRST, **entry)[0], 200)
        self.assertTrue(received.wait(2))
        self.assertEqual(self.send('/start',FIRST,id=self.app.desktop.visit_id,agreed=True,chrome=True)[0],400)
        worker.search.assert_called_once()
        self.app.close()
        self.assertFalse(self.app.desktop.photo.exists())

    def test_hands_free_launch_to_name_and_fact_without_start_request(self):
        worker = self.hands_free()
        ready = threading.Event()
        self.addCleanup(ready.set)

        def frames(source, detector, config, fps, stop, **kwargs):
            ready.wait(3)
            anchor = time.monotonic() - .4
            for i in range(12):
                yield anchor + i/30, np.zeros((96,128,3),dtype=np.uint8), [Person(.2,.1,.6,.8)]
            stop.wait(5)

        def chrome(prompt, run):
            self.assertEqual(run.consent['source'], 'self-test launch')
            self.assertEqual(run.consent['at'], self.app.desktop.launch_time)
            self.assertNotIn('pressed the mirror switch', prompt)
            self.assertTrue(self.app.desktop.photo.is_file())
            pdf = PdfWriter()
            pdf.add_blank_page(400,400)
            for i,url in enumerate(['https://example.org/mara.jpg', SOURCE]):
                pdf.add_annotation(0, Link(rect=(0, i*80, 160, i*80+60), url=url))
            pdf.write(self.app.desktop.report)
            return dict(status='downloaded', filename=self.app.desktop.report.name)

        self.camera.side_effect = frames
        worker.search.side_effect = chrome
        self.web.side_effect = None
        self.web.return_value = (SOURCE, f'<h1>{NAME}</h1><img alt="{NAME}" src="/mara.jpg"><p>{LINE}</p>'.encode())
        proof = dict(source=SOURCE, confidence='high', quote=NAME, linkage='Portrait', ambiguity='')
        self.stub('reveal_codex.read_source', return_value=dict(identity=dict(proof,name=NAME),
                  findings=[dict(proof,text=LINE,quote=LINE,category='project')]))
        self.stub('reveal_codex.discover', return_value={'identity':{'name':NAME},'findings':[]})
        screen = self.stream(FIRST)
        entry = self.event(screen)
        self.assertFalse(entry['chrome'])
        self.assertEqual(self.send('/camera', FIRST, **entry)[0], 200)
        self.assertFalse(self.app.desktop.photo.exists())
        worker.search.assert_not_called()
        ready.set()
        view = self.event(screen, 'facts')
        self.assertEqual(view,dict(visit=self.app.desktop.visit_id, name=NAME,facts=[LINE]))
        self.assertFalse(self.app.desktop.root.exists())
        self.assertEqual(self.send('/painted',FIRST,id=view['visit'])[0],200)
        self.assertEqual(self.send('/painted',SECOND,id=view['visit'],line=0)[0],400)
        self.assertEqual(self.send('/painted',FIRST,id=view['visit'],line=-1)[0],400)
        self.assertEqual(self.send('/painted',FIRST,id=view['visit'],line=0)[0],200)
        self.assertIn('firstFactPainted', self.app.current.timings)
        self.assertEqual(self.send('/start',FIRST,id=view['visit'],agreed=True,chrome=True)[0],400)
        worker.search.assert_called_once()
        self.assertTrue(self.app.consumed)
        self.job.assert_not_called()

    def test_hands_free_retires_if_two_people_enter(self):
        worker = self.hands_free()
        def frames(*args, **kwargs):
            yield time.monotonic(), np.zeros((96,128,3),dtype=np.uint8), [
                Person(.1,.1,.4,.8),Person(.55,.1,.4,.8)]
        self.camera.side_effect = frames
        screen = self.stream(FIRST)
        self.assertEqual(self.send('/camera',FIRST,**self.event(screen))[0],200)
        self.assertTrue(self.app.shutdown.wait(1))
        self.assertFalse(self.app.desktop.root.exists())
        worker.search.assert_not_called()

    def test_hands_free_arming_expires_without_capture(self):
        worker = self.hands_free()
        self.app.desktop.arrival_deadline = time.monotonic() - 1
        self.app.watch()
        self.assertTrue(self.app.shutdown.is_set())
        self.assertFalse(self.app.desktop.root.exists())
        worker.search.assert_not_called()
        self.camera.assert_not_called()

    def test_preparation_cannot_open_camera_before_browser_is_ready(self):
        self.serve('--live','--once','--desktop','--authorize-chrome-self-test','--detector',__file__)
        entered = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)
        worker = self.stub('mirror_desktop.AppServer').return_value
        worker.pending = None
        def prepare(*args):
            entered.set()
            release.wait(3)
            raise mirror.codex.JobError('Synthetic unavailable picker.')
        worker.finish_access.side_effect = prepare
        screen = self.stream(FIRST)
        self.assertEqual(self.send('/camera',FIRST,**self.event(screen))[0],200)
        self.assertTrue(entered.wait(1))
        self.assertEqual(self.app.camera_phase,'preparing')
        self.camera.assert_not_called()
        release.set()
        self.assertTrue(self.app.shutdown.wait(1))
        self.assertFalse(self.app.desktop.root.exists())
        self.camera.assert_not_called()

    def desktop_selection(self):
        self.serve('--live', '--once', '--desktop', '--detector', __file__)
        handoff = self.app.desktop
        # Isolate only the app-server transport. Test the real automatic
        # submission and disk watcher without operating Chrome.
        worker = self.stub('mirror_desktop.AppServer').return_value
        self.submitted = threading.Event()

        def browser(prompt, run):
            self.submitted.set()
            run.cancel.wait(5)
            return {'status': 'no_match'}

        worker.search.side_effect = browser
        handoff.prepare(self.app.args.browser_model, self.app.shutdown)
        worker.prepare.assert_called_once()
        worker.search.assert_not_called()
        self.assertEqual(handoff.root.stat().st_mode & 0o777, 0o700)
        self.assertFalse(handoff.photo.exists())
        self.camera.assert_not_called()
        self.assertFalse(self.app.current)
        self.anchor = time.monotonic() - .4

        def frames(source, detector, config, fps, stop, **kwargs):
            frame = np.zeros((96, 128, 3), dtype=np.uint8)
            # Move once to restart the stable observation window.
            yield self.anchor - .05, frame, [Person(.05, .1, .6, .8)]
            for i in range(12):
                yield self.anchor + i/30, frame, [Person(.2, .1, .6, .8)]
            stop.wait(6)

        self.camera.side_effect = frames
        screen = self.stream(FIRST)
        self.assertEqual(self.send('/camera', FIRST, **self.event(screen))[0], 200)
        self.assertEqual(self.phase(screen, 'selected')['visit'], handoff.visit_id)
        self.assertAlmostEqual(self.app.current.started, self.anchor, places=5)
        self.assertFalse(handoff.photo.exists())
        self.assertEqual(self.send('/start', SECOND, id=handoff.visit_id, agreed=True, chrome=True)[0], 400)
        self.assertFalse(handoff.photo.exists())
        return handoff, screen

    def test_automatic_desktop_job_uses_the_confirmed_download_name(self):
        handoff, screen = self.desktop_selection()
        self.assertFalse(list(handoff.root.iterdir()))
        run = self.app.current
        self.assertEqual(self.send('/start', FIRST, id=run.id, agreed=True)[0], 400)
        handoff.worker.search.assert_not_called()
        self.assertFalse(handoff.photo.exists())

        def chrome(prompt, current):
            self.assertIs(current, run)
            self.assertIn(str(handoff.photo), prompt)
            self.assertIn(str(handoff.report), prompt)
            self.assertTrue(handoff.photo.is_file())
            pdf = PdfWriter()
            pdf.add_blank_page(400, 400)
            pdf.add_annotation(0, Link(rect=(0, 0, 160, 60), url=SOURCE))
            pdf.write(self.root / 'Chrome report (2).pdf')
            return dict(status='downloaded', filename='Chrome report (2).pdf')

        self.web.side_effect = ValueError('Offline')
        handoff.worker.search.side_effect = chrome
        self.assertEqual(self.send('/start', FIRST, id=run.id, agreed=True, chrome=True)[0], 200)
        self.phase(screen, 'complete')
        self.assertTrue(run.pdf_hash)
        self.assertFalse(handoff.root.exists())
        self.assertEqual(self.send('/start', FIRST, id=run.id, agreed=True, chrome=True)[0], 400)
        handoff.worker.search.assert_called_once()
        self.job.assert_not_called()

    def test_desktop_worker_blocks_instead_of_replaying_a_search(self):
        handoff, screen = self.desktop_selection()
        dialog = self.stub('mirror_reveal.confirm', return_value=True)
        handoff.worker.search.side_effect = None
        handoff.worker.search.return_value = {'status':'terms'}
        self.assertEqual(self.send('/start', FIRST, id=handoff.visit_id, agreed=True, chrome=True)[0], 200)
        self.phase(screen, 'blocked')
        handoff.worker.search.assert_called_once()
        dialog.assert_not_called()
        self.web.assert_not_called()

    def test_desktop_visit_from_authorization_through_visible_name(self):
        handoff, screen = self.desktop_selection()
        other = self.stream(SECOND)
        self.assertEqual(self.event(other), {'phase': 'busy'})
        run = self.app.current
        payload = dict(id=run.id)
        self.assertEqual(self.send('/painted', FIRST, **payload)[0], 400)
        self.assertEqual(self.send('/start', FIRST, agreed=True, chrome=True, **payload)[0], 200)
        self.phase(screen, 'browser')
        self.assertTrue(self.submitted.wait(1))
        handoff.worker.search.assert_called_once()
        self.assertEqual(run.photos, [handoff.photo])
        self.assertEqual(handoff.photo.stat().st_mode & 0o777, 0o600)
        self.assertTrue(handoff.photo.read_bytes().startswith(b'\xff\xd8'))
        report = PdfWriter()
        report.add_blank_page(400, 400)
        for i, url in enumerate(['https://example.org/mara.jpg', SOURCE]):
            report.add_annotation(0, Link(rect=(0, 80*i, 160, 80*i + 60), url=url))
        wrong = self.root / 'wrong.pdf'
        report.write(wrong)
        partial = self.root / 'old.pdf'
        report.write(partial)
        os.utime(partial, (1, 1))
        partial.replace(handoff.report)
        self.assertFalse(run.cancel.wait(.08))
        handoff.report.unlink()
        handoff.report.symlink_to(wrong)
        self.assertFalse(run.cancel.wait(.08))
        handoff.report.unlink()
        handoff.report.write_bytes(b'%PDF-1.7\n')
        self.assertFalse(run.cancel.wait(.08))
        self.assertEqual(run.phase, 'browser')
        self.web.assert_not_called()
        self.web.side_effect = None
        self.web.return_value = (SOURCE, f'<h1>{NAME}</h1><img alt="{NAME}" src="/mara.jpg">'.encode())
        self.stub('reveal_codex.read_source', side_effect=ValueError('No other facts'))
        self.stub('reveal_codex.discover', return_value={'identity': {'name': NAME}, 'findings': []})
        report.write(handoff.report)
        self.assertEqual(self.event(screen, 'name')['name'], NAME)
        self.assertFalse(handoff.root.exists())
        self.assertTrue(handoff.report.exists())
        self.assertEqual(self.send('/painted', SECOND, **payload)[0], 400)
        self.assertEqual(self.send('/painted', FIRST, id='old')[0], 400)
        run.hide_for_absence(True)
        self.assertEqual(self.send('/painted', FIRST, **payload)[0], 400)
        self.assertIsNone(run.painted_ms)
        run.hide_for_absence(False)
        with patch('builtins.print') as printed:
            self.assertEqual(self.send('/painted', FIRST, **payload)[0], 200)
            first = run.painted_ms
            self.assertGreaterEqual(first, 400)
            self.assertEqual(self.send('/painted', FIRST, **payload)[0], 200)
            self.assertEqual(run.painted_ms, first)
            printed.assert_called_once()
            self.assertIn('PASS', printed.call_args.args[0])
            self.assertNotIn(NAME, printed.call_args.args[0])
        self.assertEqual(self.send('/leave', FIRST, **payload)[0], 200)
        self.assertTrue(self.app.shutdown.is_set())
        self.assertEqual(self.send('/painted', FIRST, **payload)[0], 400)
        self.web.assert_called_once()
        self.job.assert_not_called()

    def test_kpi_counts_wait_for_space_and_reports_a_miss(self):
        self.serve('--live', '--once', '--detector', __file__)
        run = self.app.current = Visit(steady_at=time.monotonic() - 45.1)
        self.app.owner = FIRST
        self.app.displays[FIRST] = object()
        run.name = NAME
        with patch('builtins.print') as printed:
            self.app.painted({'id':run.id}, FIRST)
            self.assertIn('MISS', printed.call_args.args[0])
        self.assertGreater(run.painted_ms, 45_000)

    def test_desktop_preexisting_report_cannot_trigger_a_search(self):
        handoff, screen = self.desktop_selection()
        handoff.report.write_bytes(b'%PDF-1.7\n%%EOF')
        self.assertEqual(self.send('/start', FIRST, id=handoff.visit_id, agreed=True, chrome=True)[0], 200)
        self.phase(screen, 'blocked')
        self.assertFalse(handoff.photo.exists())
        self.job.assert_not_called()
        self.web.assert_not_called()

    def test_desktop_cancellation_retires_request_and_photo(self):
        handoff, screen = self.desktop_selection()
        self.assertEqual(self.send('/start', FIRST, id=handoff.visit_id, agreed=True, chrome=True)[0], 200)
        self.phase(screen, 'browser')
        self.assertTrue(self.submitted.wait(1))
        handoff.worker.search.assert_called_once()
        self.assertTrue(handoff.photo.exists())
        self.assertEqual(self.send('/leave', FIRST, id=handoff.visit_id)[0], 200)
        self.assertFalse(handoff.root.exists())
        self.assertTrue(self.app.shutdown.is_set())
        self.assertIsNone(self.app.camera_stop)
        self.job.assert_not_called()

    def test_desktop_departure_before_space_cannot_transfer_request(self):
        self.serve('--live', '--once', '--desktop', '--detector', __file__)
        handoff = self.app.desktop
        leave = threading.Event()
        self.addCleanup(leave.set)

        def frames(source, detector, config, fps, stop, **kwargs):
            frame = np.zeros((96, 128, 3), dtype=np.uint8)
            person = Person(.2, .1, .6, .8)
            start = time.monotonic() - .4
            for i in range(12):
                yield start + i/30, frame, [person]
            leave.wait(4)
            for i in range(12, 100):
                yield start + i/30, frame, []
            yield start + 100/30, frame, [person]

        self.camera.side_effect = frames
        screen = self.stream(FIRST)
        entry = self.event(screen)
        self.assertEqual(self.send('/camera', FIRST, **entry)[0], 200)
        self.phase(screen, 'selected')
        run = self.app.current
        self.assertTrue(run.selected)
        self.assertFalse(handoff.photo.exists())
        leave.set()
        self.assertTrue(self.app.shutdown.wait(2))
        self.assertFalse(run.selected or run.consent or handoff.root.exists())
        self.assertIsNone(self.app.current)
        self.assertEqual(self.send('/start', FIRST, id=run.id, agreed=True)[0], 400)
        self.assertEqual(self.send('/camera', FIRST, **entry)[0], 400)
        self.job.assert_not_called()
        self.web.assert_not_called()

    def test_desktop_timeout_before_camera_open(self):
        self.serve('--live', '--once', '--desktop', '--detector', __file__)
        handoff = self.app.desktop
        handoff.expires = time.monotonic() - 1
        self.app.watch()
        self.assertTrue(self.app.shutdown.is_set())
        self.assertFalse(handoff.root.exists())
        self.camera.assert_not_called()

    def test_only_the_starting_window_can_see_or_clear_a_visit(self):
        self.serve()
        first, second = self.stream(FIRST), self.stream(SECOND)
        entry = self.event(first)
        self.assertEqual(self.event(second), entry)
        self.assertEqual(self.send('/start', FIRST, **entry)[0], 400)
        self.assertEqual(self.send('/start', '3' * 32, agreed=True, **entry)[0], 400)
        status, result = self.send('/start', FIRST, agreed=True, **entry)
        self.assertEqual(status, 200)
        self.assertEqual(self.send('/start', SECOND, agreed=True, **entry)[0], 400)
        self.assertEqual(self.event(first, 'name')['name'], NAME)
        self.assertEqual(self.event(second), {'phase': 'busy'})
        self.assertEqual(self.send('/leave', SECOND, id=result['visit'])[0], 400)
        self.assertEqual(self.send('/leave', FIRST, id=result['visit'])[0], 200)
        self.assertNotEqual(self.event(second, 'ready')['ready'], entry['ready'])
        self.assertEqual(self.send('/start', FIRST, agreed=True, **entry)[0], 400)
        self.camera.assert_not_called()
        self.job.assert_not_called()

    def test_a_spare_window_cannot_keep_a_disconnected_visit_alive(self):
        self.serve()
        owner, spare = self.stream(FIRST), self.stream(SECOND)
        entry = self.event(owner)
        self.event(spare)
        self.assertEqual(self.send('/start', FIRST, agreed=True, **entry)[0], 200)
        run = self.app.current
        self.event(owner, 'visit')
        owner.close()
        self.assertEqual(self.event(spare), {'phase': 'busy'})
        deadline = time.monotonic() + 4
        while FIRST in self.app.displays and time.monotonic() < deadline:
            time.sleep(.03)
        self.assertNotIn(FIRST, self.app.displays)
        self.app.last_display = time.monotonic() - 7
        self.assertEqual(self.event(spare), {'phase': 'busy'})
        mirror.background(self.app.watch)
        self.assertTrue(run.cancel.wait(1))
        self.assertEqual(run.screen(), {})

    def test_camera_report_name_fact_departure(self):
        self.serve('--live', '--detector', __file__)
        away, release = threading.Event(), threading.Event()
        gap, again = threading.Event(), threading.Event()
        self.addCleanup(away.set)
        self.addCleanup(release.set)
        self.addCleanup(again.set)
        handoffs = []

        def frames(source, detector, config, fps, stop, **kwargs):
            frame = np.zeros((120, 160, 3), dtype=np.uint8)
            for i in range(46):
                yield i / 10, frame, [Person(.1, .1, .8, .8)]
            away.wait(5)
            for i in range(46, 146):
                yield i / 10, frame, []
            gap.set()
            release.wait(5)
            yield 14.6, frame, []
            again.wait(5)
            for i in range(147, 158):
                yield i / 10, frame, [Person(.1, .1, .8, .8)]
            stop.wait(5)

        def browser(run, *args):
            image, = run.photos
            handoffs.append((run.consent.get('search'), image))
            report = PdfWriter()
            report.add_blank_page(400, 400)
            for i, url in enumerate(['https://example.org/mara.jpg', SOURCE]):
                report.add_annotation(0, Link(rect=(0, i * 80, 160, i * 80 + 60), url=url))
            pdf = self.root / f'mirror-{run.id}.pdf'
            report.write(pdf)
            return dict(status='downloaded', filename=pdf.name)

        facts_ready = threading.Event()
        self.addCleanup(facts_ready.set)

        def read(page, *args, **kwargs):
            facts_ready.wait(5)
            proof = dict(source=page.url, confidence='high', quote=NAME, linkage='Portrait', ambiguity='')
            fact = dict(proof, text=LINE, quote=LINE, category='project')
            return dict(identity=dict(proof, name=NAME), findings=[
                fact, dict(fact, text='Built 42 harps.'), dict(fact, quote='Absent from the page.')])

        self.camera.side_effect = frames
        self.web.side_effect = None
        self.web.return_value = (SOURCE, f'<h1>{NAME}</h1><img alt="{NAME}" src="/mara.jpg"><p>{LINE}</p>'.encode())
        chrome = self.stub('reveal_codex.browser', side_effect=browser)
        self.stub('reveal_codex.read_source', side_effect=read)
        swarm = self.stub('reveal_codex.discover', return_value={'identity': {'name': NAME}, 'findings': []})
        screen = self.stream(FIRST)
        entry = self.event(screen)
        self.camera.assert_not_called()
        self.assertEqual(self.send('/camera', FIRST, **entry)[0], 200)
        selected = self.phase(screen, 'selected')
        chrome.assert_not_called()
        self.assertFalse(self.app.current.consent)
        self.assertEqual(self.send('/start', FIRST, id=selected['visit'])[0], 400)
        self.assertEqual(self.send('/start', FIRST, id='stale', agreed=True)[0], 400)
        status, start = self.send('/start', FIRST, id=selected['visit'], agreed=True)
        self.assertEqual(status, 200)
        run = self.app.current
        self.assertEqual(self.event(screen, 'name'), {**start, 'name': NAME, 'facts': []})
        self.assertEqual(len(handoffs), 1)
        agreed, image = handoffs[0]
        self.assertTrue(agreed)
        self.assertFalse(image.exists())
        facts_ready.set()
        self.assertEqual(self.event(screen, 'facts'), {**start, 'name': NAME, 'facts': [LINE]})
        away.set()
        self.assertTrue(gap.wait(1))
        self.assertEqual(run.screen(), {**start, 'name': NAME, 'facts': [LINE]})
        self.assertFalse(run.cancel.is_set())
        release.set()
        self.phase(screen, 'position')
        self.assertTrue(run.cancel.is_set())
        self.assertEqual(run.screen(), {})
        self.assertEqual(len(handoffs), 1)
        again.set()
        selected = self.phase(screen, 'selected')
        self.assertNotEqual(selected['visit'], start['visit'])
        self.assertEqual(len(handoffs), 1)
        self.assertNotIn('name', selected)
        swarm.reset_mock()
        self.assertEqual(self.send('/start', FIRST, id=selected['visit'], agreed=True)[0], 200)
        second = self.app.current
        self.assertEqual(self.event(screen, 'name'), dict(visit=second.id, name=NAME, facts=[LINE], flash=1))
        self.assertEqual(len(handoffs), 2)
        with second.changed:
            self.assertTrue(second.changed.wait_for(lambda: not second.research.jobs, timeout=2))
            self.assertEqual(second.phase, 'research')
        self.assertEqual(swarm.call_count, 8)
        self.assertTrue(all(LINE in str(call.args[1]) for call in swarm.call_args_list))
        self.job.assert_not_called()

    def test_return_requires_confirmed_name_and_shared_source(self):
        history = ShownFacts()
        def search(url, name=NAME):
            run = Visit(history=history)
            page = Page(url, name, (name,), (name,))
            run.identify(name, dict(source=url, quote=name), page)
            run.finding(name, dict(text=LINE, category='project'), dict(quote=LINE), True)
            return run
        first = search(SOURCE)
        first.sent(first.screen()['facts'])
        first.stop()
        self.assertEqual(search(SOURCE + '-other').screen()['facts'], [LINE])
        self.assertEqual(search(SOURCE, 'Someone Else').screen()['facts'], [LINE])
        second = search(SOURCE)
        self.assertEqual(second.screen()['facts'], [])
        fresh = 'Recorded the sound of rain on the harp.'
        second.finding(NAME, dict(text=fresh, category='project'), dict(quote=fresh), True)
        self.assertEqual(second.screen()['facts'], [fresh])
        second.stop()  # The second line never reached the screen.
        third = search(SOURCE)
        third.finding(NAME, dict(text=fresh, category='project'), dict(quote=fresh), True)
        self.assertEqual(third.screen()['facts'], [fresh])

    def test_stills_get_new_permission_and_report_before_replaying_the_same_name(self):
        first, second = self.root / 'a.jpg', self.root / 'b.jpg'
        first.write_bytes(b'\xff\xd8\xffone\xff\xd9')
        second.write_bytes(b'\xff\xd8\xfftwo\xff\xd9')
        browser = self.stub('mirror_playwright.SessionBrowser').return_value
        native = self.stub('reveal_codex.browser', side_effect=AssertionError('No agent fallback'))
        uploaded = []

        def search(run):
            self.assertTrue(run.consent['chrome'] and run.consent['publicReveal'] and run.consent['search'])
            photo, = run.photos
            uploaded.append(photo.read_bytes())
            self.assertEqual(photo.parent, Path(run.scratch.name).resolve())
            pdf = PdfWriter()
            pdf.add_blank_page(400, 400)
            pdf.add_annotation(0, Link(rect=(0, 0, 160, 60), url=SOURCE))
            path = self.root / f'mirror-{run.id}.pdf'
            pdf.write(path)
            return dict(status='downloaded', filename=path.name)

        browser.search.side_effect = search
        self.web.side_effect = None
        self.web.return_value = (SOURCE, f'<h1>{NAME}</h1><p>{LINE}</p>'.encode())
        proof = dict(source=SOURCE, confidence='high', quote=NAME, linkage='Profile', ambiguity='')
        self.stub('reveal_codex.read_source', return_value=dict(identity=dict(proof, name=NAME),
                  findings=[dict(proof, text=LINE, quote=LINE, category='project')]))
        self.stub('reveal_codex.discover', return_value={'identity': {'name': NAME}, 'findings': []})
        self.serve('--live', '--playwright', '--stills', str(first), str(second))
        screen = self.stream(FIRST)
        first_key = self.event(screen)
        self.assertTrue(first_key.pop('chrome'))
        self.assertEqual(self.send('/start', FIRST, agreed=True, **first_key)[0], 400)
        self.assertEqual(self.send('/start', FIRST, agreed=True, chrome=True, **first_key)[0], 200)
        view = self.event(screen, 'facts')
        self.assertEqual(view['facts'], [LINE])
        self.assertNotIn('flash', view)
        self.assertEqual(self.send('/leave', FIRST, id=view['visit'])[0], 200)
        new = self.event(screen, 'ready')
        self.assertEqual(len(uploaded), 1)
        self.assertEqual(self.send('/start', FIRST, agreed=True, chrome=True, **first_key)[0], 400)
        self.assertEqual(self.send('/start', FIRST, agreed=True, **new)[0], 200)
        restored = self.event(screen, 'name')
        self.assertEqual(restored['facts'], [LINE])
        self.assertEqual(restored['flash'], 1)
        self.assertNotEqual(view['visit'], restored['visit'])
        self.assertEqual(uploaded, [first.read_bytes(), second.read_bytes()])
        self.assertEqual(self.send('/leave', FIRST, id=restored['visit'])[0], 200)
        self.phase(screen, 'finished')
        self.camera.assert_not_called()
        native.assert_not_called()


if __name__ == '__main__':
    unittest.main()
