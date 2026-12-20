"""Local search controls using synthetic reports and a simulated browser."""

import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from benchmark_research import ARTICLE, PROFILE, report
from mirror_agents import ULTRA
from mirror_lens import LensAgent, LENS_TOOL, astra_search, manual
from reveal_codex import JobError


class LensTests(unittest.TestCase):
    def test_choose_a_report_by_time_without_leaking_its_links_or_starting_the_camera(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            older = root / ('mirror-' + 'a'*24 + '.pdf')
            newer = root / ('mirror-' + 'b'*24 + '.pdf')
            older.write_bytes(report([PROFILE], image='https://example.org/first.jpg'))
            newer.write_bytes(report([ARTICLE], image='https://example.org/second.jpg'))
            (root / 'unrelated.pdf').write_bytes(report([PROFILE]))
            (root / ('mirror-' + 'f'*24 + '.pdf')).symlink_to(older)
            with patch('builtins.input', return_value='2'), patch('builtins.print') as output:
                lookup = Mock()
                manual([], downloads=root, lookup=lookup)
            lookup.assert_called_once_with('https://example.org/first.jpg')
            self.assertNotIn('example.org', str(output.call_args_list))
            self.assertNotIn(str(root), str(output.call_args_list))

    def test_direct_public_image_link_without_a_camera_or_report(self):
        image = 'https://example.org/public.png'
        with tempfile.TemporaryDirectory() as folder, patch('builtins.input', return_value=image):
            lookup = Mock()
            manual([], downloads=Path(folder), lookup=lookup)
            lookup.assert_called_once_with(image)

    def test_reject_private_links_and_local_photos_before_chrome(self):
        lookup = Mock()
        for value in ('file:///local.jpg', '/tmp/local.jpg', 'https://example.org/p.png?token=private',
                      'https://localhost/test.png', 'https://example.org/photo.pdf', ''):
            with self.subTest(value=value), patch('builtins.input', return_value=value), self.assertRaises(SystemExit):
                manual([], downloads=Path('missing'), lookup=lookup)
        lookup.assert_not_called()


class LensProtocolTests(unittest.TestCase):
    """Drive the real request and reply handlers without starting a Codex process."""

    def setUp(self):
        self.cancel = threading.Event()
        self.lookup = Mock(return_value=[ARTICLE, PROFILE, ARTICLE])
        with patch.object(LensAgent, '__init__', return_value=None):
            self.agent = LensAgent()
        self.agent.cwd = Path('.')
        self.agent.next_id = 0
        self.agent.tier = self.agent.chrome_scope = None
        self.agent._send = Mock()
        self.call = dict(id=42, method='item/tool/call', params=dict(
            threadId='thread', turnId='turn', tool='google_lens_search', arguments={}))

    def search(self, *events, pages=None, model='gpt-6.3-astra'):
        messages = [
            dict(id=1, result={}),
            dict(id=2, result=dict(thread=dict(id='thread', ephemeral=True))),
            dict(id=3, result=dict(turn=dict(id='turn'))),
            *events,
            dict(method='item/completed', params=dict(threadId='thread', turnId='turn',
                 item=dict(type='agentMessage', text=json.dumps(dict(pages=pages))))),
            dict(method='turn/completed', params=dict(threadId='thread', turn=dict(id='turn', status='completed'))),
        ]
        self.agent._next = Mock(side_effect=messages)
        return self.agent.search_once(self.lookup, self.cancel, model)

    def test_ultra_lens_uses_the_same_model_effort_and_tier_as_the_team(self):
        self.search(self.call, pages=[], model=ULTRA)
        calls = {c.kwargs.get('method'): c.kwargs.get('params') for c in self.agent._send.call_args_list}
        self.assertEqual(calls['thread/start']['model'], 'gpt-6.3-astra')
        self.assertEqual(calls['turn/start']['effort'], 'ultra')
        self.assertEqual(calls['turn/start']['serviceTierForTurn'], 'priority')
        self.lookup.assert_called_once()

    def test_only_observed_indices_can_be_selected(self):
        result = self.search(self.call, pages=[True, -1, 2, 1, 'https://example.com/fake', 1, 0])
        self.assertEqual(result, [PROFILE, ARTICLE])
        self.lookup.assert_called_once_with()
        calls = self.agent._send.call_args_list
        session = next(c.kwargs['params'] for c in calls if c.kwargs.get('method') == 'thread/start')
        self.assertEqual(session['dynamicTools'], [LENS_TOOL])
        self.assertTrue(session['ephemeral'])
        self.assertEqual(session['model'], 'gpt-6.3-astra')
        turn = next(c.kwargs['params'] for c in calls if c.kwargs.get('method') == 'turn/start')
        self.assertEqual(turn['serviceTierForTurn'], 'priority')
        self.assertEqual(turn['effort'], 'low')
        data = calls[-1].kwargs['result']['contentItems'][0]['text']
        self.assertEqual(json.loads(data), {'0': ARTICLE, '1': PROFILE})

    def test_cross_session_or_modified_requests_cannot_search(self):
        for changes in (dict(threadId='other'), dict(turnId='other'), dict(tool='another_tool'),
                        dict(namespace='other'), dict(arguments={'url': 'https://example.com/other'})):
            with self.subTest(changes=changes), self.assertRaises(JobError):
                self.search(dict(self.call, params={**self.call['params'], **changes}))
        self.lookup.assert_not_called()

    def test_repeated_tool_request_never_repeats_submission(self):
        with self.assertRaises(JobError):
            self.search(self.call, dict(self.call, id=43))
        self.lookup.assert_called_once_with()

    def test_cancel_before_or_during_lookup_discards_links(self):
        self.cancel.set()
        with patch('mirror_lens.LensAgent') as agent:
            self.assertEqual(astra_search(self.lookup, self.cancel), [])
            agent.assert_not_called()
        self.cancel.clear()
        self.lookup.side_effect = lambda: self.cancel.set() or [PROFILE]
        self.assertEqual(self.search(self.call, pages=[0]), [])
        self.assertFalse(any('result' in call.kwargs for call in self.agent._send.call_args_list))
