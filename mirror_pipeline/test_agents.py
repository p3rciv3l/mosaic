"""Agent profiles, concurrency and cancellation with fictional inputs only."""

from contextlib import ExitStack
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from benchmark_research import ARTICLE, NAME, PROFILE
from mirror_agents import ASTRA, STANDARD, ULTRA, AgentSettings
from mirror_reveal import Installation
import reveal_codex as codex
from reveal_research import ASTRA_SECTIONS, ASTRA_TOPICS, Research, SPECIALTIES, Visit
from reveal_sources import Lead, Page


class AgentTests(unittest.TestCase):
    def test_setting_is_shared_and_a_failed_write_leaves_the_old_choice(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'Mosaic' / 'agents.txt'
            settings = AgentSettings(path)
            self.assertEqual(settings.read(), STANDARD)
            settings.save(ASTRA)
            self.assertEqual(AgentSettings(path).read(), ASTRA)
            with patch.object(Path, 'replace', side_effect=OSError), self.assertRaises(OSError):
                settings.save(STANDARD)
            self.assertEqual(settings.read(), ASTRA)
            self.assertEqual(list(path.parent.iterdir()), [path])
            path.write_bytes(b'invalid')
            self.assertEqual(settings.read(), STANDARD)

    def test_every_exec_role_requests_ultra_priority_without_nested_agents(self):
        cancel = threading.Event()
        page = Page(PROFILE, NAME)
        jobs = (lambda: codex.find_sources(PROFILE, 'captions', cancel, ULTRA),
                lambda: codex.read_source(page, cancel, ULTRA, name_only=True),
                lambda: codex.read_source(page, cancel, ULTRA),
                lambda: codex.discover(NAME, [], 'projects', cancel, ULTRA),
                lambda: codex.review_sources([], cancel, ULTRA),
                lambda: codex.execute('fixture', codex.IDENTITY, cancel, ULTRA, 1, parallel_fetch=True))
        with patch('reveal_codex.subprocess.Popen', side_effect=FileNotFoundError) as spawn:
            for job in jobs:
                with self.assertRaises(codex.JobError):
                    job()
            self.assertEqual(spawn.call_count, len(jobs))
            for call in spawn.call_args_list:
                cmd = call.args[0]
                self.assertEqual(cmd[cmd.index('--model') + 1], 'gpt-6.3-astra')
                self.assertIn('model_reasoning_effort="ultra"', cmd)
                self.assertIn('service_tier="priority"', cmd)
                self.assertIn('--no-subagents', cmd)
                self.assertIn(('--disable', 'multi_agent_v2'), list(zip(cmd, cmd[1:])))

    def test_full_team_shares_twenty_slots_and_never_waits_for_a_review_to_show_a_credit(self):
        args = SimpleNamespace(live=True, foreground=True, workers=8, model='gpt-6-luna',
                               browser_model='gpt-6.3-astra', once=False, fixed=False, stills=(),
                               playwright=False, desktop=False)
        app = Installation(args)
        app.session = SimpleNamespace(lens_paused=False)
        run = app.current = Visit()
        run.agent_mode = ASTRA
        run.consent = dict(publicReveal=True, search=True, chrome=True, googleLens=True)
        lead = Lead(PROFILE, ('https://example.org/portrait.jpg',))
        empty = dict(name='', source='', confidence='uncertain', quote='', linkage='', ambiguity='')
        release_page, release_checks, release_jobs = (threading.Event() for _ in range(3))
        lens_started, review_started = threading.Event(), threading.Event()
        scouts, topics = set(), set()
        calls = []

        def record(model, roles=None, role=None):
            with run.changed:
                calls.append(model)
                if roles is not None:
                    roles.add(role)
                run.changed.notify_all()

        def scout(url, role, cancel, model):
            record(model, scouts, role)
            cancel.wait(6)
            return []

        def fetch(lead, cancel):
            release_page.wait(6)
            return Page(PROFILE, NAME, (NAME,), (NAME,), matched_image=True)

        def review(records, cancel, model):
            record(model)
            review_started.set()
            release_checks.wait(6)
            return empty

        def lens(session, model, visit, image):
            record(model)
            lens_started.set()
            release_checks.wait(6)
            return []

        def discover(name, anchors, topic, cancel, model, *, team):
            record(model, topics, topic)
            if team['role'] != topic.split(' — ', 1)[0] or team['inbox']:
                raise AssertionError('Unexpected role or inbox')
            release_jobs.wait(6)
            return dict(identity=dict(name=NAME), findings=[])

        def wait_for(condition):
            with run.changed:
                self.assertTrue(run.changed.wait_for(condition, timeout=2))

        with ExitStack() as stack:
            stack.enter_context(patch('mirror_reveal.parallel_search', side_effect=lens))
            stack.enter_context(patch('reveal_research.fetch_page', side_effect=fetch))
            stack.enter_context(patch('reveal_codex.find_sources', side_effect=scout))
            stack.enter_context(patch('reveal_codex.review_sources', side_effect=review))
            stack.enter_context(patch('reveal_codex.discover', side_effect=discover))
            reader = stack.enter_context(patch('reveal_codex.read_source',
                return_value=dict(identity=empty, findings=[])))
            pool = app.research_for(run)
            try:
                pool.begin([lead], early=True)
                wait_for(lambda: len(scouts) == 20)
                self.assertEqual(scouts, set(ASTRA_SECTIONS))
                self.assertFalse(lens_started.is_set())
                pool.begin([lead])
                self.assertTrue(lens_started.wait(1))
                release_page.set()
                self.assertTrue(review_started.wait(1))
                wait_for(lambda: run.name == NAME and len(topics) == 18)
                self.assertEqual(pool.active_agents, 20)
                self.assertEqual(run.screen()['name'], NAME)
                self.assertNotIn('astraReviewed', run.timings)
                release_checks.set()
                wait_for(lambda: len(topics) == 20)
                self.assertEqual(topics, set(ASTRA_TOPICS))
                self.assertEqual(pool.active_discovery, 20)
                self.assertEqual(pool.peak_agents, 20)
                self.assertEqual(set(calls), {ULTRA})
                release_jobs.set()
                wait_for(lambda: not pool.jobs)
                self.assertTrue(reader.called)
                self.assertEqual({call.args[2] for call in reader.call_args_list}, {ULTRA})
            finally:
                release_page.set()
                release_checks.set()
                release_jobs.set()
                run.stop()
                pool.agents.shutdown(wait=True)
                pool.fetch.shutdown(wait=True)


class SwarmTests(unittest.TestCase):
    """Run the scheduler, prompt construction and evidence checks with fictional replies."""

    SCREENING = 'Screened Night Garden at the River Film Festival.'
    CREDIT = 'Directed the short film Night Garden.'
    PRIZE = 'Received the River audience prize for Night Garden.'

    def setUp(self):
        self.run = Visit()
        self.run.consent = dict(publicReveal=True, search=True)
        self.pool = self.run.research = Research(self.run, 20, ULTRA, continuous=True)
        self.release = threading.Event()
        self.started = threading.Event()
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch('reveal_research.threading.Timer.start'))
        self.fetch = stack.enter_context(patch('reveal_research.fetch_page'))
        self.exec = stack.enter_context(patch('reveal_codex.execute'))
        self.log = stack.enter_context(patch('reveal_research.log'))
        self.addCleanup(self.finish)

    def finish(self):
        self.run.stop()
        self.release.set()
        self.pool.agents.shutdown(wait=True)
        self.pool.fetch.shutdown(wait=True)

    def wait_for(self, condition):
        with self.run.changed:
            self.assertTrue(self.run.changed.wait_for(condition, timeout=2))

    def start(self):
        text = ' '.join([NAME, self.SCREENING, self.CREDIT, self.PRIZE])
        self.run.identify(NAME, self.fact(NAME), Page(PROFILE, text, links=(ARTICLE,)))

    @staticmethod
    def fact(text, recipient='', url=PROFILE):
        return dict(text=text, quote=text, source=url, category='project', confidence='high',
                    linkage='Fictional program', ambiguity='', pass_to=recipient)

    @staticmethod
    def answer(*facts, name=NAME):
        return dict(identity=dict(name=name), findings=list(facts))

    @staticmethod
    def payload(prompt):
        return json.loads(prompt[prompt.index('{"participant":'):])

    def test_busy_recipient_gets_one_turn_and_can_reply_with_independently_verified_work(self):
        turns = []
        def reply(prompt, schema, *args, **kwargs):
            team = self.payload(prompt)['team']
            role = team['role']
            turns.append((team, schema))
            if role == 'Awards':
                if team['inbox']:
                    return self.answer(self.fact(self.PRIZE, 'Film'))
                self.started.set()
                self.release.wait(5)
            if role == 'Film' and not team['inbox']:
                self.started.wait(1)
                return self.answer(self.fact(self.SCREENING, 'Awards'), self.fact(self.CREDIT, 'Awards'),
                                   self.fact('Invented claim.', 'Awards'), self.fact(self.CREDIT, 'Sound'))
            return self.answer()

        self.exec.side_effect = reply
        self.start()
        self.wait_for(lambda: self.pool.handoffs == 2)
        self.assertEqual(len(self.pool.inboxes['Awards']), 2)
        self.assertEqual(self.run.screen()['facts'], [self.SCREENING, self.CREDIT])
        self.assertEqual(sum(t['role'] == 'Awards' for t, _ in turns), 1)
        self.release.set()
        self.wait_for(lambda: not self.pool.jobs)
        self.assertEqual(len(turns), 22)
        for team, schema in turns:
            choices = schema['properties']['findings']['items']['properties']['pass_to']['enum']
            self.assertEqual(set(choices), (set(SPECIALTIES) - {team['role']}) | {''})
        awards, film = [t for t, _ in turns if t['inbox']]
        self.assertEqual(awards['role'], 'Awards')
        self.assertEqual(awards['known'], [self.SCREENING, self.CREDIT])
        self.assertEqual(awards['inbox'], [dict(sender='Film', text=s, quote=s, source=PROFILE)
                                           for s in (self.SCREENING, self.CREDIT)])
        self.assertEqual(film['role'], 'Film')
        self.assertEqual(film['inbox'][0]['sender'], 'Awards')
        self.assertEqual(film['inbox'][0]['quote'], self.PRIZE)
        self.assertEqual(self.run.screen()['facts'], [self.SCREENING, self.CREDIT, self.PRIZE])
        self.assertFalse(self.pool.inboxes or self.pool.assigned)
        self.assertNotIn(NAME, str(self.log.call_args_list))
        self.assertNotIn(self.SCREENING, str(self.log.call_args_list))

    def test_name_change_cancels_a_pending_handoff_and_rejects_the_late_answer(self):
        new_turns = []
        def reply(prompt, *args, **kwargs):
            data = self.payload(prompt)
            if data['participant'] != NAME:
                new_turns.append(data)
                return self.answer(name=data['participant'])
            if data['team']['role'] == 'Awards':
                self.started.set()
                self.release.wait(5)
                return self.answer(self.fact(self.PRIZE, 'Film'))
            if data['team']['role'] == 'Film':
                self.started.wait(1)
                return self.answer(self.fact(self.SCREENING, 'Awards'))
            return self.answer()

        self.exec.side_effect = reply
        self.start()
        self.wait_for(lambda: 'Awards' in self.pool.inboxes)
        old = self.pool.discovery_cancel
        name = 'Ari Gale'
        self.run.identify(name, dict(source=ARTICLE, quote=name), Page(ARTICLE, name, (name,), (name,)))
        self.assertTrue(old.is_set())
        self.release.set()
        self.wait_for(lambda: not self.pool.jobs)
        self.assertEqual(len(new_turns), 20)
        self.assertFalse(self.pool.handoffs or self.pool.inboxes or self.pool.recent)
        self.assertNotIn(NAME, str(new_turns))
        self.assertNotIn(self.SCREENING, str(new_turns))
        self.assertFalse(self.run.screen()['facts'])

    def test_two_specialists_share_one_inflight_page_read_and_cannot_route_to_invalid_roles(self):
        def fetch(lead, cancel):
            self.release.wait(5)
            return Page(ARTICLE, ' '.join([NAME, self.CREDIT, self.PRIZE]))
        def reply(prompt, *args, **kwargs):
            role = self.payload(prompt)['team']['role']
            if role == 'Film':
                return self.answer(self.fact(self.CREDIT, 'Film', ARTICLE))
            if role == 'Awards':
                return self.answer(self.fact(self.PRIZE, 'Invalid role', ARTICLE))
            return self.answer()
        self.fetch.side_effect = fetch
        self.exec.side_effect = reply
        self.start()
        self.wait_for(lambda: len(self.pool.verifying.get(ARTICLE, [])) == 2)
        self.release.set()
        self.wait_for(lambda: not self.pool.jobs)
        self.assertEqual(self.fetch.call_count, 1)
        self.assertEqual(set(self.run.screen()['facts']), {self.CREDIT, self.PRIZE})
        self.assertFalse(self.pool.verifying or self.pool.handoffs)
        self.assertEqual(self.exec.call_count, 20)
