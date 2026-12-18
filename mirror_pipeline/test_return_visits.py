"""Local return-visit checks with fictional evidence, no participant or external service."""
from pathlib import Path
import unittest
from unittest.mock import patch

from benchmark_research import NAME, PROFILE, ARTICLE
from mirror_reveal import Installation, settings
from reveal_research import Visit
from reveal_sources import Page


LINE = 'Recorded the sound of 47 bridges at dawn.'
SECOND = 'Printed a street atlas.'
OTHER = 'Elio Drake'


def credit(run, name=NAME, url=PROFILE, direct=False):
    page = Page(url, name, (name,) if direct else (), (name,) if direct else ())
    run.identify(name, dict(quote=name, source=url, confidence='high', ambiguity='',
                            linkage='Fictional individual credit.'), page)


def finding(run, text, url=PROFILE):
    proof = dict(quote=text, source=url, confidence='high', ambiguity='', linkage='Program credit.')
    run.finding(run.name, dict(text=text, category='project'), proof, linked=True)


class ReturnTests(unittest.TestCase):
    def setUp(self):
        with patch('mirror_reveal.FACE_MODEL', Path(__file__)):
            self.app = Installation(settings(['--live', '--detector', __file__]))
        self.addCleanup(self.app.close)

    def arrival(self):
        run = self.app.current = Visit(history=self.app.history)
        run.consent = dict(search=True, publicReveal=True)
        return run

    def test_fresh_supported_full_name_flashes_history_and_new_work_appends(self):
        run = self.arrival()
        credit(run)
        finding(run, LINE)
        run.sent([LINE])
        self.app.end(run)
        self.assertEqual(run.screen(), {})
        self.assertFalse(run.facts or run.photos or run.consent or run.pages)
        new = self.arrival()
        self.assertNotIn('name', new.screen())
        credit(new, name=NAME.upper(), url=ARTICLE)
        self.assertEqual(new.screen(), dict(visit=new.id, name=NAME.upper(), facts=[LINE], flash=1))
        finding(new, LINE, ARTICLE)
        finding(new, SECOND, ARTICLE)
        self.assertEqual(new.screen()['facts'], [LINE, SECOND])
        self.app.end(new)
        third = self.arrival()
        credit(third)
        self.assertEqual(third.screen()['flash'], 2)
        self.assertEqual(third.screen()['facts'], [LINE, SECOND])

    def test_correction_replaces_flash_and_rejects_previous_paint_events(self):
        run = self.arrival()
        credit(run)
        finding(run, LINE)
        self.app.end(run)
        new = self.arrival()
        credit(new, OTHER, ARTICLE)
        self.assertEqual(new.screen()['facts'], [])
        finding(new, SECOND, ARTICLE)
        credit(new, direct=True)
        self.assertEqual(new.screen(), dict(visit=new.id, name=NAME, revision=1, flash=1, facts=[LINE]))
        self.app.owner = 'test'
        self.app.displays['test'] = object()
        for fields in ({}, {'line': 0}, {'revision': True}, {'revision': 0}, {'revision': 1.0}):
            with self.assertRaises(ValueError):
                self.app.painted(dict(id=new.id, **fields), 'test')
        self.assertIsNone(new.painted_ms)
        self.app.painted(dict(id=new.id, revision=1), 'test')
        self.app.painted(dict(id=new.id, revision=1, line=0), 'test')
        self.assertIn('firstFactPainted', new.timings)
        self.assertIsNotNone(new.painted_ms)
        self.app.end(new)
        other = self.arrival()
        credit(other, OTHER, ARTICLE)
        self.assertFalse(other.screen()['facts'])

    def test_no_restore_without_fresh_name_and_consent_or_after_shutdown(self):
        run = self.arrival()
        credit(run)
        finding(run, LINE)
        self.app.end(run)
        new = self.arrival()
        new.consent.clear()
        credit(new)
        self.assertEqual(new.screen()['facts'], [])
        self.app.end(new)
        self.app.close()
        after = Visit(history=self.app.history)
        after.consent = dict(publicReveal=True)
        credit(after)
        self.assertEqual(after.screen()['facts'], [])
