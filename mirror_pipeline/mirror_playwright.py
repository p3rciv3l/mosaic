"""Visible local Chrome for setup, authorized one-shot visits and opt-in sessions."""

from base64 import b64decode
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import suppress
import os
from pathlib import Path
import re
import threading
import time
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import Error, TimeoutError as PlaywrightTimeout, sync_playwright

from mirror_download import completed_pdf
from mirror_queue import sha256_image
from mirror_terminal import log
from reveal_codex import JobError
from reveal_sources import MAX_REPORT, domain, lens_image, public_url

HOME = 'https://pimeyes.com/en'
PROFILE = Path.home() / 'Library' / 'Application Support' / 'Mosaic' / 'Playwright'
FILE_INPUT = 'main input[type=file][accept*="image/jpeg"]:not([capture])'
COOKIE_BANNER = '#CybotCookiebotDialog:visible'
LOGIN = re.compile(r'^log in$', re.I)
READ_LINK = Path(__file__).with_name('read_report_link.js').read_text(encoding='utf-8')
DEVTOOLS_PORT = Path.home() / 'Library/Application Support/Google/Chrome/DevToolsActivePort'
PICKER_TIMEOUT = 6
SEARCH_START_TIMEOUT = 15
REPORT_SETTLE_SECONDS = 1
NO_RESULTS_SETTLE_SECONDS = 1
GENERATE_REPORT = r'^generate report$'
NO_RESULTS = re.compile(
    r"^(?:no (?:best )?(?:results?|match(?:es)?)(?: found)?|"
    r"we haven['’]t found any results with your face)[.!]?$", re.I)
POOR_QUALITY = re.compile(
    r'^(?:blurry or low[ \u2010-\u2015-]quality photo detected|'
    r'the photo is too blurry or low[ \u2010-\u2015-]quality for standard search)[.!]?$', re.I)


def connect_regular_chrome(engine):
    """Support Chrome's remote debugging toggle as well as the normal CDP URL."""
    connect = engine.chromium.connect_over_cdp
    options = dict(is_local=True, no_defaults=True, timeout=120000)
    try:
        return connect('http://127.0.0.1:9222', **options)
    except Error as exc:
        if 'Unexpected status 404' not in str(exc):
            raise
    try:
        port, path = DEVTOOLS_PORT.read_text().splitlines()
    except (OSError, ValueError):
        raise JobError('Open remote debugging in regular Chrome on port 9222.') from None
    if port != '9222' or not re.fullmatch(r'/devtools/browser/[0-9a-f-]{36}', path):
        raise JobError('Unexpected Chrome debugging endpoint.')
    return connect('ws://127.0.0.1:9222' + path, **options)


def open_chrome(engine, *, profile=None, accept_downloads=True):
    """Use the same visible Chrome profile and native window size for both launchers."""
    profile = PROFILE if profile is None else profile
    profile.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        return engine.chromium.launch_persistent_context(
            profile, channel='chrome', headless=False, no_viewport=True, chromium_sandbox=True,
            accept_downloads=accept_downloads, timeout=15000)
    except Error as exc:
        raise JobError('Could not open the Mirror Chrome profile. Close any other Mirror or '
                       'sign-in window and check that Google Chrome is installed.') from exc


def sign_in():
    """One-time local setup. Only the user interacts with the sign-in form."""
    with sync_playwright() as engine:
        context = open_chrome(engine)
        page = None
        try:
            page = context.pages[0] if context.pages else context.new_page()
            page.goto(HOME, wait_until='domcontentloaded', timeout=15000)
            trusted(page)
            login = page.get_by_role('button', name=LOGIN)
            if login.count() == 1:
                login.click()
                print('Sign in to PimEyes here. Close the setup window when finished.', flush=True)
                if not page.is_closed():
                    page.wait_for_event('close', timeout=0)
            else:
                print('No sign-in control detected. Setup window closing.', flush=True)
        except Error:
            if page is None or not page.is_closed():
                raise
        finally:
            context.close()


def trusted(page):
    location = urlsplit(page.url)
    if (location.scheme, location.hostname, location.port) != ('https', 'pimeyes.com', None):
        raise JobError('Unexpected page. Stopping before the next action.')


def result(status, name=''):
    return dict(status=status, filename=name, stage='', tab='', note='')


def control(page, pattern, *, active=False):
    name = re.compile(pattern, re.I)
    disabled = False if active else None
    buttons = page.get_by_role('button', name=name, disabled=disabled)
    links = page.get_by_role('link', name=name, disabled=disabled)
    return buttons.or_(links).filter(visible=True)


def unique(locator, label):
    count = locator.count()
    if count > 1:
        raise JobError(f'Ambiguous {label} controls. No retry.')
    return count == 1


def results_report(page, best, generate):
    """Narrow duplicates to the innermost block containing the heading and report action."""
    # For one heading these ancestors form a single chain, outermost first.
    # Pick a container by proximity, never a button by position.
    blocks = best.locator('xpath=ancestor::*[self::section or self::article or self::main '
                          'or @role="region" or @role="tabpanel" or @role="main" '
                          'or (self::div and ancestor::*[self::main or @role="main"])]').filter(has=generate)
    candidates = control(blocks.last, GENERATE_REPORT, active=True)
    return candidates.and_(page.locator(
        ':not(nav *, header *, footer *, aside *, [role=navigation] *, [role=toolbar] *)'))


def report_layout(generate):
    """Log only fixed categories, never page text, attributes or links."""
    return ', '.join(generate.evaluate_all("""nodes => nodes.map(el => {
        const area = el.closest('nav, header, footer, aside, [role=navigation], [role=toolbar]')
            ? 'toolbar' : el.closest('section, article, [role=region], [role=tabpanel]')
            ? 'panel' : el.closest('main, [role=main]') ? 'main' : 'other';
        const box = el.getBoundingClientRect();
        const onScreen = box.right > 0 && box.left < innerWidth && box.bottom > 0 && box.top < innerHeight;
        return [area, el.matches('a') ? 'link' : 'button', onScreen ? 'onscreen' : 'offscreen'].join(' ');
    })"""))


def homepage_start(page):
    """The wide homepage has a picker CTA with the same label as the submit button."""
    button = control(page, r'^start search$')
    if not unique(button, 'homepage Start Search'):
        return False
    if not button.evaluate("""el => {
        if (!el.matches('main button') || el.closest('dialog,[role=dialog],form') ||
            document.querySelector('dialog[open],[role=dialog]:not([hidden])')) return false;
        const box = el.parentElement?.parentElement?.parentElement;
        const file = box?.querySelector('input[type=file]:not([capture])');
        return !!file && !file.files.length && !box.querySelector('img[src^="blob:"]');
    }"""):
        raise JobError('Unexpected search control before upload.')
    return True


def check_visit(run, stop):
    if stop.is_set() or run.cancel.is_set() or run.hidden:
        raise JobError('Visit interrupted.')


def decline_cookies(page, validate=trusted):
    """Only deny optional cookies within the known Cookiebot banner."""
    banner = page.locator(COOKIE_BANNER)
    if not banner.count():
        return False
    deny = banner.get_by_text(re.compile(r'^(?:deny|decline)$', re.I)).filter(visible=True)
    if banner.count() != 1 or deny.count() != 1 or not deny.is_enabled():
        raise JobError('No unique cookie decline option. Visit stopped.')
    validate(page)
    deny.click(timeout=1500)
    banner.wait_for(state='hidden', timeout=1500)
    validate(page)
    return True


def access_prompts(page):
    login = control(page, r'^(?:log in|sign in)$')
    prompt = re.compile(
        r"^(?:captcha|verify (?:you are|that you are|you['’]re) (?:a )?human|"
        r'(?:human |security )?verification(?: required)?|complete the captcha)[.!]?$', re.I)
    verification = page.get_by_text(prompt).or_(
        page.get_by_role('dialog', name=prompt)).filter(visible=True)
    error = page.get_by_text(re.compile(
        r'^An unexpected error occurred\.(?: Please try again in a moment\.)?$', re.I
    )).filter(visible=True)
    return login, verification, error


def check_access(login, verification, error):
    if error.count():
        log('PIMEYES', 'Site reported an unexpected error.')
        raise JobError('Site reported an error. No retry.')
    if login.count():
        log('PIMEYES', 'Sign-in required.')
        raise JobError('Sign in to the connected Chrome window first.')
    if verification.count():
        log('PIMEYES', 'Human verification required.')
        raise JobError('Verification required. Visit stopped.')


def save_report(downloads, run, photo, report, stop):
    if len(downloads) != 1:
        raise JobError('Unexpected download count.')
    tmp = photo.parent / 'report.part'
    downloads[0].save_as(str(tmp))
    check_visit(run, stop)
    if len(downloads) != 1:
        raise JobError('Unexpected download count.')
    return publish_report(tmp, run, report, stop)


def publish_report(tmp, run, report, stop):
    pdf = completed_pdf(tmp)
    if not pdf:
        raise JobError('Report was not a complete PDF.')
    # Exclusive create prevents a stale download from replacing another visit.
    check_visit(run, stop)
    with os.fdopen(os.open(report, os.O_WRONLY | os.O_EXCL | os.O_CREAT, 0o600), 'wb') as out:
        out.write(pdf)
    return result('downloaded', report.name)


def read_report_link(link, tmp, deadline, guard, mark):
    """An inline Chrome PDF viewer opens a tab without emitting a download."""
    guard()
    started = time.monotonic()
    deadline = min(deadline, started + 15)
    remaining = int((deadline - started) * 1000)
    if remaining <= 0:
        raise JobError('Timed out waiting for PDF link. No retry.')
    task = link.evaluate_handle(READ_LINK, [MAX_REPORT, remaining], timeout=remaining)
    try:
        if not task.evaluate('task => !!task'):
            raise JobError('Unexpected PDF link. No retry.')
        mark('downloadStarted', started)
        while True:
            guard()
            if time.monotonic() >= deadline:
                raise JobError('Timed out reading PDF. No retry.')
            encoded = task.evaluate('task => task.wait()')
            if encoded is not None:
                break
    finally:
        with suppress(Error):
            task.evaluate('task => task?.abort()')
            task.dispose()
    guard()
    if not encoded or len(encoded) > 4 * ((MAX_REPORT + 2) // 3):
        raise JobError('Cannot verify PDF response. No retry.')
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_EXCL | os.O_CREAT, 0o600), 'wb') as out:
        out.write(b64decode(encoded, validate=True))


def wait_for_change(page, target, blockers, deadline):
    # Bound each wait so cancellation and automatic downloads without a DOM
    # change are noticed even while waiting for a control.
    remaining = max(1, min(125, (deadline - time.monotonic()) * 1000))
    try:
        if target is None:
            page.wait_for_event('download', timeout=remaining)
        else:
            # Any match wakes us. Only a fresh strict locator may be clicked.
            target.or_(blockers).first.wait_for(state='attached', timeout=remaining)
    except PlaywrightTimeout:
        pass


def upload_box(page):
    return page.locator('main').get_by_role('textbox', name='Upload file', exact=True).filter(visible=True)


def ready_chooser(page, guard, mark=None):
    """The fresh homepage can render the file input before its listeners work."""
    browse, field = upload_box(page), page.locator(FILE_INPUT)
    deadline = time.monotonic() + PICKER_TIMEOUT
    if mark:
        mark('pickerRequested')
    while time.monotonic() < deadline:
        guard()
        if field.count() != 1 or field.input_value() or not field.is_enabled() or browse.count() > 1:
            raise JobError('Expected a unique empty photo picker.')
        try:
            # Only the empty browse control may be tapped again. This loop
            # never sets a file or clicks a search control.
            with page.expect_file_chooser(timeout=400) as event:
                browse.click(timeout=350)
            chooser = event.value
        except PlaywrightTimeout:
            continue
        guard()
        if not chooser.element.evaluate("""(el, selector) =>
                el === document.querySelector(selector) && el.files.length === 0
                && !el.disabled && el.isConnected""", FILE_INPUT):
            raise JobError('Unexpected file chooser. No photo selected.')
        return chooser
    if mark:
        mark('pickerTimedOut')
    raise JobError('The upload picker did not open. No photo selected.')


def empty_report_since(page, since, now):
    """A loading counter alone is inconclusive. Require an explicit report rejection."""
    unavailable = page.get_by_text('Report unavailable', exact=True).filter(visible=True)
    requires_best = page.get_by_text(
        'You can only generate a report if your search has a Best Match.').filter(visible=True)
    if not unavailable.count() or not requires_best.count():
        return None
    if (not control(page, r'^(?:premium search\s+)?0 best matches loaded$').count()
            or not control(page, GENERATE_REPORT).count()
            or page.locator('[aria-busy=true]:visible, [role=progressbar]:visible').count()):
        return None
    return now if since is None else since


def select_file(run, photo, field, chooser):
    """Notify the local operator only after Chrome accepts this exact file."""
    if chooser:
        chooser.set_files(str(photo), timeout=3500)
    else:
        field.set_input_files(str(photo), timeout=3500)
    review = getattr(run, 'on_upload', None)
    if review:
        review(photo, run.hashes)


def log_notice(locator, pattern, fallback):
    """Only echo a known, whole UI message. Never log URLs or result text."""
    for raw in locator.all_inner_texts():
        text = ' '.join(raw.split())
        if pattern.fullmatch(text):
            log('PIMEYES', f'Displayed “{text}”')
            return
    log('PIMEYES', fallback)


def run_search(page, run, photo, report, stop, *, validate=trusted, timeout=90):
    """One attempt. A timeout or an uncertain result never replays the file or search."""
    def guard():
        check_visit(run, stop)
        validate(page)

    def mark(key, at=None):
        if key not in run.timings:
            elapsed = (time.monotonic() if at is None else at) - run.started
            run.timings[key] = round(elapsed, 4)
            log('PIMEYES', f'Playwright {key} at +{elapsed:.3f} s')

    guard()
    login, verification, error = access_prompts(page)
    check_access(login, verification, error)
    decline_cookies(page, validate)
    field = page.locator(FILE_INPUT)
    if field.count() != 1 or run.photos != [photo] or run.hashes != [sha256_image(photo)]:
        raise JobError('No unique upload input or frame changed.')
    if report.exists() or report.is_symlink():
        raise JobError('Report destination already exists.')
    if control(page, GENERATE_REPORT).count():
        raise JobError('Unexpected prior search results.')

    modal = page.get_by_role('dialog').filter(visible=True)
    unchecked = page.locator('input[type=checkbox]:visible:not(:checked)').or_(
        modal.get_by_role('checkbox', checked=False))
    start = control(page, r'^start search$', active=True)
    needs_picker = homepage_start(page) or page.url.rstrip('/') == HOME or upload_box(page).count()
    generate = control(page, GENERATE_REPORT, active=True)
    create = control(page, r'^create report$', active=True)
    download = control(page, r'^(?:pdf|download(?: (?:the )?(?:pdf|report|pdf report|report pdf))?)$',
                       active=True)
    empty = page.get_by_text(NO_RESULTS).filter(visible=True)
    rejected = page.get_by_text(POOR_QUALITY).filter(visible=True)
    best = page.get_by_text(re.compile(
        r'^best(?: match(?:es)?| results)?(?:\s*\(\d+\))?$', re.I)).filter(visible=True)
    blockers = login.or_(verification).or_(error).or_(unchecked)
    if unchecked.count():
        log('PIMEYES', 'Unchecked terms before photo selection. Stopped.')
        return result('terms')
    downloads = []
    started = generated = form_submitted = clicked = False
    busy = page.locator('[aria-busy=true]:visible, [role=progressbar]:visible')
    last_state = None
    observe_at = repeat_at = 0

    def observe(force=False):
        nonlocal last_state, observe_at, repeat_at
        now = time.monotonic()
        if not force and now < observe_at:
            return
        observe_at = now + .5
        state = (waiting, modal.count(), busy.count(), start.count(), best.count(), generate.count())
        if state != last_state or force or now >= repeat_at:
            last_state, repeat_at = state, now+15
            stage, dialogs, loading, starts, headings, reports = state
            log('PIMEYES', f'+{now-run.started:.2f} s · waiting for {stage} · dialogs {dialogs} · '
                f'loading indicators {loading} · start buttons {starts} · '
                f'best match headings {headings} · enabled report controls {reports}')

    def received(item):
        downloads.append(item)
        mark('downloadStarted')

    def guard_link():
        guard()
        if downloads:
            raise JobError('Unexpected download count.')

    page.on('download', received)
    try:
        guard()
        chooser = None
        if needs_picker:
            def check_picker():
                guard()
                check_access(login, verification, error)
                decline_cookies(page, validate)
                if unchecked.count() or modal.count() or generate.count() or best.count():
                    raise JobError('Page changed before photo selection.')

            chooser = ready_chooser(page, check_picker, mark)
            check_picker()
            # The homepage invitation can appear after the upload input.
            # Only a dialog or a separate control may submit the search.
            homepage_start(page)
            start = start.and_(page.locator(':not(main *)'))
            if run.hashes != [sha256_image(photo)]:
                raise JobError('Visit frame changed while opening the picker.')
            guard()
        mark('browserReady')
        select_file(run, photo, field, chooser)
        mark('fileSelected')
        deadline = time.monotonic() + timeout
        start_deadline = min(deadline, time.monotonic() + SEARCH_START_TIMEOUT)
        empty_since = ambiguous_since = notice_since = None
        report_state = None
        require_results_scope = False
        waiting = 'Start Search'
        while time.monotonic() < (deadline if started else start_deadline):
            guard()
            check_access(login, verification, error)
            if decline_cookies(page, validate):
                continue
            if unchecked.count():
                log('PIMEYES', 'Unchecked terms. Stopped without accepting.')
                return result('terms')
            observe()
            if downloads:
                if not generated:
                    raise JobError('Unexpected download before report request.')
                guard()
                step = save_report(downloads, run, photo, report, stop)
                mark('pdfVerified')
                return step
            if not started:
                dialogs = modal.count()
                if dialogs > 1:
                    raise JobError('Ambiguous search dialogs.')
                target = control(modal, r'^start search$', active=True) if dialogs else start
                if rejected.count() and not target.count() and not generate.count() and not best.count():
                    # Standard search was disabled. Do not select Deep Search.
                    log_notice(rejected, POOR_QUALITY, 'Standard search rejected the photo for quality.')
                    return result('poor_quality')
                if unique(target, 'Start Search'):
                    guard()
                    submitted = time.monotonic()
                    target.click(timeout=3000)
                    started = True
                    mark('searchStarted', submitted)
                    waiting = 'visible results'
                    observe_at = 0
                    blockers = blockers.or_(empty)
                    continue
            elif empty.count():
                mark('noResultsNotice')
                waiting = 'confirmed no results'
                # A loading placeholder can precede real results. Do not submit
                # another photo while the page is busy or contradicts the notice.
                now = time.monotonic()
                if busy.count() or best.count():
                    notice_since = None
                elif notice_since is None:
                    notice_since = now
                if notice_since is None or now - notice_since < NO_RESULTS_SETTLE_SECONDS:
                    wait_for_change(page, None, blockers, deadline)
                    continue
                mark('noResultsConfirmed')
                log_notice(empty, NO_RESULTS, 'No-results notice detected.')
                observe(force=True)
                return result('no_match')
            elif not generated:
                notice_since = None
                waiting, target = 'visible results', best
                headings = best.count()
                if headings:
                    mark('resultsVisible')
                    waiting, target = 'Generate Report', generate
                    count = generate.count()
                    # Once copies appear, a toolbar left alone during a re-render
                    # must never qualify as the single global control.
                    require_results_scope |= count > 1
                    if not count:
                        ambiguous_since = None
                        now = time.monotonic()
                        empty_since = empty_report_since(page, empty_since, now)
                        if empty_since is not None and now - empty_since >= 5 and not generate.count():
                            mark('zeroMatches')
                            log('PIMEYES', 'Report unavailable. Zero best matches for at least 5 s.')
                            return result('no_match')
                    else:
                        empty_since = None
                    if count and require_results_scope:
                        target = results_report(page, best, generate) if headings == 1 else None
                        scoped = target.count() if target is not None else 0
                        now = time.monotonic()
                        if report_state != (count, headings, scoped):
                            report_state = count, headings, scoped
                            decision = 'using results control' if scoped == 1 else 'waiting for one results control'
                            log('PIMEYES', f'Generate Report · {count} enabled · {headings} headings · '
                                f'{scoped} in results · {decision}')
                            log('PIMEYES', f'Report controls · {report_layout(generate)}')
                        if scoped != 1:
                            if ambiguous_since is None:
                                ambiguous_since = now
                            if now - ambiguous_since >= REPORT_SETTLE_SECONDS:
                                raise JobError('Ambiguous Generate Report controls. No retry.')
                            # Poll without waking immediately on the duplicate controls.
                            # Each pass rechecks cancellation, terms, access and no results.
                            wait_for_change(page, None, blockers, deadline)
                            continue
                        ambiguous_since = None
                    if count and unique(target, waiting):
                        # A temporary dialog may cover the results for several seconds.
                        # Only the actionability check can repeat, never the click.
                        try:
                            target.click(trial=True, timeout=250)
                        except PlaywrightTimeout:
                            mark('reportControlBlocked')
                            continue
                        if blockers.count() or not best.count():
                            continue
                        if download.count() or create.count():
                            raise JobError('Unexpected prior PDF control. No retry.')
                        guard()
                        if downloads:
                            raise JobError('Unexpected download before report request.')
                        generated = True
                        requested = time.monotonic()
                        target.click(timeout=3000)
                        mark('reportRequested', requested)
                        continue
                else:
                    empty_since = ambiguous_since = None
            elif not clicked:
                waiting, target = 'PDF download', download
                if not form_submitted:
                    target = download.or_(create)
                    if unique(create, 'Create report'):
                        mark('reportFormVisible')
                        form = page.locator('form').filter(has=create)
                        name = form.get_by_placeholder('Enter file name', exact=True)
                        copy = form.get_by_role('checkbox', checked=False)
                        if (download.count() or form.count() != 1 or name.count() != 1
                                or form.get_by_role('checkbox').count() != 1 or copy.count() != 1
                                or not form.get_by_text(re.compile(r'^Send a copy to', re.I)).count()):
                            raise JobError('Cannot verify a download-only report. No retry.')
                        guard()
                        name.fill(report.stem, timeout=2000)
                        if name.input_value() != report.stem or copy.count() != 1 or downloads:
                            raise JobError('Report settings changed. No retry.')
                        guard()
                        form_submitted = True
                        requested = time.monotonic()
                        form.get_by_role('button', name=re.compile(r'^create report$', re.I)).click(timeout=3000)
                        mark('reportSubmitClicked', requested)
                        print('Playwright waiting for PimEyes to make the PDF available.', flush=True)
                        continue
                if unique(download, 'PDF'):
                    mark('pdfLinkVisible')
                    inline = download.evaluate(
                        """el => el.matches('a[target="_blank" i]:not([download])')""")
                    guard()
                    if downloads:
                        continue  # The report action already started a download.
                    if inline:
                        tmp = photo.parent / 'report.part'
                        read_report_link(download, tmp, deadline, guard_link, mark)
                        check_access(login, verification, error)
                        if unchecked.count():
                            return result('terms')
                        guard_link()
                        step = publish_report(tmp, run, report, stop)
                        mark('pdfVerified')
                        return step
                    clicked = True
                    download.click(timeout=3000)
                    deadline = min(deadline, time.monotonic() + 15)
                    continue
            else:
                waiting, target = 'download confirmation', None

            if not downloads:
                wait_for_change(page, target, blockers, deadline if started else start_deadline)
        if not started:
            mark('startTimedOut')
        if ambiguous_since is not None:
            raise JobError('Ambiguous Generate Report controls. No retry.')
        raise JobError(f'Timed out waiting for {waiting}. No retry.')
    finally:
        page.remove_listener('download', received)


class PlaywrightBrowser:
    """Keep all Playwright API calls on one thread, separate from the live camera."""
    def __init__(self, photo, report):
        self.photo, self.report = photo, report
        self.stop = threading.Event()
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='playwright')
        self.engine = self.context = self.page = None
        self.ready = False

    def prepare(self, shutdown):
        self._wait(self.pool.submit(self._open), shutdown)

    def _open(self):
        self.engine = sync_playwright().start()
        self.context = open_chrome(self.engine)
        self.page = self.context.pages[0] if self.context.pages else self.context.new_page()
        self.page.set_default_timeout(3000)
        self.page.goto(HOME, wait_until='domcontentloaded', timeout=15000)
        trusted(self.page)
        login, verification, error = access_prompts(self.page)
        field = self.page.locator(FILE_INPUT)
        field.or_(login).or_(verification).or_(error).first.wait_for(state='attached', timeout=6000)
        trusted(self.page)
        check_access(login, verification, error)
        if field.count() != 1:
            raise JobError('Unable to verify upload control.')
        self.ready = True

    def ready_for_frame(self):
        return self.ready and not self.stop.is_set()

    def search(self, run):
        if not self.ready_for_frame():
            raise JobError('Browser is not ready.')
        self.ready = False
        return self._wait(self.pool.submit(run_search, self.page, run, self.photo, self.report, self.stop),
                          run.cancel)

    def _wait(self, future, cancel):
        while not future.done():
            if self.stop.is_set() or cancel.is_set():
                raise JobError('Visit interrupted.')
            wait([future], timeout=.025)
        try:
            return future.result()
        except Error as exc:
            raise JobError('Playwright browser stopped (' + type(exc).__name__ + '). No retry.') from None

    def _close(self):
        try:
            if self.context:
                self.context.close()
        finally:
            if self.engine:
                self.engine.stop()

    def close(self):
        if not self.stop.is_set():
            self.stop.set()
            self.pool.submit(self._close)
            self.pool.shutdown(wait=False)


LENS_HOME = 'https://images.google.com/?hl=en'


def google_page(url):
    p = urlsplit(url)
    return (p.scheme == 'https' and p.netloc in ('images.google.com', 'www.google.com', 'lens.google.com')
            and p.path in ('', '/', '/imghp', '/search'))


def result_links(links):
    """Ignore ads, Google navigation and tracking parameters. Never follow them in Chrome."""
    found = []
    for raw in links:
        link = public_url(raw)
        if not link:
            continue
        p = urlsplit(link)
        if p.hostname == 'www.google.com' and p.path in ('/url', '/imgres'):
            params = parse_qs(p.query)
            link = public_url((params.get('imgrefurl') or params.get('url') or params.get('q') or [''])[0])
        if (not link or not link.startswith('https://') or '?' in link or link in found
                or domain(link) in ('google.com', 'googleusercontent.com', 'gstatic.com',
                                    'googleadservices.com', 'youtube.com')):
            continue
        found.append(link)
    return found


def search_lens(page, image, guard):
    """Use Google Images' visible Paste image link control once. No file input."""
    def check():
        guard()
        if page.url.startswith('https://www.google.com/sorry/'):
            raise JobError('Google requested verification. Continue manually in the open tab.')
        if not google_page(page.url):
            raise JobError('Unexpected Google page.')

    if not lens_image(image):
        raise JobError('No eligible public image link.')
    guard()
    page.goto(LENS_HOME, wait_until='domcontentloaded', timeout=4500)
    check()
    button = page.locator('[aria-label="Search by image"]:visible')
    button.click(timeout=1800)
    field = page.locator('input[placeholder*="image link" i]:visible')
    field.wait_for(state='visible', timeout=1800)
    check()
    # Google Images can open directly on /search?udm=2, with unrelated
    # suggestions already in #search. A blank form there is a valid start.
    landing = urlsplit(page.url)
    if field.input_value() or parse_qs(landing.query).keys() & {'q', 'vsrid', 'vsint', 'imgurl', 'tbs'}:
        raise JobError('Expected an empty Google Images search.')
    field.fill(image, timeout=1000)
    check()
    if field.input_value() != image or urlsplit(page.url) != landing:
        raise JobError('Google Images link changed.')
    field.press('Enter', timeout=2500)
    # Results are leads only. Similar-looking images, names and snippets never
    # reach the research workers. Each destination needs independent verification.
    until = time.monotonic() + 6
    results_loaded = False
    while time.monotonic() < until:
        guard()
        location = urlsplit(page.url)
        if (location.scheme == 'https' and location.netloc == 'lens.google.com'
                and location.path in ('/uploadbyurl', '/v3/uploadbyurl')):
            page.wait_for_timeout(150)
            continue
        check()
        # Google may change the landing URL several times. Only a new visual
        # search result ID distinguishes Lens from the preloaded suggestions.
        if location.path == '/search' and parse_qs(location.query).get('vsrid') and not field.is_visible():
            page.wait_for_load_state('domcontentloaded', timeout=2000)
            check()
            results_loaded = True
            links = page.locator('#search a[href]:visible, [role=main] a[href]:visible, main a[href]:visible')
            urls = result_links(links.evaluate_all('els => els.slice(0, 100).map(el => el.href)'))
            if urls:
                check()
                return urls
        page.wait_for_timeout(150)
    if not results_loaded:
        raise JobError('Google never opened a new Lens results page. Check the open tab.')
    return []


class SessionBrowser:
    """One Chrome connection, a PimEyes tab and an optional temporary Lens tab."""
    def __init__(self, downloads):
        self.downloads = Path(downloads).resolve()
        self.engine = self.browser = self.context = self.page = None
        self.shutdown = None
        self.stop = threading.Event()
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='session-chrome')
        self.lock = threading.Lock()
        self.pending = None
        self.used = set()
        self.lens_used = set()
        self.lens_paused = False
        self.blank = True

    def _active(self):
        if self.stop.is_set() or self.shutdown is None or self.shutdown.is_set():
            raise JobError('Chrome session stopped.')

    @staticmethod
    def _wait(task):
        try:
            return task.result()
        except Error as exc:
            raise JobError(f'Chrome session stopped ({type(exc).__name__}). No retry.') from None

    def prepare(self, shutdown):
        with self.lock:
            if self.shutdown is not None or not self.downloads.is_dir():
                raise JobError('Cannot prepare Chrome session.')
            self.shutdown = shutdown
            self._active()
            self.pending = task = self.pool.submit(self._open)
        try:
            self._wait(task)
        except Exception:
            self.close()
            raise

    def _open(self):
        self.engine = sync_playwright().start()
        self._attach()
        self._home()

    def _attach(self):
        # Leave Chrome's normal download and display preferences alone.
        self._active()
        browser = connect_regular_chrome(self.engine)
        self._active()
        contexts = browser.contexts
        if len(contexts) != 1:
            raise JobError('Cannot identify a unique regular Chrome context.')
        self.context = contexts[0]
        self.page = self.context.new_page()
        self.blank = True
        self.page.set_default_timeout(3000)
        agent = self.page.evaluate('navigator.userAgent')
        if ' Chrome/' not in agent or 'HeadlessChrome/' in agent or ' Edg/' in agent:
            raise JobError('Expected visible Google Chrome.')
        self.browser = browser

    def _home(self):
        """Navigate only our blank tab. Recheck warmed controls before every upload."""
        self._active()
        page = self.page
        if (not self.browser.is_connected() or self.browser.contexts != [self.context]
                or page.is_closed()):
            raise JobError('Chrome session changed. No retry.')
        if self.blank:
            if page.url != 'about:blank':
                raise JobError('Chrome tab changed. No retry.')
            page.goto(HOME, wait_until='domcontentloaded', timeout=15000)
            self.blank = False
        trusted(page)
        if page.url.rstrip('/') != HOME:
            raise JobError('Expected a fresh search page.')
        login, verification, error = access_prompts(page)
        field = page.locator(FILE_INPUT)
        field.or_(login).or_(verification).or_(error).first.wait_for(state='attached', timeout=6000)
        if login.count():
            raise JobError('Sign in to the connected Chrome window before starting the session.')
        check_access(login, verification, error)
        trusted(page)
        if (page.url.rstrip('/') != HOME or field.count() != 1 or field.input_value()
                or control(page, r'^(?:generate report|create report)$').count()):
            raise JobError('Expected one empty upload control and no prior search.')
        homepage_start(page)

    def search(self, run):
        with self.lock:
            self._active()
            if self.pending is None or not self.pending.done():
                raise JobError('Chrome is not ready for another visit.')
            if (not isinstance(run.id, str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,64}', run.id)
                    or run.id in self.used):
                raise JobError('Invalid or already submitted visit.')
            # Reserve before dispatch. A failed, interrupted or uncertain attempt
            # must never become eligible for a second submission.
            self.used.add(run.id)
            self.pending = task = self.pool.submit(self._search, run, run.id)
        return self._wait(task)

    def _search(self, run, visit_id):
        report = self.downloads / f'mirror-{visit_id}.pdf'

        def authorized():
            self._active()
            check_visit(run, self.stop)
            if (run.id != visit_id or not isinstance(run.consent, Mapping) or
                    not all(run.consent.get(key) is True for key in ('search', 'publicReveal', 'chrome'))):
                raise JobError('Missing visit permission.')

        with run.lock:
            authorized()
            if (not run.scratch or 'browserReady' in run.timings
                    or not isinstance(run.photos, list) or len(run.photos) != 1
                    or not isinstance(run.hashes, list) or len(run.hashes) != 1
                    or report.exists() or report.is_symlink()):
                raise JobError('Expected one fresh frame and report destination.')
            photo, digest = run.photos[0], run.hashes[0]
            try:
                if (not isinstance(photo, Path) or photo.suffix.lower() not in ('.jpg', '.jpeg', '.png')
                        or photo.parent != Path(run.scratch.name).resolve()
                        or os.path.lexists(photo.parent / 'report.part')
                        or digest != sha256_image(photo)):
                    raise JobError('Visit frame changed.')
            except (ValueError, OSError):
                raise JobError('Cannot verify visit frame.') from None

        def validate(page):
            trusted(page)
            with run.lock:
                authorized()
                if run.photos != [photo] or run.hashes != [digest]:
                    raise JobError('Visit frame changed.')
                if 'browserReady' not in run.timings and page.url.rstrip('/') != HOME:
                    raise JobError('Unexpected page before upload.')

        # Only an unused, authorized visit can restore a dropped connection.
        # Never recover by resubmitting a photo or adopting an existing tab.
        if self.browser is None:
            raise JobError('Chrome reconnection failed. Restart Mosaic when ready.')
        try:
            self._home()
        except (Error, JobError):
            # Playwright can first notice the disconnect while loading home.
            if self.browser.is_connected():
                raise
            with run.lock:
                authorized()
            self.browser = self.context = self.page = None
            log('CHROME', 'Connection dropped. Reconnecting once. Click Allow in Chrome if prompted.')
            self._attach()
            with run.lock:
                authorized()
            self._home()
        validate(self.page)
        try:
            return run_search(self.page, run, photo, report, run.cancel, validate=validate)
        finally:
            # Clear the previous results even on cancellation. Never navigate a
            # repurposed tab or try the same visit again after a failure.
            self._clear_tab()

    def image_sources(self, run, image):
        """Queue exactly one Google lookup on the existing Playwright thread."""
        def guard():
            self._active()
            with run.lock:
                check_visit(run, self.stop)
                if (run.demo or not run.pdf_hash or 'pdfVerified' not in run.timings
                        or run.lens_image != image or not lens_image(image)
                        or not all(run.consent.get(k) is True for k in
                                   ('search', 'publicReveal', 'chrome', 'googleLens'))):
                    raise JobError('Missing permission or verified report image.')

        guard()
        with self.lock:
            self._active()
            if run.id not in self.used or run.id in self.lens_used:
                raise JobError('Unknown or already checked report.')
            if self.lens_paused:
                return []
            self.lens_used.add(run.id)
            task = self.pool.submit(self._image_sources, image, guard)
        try:
            return self._wait(task)
        except JobError:
            # Do not retry a challenge, sign-in, unexpected navigation or
            # broken Google interface on the next photo or iPad reconnect.
            guard()
            with self.lock:
                self.lens_paused = True
            log('LENS', 'Google unavailable. Lens paused for this session. Continuing with report pages.')
            return []

    def _image_sources(self, image, guard):
        guard()
        if not self.browser or not self.browser.is_connected() or self.browser.contexts != [self.context]:
            raise JobError('Chrome session changed.')
        page = self.context.new_page()
        completed = False
        try:
            page.set_default_timeout(1800)
            if page.url != 'about:blank':
                raise JobError('Expected a fresh Google Images tab.')
            urls = search_lens(page, image, guard)
            completed = True
            return urls
        finally:
            with suppress(Error):
                if not page.is_closed():
                    if page.url.startswith('https://www.google.com/sorry/'):
                        log('LENS', 'Google requested human verification. Check the open tab.')
                    elif len(self.context.pages) > 1 and (page.url == 'about:blank'
                            or (completed and google_page(page.url))):
                        page.close()

    def _clear_tab(self, *, closing=False):
        if self.page is None or self.page.is_closed():
            return
        if self.page.url != 'about:blank':
            trusted(self.page)
        if closing and len(self.context.pages) > 1:
            self.page.close()
        elif self.page.url != 'about:blank':
            self.page.goto('about:blank', wait_until='commit', timeout=3000)
        self.blank = True

    def _disconnect(self):
        try:
            with suppress(Error, JobError):
                self._clear_tab(closing=True)
        finally:
            if self.engine:
                self.engine.stop()

    def close(self):
        with self.lock:
            if self.stop.is_set():
                return
            self.stop.set()
            self.pool.submit(self._disconnect)
        self.pool.shutdown(wait=True)


if __name__ == '__main__':
    try:
        sign_in()
    except JobError as exc:
        raise SystemExit(str(exc)) from None
    except Error:
        raise SystemExit('Chrome could not complete sign-in setup. Check the connection and retry.') from None
