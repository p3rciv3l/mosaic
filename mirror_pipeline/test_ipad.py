"""Wireless rehearsal checks with generated video and no camera, search or GitHub request."""
import asyncio
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription, VideoStreamTrack
from cryptography.exceptions import InvalidTag
import numpy as np

from mirror_ipad import Rehearsal, WirelessFrames, code_for, seal, unseal
from mirror_presence import Person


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
    async def test_fictional_reveal_paint_and_disconnect_across_real_webrtc(self):
        with patch('mirror_reveal.DEFAULT_MODEL', Path(__file__)), patch('mirror_reveal.FACE_MODEL', Path(__file__)):
            receiver = Rehearsal()
        sender = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        sender.addTrack(VideoStreamTrack())
        channel = sender.createDataChannel('mosaic')
        revealed = asyncio.Event()
        views = []

        @channel.on('message')
        def message(raw):
            view = json.loads(raw)
            views.append(view)
            channel.send(json.dumps({'action': 'ping'}))
            if view.get('name'):
                channel.send(json.dumps({'action': 'painted', 'id': view['visit']}))
                revealed.set()

        task = None
        with patch('mirror_capture.PersonDetector') as people, patch('mirror_live.FaceDetector') as faces:
            people.return_value.detect.return_value = [Person(.2, .1, .6, .8)]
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


if __name__ == '__main__':
    unittest.main()
