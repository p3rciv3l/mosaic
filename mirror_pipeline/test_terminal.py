"""Terminal progress reports stage changes without repeating participant data."""
from contextlib import redirect_stdout
from io import StringIO
from types import SimpleNamespace
import unittest

from mirror_terminal import Console


class TerminalTests(unittest.TestCase):
    def test_reconnection_resets_visit_counter_and_logs_anonymous_cache_hits_once(self):
        output = StringIO()
        console = Console()
        view = dict(visits=1, attempt=1, limit=2, status='revealed', restored=2,
                    name='Private Name', facts=['Private quote'])
        with redirect_stdout(output):
            for _ in range(2):
                console.update(dict(status='starting', remaining=10), 0)
                console.update(view, 1)
                console.update(view, 2)
                console.update({}, 3)
        text = output.getvalue()
        self.assertEqual(text.count('Tracking starts in 10 s'), 2)
        self.assertEqual(text.count('attempt 1 of 2'), 2)
        self.assertEqual(text.count('Restored 2'), 2)
        self.assertNotIn('Private', text)

    def test_counts_retries_workers_and_departure_without_private_data(self):
        output = StringIO()
        console = Console()
        state = dict(status='searching', size='720 × 1280', visits=1, attempt=1,
                     limit=2, count=100, visible=1, tracking='face', clearAfter=10,
                     timings={'searchStarted': 2.6388}, name='Private Name', facts=['Private quote'])
        with redirect_stdout(output):
            console.update(dict(code='secret-code'), 0)
            console.update(state, 1)
            console.update(state, 2)
            console.update(dict(state, status='retrying', retryReason='no_match', remaining=3), 4)
            state.update(attempt=2, status='research', workers=8, activeWorkers=8,
                         timings={'searchStarted': 1.65, 'pdfVerified': 3.23},
                         research=dict(peak=8, jobs=10, lines=0, errors=0))
            console.update(state, 9)
            state.update(status='revealed', count=400, painted=3400)
            console.update(state, 11)
            console.update(dict(state, empty=3.4, tracking='away'), 14)
            console.update(state, 15)
            console.update(dict(state, empty=9.9, tracking='away'), 26)
            console.update(dict(state, tracking=None, status='position'), 27)
        text = output.getvalue()
        for item in ('secret-code', 'Private Name', 'Private quote'):
            self.assertNotIn(item, text)
        self.assertEqual(text.count('Search started at +2.64 s'), 1)
        self.assertEqual(text.count('Search started at +1.65 s'), 1)
        self.assertIn('Next photo in 3 s', text)
        for item in ('30.0 fps', 'attempt 2 of 2', 'No usable match', '8/8 workers active',
                     '+3.40 s', '3 / 10 s', 'Visitor back', 'Previous visit cleared'):
            self.assertIn(item, text)

    def test_retry_limit_is_explicit(self):
        output = StringIO()
        with redirect_stdout(output):
            Console().update(dict(visits=1, attempt=2, limit=2, status='no_match'), 0)
        self.assertIn('Retry limit reached', output.getvalue())

    def test_source_retry_and_early_workers_are_logged_once_without_urls(self):
        output = StringIO()
        console = Console()
        state = dict(visits=1, attempt=1, limit=2, status='research',
                     workers=8, activeWorkers=2, timings=dict(firstScout=3.05),
                     sourceTitle='Private title', research=dict(peak=8, jobs=2,
                     lines=0, errors=0, sourceRetries=1, sourceIssue='timeout'))
        with redirect_stdout(output):
            console.update(state, 1)
            console.update(state, 2)
        text = output.getvalue()
        self.assertEqual(text.count('Luna source search started at +3.05 s.'), 1)
        self.assertEqual(text.count('timeout  ·  page retries 1'), 1)
        self.assertIn('Checking public sources', text)
        self.assertNotIn('Private', text)

    def test_late_status_includes_fast_stages_once_per_attempt(self):
        output = StringIO()
        console = Console()
        state = dict(visits=1, attempt=1, limit=2, status='research',
                     timings=dict(report=6.18, pdfVerified=6.1, firstDiscovery=7.2))
        with redirect_stdout(output):
            console.update(state, 1)
            console.update(state, 2)
            console.update(dict(state, visits=2), 3)
        text = output.getvalue()
        self.assertEqual(text.count('PDF verified at +6.10 s'), 2)
        self.assertEqual(text.count('Report parsed at +6.18 s'), 2)
        self.assertEqual(text.count('Parallel discovery started at +7.20 s'), 2)

    def test_station_reports_worker_and_source_failures_without_private_details(self):
        from mirror_ipad import Station, WirelessFrames
        from reveal_research import Visit
        run = Visit()
        run.research = SimpleNamespace(jobs=2, peak_agents=8, active_agents=1)
        run.tasks = {1: dict(kind='source', status='Private URL'),
                     2: dict(kind='discovery', status='Private message'),
                     3: dict(kind='discovery', status='running')}
        app = SimpleNamespace(current=run, args=SimpleNamespace(workers=8))
        station = Station('192.168.1.20', live_app=app)
        station.visit = SimpleNamespace(frames=WirelessFrames(), submissions=1, left=False,
            last_outcome='', timings={}, painted=None,
            diagnostics=lambda: dict(status='research', visits=1, attempt=1, limit=2))
        state = station.status()
        self.assertNotIn('Private', str(state))
        output = StringIO()
        console = Console()
        with redirect_stdout(output):
            console.update(state, 1)
            console.update(state, 2)
        text = output.getvalue()
        self.assertIn('1/8 workers active', text)
        self.assertIn('peak 8', text)
        self.assertIn('source errors 1', text)
        self.assertIn('worker errors 1', text)
        self.assertEqual(text.count('Check Codex login'), 1)
