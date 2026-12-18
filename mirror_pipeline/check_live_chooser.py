"""Time the public PimEyes file chooser. Never select an image or submit a search."""

from pathlib import Path
import tempfile
import time

from playwright.sync_api import Error, sync_playwright

from mirror_playwright import (FILE_INPUT, HOME, access_prompts, decline_cookies, open_chrome,
                               ready_chooser, trusted, upload_box)
from reveal_codex import JobError


def open_chooser(page, validate=trusted):
    # A Log in link is expected for this signed-out, chooser-only check.
    _, verification, error = access_prompts(page)
    def check_page():
        validate(page)
        if verification.count() or error.count() or page.get_by_role('dialog').count():
            raise JobError('Verification, dialog or page error. Stopping.')
        if decline_cookies(page, validate):
            print('Declined optional cookies.', flush=True)

    for target in (page.locator(FILE_INPUT), upload_box(page)):
        target.or_(verification).or_(error).first.wait_for(state='attached', timeout=4000)
        check_page()
    ready = time.monotonic()
    check_page()
    click = time.monotonic()
    ready_chooser(page, check_page)
    return ready, click, time.monotonic()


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
