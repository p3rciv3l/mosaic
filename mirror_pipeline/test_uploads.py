"""Private operator review with synthetic JPEG bytes and no browser or camera."""
import base64
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from mirror_ipad import Station, WirelessVisit, no_cache, PORT
from mirror_reveal import Installation, settings
from mirror_playwright import select_file
from reveal_research import Visit

HOST = f'127.0.0.1:{PORT}'
JPEG = b'\xff\xd8\xffsynthetic'
DIGEST = hashlib.sha256(JPEG).hexdigest()


class UploadTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.photo = Path(self.temp.name)/'frame-01.jpg'
        self.photo.write_bytes(JPEG)
        self.station = Station('192.168.1.2', live_app=Mock())

    async def review(self, origin='http://'+HOST, host=HOST, remote='127.0.0.1'):
        request = make_mocked_request('POST','/uploads',headers={'Host':host,'Origin':origin})
        request._cache['remote'] = remote
        return await no_cache(request,self.station.operator)

    async def test_four_exact_files_expire_independently_even_after_no_match(self):
        with patch('mirror_ipad.time') as clock:
            clock.strftime.return_value = '12:00:00'
            for i in range(1,5):
                clock.time.return_value = clock.monotonic.return_value = 100 + 5*i
                data = JPEG+bytes([i])
                self.photo.write_bytes(data)
                self.station.uploads.add(1,i,self.photo,[hashlib.sha256(data).hexdigest()])
            self.photo.unlink()
            clock.time.return_value = clock.monotonic.return_value = 224.99
            response=await self.review()
            self.assertEqual(response.headers['Cache-Control'],'no-store')
            rows=json.loads(response.text)
            self.assertEqual([row['attempt'] for row in rows],[4,3,2,1])
            for row in rows:
                self.assertEqual(base64.b64decode(row['jpeg']), JPEG+bytes([row['attempt']]))
                self.assertEqual(row['expires']-row['at'],120000)
            clock.time.return_value = clock.monotonic.return_value = 225
            self.assertEqual(len(json.loads((await self.review()).text)),3)
            clock.time.return_value = clock.monotonic.return_value = 240
            self.station.uploads.expire()
            self.assertEqual(json.loads((await self.review()).text),[])

    async def test_local_only_and_shutdown_drops_everything(self):
        self.station.uploads.add(1,1,self.photo,[DIGEST])
        for changes in [dict(remote='192.168.1.1'),dict(origin='https://p3rciv3l.github.io'),
                        dict(origin='null'),dict(host='localhost:8879')]:
            with self.assertRaises(web.HTTPForbidden):
                await self.review(**changes)
        self.assertNotIn('jpeg',str(self.station.status()))
        await self.station.shutdown(None)
        self.station.uploads.add(1,2,self.photo,[DIGEST])
        self.assertEqual(json.loads((await self.review()).text),[])
        self.station = Station('192.168.1.2')
        with self.assertRaises(web.HTTPForbidden):
            await self.review()

    async def test_across_pairings_only_file_picker_success_records_a_verified_jpeg(self):
        with (patch('mirror_reveal.FACE_MODEL',Path(__file__)), patch('mirror_playwright.SessionBrowser'),
              patch('mirror_reveal.background')):
            app=Installation(settings(['--source','ipad','--live','--playwright',
                                       '--detector', __file__, '--downloads',self.temp.name]))
            self.addCleanup(app.close)
            self.station=Station('192.168.1.2',live_app=app)
            for preview in (False,True):
                peer=self.station.visit=WirelessVisit(live_app=app,preview=preview,uploads=self.station.uploads)
                peer.ready=peer.started=True
                app.last_frame=peer.last_ping
                app.displays[peer.display]=object()
                run=Visit()
                run.selected=[JPEG]
                run.status('selected')
                app.activate(run,peer.display)
                peer.submit(run,peer.last_ping)
                run.hashes=[DIGEST]
                field=Mock()
                field.set_input_files.side_effect=OSError('picker failed')
                with self.assertRaises(OSError):
                    select_file(run,self.photo,field,None)
                field.set_input_files.side_effect=None
                select_file(run,self.photo,field,Mock() if preview else None)
                run.timings['searchStarted']=1
                app.finish_attempt(run,'no_match')
                self.assertNotIn('jpeg',str(peer.diagnostics()))
                self.assertNotIn('jpeg',str(self.station.status()))
                await self.station.finish(peer)
            self.station.uploads.add(1,3,self.photo,['wrong digest'])
            rows=json.loads((await self.review()).text)
            self.assertEqual(len(rows),2)
            self.assertTrue(all(base64.b64decode(row['jpeg'])==JPEG for row in rows))
