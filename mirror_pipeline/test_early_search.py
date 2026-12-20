"""Synthetic publisher reads before a delayed report, without browser or model calls."""

from contextlib import ExitStack
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from benchmark_research import ARTICLE, NAME, PROFILE, report
from mirror_foreground import PhotoRetry
from mirror_reveal import Installation
from reveal_research import Visit
from reveal_sources import Lead, Page, warm_reader


IMAGE = 'https://example.org/portrait.jpg'
EMPTY = dict(name='', source='', confidence='uncertain', quote='', linkage='', ambiguity='No credit')
PROFILE_PAGE = Page(PROFILE, NAME, (NAME,), (NAME,), matched_image=True)


class EarlySearchTests(unittest.TestCase):
    def setUp(self):
        warm_reader()
        args = SimpleNamespace(live=True, foreground=True, workers=8, model='gpt-6-luna',
                               browser_model='gpt-6.3-astra', once=False, fixed=False, stills=(),
                               playwright=False, desktop=False, retry=PhotoRetry())
        self.app = Installation(args)
        self.run = self.app.current = Visit()
        self.run.consent = dict(publicReveal=True, search=True, chrome=True, googleLens=True)
        self.run.status('browser')
        self.run.timings['searchStarted'] = 1
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.release = Event()
        self.addCleanup(self.cleanup_workers)
        self.fetch = stack.enter_context(patch('reveal_research.fetch_page', return_value=PROFILE_PAGE))
        self.review = stack.enter_context(patch('reveal_codex.review_sources', return_value=EMPTY))
        self.scout = stack.enter_context(patch('reveal_codex.find_sources', return_value=[]))
        stack.enter_context(patch('reveal_codex.read_source', return_value=dict(EMPTY, identity=EMPTY, findings=[])))
        stack.enter_context(patch('reveal_codex.discover', return_value=dict(identity=dict(name=NAME), findings=[])))
        stack.enter_context(patch('reveal_codex.execute', side_effect=AssertionError('unexpected model')))

    def cleanup_workers(self):
        pool = self.run.research
        self.run.stop()
        self.release.set()
        if pool:
            pool.agents.shutdown(wait=True)
            pool.fetch.shutdown(wait=True)

    def until(self, predicate):
        with self.run.changed:
            self.assertTrue(self.run.changed.wait_for(predicate, timeout=2))

    def test_early_name_and_one_pool_across_report_merge(self):
        self.app.early_sources(self.run, [Lead(PROFILE, (IMAGE,))])
        pool = self.run.research
        self.until(lambda: not pool.jobs)
        self.assertEqual(self.run.screen()['name'], NAME)
        self.assertEqual(self.run.phase, 'browser')
        self.assertTrue(self.run.report_pending)
        self.assertIn('firstDiscoveryResponse', self.run.timings)
        self.assertIn('astraReviewed', self.run.timings)
        self.assertNotIn('report', self.run.timings)
        self.app.report(self.run, report([PROFILE, ARTICLE]))
        self.until(lambda: not pool.jobs)
        self.assertIs(pool, self.run.research)
        self.assertFalse(self.run.report_pending)
        self.assertCountEqual([c.args[0].url for c in self.fetch.call_args_list], [PROFILE, ARTICLE])
        self.assertLessEqual(self.scout.call_count, 8)

    def test_pdf_image_supersedes_slow_unpaired_early_read(self):
        started = Event()
        def fetch(lead, cancel):
            if not lead.images:
                started.set()
                self.release.wait(4)
                return Page(PROFILE, 'Outdated page')
            return PROFILE_PAGE
        self.fetch.side_effect = fetch
        self.app.early_sources(self.run, [Lead(PROFILE)])
        self.assertTrue(started.wait(1))
        self.app.report(self.run, report([PROFILE]))
        self.until(lambda: self.run.name == NAME)
        self.release.set()
        self.until(lambda: not self.run.research.jobs)
        self.assertEqual(self.run.pages[PROFILE], PROFILE_PAGE)
        self.assertEqual(self.fetch.call_count, 2)

    def test_only_slow_astra_remaining_at_report_merge_cannot_delay_retry(self):
        started = Event()
        def slow_review(*args):
            started.set()
            self.release.wait(4)
            return EMPTY
        self.review.side_effect = slow_review
        self.fetch.return_value = Page(ARTICLE, 'No subject credit')
        self.app.early_sources(self.run, [Lead(ARTICLE, (IMAGE,))])
        self.assertTrue(started.wait(1))
        self.until(lambda: self.run.research.jobs == 1)
        self.assertFalse(self.app.args.retry.is_set())
        self.app.report(self.run, report([ARTICLE]))
        self.until(lambda: self.app.args.retry.is_set())
        self.release.set()
        self.until(lambda: not self.run.research.jobs)
        self.assertEqual(self.run.phase, 'retrying')
        self.assertNotIn('astraReviewed', self.run.timings)

    def test_departure_ignores_late_browser_callbacks_and_publisher_reply(self):
        started = Event()
        def fetch(*args):
            started.set()
            self.release.wait(4)
            return PROFILE_PAGE
        self.fetch.side_effect = fetch
        leads = [Lead(PROFILE, (IMAGE,))]
        self.app.early_sources(self.run, leads)
        self.assertTrue(started.wait(1))
        pool = self.run.research
        self.app.end(self.run)
        self.app.early_sources(self.run, leads)
        self.app.report(self.run, report([PROFILE]))
        self.release.set()
        self.until(lambda: not pool.jobs)
        self.assertFalse(self.run.screen() or self.run.pages or self.run.research)
        self.assertFalse(self.app.args.retry.is_set())
        self.review.assert_not_called()
        self.fetch.assert_called_once()
