"""Phone controls against synthetic visits only. No browser, server or network."""

import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from aiohttp import web

from mirror_agents import ASTRA, STANDARD, AgentSettings
from mirror_control import PhoneControl
from mirror_foreground import PhotoRetry
from mirror_reveal import Installation
from reveal_research import Research, Visit, key
from reveal_sources import Lead, Page


class PhoneTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        args = SimpleNamespace(once=False, fixed=False, live=True, stills=None,
                               playwright=False, desktop=False, retry=PhotoRetry())
        self.app = app = Installation(args)
        app.owner = 'ipad'
        app.camera_stop = threading.Event()
        self.peer = SimpleNamespace(display=app.owner, started=True, done=threading.Event(),
                                    frames=SimpleNamespace(paused=False, failed_visit=False),
                                    last_ping=time.monotonic(), visit_count=1, retry=args.retry,
                                    force_blank=False)
        self.control = PhoneControl(SimpleNamespace(host='192.168.1.15', port=8879,
                                                   live_app=app, visit=self.peer))
        self.run = app.current = Visit(history=app.history)
        self.addCleanup(self.run.stop)
        self.run.consent = dict(publicReveal=True, chrome=True, search=True)
        self.run.review_enabled = True
        self.run.phase = 'research'
        self.run.painted_ms = 112
        self.pool = self.run.research = Research(self.run, 8, 'mock', continuous=True)
        self.pool.submit = Mock()  # Exercise real ranking and cancellation without dispatching jobs.
        self.identify('Mara Vale', 'https://example.org/profile')
        self.pool.submit.reset_mock()

    def identify(self, name, url):
        page = Page(url, name, (name,), (name,), matched_image=True)
        self.pool.leads[url] = Lead(url, ('https://example.org/example.png',))
        self.run.identify(name, dict(source=url, quote=name), page)

    def status(self):
        return self.control.dispatch(dict(action='status'))

    def send(self, action, **fields):
        return self.control.dispatch(dict(action=action, target=self.status()['target'], **fields))

    async def test_authentication_and_origin_before_dispatch(self):
        origin = self.control.origin
        headers = {'Host': origin.split('//')[1], 'Authorization': 'Bearer ' + self.control.secret,
                   'Origin': origin}
        request = SimpleNamespace(headers=headers, method='POST', content_type='application/json',
                                  json=AsyncMock(return_value={'action': 'status'}))
        for header in headers:
            with self.subTest(header=header), patch.dict(headers, {header: 'invalid'}):
                with self.assertRaises(web.HTTPForbidden):
                    await self.control.handle(request)
        request.json.assert_not_called()
        status = await self.control.handle(request)
        self.assertEqual(json.loads(status.text), self.status())
        self.assertNotIn(self.run.name, status.text)
        self.assertNotIn(self.control.secret, status.text)
        request.method = 'GET'
        self.assertNotIn(self.control.secret, (await self.control.handle(request)).text)

    def test_switch_selects_next_team_only_and_survives_phone_disconnect(self):
        with tempfile.TemporaryDirectory() as folder:
            settings = self.app.agent_settings = AgentSettings(Path(folder) / 'agents.txt')
            target = self.status()['target']
            self.assertEqual(self.status()['nextMode'], STANDARD)
            self.control.dispatch(dict(action='agents', mode=ASTRA))
            self.assertEqual(self.status()['activeMode'], STANDARD)
            self.assertEqual(self.status()['nextMode'], ASTRA)
            self.assertEqual(self.status()['target'], target)
            self.assertFalse(self.run.cancel.is_set())
            self.assertEqual(self.run.name, 'Mara Vale')
            self.control.station.visit = None
            self.assertEqual(self.status(), dict(stage='Waiting for iPad', nextMode=ASTRA))
            for changes in (dict(mode=[]), dict(mode='other'), dict(mode=STANDARD, target=target), {}):
                with self.assertRaises(web.HTTPBadRequest):
                    self.control.dispatch(dict(action='agents', **changes))
            self.assertEqual(settings.read(), ASTRA)
            self.control.dispatch(dict(action='agents', mode=STANDARD))
            self.assertEqual(settings.read(), STANDARD)

    def test_incorrect_freezes_until_a_different_credited_subject_arrives(self):
        before = self.run.screen()
        cancelled = self.pool.discovery_cancel
        self.send('incorrect')
        self.assertTrue(cancelled.is_set())
        self.assertEqual(self.run.screen(), before)
        self.assertTrue(self.pool.submit.called)
        self.assertIn(key(self.run.name), self.run.rejected)
        self.identify('Mara Vale', 'https://example.net/again')
        self.assertEqual(self.run.screen(), before)
        self.identify('Ari Gale', 'https://example.net/new')
        self.assertEqual(self.run.screen()['name'], 'Ari Gale')
        self.assertFalse(self.status()['vote'])
        with self.assertRaises(web.HTTPConflict):
            self.send('correct')
        self.run.timings['nameUpdatedPainted'] = 3
        self.assertTrue(self.status()['vote'])

    def test_correct_locks_against_late_astra(self):
        self.send('correct')
        self.run.review_credit = ('ari gale', 'https://example.org/new')
        self.identify('Ari Gale', 'https://example.org/new')
        self.assertEqual(self.run.name, 'Mara Vale')
        self.assertTrue(self.run.confirmed)

    def test_hint_is_private_limited_and_not_replayed(self):
        target = self.status()['target']
        for hint in ('', ' ' * 4, 'x' * 121, 'https://example.org', None):
            with self.subTest(hint=hint), self.assertRaises(web.HTTPBadRequest):
                self.send('hint', hint=hint)
        self.send('hint', hint='  Sculpture   exhibition ')
        self.assertEqual(self.run.hint, 'Sculpture exhibition')
        self.pool.submit.assert_called_once()
        self.assertNotIn('Sculpture', str((self.status(), self.run.screen())))
        with self.assertRaises(web.HTTPTooManyRequests):
            self.send('hint', hint='More clues')
        with self.assertRaises(web.HTTPConflict):
            self.control.dispatch(dict(action='wipe', target=target))
        self.assertIs(self.app.current, self.run)

    def test_stale_revision_visitor_and_paused_link_are_rejected(self):
        self.run.painted_ms = None
        stale = self.status()['target']
        self.run.painted_ms = 112
        with self.assertRaises(web.HTTPConflict):
            self.control.dispatch(dict(action='correct', target=stale))
        target = self.status()['target']
        self.run.revision += 1
        for action in ('hint', 'wipe', 'correct', 'incorrect'):
            with self.subTest(action=action), self.assertRaises(web.HTTPConflict):
                self.control.dispatch(dict(action=action, target=target))
        target = self.status()['target']
        self.run.id = 'other'
        with self.assertRaises(web.HTTPConflict):
            self.control.dispatch(dict(action='wipe', target=target))
        self.peer.frames.paused = True
        self.assertNotIn('target', self.status())
        self.peer.frames.paused = False
        self.run.consent['publicReveal'] = False
        self.assertNotIn('target', self.status())

    def test_wipe_can_remove_a_lingering_notice_after_departure(self):
        self.app.end(self.run)
        self.peer.frames.failed_visit = True
        self.assertFalse(self.status()['vote'])
        self.send('wipe')
        self.assertTrue(self.peer.force_blank)
        self.assertFalse(self.peer.frames.failed_visit)
        self.assertTrue(self.app.fresh_start)

    def test_wipe_drops_retry_state_without_closing_the_peer_or_saving_results(self):
        self.run.hint = 'Fictional'
        self.run.frames = (b'image',)
        self.run.facts.append(dict(who=key(self.run.name), state='shown', text='Sculpture',
                                   evidence=[dict(source='https://example.org/profile', quote='Sculpture')]))
        self.peer.retry.schedule(time.monotonic())
        self.send('wipe')
        self.assertFalse(self.peer.done.is_set())
        self.assertTrue(self.peer.force_blank)
        self.assertTrue(self.peer.retry.reset.is_set())
        self.assertFalse(self.peer.retry.is_set())
        self.assertIsNone(self.app.current)
        self.assertTrue(self.app.fresh_start)
        self.assertTrue(self.run.cancel.is_set())
        self.assertFalse(self.run.hint or self.run.frames or self.run.screen())
        self.assertFalse(self.app.history.saved)
