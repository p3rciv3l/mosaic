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

from mirror_ipad import WirelessVisit, WirelessFrames, code_for, seal, unseal
from mirror_reveal import Installation, settings
from reveal_research import Visit


class WirelessTests(unittest.TestCase):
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
    async def test_search_timeout_and_stage_times_stay_visible_until_next_arrival(self):
        with patch('mirror_reveal.DEFAULT_MODEL', Path(__file__)), patch('mirror_reveal.FACE_MODEL', Path(__file__)):
            receiver = WirelessVisit()
        self.addAsyncCleanup(receiver.close)
        run = Visit()
        run.status('browser')
        run.timings.update(pickerRequested=.65, unrelated=1)
        receiver.display_view(run)
        self.assertEqual(receiver.status, 'opening_picker')
        run.timings.update(fileSelected=1.16)
        receiver.display_view(run)
        self.assertEqual(receiver.status, 'uploaded')
        run.timings.update(startTimedOut=16.17)
        run.status('blocked')
        view = receiver.display_view(run)
        self.assertNotIn('timings', view)
        receiver.app.camera_phase = 'wait_clear'
        receiver.display_view(None)
        self.assertEqual(receiver.status, 'start_timeout')
        self.assertEqual(receiver.timings, dict(pickerRequested=.65, fileSelected=1.16, startTimedOut=16.17))
        receiver.display_view(Visit())
        self.assertEqual(receiver.timings, {})

    async def test_retry_only_once_for_current_rejected_unsubmitted_photo(self):
        with (patch('mirror_reveal.FACE_MODEL', Path(__file__)),
              patch('mirror_playwright.SessionBrowser'), tempfile.TemporaryDirectory() as folder):
            app = Installation(settings(['--source', 'ipad', '--live', '--playwright',
                                         '--downloads', folder, '--detector', __file__]))
            receiver = WirelessVisit(live_app=app)
            self.addAsyncCleanup(receiver.close)
            run = Visit(history=app.history)
            app.activate(run, receiver.display)
            for phase in ('browser', 'no_match', 'blocked'):
                run.status(phase)
                self.assertFalse(receiver.retry_photo(run.id))
            run.scratch = tempfile.TemporaryDirectory(dir=folder)
            photo = Path(run.scratch.name) / 'frame.jpg'
            photo.write_bytes(b'synthetic')
            run.photos = [photo]
            run.hashes = ['synthetic']
            app.session.search.return_value = {'status': 'poor_quality'}
            app.chrome(run)
            self.assertEqual(run.phase, 'poor_quality')
            self.assertFalse(photo.exists())
            self.assertEqual((run.photos, run.hashes), ([], []))
            self.assertFalse(receiver.retry_photo('stale'))
            run.timings['searchStarted'] = 0
            self.assertFalse(receiver.retry_photo(run.id))
            del run.timings['searchStarted']
            self.assertTrue(receiver.retry_photo(run.id))
            self.assertTrue(app.args.retry.is_set())
            receiver.display_view(run)
            self.assertEqual(receiver.status, 'recapturing')
            self.assertFalse(receiver.retry_photo(run.id))

    async def test_only_requested_still_chunks_join_in_channel_order(self):
        with patch('mirror_reveal.DEFAULT_MODEL', Path(__file__)), patch('mirror_reveal.FACE_MODEL', Path(__file__)):
            receiver = WirelessVisit()
        self.addAsyncCleanup(receiver.close)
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
        with patch('mirror_reveal.DEFAULT_MODEL', Path(__file__)), patch('mirror_reveal.FACE_MODEL', Path(__file__)):
            receiver = WirelessVisit()
        self.addAsyncCleanup(receiver.close)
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
            receiver.message('{"action":"ready","mode":"live-verbal-v1"}')
            receiver.submit(first, time.monotonic())
            receiver.submit(first, time.monotonic())
            self.assertEqual(first.consent['source'], 'verbal consent')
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
