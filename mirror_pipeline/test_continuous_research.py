"""Offline exercises of the long-lived scheduler with fictional public credits."""
from contextlib import ExitStack
import threading
import unittest
from unittest.mock import patch

from benchmark_research import ARTICLE, NAME, PROFILE
from reveal_codex import JobError
from reveal_research import Research, TOPICS, Visit, key
from reveal_sources import Lead, Page, warm_reader


def proof(text, url=PROFILE):
    return dict(quote=text, source=url, linkage='Fictional artist credit',
                confidence='high', ambiguity='', task='fixture')


def line(text, url=PROFILE):
    return dict(proof(text, url), text=text, category='project')


def result(*facts, name=NAME):
    return dict(identity=dict(proof(name), name=name), findings=list(facts))


class ContinuousTests(unittest.TestCase):
    def setUp(self):
        warm_reader()
        self.run = Visit()
        self.research = Research(self.run, 20, 'gpt-6-luna', continuous=True)
        self.release = threading.Event()
        stack = ExitStack()
        self.addCleanup(stack.close)
        # Exercise each callback explicitly, including races with cancelled timers.
        stack.enter_context(patch('reveal_research.threading.Timer.start'))
        self.fetch = stack.enter_context(patch('reveal_research.fetch_page'))
        self.read = stack.enter_context(patch('reveal_codex.read_source', return_value=result()))
        self.search = stack.enter_context(patch('reveal_codex.discover', return_value=result()))
        self.addCleanup(self.finish)

    def finish(self):
        self.research.close()
        self.release.set()
        for pool in (self.research.fetch, self.research.agents):
            pool.shutdown(wait=True)
        self.run.stop()

    def drained(self):
        with self.run.changed:
            self.assertTrue(self.run.changed.wait_for(lambda: not self.research.jobs, timeout=3))

    def start(self, *credits):
        self.fetch.return_value = Page(PROFILE, ' '.join([NAME, *credits]), (NAME,), (NAME,))
        self.research.begin([Lead(PROFILE)])

    def tick(self, timer):
        timer.function(*timer.args, **timer.kwargs)
        self.drained()

    def test_verified_lines_feed_new_searches_and_empty_results_wait_for_evidence(self):
        first = 'Made a rain harp.'
        second = 'Recorded the sound of ocean tides.'
        third = 'Exhibited Folded Maps.'
        self.read.return_value = result(line(first))

        def search(name, anchors, topic, cancel, model):
            context = str(anchors[0].get('verified_work', []))
            if second in context:
                return result(line(third), line(second))
            if first in context:
                return result(line(second), line(first))
            return result()

        self.search.side_effect = search
        self.start(first, second, third)
        self.drained()
        self.assertEqual(self.run.phase, 'research')
        self.assertNotIn('researchComplete', self.run.timings)
        self.assertEqual(self.run.screen()['facts'], [first, second, third])
        self.assertLessEqual(self.research.peak_agents, 8)
        self.assertEqual(self.search.call_count, len(TOPICS) + 3)
        self.assertTrue(all(c.args[4] == 'gpt-6-luna' for c in self.search.call_args_list))
        for f in self.run.facts:
            self.research.follow_up(f)
        self.assertEqual(self.research.jobs, 0)
        self.assertEqual(self.search.call_count, len(TOPICS) + 3)

    def test_lines_share_one_source_read_and_are_checked_individually(self):
        credits = ['Wrote a sound score.', 'Built a flute.', 'Sculpted a clay bell.',
                   'Published a short essay.']
        bad = 'Invented a rocket.'
        page = Page(ARTICLE, ' '.join([NAME, *credits]), links=(PROFILE,))
        profile = Page(PROFILE, NAME, (NAME,), (NAME,))
        self.fetch.side_effect = lambda lead, cancel: profile if lead.url == PROFILE else page

        def search(name, anchors, topic, cancel, model):
            if topic == TOPICS[0]:
                return result(line(credits[0], ARTICLE), line(bad, ARTICLE),
                              *(line(text, ARTICLE) for text in credits[1:]),
                              dict(line(credits[0], ARTICLE), text='Built 77 clocks.'))
            return result()

        self.search.side_effect = search
        self.research.begin([Lead(PROFILE)])
        self.drained()
        self.assertEqual(self.run.screen()['facts'], credits)
        self.assertEqual(self.fetch.call_count, 2)
        related = [c for c in self.search.call_args_list if c.args[2] not in TOPICS]
        self.assertEqual(len(related), 1)
        self.assertTrue(all(text in str(related) for text in credits))
        self.assertNotIn(bad, str(related))
        self.assertNotIn('77 clocks', str(related))
        self.assertEqual(list(self.run.anchors), [PROFILE])

    def test_previous_facts_guide_a_fresh_visit(self):
        saved = 'Made a rain harp.'
        self.run.facts.append(dict(who=key(NAME), text=saved, state='shown', evidence=[proof(saved)]))
        self.start()
        self.drained()
        self.assertEqual(self.search.call_count, 8)
        self.assertTrue(all(saved in str(c) for c in self.search.call_args_list))
        self.assertFalse(any(c.args[2] in TOPICS for c in self.search.call_args_list))

    def test_close_interrupts_all_eight_workers_and_retains_visit(self):
        entered = threading.Event()
        tokens = []

        def search(name, anchors, topic, cancel, model):
            tokens.append(cancel)
            if len(tokens) == 8:
                entered.set()
            self.release.wait(3)
            return result(line('Late observation.'))

        self.search.side_effect = search
        self.start('Late observation.')
        self.assertTrue(entered.wait(2))
        self.research.close()
        self.research.close()
        self.assertTrue(all(token.is_set() for token in tokens))
        self.release.set()
        self.drained()
        self.assertFalse(self.run.cancel.is_set())
        self.assertEqual(self.run.name, NAME)
        self.assertFalse(self.run.facts)
        self.assertEqual(self.research.peak_agents, 8)
        self.assertEqual(self.search.call_count, 8)

    def test_slow_verification_is_discarded_even_after_a_switch_back(self):
        entered = threading.Event()
        tokens = []
        stale = 'Late observation.'

        def fetch(lead, cancel):
            if lead.url == PROFILE:
                return Page(PROFILE, NAME, (NAME,), (NAME,))
            tokens.append(cancel)
            entered.set()
            self.release.wait(3)
            return Page(ARTICLE, NAME + ' ' + stale, links=(PROFILE,))

        self.fetch.side_effect = fetch
        self.search.side_effect = lambda *a: result(line(stale, ARTICLE)) if a[2] == TOPICS[0] else result()
        self.run.research = self.research
        self.run.identify(NAME, proof(NAME), Page(PROFILE, NAME))
        self.assertTrue(entered.wait(2))
        with self.run.lock:
            self.search.side_effect = None
            other = 'Fictional Alternate'
            self.run.identify(other, proof(other, ARTICLE), Page(ARTICLE, other, headings=(other,)))
            self.run.identify(NAME, proof(NAME), Page(PROFILE, NAME, (NAME,), (NAME,)))
        self.assertTrue(tokens[0].is_set())
        self.assertEqual(self.run.revision, 2)
        self.release.set()
        self.drained()
        self.assertFalse(self.run.facts)
        self.assertEqual(self.run.name, NAME)

    def test_stronger_candidate_interrupts_old_model_calls_and_drops_stale_idle_timer(self):
        old_jobs = []
        entered = threading.Event()
        other = 'Fictional Alternate'

        def search(name, anchors, topic, cancel, model):
            if name == NAME and topic not in TOPICS:
                old_jobs.append(cancel)
                entered.set()
                self.release.wait(3)
                return result(line('Stale answer.'))
            return result(name=name)

        self.search.side_effect = search
        self.run.research = self.research
        self.run.identify(NAME, proof(NAME), Page(PROFILE, NAME + ' Stale answer.'))
        self.drained()
        timer = self.research.timer
        timer.function(*timer.args)
        self.assertTrue(entered.wait(2))
        self.run.identify(other, proof(other, ARTICLE), Page(ARTICLE, other, (other,), (other,)))
        self.assertTrue(old_jobs[0].is_set())
        self.release.set()
        self.drained()
        self.tick(timer)
        self.assertFalse(self.run.facts)
        self.assertEqual(self.run.name, other)
        self.assertEqual(self.search.call_count, 17)
        self.assertEqual(self.research.timer.interval, 5)
        for call in self.search.call_args_list[-8:]:
            self.assertEqual(call.args[0], other)
            self.assertNotIn(NAME, str(call.args[1]))

    def test_idle_backoff_distinct_scopes_new_evidence_and_cancelled_timer_race(self):
        credit = 'Made a rain harp.'
        self.start(credit)
        self.drained()
        for i, delay in enumerate((5, 10, 20, 40, 60, 60, 60, 60, 60, 60)):
            timer = self.research.timer
            self.assertEqual(timer.interval, delay)
            self.tick(timer)
            self.assertEqual(self.search.call_count, 9 + i)
        topics = [c.args[2] for c in self.search.call_args_list]
        self.assertEqual(len(topics), len(set(topics)))
        previous = self.research.timer
        self.run.finding(NAME, line(credit), proof(credit), linked=True)
        self.drained()
        self.assertTrue(previous.finished.is_set())
        self.assertEqual(self.research.timer.interval, 5)
        self.assertEqual(self.search.call_count, len(topics) + 1)
        self.tick(previous)
        self.assertEqual(self.search.call_count, len(topics) + 1)
        last = self.research.timer
        self.research.close()
        self.assertTrue(last.finished.is_set())
        self.tick(last)
        self.assertEqual(self.search.call_count, len(topics) + 1)

    def test_idle_does_not_retry_failed_jobs_or_overrun_history_and_lead_bounds(self):
        self.research.MAX_HISTORY = 4
        self.research.MAX_LEADS = 1
        self.start('Made a rain harp.', 'Showed a map.')
        self.drained()
        self.search.side_effect = JobError('Offline limit')
        self.tick(self.research.timer)
        self.assertIsNone(self.research.timer)
        self.assertEqual(len(self.run.tasks), 4)
        self.assertEqual(self.search.call_count, 9)
        self.search.side_effect = None
        for credit in ('Made a rain harp.', 'Showed a map.'):
            self.run.finding(NAME, line(credit), proof(credit), linked=True)
            self.drained()
        self.assertEqual(len(self.research.explored), 1)
        self.assertEqual(self.search.call_count, 10)
        self.assertIsNone(self.research.timer)

    def test_no_name_is_idle_and_returns_control(self):
        self.fetch.side_effect = ValueError('Fictional page unavailable')
        self.research.begin([Lead(PROFILE)])
        self.drained()
        self.search.assert_not_called()
        self.assertEqual(self.run.phase, 'complete')
        self.assertIsNone(self.research.timer)

    def test_no_leads_do_not_leave_a_waiting_visit(self):
        self.research.begin([])
        self.drained()
        self.assertEqual(self.run.phase, 'complete')
        self.fetch.assert_not_called()
        self.search.assert_not_called()
        self.assertIsNone(self.research.timer)
