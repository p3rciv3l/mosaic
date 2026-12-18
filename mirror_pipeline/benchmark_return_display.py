"""Local, fictional display timing. Call benchmark(context) with visible Playwright Chrome.

No capture, file input, search, CDP connection or model call. Uses one disposable
tab and the installation's own SSE and acknowledgment endpoints.
"""

from http.server import ThreadingHTTPServer
import math
from statistics import median
import time

from mirror_reveal import Installation, background, handler, settings
from reveal_research import ShownFacts, Visit
from reveal_sources import Page

FIRST = 'Mara Vale'
SECOND = 'Alma Reed'
LINES = ('Built a rain harp.', 'Recorded the sound of 47 bridges at dawn.',
         'Tuned the instrument with drops of water.', 'Played a concert in a water tower.')


def reveal(run, name, lines, direct):
    url = 'https://example.org/' + ('credit' if direct else 'program')
    heading = (name,) if direct else ()
    source = Page(url, ' '.join((name, *lines)), heading, heading)
    proof = dict(quote=name, source=url, confidence='high', ambiguity='', linkage='Fictional program')
    with run.lock:
        run.identify(name, proof, source)
        for line in lines:
            run.finding(name, dict(text=line, category='project'), dict(proof, quote=line), True)


def wait_for(predicate):
    end = time.monotonic() + 3
    while not predicate():
        if time.monotonic() > end:
            raise RuntimeError('No visible local display acknowledgment')
        time.sleep(.002)


def benchmark(context, count=20):
    app = Installation(settings([]))
    app.camera_phase = 'position'  # Black idle surface, no arm token.
    hosts = set()
    with ThreadingHTTPServer(('127.0.0.1', 0), handler(app, hosts)) as server:
        host = '127.0.0.1:' + str(server.server_port)
        hosts.add(host)
        background(server.serve_forever, .02)
        tab = context.new_page()
        samples = []
        try:
            tab.goto('http://' + host + '/')
            tab.bring_to_front()
            wait_for(lambda: len(app.displays) == 1)
            display, = app.displays
            for _ in range(count):
                app.history = ShownFacts(replay=True)

                def arrival(name, lines, direct):
                    with app.lock:
                        run = Visit(history=app.history)
                        app.activate(run, display)
                        run.consent = dict(publicReveal=True)
                        reveal(run, name, lines, direct)
                    wait_for(lambda: run.painted_ms is not None and 'firstFactPainted' in run.timings)
                    return run

                first = arrival(FIRST, ['Printed an atlas.'], False)
                reveal(first, SECOND, LINES, True)
                wait_for(lambda: 'nameUpdatedPainted' in first.timings)
                if tab.locator('main h1').inner_text() != SECOND or 'atlas' in tab.locator('main').inner_text():
                    raise RuntimeError('Mixed identities on correction')
                app.end(first)
                tab.wait_for_selector('main h1', state='detached', timeout=1500)
                again = arrival(SECOND, [], True)
                if tab.locator('main p').all_text_contents() != list(LINES):
                    raise RuntimeError('Incomplete return block')
                samples.append((first.painted_ms, first.timings['firstFactPainted'] * 1000,
                                (first.timings['nameUpdatedPainted'] - first.timings['nameUpdated']) * 1000,
                                again.timings['firstFactPainted'] * 1000))
                app.end(again)
                tab.wait_for_selector('main h1', state='detached', timeout=1500)
        finally:
            app.close()
            tab.close()
            server.shutdown()
    print(f'Fictional renderer in visible Chrome, n={len(samples)} pairs')
    for label, series in zip(('name','first line','correction','return block'), zip(*samples)):
        print(f'{label}: median {median(series):.1f} ms, p95 {sorted(series)[math.ceil(.95*count)-1]:.1f} ms')
