"""Offline timing of the search driver in disposable, network-blocked Chrome."""
import argparse
import base64
from contextlib import contextmanager, redirect_stdout
import io
import math
from pathlib import Path
from statistics import median
import tempfile
import threading
import time

import cv2
import numpy as np
from playwright.sync_api import sync_playwright
from pypdf import PdfWriter

import mirror_playwright as driver
from mirror_queue import SUFFIXES, sha256_image
from reveal_research import Visit


def blank_pdf():
    writer = PdfWriter()
    writer.add_blank_page(400, 400)
    stream = io.BytesIO()
    writer.write(stream)
    return stream.getvalue()


def fixture(pdf, delay=0, *, decode=False):
    """Delay each of results and report availability by delay milliseconds."""
    url = 'data:application/pdf;base64,' + base64.b64encode(pdf).decode()
    return f'''<main><input type=file capture accept="image/*">
    <input type=file hidden multiple accept="image/jpeg,image/png"
      onchange="counts.file++; document.title='selected'; preview(this.files[0])">
    <dialog><input type=checkbox checked><button onclick="counts.submit++; this.parentElement.close();
      show('section')">Start Search</button></dialog>
    <section hidden><h2>Best matches</h2>
    <button onclick="counts.report++; this.hidden=true; show('a')">Generate Report</button>
    <a hidden download="report.pdf" onclick="counts.pdf++" href="{url}">Download PDF</a></section></main>
    <script>
    window.counts = {{file:0, submit:0, report:0, pdf:0}};
    async function preview(file) {{
        if ({str(decode).lower()}) {{
            const start = performance.now();
            const bitmap = await createImageBitmap(file);
            bitmap.close();
            window.decodeMs = performance.now() - start;
        }}
        document.querySelector('dialog').showModal();
    }}
    function show(selector) {{
        const reveal = () => document.querySelector(selector).hidden = false;
        if ({delay}) setTimeout(reveal, {delay});
        else reveal();
    }}
    </script>'''


def local_only(page):
    if page.url != 'about:blank':
        raise RuntimeError('Unexpected navigation in offline fixture')


def select_images(folder, count):
    """Plan the entire run without cycling files, including byte-identical copies."""
    if folder.is_symlink() or not folder.is_dir():
        raise ValueError('Expected a local image directory')
    images = {}
    for path in sorted(folder.iterdir()):
        if path.name.startswith('.') or path.suffix.lower() not in SUFFIXES or path.is_symlink():
            continue
        try:
            digest = sha256_image(path)
        except (OSError, ValueError):
            continue
        images.setdefault(digest, path)
    if len(images) < count:
        raise ValueError(f'Need {count} distinct images, found {len(images)}')
    pairs = [(path, digest) for digest, path in images.items()]
    return sorted(pairs[:count], key=lambda pair: pair[0].stat().st_size)


def sample(context, root, pdf, delay, source=None):
    page = context.new_page()
    try:
        photo, report = root / 'frame.jpg', root / 'result.pdf'
        if source is None:
            cv2.imwrite(str(photo), np.zeros((96, 128, 3), dtype=np.uint8))
            digest = sha256_image(photo)
        else:
            path, digest = source
            # The driver writes report.part beside the frame. Never pass an original.
            photo = photo.with_suffix(path.suffix.lower())
            photo.write_bytes(path.read_bytes())
        page.set_content(fixture(pdf, delay, decode=source is not None))
        run = Visit()
        run.photos, run.hashes = [photo], [digest]
        with redirect_stdout(io.StringIO()):
            run.started = time.monotonic()
            step = driver.run_search(page, run, photo, report, threading.Event(),
                                     validate=local_only, timeout=5 + 2 * delay / 1000)
            total = time.monotonic() - run.started
        if (step['status'] != 'downloaded' or report.read_bytes() != pdf or
                page.evaluate('counts') != dict(file=1, submit=1, report=1, pdf=1)):
            raise RuntimeError('Unexpected actions or report')
        row = {**run.timings, 'total': total}
        if source is not None:
            row['decodeOnly'] = page.evaluate('window.decodeMs') / 1000
        return row
    finally:
        page.close()


@contextmanager
def offline_chrome(engine):
    with tempfile.TemporaryDirectory() as directory:
        context = driver.open_chrome(engine, profile=Path(directory) / 'profile')
        try:
            context.set_offline(True)
            context.route('**/*', lambda route: route.abort())
            yield context
        finally:
            context.close()


def summarize(rows, count, mode, delay):
    print(f'{mode}, 2 × {delay} ms injected, n={count}, failures={count-len(rows)}')
    for key in rows[0] if rows else ():
        times = sorted(row[key] * 1000 for row in rows)
        print(f'{key:20s} median {median(times):6.1f} ms  '
              f'p95 {times[math.ceil(.95*len(times))-1]:6.1f} ms')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runs', type=int, default=20, help='Samples per group')
    parser.add_argument('--delay-ms', type=int, default=150)
    parser.add_argument('--compare-fresh', action='store_true',
                        help='Compare a warm Chrome process with a fresh process per sample')
    parser.add_argument('--images', type=Path, help='Local JPEG/PNG folder, one distinct file per sample')
    args = parser.parse_args()
    if args.runs < 1 or args.delay_ms < 1:
        parser.error('Use positive counts and delays')
    groups = [('warm', 0), ('warm', args.delay_ms)]
    if args.compare_fresh:
        groups += [('fresh', 0), ('fresh', args.delay_ms)]
    count = args.runs * len(groups)
    try:
        sources = select_images(args.images, count) if args.images else [None] * count
    except (OSError, ValueError) as exc:
        parser.error(str(exc) if isinstance(exc, ValueError) else 'Cannot read source folder')
    pdf = blank_pdf()
    failed = False
    start = time.monotonic()
    with sync_playwright() as engine, offline_chrome(engine) as warm:
        print(f'Playwright local Chrome startup {(time.monotonic()-start)*1000:.0f} ms')
        for index, (mode, delay) in enumerate(groups):
            rows = []
            # Interleave file sizes across groups. No retries or image reuse.
            for source in sources[index::len(groups)]:
                with tempfile.TemporaryDirectory() as folder:
                    try:
                        if mode == 'fresh':
                            launched = time.monotonic()
                            with offline_chrome(engine) as fresh:
                                startup = time.monotonic() - launched
                                row = sample(fresh, Path(folder), pdf, delay, source)
                                row['chromeStartup'] = startup
                        else:
                            row = sample(warm, Path(folder), pdf, delay, source)
                        rows.append(row)
                    except Exception as exc:
                        print('Failed sample', type(exc).__name__)
                        failed = True
            summarize(rows, args.runs, mode, delay)
    if failed:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
