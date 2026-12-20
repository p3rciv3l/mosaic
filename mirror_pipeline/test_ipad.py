"""Wireless rehearsal checks with generated video and no camera, search or GitHub request."""
import asyncio
import json
from pathlib import Path
import tempfile
import time
import threading
import unittest
from unittest.mock import Mock, patch

from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription, VideoStreamTrack
from cryptography.exceptions import InvalidTag
import numpy as np

from mirror_ipad import Station, WirelessVisit, WirelessFrames, code_for, seal, unseal
from mirror_reveal import Installation, settings
from reveal_research import Visit


class WirelessTests(unittest.TestCase):
    def test_qr_mode_matches_the_receiver_and_keeps_pairing_key_out_of_query(self):
        for live, diagnostic, preview, mode in [
                (False, False, False, 'camera-demo'), (True, False, False, 'live'),
                (True, False, True, 'live'), (False, True, False, 'local')]:
            station = Station('192.168.1.20', diagnostic, Mock() if live else None, preview)
            self.assertIn('&mode=' + mode, station.site)
            self.assertEqual('&preview=1' in station.site, preview)
            self.assertNotIn(station.code, station.site)

    def test_only_the_current_code_and_direction_can_open_a_pairing_message(self):
        code = code_for('192.168.1.30')
        message = seal(code, 'wireless test', b'offer')
        self.assertEqual(unseal(code, message, b'offer'), 'wireless test')
        with self.assertRaises(InvalidTag):
            unseal(code, message, b'answer')
        with self.assertRaises(InvalidTag):
            unseal(code_for('192.168.1.30'), message, b'offer')

    def test_slow_reader_skips_backlog_and_close_discards_last_frame(self):
        source = WirelessFrames()
        for n in range(5):
            source.push(np.full((4, 5, 3), n))
        self.assertEqual(source.read()[1][0, 0, 0], 4)
        self.assertEqual(source.overwritten, 4)
        source.push(np.ones((4, 5, 3)))
        source.close()
        with self.assertRaises(RuntimeError):
            source.read(timeout=.01)


class PeerTests(unittest.IsolatedAsyncioTestCase):
    def receiver(self):
        with patch('mirror_reveal.DEFAULT_MODEL', Path(__file__)), patch('mirror_reveal.FACE_MODEL', Path(__file__)):
            receiver = WirelessVisit()
        self.addAsyncCleanup(receiver.close)
        return receiver

    async def test_revised_name_needs_its_own_display_acknowledgment(self):
        receiver = self.receiver()
        app = receiver.app
        app.displays[receiver.display] = object()
        run = Visit(demo=True)
        app.activate(run, receiver.display)
        run.name = 'Mara Vale'
        receiver.display_view(run)
        def confirm(revision):
            receiver.message(json.dumps(dict(action='painted', id=run.id, revision=revision)))
            receiver.display_view(run)
        confirm(0)
        self.assertEqual(receiver.status, 'Fictional reveal')
        run.name, run.revision = 'Elio Drake', 1
        confirm(0)
        self.assertEqual(receiver.status, 'sending')
        self.assertIsNone(receiver.painted)
        confirm(1)
        self.assertEqual(receiver.status, 'Fictional reveal')
        self.assertIsNotNone(receiver.painted)

    async def test_fresh_arrival_does_not_inherit_old_display_confirmation(self):
        receiver = self.receiver()
        run = Visit(demo=True)
        run.name = 'Mara Vale'
        run.painted_ms = 87
        receiver.display_view(run)
        self.assertEqual(receiver.painted, 87)
        receiver.app.camera_phase = 'position'
        receiver.display_view(None)
        self.assertIsNone(receiver.painted)
        self.assertFalse(receiver.last_outcome)

    async def test_decode_failure_releases_the_live_station(self):
        receiver = self.receiver()
        station = Station('192.168.1.20', live_app=receiver.app)
        station.visit = receiver
        class BrokenTrack:
            async def recv(self):
                raise RuntimeError('Synthetic decode error')
        receiver.video = asyncio.create_task(receiver.receive(BrokenTrack()))
        await asyncio.wait_for(receiver.done.wait(), 1)
        await station.finish(receiver)
        self.assertTrue(station.finished.is_set())
        self.assertIsNone(station.visit)
        self.assertEqual(receiver.peer.connectionState, 'closed')

    async def test_pairing_announces_the_mac_preview_choice(self):
        for preview in (True, False):
            receiver = self.receiver()
            receiver.preview = preview
            receiver.channel = Mock(readyState='open')
            receiver.channel.send.side_effect = lambda message, event=receiver.done: event.set()
            receiver.frames.push(np.zeros((20, 20, 3), dtype=np.uint8))
            await asyncio.wait_for(receiver.run(), 1)
            paired = json.loads(receiver.channel.send.call_args.args[0])
            self.assertEqual(paired['phase'], 'paired')
            self.assertIs(paired.get('preview'), preview)

    async def test_live_start_waits_ten_seconds_discards_setup_video_and_keeps_pinging(self):
        for preview in (True, False):
            receiver = self.receiver()
            app = receiver.app
            app.args.live, app.args.mode = True, 'live'
            receiver.preview = preview
            ch = receiver.channel = Mock(readyState='open', bufferedAmount=0)
            start = receiver.created + 179
            frame = np.zeros((20, 20, 3), dtype=np.uint8)
            ticks = iter([*range(1, 10), 9.999, 10])
            async def step(_):
                if receiver.started:
                    self.assertEqual(clock.monotonic(), start+10)
                    self.assertIsNone(receiver.frames.slot)
                    receiver.done.set()
                    return
                self.assertIsNone(app.camera_stop)
                clock.monotonic.return_value = start + next(ticks)
                receiver.frames.push(frame)
                receiver.message('{"action":"ping"}')
                receiver.message('{"action":"ready","mode":"live-verbal-v2"}')
            with (patch('mirror_ipad.time') as clock, patch('mirror_ipad.asyncio.sleep', step),
                  patch('mirror_reveal.background') as launch):
                clock.monotonic.return_value = start
                receiver.frames.push(frame)
                receiver.message('{"action":"ping"}')
                receiver.message('{"action":"ready","mode":"live-verbal-v2"}')
                await receiver.run()
            self.assertTrue(receiver.started)
            launch.assert_called_once()
            messages = [json.loads(call.args[0]) for call in ch.send.call_args_list]
            self.assertGreaterEqual(sum(m.get('phase') == 'paired' for m in messages), 10)
            waits = [m['diagnostics']['remaining'] for m in messages if
                     m.get('diagnostics', {}).get('status') == 'starting']
            self.assertEqual(waits, list(range(10, 0, -1)) if preview else [])

    async def test_disconnect_during_countdown_cancels_start(self):
        receiver = self.receiver()
        receiver.app.args.live = True
        receiver.channel = Mock(readyState='open', bufferedAmount=0)
        receiver.channel.send.side_effect = lambda _: receiver.message('{"action":"stop"}')
        receiver.frames.push(np.zeros((20, 20, 3), dtype=np.uint8))
        receiver.message('{"action":"ready","mode":"live-verbal-v2"}')
        with patch('mirror_reveal.background') as launch:
            await receiver.run()
            launch.assert_not_called()
        self.assertFalse(receiver.started)

    async def test_wifi_gaps_pause_then_recover_or_timeout_at_thirty_seconds(self):
        for cause in ('video','ping'):
            receiver = self.receiver()
            app = receiver.app
            receiver.ready = receiver.started = True
            receiver.channel = Mock(readyState='open', bufferedAmount=0)
            receiver.frames.push(np.zeros((20, 20, 3), dtype=np.uint8))
            app.camera_stop = threading.Event()
            start = receiver.created
            def gap(seconds):
                receiver.last_ping = app.last_display = start - (seconds if cause == 'ping' else 0)
                app.last_frame = start - (seconds if cause == 'video' else 0)
            stages = []
            pauses = iter([0, 30])
            async def step(_):
                stages.append(receiver.status)
                gap(next(pauses))
            gap(29.99)
            app.camera_phase = 'position'
            with patch('mirror_reveal.time') as watch_clock, patch.object(app.shutdown, 'wait', side_effect=[False, True]):
                watch_clock.monotonic.return_value = start
                app.watch()
                self.assertIsNotNone(app.camera_stop)
            with patch('mirror_ipad.time') as clock, patch('mirror_ipad.asyncio.sleep', step):
                clock.monotonic.return_value = start
                await receiver.run()
            self.assertEqual(stages, ['stalled', 'position'])
            self.assertIn('30', receiver.disconnect_reason)
            self.assertIn(cause, receiver.disconnect_reason.lower())

    async def test_three_second_retry_countdown_and_departure(self):
        receiver = self.receiver()
        app = receiver.app
        app.args.live = True
        run = Visit()
        app.activate(run, receiver.display)
        run.timings['searchStarted'] = 1
        with patch('mirror_reveal.time') as clock, patch('mirror_ipad.time', clock):
            start = run.started + 2.125
            clock.monotonic.return_value = start
            app.finish_attempt(run, 'no_match')
            for elapsed, remaining in [(0, 3), (1, 2), (2.999, 1), (3, 0)]:
                clock.monotonic.return_value = start + elapsed
                self.assertEqual(receiver.display_view(run)['phase'], 'retrying')
                self.assertEqual(receiver.status, 'retrying' if remaining else 'recapturing')
                self.assertEqual(receiver.diagnostics()['remaining'], remaining)
        app.end(run)
        run = Visit()
        app.activate(run, receiver.display)
        app.finish_attempt(run, 'poor_quality')
        self.assertTrue(receiver.retry.is_set())
        app.end(run)
        self.assertFalse(receiver.retry.is_set())
        app.finish_attempt(run, 'no_match')
        self.assertFalse(receiver.retry.is_set())

    async def test_completed_report_without_a_person_retries_even_with_an_exact_image(self):
        from benchmark_research import report, NAME, PROFILE
        from test_source_recovery import CLUB, PAGE, EMPTY
        receiver = self.receiver()
        app = receiver.app
        app.args.live, app.args.mode = True, 'live'
        # A failed page, an exact image with no credit, an empty source list,
        # then a real credit. Only that credit can end the search.
        with (patch('reveal_codex.find_sources', return_value=[]),
              patch('reveal_codex.review_sources', return_value=dict(
                  name=NAME, quote=NAME, source=PROFILE, confidence='high',
                  ambiguity='', linkage='Exact credit')) as review,
              patch('reveal_codex.read_source', return_value=dict(EMPTY, identity=EMPTY, findings=[])),
              patch('reveal_codex.discover', return_value=dict(identity=dict(name=NAME), findings=[])),
              patch('reveal_sources.get_html', side_effect=[ValueError('rejected'), (CLUB, PAGE),
                    (PROFILE, f'<h1>{NAME}</h1><img src="/portrait.jpg" alt="{NAME}">'.encode())])):
            for i, url in enumerate([CLUB, CLUB, 'https://example.org/empty.jpg', PROFILE], 1):
                app.attempt = i
                run = Visit()
                run.consent = dict(publicReveal=True)
                run.timings.update(searchStarted=1, reportRequested=2, pdfReady=3)
                app.activate(run, receiver.display)
                app.report(run, report([url]))
                with run.changed:
                    self.assertTrue(run.changed.wait_for(lambda: run.phase in ('retrying','blocked','complete')
                                                         or run.name, timeout=2))
                view = receiver.display_view(run)
                self.assertNotIn('sourceTitle', view)
                if i < 4:
                    self.assertEqual(view['phase'], 'retrying')
                    self.assertEqual(receiver.diagnostics()['remaining'], 3)
                    self.assertTrue(receiver.retry.is_set())
                    self.assertFalse(receiver.frames.failed_visit)
                else:
                    with run.changed:
                        self.assertTrue(run.changed.wait_for(lambda: 'astraReviewed' in run.timings, timeout=2))
                    # A failed read may settle before its background review starts.
                    self.assertIn(review.call_count, (1, 2))
                    self.assertEqual(review.call_args.args[2], 'gpt-6.3-astra')
                    self.assertEqual(view['name'], NAME)
                    self.assertFalse(receiver.retry.is_set())
                    self.assertFalse(receiver.frames.failed_visit)
                app.end(run)

    async def test_final_technical_timeout_does_not_claim_an_unsuccessful_search(self):
        receiver = self.receiver()
        for reason in ('picker_timeout', 'start_timeout'):
            run = Visit()
            run.status('exhausted', reason)
            self.assertEqual(receiver.display_view(run)['phase'], 'blocked')
            self.assertEqual(receiver.status, 'blocked')
            self.assertEqual(run.phase, 'exhausted')
        run = Visit()
        run.timings.update(firstSource=1, firstNameRead=2, firstWorkRead=3)
        run.status('exhausted', 'unresolved')
        self.assertEqual(receiver.display_view(run)['phase'], 'blocked')
        run = Visit()
        run.source_issue = 'publisher HTTP 403'
        run.timings.update(firstSource=1, firstNameRead=2, firstNameResponse=3)
        run.status('exhausted', 'unresolved')
        self.assertEqual(receiver.display_view(run)['phase'], 'exhausted')

    async def test_final_source_failure_waits_for_next_person(self):
        from benchmark_research import report
        receiver = self.receiver()
        app = receiver.app
        app.args.live, app.args.mode = True, 'live'
        app.attempt = 4
        run = Visit()
        run.consent = dict(publicReveal=True)
        run.timings.update(searchStarted=1, reportRequested=2, pdfReady=3)
        app.activate(run, receiver.display)
        with (patch('reveal_codex.find_sources', return_value=[]),
              patch('reveal_sources.get_html', side_effect=ValueError('offline'))):
            app.report(run, report(['https://example.org/one','https://example.org/two']))
            with run.changed:
                self.assertTrue(run.changed.wait_for(lambda: 'researchComplete' in run.timings, timeout=2))
        self.assertEqual(receiver.display_view(run)['phase'], 'blocked')
        self.assertFalse(receiver.retry.is_set())
        self.assertFalse(receiver.frames.failed_visit)
        app.finished_at, app.last_display = 100, 145
        with patch('mirror_reveal.time') as clock, patch.object(app.shutdown, 'wait', side_effect=[False, True]):
            clock.monotonic.return_value = 145
            app.watch()
        self.assertIs(app.current, run)
        app.end(run)

    async def test_failed_session_cleanup_still_disconnects_the_ipad(self):
        receiver = self.receiver()
        station = Station('192.168.1.20', live_app=receiver.app)
        station.visit = receiver
        with patch.object(receiver.app, 'close', side_effect=OSError('Synthetic cleanup error')):
            with self.assertRaises(OSError):
                await station.finish(receiver)
        self.assertTrue(station.finished.is_set())
        self.assertIsNone(station.visit)
        self.assertTrue(receiver.frames.closed)
        self.assertEqual(receiver.peer.connectionState, 'closed')

    async def test_ipad_reconnect_keeps_one_chrome_attachment_and_requires_a_fresh_match(self):
        from test_return_visits import credit, finding, LINE
        with (tempfile.TemporaryDirectory() as folder, patch('mirror_reveal.FACE_MODEL', Path(__file__)),
              patch('mirror_playwright.SessionBrowser') as browser):
            app = Installation(settings(['--source', 'ipad', '--live', '--playwright',
                                         '--downloads', folder, '--detector', __file__]))
            self.addCleanup(app.close)
            app.session.prepare(app.shutdown)
            station = Station('192.168.1.20', live_app=app)
            first = station.visit = WirelessVisit(live_app=app)
            old_code = station.code
            app.camera_stop = threading.Event()
            app.displays[first.display] = object()
            app.args.snapshot = first.snapshot
            app.attempt = 3
            run = Visit(history=app.history)
            run.consent = dict(search=True, publicReveal=True)
            app.activate(run, first.display)
            credit(run)
            finding(run, LINE)
            run.sent([LINE])
            await station.finish(first)
            self.assertTrue(run.cancel.is_set())
            self.assertIsNone(app.current)
            self.assertFalse(app.displays)
            self.assertIsNone(app.owner)
            self.assertTrue(first.frames.closed)
            self.assertFalse(app.shutdown.is_set())
            self.assertFalse(station.finished.is_set())
            self.assertNotEqual(station.code, old_code)
            self.assertIsNone(getattr(app.args, 'snapshot', None))
            app.session.close.assert_not_called()
            second = station.visit = WirelessVisit(live_app=app)
            self.assertFalse(second.ready or second.started or second.retry.is_set())
            self.assertEqual(app.attempt, 1)
            first.message('{"action":"ready","mode":"live-verbal-v2"}')
            self.assertFalse(first.ready or second.ready)
            app.camera_stop = threading.Event()
            app.displays[second.display] = object()
            new = Visit(history=app.history)
            new.consent = dict(search=True, publicReveal=True)
            app.activate(new, second.display)
            self.assertNotIn('name', second.display_view(new))
            credit(new)
            self.assertEqual(second.display_view(new)['facts'], [LINE])
            self.assertEqual(second.display_view(new)['flash'], 1)
            self.assertEqual(station.status()['restored'], 1)
            await station.finish(second)
            browser.assert_called_once()
            app.session.prepare.assert_called_once()
            app.session.close.assert_not_called()
            await station.shutdown(None)
            app.close()
            self.assertTrue(app.shutdown.is_set())
            self.assertFalse(app.history.saved)
            app.session.close.assert_called_once()

    async def test_search_timeout_and_stage_times_stay_visible_until_next_arrival(self):
        receiver = self.receiver()
        run = Visit()
        run.status('browser')
        run.timings.update(pickerRequested=.65, unrelated=1)
        receiver.display_view(run)
        self.assertEqual(receiver.status, 'opening_picker')
        run.timings.update(fileSelected=1.16)
        receiver.display_view(run)
        self.assertEqual(receiver.status, 'uploaded')
        run.timings.update(startTimedOut=16.17)
        run.status('start_timeout')
        view = receiver.display_view(run)
        self.assertNotIn('timings', view)
        receiver.app.camera_phase = 'wait_clear'
        receiver.display_view(None)
        self.assertEqual(receiver.status, 'start_timeout')
        self.assertEqual(receiver.timings, dict(pickerRequested=.65, fileSelected=1.16, startTimedOut=16.17))
        receiver.display_view(Visit())
        self.assertEqual(receiver.timings, {})

    async def test_four_fresh_attempts_then_wait_for_departure(self):
        for first in ('poor_quality', 'picker_timeout', 'start_timeout', 'no_match'):
            with self.subTest(first=first):
                await self.check_four_attempts(first)

    async def test_video_gap_discards_prior_photos_and_operator_hint(self):
        await self.check_four_attempts('no_match', gap_after=2)

    async def check_four_attempts(self, first, gap_after=None):
        with (patch('mirror_reveal.FACE_MODEL', Path(__file__)),
              patch('mirror_playwright.SessionBrowser'), tempfile.TemporaryDirectory() as folder):
            app = Installation(settings(['--source', 'ipad', '--live', '--playwright',
                                         '--downloads', folder, '--detector', __file__]))
            receiver = WirelessVisit(live_app=app, preview=True)
            self.addAsyncCleanup(receiver.close)
            app.displays[receiver.display] = object()
            app.owner = receiver.display
            receiver.ready = receiver.started = True
            stop = app.camera_stop = threading.Event()
            app.last_frame = time.monotonic()
            watcher = threading.Thread(target=app.watch, daemon=True)
            watcher.start()
            recorded = []
            errors = []
            def simulate(args, stopped, update):
                try:
                    for i, outcome in enumerate((first, 'no_match', 'poor_quality', 'no_match'), 1):
                        update('selected' if i == 1 else 'retake', [bytes([i])], 250, time.monotonic()-.25)
                        run = app.current
                        recorded.append(run.id)
                        self.assertEqual(app.attempt, i)
                        cutoff = gap_after if gap_after and i > gap_after else 0
                        self.assertEqual(run.frames, tuple(bytes([n]) for n in range(i, cutoff, -1)))
                        if i == 1:
                            run.hint = 'Fictional exhibit'
                        self.assertEqual(run.hint, '' if cutoff else 'Fictional exhibit')
                        self.assertEqual(app.args.clear_after, 3)
                        self.assertEqual(receiver.diagnostics()['attempt'], max(1, i-1))
                        self.assertFalse(receiver.retry.is_set())
                        receiver.submit(run, time.monotonic())
                        receiver.display_view(run)
                        self.assertEqual(receiver.diagnostics()['attempt'], i)
                        self.assertEqual(run.phase, 'intake')
                        run.status('browser')
                        run.scratch = tempfile.TemporaryDirectory(dir=folder)
                        photo = Path(run.scratch.name) / 'frame.jpg'
                        photo.write_bytes(b'synthetic')
                        run.photos, run.hashes = [photo], ['synthetic']
                        if outcome == 'no_match':
                            run.timings['searchStarted'] = 1
                        if outcome.endswith('_timeout'):
                            run.timings['pickerTimedOut' if outcome == 'picker_timeout' else 'startTimedOut'] = 2
                            app.fail(run, TimeoutError())
                        else:
                            app.session.search.return_value = {'status': outcome}
                            app.chrome(run)
                        self.assertFalse(photo.exists())
                        self.assertEqual((run.photos, run.hashes), ([], []))
                        if i < 4:
                            self.assertEqual(run.phase, 'retrying')
                            self.assertTrue(receiver.retry.is_set())
                            receiver.display_view(run)
                            self.assertEqual(receiver.status, 'retrying')
                            self.assertEqual(receiver.remaining, 3)
                            update('retake', [b'early'], 250, time.monotonic()-.25)
                            self.assertIs(app.current, run)
                            if i == gap_after:
                                update('uncertain')
                            clock.return_value += 3.25
                            receiver.last_ping = time.monotonic()
                            receiver.display_view(run)
                            self.assertEqual(receiver.status, 'recapturing')
                            self.assertEqual(receiver.diagnostics()['retryReason'], outcome)
                    self.assertEqual(run.phase, 'exhausted')
                    self.assertFalse(run.frames)
                    receiver.display_view(run)
                    self.assertTrue(receiver.frames.failed_visit)
                    self.assertFalse(receiver.retry.is_set())
                    update('retake', [b'bad'], 250, time.monotonic()-.25)
                    self.assertIs(app.current, run)
                    self.assertEqual(receiver.visit_count, 1)
                    update('cleared')
                    update('selected', [b'fresh'], 250, time.monotonic()-.25)
                    self.assertEqual(app.current.frames, (b'fresh',))
                    receiver.submit(app.current, time.monotonic())
                    receiver.display_view(app.current)
                    self.assertFalse(receiver.frames.failed_visit)
                    self.assertEqual(app.attempt, 1)
                    self.assertEqual(receiver.visit_count, 2)
                except Exception as exc:
                    errors.append(exc)
            try:
                with (patch('mirror_reveal.follow', side_effect=simulate), patch('mirror_reveal.background'),
                      patch('time.monotonic', return_value=app.last_frame) as clock):
                    app.camera(stop)
            finally:
                app.shutdown.set()
                watcher.join(1)
            if errors:
                raise errors[0]
            self.assertEqual(len(set(recorded)), 4)
            self.assertEqual(receiver.submissions, 5)

    async def test_uncertain_search_or_report_failure_never_schedules_a_retake(self):
        receiver = self.receiver()
        app = receiver.app
        app.args.live = True
        for timings, status in [({}, 'blocked'), ({'searchStarted': 1}, 'poor_quality'),
                                ({'searchStarted': 1, 'reportRequested': 2}, 'no_match')]:
            run = Visit()
            run.timings.update(timings)
            run.status('browser')
            if status == 'blocked':
                app.fail(run, TimeoutError())
            else:
                app.finish_attempt(run, status)
            self.assertEqual(run.phase, 'blocked')
            self.assertNotIn('retryQueued', run.timings)
            self.assertFalse(receiver.retry.is_set())

    async def test_only_requested_still_chunks_join_in_channel_order(self):
        receiver = self.receiver()
        receiver.channel = Mock(readyState='open')
        def reply(request):
            nonce = json.loads(request)['still'].encode()
            receiver.message(b'x'*16 + b'\x01old')
            receiver.message(nonce + b'\x00first')
            receiver.message(nonce + b'\x01last')
            receiver.message(nonce + b'\x01duplicate')
        receiver.channel.send.side_effect = reply
        self.assertEqual(await receiver.camera_frame(), b'firstlast')
        self.assertIsNone(receiver.pending)

    async def test_display_claim_only_after_paint_and_no_success_on_interruption(self):
        receiver = self.receiver()
        run = Visit(demo=True)
        run.name = 'Mara Vale'
        receiver.display_view(run)
        self.assertEqual(receiver.status, 'sending')
        receiver.monitor('handoff', .7, 1)
        self.assertNotIn('name',receiver.display_view(run))
        self.assertFalse(run.cancel.is_set())
        self.assertFalse(run.hidden)
        receiver.monitor(None, 0, 1)
        run.painted_ms = 506
        receiver.display_view(run)
        self.assertEqual(receiver.status, 'Fictional reveal')
        other = Visit(demo=True)
        other.status('blocked')
        receiver.display_view(other)
        receiver.app.camera_phase = 'wait_clear'
        receiver.display_view(None)
        self.assertEqual(receiver.status, 'blocked')
        self.assertIsNone(receiver.painted)

    async def test_fictional_reveal_paint_and_disconnect_across_real_webrtc(self):
        class Pattern(VideoStreamTrack):
            async def recv(self):
                frame = await super().recv()
                frame.planes[0].update(bytes(range(256)) * (frame.planes[0].buffer_size // 256))
                return frame

        with patch('mirror_reveal.DEFAULT_MODEL', Path(__file__)), patch('mirror_reveal.FACE_MODEL', Path(__file__)):
            receiver = WirelessVisit()
        sender = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        sender.addTrack(Pattern())
        channel = sender.createDataChannel('mosaic')
        revealed = asyncio.Event()
        views = []

        @channel.on('message')
        def message(raw):
            view = json.loads(raw)
            views.append(view)
            channel.send(json.dumps({'action': 'ping'}))
            if view.get('phase') == 'paired':
                channel.send(json.dumps({'action': 'ready', 'mode': 'rehearsal'}))
            if view.get('name'):
                channel.send(json.dumps({'action': 'painted', 'id': view['visit']}))
                revealed.set()

        task = None
        with patch('mirror_live.FaceDetector') as faces, patch('mirror_foreground.PersonDetector'):
            faces.return_value.rectangles.return_value = [dict(x=.1, y=.1, w=.6, h=.6)]
            try:
                await sender.setLocalDescription(await sender.createOffer())
                sdp = await receiver.answer(sender.localDescription.sdp)
                await sender.setRemoteDescription(RTCSessionDescription(sdp, 'answer'))
                task = asyncio.create_task(receiver.run())
                await asyncio.wait_for(revealed.wait(), 8)
                self.assertEqual(views[-1]['name'], 'Mara Vale')
                self.assertEqual(len(views[-1]['facts']), 5)
                run = receiver.app.current
                self.assertTrue(run.demo)
                self.assertFalse(run.selected)
                for _ in range(50):
                    if run.painted_ms is not None:
                        break
                    await asyncio.sleep(.02)
                self.assertIsNotNone(run.painted_ms)
                channel.close()
                await asyncio.wait_for(task, 3)
            finally:
                receiver.done.set()
                if task:
                    await task
                await receiver.close()
                await sender.close()
            self.assertTrue(run.cancel.is_set())
            self.assertEqual(run.screen(), {})
            self.assertIsNone(receiver.app.current)

    async def test_prearranged_session_needs_live_entry_and_one_fresh_selection_per_visit(self):
        with (tempfile.TemporaryDirectory() as folder, patch('mirror_reveal.FACE_MODEL', Path(__file__)),
              patch('mirror_playwright.SessionBrowser'), patch('mirror_reveal.background') as launch):
            app = Installation(settings(['--source', 'ipad', '--live', '--playwright',
                                         '--downloads', folder, '--detector', __file__]))
            receiver = WirelessVisit(live_app=app)
            self.addAsyncCleanup(receiver.close)
            app.displays[receiver.display] = object()
            app.camera_stop = threading.Event()
            receiver.started = True

            def arrive():
                app.last_frame = time.monotonic()
                run = Visit(history=app.history)
                run.selected = [b'synthetic']
                run.status('selected')
                app.activate(run, receiver.display)
                return run

            first = arrive()
            receiver.message('{"action":"ready","mode":"rehearsal"}')
            receiver.submit(first, time.monotonic())
            launch.assert_not_called()
            receiver.message('{"action":"ready","mode":"live-verbal-v2"}')
            receiver.submit(first, time.monotonic())
            receiver.submit(first, time.monotonic())
            self.assertEqual(first.consent['source'], 'verbal consent')
            self.assertTrue(first.consent['googleLens'])
            self.assertTrue(first.consent['chrome'])
            self.assertEqual(launch.call_count, 1)
            app.end(first)
            stale = arrive()
            receiver.submit(stale, time.monotonic() + 3)
            self.assertTrue(stale.cancel.is_set())
            second = arrive()
            receiver.submit(first, time.monotonic())
            receiver.submit(second, time.monotonic())
            self.assertEqual(launch.call_count, 2)
            self.assertEqual(receiver.submissions, 2)


if __name__ == '__main__':
    unittest.main()
