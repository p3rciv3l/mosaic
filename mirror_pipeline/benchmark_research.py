"""Offline PDF-to-name benchmarks with fictional pages and simulated model latency."""
from io import BytesIO
import math
from statistics import median
import time
from unittest.mock import patch

from pypdf import PdfWriter
from pypdf.annotations import Link
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from reveal_research import Research, Visit
from reveal_sources import Page, read_report, warm_reader

NAME = 'Mara Vale'
PROFILE = 'https://example.org/people/fictional'
ARTICLE = 'https://example.net/story'


def report(urls, *, image='https://example.org/portrait.jpg', labels='Image URL Source URL'):
    writer = PdfWriter()
    font = DictionaryObject({NameObject('/Type'): NameObject('/Font'),
                             NameObject('/Subtype'): NameObject('/Type1'),
                             NameObject('/BaseFont'): NameObject('/Helvetica')})
    for i, url in enumerate(urls):
        page = writer.add_blank_page(400, 400)
        page[NameObject('/Resources')] = DictionaryObject({
            NameObject('/Font'): DictionaryObject({NameObject('/F1'): font})})
        content = DecodedStreamObject()
        content.set_data(f'BT /F1 10 Tf 20 100 Td ({labels}) Tj ET'.encode())
        page.replace_contents(content)
        for j, target in enumerate((image, url)):
            writer.add_annotation(i, Link(rect=(0, j*80, 160, j*80+60), url=target))
    buf = BytesIO()
    writer.write(buf)
    return buf.getvalue()


def sample(data, direct):
    run = Visit()
    def fetch(lead, cancel):
        if lead.url not in (PROFILE, ARTICLE):
            cancel.wait(.15)  # Slow early sources.
            raise ValueError('Unavailable')
        cancel.wait(.01)
        credit = (NAME,) if direct and lead.url == PROFILE else ()
        return Page(lead.url, NAME, credit, credit)

    def analyze(page, cancel, model, *, name_only):
        cancel.wait(.02 if name_only else .12)
        identity = dict(name=NAME, source=page.url, quote=NAME, linkage='Fictional profile',
                        confidence='high', ambiguity='')
        return identity if name_only else dict(identity=identity, findings=[])

    with (patch('reveal_research.fetch_page', side_effect=fetch),
          patch('reveal_codex.read_source', side_effect=analyze),
          patch('reveal_codex.discover', return_value=dict(identity=dict(name=NAME), findings=[]))):
        run.started = time.monotonic()
        leads = read_report(data)
        parsed = time.monotonic() - run.started
        research = Research(run, 8, 'offline')
        try:
            research.begin(leads)
            with run.changed:
                if not run.changed.wait_for(lambda: run.name == NAME, timeout=2):
                    raise RuntimeError('Expected the fictional name')
                total = time.monotonic() - run.started
        finally:
            run.stop()
            for pool in (research.fetch, research.agents):
                pool.shutdown(wait=True)
        return parsed * 1000, total * 1000


def main():
    warm_reader()
    for direct, count in ((True, 16), (False, 3)):
        data = report([f'https://example.com/article/{i}' for i in range(count)] + [PROFILE, ARTICLE])
        rows = [sample(data, direct) for _ in range(20)]
        print(f'Fictional {"local credit" if direct else "one qualified source"}, {count} slow pages, n={len(rows)}')
        for label, times in zip(('PDF parse', 'PDF to name'), zip(*rows)):
            p95 = sorted(times)[math.ceil(.95 * len(times)) - 1]
            print(f'{label}: median {median(times):.1f} ms, p95 {p95:.1f} ms')


if __name__ == '__main__':
    main()
