"""Exercise the real app-server client with scripted JSON-RPC responses only."""

import json
import queue
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from mirror_desktop import AppServer, CHROME_PERMISSION, DesktopTest, JobError
from mirror_queue import sha256_image
from reveal_research import Visit


def permission(**overrides):
    fields = dict(threadId='thread', turnId='access', serverName='cua_repl',
                  mode='form', message=CHROME_PERMISSION, requestedSchema={'type':'object','properties':{}})
    fields.update(overrides)
    return dict(id=72, method='mcpServer/elicitation/request', params=fields)


def waiting():
    return [
        dict(method='item/completed', params=dict(threadId='thread', turnId='access',
             item=dict(type='mcpToolCall',server='cua_repl',tool='js',status='completed'))),
        dict(id=73, method='item/tool/call',params=dict(threadId='thread', turnId='access',
             tool='await_mirror_frame',arguments={}))
    ]


def completed(turn, answer):
    return [
        dict(method='item/completed', params=dict(threadId='thread', turnId=turn,
             item=dict(type='agentMessage', text=json.dumps(answer)))),
        dict(method='turn/completed', params=dict(threadId='thread', turn=dict(id=turn, status='completed')))
    ]


class ProtocolTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.desktop = DesktopTest(Path(folder.name), 1)
        self.addCleanup(self.desktop.close)
        proc = patch('mirror_desktop.subprocess.Popen')
        self.addCleanup(proc.stop)
        self.child = proc.start().return_value
        self.child.poll.return_value = None
        with patch('mirror_desktop.threading.Thread'):
            self.worker = self.desktop.worker = AppServer(self.desktop.root)
        self.run_visit = Visit(visit_id=self.desktop.visit_id)
        self.run_visit.photos = [self.desktop.photo]
        self.run_visit.consent = dict(selfTest=True, search=True, publicReveal=True, chrome=True)
        for msg in [
            dict(id=1,result={}), dict(id=2,result={'thread':{'ephemeral':True,'id':'thread'}}),
            dict(id=3,result={'turn':{'id':'access'}})
        ]:
            self.worker.events.put(msg)
        self.stop = threading.Event()

    def writes(self):
        return [json.loads(call.args[0]) for call in self.child.stdin.write.call_args_list]

    def test_only_labeled_input_releases_the_bound_request_then_searches_once(self):
        self.worker.events.put(permission())
        self.worker.prepare('gpt-6.3-astra', self.stop)
        self.assertEqual(self.worker.pending,72)
        before = self.writes()
        self.assertNotIn(str(self.desktop.photo),json.dumps(before))
        self.assertFalse(any(m.get('result',{}).get('action')=='accept' for m in before))
        self.assertTrue(before[2]['params']['ephemeral'])
        self.assertEqual(before[2]['params']['sandbox'],'read-only')
        self.run_visit.consent['chrome'] = False
        with self.assertRaises(JobError):
            self.desktop.search(self.run_visit)
        self.assertEqual(before,self.writes())
        answer = dict(status='no_match',filename='',tab='',stage='',note='')
        for msg in [*waiting(),*completed('access',answer)]:
            self.worker.events.put(msg)
        self.run_visit.consent['chrome'] = True
        self.assertEqual(self.desktop.search(self.run_visit),answer)
        submitted = self.writes()[len(before):]
        self.assertEqual(submitted[0],dict(id=72,result=dict(action='accept',content={})))
        self.assertEqual(submitted[1]['id'],73)
        self.assertEqual(sum(m.get('method')=='turn/start' for m in self.writes()),1)
        self.assertIn(str(self.desktop.photo),submitted[1]['result']['contentItems'][0]['text'])
        self.assertIn(str(self.desktop.report),submitted[1]['result']['contentItems'][0]['text'])
        with self.assertRaises(JobError):
            self.desktop.search(self.run_visit)
        self.assertEqual(len(self.writes()),len(before)+2)

    def prepare_picker(self):
        # These tests start after initialize, thread/start and turn/start.
        self.worker.events = queue.Queue()
        self.worker.owner_authorized = True
        self.worker.thread, self.worker.turn = 'thread', 'access'
        self.worker.frame_request = 73
        self.worker.chrome_scope = ('thread', 'access')
        self.desktop.photo.write_bytes(b'\xff\xd8\xfflocal test data\xff\xd9')
        self.run_visit.hashes = [sha256_image(self.desktop.photo)]

    def test_direct_picker_only_operates_during_authorized_wait(self):
        self.prepare_picker()
        for scope in (None, ('thread', 'other'), ('other', 'access')):
            self.worker.chrome_scope = scope
            with self.assertRaisesRegex(JobError, 'Chrome access expired'):
                self.worker._choose_frame(self.run_visit)
        self.assertEqual(self.writes(), [])
        self.worker.chrome_scope = ('thread', 'access')
        self.worker.events.put(permission())
        self.worker.events.put(dict(id=1,result=dict(content=[dict(type='text',text='opened')])))
        self.assertEqual(self.worker._choose_frame(self.run_visit),'opened')
        req = self.writes()[0]
        self.assertEqual(req['method'],'mcpServer/tool/call')
        self.assertEqual(req['params']['server'],'cua_repl')
        self.assertEqual(req['params']['tool'],'js')
        self.assertIn(str(self.desktop.photo),req['params']['arguments']['code'])
        self.assertNotIn('local test data',str(req))
        self.assertEqual(self.writes()[1],dict(id=72,result=dict(action='accept',content={})))

    def test_participant_dialog_check_is_read_only_and_fails_closed(self):
        self.prepare_picker()
        self.worker.participant = True
        for i, state in enumerate(('ready','manual'),1):
            self.worker.events.put(dict(id=i,result=dict(content=[dict(type='text',text=state)])))
            if i == 1:
                self.worker.verify_picker(self.stop)
            else:
                with self.assertRaisesRegex(JobError,'not ready'):
                    self.worker.verify_picker(self.stop)
        self.assertNotIn(str(self.desktop.photo),json.dumps(self.writes()))
        self.assertIsNotNone(self.worker.frame_request)

    def test_direct_picker_rejects_stale_or_unavailable_frames_before_sending(self):
        self.prepare_picker()
        for target, key, value in [(self.worker, 'frame_request', None), (self.worker, 'pending', 72),
                                   (self.run_visit, 'hidden', True), (self.run_visit, 'consent', {}),
                                   (self.run_visit, 'hashes', ['replaced'])]:
            with self.subTest(key=key), patch.object(target, key, value), self.assertRaises(JobError):
                self.worker._choose_frame(self.run_visit)
        self.run_visit.cancel.set()
        with self.assertRaises(JobError):
            self.worker._choose_frame(self.run_visit)
        self.run_visit.cancel.clear()
        self.desktop.photo.unlink()
        with self.assertRaises(JobError):
            self.worker._choose_frame(self.run_visit)
        self.assertEqual(self.writes(), [])

    def test_uncertain_picker_does_not_release_a_second_upload(self):
        self.prepare_picker()
        self.worker.events.put(dict(id=1, result=dict(isError=True, content=[])))
        with self.assertRaisesRegex(JobError, 'Uncertain'):
            self.desktop.search(self.run_visit)
        with self.assertRaises(JobError):
            self.desktop.search(self.run_visit)
        self.assertEqual([m.get('method') for m in self.writes()], ['mcpServer/tool/call'])

    def test_turn_end_invalidates_picker_and_permission(self):
        self.prepare_picker()
        self.worker.events.put(completed('access', {})[-1])
        with self.assertRaisesRegex(JobError, 'turn ended'):
            self.worker._choose_frame(self.run_visit)
        self.assertIsNone(self.worker.frame_request)
        self.assertIsNone(self.worker.chrome_scope)

    def test_unrelated_approvals_never_reach_switch(self):
        self.worker.thread, self.worker.turn = 'thread','access'
        for overrides in [dict(message='Allow access to another application?'),
                          dict(serverName='unknown'), dict(mode='url'), dict(threadId='another'),
                          dict(turnId='another'), dict(requestedSchema={'type':'string'})]:
            with self.subTest(overrides=overrides):
                self.worker.events.put(permission(**overrides))
                with self.assertRaises(JobError):
                    self.worker._finish(self.stop,time.monotonic()+1,preflight=True)
                self.assertIsNone(self.worker.pending)
        self.assertFalse(self.writes())

    def test_participant_launch_does_not_claim_a_self_search(self):
        self.worker.participant = True
        self.worker.events.put(permission())
        self.worker.prepare('gpt-6-luna', self.stop)
        prompt = self.writes()[-1]['params']['input'][0]['text']
        self.assertIn('one participant who opted in', prompt)
        self.assertNotIn('I am the account owner and participant', prompt)
        self.desktop.participant = True
        with self.assertRaises(JobError):
            self.desktop.search(self.run_visit)
        self.assertFalse(self.desktop.submitted)

    def test_participant_flags_cannot_substitute_for_a_claimed_launch(self):
        desktop = DesktopTest(self.desktop.report.parent, 1, participant=True, playwright=True)
        self.addCleanup(desktop.close)
        desktop.worker = Mock()
        run = Visit(visit_id=desktop.visit_id)
        self.addCleanup(run.stop)
        run.photos = [desktop.photo]
        run.consent = dict(search=True, publicReveal=True, chrome=True, selfTest=False,
                           source='participant opt-in before launch', at=desktop.launch_time)
        with self.assertRaises(JobError):
            desktop.search(run)
        desktop.arrival_deadline = time.monotonic() + 60
        run.scratch = desktop.claim()
        run.consent = dict(desktop.participant_grant)
        with self.assertRaises(JobError):
            desktop.search(run)
        desktop.worker.search.assert_not_called()
        run.consent = desktop.participant_grant
        with self.assertRaises(TypeError):
            run.consent['chrome'] = False
        desktop.search(run)
        with self.assertRaises(JobError):
            desktop.search(run)
        desktop.worker.search.assert_called_once_with(run)
        run.stop()
        self.assertFalse(run.consent)

    def test_browser_rejection_before_upload_reports_only_status(self):
        self.worker.events.put(permission())
        self.worker.prepare('gpt-6-luna', self.stop)
        for msg in completed('access', dict(status='terms', note='private page content')):
            self.worker.events.put(msg)
        with self.assertRaises(JobError) as exc:
            self.worker.finish_access(self.stop,time.monotonic()+1)
        self.assertIn('terms',str(exc.exception))
        self.assertNotIn('private',str(exc.exception))
        self.assertNotIn(str(self.desktop.photo),json.dumps(self.writes()))

    def test_priority_is_scoped_to_the_browser_turn_when_advertised(self):
        self.worker.owner_authorized = True
        self.worker.events = queue.Queue()
        models = [dict(id='gpt-6.3-astra',serviceTiers=[dict(id='priority',name='Fast')])]
        for msg in [dict(id=1,result={}),dict(id=2,result={'data':models}),
                    dict(id=3,result={'thread':{'ephemeral':True,'id':'thread'}}),
                    dict(id=4,result={'turn':{'id':'access'}}),permission()]:
            self.worker.events.put(msg)
        self.worker.prepare('gpt-6.3-astra', self.stop)
        reqs = self.writes()
        self.assertNotIn('serviceTier',reqs[-2]['params'])
        self.assertEqual(reqs[-1]['params']['serviceTierForTurn'],'priority')
        self.assertNotIn(str(self.desktop.photo),json.dumps(reqs))

    def test_existing_chrome_access_uses_direct_picker_even_without_fast_tier(self):
        self.worker.owner_authorized = True
        self.worker.events = queue.Queue()
        answer = dict(status='no_match',filename='',tab='',stage='',note='')
        for msg in [dict(id=1,result={}),dict(id=2,result={'data':[]}),
                    dict(id=3,result={'thread':{'ephemeral':True,'id':'thread'}}),
                    dict(id=4,result={'turn':{'id':'access'}}), *waiting(),
                    dict(id=5,result={'content':[dict(type='text',text='opened')]}),
                    *completed('access',answer)]:
            self.worker.events.put(msg)
        self.worker.prepare('gpt-6.3-astra', self.stop)
        self.assertIsNone(self.worker.tier)
        self.assertIsNone(self.worker.pending)
        self.desktop.photo.write_bytes(b'\xff\xd8\xfftest\xff\xd9')
        self.run_visit.hashes = [sha256_image(self.desktop.photo)]
        self.assertEqual(self.desktop.search(self.run_visit),answer)
        direct, response = self.writes()[-2:]
        self.assertEqual(direct['method'],'mcpServer/tool/call')
        self.assertEqual(response['id'],73)
        self.assertEqual(json.loads(response['result']['contentItems'][0]['text'])['picker'],'opened')
        self.assertIsNone(self.worker.chrome_scope)

    def test_owner_launch_checks_chrome_before_camera_and_consumes_one_grant(self):
        self.worker.events.put(permission())
        for msg in waiting():
            self.worker.events.put(msg)
        owner = DesktopTest(self.desktop.report.parent, 1, owner_authorized=True)
        self.addCleanup(owner.close)
        with patch('mirror_desktop.AppServer', return_value=self.worker):
            owner.prepare('gpt-6.3-astra', self.stop)
        self.assertIsNone(self.worker.pending)
        self.assertEqual(self.writes()[-1],dict(id=72,result=dict(action='accept',content={})))
        self.assertNotIn(str(owner.photo), json.dumps(self.writes()))
        self.assertGreater(owner.arrival_deadline, time.monotonic())
        self.assertLessEqual(owner.arrival_deadline, time.monotonic() + 60)
        self.addCleanup(owner.claim().cleanup)
        self.assertIsNone(owner.arrival_deadline)
        with self.assertRaises(JobError):
            owner.claim()

    def test_hands_free_preflight_failure_never_arms(self):
        self.worker.events.put(permission())
        self.worker.events.put(permission(message='Grant persistent access?'))
        owner = DesktopTest(self.desktop.report.parent, 1, owner_authorized=True)
        self.addCleanup(owner.close)
        with patch('mirror_desktop.AppServer', return_value=self.worker), self.assertRaises(JobError):
            owner.prepare('gpt-6.3-astra', self.stop)
        self.assertIsNone(owner.arrival_deadline)
        with self.assertRaises(JobError):
            owner.claim()
        self.assertFalse(owner.photo.exists())
        self.assertEqual(sum(m.get('result',{}).get('action')=='accept' for m in self.writes()),1)

    def test_same_chrome_turn_can_continue_after_waiting_for_selection(self):
        self.worker.events.put(permission())
        self.worker.prepare('gpt-6.3-astra', self.stop)
        again = dict(permission(), id=74)
        answer = dict(status='no_match',filename='',tab='',stage='',note='')
        for msg in [*waiting(), again, *completed('access',answer)]:
            self.worker.events.put(msg)
        self.assertEqual(self.desktop.search(self.run_visit),answer)
        self.assertEqual(self.writes()[-1],dict(id=74,result=dict(action='accept',content={})))
        self.assertIsNone(self.worker.chrome_scope)
        self.assertEqual(sum(m.get('method')=='turn/start' for m in self.writes()),1)

    def test_other_turn_or_app_cannot_reuse_chrome_access(self):
        self.worker.events.put(permission())
        self.worker.prepare('gpt-6.3-astra', self.stop)
        for msg in waiting():
            self.worker.events.put(msg)
        self.worker.finish_access(self.stop,time.monotonic()+1)
        for override in (dict(turnId='other'), dict(threadId='other'), dict(message='Allow another app?')):
            self.worker.events.put(dict(permission(**override),id=75))
            with self.assertRaises(JobError):
                self.worker._finish(self.stop,time.monotonic()+1)
        self.assertEqual([m['id'] for m in self.writes() if 'result' in m], [72])

    def test_replayed_permission_cannot_trigger_a_fallback_request(self):
        self.worker.events.put(permission())
        self.worker.prepare('gpt-6.3-astra', self.stop)
        self.worker.events.put(permission())
        with self.assertRaises(JobError):
            self.desktop.search(self.run_visit)
        self.assertEqual(sum(m.get('result',{}).get('action')=='accept' for m in self.writes()),1)
        self.assertNotIn(str(self.desktop.photo),json.dumps(self.writes()))

    def test_departure_interrupts_pending_turn_without_approval(self):
        self.worker.events.put(permission())
        self.worker.prepare('gpt-6.3-astra', self.stop)
        self.run_visit.stop()
        with self.assertRaises(JobError):
            self.desktop.search(self.run_visit)
        self.desktop.close()
        self.assertEqual(self.writes()[-1]['method'],'turn/interrupt')
        self.assertFalse(any(m.get('result',{}).get('action')=='accept' for m in self.writes()))
        self.assertFalse(self.desktop.root.exists())
