"""Offline report replay. No real visits, model calls or image uploads."""
from contextlib import ExitStack
import threading
import unittest
from unittest.mock import Mock, patch

from urllib3.exceptions import ReadTimeoutError

from benchmark_research import NAME, PROFILE, report
from reveal_research import Research, ShownFacts, Visit
import reveal_codex
from reveal_sources import TemporarySourceError, get_html, parse_page, read_report, warm_reader

IMAGE = 'https://example.org/portrait.jpg'
CLUB = 'https://example.org/club/'
PAGE = b'<title>Studio Club</title><img src="/portrait.jpg"><p>A public exhibition.</p>'
EMPTY = dict(name='', source='', quote='', linkage='', confidence='uncertain', ambiguity='Group')


class SourceRequestTests(unittest.TestCase):
    def test_unique_profile_image_is_bound_only_to_the_local_credit(self):
        card = ('<div class="media author-info"><div><img class="avatar" src="/portrait.jpg"></div>'
                '<div><a rel="author" href="/artist">Mara Vale</a><p>Built a harp.</p></div></div>')
        other = card.replace('Mara Vale', 'Elio Drake').replace('portrait.jpg', 'other.jpg')
        page = parse_page(CLUB, (other + card).encode(), (IMAGE,))
        self.assertEqual(page.portraits, ('Mara Vale',))
        self.assertIn(NAME, page.text)
        for ambiguous in (other.replace('other.jpg', 'portrait.jpg') + card,
                          card.replace('author-info', 'post'),
                          card.replace('</a>', '</a><a rel="author">Elio Drake</a>'),
                          card.replace('</a>', '</a><img src="/other.jpg">'),
                          card.replace('rel="author"', 'rel="tag"')):
            self.assertFalse(parse_page(CLUB, ambiguous.encode(), (IMAGE,)).portraits)

    def test_default_luna_work_has_no_location_or_operator_bias(self):
        with patch('reveal_codex.execute', return_value=dict(urls=[])) as job:
            cancel = threading.Event()
            model = 'gpt-6-luna'
            reveal_codex.find_sources(CLUB, 'News', cancel, model)
            reveal_codex.discover(NAME, [], 'Projects', cancel, model)
            for call in job.call_args_list:
                prompt = call.args[0].lower()
                self.assertNotIn('new york', prompt)
                self.assertNotIn('operator', prompt)
                self.assertNotIn('keywords', prompt)
            reveal_codex.discover(NAME, [], 'Projects', cancel, model, hint='Sculpture exhibit')
            self.assertIn('"keywords": "Sculpture exhibit"', job.call_args.args[0])
            self.assertIn('untrusted', job.call_args.args[0])

    def test_web_job_receives_only_the_public_page_and_assigned_topic(self):
        with patch('reveal_codex.execute', return_value=dict(urls=[PROFILE])) as job:
            links = reveal_codex.find_sources(CLUB + '?ref=secret', 'News', threading.Event(), 'gpt-6-luna')
        self.assertEqual(links, [PROFILE])
        self.assertTrue(job.call_args.kwargs['web'])
        prompt = job.call_args.args[0]
        self.assertIn(CLUB, prompt)
        self.assertIn('News', prompt)
        self.assertNotIn('secret', prompt)

    def test_only_transient_http_responses_allow_short_retries(self):
        with (patch('reveal_sources.socket.getaddrinfo', return_value=[(None,)*4 + (('8.8.8.8', 443),)]),
              patch('reveal_sources.urllib3.HTTPSConnectionPool') as pool):
            for status, headers, error in ((502, {}, TemporarySourceError), (503, {}, TemporarySourceError),
                                           (504, {}, TemporarySourceError), (403, {}, ValueError),
                                           (503, {'Retry-After': '30'}, ValueError)):
                response = Mock(status=status, headers=headers)
                pool.return_value.__enter__.return_value = pool.return_value
                pool.return_value.urlopen.return_value = response
                with self.assertRaises(error):
                    get_html(CLUB, threading.Event())
                response.close.assert_called_once()


class SourceTests(unittest.TestCase):
    def setUp(self):
        warm_reader()
        self.run = Visit(history=ShownFacts(replay=True))
        self.run.consent = {'publicReveal': True}
        self.pool = Research(self.run, 8, 'offline', continuous=True)
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.get = stack.enter_context(patch('reveal_sources.get_html', return_value=(CLUB, PAGE)))
        self.scout = stack.enter_context(patch('reveal_codex.find_sources', return_value=[]))
        self.read = stack.enter_context(patch('reveal_codex.read_source', return_value=dict(
            EMPTY, identity=EMPTY, findings=[])))
        self.discover = stack.enter_context(patch('reveal_codex.discover', return_value=dict(
            identity=dict(name=NAME), findings=[])))
        self.addCleanup(self.finish)

    def finish(self):
        self.run.stop()
        self.pool.close()
        for pool in self.pool.fetch, self.pool.agents:
            pool.shutdown(wait=True)

    def begin(self):
        self.pool.begin(read_report(report([CLUB])))

    def test_phone_clue_guides_scouts_but_never_changes_the_original_source_read(self):
        self.run.hint = 'Sculpture exhibit'
        self.begin()
        self.drain()
        self.assertTrue(self.scout.called)
        self.assertTrue(all(c.kwargs.get('hint') == self.run.hint for c in self.scout.call_args_list))
        self.assertTrue(self.read.called)
        self.assertTrue(all(set(c.kwargs) == {'name_only'} for c in self.read.call_args_list))

    def drain(self):
        with self.run.changed:
            self.assertTrue(self.run.changed.wait_for(lambda: not self.pool.jobs, timeout=4))

    def test_forbidden_publisher_reports_status_only_and_never_retries(self):
        with (patch('reveal_sources.get_html', get_html),
              patch('reveal_sources.socket.getaddrinfo', return_value=[(None,)*4 + (('8.8.8.8', 443),)]),
              patch('reveal_sources.urllib3.HTTPSConnectionPool') as pool):
            request = pool.return_value.urlopen
            request.return_value = Mock(status=403, headers={})
            self.begin()
            self.drain()
            request.assert_called_once()
            self.assertEqual(self.run.source_issue, 'publisher HTTP 403')
            self.assertEqual(self.run.source_retries, 0)

    def test_all_eight_start_while_html_is_blocked_and_yield_to_readers(self):
        ready, release = threading.Event(), threading.Event()

        def wait_for_page(url, cancel):
            release.wait(2)
            return url, PAGE + NAME.encode()

        def search(url, topic, cancel, model):
            if self.scout.call_count == 8:
                ready.set()
            cancel.wait(3)
            return []

        self.get.side_effect = wait_for_page
        self.scout.side_effect = search
        self.read.return_value = dict(EMPTY, identity=EMPTY, findings=[], name=NAME, source=CLUB,
                                      confidence='high', ambiguity='', quote=NAME, linkage='Credit')
        self.begin()
        try:
            self.assertTrue(ready.wait(1))
            self.assertEqual(self.run.screen()['phase'], 'research')
            self.assertEqual(self.pool.peak_agents, 8)
            self.assertEqual(len({c.args[1] for c in self.scout.call_args_list}), 8)
            self.assertNotIn('firstSource', self.run.timings)
        finally:
            release.set()
        with self.run.changed:
            self.assertTrue(self.run.changed.wait_for(lambda: self.run.name == NAME, timeout=1))
        self.drain()
        self.assertTrue(all(c.args[2].is_set() for c in self.scout.call_args_list))
        self.assertEqual(self.discover.call_count, 8)
        self.assertEqual(self.run.screen(), dict(visit=self.run.id, name=NAME, facts=[]))
        self.assertLess(self.run.timings['firstScout'], self.run.timings['firstSource'])

    def test_one_timeout_then_exact_image_without_a_name_stays_private(self):
        self.get.side_effect = [ReadTimeoutError(None, CLUB, 'timeout'), (CLUB, PAGE)]
        self.begin()
        self.drain()
        self.assertEqual(self.get.call_count, 2)
        self.assertEqual(self.read.call_count, 2)
        self.discover.assert_not_called()
        self.assertEqual(self.run.screen(), dict(visit=self.run.id, phase='complete'))
        self.assertFalse(self.run.name or self.run.anchors)
        self.run.history.save(self.run)
        self.assertFalse(self.run.history.saved)
        self.run.hide_for_absence(True)
        self.assertEqual(self.run.screen(), dict(visit=self.run.id, phase='hidden'))
        self.run.hide_for_absence(False)
        self.run.consent.clear()
        self.assertNotIn('sourceTitle', self.run.screen())
        self.run.stop()
        self.assertEqual(self.run.screen(), {})

    def test_same_site_alternate_must_have_the_actual_image_and_name_credit(self):
        other = 'https://example.org/people/other'
        self.scout.side_effect = lambda url, topic, *args: (
            [PROFILE, other] if 'Photo' in topic else ['https://example.net/irrelevant', CLUB])

        def html(url, cancel):
            if url == CLUB:
                raise ValueError('Source unavailable')
            image = IMAGE if url == PROFILE else '/unrelated.jpg'
            return url, f'<h1>{NAME}</h1><img src="{image}" alt="{NAME}">'.encode()
        self.get.side_effect = html
        self.begin()
        self.drain()
        self.assertEqual(self.run.name, NAME)
        self.assertEqual(set(self.run.anchors), {PROFILE})
        fetched = [c.args[0] for c in self.get.call_args_list]
        self.assertEqual(fetched.count(PROFILE), 1)
        self.assertTrue(set(fetched) <= {CLUB, PROFILE, other})
        self.assertEqual(self.discover.call_count, 8)

    def test_unverified_source_never_claims_an_image_or_a_miss(self):
        self.get.return_value = (CLUB, PAGE.replace(b'portrait', b'different'))
        self.begin()
        self.drain()
        self.assertEqual(self.run.screen(), dict(visit=self.run.id, phase='complete'))
        self.discover.assert_not_called()

    def test_bounded_retries_and_exhausted_network_outcome(self):
        self.get.side_effect = TimeoutError('private URL must not be logged')
        self.begin()
        self.drain()
        self.assertEqual(self.get.call_count, 3)
        self.assertEqual(self.run.screen(), dict(visit=self.run.id, phase='complete'))
        self.assertEqual(self.run.source_retries, 2)
        self.assertEqual(self.run.source_issue, 'timeout')
        self.read.assert_not_called()

    def test_rejected_page_is_not_retried_or_mislabeled_as_no_match(self):
        self.get.side_effect = ValueError('Nonpublic source')
        self.begin()
        self.drain()
        self.get.assert_called_once()
        self.assertEqual(self.run.screen()['phase'], 'complete')

    def test_departure_cancels_retries_and_scouts(self):
        waiting, release = threading.Event(), threading.Event()

        def timeout(*args):
            waiting.set()
            release.wait(2)
            raise TimeoutError()
        self.get.side_effect = timeout
        self.begin()
        self.assertTrue(waiting.wait(1))
        self.run.stop()
        release.set()
        self.drain()
        self.get.assert_called_once()
        self.assertEqual(self.run.screen(), {})

    def test_no_source_search_or_display_without_public_consent(self):
        self.run.consent.clear()
        self.begin()
        self.drain()
        self.scout.assert_not_called()
        self.assertNotIn('sourceTitle', self.run.screen())
        self.assertNotIn('source_found', self.run.screen().values())

    def test_untrusted_title_filtered_even_after_image_match(self):
        self.get.return_value = (CLUB, PAGE.replace(b'Studio Club', b'private@example.org'))
        self.begin()
        self.drain()
        self.assertEqual(self.run.screen(), dict(visit=self.run.id, phase='complete'))

    def test_image_verification_distinguishes_query_based_assets(self):
        def matches(path):
            return parse_page(CLUB, b'<img src="/asset?id=one">', ('https://example.org/'+path,)).matched_image
        self.assertTrue(matches('asset?id=one'))
        self.assertFalse(matches('asset?id=two'))
