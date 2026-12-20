"""Exercise local updates against a disposable checkout, without any receiver or camera."""
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from aiohttp import web

import mirror_update as updates
import reveal_codex
import reveal_sources
from mirror_agents import ASTRA, STANDARD, ULTRA, AgentSettings
from mirror_foreground import PhotoRetry
from mirror_reveal import Installation, settings


class UpdateTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        for name in updates.FILES + updates.FIXED:
            shutil.copyfile(updates.ROOT / name, self.root / name)
        self.app = SimpleNamespace(lock=threading.RLock(), search_build=None)
        self.server = updates.Updates(self.app, 43210, self.root)

    def request(self, version=None, **fields):
        if version is None:
            version = updates.digest(updates.read(self.root, updates.FILES))
        req = dict(remote='127.0.0.1', host='127.0.0.1:43210', can_read_body=False,
                   query={}, headers={'X-Mosaic-Update': version})
        return SimpleNamespace(**(req | fields))

    def edit(self, line, name='reveal_codex.py'):
        with (self.root / name).open('a') as f:
            f.write('\n' + line + '\n')

    async def test_activation_isolated_and_reversible(self):
        base = self.server.version
        original = reveal_codex.MAX_LINES
        with self.assertRaises(web.HTTPConflict):
            await self.server.handle(self.request('rollback'))
        self.edit('MAX_LINES = 11')
        await self.server.handle(self.request())
        first = self.app.search_build
        codex = first.Research.__init__.__globals__['codex']
        self.assertEqual(codex.MAX_LINES, 11)
        self.assertEqual(reveal_codex.MAX_LINES, original)
        self.assertIs(codex.JobError, reveal_codex.JobError)
        self.assertIs(first.read_report.__globals__['NoSources'], reveal_sources.NoSources)
        self.assertNotEqual(self.server.version, base)
        await self.server.handle(self.request())
        self.assertIs(self.app.search_build, first)
        await self.server.handle(self.request('rollback'))
        self.assertIsNone(self.app.search_build)
        self.assertEqual(self.server.version, base)
        await self.server.handle(self.request('rollback'))
        self.assertIs(self.app.search_build, first)
        self.edit('MAX_LINES = 12')
        await self.server.handle(self.request())
        self.assertEqual(self.app.search_build.Research.__init__.__globals__['codex'].MAX_LINES, 12)
        self.assertEqual(codex.MAX_LINES, 11)
        await self.server.handle(self.request('rollback'))
        self.assertIs(self.app.search_build, first)

    async def test_stale_broken_and_nonreplaceable_sources_preserve_current_build(self):
        self.edit('MAX_LINES = 11')
        await self.server.handle(self.request())
        first = self.app.search_build
        stale = self.request()
        self.edit('def broken(:')
        for req in (stale, self.request()):
            with self.assertRaises(web.HTTPConflict):
                await self.server.handle(req)
        path = self.root / 'reveal_codex.py'
        path.unlink()
        path.symlink_to(updates.ROOT / path.name)
        with self.assertRaises(web.HTTPConflict):
            await self.server.handle(stale)
        path.unlink()
        shutil.copyfile(updates.ROOT / path.name, path)
        self.edit('# changed', 'mirror_ipad.py')
        with self.assertRaises(web.HTTPConflict):
            await self.server.handle(self.request())
        self.assertIs(self.app.search_build, first)
        await self.server.handle(self.request('rollback'))
        self.assertIsNone(self.app.search_build)

    async def test_only_local_manifest_requests(self):
        for override in (dict(remote='192.0.2.1'), dict(host='unknown:43210'),
                         dict(headers={'Origin': 'https://example.org'}), dict(can_read_body=True),
                         dict(query={'file': 'other.py'})):
            with self.assertRaises(web.HTTPForbidden):
                await self.server.handle(self.request(**override))
        for invalid in ('', 'F' * 64, 'a' * 63, 'restart'):
            with self.assertRaises(web.HTTPBadRequest):
                await self.server.handle(self.request(invalid))

    async def test_visit_keeps_its_build_through_retake(self):
        self.edit('MAX_LINES = 11')
        await self.server.handle(self.request())
        first = self.app.search_build
        self.edit('MAX_LINES = 12')
        await self.server.handle(self.request())
        second = self.app.search_build
        with patch('mirror_reveal.FACE_MODEL', Path(__file__)), patch('mirror_playwright.SessionBrowser'):
            app = Installation(settings(['--source', 'ipad', '--live', '--playwright',
                                         '--downloads', str(self.root), '--detector', __file__]))
        self.addCleanup(app.close)
        stop = app.camera_stop = threading.Event()
        app.args.foreground = True
        app.agent_settings = AgentSettings(self.root / 'agents.txt')
        app.args.retry = PhotoRetry()
        app.search_build = first
        seen = []

        def simulate(args, stopped, update):
            update('selected', [b'a'], 250, time.monotonic() - .25)
            seen.append(app.current)
            app.search_build = second
            app.agent_settings.save(ASTRA)
            app.current.status('retrying')
            args.retry.schedule(time.monotonic() - 4)
            update('retake', [b'b'], 250, time.monotonic() - .25)
            seen.append(app.current)
            update('cleared')
            update('selected', [b'c'], 250, time.monotonic() - .25)
            seen.append(app.current)
            research = app.research_for(app.current)
            seen.append(type(research))
            self.assertEqual(research.model, ULTRA)
            self.assertEqual(research.workers, 20)
            research.close()

        with patch('mirror_reveal.follow', side_effect=simulate):
            app.camera(stop)
        self.assertEqual(len(seen), 4)
        self.assertIsNot(seen[0], seen[1])
        self.assertEqual([type(run) for run in seen[:3]], [first.Visit, first.Visit, second.Visit])
        self.assertEqual([run.agent_mode for run in seen[:3]], [STANDARD, STANDARD, ASTRA])
        self.assertIs(seen[-1], second.Research)
        app.session.search.assert_not_called()

    @patch('mirror_update.http.client.HTTPConnection')
    @patch('mirror_update.subprocess.run')
    def test_command_checks_before_sending_digest_only(self, run, connection):
        run.side_effect = subprocess.CalledProcessError(1, 'test')
        with self.assertRaises(subprocess.CalledProcessError):
            updates.command('update', 43210)
        connection.assert_not_called()
        run.side_effect = None
        client = connection.return_value
        client.getresponse.return_value.status = 200
        updates.command('update', 43210)
        client.request.assert_called_once_with('POST', '/_update', headers={'X-Mosaic-Update': self.server.version})
        client.close.assert_called_once()
        client.getresponse.return_value.status = 404
        with self.assertRaisesRegex(SystemExit, 'pair once'):
            updates.command('rollback', 43210)
        self.assertEqual(run.call_count, 2)
