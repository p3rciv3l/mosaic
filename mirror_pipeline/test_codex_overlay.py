import json
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest

from mirror_codex_search import draft_profile
from mirror_profile_search import SearchError
from mirror_state import Presenter
from mirror_tracking import FaceTracker


class CodexTests(unittest.TestCase):
    def runner(self, raw):
        def run(command, **kwargs):
            self.assertNotIn('shell', kwargs)
            self.assertIn('--ephemeral', command)
            self.assertIn('--ignore-user-config', command)
            self.assertEqual(command[-1], '-')
            Path(command[command.index('--output-last-message') + 1]).write_text(json.dumps(raw))
            return SimpleNamespace(returncode=0)
        return run

    def test_only_confident_sourced_facts_survive(self):
        raw = {'name':'Test Person','confident':True,'note':'', 'facts':[
            {'text':'Artist','source':'https://example.org/work'},
            {'text':'Unverified','source':''}]}
        draft = draft_profile('Test Person', 'artist', runner=self.runner(raw))
        self.assertEqual(len(draft['facts']), 1)
        raw['confident'] = False
        self.assertEqual(draft_profile('Test Person', 'artist', runner=self.runner(raw))['facts'], [])

    def test_missing_context_prevents_execution(self):
        with self.assertRaises(SearchError):
            draft_profile('Test Person', '', runner=lambda *a, **kw: self.fail('ran'))

    def test_timeout_is_operator_error(self):
        def run(*args, **kwargs):
            raise subprocess.TimeoutExpired('codex', 1)
        with self.assertRaisesRegex(SearchError, 'timed out'):
            draft_profile('Test Person', 'artist', runner=run)

    def test_failure_and_malformed_output(self):
        with self.assertRaisesRegex(SearchError, 'failed'):
            draft_profile('Test Person', 'artist', runner=lambda *a, **kw: SimpleNamespace(returncode=1))
        with self.assertRaisesRegex(SearchError, 'unreadable'):
            draft_profile('Test Person', 'artist', runner=self.runner({'facts':42}))


class OverlayTests(unittest.TestCase):
    def test_late_profile_cannot_update_next_participant(self):
        with tempfile.TemporaryDirectory() as root:
            presenter = Presenter(root)
            profile = {'name':'First','facts':['Approved text']}
            presenter.present('a'*64, profile)
            presenter.present('b'*64, {'name':'Next','facts':[]})
            with self.assertRaises(ValueError):
                presenter.update_profile('a'*64, profile)
            presenter.update_profile('b'*64, {'name':'Next','facts':['Updated']})
            self.assertEqual(presenter._read('profiles','b'*64)['facts'], ['Updated'])
            presenter.leave()
            with self.assertRaises(ValueError):
                presenter.update_profile('b'*64, profile)

    def test_invalid_frame_is_rejected(self):
        with self.assertRaises(ValueError):
            FaceTracker().detect(b'not a jpeg')


if __name__ == '__main__':
    unittest.main()
