"""Local-only Playwright integration. Use a blank JPEG and a generated PDF in Chrome."""
from contextlib import redirect_stdout
from functools import partial
import io
from pathlib import Path
import re
import shlex
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np
from playwright.sync_api import Error, sync_playwright
from benchmark_playwright import blank_pdf, fixture
import benchmark_playwright as benchmark
import check_live_chooser

from mirror_playwright import open_chrome, run_search, search_lens, trusted
import mirror_reveal as mirror
from mirror_queue import sha256_image
from reveal_codex import JobError
from reveal_research import Visit


class OfflineBenchmarkTests(unittest.TestCase):
    def test_sampler_skips_duplicates_bad_files_and_links_and_never_cycles(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            frame = np.zeros((32, 32, 3), dtype=np.uint8)
            cv2.imwrite(str(root / 'first.jpg'), frame)
            cv2.imwrite(str(root / 'second.png'), frame + 1)
            (root / 'copy.jpg').write_bytes((root / 'first.jpg').read_bytes())
            (root / 'invalid.png').write_bytes(b'incomplete')
            (root / 'link.jpg').symlink_to(root / 'first.jpg')
            selected = benchmark.select_images(root, 2)
            self.assertEqual(len(set(digest for _, digest in selected)), 2)
            self.assertTrue(all(not path.is_symlink() for path, _ in selected))
            with self.assertRaisesRegex(ValueError, 'distinct'):
                benchmark.select_images(root, 3)

    def test_image_decode_and_report_are_isolated_from_originals(self):
        with tempfile.TemporaryDirectory() as images, tempfile.TemporaryDirectory() as work:
            original = Path(images) / 'source.png'
            cv2.imwrite(str(original), np.zeros((32, 32, 3), dtype=np.uint8))
            source, = benchmark.select_images(Path(images), 1)
            with sync_playwright() as engine, benchmark.offline_chrome(engine) as context:
                requests = []
                context.on('request', lambda req: requests.append(req.url.split(':')[0]))
                row = benchmark.sample(context, Path(work), blank_pdf(), 0, source)
            self.assertFalse({'http', 'https'}.intersection(requests))
            self.assertGreaterEqual(row['decodeOnly'], 0)
            self.assertLessEqual(row['fileSelected'], row['pdfVerified'])
            self.assertEqual(list(Path(images).iterdir()), [original])
            self.assertEqual(sha256_image(original), source[1])


class ChromeStartupTests(unittest.TestCase):
    def test_visible_profile_with_native_window_size(self):
        engine = Mock()
        with tempfile.TemporaryDirectory() as folder:
            profile = Path(folder) / 'profile'
            with patch('mirror_playwright.PROFILE', profile):
                open_chrome(engine)
            call = engine.chromium.launch_persistent_context.call_args
            self.assertEqual(call.args, (profile,))
            self.assertIs(call.kwargs['headless'], False)
            self.assertIs(call.kwargs['chromium_sandbox'], True)
            self.assertIs(call.kwargs['no_viewport'], True)
            self.assertIs(call.kwargs['accept_downloads'], True)

    def test_both_visits_open_the_mirror_only_after_chrome_is_ready(self):
        for launcher, mode in [('Start Mirror.command', '--participant-visit'),
                               ('Start Desktop Test.command', '--authorize-chrome-self-test')]:
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as folder:
                script = (Path(__file__).resolve().parents[1] / launcher).read_text()
                command = next(line for line in script.splitlines() if line.startswith('exec '))
                argv = shlex.split(command)[5:] + ['--downloads', folder, '--detector', __file__]
                self.assertEqual(argv[0], 'mirror_reveal.py')
                self.assertIn(mode, argv)
                self.assertIn('--playwright', argv)
                order = []
                def start(fn, *args):
                    if fn is mirror.open_display:
                        order.append('display')
                with (patch('sys.argv', argv), patch.object(mirror, 'FACE_MODEL', Path(__file__)),
                      patch('signal.signal'), patch.object(mirror, 'background', side_effect=start),
                      patch.object(mirror.ThreadingHTTPServer, 'handle_request', side_effect=KeyboardInterrupt),
                      patch('mirror_desktop.AppServer') as agent,
                      patch('mirror_playwright.PlaywrightBrowser') as browser):
                    browser.return_value.prepare.side_effect = lambda shutdown: order.append('chrome')
                    mirror.main()
                    self.assertEqual(order, ['chrome', 'display'])
                    agent.assert_not_called()
                    browser.return_value.close.assert_called_once()


class LocalDesktopTests(unittest.TestCase):
    def test_prepared_worker_hands_off_one_verified_report_without_a_name(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            pdf = blank_pdf()
            site = root / 'fixture.html'
            # This fixture stands in for HOME, which must open the actual chooser.
            site.write_text(fixture(pdf).replace('<main>', '''<main>
                <input type=text aria-label="Upload file" readonly
                       onclick="document.querySelector('input[multiple]').click()">'''))

            def local(page):
                self.assertEqual(page.url, site.as_uri())

            log = io.StringIO()
            with (patch.object(mirror, 'FACE_MODEL', Path(__file__)),
                  patch('mirror_playwright.PROFILE', root / 'profile'),
                  patch('mirror_playwright.HOME', site.as_uri()),
                  patch('mirror_playwright.trusted', local),
                  patch('mirror_playwright.run_search', partial(run_search, validate=local)),
                  patch('mirror_desktop.AppServer') as agent,
                  patch('mirror_reveal.background') as background,
                  redirect_stdout(log)):
                app = mirror.Installation(mirror.settings([
                    '--live', '--once', '--desktop', '--authorize-chrome-self-test', '--playwright',
                    '--downloads', folder, '--detector', __file__]))
                desktop = app.desktop
                try:
                    desktop.prepare(app.args.browser_model, app.shutdown)
                    app.current = run = Visit(visit_id=desktop.visit_id)
                    run.scratch = desktop.claim()
                    cv2.imwrite(str(desktop.photo), np.zeros((96, 128, 3), dtype=np.uint8))
                    run.photos, run.hashes = [desktop.photo], [sha256_image(desktop.photo)]
                    with self.assertRaises(JobError):
                        desktop.search(run)
                    app.start_selection(run, desktop.launch_time)
                    background.reset_mock()
                    with patch.object(app, 'report') as read:
                        app.chrome(run)
                        read.assert_called_once_with(run, pdf)
                    with self.assertRaises(JobError):
                        desktop.search(run)
                    background.assert_not_called()
                    agent.assert_not_called()
                    self.assertIn('pickerRequested', run.timings)
                    self.assertGreaterEqual(run.timings['pdfReady'], run.timings['pdfVerified'])
                finally:
                    app.close()
                    if desktop.worker:
                        desktop.worker.pool.shutdown(wait=True)
            self.assertIn('Playwright', log.getvalue())
            self.assertIn('MISS', log.getvalue())
            self.assertNotIn(str(root), log.getvalue())


class PlaywrightTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = sync_playwright().start()
        cls.addClassCleanup(cls.engine.stop)
        try:
            directory = tempfile.TemporaryDirectory()
            cls.addClassCleanup(directory.cleanup)
            cls.browser = open_chrome(cls.engine, profile=Path(directory.name) / 'profile')
            cls.browser.set_offline(True)
        except Error:
            raise unittest.SkipTest('Requires installed Chrome')
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.photo = Path(folder.name) / 'frame-01.jpg'
        self.report = Path(folder.name) / 'mirror.pdf'
        cv2.imwrite(str(self.photo),np.zeros((96,128,3),dtype=np.uint8))
        self.page = self.browser.new_page()
        self.addCleanup(self.page.close)
        self.page.set_default_timeout(2000)
        self.pdf = blank_pdf()
        self.page.set_content(fixture(self.pdf))
        self.run_visit = Visit()
        self.run_visit.photos = [self.photo]
        self.run_visit.hashes = [sha256_image(self.photo)]

    def search(self, timeout=3, *, expected_url='about:blank'):
        return run_search(self.page,self.run_visit,self.photo,self.report,threading.Event(),
                          validate=lambda page:self.assertEqual(page.url,expected_url),timeout=timeout)

    def test_one_file_to_one_download(self):
        self.run_visit.started = time.monotonic()
        self.assertEqual(self.search()['status'],'downloaded')
        print('Local Playwright timings',self.run_visit.timings,'PDF',self.run_visit.elapsed(),flush=True)
        self.assertEqual(self.report.read_bytes(),self.pdf)
        with self.assertRaises(JobError):
            self.search()

    def test_lens_submits_a_link_once_and_reads_only_visible_publishers_offline(self):
        image = 'https://example.org/art.jpg'
        home = """<button aria-label="Search by image" onclick="box.hidden=false">Camera</button>
            <input type="file" onchange="throw Error('unexpected upload')">
            <form id="box" hidden action="https://www.google.com/search">
            <input type="hidden" name="vsrid" value="new"><input name="asset" placeholder="Paste image link">
            <button>Search</button></form>"""
        matches = """<main><a href="https://www.google.com/preferences">Options</a>
            <a hidden href="https://example.org/unrelated">Hidden</a>
            <a href="https://example.org/article">One</a>
            <a href="https://www.google.com/url?q=https%3A%2F%2Fexample.net%2Fstory">Two</a>
            <a href="https://example.org/article">Duplicate</a></main>"""
        urls = []
        def serve(route):
            urls.append(route.request.url)
            route.fulfill(status=200, content_type='text/html', body=matches if '/search?' in urls[-1] else home)
        self.page.route('**/*', serve)
        links = search_lens(self.page, image, lambda: None)
        self.assertEqual(links, ['https://example.org/article', 'https://example.net/story'])
        self.assertEqual([u for u in urls if '/search?' in u],
                         ['https://www.google.com/search?vsrid=new&asset=https%3A%2F%2Fexample.org%2Fart.jpg'])

    def test_lens_empty_search_landing_page_is_never_a_result(self):
        landing = 'https://www.google.com/search?udm=2&hl=en'
        home = """<main><a href="https://example.net/old">Trending today</a></main>
            <button aria-label="Search by image" onclick="box.hidden=false">Camera</button>
            <form id="box" hidden onsubmit="event.preventDefault(); box.hidden=true;
                history.replaceState({}, '', '/search?udm=2&changed=1');
                setTimeout(() => location.href='/search?vsrid=new', 400)">
            <input placeholder="Paste image link"><button>Search</button></form>"""
        requests = []
        def serve(route):
            url = route.request.url
            requests.append(url)
            content = home if url == landing else '<main><a href="https://example.org/new">Found</a></main>'
            route.fulfill(status=200, content_type='text/html', body=content)
        self.page.route('**/*', serve)
        with patch('mirror_playwright.LENS_HOME', landing):
            self.assertEqual(search_lens(self.page, 'https://example.org/photo.jpg', lambda: None),
                             ['https://example.org/new'])
        self.assertEqual(requests.count('https://www.google.com/search?vsrid=new'), 1)

    def test_lens_rejects_preexisting_query_before_filling_the_box(self):
        self.page.route('**/*', lambda route: route.fulfill(status=200, content_type='text/html', body="""
            <script>history.replaceState({}, '', '/search?q=somebody')</script>
            <button aria-label="Search by image">Camera</button>
            <input placeholder="Paste image link">"""))
        with self.assertRaisesRegex(JobError, 'empty Google Images'):
            search_lens(self.page, 'https://example.org/photo.jpg', lambda: None)
        self.assertEqual(self.page.locator('input').input_value(), '')

    def test_public_chooser_opens_as_soon_as_ready_and_declines_cookies(self):
        self.page.set_content('''<main>
            <input type=file hidden accept="image/jpeg">
            <input type=text aria-label="Upload file" onclick="document.querySelector('input').click()">
            </main><div id="CybotCookiebotDialog">
            <button onclick="window.declined=true;this.parentNode.remove()">Decline</button>
            </div>''')
        with patch.object(self.page, 'wait_for_timeout', side_effect=AssertionError('Artificial pause')):
            check_live_chooser.open_chooser(self.page, lambda p: self.assertEqual(p.url, 'about:blank'))
        self.assertTrue(self.page.evaluate('window.declined'))
        self.assertEqual(self.page.locator('input[type=file]').evaluate('el=>el.files.length'), 0)

    def test_singular_heading_hidden_report_and_short_pdf_link(self):
        self.page.set_content(self.page.content()
                              .replace('Best matches', 'BEST MATCH')
                              .replace('</h2>', '</h2><button hidden>Generate Report</button>')
                              .replace('Download PDF', 'PDF'))
        self.assertEqual(self.search()['status'], 'downloaded')
        self.assertEqual(self.report.read_bytes(), self.pdf)

    def test_singular_heading(self):
        self.page.set_content(fixture(self.pdf).replace('Best matches', 'BEST MATCH'))
        self.assertEqual(self.search()['status'], 'downloaded')

    def test_short_pdf_link(self):
        self.page.set_content(self.page.content().replace('Download PDF', 'PDF'))
        self.assertEqual(self.search()['status'], 'downloaded')

    def new_tab_report(self, *, body=None, href='/current', status=200, headers=None, cancel=False, html=None):
        """Serve a report link like the signed-in UI, with no download attribute."""
        origin = 'https://reports.invalid'
        html = html or fixture(self.pdf)
        html = html[:html.index('<a hidden')] + (
            f'<a hidden target="_blank" rel="nofollow noopener noreferrer" href="{href}">PDF</a>'
        ) + html[html.index('</section>'):]
        requests = []

        def serve(route):
            url = route.request.url
            if url == origin + '/':
                return route.fulfill(content_type='text/html', body=html)
            requests.append(url)
            if url != origin + '/current':
                return route.abort()
            if cancel:
                self.run_visit.cancel.set()
            route.fulfill(status=status, headers=headers, content_type='application/pdf',
                          body=self.pdf if body is None else body)

        web_requests = re.compile(r'^https?://')
        self.page.route(web_requests, serve)
        self.addCleanup(self.page.unroute, web_requests, serve)
        self.page.goto(origin + '/')
        return requests

    def test_new_tab_pdf_without_download_event_is_verified_once(self):
        requests = self.new_tab_report()
        self.run_visit.started = time.monotonic()
        step = self.search(timeout=2, expected_url='https://reports.invalid/')
        self.assertEqual(step['status'], 'downloaded')
        self.assertEqual(requests, ['https://reports.invalid/current'])
        self.assertEqual(self.report.read_bytes(), self.pdf)
        self.assertEqual(self.report.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.page.evaluate('counts.submit + counts.report'), 2)
        self.assertLessEqual(self.run_visit.timings['downloadStarted'], self.run_visit.timings['pdfVerified'])

    def test_foreign_new_tab_link_is_never_requested(self):
        requests = self.new_tab_report(href='https://other.invalid/current')
        with self.assertRaisesRegex(JobError, 'Unexpected PDF link'):
            self.search(expected_url='https://reports.invalid/')
        self.assertEqual(requests, [])
        self.assertFalse(self.report.exists())

    def test_new_tab_link_rejects_redirect_without_following(self):
        requests = self.new_tab_report(status=302, headers={'Location': '/unexpected'})
        with self.assertRaisesRegex(JobError, 'PDF response'):
            self.search(expected_url='https://reports.invalid/')
        self.assertEqual(requests, ['https://reports.invalid/current'])
        self.assertFalse(self.report.exists())

    def test_new_tab_link_rejects_partial_pdf(self):
        requests = self.new_tab_report(body=b'%PDF-1.4 truncated')
        with self.assertRaisesRegex(JobError, 'complete PDF'):
            self.search(expected_url='https://reports.invalid/')
        self.assertEqual(requests, ['https://reports.invalid/current'])
        self.assertFalse(self.report.exists())

    def test_new_tab_link_honors_size_limit(self):
        requests = self.new_tab_report()
        with patch('mirror_playwright.MAX_REPORT', len(self.pdf) - 1):
            with self.assertRaisesRegex(JobError, 'PDF response'):
                self.search(expected_url='https://reports.invalid/')
        self.assertEqual(requests, ['https://reports.invalid/current'])
        self.assertFalse(self.report.exists())

    def test_cancelled_new_tab_request_never_publishes(self):
        requests = self.new_tab_report(cancel=True)
        with self.assertRaisesRegex(JobError, 'interrupted'):
            self.search(expected_url='https://reports.invalid/')
        self.assertEqual(requests, ['https://reports.invalid/current'])
        self.assertFalse(self.report.exists())

    def test_report_form_creates_one_pdf_without_email(self):
        self.page.set_content(fixture(self.pdf).replace("show('a')", "show('form')").replace(
            '</section>', '''<form hidden onsubmit="event.preventDefault(); this.hidden=true;
                window.savedName=this.querySelector('input').value; show('a')">
                <input type=text placeholder="Enter file name" value="PimEyes report">
                <button type=button role=checkbox aria-checked=false
                    onclick="window.emailClicked=true"></button>
                <span>Send a copy to test@example.invalid</span>
                <button type=submit>Create report</button>
            </form></section>'''))
        self.assertEqual(self.search(timeout=1)['status'], 'downloaded')
        self.assertEqual(self.page.evaluate('window.savedName'), self.report.stem)
        self.assertFalse(self.page.evaluate('window.emailClicked'))
        self.assertEqual(self.page.evaluate('counts'), dict(file=1, submit=1, report=1, pdf=1))
        timings = self.run_visit.timings
        order = ['reportRequested', 'reportFormVisible', 'reportSubmitClicked', 'pdfLinkVisible',
                 'downloadStarted', 'pdfVerified']
        self.assertEqual([timings[stage] for stage in order], sorted(timings[stage] for stage in order))

    def test_only_one_active_control_at_each_step(self):
        self.page.set_content(fixture(self.pdf, 50)
                              .replace('</dialog>', '<button disabled>Start Search</button></dialog>')
                              .replace('</h2>', '</h2><button aria-disabled="true">Generate Report</button>')
                              .replace('</section>', '<button disabled>PDF</button></section>'))
        self.assertEqual(self.search(timeout=1)['status'], 'downloaded')
        self.assertEqual(self.page.evaluate('counts'), dict(file=1, submit=1, report=1, pdf=1))

    def test_generate_report_uses_the_results_section_instead_of_a_toolbar(self):
        for where, extra in [
                ('<section hidden>', '<nav hidden><button>Generate Report</button></nav><section hidden>'),
                ('</section>', '<div role="toolbar"><a href="#">Generate Report</a></div></section>')]:
            with self.subTest(where=where):
                html = fixture(self.pdf).replace(where, extra)
                if '<nav' in extra:
                    html = html.replace("show('section')", "show('nav'); show('section')")
                self.page.set_content(html)
                self.assertEqual(self.search()['status'], 'downloaded')
                self.assertEqual(self.page.evaluate('counts'), dict(file=1, submit=1, report=1, pdf=1))
                self.assertEqual(self.report.read_bytes(), self.pdf)
                self.report.unlink()

    def test_generate_report_uses_the_nearest_results_block(self):
        self.page.set_content(fixture(self.pdf).replace('<h2>', '<div><h2>').replace(
            '</section>', '</div><div><button>Generate Report</button></div></section>'))
        self.assertEqual(self.search()['status'], 'downloaded')
        self.assertEqual(self.page.evaluate('counts'), dict(file=1, submit=1, report=1, pdf=1))

    def test_results_overlay_can_outlast_click_timeout_without_a_second_search(self):
        html = fixture(self.pdf).replace('<h2>', '<div><h2>').replace(
            '</section>', '''</div><button>Generate Report</button>
            <div role="dialog" style="position:fixed;inset:0;z-index:99">Loading</div></section>''').replace(
            "show('section')", "show('section'); setTimeout(() => "
            "document.querySelector('[role=dialog]').remove(), 3300)")
        self.page.set_content(html)
        self.assertEqual(self.search(timeout=6)['status'], 'downloaded')
        self.assertEqual(self.page.evaluate('counts'), dict(file=1, submit=1, report=1, pdf=1))

    def test_generate_report_waits_for_transient_duplicate_without_resubmitting(self):
        html = fixture(self.pdf).replace('</h2>',
            '</h2><button id="old" onclick="counts.wrong=true">Generate Report</button>').replace(
            "show('section')", "show('section'); setTimeout(()=>document.querySelector('#old').remove(),250)")
        self.page.set_content(html)
        self.assertEqual(self.search()['status'], 'downloaded')
        self.assertEqual(self.page.evaluate('counts'), dict(file=1, submit=1, report=1, pdf=1))
        self.assertEqual(self.report.read_bytes(), self.pdf)

    def test_duplicate_report_wait_honors_cancellation(self):
        self.page.set_content(fixture(self.pdf).replace(
            '</section>', '<button>Generate Report</button></section>'))
        self.page.expose_function('cancelVisit', self.run_visit.cancel.set)
        self.page.evaluate('''() => {
            document.querySelector('dialog button').addEventListener('click', () => {
                setTimeout(cancelVisit, 150);
            });
        }''')
        with self.assertRaisesRegex(JobError, 'interrupted'):
            self.search()
        self.assertEqual(self.page.evaluate('counts'), dict(file=1, submit=1, report=0, pdf=0))
        self.assertFalse(self.report.exists())

    def test_duplicate_report_never_falls_back_to_a_lone_toolbar(self):
        html = fixture(self.pdf).replace('<h2>',
            '<nav><button onclick="counts.wrong=true">Generate Report</button></nav><h2>').replace(
            '</section>', '<button>Generate Report</button></section>').replace(
            "show('section')", "show('section'); setTimeout(() => "
            "document.querySelectorAll('section > button').forEach(b => b.remove()), 200)")
        self.page.set_content(html)
        with self.assertRaisesRegex(JobError, 'Ambiguous Generate Report'):
            self.search(timeout=1.5)
        self.assertEqual(self.page.evaluate('counts'), dict(file=1, submit=1, report=0, pdf=0))

    def test_competing_results_sections_are_never_chosen_by_position(self):
        self.page.set_content(fixture(self.pdf).replace('</section>',
            '<article><h2>Best matches</h2><button>Generate Report</button></article></section>'))
        with self.assertRaisesRegex(JobError, 'Ambiguous Generate Report'):
            self.search()
        self.assertEqual(self.page.evaluate('counts'), dict(file=1, submit=1, report=0, pdf=0))
        self.assertFalse(self.report.exists())

    def test_two_active_controls_stop_before_the_ambiguous_step(self):
        for label, closing, submits, reports in [
                ('Start Search', '</dialog>', 0, 0),
                ('Generate Report', '</section>', 1, 0),
                ('PDF', '</section>', 1, 1)]:
            with self.subTest(label=label):
                html = fixture(self.pdf)
                if label == 'PDF':
                    html = html.replace("show('a')", "show('a'); show('#extra')").replace(
                        closing, '<button hidden id="extra">PDF</button>' + closing)
                else:
                    html = html.replace(closing, f'<button>{label}</button>' + closing)
                self.page.set_content(html)
                with self.assertRaisesRegex(JobError, 'Ambiguous ' + label):
                    self.search(timeout=.8)
                self.assertEqual(self.page.evaluate('counts'),
                                 dict(file=1, submit=submits, report=reports, pdf=0))
                self.assertFalse(self.report.exists())

    def test_reject_preexisting_pdf_control_before_report(self):
        self.page.set_content(fixture(self.pdf).replace(
            '</section>', '<button onclick="counts.pdf++">PDF</button></section>'))
        with self.assertRaisesRegex(JobError, 'prior PDF'):
            self.search()
        self.assertEqual(self.page.evaluate('counts.report + counts.pdf'), 0)

    def test_report_can_start_download_without_pdf_click(self):
        self.page.set_content(fixture(self.pdf).replace("show('a')", "document.querySelector('a').click()"))
        self.assertEqual(self.search()['status'], 'downloaded')
        self.assertEqual(self.page.evaluate('counts'), dict(file=1, submit=1, report=1, pdf=1))

    def test_invalid_download_never_published(self):
        self.page.set_content(fixture(b'%PDF-1.4 truncated'))
        with self.assertRaisesRegex(JobError, 'complete PDF'):
            self.search()
        self.assertFalse(self.report.exists())

    def test_download_not_retried_when_unconfirmed(self):
        self.page.set_content(fixture(self.pdf).replace('counts.pdf++', 'counts.pdf++; return false'))
        with self.assertRaisesRegex(JobError, 'download confirmation'):
            self.search(timeout=.6)
        self.assertEqual(self.page.evaluate('counts'), dict(file=1, submit=1, report=1, pdf=1))
        self.assertFalse(self.report.exists())

    def test_stops_on_unchecked_terms(self):
        self.page.set_content(self.page.content().replace(' checked=""',''))
        self.assertEqual(self.search()['status'],'terms')
        self.assertFalse(self.report.exists())
        self.assertFalse(self.page.get_by_role('checkbox').is_checked())

    def test_declines_only_optional_cookies_before_selection(self):
        self.page.set_content(fixture(self.pdf) + '''
            <div id="CybotCookiebotDialog">
              <button onclick="window.choice='allow'">Allow all</button>
              <button onclick="window.choice='deny';this.parentNode.remove()">Deny</button>
            </div>
            <button onclick="window.choice='unrelated'">Decline</button>''')
        self.assertEqual(self.search()['status'], 'downloaded')
        self.assertEqual(self.page.evaluate('window.choice'), 'deny')

    def test_no_cookie_decline_option_stops_before_file(self):
        self.page.set_content(fixture(self.pdf) + '''
            <div id="CybotCookiebotDialog"><button>Allow all</button></div>''')
        with self.assertRaisesRegex(JobError, 'cookie'):
            self.search()
        self.assertEqual(self.page.evaluate('counts.file'), 0)

    def test_sign_in_or_verification_after_submit_stops_before_report(self):
        for message, reason in [('<a href="#">Sign in</a>', 'Sign in'),
                                ('<p>Verify you are human</p>', 'Verification')]:
            with self.subTest(reason=reason):
                self.page.set_content(fixture(self.pdf).replace('</h2>', '</h2>' + message))
                with self.assertRaisesRegex(JobError, reason):
                    self.search(timeout=1)
                self.assertEqual(self.page.evaluate('counts.report'), 0)
                self.assertFalse(self.report.exists())

    def test_quality_rejection_before_standard_search_allows_a_fresh_photo(self):
        for notice in ('Blurry or Low-Quality Photo Detected',
                       'The photo is too blurry or low‑quality for standard search.'):
            with self.subTest(notice=notice):
                html = fixture(self.pdf).replace('<main>', '''<main><button>Start Search</button>
                    <input type=text aria-label="Upload file" onclick="document.querySelector('input[multiple]').click()">''')
                html = html.replace('<button onclick="counts.submit', '<button disabled onclick="counts.submit')
                html = html.replace('</dialog>', f'<p>{notice}</p>'
                                    '<button onclick="counts.submit++">Deep Search</button></dialog>')
                self.page.set_content(html)
                self.assertEqual(self.search(timeout=2)['status'], 'poor_quality')
                self.assertNotIn('searchStarted', self.run_visit.timings)
                self.assertEqual(self.page.evaluate('counts'), dict(file=1, submit=0, report=0, pdf=0))

    def test_wait_for_upload_picker_on_a_freshly_loaded_homepage(self):
        html = fixture(self.pdf).replace('<main>', '''<main>
            <input type=text aria-label="Upload file" readonly>
            <button onclick="counts.picker++">Start Search</button>''')
        requests = self.new_tab_report(html=html + '''<script>
            counts.picker = 0;
            const field = document.querySelector('input[multiple]');
            const change = field.onchange;
            field.onchange = null;
            setTimeout(() => {
              field.onchange = change;
              document.querySelector('input[type=text]').onclick = () => field.click();
            }, 350);
            </script>''')
        self.assertEqual(self.search(timeout=2, expected_url='https://reports.invalid/')['status'], 'downloaded')
        self.assertEqual(requests, ['https://reports.invalid/current'])
        self.assertEqual(self.report.read_bytes(), self.pdf)
        self.assertEqual(self.page.evaluate('counts'), dict(file=1, submit=1, report=1, pdf=0, picker=0))

    def test_inactive_picker_stops_before_selecting_any_photo(self):
        self.page.set_content(fixture(self.pdf).replace('<main>', '''<main>
            <input type=text aria-label="Upload file" readonly>
            <button onclick="counts.submit++">Start Search</button>'''))
        with patch('mirror_playwright.PICKER_TIMEOUT', .3), self.assertRaisesRegex(JobError, 'picker did not open'):
            self.search()
        self.assertIn('pickerTimedOut', self.run_visit.timings)
        self.assertNotIn('fileSelected', self.run_visit.timings)
        self.assertEqual(self.page.evaluate('counts'), dict(file=0, submit=0, report=0, pdf=0))

    def test_late_homepage_start_button_is_never_a_submission(self):
        html = fixture(self.pdf).replace('<main>', '''<main>
            <input type=text aria-label="Upload file" onclick="show('#invitation'); document.querySelector('input[multiple]').click()">
            <button hidden id=invitation onclick="counts.submit++">Start Search</button>''')
        self.page.set_content(html.replace("document.querySelector('dialog').showModal();", ''))
        with self.assertRaisesRegex(JobError, 'waiting for Start Search'):
            self.search(timeout=.45)
        self.assertEqual(self.page.evaluate('counts'), dict(file=1, submit=0, report=0, pdf=0))

    def test_picker_wait_rechecks_frame_before_setting_the_file(self):
        self.page.set_content(fixture(self.pdf).replace('<main>', '''<main>
            <input type=text aria-label="Upload file" onclick="document.querySelector('input[multiple]').click()">'''))
        with patch('mirror_playwright.sha256_image', side_effect=[self.run_visit.hashes[0], 'changed']):
            with self.assertRaisesRegex(JobError, 'frame changed'):
                self.search()
        self.assertEqual(self.page.evaluate('counts.file'), 0)

    def test_start_deadline_is_separate_from_report_deadline(self):
        self.page.set_content(fixture(self.pdf).replace("document.querySelector('dialog').showModal();", ''))
        with (patch('mirror_playwright.SEARCH_START_TIMEOUT', .25),
              self.assertRaisesRegex(JobError, 'Timed out waiting for Start Search')):
            self.search(timeout=3)
        timings = self.run_visit.timings
        self.assertLess(timings['startTimedOut'] - timings['fileSelected'], 1)
        self.assertEqual(self.page.evaluate('counts'), dict(file=1, submit=0, report=0, pdf=0))

    def test_no_match_before_report(self):
        self.page.set_content(fixture(self.pdf).replace('Best matches', 'No matches found.'))
        self.assertEqual(self.search()['status'], 'no_match')
        self.assertFalse(self.report.exists())

    def test_full_no_results_notice_stops_without_requesting_pdf(self):
        self.page.set_content(fixture(self.pdf).replace(
            'Best matches', "We Haven't Found Any Results With Your Face."))
        self.assertEqual(self.search(timeout=2)['status'], 'no_match')
        self.assertEqual(self.page.evaluate('counts'), dict(file=1, submit=1, report=0, pdf=0))

    def test_no_results_during_loading_waits_for_the_final_state(self):
        html = fixture(self.pdf).replace('Best matches', 'No matches found.').replace(
            '<h2>', '<h2 aria-busy="true">').replace("show('section')",
            "show('section'); setTimeout(() => {const h=document.querySelector('h2');"
            "h.textContent='Best matches';h.removeAttribute('aria-busy')}, 350)")
        self.page.set_content(html)
        self.assertEqual(self.search()['status'], 'downloaded')
        self.assertEqual(self.page.evaluate('counts'), dict(file=1, submit=1, report=1, pdf=1))

    def test_public_site_error_stops_without_waiting_for_results_or_retrying(self):
        error = 'An unexpected error occurred. Please try again in a moment.'
        self.page.set_content(fixture(self.pdf).replace('Best matches', error))
        with self.assertRaisesRegex(JobError, 'Site reported an error'):
            self.search(timeout=1)
        self.assertEqual(self.page.evaluate('counts'), dict(file=1, submit=1, report=0, pdf=0))
        self.assertFalse(self.report.exists())

    def test_visible_verification_dialog_blocks_file_selection(self):
        self.page.set_content(fixture(self.pdf) + '<dialog open aria-label="Verification required">Please wait</dialog>')
        with self.assertRaisesRegex(JobError, 'Verification'):
            self.search(timeout=.6)
        self.assertEqual(self.page.evaluate('counts.file'), 0)

    def test_disabled_only_is_never_clicked(self):
        self.page.set_content(fixture(self.pdf).replace(
            '<button onclick="counts.report', '<button disabled onclick="counts.report'))
        with self.assertRaisesRegex(JobError, 'Generate Report'):
            self.search(timeout=.5)
        self.assertEqual(self.page.evaluate('counts'), dict(file=1, submit=1, report=0, pdf=0))

    def test_cancellation_after_submission_prevents_report(self):
        self.page.expose_function('cancelVisit', self.run_visit.cancel.set)
        self.page.set_content(fixture(self.pdf, 300).replace("show('section')", "show('section'); cancelVisit()"))
        with self.assertRaisesRegex(JobError, 'interrupted'):
            self.search()
        self.assertEqual(self.page.evaluate('counts'), dict(file=1, submit=1, report=0, pdf=0))
        self.assertFalse(self.report.exists())

    def test_delayed_results_and_disabled_report_becoming_available(self):
        self.page.set_content(fixture(self.pdf, 90).replace(
            '<button onclick="counts.report', '<button disabled onclick="counts.report').replace(
            "show('section')", "show('section'); setTimeout(() => "
            "document.querySelector('section button').disabled=false, 250)"))
        self.run_visit.started = time.monotonic()
        self.assertEqual(self.search()['status'], 'downloaded')
        t = self.run_visit.timings
        stages = ['browserReady', 'fileSelected', 'searchStarted', 'resultsVisible',
                  'reportRequested', 'downloadStarted', 'pdfVerified']
        self.assertEqual([t[k] for k in stages], sorted(t[k] for k in stages))
        self.assertGreaterEqual(t['resultsVisible'] - t['searchStarted'], .06)
        self.assertGreaterEqual(t['reportRequested'] - t['searchStarted'], .22)
        self.assertGreaterEqual(t['downloadStarted'] - t['reportRequested'], .06)
        self.assertEqual(self.page.evaluate('counts'), dict(file=1, submit=1, report=1, pdf=1))

    def test_reject_wrong_origin_cancel_and_changed_file(self):
        with self.assertRaises(JobError):
            trusted(self.page)
        self.run_visit.cancel.set()
        with self.assertRaises(JobError):
            self.search()
        self.run_visit.cancel.clear()
        self.run_visit.hashes = ['old']
        with self.assertRaises(JobError):
            self.search()
        self.assertNotEqual(self.page.title(),'selected')

    def test_signed_out_stops_before_file_selection(self):
        self.page.set_content(self.page.content() + '<button>Log in</button>')
        with self.assertRaisesRegex(JobError, 'Sign in'):
            self.search()
        self.assertNotEqual(self.page.title(),'selected')
