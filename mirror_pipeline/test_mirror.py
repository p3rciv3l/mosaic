"""Acceptance tests for the queue, display, check-in, name search and station.

Synthetic images, a fake clock and a fake API client: nothing here uses the camera,
the network or a paid call.
"""

import contextlib
import http.client
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import struct
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
import zlib

import mirror_checkin as mc
from mirror_display import MAX_BODY, make_handler
from mirror_profile_search import SearchError, cost_line, draft_profile, extract_json, tidy_draft
import mirror_queue as mq
from mirror_state import Presenter
from mirror_station import Station


def make_png(seed, width=4):
    """A tiny valid PNG whose bytes depend on `seed`."""
    def chunk(tag, data):
        body = tag + data
        return struct.pack('>I', len(data)) + body + struct.pack('>I', zlib.crc32(body))
    row = b'\x00' + bytes([(seed * 37) % 256, (seed * 91) % 256, (seed * 13) % 256]) * width
    return (mq.PNG_SIG + chunk(b'IHDR', struct.pack('>IIBBBBB', width, 1, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(row)) + chunk(b'IEND', b''))


class FakeClock:
    def __init__(self):
        self.t = 1_000_000.0

    def now(self):
        return self.t

    def sleep(self, seconds):
        self.t += seconds


class Harness:
    def __init__(self, test):
        self.tmp = tempfile.TemporaryDirectory()
        test.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.ambient = self.root / 'incoming'
        self.priority = self.root / 'priority-incoming'
        self.ambient.mkdir()
        self.priority.mkdir()
        self.clock = FakeClock()
        self.starts = []
        self.order = []
        self.queue = self.new_queue()
        self.scanned = {}
        self.n = 0

    def record(self, result):
        self.order.append(result['inputId'])
        self.starts.append(self.clock.now())

    def new_queue(self):
        state = self.root / 'state'
        state.mkdir(exist_ok=True)
        return mq.Queue(state, clock=self.clock.now, sleep=self.clock.sleep, emit=self.record)

    def drop(self, lane, seed=None, data=None, name=None):
        self.n += 1
        seed = self.n if seed is None else seed
        path = lane / (name or f'img{self.n:03d}.png')
        path.write_bytes(make_png(seed) if data is None else data)
        os.utime(path, (1_000 + self.n, 1_000 + self.n))  # deterministic arrival order
        return path

    def run(self, seconds=300):
        lanes = [(True, self.priority), (False, self.ambient)]
        end = self.clock.now() + seconds
        while self.clock.now() < end:
            mq.scan_once(lanes, self.queue, self.scanned, settle=0)
            self.clock.t += 0.25


class QueueTests(unittest.TestCase):
    def test_nine_second_floor_holds_for_priority(self):
        h = Harness(self)
        for _ in range(4):
            h.drop(h.priority)
        h.run(60)
        self.assertEqual(len(h.starts), 4)
        gaps = [b - a for a, b in zip(h.starts, h.starts[1:])]
        self.assertTrue(all(g >= mq.MIN_GAP - 1e-6 for g in gaps), gaps)

    def test_ambient_slots_land_in_25_to_35(self):
        h = Harness(self)
        for _ in range(5):
            h.drop(h.ambient)
        h.run(400)
        self.assertEqual(len(h.starts), 5)
        gaps = [b - a for a, b in zip(h.starts, h.starts[1:])]
        self.assertTrue(all(25.0 - 1e-6 <= g <= 35.0 + 0.5 for g in gaps), gaps)

    def test_priority_jumps_the_ambient_backlog(self):
        h = Harness(self)
        first = h.drop(h.ambient)
        for _ in range(3):
            h.drop(h.ambient)
        h.run(1)  # first ambient starts immediately; the rest wait for 25-35s slots
        self.assertEqual(len(h.order), 1)
        urgent = h.drop(h.priority, seed=999)
        h.run(30)
        self.assertEqual(h.order[1], mq.sha256_image(urgent))
        self.assertEqual(h.order[0], mq.sha256_image(first))

    def test_exact_duplicate_does_not_search_again(self):
        h = Harness(self)
        h.drop(h.ambient, seed=7)
        h.drop(h.priority, seed=7)  # same bytes in the other lane
        h.run(120)
        self.assertEqual(len(h.order), 1)

    def test_corrupt_files_are_quarantined_and_queue_survives(self):
        h = Harness(self)
        good = make_png(1)
        h.drop(h.ambient, data=good[:-12], name='truncated.png')       # no IEND
        h.drop(h.ambient, data=b'not an image at all', name='junk.png')
        h.drop(h.ambient, data=b'', name='empty.jpg')
        h.drop(h.priority, seed=2)
        h.run(60)
        self.assertEqual(len(h.order), 1)
        quarantined = sorted(p.name for p in (h.root / 'state' / 'quarantine').glob('*.reason.json'))
        self.assertEqual(len(quarantined), 3)
        self.assertEqual(list(h.ambient.glob('*.png')) + list(h.ambient.glob('*.jpg')), [])

    def test_restart_resumes_without_repeating_work(self):
        h = Harness(self)
        for _ in range(2):
            h.drop(h.priority)
        h.run(20)
        self.assertEqual(len(h.order), 2)
        last = h.queue.state['lastStart']
        h.queue = h.new_queue()      # simulated crash + restart, same state dir
        h.scanned = {}
        h.drop(h.priority)           # one new file
        h.run(20)
        self.assertEqual(len(h.order), 3)                      # old two not repeated
        self.assertGreaterEqual(h.queue.state['lastStart'] - last, mq.MIN_GAP - 1e-6)

    def test_settling_file_is_not_quarantined(self):
        h = Harness(self)
        path = h.drop(h.priority, seed=5)
        os.utime(path, None)  # just written: mtime = now
        mq.scan_once([(True, h.priority)], h.queue, {}, settle=5.0)
        self.assertEqual(h.order, [])
        self.assertTrue(path.exists())  # not quarantined, not processed


class PresenterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / 'results').mkdir()
        self.clock = FakeClock()
        self.p = Presenter(self.root, clock=self.clock.now, dwell=2.5)
        self.a, self.b = 'a' * 64, 'b' * 64

    def beat(self):
        mq.put_json(self.root / 'status.json', {'ts': self.clock.now()}, durable=False)

    def result(self, input_id):
        mq.put_json(self.root / 'results' / f'{input_id}.json',
                    {'mock': True, 'inputId': input_id, 'matches': []}, durable=False)

    def test_dwell_then_show_then_clear(self):
        self.beat()
        self.assertEqual(self.p.snapshot()['phase'], 'idle')
        self.p.present(self.a)
        self.assertEqual(self.p.snapshot()['phase'], 'searching')
        self.result(self.a)
        self.assertEqual(self.p.snapshot()['phase'], 'ready')     # not yet 2.5s
        self.clock.t += 2.6
        self.beat()
        self.assertEqual(self.p.snapshot()['phase'], 'shown')
        self.p.leave()
        self.assertEqual(self.p.snapshot()['phase'], 'idle')

    def test_late_result_never_shows_for_the_wrong_person(self):
        self.beat()
        self.p.present(self.a)
        self.p.present(self.b)         # A walked off, B stepped up
        self.result(self.a)            # A's slow result lands now
        self.clock.t += 5
        self.beat()
        snap = self.p.snapshot()
        self.assertEqual(snap['phase'], 'searching')
        self.assertNotIn('result', snap)

    def test_new_subject_restarts_the_dwell_timer(self):
        self.beat()
        self.result(self.a)
        self.result(self.b)
        self.p.present(self.a)
        self.clock.t += 2.0
        self.p.present(self.b)
        self.clock.t += 1.0
        self.beat()
        self.assertEqual(self.p.snapshot()['phase'], 'ready')

    def test_dead_worker_falls_back_to_artwork(self):
        self.beat()
        self.clock.t += 60                  # heartbeat now stale
        self.assertEqual(self.p.snapshot()['phase'], 'fallback')

    def test_bad_input_id_rejected(self):
        for bad in (None, 'short', 'G' * 64, '../etc/passwd'):
            with self.assertRaises(ValueError):
                self.p.present(bad)

    def test_profile_shows_only_for_its_own_subject(self):
        self.beat()
        self.result(self.a)
        self.result(self.b)
        self.p.present(self.a, {'name': '  Sample   Person ', 'facts': ['One', '   ', 'Two  words']})
        self.clock.t += 3
        self.beat()
        snap = self.p.snapshot()
        self.assertEqual(snap['profile'], {'name': 'Sample Person', 'facts': ['One', 'Two words']})
        self.p.present(self.b)             # B gave no profile; A's must not leak onto B
        self.clock.t += 3
        self.beat()
        snap = self.p.snapshot()
        self.assertEqual(snap['phase'], 'shown')
        self.assertNotIn('profile', snap)

    def test_bad_profiles_rejected_and_nothing_stored(self):
        bad_profiles = ('text', {'facts': []}, {'name': ''}, {'name': 'x' * 81},
                        {'name': 'ok', 'facts': 'no'}, {'name': 'ok', 'facts': [1]},
                        {'name': 'ok', 'facts': ['y' * 301]})
        for bad in bad_profiles:
            with self.assertRaises(ValueError):
                self.p.present(self.a, bad)
        self.assertFalse((self.root / 'profiles').exists())
        self.beat()
        self.assertEqual(self.p.snapshot()['phase'], 'idle')   # failed check-in set no subject

    def test_forget_deletes_profile_and_result_and_clears(self):
        self.beat()
        self.result(self.a)
        self.p.present(self.a, {'name': 'Sample Person', 'facts': ['One']})
        self.p.forget(self.a)
        self.assertFalse((self.root / 'profiles' / f'{self.a}.json').exists())
        self.assertFalse((self.root / 'results' / f'{self.a}.json').exists())
        self.assertEqual(self.p.snapshot()['phase'], 'idle')


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / 'results').mkdir()
        hosts = set()
        self.server = ThreadingHTTPServer(('127.0.0.1', 0),
                                          make_handler(Presenter(self.root, dwell=0), hosts))
        self.port = self.server.server_address[1]
        hosts.add(f'127.0.0.1:{self.port}')
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.a = 'a' * 64
        mq.put_json(self.root / 'status.json', {'ts': time.time()}, durable=False)
        mq.put_json(self.root / 'results' / f'{self.a}.json',
                    {'mock': True, 'inputId': self.a, 'matches': []}, durable=False)

    def call(self, method, path, body=None, host=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        self.addCleanup(conn.close)
        data = None if body is None else json.dumps(body).encode()
        conn.request(method, path, body=data, headers={'Host': host} if host else {})
        resp = conn.getresponse()
        return resp.status, resp.read()

    def test_presence_with_profile_then_forget(self):
        profile = {'name': 'Sample Person', 'facts': ['Line one', 'Line two']}
        self.assertEqual(self.call('POST', '/presence', {'inputId': self.a, 'profile': profile})[0], 200)
        snap = json.loads(self.call('GET', '/state')[1])
        self.assertEqual(snap['phase'], 'shown')
        self.assertEqual(snap['profile'], profile)
        self.assertEqual(self.call('POST', '/forget', {'inputId': self.a})[0], 200)
        self.assertEqual(json.loads(self.call('GET', '/state')[1])['phase'], 'idle')
        self.assertFalse((self.root / 'profiles' / f'{self.a}.json').exists())

    def test_bad_requests_are_refused(self):
        self.assertEqual(self.call('GET', '/state', host='evil.example')[0], 403)
        self.assertEqual(self.call('POST', '/presence', {'inputId': 'nope'})[0], 400)
        self.assertEqual(self.call('POST', '/presence', {'inputId': self.a, 'profile': {'name': ''}})[0], 400)
        self.assertEqual(self.call('POST', '/presence', ['not', 'an', 'object'])[0], 400)
        self.assertEqual(self.call('POST', '/nowhere', {})[0], 404)
        self.assertEqual(self.call('GET', '/')[0], 200)

    def test_approved_profile_update_is_bound_to_current_visit(self):
        self.call('POST', '/presence', {'inputId': self.a})
        payload = {'inputId': self.a, 'profile': {'name': 'Sample', 'facts': ['Shared line']}}
        self.assertEqual(self.call('POST', '/profile', payload)[0], 400)
        payload['approved'] = True
        self.assertEqual(self.call('POST', '/profile', payload)[0], 200)
        self.assertEqual(json.loads(self.call('GET', '/state')[1])['profile']['facts'], ['Shared line'])
        self.call('POST', '/leave')
        self.assertEqual(self.call('POST', '/profile', payload)[0], 400)

    def test_overlay_script_and_invalid_frame(self):
        status, script = self.call('GET', '/overlay.js')
        self.assertEqual(status, 200)
        self.assertIn(b'getUserMedia', script)
        self.assertEqual(self.call('POST', '/track', {'invalid':'frame'})[0], 400)

    def test_oversized_body_is_rejected_not_truncated(self):
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        self.addCleanup(conn.close)
        conn.putrequest('POST', '/presence')
        conn.putheader('Content-Length', str(MAX_BODY + 1))
        conn.endheaders()
        self.assertEqual(conn.getresponse().status, 413)


class CheckinTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.photo = self.root / 'photo.png'
        self.photo.write_bytes(make_png(7))
        self.inbox = self.root / 'inbox'
        self.sent = []

    def send(self, server, path, payload=None):
        self.sent.append((path, payload))

    def test_check_in_queues_photo_and_announces_profile(self):
        input_id = mc.check_in(self.photo, {'name': ' Sample  Person', 'facts': ['One']},
                               self.inbox, 'http://display', self.send)
        self.assertEqual(input_id, mq.sha256_image(self.photo))
        self.assertEqual([p.name for p in self.inbox.iterdir()], [f'checkin-{input_id[:12]}.png'])
        profile = {'name': 'Sample Person', 'facts': ['One']}
        self.assertEqual(self.sent, [('/presence', {'inputId': input_id, 'profile': profile})])

    def test_bad_photo_or_profile_queues_and_sends_nothing(self):
        bad = self.root / 'bad.png'
        bad.write_bytes(b'not an image')
        with self.assertRaises(mc.CheckinError):
            mc.check_in(bad, None, self.inbox, 'http://display', self.send)
        with self.assertRaises(mc.CheckinError):
            mc.check_in(self.photo, {'name': ''}, self.inbox, 'http://display', self.send)
        self.assertEqual(self.sent, [])
        self.assertFalse(self.inbox.exists())

    def test_forget_removes_the_inbox_photo(self):
        input_id = mc.check_in(self.photo, None, self.inbox, 'http://display', self.send)
        mc.forget(input_id, self.inbox, 'http://display', self.send)
        self.assertEqual(list(self.inbox.iterdir()), [])
        self.assertEqual(self.sent[-1], ('/forget', {'inputId': input_id}))
        with self.assertRaises(mc.CheckinError):
            mc.forget('not-an-id', self.inbox, 'http://display', self.send)


def api_reply(stop_reason, text='', searches=0):
    content = [SimpleNamespace(type='server_tool_use')]
    if text:
        content.append(SimpleNamespace(type='text', text=text))
    usage = SimpleNamespace(input_tokens=1000, output_tokens=100,
                            server_tool_use=SimpleNamespace(web_search_requests=searches))
    return SimpleNamespace(stop_reason=stop_reason, content=content, usage=usage)


class FakeClient:
    """Stands in for anthropic.Anthropic(): replays canned replies and records each request."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []
        self.beta = SimpleNamespace(messages=self)

    @contextlib.contextmanager
    def stream(self, **request):
        self.calls.append({**request, 'messages': list(request['messages'])})
        yield SimpleNamespace(get_final_message=lambda: self.replies.pop(0))


DRAFT_JSON = json.dumps({
    'name': 'Sample Person', 'confident': True, 'note': 'Matched on the detail given.',
    'facts': [{'text': 'First   line', 'source': 'https://example.invalid/a'},
              {'text': 'Second line', 'source': 'not a url'},
              'Third as a bare string', {'text': ''}, 42],
})


class SearchTests(unittest.TestCase):
    def test_paused_turn_is_resumed_and_draft_is_tidied(self):
        client = FakeClient([api_reply('pause_turn', searches=2),
                             api_reply('end_turn', 'Notes {not json}. ' + DRAFT_JSON, searches=1)])
        draft = draft_profile('sample person', 'a detail', client=client)
        first, second = client.calls
        self.assertEqual(first['model'], 'claude-opus-5-5')
        self.assertEqual(first['tools'],
                         [{'type': 'web_search_20260318', 'name': 'web_search', 'max_uses': 6}])
        self.assertEqual((first['fallbacks'], first['betas']),
                         ('default', ['server-side-fallback-2026-07-01']))
        self.assertEqual(len(first['messages']), 1)
        self.assertIn('a detail', first['messages'][0]['content'])
        self.assertEqual(second['messages'][1]['role'], 'assistant')   # paused turn sent back
        self.assertEqual(draft['name'], 'Sample Person')
        self.assertTrue(draft['confident'])
        self.assertEqual(draft['facts'], [
            {'text': 'First line', 'source': 'https://example.invalid/a'},
            {'text': 'Second line', 'source': ''},
            {'text': 'Third as a bare string', 'source': ''},
        ])
        self.assertEqual(draft['usage'], {'model': 'claude-opus-5-5', 'input_tokens': 2000,
                                          'output_tokens': 200, 'searches': 3})
        self.assertIn('$0.04', cost_line(draft['usage']))   # $0.012 of tokens + 3 searches at 1 cent

    def test_failures_become_search_errors(self):
        cases = {
            'declined': [api_reply('refusal')],
            'cut off': [api_reply('max_tokens', '{"facts": [')],
            'no draft': [api_reply('end_turn', 'I could not find anything.')],
            'kept pausing': [api_reply('pause_turn')] * 5,
        }
        for expected, replies in cases.items():
            with self.assertRaises(SearchError) as caught:
                draft_profile('sample person', 'a detail', client=FakeClient(replies))
            self.assertIn(expected, str(caught.exception))

    def test_draft_falls_back_to_the_asked_name_and_caps_lines(self):
        draft = tidy_draft({'facts': [{'text': f'line {n}'} for n in range(40)]}, 'Asked Name')
        self.assertEqual((draft['name'], draft['confident'], len(draft['facts'])), ('Asked Name', False, 15))
        self.assertEqual(extract_json('x {"a": 1} y {"facts": []} z {"b": 2}'), {'facts': []})


class StationHarness:
    def __init__(self, answers, search=None, keep=False):
        self.answers = list(answers)
        self.said = []
        self.events = []
        self.station = Station(
            ask=self.ask, say=self.said.append, capture=self.capture, check_in=self.check_in,
            leave=lambda: self.events.append('leave'),
            forget=lambda input_id: self.events.append('forget'),
            search=search, keep=keep)

    def ask(self, prompt):
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    @contextlib.contextmanager
    def capture(self):
        self.events.append('capture')
        yield Path('frame.jpg')

    def check_in(self, photo, profile):
        self.events.append(('check_in', profile))
        return 'a' * 64


def found(name, hint):
    return {'name': 'Sample Person', 'confident': True, 'note': '',
            'facts': [{'text': text, 'source': ''} for text in ('One', 'Two', 'Three')]}


def never(name, hint):
    raise AssertionError('search must not run')


def broken(name, hint):
    raise SearchError('rate limited')


class StationTests(unittest.TestCase):
    def test_without_a_yes_nothing_is_searched_captured_or_shown(self):
        for answer in ('n', '', 'maybe'):
            h = StationHarness(['Sample Person', 'a detail', answer], search=never)
            self.assertEqual(h.station.visit(), 'cancelled')
            self.assertEqual(h.events, [])

    def test_participant_drops_lines_then_is_shown_and_cleared(self):
        h = StationHarness(['Sample Person', 'a detail', 'y', '9', 'two', '2', ''], search=found)
        self.assertEqual(h.station.visit(), 'shown')
        profile = {'name': 'Sample Person', 'facts': ['One', 'Three']}
        self.assertEqual(h.events, ['capture', ('check_in', profile), 'leave', 'forget'])

    def test_cancel_at_the_draft_shows_nothing(self):
        h = StationHarness(['Sample Person', 'a detail', 'y', 'x'], search=found)
        self.assertEqual(h.station.visit(), 'cancelled')
        self.assertEqual(h.events, [])

    def test_failed_search_falls_back_to_typed_lines(self):
        h = StationHarness(['Sample Person', 'a detail', 'y', 'Line A', 'Line B', '', ''], search=broken)
        h.station.visit()
        self.assertEqual(h.events[1], ('check_in', {'name': 'Sample Person', 'facts': ['Line A', 'Line B']}))
        self.assertTrue(any('rate limited' in line for line in h.said))

    def test_typed_lines_blank_name_and_keep(self):
        typed = StationHarness(['Sample Person', 'Line A', '', ''])
        typed.station.visit()
        self.assertEqual(typed.events[1], ('check_in', {'name': 'Sample Person', 'facts': ['Line A']}))
        blank = StationHarness(['', ''], search=never, keep=True)
        blank.station.visit()
        self.assertEqual(blank.events, ['capture', ('check_in', None), 'leave'])   # kept: no forget

    def test_interrupt_while_shown_still_clears_the_mirror(self):
        h = StationHarness(['', KeyboardInterrupt()])
        with self.assertRaises(KeyboardInterrupt):
            h.station.visit()
        self.assertEqual(h.events[-2:], ['leave', 'forget'])


if __name__ == '__main__':
    unittest.main()
