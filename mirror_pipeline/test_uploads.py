"""Private operator review with synthetic files and no browser or camera."""
import base64
import hashlib
import json
import os
from pathlib import Path
import plistlib
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from mirror_ipad import Station, WirelessVisit, no_cache, PORT
from mirror_reveal import Installation, settings
from mirror_playwright import select_file
from mirror_uploads import LABEL, cleanup_command, install_cleanup, record_upload
from reveal_research import Visit

HOST = f'127.0.0.1:{PORT}'
JPEG = b'\xff\xd8\xffsynthetic\xff\xd9'
DIGEST = hashlib.sha256(JPEG).hexdigest()
PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=')


class UploadTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.photo = Path(self.temp.name)/'frame-01.jpg'
        self.photo.write_bytes(JPEG)
        self.archive = self.photo.parent/'Uploads'
        self.archive.mkdir()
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

    async def test_local_only_and_shutdown_drops_dashboard_copies(self):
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
                                       '--detector', __file__, '--downloads',self.temp.name]), archive=self.archive)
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
                app.handoff(run,[self.photo])
                chosen, = run.photos
                field=Mock()
                field.set_input_files.side_effect=OSError('picker failed')
                with self.assertRaises(OSError):
                    select_file(run,chosen,field,None)
                self.assertEqual(len(list(self.archive.iterdir())),int(preview))
                field.set_input_files.side_effect=None
                select_file(run,chosen,field,Mock() if preview else None)
                run.timings['searchStarted']=1
                app.finish_attempt(run,'no_match')
                self.assertFalse(chosen.exists())
                self.assertNotIn('jpeg',str(peer.diagnostics()))
                self.assertNotIn('jpeg',str(self.station.status()))
                await self.station.finish(peer)
            self.station.uploads.add(1,3,self.photo,['wrong digest'],archive=self.archive)
            rows=json.loads((await self.review()).text)
            self.assertEqual(len(rows),2)
            self.assertTrue(all(base64.b64decode(row['jpeg'])==JPEG for row in rows))
            await self.station.shutdown(None)
            self.assertEqual(json.loads((await self.review()).text),[])
            files = list(self.archive.iterdir())
            self.assertEqual(len(files),2)
            self.assertEqual(stat.S_IMODE(self.archive.stat().st_mode),0o700)
            for path in files:
                self.assertEqual(stat.S_IMODE(path.stat().st_mode),0o600)
                self.assertEqual(path.read_bytes(),JPEG)
                self.assertNotIn('frame',path.name)

    async def test_still_logs_verified_png_independently_of_original_and_scratch(self):
        original = self.photo.with_name('private-name.PNG')
        original.write_bytes(PNG)
        with patch('mirror_playwright.SessionBrowser'), patch('mirror_reveal.background'):
            app = Installation(settings(['--live','--playwright','--photo',str(original),
                                         '--downloads',self.temp.name]), archive=self.archive)
            self.addCleanup(app.close)
            run = Visit()
            self.addCleanup(run.stop)
            app.handoff(run,[original])
            self.assertFalse(list(self.archive.iterdir()))
            original.unlink()
            select_file(run,run.photos[0],Mock(),None)
            run.stop()
            saved, = self.archive.iterdir()
            self.assertEqual(saved.suffix,'.png')
            self.assertNotIn('private-name',saved.name)
            self.assertEqual(saved.read_bytes(),PNG)

    async def test_wrong_hash_symlink_and_write_failure_do_not_save_or_replay(self):
        for path in (self.photo, self.photo.with_name('alias.jpg')):
            if path != self.photo:
                path.symlink_to(self.photo)
            digest = 'wrong' if path == self.photo else DIGEST
            self.assertIsNone(record_upload(1,1,path,[digest],archive=self.archive))
        with patch('mirror_uploads.save_copy',side_effect=OSError('disk full')):
            self.station.uploads.add(1,1,self.photo,[DIGEST],archive=self.archive)
        self.assertEqual(len(self.station.uploads.snapshot()),1)
        self.assertFalse(list(self.archive.iterdir()))

    @unittest.skipUnless(sys.platform == 'darwin','macOS find and launchd')
    async def test_cleanup_expires_only_matching_files_in_the_private_folder(self):
        for attempt in (1,2):
            record_upload(3,attempt,self.photo,[DIGEST],archive=self.archive)
        old, fresh = sorted(self.archive.iterdir())
        self.assertIn('-v03-a1-',old.name)
        self.assertIn('-v03-a2-',fresh.name)
        unrelated = self.archive/'other.jpg'
        partial = old.with_suffix('.jpg.part')
        nested = self.archive/'subdir'/old.name
        nested.parent.mkdir()
        link = self.archive/old.name.replace('-v03-', '-v09-')
        link.symlink_to(self.photo)
        for path in (old,partial,unrelated,nested,link,self.photo):
            if not path.exists():
                path.write_bytes(JPEG)
            os.utime(path,(time.time()-86401,)*2,follow_symlinks=False)
        os.utime(fresh,(time.time()-86300,)*2)
        subprocess.run(cleanup_command(self.archive),check=True)
        self.assertFalse(old.exists() or partial.exists())
        for path in (fresh,unrelated,nested,link,self.photo):
            self.assertEqual(path.read_bytes(),JPEG)

    async def test_cleanup_job_is_scoped_and_needs_no_receiver(self):
        agents = self.archive.parent/'LaunchAgents'
        with patch('mirror_uploads.subprocess.run') as execute:
            execute.return_value.returncode = 1
            install_cleanup(self.archive,agents)
            self.assertIn('bootstrap',execute.call_args.args[0])
            execute.return_value.returncode = 0
            install_cleanup(self.archive,agents)
            self.assertIn('print',execute.call_args.args[0])
        job = plistlib.loads((agents/(LABEL+'.plist')).read_bytes())
        self.assertTrue(job['RunAtLoad'])
        self.assertEqual(job['StartInterval'],60)
        self.assertEqual(job['ProgramArguments'],cleanup_command(self.archive))

    async def test_older_live_ipad_gets_updated_notice_before_pairing(self):
        for live, query, required in [(True,'',True),(True,'?notice=24h',False),(False,'',False)]:
            station = Station('192.168.1.2', live_app=Mock() if live else None)
            request = make_mocked_request('GET','/pair'+query,headers={'Host':f'{station.host}:{PORT}'})
            response = await station.pairing(request)
            self.assertEqual('<button>Continue pairing' in response.text,required)
