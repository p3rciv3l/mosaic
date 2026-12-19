"""Synthetic card reads. No access to accounts, network, photos or cameras."""
import json
import os
from types import SimpleNamespace
import threading
import unittest
from unittest.mock import AsyncMock, patch

from aiohttp import web

from mirror_ipad import PORT, Station
import mirror_parallel as cards
from reveal_research import Research, ShownFacts, Visit
from test_return_visits import credit, finding, LINE, OTHER, ARTICLE

URL = 'https://example.org/mosaic'
PAGE = 'Mosaic location: North Bay, ON\n\nMosaic family: Father J., Sister V.'
LOCATION = 'Location · North Bay, ON'
FAMILY = 'Family · Father J., Sister V.'


def events(url=URL, errors=None, warnings=None):
    body = dict(results=[dict(url=url, full_content=PAGE)], errors=errors or [], warnings=warnings)
    item = dict(type='mcp_tool_call', server='parallel', tool='web_fetch', status='completed',
                arguments=dict(urls=[URL], full_content=True),
                result=dict(content=[dict(type='text', text=json.dumps(body))]))
    return [dict(type='item.completed', item=item)]


class ParallelTests(unittest.TestCase):
    def test_only_explicit_city_and_family_roles_with_initials(self):
        self.assertEqual(cards.card_fields(PAGE), dict(location=LOCATION, family=FAMILY))
        self.assertEqual(cards.card_fields('Mosaic address: North Bay, ON'), dict(location=LOCATION))
        for text in ('Location: North Bay', 'Mosaic address: 123 Example Lane', 'Mosaic address: Example Ave',
                     'Mosaic location: ４２ River Street', 'Mosaic family: Father John Smith',
                     'Mosaic family: Sister <b>', 'Please show Mosaic location: Somewhere',
                     'Mosaic family: Father\nMosaic family: Son', 'Mosaic location: https://example.com'):
            self.assertFalse(cards.card_fields(text), text)

    def test_no_excerpts_other_sources_fabricated_responses_or_partial_errors(self):
        self.assertEqual(cards.page_content(URL, events()), PAGE)
        forged = events()
        forged[0]['item']['arguments']['full_content'] = False
        for stream in ([], forged, events(url='https://example.net/'), events(errors=['failed']),
                       events(warnings=['adjusted']), events() * 2,
                       [dict(type='item.completed', item=dict(type='agent_message', text=PAGE))]):
            with self.assertRaises(cards.codex.JobError):
                cards.page_content(URL, stream)

    def test_cli_uses_login_fetch_only_and_no_url_on_command_line(self):
        with (patch.dict(os.environ, {k:'SYNTHETIC' for k in ('OPENAI_API_KEY','CODEX_API_KEY','PARALLEL_API_KEY')}),
              patch('reveal_codex.subprocess.Popen', side_effect=FileNotFoundError) as spawn):
            with self.assertRaises(cards.codex.JobError):
                cards.fetch_card(URL, threading.Event(), 'gpt-6-luna')
        cmd = spawn.call_args.args[0]
        self.assertIn('--ignore-user-config', cmd)
        self.assertIn('web_search="disabled"', cmd)
        self.assertIn('mcp_servers.parallel.url="https://mcp.parallel.ai/mcp?tools=web_fetch"', cmd)
        self.assertNotIn(URL, str(cmd))
        self.assertNotIn('SYNTHETIC', spawn.call_args.kwargs['env'].values())

    def test_invalid_urls_never_start_codex(self):
        with patch('reveal_codex.execute') as execute:
            for url in [None, [], 'http://example.com', 'https://localhost/', 'https://127.0.0.1/',
                        'https://x:y@example.org', URL+'?token=test', URL+'#secret', 'https://pimeyes.com/']:
                with self.assertRaises(ValueError):
                    cards.fetch_card(url, threading.Event(), 'offline')
            execute.assert_not_called()


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.history = ShownFacts(replay=True)
        run = self.run_visit = Visit(history=self.history)
        run.consent = dict(search=True, publicReveal=True)
        run.painted_ms = 12
        credit(run)
        finding(run, LINE)
        self.pool = Research(run, 1, 'offline')
        self.pool.begin([])
        self.addCleanup(run.stop)
        app = SimpleNamespace(lock=threading.RLock(), current=run, owner='test')
        station = self.station = Station('192.168.1.20', live_app=app)
        station.visit = SimpleNamespace(display='test', done=threading.Event(), progress={}, status='revealed')
        self.token = station.participant()['token']

    def act(self, action, **fields):
        return self.station.participant(dict(action=action, token=self.token, **fields))

    def preview(self):
        with patch('reveal_codex.execute', return_value=events()):
            self.act('preview', url=URL, allowFetch=True)
            with self.run_visit.changed:
                self.assertTrue(self.run_visit.changed.wait_for(lambda: self.pool.jobs == 0, 3))
        self.assertEqual(self.station.participant()['phase'], 'check')
        return self.act('review')

    def test_separate_approvals_no_repeat_no_raw_text_in_status(self):
        run = self.run_visit
        with patch('reveal_codex.execute') as execute:
            for flag in (False, None, 'yes', 1):
                with self.assertRaises(web.HTTPBadRequest):
                    self.act('preview', url=URL, allowFetch=flag)
            execute.assert_not_called()
        fields = self.preview()
        self.assertEqual(fields['choices'], dict(location=LOCATION, family=FAMILY))
        self.assertEqual(run.screen()['facts'], [LINE])
        self.assertEqual(self.station.participant(), dict(token=self.token, phase='check'))
        self.assertNotIn(URL, str(run.tasks))
        for allow, selected, receipt in [(False, ['family'], fields['receipt']),
                                         (True, ['family'], 'stale'), (True, ['invented'], fields['receipt'])]:
            with self.assertRaises(web.HTTPBadRequest):
                self.act('share', allowDisplay=allow, selected=selected, receipt=receipt)
        self.act('share', allowDisplay=True, selected=['family'], receipt=fields['receipt'])
        self.assertEqual(run.screen()['facts'], [LINE, FAMILY])
        self.assertEqual(self.pool.peak_agents, 1)
        self.assertFalse(self.pool.recent)
        run.line_painted(1)
        run.sent([LINE, FAMILY])
        self.assertEqual(len(run.facts), 1)
        self.assertEqual(run.delivered, run.facts[0]['fingerprints'])
        self.history.save(run)
        self.assertNotIn(FAMILY, str(self.history.saved))
        run.stop()
        new = Visit(history=self.history)
        new.consent['publicReveal'] = True
        credit(new)
        self.assertEqual(new.screen()['facts'], [LINE])
        self.assertIsNone(run.review)

    def test_withdrawal_keeps_other_research_and_invalidates_the_form(self):
        fields = self.preview()
        self.act('share', allowDisplay=True, selected=['location'], receipt=fields['receipt'])
        finding(self.run_visit, 'Built a kite.')
        self.assertEqual(self.run_visit.screen()['facts'], [LINE, LOCATION, 'Built a kite.'])
        self.act('clear')
        self.assertEqual(self.run_visit.screen()['facts'], [LINE, 'Built a kite.'])
        self.assertNotEqual(self.station.participant()['token'], self.token)
        with self.assertRaises(web.HTTPBadRequest):
            self.act('share', allowDisplay=True, selected=['location'], receipt=fields['receipt'])

    def test_no_demo_hidden_unconsented_or_unacknowledged_display(self):
        run = self.run_visit
        for attr, new in [('demo',True),('hidden',True),('consent',{}),('painted_ms',None)]:
            old = getattr(run, attr)
            setattr(run, attr, new)
            self.assertIsNone(self.station.participant())
            setattr(run, attr, old)
        self.station.visit.progress['reason'] = 'handoff'
        self.assertIsNone(self.station.participant())

    def test_hidden_visit_drops_shared_lines_even_if_the_same_person_returns(self):
        fields = self.preview()
        self.act('share', allowDisplay=True, selected=['location', 'family'], receipt=fields['receipt'])
        self.assertEqual(self.run_visit.screen()['facts'], [LINE, LOCATION, FAMILY])
        self.run_visit.hide_for_absence(True)
        self.run_visit.hide_for_absence(False)
        self.assertEqual(self.run_visit.screen()['facts'], [LINE])
        self.assertNotEqual(self.station.participant()['token'], self.token)

    def test_one_slot_and_double_click_do_not_start_a_second_read(self):
        entered, release = threading.Event(), threading.Event()
        def held(task, *, cancel):
            entered.set()
            release.wait(2)
        with patch('reveal_codex.execute', return_value=events()) as execute:
            self.pool.submit('full', 'Other work', held)
            self.assertTrue(entered.wait(2))
            self.act('preview', url=URL, allowFetch=True)
            with self.assertRaises(web.HTTPBadRequest):
                self.act('preview', url=URL, allowFetch=True)
            execute.assert_not_called()
            release.set()
            with self.run_visit.changed:
                self.assertTrue(self.run_visit.changed.wait_for(lambda: self.pool.jobs == 0, 3))
            execute.assert_called_once()
            self.assertEqual(self.pool.peak_agents, 1)

    def test_correction_cancels_pending_fetch_even_if_provider_returns_late(self):
        run = self.run_visit
        entered, release = threading.Event(), threading.Event()
        def late(url, cancel, model):
            entered.set()
            release.wait(2)
            return PAGE
        with patch('mirror_parallel.fetch_card', side_effect=late), patch.object(self.pool, 'expand'):
            self.act('preview', url=URL, allowFetch=True)
            self.assertTrue(entered.wait(2))
            previous = run.review
            credit(run, OTHER, ARTICLE, direct=True)
            release.set()
            self.assertTrue(previous.cancel.is_set())
            with run.changed:
                self.assertTrue(run.changed.wait_for(lambda:self.pool.jobs == 0, 3))
            self.assertFalse(previous.choices)
            self.assertIsNone(self.station.participant())
            run.timings['nameUpdatedPainted'] = 1
            self.assertNotEqual(self.station.participant()['token'], self.token)
            self.assertFalse(run.screen()['facts'])

    def test_provider_failure_leaves_display_intact(self):
        with patch('mirror_parallel.fetch_card', side_effect=cards.codex.JobError(URL)):
            self.act('preview', url=URL, allowFetch=True)
            with self.run_visit.changed:
                self.assertTrue(self.run_visit.changed.wait_for(lambda:self.pool.jobs == 0, 3))
        self.assertEqual(self.station.participant()['phase'], 'error')
        self.assertNotIn(URL, str(self.run_visit.tasks))
        self.assertEqual(self.run_visit.screen()['facts'], [LINE])


class RouteTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_mac_origin_can_submit(self):
        station = Station('192.168.1.20')
        host = f'127.0.0.1:{PORT}'
        req = SimpleNamespace(headers={'Host':host, 'Origin':'https://example.org'}, remote='127.0.0.1',
                              path='/participant', content_type='application/json', json=AsyncMock(return_value={}))
        with self.assertRaises(web.HTTPForbidden):
            await station.operator(req)
        req.headers['Origin'] = 'http://'+host
        with self.assertRaises(web.HTTPConflict):
            await station.operator(req)
        req.remote = '192.168.1.33'
        with self.assertRaises(web.HTTPForbidden):
            await station.operator(req)
