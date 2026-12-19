"""Fictional source pages. No browser, photos, live searches or model calls."""

from contextlib import ExitStack
from functools import partial
import threading
import unittest
from unittest.mock import Mock, patch

from benchmark_research import ARTICLE, NAME, PROFILE
from mirror_lens import parallel_search
from reveal_research import Research, Visit
from reveal_sources import Lead, Page, lens_image, warm_reader


WRITER = 'Elio Drake'
IMAGE = 'https://example.org/portrait.jpg'
ASTRA = 'gpt-6.3-astra'


def proof(name, url):
    return dict(name=name, quote=name, source=url, confidence='high', ambiguity='',
                linkage='Individual credit')


class ReviewTests(unittest.TestCase):
    def setUp(self):
        warm_reader()
        self.visit = Visit()
        self.visit.consent = dict(publicReveal=True, search=True, chrome=True, googleLens=True)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.addCleanup(self.visit.stop)
        self.pages = {ARTICLE: Page(ARTICLE, 'Written by ' + WRITER),
                      PROFILE: Page(PROFILE, NAME, (NAME,), (NAME,), matched_image=True)}
        self.fetch = self.stack.enter_context(patch('reveal_research.fetch_page',
            side_effect=lambda lead, cancel: self.pages[lead.url]))
        self.stack.enter_context(patch('reveal_codex.find_sources', return_value=[]))
        self.search = self.stack.enter_context(patch('reveal_codex.discover',
            return_value=dict(identity=dict(name=NAME), findings=[])))
        self.stack.enter_context(patch('reveal_codex.read_source', side_effect=self.read))
        self.agent = self.stack.enter_context(patch('reveal_codex.execute', return_value=proof(NAME, PROFILE)))

    def read(self, page, cancel, model, *, name_only):
        credit = proof(WRITER if page.url == ARTICLE else NAME, page.url)
        return credit if name_only else dict(identity=credit, findings=[])

    def begin(self, *urls, **kwargs):
        self.pool = Research(self.visit, 8, 'gpt-6-luna', continuous=True, review_model=ASTRA, **kwargs)
        self.pool.begin([Lead(url, (IMAGE,)) for url in urls])

    def drain(self):
        with self.visit.changed:
            self.assertTrue(self.visit.changed.wait_for(lambda: not self.pool.jobs, timeout=3))

    def test_first_name_remains_private_until_independent_review(self):
        started, release = threading.Event(), threading.Event()
        def review(*args, **kwargs):
            started.set()
            release.wait(2)
            return proof(NAME, PROFILE)
        self.agent.side_effect = review
        self.begin(ARTICLE, PROFILE)
        try:
            self.assertTrue(started.wait(1))
            self.assertNotIn('name', self.visit.screen())
            self.search.assert_not_called()
        finally:
            release.set()
        self.drain()
        self.assertEqual(self.visit.screen()['name'], NAME)
        self.assertEqual(self.agent.call_count, 1)
        self.assertEqual(self.agent.call_args.args[3], ASTRA)
        self.assertEqual({c.args[0] for c in self.search.call_args_list}, {NAME})

    def test_writer_cannot_win_even_if_both_models_misread_the_byline(self):
        self.agent.return_value = proof(WRITER, ARTICLE)
        self.begin(ARTICLE, PROFILE)
        self.drain()
        self.assertNotIn('name', self.visit.screen())
        self.search.assert_not_called()

    def test_lens_can_supply_a_later_credit_before_astra_decides(self):
        ready, release = threading.Event(), threading.Event()
        def lens(visit, url):
            self.assertIs(visit, self.visit)
            self.assertEqual(url, IMAGE)
            ready.set()
            release.wait(2)
            return [PROFILE, PROFILE, ARTICLE, 'http://127.0.0.1/']
        self.begin(ARTICLE, image_search=lens)
        try:
            self.assertTrue(ready.wait(1))
            with self.visit.changed:
                self.assertTrue(self.visit.changed.wait_for(lambda: self.visit.names, timeout=1))
            self.assertNotIn('name', self.visit.screen())
            self.agent.assert_not_called()
        finally:
            release.set()
        self.drain()
        self.assertEqual(self.visit.screen()['name'], NAME)
        self.assertEqual(self.fetch.call_count, 2)
        self.assertEqual(self.agent.call_count, 1)
        self.assertIn(PROFILE, self.agent.call_args.args[0])

    def test_lens_failure_preserves_the_publisher_review(self):
        lookup = Mock(side_effect=TimeoutError('offline'))
        self.begin(PROFILE, image_search=lookup)
        self.drain()
        lookup.assert_called_once_with(self.visit, IMAGE)
        self.assertEqual(self.visit.screen()['name'], NAME)

    def test_astra_lens_runs_during_luna_scouting_even_when_google_fails(self):
        scouting, lens = threading.Event(), threading.Event()
        def scout(*args):
            scouting.set()
            lens.wait(2)
            return []
        def lookup(visit, image):
            if scouting.wait(1):
                lens.set()
            raise TimeoutError('Google unavailable')
        session = Mock()
        session.image_sources.side_effect = lookup
        with patch('reveal_codex.find_sources', side_effect=scout), patch('mirror_lens.astra_search',
                side_effect=lambda google, cancel, model: google()) as agent:
            self.begin(PROFILE, image_search=partial(parallel_search, session, ASTRA))
            self.drain()
        self.assertTrue(lens.is_set())
        self.assertEqual(agent.call_args.args[1:], (self.visit.cancel, ASTRA))
        session.image_sources.assert_called_once_with(self.visit, IMAGE)
        self.assertEqual(self.visit.screen()['name'], NAME)
        self.agent.assert_called_once()

    def test_no_lens_permission_means_no_image_lookup(self):
        self.visit.consent.pop('googleLens')
        lookup = Mock()
        self.begin(PROFILE, image_search=lookup)
        self.drain()
        lookup.assert_not_called()
        self.assertEqual(self.visit.screen()['name'], NAME)

    def test_ambiguity_cannot_unlock_facts(self):
        self.agent.return_value = dict(proof(NAME, PROFILE), ambiguity='Multiple people')
        self.begin(PROFILE)
        self.drain()
        self.assertNotIn('name', self.visit.screen())
        self.search.assert_not_called()

    def test_made_up_quote_is_rejected_even_for_a_real_profile(self):
        self.agent.return_value = dict(proof(NAME, PROFILE), quote=NAME + ' won a prize.')
        self.begin(PROFILE)
        self.drain()
        self.assertNotIn('name', self.visit.screen())
        self.assertIn('astraUnresolved', self.visit.timings)
        self.search.assert_not_called()

    def test_reviewer_outage_does_not_release_an_unchecked_name(self):
        self.agent.side_effect = TimeoutError('offline')
        self.begin(PROFILE)
        self.drain()
        self.assertNotIn('name', self.visit.screen())
        self.assertIn('astraFailed', self.visit.timings)
        self.search.assert_not_called()

    def test_conflicting_portrait_credits_are_not_resolved_by_arrival_order(self):
        other = 'https://example.net/people/other'
        self.pages[other] = Page(other, WRITER, (WRITER,), (WRITER,), matched_image=True)
        self.begin(other, PROFILE)
        self.drain()
        self.assertNotIn('name', self.visit.screen())
        self.search.assert_not_called()

    def test_unmatched_lens_page_cannot_contribute_a_credit(self):
        self.pages[PROFILE] = Page(PROFILE, NAME, (NAME,), (NAME,), matched_image=False)
        self.begin(ARTICLE, image_search=lambda *a: [PROFILE])
        self.drain()
        self.assertFalse(self.visit.name)
        self.assertNotIn(PROFILE, self.visit.pages)
        self.search.assert_not_called()

    def test_photographer_in_a_caption_is_not_a_subject_credit(self):
        self.pages[ARTICLE] = Page(ARTICLE, 'Photo by ' + WRITER, ('Photo by ' + WRITER,),
                                   matched_image=True)
        self.agent.return_value = proof(WRITER, ARTICLE)
        self.begin(ARTICLE)
        self.drain()
        self.assertNotIn('name', self.visit.screen())
        self.search.assert_not_called()

    def test_sensitive_links_are_excluded_before_querying_google(self):
        for url in ('file:///tmp/face.jpg', 'https://127.0.0.1/face.jpg', 'https://pimeyes.com/result.jpg',
                    IMAGE + '?token=private', IMAGE + '?share=private', 'http://example.net/a.jpg'):
            self.assertFalse(lens_image(url))
        self.assertEqual(lens_image(IMAGE), IMAGE)

    def test_stopping_during_review_drops_late_verdict_and_evidence(self):
        started, release = threading.Event(), threading.Event()
        def review(*args, **kwargs):
            started.set()
            release.wait(2)
            return proof(NAME, PROFILE)
        self.agent.side_effect = review
        self.begin(PROFILE)
        try:
            self.assertTrue(started.wait(1))
            self.visit.stop()
        finally:
            release.set()
        self.pool.fetch.shutdown(wait=True)
        self.assertEqual(self.visit.screen(), {})
        self.assertFalse(self.visit.pages or self.visit.names or self.visit.review_credit)
        self.search.assert_not_called()
