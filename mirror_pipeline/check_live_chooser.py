"""Time the public PimEyes file chooser. Never select an image or submit a search."""

from pathlib import Path
import tempfile
import time

from playwright.sync_api import Error, sync_playwright

from mirror_playwright import COOKIE_BANNER, FILE_INPUT, HOME, access_prompts, decline_cookies, open_chrome, trusted
from reveal_codex import JobError


def open_chooser(page, validate=trusted):
    # A Log in link is expected for this signed-out, chooser-only check.
    _, verification, error = access_prompts(page)
    field = page.locator(FILE_INPUT)
    browse = page.locator('main').get_by_role('textbox', name='Upload file', exact=True).filter(visible=True)
    banner = page.locator(COOKIE_BANNER)

    def decline():
        if decline_cookies(page, validate):
            print('Declined optional cookies.', flush=True)

    # Handle a late banner during the click without waiting for it to appear.
    page.add_locator_handler(banner, decline, times=1)
    try:
        for target in (field, browse):
            target.or_(verification).or_(error).first.wait_for(state='attached', timeout=4000)
            validate(page)
            if verification.count() or error.count():
                raise JobError('Verification or page error. Stopping.')
        ready = time.monotonic()
        decline()
        if (field.count() != 1 or not field.is_enabled() or browse.count() != 1
                or page.get_by_role('dialog').count()):
            raise JobError('Expected one upload control and file input with no dialog.')
        validate(page)
        click = time.monotonic()
        with page.expect_file_chooser(timeout=2000) as event:
            browse.click(timeout=1800)
        reached = time.monotonic()
        validate(page)
        if not event.value.element.evaluate(
                '(input, selector) => input.matches(selector) && input.files.length === 0', FILE_INPUT):
            raise JobError('Unexpected or nonempty file chooser.')
        decline()
        return ready, click, reached
    finally:
        page.remove_locator_handler(banner)


def trial():
    started = time.monotonic()
    with tempfile.TemporaryDirectory() as folder, sync_playwright() as engine:
        context = open_chrome(engine, profile=Path(folder) / 'profile', accept_downloads=False)
        try:
            page = context.pages[0] if context.pages else context.new_page()
            opened = time.monotonic()
            response = page.goto(HOME, wait_until='domcontentloaded', timeout=12000)
            trusted(page)
            if not response or response.status != 200:
                raise JobError('Public homepage unavailable.')
            ready, click, reached = open_chooser(page)
            print(f'Chrome {(opened-started)*1000:.0f} ms, page to input {(ready-opened)*1000:.0f} ms, '
                  f'click to chooser {(reached-click)*1000:.0f} ms, total {reached-started:.3f} s',
                  flush=True)
        finally:
            context.close()


if __name__ == '__main__':
    try:
        for _ in range(3):
            trial()
    except JobError as exc:
        raise SystemExit(str(exc)) from None
    except Error as exc:
        raise SystemExit(f'Chooser check stopped ({type(exc).__name__}). No retry.') from None
