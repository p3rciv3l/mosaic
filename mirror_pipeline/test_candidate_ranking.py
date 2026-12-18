"""Fictional report pages for selecting and revising the displayed candidate."""

import unittest
from unittest.mock import Mock

from reveal_research import ShownFacts, Visit, key
from reveal_sources import Page


FIRST = 'Mara Vale'
OTHER = 'Elio Drake'
ONE = 'https://example.org/exhibitors'
TWO = 'https://example.net/program'
THREE = 'https://example.com/artists'


class CandidateTests(unittest.TestCase):
    def setUp(self):
        self.run = Visit(history=ShownFacts())
        self.workers = self.run.research = Mock()
        self.addCleanup(self.run.stop)

    def credit(self, name, url, *, portrait=False, heading=False, person=False, **fields):
        page = Page(url, name + ' showed a new work.', portraits=(name,) if portrait else (),
                    headings=(name,) if heading else (), person_names=(name,) if person else ())
        proof = dict(source=url, quote=name, linkage='Exhibitor credit',
                     confidence='high', ambiguity='', task='read')
        self.run.identify(name, {**proof, **fields}, page)

    def line(self, name, text):
        self.run.finding(name, dict(text=text, category='project'), dict(quote=text), linked=True)

    def test_one_source_reveals_immediately_and_a_tie_preserves_it(self):
        self.credit(FIRST, ONE)
        self.assertEqual(self.run.screen(), dict(visit=self.run.id, name=FIRST, facts=[]))
        self.credit(OTHER, TWO)
        self.credit(OTHER, TWO)
        self.credit(OTHER, 'https://news.example.net/more')
        self.assertEqual(self.run.name, FIRST)
        self.assertEqual(self.run.revision, 0)
        self.assertEqual(len(self.run.names[key(OTHER)]['evidence']), 2)
        self.workers.expand.assert_called_once()

    def test_new_publisher_switches_atomically_and_restarts_only_for_the_winner(self):
        self.credit(FIRST, ONE)
        self.line(FIRST, 'Built a rain harp.')
        self.run.sent(self.run.screen()['facts'])
        first_at = self.run.timings['name']
        self.credit(OTHER, TWO)
        self.line(OTHER, 'Printed a street atlas.')
        self.assertEqual(self.run.screen()['facts'], ['Built a rain harp.'])
        self.credit(OTHER, THREE)
        self.assertEqual(self.run.screen(), dict(visit=self.run.id, revision=1, name=OTHER,
                                                 facts=['Printed a street atlas.']))
        self.assertEqual(set(self.run.anchors), {TWO, THREE})
        self.assertFalse(self.run.delivered)
        self.assertFalse(self.run.previous)
        self.assertEqual(self.run.timings['name'], first_at)
        self.assertGreaterEqual(self.run.timings['nameUpdated'], first_at)
        self.credit(OTHER, THREE)
        self.assertEqual([call.args[0] for call in self.workers.expand.call_args_list], [FIRST, OTHER])
        self.assertEqual([call.args[0]['name'] for call in self.workers.follow_up.call_args_list],
                         [FIRST, OTHER])

    def test_heading_and_structured_person_credit_break_otherwise_equal_ties(self):
        self.credit(FIRST, ONE)
        self.credit(OTHER, TWO, heading=True)
        self.assertEqual(self.run.name, OTHER)
        self.credit(FIRST, THREE, person=True)
        self.assertEqual(self.run.name, FIRST)
        self.assertEqual(self.run.revision, 2)

    def test_exact_report_image_credit_beats_multiple_indirect_sources(self):
        self.credit(FIRST, ONE, heading=True)
        self.credit(FIRST, TWO)
        self.credit(OTHER, THREE, portrait=True, heading=True)
        self.assertEqual(self.run.name, OTHER)
        self.assertEqual(set(self.run.anchors), {THREE})
        self.assertEqual(self.run.screen()['facts'], [])

    def test_unverified_credits_never_displace_a_valid_candidate(self):
        self.credit(FIRST, ONE)
        for invalid in (dict(confidence='medium'), dict(ambiguity='Two exhibitors'),
                        dict(quote=OTHER + ' invented a machine.'), dict(source=THREE),
                        dict(linkage='')):
            self.credit(OTHER, TWO, portrait=True, heading=True, **invalid)
        self.assertEqual(self.run.name, FIRST)
        self.assertNotIn(key(OTHER), self.run.names)
        self.workers.expand.assert_called_once()

    def test_incomplete_evidence_is_ignored_even_when_image_is_credited(self):
        page = Page(ONE, FIRST, portraits=(FIRST,), headings=(FIRST,))
        for proof in ({}, dict(source=ONE), dict(source=ONE, quote=None), dict(quote=FIRST)):
            self.run.identify(FIRST, proof, page)
        self.assertFalse(self.run.name)
        self.workers.expand.assert_not_called()

    def test_hidden_switch_never_exposes_a_name_or_acknowledges_unseen_lines(self):
        self.credit(FIRST, ONE)
        self.run.hide_for_absence(True)
        self.credit(OTHER, TWO, portrait=True)
        self.line(OTHER, 'Printed a street atlas.')
        self.assertEqual(self.run.screen(), dict(visit=self.run.id, phase='hidden'))
        self.run.sent(['Printed a street atlas.'], 1)
        self.assertFalse(self.run.delivered)
        with self.assertRaises(ValueError):
            self.run.line_painted(0, 1)
        self.run.hide_for_absence(False)
        self.assertEqual(self.run.screen(), dict(visit=self.run.id, revision=1, name=OTHER,
                                                 facts=['Printed a street atlas.']))

    def test_rediscovery_keeps_one_line_and_one_follow_up(self):
        self.credit(FIRST, ONE)
        text = 'Printed a street atlas.'
        for i in range(10):
            proof = dict(quote=text, source=f'{ONE}/{i}')
            self.run.finding(FIRST, dict(text=text, category='project'), proof, linked=True)
        self.assertEqual(self.run.screen()['facts'], [text])
        self.assertEqual(len(self.run.facts[0]['evidence']), 3)
        self.workers.follow_up.assert_called_once()

    def test_old_acknowledgments_cannot_apply_to_another_selection_or_a_return(self):
        text = 'Printed a street atlas.'
        self.credit(FIRST, ONE)
        self.line(FIRST, text)
        self.credit(OTHER, TWO, person=True)
        self.line(OTHER, text)
        self.assertEqual(self.run.name, OTHER)
        self.run.sent([text], 0)
        with self.assertRaises(ValueError):
            self.run.line_painted(0, 0)
        self.assertFalse(self.run.delivered)
        self.run.sent([text], 1)
        self.run.line_painted(0, 1)
        self.assertTrue(self.run.delivered)
        self.assertNotIn('sentAt', self.run.facts[0])
        self.assertNotIn('paintedAt', self.run.facts[0])
        self.credit(FIRST, THREE, portrait=True)
        self.assertEqual(self.run.revision, 2)
        with self.assertRaises(ValueError):
            self.run.line_painted(0, 0)
        self.run.line_painted(0, 2)
        self.assertIn('paintedAt', self.run.facts[0])

    def test_stopped_visit_ignores_late_credits_and_findings(self):
        self.credit(FIRST, ONE)
        self.run.stop()
        self.credit(OTHER, TWO, portrait=True)
        self.line(FIRST, 'Built a harp.')
        self.assertEqual(self.run.screen(), {})
        self.assertFalse(self.run.names or self.run.facts or self.run.anchors)
        self.workers.expand.assert_called_once()
