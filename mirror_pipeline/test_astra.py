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

    def test_luna_can_show_a_name_and_start_discovery_while_astra_is_still_reading(self):
        started, release = threading.Event(), threading.Event()
        def review(*args, **kwargs):
            started.set()
            release.wait(2)
            return proof(NAME, PROFILE)
        self.agent.side_effect = review
        self.begin(ARTICLE, PROFILE)
        try:
            self.assertTrue(started.wait(1))
            with self.visit.changed:
                self.assertTrue(self.visit.changed.wait_for(lambda: self.visit.name and
                    'firstDiscoveryResponse' in self.visit.timings, timeout=1))
            self.assertEqual(self.visit.screen()['name'], NAME)
            self.assertNotIn('astraReviewed', self.visit.timings)
        finally:
            release.set()
        self.drain()
        self.assertEqual(self.visit.screen()['name'], NAME)
        self.assertIn(self.agent.call_count, (1, 2))
        self.assertEqual(self.agent.call_args.args[3], ASTRA)
        self.assertEqual({c.args[0] for c in self.search.call_args_list}, {NAME})

    def test_writer_cannot_win_even_if_both_models_misread_the_byline(self):
        self.agent.return_value = proof(WRITER, ARTICLE)
        self.begin(ARTICLE, PROFILE)
        self.drain()
        self.assertEqual(self.visit.screen()['name'], NAME)
        self.assertTrue(all(c.args[0] == NAME for c in self.search.call_args_list))

    def test_one_exact_subject_passage_sends_name_and_work_before_astra_finishes(self):
        # A publisher may give the subject in running text rather than a caption or h1.
        text = f'Featured artist {NAME} built the rain harp.'
        self.pages[PROFILE] = Page(PROFILE, text, headings=('A studio visit',), matched_image=True)
        credit = dict(proof(NAME, PROFILE), quote=text)
        finding = dict(credit, text='Built the rain harp.', category='project')
        release = threading.Event()
        def review(*args):
            release.wait(3)
            return dict(credit, ambiguity='No separate caption')
        self.agent.side_effect = review
        with patch('reveal_codex.read_source', return_value=dict(credit, identity=credit, findings=[finding])):
            self.begin(PROFILE)
            try:
                with self.visit.changed:
                    self.assertTrue(self.visit.changed.wait_for(
                        lambda: self.visit.visible_facts() and 'firstDiscoveryResponse' in self.visit.timings, 1))
                    self.assertNotIn('astraReviewed', self.visit.timings)
                    view = self.visit.screen()
                    self.assertEqual(view['name'], NAME)
                    self.assertEqual(view['facts'], [finding['text']])
            finally:
                release.set()
            self.drain()
            self.assertEqual(self.visit.screen(), view)

    def test_lone_byline_is_never_the_fallback_subject(self):
        self.agent.return_value = proof(WRITER, ARTICLE)
        self.begin(ARTICLE)
        self.drain()
        self.assertFalse(self.visit.name)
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
            self.assertNotIn('name', self.visit.screen())
            with self.visit.changed:
                self.assertTrue(self.visit.changed.wait_for(lambda: 'astraReviewed' in self.visit.timings, timeout=1))
        finally:
            release.set()
        self.drain()
        self.assertEqual(self.visit.screen()['name'], NAME)
        self.assertEqual(self.fetch.call_count, 2)
        self.assertIn(self.agent.call_count, (1, 2))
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
        self.assertEqual(agent.call_args.args[1:], (self.pool.closed, ASTRA))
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

    def test_uncertain_background_verdict_preserves_the_supported_display(self):
        self.agent.return_value = dict(proof(NAME, PROFILE), ambiguity='Multiple people')
        self.begin(PROFILE)
        self.drain()
        self.assertEqual(self.visit.screen()['name'], NAME)
        self.assertTrue(all(c.args[0] == NAME for c in self.search.call_args_list))

    def test_made_up_quote_is_rejected_even_for_a_real_profile(self):
        self.agent.return_value = dict(proof(NAME, PROFILE), quote=NAME + ' won a prize.')
        self.begin(PROFILE)
        self.drain()
        self.assertEqual(self.visit.screen()['name'], NAME)
        self.assertIn('astraUnresolved', self.visit.timings)
        self.assertTrue(self.search.called)

    def test_reviewer_outage_preserves_a_supported_luna_name(self):
        self.agent.side_effect = TimeoutError('offline')
        self.begin(PROFILE)
        self.drain()
        self.assertEqual(self.visit.screen()['name'], NAME)
        self.assertIn('astraFailed', self.visit.timings)
        self.assertTrue(self.search.called)

    def test_conflicting_equal_credits_can_be_corrected_by_the_reviewer(self):
        other = 'https://example.net/people/other'
        self.pages[other] = Page(other, WRITER, (WRITER,), (WRITER,), matched_image=True)
        ready, release = threading.Event(), threading.Event()
        def lookup(visit, image):
            ready.set()
            release.wait(2)
            return [PROFILE]
        self.begin(other, image_search=lookup)
        try:
            self.assertTrue(ready.wait(1))
            with self.visit.changed:
                self.assertTrue(self.visit.changed.wait_for(lambda: self.visit.name, timeout=1))
            self.assertEqual(self.visit.screen()['name'], WRITER)
        finally:
            release.set()
        self.drain()
        self.assertEqual(self.visit.screen()['name'], NAME)
        self.assertEqual(self.visit.revision, 1)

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
