"""Synthetic visits and mocked CDP. Never contact a browser or a site."""

from pathlib import Path
from types import SimpleNamespace
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

import mirror_playwright as driver
from mirror_queue import sha256_image
from reveal_codex import JobError
from reveal_research import Visit


class SessionBrowserTests(unittest.TestCase):
    def test_site_log_allows_only_recognized_notices(self):
        locator = Mock()
        with patch.object(driver,'log') as log:
            locator.all_inner_texts.return_value = ['https://private.invalid', 'We haven’t found any results with your face.']
            driver.log_notice(locator,driver.NO_RESULTS,'No match.')
            log.assert_called_once_with('PIMEYES','Displayed “We haven’t found any results with your face.”')
            locator.all_inner_texts.return_value = ['No matches found. Private Name']
            driver.log_notice(locator,driver.NO_RESULTS,'No match.')
            log.assert_called_with('PIMEYES','No match.')
            self.assertNotIn('private',str(log.call_args_list).lower())

    def test_zero_matches_needs_explicit_unavailable_report_and_no_active_load(self):
        page = Mock()
        notice = page.get_by_text.return_value.filter.return_value
        notice.count.return_value = 1
        page.locator.return_value.count.return_value = 0
        counts = {'zero': 1, 'reports': 2}
        def controls(page, pattern):
            control = Mock()
            control.count.return_value = counts['zero' if '0 best' in pattern else 'reports']
            return control
        driver.control.side_effect = controls
        self.assertEqual(driver.empty_report_since(page, None, 2), 2)
        self.assertEqual(driver.empty_report_since(page, 2, 7), 2)
        notice.count.return_value = 0
        self.assertIsNone(driver.empty_report_since(page, 2, 7))
        notice.count.return_value = 1
        page.locator.return_value.count.return_value = 1
        self.assertIsNone(driver.empty_report_since(page, 2, 7))
        page.locator.return_value.count.return_value = 0
        for missing in counts:
            with patch.dict(counts, {missing: 0}):
                self.assertIsNone(driver.empty_report_since(page, 2, 7))

    def test_no_results_notice_is_terminal_without_matching_alert_advertising(self):
        for notice in ("We Haven't Found Any Results With Your Face.",
                       "We Haven’t Found Any Results With Your Face.", 'No matches found.'):
            self.assertRegex(notice, driver.NO_RESULTS)
        self.assertNotRegex('Stay Updated On New Results', driver.NO_RESULTS)
        self.assertNotRegex('Best Match', driver.NO_RESULTS)

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.downloads = Path(folder.name).resolve()
        self.shutdown = threading.Event()
        engine = self.mock('sync_playwright').return_value.start.return_value
        self.engine = engine
        self.connect = engine.chromium.connect_over_cdp
        self.browser = self.connect.return_value
        self.browser.is_connected.return_value = True
        self.context = Mock()
        self.browser.contexts = [self.context]
        self.other = Mock()
        self.page = self.context.new_page.return_value
        self.context.pages = [self.other, self.page]
        self.page.is_closed.return_value = False
        self.page.url = 'about:blank'
        self.page.evaluate.return_value = 'Mozilla/5.0 Chrome/150.0.0.0 Safari/537.36'
        self.page.goto.side_effect = lambda url, **kwargs: setattr(self.page, 'url', url)
        self.field = self.page.locator.return_value
        self.field.count.return_value = 1
        self.field.input_value.return_value = ''
        self.prompts = [Mock() for _ in range(3)]
        for prompt in self.prompts:
            prompt.count.return_value = 0
        self.mock('access_prompts', return_value=self.prompts)
        self.mock('decline_cookies', return_value=False)
        self.mock('control').return_value.count.return_value = 0
        # An earlier update may have wrapped the resident session's _search.
        # Use the build's original entry point, as the actual loader does.
        session_search = driver.run_search.session_search
        self.search = self.mock('run_search', return_value=driver.result('no_match'))
        self.search.session_search = session_search
        self.session = driver.SessionBrowser(self.downloads)
        self.addCleanup(self.session.close)

    def mock(self, attr, **kwargs):
        p = patch.object(driver, attr, **kwargs)
        self.addCleanup(p.stop)
        return p.start()

    def visit(self):
        run = Visit()
        run.consent = dict(search=True, publicReveal=True, chrome=True)
        run.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(run.scratch.cleanup)
        photo = Path(run.scratch.name).resolve() / 'frame-01.jpg'
        photo.write_bytes(b'\xff\xd8\xffsynthetic\xff\xd9')
        run.photos, run.hashes = [photo], [sha256_image(photo)]
        return run

    def test_one_connection_one_owned_tab_and_fresh_home_per_visit(self):
        self.session.prepare(self.shutdown)
        attempts = []

        def submit(page, run, photo, report, stop, *, validate):
            self.assertIs(page, self.page)
            self.assertEqual(page.url, driver.HOME)
            self.assertEqual(photo, run.photos[0])
            self.assertEqual(report, self.downloads / f'mirror-{run.id}.pdf')
            self.assertIs(stop, run.cancel)
            validate(page)
            page.url = driver.HOME + '/results'
            attempts.append(threading.get_ident())
            return driver.result('no_match')

        self.search.side_effect = submit
        for _ in range(2):
            run = self.visit()
            self.assertEqual(self.session.search(run)['status'], 'no_match')
            with self.assertRaises(JobError):
                self.session.search(run)
        self.assertEqual(len(attempts), 2)
        self.assertEqual(len(set(attempts)), 1)
        self.assertNotEqual(attempts[0], threading.get_ident())
        self.session.close()
        self.session.close()
        self.connect.assert_called_once()
        self.assertEqual(self.connect.call_args.args, ('http://127.0.0.1:9222',))
        self.assertIs(self.connect.call_args.kwargs['no_defaults'], True)
        self.context.new_page.assert_called_once_with()
        self.assertEqual(sum(c.args == (driver.HOME,) for c in self.page.goto.call_args_list), 2)
        self.page.close.assert_called_once()
        self.engine.stop.assert_called_once()
        self.browser.close.assert_not_called()
        self.context.close.assert_not_called()
        self.assertEqual(self.other.mock_calls, [])

    def test_real_miss_then_batch_timeout_keeps_notice_and_uses_only_fresh_frames(self):
        self.session.prepare(self.shutdown)
        selected = []
        def select(page, run, photo, report, stop, *, validate):
            validate(page)
            driver.select_file(run, photo, self.field, None)
            selected.append(run.timings['photoCount'])
            if len(selected) in (2, 4, 5):
                run.timings['startTimedOut'] = 16
                raise JobError('Start Search timed out')
            return driver.result('downloaded')
        self.search.side_effect = select
        prior = ()
        for i, outcome in enumerate(('unresolved', 'start_timeout', 'unresolved', 'start_timeout',
                                     'start_timeout'), 1):
            run = self.visit()
            run.consent['cumulative'] = True
            run.frames = (run.photos[0].read_bytes(),) + prior
            for n, frame in enumerate(prior, 2):
                path = run.photos[0].with_name(f'frame-{n:02d}.jpg')
                path.write_bytes(frame)
                run.photos.append(path)
                run.hashes.append(sha256_image(path))
            if outcome == 'unresolved':
                self.session.search(run)
                run.timings.update(firstSource=1, firstNameResponse=2, researchComplete=3)
            else:
                with self.assertRaisesRegex(JobError, 'Start Search timed out'):
                    self.session.search(run)
            run.status('retrying' if i < 4 else 'exhausted', outcome)
            prior = run.frames if i < 4 else ()
            if i == 4:
                self.assertEqual(run.screen()['phase'], 'exhausted')
            if i == 5:
                self.assertEqual(run.screen()['phase'], 'blocked')
                self.assertTrue(run.retry_state.single_only)
                self.assertFalse(run.retry_state.checked)
            run.stop()
        self.assertEqual(selected, [1, 2, 1, 1, 1])

    def test_lens_uses_only_the_authorized_report_url_on_one_separate_tab(self):
        image = 'https://example.org/picture.jpg'
        self.session.prepare(self.shutdown)
        run = self.visit()
        self.search.return_value = driver.result('downloaded', 'report.pdf')
        self.session.search(run)
        run.pdf_hash = 'a' * 64
        run.timings.update(pdfVerified=1, report=2)
        run.lens_image = image
        owned = Mock(url='about:blank')
        owned.is_closed.return_value = False
        self.context.new_page.return_value = owned
        with patch.object(driver, 'search_lens', return_value=['https://example.net/work']) as lookup:
            with self.assertRaises(JobError):
                self.session.image_sources(run, image)
            run.consent['googleLens'] = True
            with self.assertRaises(JobError):
                self.session.image_sources(run, 'https://example.com/unrelated.jpg')
            self.assertEqual(self.session.image_sources(run, image), ['https://example.net/work'])
            with self.assertRaises(JobError):
                self.session.image_sources(run, image)
            self.assertEqual(lookup.call_count, 1)
            self.assertEqual(lookup.call_args.args[:2], (owned, image))
            self.assertNotIn(str(run.photos[0]), str(lookup.call_args))
            owned.close.assert_called_once()
            self.assertEqual(self.other.mock_calls, [])

    def test_google_challenge_pauses_only_lens_for_the_rest_of_the_session(self):
        image = 'https://example.org/picture.jpg'
        self.session.prepare(self.shutdown)
        owned = Mock(url='about:blank')
        owned.is_closed.return_value = False
        self.context.new_page.return_value = owned
        def blocked(page, link, guard):
            page.url = 'https://www.google.com/sorry/index?private=1'
            raise driver.Error('Execution context was destroyed')
        with patch.object(driver, 'search_lens', side_effect=blocked) as lookup:
            for _ in range(2):
                run = self.visit()
                self.search.return_value = driver.result('downloaded', 'report.pdf')
                self.session.search(run)
                run.consent['googleLens'] = True
                run.pdf_hash, run.lens_image = 'a' * 64, image
                run.timings['pdfVerified'] = 2
                self.assertEqual(self.session.image_sources(run, image), [])
            self.assertEqual(lookup.call_count, 1)
            self.assertEqual(self.search.call_count, 2)
            owned.close.assert_not_called()
            self.assertEqual(self.other.mock_calls, [])

    def replacement_tab(self):
        fresh = Mock(url='about:blank')
        fresh.is_closed.return_value = False
        fresh.evaluate.return_value = 'Mozilla/5.0 Chrome/150.0.0.0 Safari/537.36'
        fresh.goto.side_effect = lambda url, **kwargs: setattr(fresh, 'url', url)
        fresh.locator.return_value = self.field
        self.context.new_page.return_value = fresh
        return fresh

    def test_closed_warm_tab_replaced_on_same_connection_before_upload(self):
        self.session.prepare(self.shutdown)
        fresh = self.replacement_tab()
        self.page.is_closed.return_value = True
        run = self.visit()
        self.session.search(run)
        self.assertEqual(self.search.call_args.args[:2], (fresh, run))
        self.search.assert_called_once()
        self.connect.assert_called_once()
        self.assertEqual(self.context.new_page.call_count, 2)
        self.assertFalse(self.other.mock_calls)

    def test_close_event_delivered_during_home_check_uses_fresh_owned_tab(self):
        from playwright._impl._errors import TargetClosedError
        self.session.prepare(self.shutdown)
        fresh = self.replacement_tab()
        self.field.input_value.side_effect = [TargetClosedError(), '']
        run = self.visit()
        self.session.search(run)
        self.search.assert_called_once()
        self.assertEqual(self.search.call_args.args[:2], (fresh, run))
        self.connect.assert_called_once()

    def test_picker_target_loss_recovered_once_only_before_file_handoff(self):
        from playwright._impl._errors import TargetClosedError
        self.session.prepare(self.shutdown)
        fresh = self.replacement_tab()
        run = self.visit()
        self.search.side_effect = [TargetClosedError(), driver.result('no_match')]
        self.session.search(run)
        self.assertEqual([c.args[0] for c in self.search.call_args_list], [self.page, fresh])
        self.assertEqual(self.context.new_page.call_count, 2)
        self.search.side_effect = TargetClosedError()
        run = self.visit()
        with self.assertRaises(JobError):
            self.session.search(run)
        self.assertIn('pickerTimedOut', run.timings)
        self.assertEqual(self.context.new_page.call_count, 3)

    def test_closed_target_during_file_handoff_never_replays(self):
        from playwright._impl._errors import TargetClosedError
        self.session.prepare(self.shutdown)
        def handoff(page, run, *args, **kwargs):
            run.timings['browserReady'] = .5
            self.page.is_closed.return_value = True
            raise TargetClosedError()
        self.search.side_effect = handoff
        run = self.visit()
        for _ in range(2):
            with self.assertRaises(JobError):
                self.session.search(run)
        self.assertNotIn('pickerTimedOut', run.timings)
        self.search.assert_called_once()
        self.context.new_page.assert_called_once()

    def test_disconnected_chrome_before_new_visit_gets_a_fresh_tab_and_no_repeat(self):
        self.session.prepare(self.shutdown)
        first = self.visit()
        self.session.search(first)
        self.browser.is_connected.return_value = False
        replacement = Mock(contexts=[self.context])
        replacement.is_connected.return_value = True
        self.connect.return_value = replacement
        fresh = self.replacement_tab()
        with self.assertRaises(JobError):
            self.session.search(first)
        self.connect.assert_called_once()
        second = self.visit()
        self.session.search(second)
        self.assertEqual(self.connect.call_count, 2)
        self.assertEqual([c.args[:2] for c in self.search.call_args_list],
                         [(self.page, first), (fresh, second)])
        self.page.close.assert_not_called()
        self.browser.close.assert_not_called()

    def test_lost_connection_during_submission_never_replays_the_photo(self):
        self.session.prepare(self.shutdown)
        run = self.visit()
        def disconnect(*args, **kwargs):
            self.browser.is_connected.return_value = False
            raise driver.Error('Chrome disconnected during search')
        self.search.side_effect = disconnect
        for _ in range(2):
            with self.assertRaises(JobError):
                self.session.search(run)
        self.search.assert_called_once()
        self.connect.assert_called_once()

    def test_departure_while_waiting_for_chrome_aborts_before_upload(self):
        self.session.prepare(self.shutdown)
        run = self.visit()
        self.browser.is_connected.return_value = False
        def reconnect(*args, **kwargs):
            run.cancel.set()
            self.browser.is_connected.return_value = True
            self.page.url = 'about:blank'
            return self.browser
        self.connect.side_effect = reconnect
        with self.assertRaisesRegex(JobError, 'interrupted'):
            self.session.search(run)
        self.search.assert_not_called()
        self.assertEqual(self.connect.call_count, 2)

    def test_refused_reconnect_does_not_spam_permission_requests(self):
        self.session.prepare(self.shutdown)
        self.browser.is_connected.return_value = False
        self.connect.side_effect = driver.Error('Chrome refused connection')
        for _ in range(2):
            with self.assertRaises(JobError):
                self.session.search(self.visit())
        self.assertEqual(self.connect.call_count, 2)
        self.search.assert_not_called()

    def test_closed_lid_timeout_does_not_disable_later_fresh_capture(self):
        self.session.prepare(self.shutdown)
        self.browser.is_connected.return_value = False
        self.connect.side_effect = driver.PlaywrightTimeout('approval timed out')
        missed = self.visit()
        with self.assertRaises(JobError):
            self.session.search(missed)
        self.assertIn('pickerTimedOut', missed.timings)
        self.assertLessEqual(self.connect.call_args.kwargs['timeout'], 20000)
        with self.assertRaises(JobError):
            self.session.search(missed)
        self.search.assert_not_called()
        self.assertEqual(self.connect.call_count, 2)
        self.page.url = 'about:blank'
        self.connect.side_effect = None
        self.browser.is_connected.return_value = True
        fresh = self.visit()
        self.session.search(fresh)
        self.assertEqual(self.connect.call_count, 3)
        self.search.assert_called_once()
        self.assertIs(self.search.call_args.args[1], fresh)

    def test_running_legacy_receiver_recovers_only_for_an_activated_build(self):
        self.session.prepare(self.shutdown)
        self.session.browser = self.session.context = self.session.page = None
        self.page.url = 'about:blank'
        def original(session, run, visit_id):
            raise JobError('Original build')
        class Legacy(driver.SessionBrowser):
            _search = original
        old = Legacy(self.downloads)
        self.addCleanup(old.close)
        old.prepare(self.shutdown)
        old.browser = old.context = old.page = None
        self.page.url = 'about:blank'
        driver.install_search_dispatch(Legacy)
        dispatch = Legacy._search
        driver.install_search_dispatch(Legacy)
        self.assertIs(Legacy._search, dispatch)
        with self.assertRaisesRegex(JobError, 'Original build'):
            old.search(self.visit())
        fresh = self.visit()
        fresh.search_build = SimpleNamespace(run_search=self.search)
        self.assertEqual(old.search(fresh)['status'], 'no_match')
        self.search.assert_called_once()
        with self.assertRaisesRegex(JobError, 'Original build'):
            old.search(self.visit())

    def test_regular_chrome_remote_debugging_toggle_with_no_http_discovery(self):
        port = self.downloads / 'DevToolsActivePort'
        path = '/devtools/browser/12345678-1234-1234-1234-1234567890ab'
        port.write_text('9222\n' + path)
        self.connect.side_effect = [driver.Error('Unexpected status 404'), self.browser]
        with patch.object(driver, 'DEVTOOLS_PORT', port):
            self.session.prepare(self.shutdown)
        self.assertEqual(self.connect.call_args.args, ('ws://127.0.0.1:9222' + path,))
        self.assertTrue(self.connect.call_args.kwargs['no_defaults'])

    def test_requires_exact_grant_and_bound_single_photo(self):
        self.session.prepare(self.shutdown)
        for key in ('chrome', 'publicReveal', 'search'):
            run = self.visit()
            del run.consent[key]
            with self.assertRaises(JobError):
                self.session.search(run)
        for mutate in (lambda run: run.consent.update(search=1),
                       lambda run: run.photos.append(run.photos[0]),
                       lambda run: run.hashes.clear(),
                       lambda run: setattr(run, 'hashes', None),
                       lambda run: run.timings.update(browserReady=.2),
                       lambda run: run.photos[0].with_name('report.part').touch(),
                       lambda run: run.photos[0].write_bytes(b'\xff\xd8\xffother\xff\xd9'),
                       lambda run: run.cancel.set(),
                       lambda run: run.hide_for_absence(True),
                       lambda run: setattr(run, 'id', '../unsafe'),
                       lambda run: setattr(run, 'scratch', None),
                       lambda run: (self.downloads / f'mirror-{run.id}.pdf').touch()):
            run = self.visit()
            mutate(run)
            with self.assertRaises(JobError):
                self.session.search(run)
        self.search.assert_not_called()

    def test_concurrent_second_attempt_is_not_queued(self):
        self.session.prepare(self.shutdown)
        active, release = threading.Event(), threading.Event()

        def block(*args, **kwargs):
            active.set()
            self.assertTrue(release.wait(2))
            return driver.result('no_match')

        self.search.side_effect = block
        run = self.visit()
        outcomes = []
        worker = threading.Thread(target=lambda: outcomes.append(self.session.search(run)))
        worker.start()
        try:
            self.assertTrue(active.wait(2))
            with self.assertRaises(JobError):
                self.session.search(self.visit())
        finally:
            release.set()
            worker.join(2)
        self.assertEqual(outcomes, [driver.result('no_match')])
        self.search.assert_called_once()

    def test_unbound_prior_photo_is_rejected_even_with_a_valid_hash(self):
        self.session.prepare(self.shutdown)
        run = self.visit()
        run.consent['cumulative'] = True
        run.frames = (run.photos[0].read_bytes(), b'different')
        extra = run.photos[0].with_name('frame-02.jpg')
        extra.write_bytes(b'\xff\xd8\xffanother\xff\xd9')
        run.photos.append(extra)
        run.hashes.append(sha256_image(extra))
        with self.assertRaises(JobError):
            self.session.search(run)
        self.search.assert_not_called()

    def test_interruption_after_selection_consumes_the_visit(self):
        self.session.prepare(self.shutdown)
        run = self.visit()

        def submit(page, visit, *args, validate):
            visit.cancel.set()
            validate(page)
            self.fail('Cancelled visit continued.')

        self.search.side_effect = submit
        with self.assertRaises(JobError):
            self.session.search(run)
        self.assertEqual(self.page.url, 'about:blank')
        run.cancel.clear()
        with self.assertRaises(JobError):
            self.session.search(run)
        self.search.assert_called_once()

    def test_cancel_and_ambiguous_outcome_consume_the_visit_id(self):
        self.session.prepare(self.shutdown)
        run = self.visit()
        self.search.side_effect = JobError('Interrupted')
        with self.assertRaises(JobError):
            self.session.search(run)
        duplicate = self.visit()
        duplicate.id = run.id
        with self.assertRaises(JobError):
            self.session.search(duplicate)
        self.search.assert_called_once()
        self.search.side_effect = None
        self.assertEqual(self.session.search(self.visit())['status'], 'no_match')

    def test_guard_rechecks_consent_immediately_before_upload(self):
        self.session.prepare(self.shutdown)

        def submit(page, run, *args, validate):
            run.consent['search'] = False
            validate(page)
            self.fail('Revoked grant was accepted')

        self.search.side_effect = submit
        with self.assertRaises(JobError):
            self.session.search(self.visit())

    def test_existing_or_redirected_tab_is_never_taken_over(self):
        self.session.prepare(self.shutdown)
        self.page.url = 'https://unrelated.invalid/'
        with self.assertRaises(JobError):
            self.session.search(self.visit())
        self.session.close()
        self.search.assert_not_called()
        self.page.close.assert_not_called()
        self.page.goto.assert_called_once()
        self.engine.stop.assert_called_once()

    def test_last_tab_is_never_closed(self):
        self.session.prepare(self.shutdown)
        self.context.pages = [self.page]
        self.session.close()
        self.page.close.assert_not_called()
        self.assertEqual(self.page.url, 'about:blank')

    def test_multiple_contexts_do_not_open_a_tab(self):
        self.browser.contexts.append(Mock())
        with self.assertRaises(JobError):
            self.session.prepare(self.shutdown)
        self.context.new_page.assert_not_called()
        self.browser.close.assert_not_called()
        self.context.close.assert_not_called()

    def test_ambiguous_field_stops_before_upload(self):
        self.session.prepare(self.shutdown)
        self.field.count.return_value = 2
        with self.assertRaises(JobError):
            self.session.search(self.visit())
        self.search.assert_not_called()

    def test_empty_homepage_can_contain_a_start_button_beside_the_file_picker(self):
        home = Mock()
        home.count.return_value = 1
        home.evaluate.return_value = True
        other = Mock()
        other.count.return_value = 0
        driver.control.side_effect = lambda page, pattern: home if 'start search' in pattern else other
        self.session.prepare(self.shutdown)
        home.evaluate.assert_called_once()
        home.evaluate.return_value = False
        with self.assertRaises(JobError):
            self.session.search(self.visit())
        self.search.assert_not_called()

    def test_login_verification_and_site_errors_stop_before_upload(self):
        self.session.prepare(self.shutdown)
        for prompt in self.prompts:
            prompt.count.return_value = 1
            with self.assertRaises(JobError):
                self.session.search(self.visit())
            prompt.count.return_value = 0
        self.search.assert_not_called()

    def test_headless_session_is_rejected(self):
        self.page.evaluate.return_value = 'Mozilla/5.0 HeadlessChrome/150.0.0.0 Safari/537.36'
        with self.assertRaises(JobError):
            self.session.prepare(self.shutdown)
        self.search.assert_not_called()

    def test_shutdown_blocks_further_searches(self):
        self.session.prepare(self.shutdown)
        self.shutdown.set()
        with self.assertRaises(JobError):
            self.session.search(self.visit())
        self.search.assert_not_called()
