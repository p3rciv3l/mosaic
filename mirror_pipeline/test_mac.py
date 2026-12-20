"""Laptop-only preview through the live receiver, without camera or account access."""

import unittest
from unittest.mock import AsyncMock, Mock, patch
from aiohttp.test_utils import TestClient, TestServer

from mirror_ipad import Station, seal, unseal


class MacTests(unittest.IsolatedAsyncioTestCase):
    async def start(self, live=False):
        app = Mock() if live else None
        if live:
            app.agent_settings.read.return_value = 'astra'
        self.station = Station('127.0.0.1', live_app=app, preview=True)
        self.client = TestClient(TestServer(self.station.mac_app()))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.host = {'Host': '127.0.0.1:8880'}
        self.headers = dict(self.host, Origin='http://127.0.0.1:8880')
        return app

    async def test_only_loopback_serves_the_local_build_and_no_qr(self):
        app = await self.start(live=True)
        response = await self.client.get('/', headers=self.host)
        self.assertIn('data-mac-mode="live"', await response.text())
        self.assertEqual(response.headers['Cache-Control'], 'no-store')
        for path in ['/ipad.js','/ipad.css','/ipad-display.js','/mirror_pipeline/static/reveal.html']:
            self.assertEqual((await self.client.get(path, headers=self.host)).status, 200)
        for path in ['/qr','/mosaic','/mirror_pipeline/mirror_reveal.py','/uploads','/.git/config']:
            self.assertEqual((await self.client.get(path, headers=self.host)).status, 404)
        self.assertEqual((await self.client.get('/status', headers={'Host':'example.org'})).status, 403)
        self.assertEqual((await self.client.post('/pair', headers=self.host)).status, 403)
        app.session.prepare.assert_not_called()
        self.assertIsNone(self.station.visit)

    async def test_live_waits_for_a_valid_local_offer_and_reuses_chrome(self):
        app = await self.start(live=True)
        app.shutdown.is_set.return_value = False
        response = await self.client.post('/pair', headers=self.headers, data='invalid')
        self.assertEqual(response.status, 403)
        app.session.prepare.assert_not_called()
        with patch('mirror_ipad.WirelessVisit') as peer:
            visit = peer.return_value
            visit.disconnect_reason, visit.status = 'Disconnected.', 'position'
            visit.answer = AsyncMock(return_value='fake answer')
            visit.run, visit.close = AsyncMock(), AsyncMock()
            for _ in range(2):
                status = await (await self.client.get('/status', headers=self.host)).json()
                self.assertEqual(status['nextMode'], 'astra')
                code = status['code']
                payload = seal(code, 'fake offer', b'offer')
                reply = await self.client.post('/pair', headers=self.headers, data=payload)
                self.assertEqual(reply.status, 200)
                self.assertEqual(unseal(code, await reply.text(), b'answer'), 'fake answer')
                self.assertTrue(peer.call_args.args[2])
                self.assertIs(peer.call_args.args[1], app)
        app.session.prepare.assert_called_once_with(app.shutdown)
