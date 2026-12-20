"""Fictional PDFs and blocked source workers exercise the actual research scheduler."""
from contextlib import ExitStack
from io import BytesIO
import json
import subprocess
import sys
import threading
import unittest
from unittest.mock import patch

from pypdf import PdfWriter
from pypdf.annotations import Link

from benchmark_research import ARTICLE, NAME, PROFILE, report
import reveal_codex as codex
from reveal_research import Research, Visit
from reveal_sources import Lead, Page, read_report, warm_reader


class ReportTests(unittest.TestCase):
    def test_gallery_and_source_first_index_do_not_cross_pair_images(self):
        photo = 'https://example.org/portrait.jpg?w=400&amp;q=75'
        other = 'https://example.net/image/45124'
        labels = (f'Image URL Source URL #1 Source URL: {PROFILE} Image URL: {photo.split("&")[0]}&am... '
                  f'#2 Source URL: {ARTICLE} Image URL: {other[:-2]}...')
        writer = PdfWriter(clone_from=BytesIO(report([PROFILE, ARTICLE], image=photo, labels=labels)))
        del writer.pages[1]['/Annots']
        for i, url in enumerate((other, ARTICLE, PROFILE, photo, ARTICLE, other)):
            writer.add_annotation(1, Link(rect=(0, i*30, 160, i*30+20), url=url))
        buf = BytesIO()
        writer.write(buf)
        self.assertEqual(read_report(buf.getvalue()), [
            Lead(PROFILE, (photo.replace('&amp;', '&'),)), Lead(ARTICLE, (other,))])

    def test_single_source_first_list_recovers_a_shortened_extensionless_image(self):
        image = 'https://example.org/image?id=123456789'
        labels = f'Source URL: {PROFILE} Image URL: {image[:-4]}...'
        pdf = report([image], image=PROFILE, labels=labels)
        self.assertEqual(read_report(pdf), [Lead(PROFILE, (image,))])
        wrong = report([image], image=ARTICLE, labels=labels)
        self.assertEqual(read_report(wrong), [Lead(ARTICLE), Lead(image)])

    def test_extensionless_credits_still_require_the_printed_labels(self):
        image = 'https://example.org/asset'
        self.assertEqual(read_report(report([PROFILE], image=image)), [Lead(PROFILE, (image,))])
        self.assertEqual(read_report(report([PROFILE], image=image, labels='Other')),
                         [Lead(image), Lead(PROFILE)])
        self.assertEqual(read_report(report([PROFILE, PROFILE])),
                         [Lead(PROFILE, ('https://example.org/portrait.jpg',))])

    def test_luna_gets_source_text_and_only_the_matched_credit_without_web_search(self):
        html = b'''<h1>Studio program</h1><p>Exhibitor Mara Vale</p>
                   <img src="/portrait.jpg" alt="Exhibitor">
                   <img src="/other.jpg" alt="Unrelated">
                   <nav>Menu text</nav><script>hidden()</script>'''
        proof = dict(name=NAME, source=PROFILE, quote=NAME, linkage='Exhibitor',
                     confidence='high', ambiguity='')
        run = Visit()
        research = Research(run, 3, 'offline')
        with (patch('reveal_sources.get_html', return_value=(PROFILE, html)) as get,
              patch('reveal_codex.discover', return_value={'identity': {'name': NAME}, 'findings': []}) as swarm,
              patch('reveal_codex.execute', return_value=dict(proof, identity=proof, findings=[])) as job):
            try:
                research.begin(read_report(report([PROFILE])))
                with run.changed:
                    self.assertTrue(run.changed.wait_for(lambda: run.phase == 'complete', timeout=2))
                    self.assertEqual(run.name, NAME)
                    self.assertEqual(swarm.call_count, 8)
                get.assert_called_once_with(PROFILE, run.cancel)
                self.assertIn(job.call_count, (1, 2))
                for call in job.call_args_list:
                    self.assertFalse(call.kwargs.get('web', False))
                    prompt = call.args[0]
                    payload = json.loads(prompt[prompt.index('{"url":'):])
                    self.assertEqual(payload['headings'], ['Studio program'])
                    self.assertEqual(payload['report_image_captions'], ['Exhibitor'])
                    self.assertIn('Exhibitor Mara Vale', payload['text'])
                    self.assertNotIn('Menu text', payload['text'])
                    self.assertNotIn('hidden()', payload['text'])
            finally:
                run.stop()


class JobTests(unittest.TestCase):
    def test_all_luna_research_jobs_request_fast_without_nested_agents(self):
        cancel = threading.Event()
        page = Page(PROFILE, NAME)
        with patch('reveal_codex.subprocess.Popen', side_effect=FileNotFoundError) as process:
            for action in (lambda: codex.read_source(page, cancel, 'gpt-6-luna', name_only=True),
                           lambda: codex.read_source(page, cancel, 'gpt-6-luna'),
                           lambda: codex.discover(NAME, [], 'projects', cancel, 'gpt-6-luna')):
                with self.assertRaises(codex.JobError):
                    action()
            self.assertEqual(process.call_count, 3)
            for call in process.call_args_list:
                command = call.args[0]
                self.assertEqual(command[command.index('--model')+1], 'gpt-6-luna')
                self.assertIn('service_tier="priority"', command)
                self.assertIn('--no-subagents', command)

    def execute_local(self, script, timeout=2):
        spawn = subprocess.Popen

        def local(cmd, **kwargs):
            target = cmd[cmd.index('--output-last-message') + 1]
            return spawn([sys.executable, '-c', script, target], **kwargs)

        with patch('reveal_codex.subprocess.Popen', side_effect=local):
            return codex.execute('fictional', codex.record(ok=codex.TEXT), threading.Event(),
                                 'offline', timeout)

    def test_failed_exit_does_not_publish_early_output(self):
        script = """import sys
with open(sys.argv[1], 'w') as stream:
    stream.write('{"ok":"yes"}')
"""
        self.assertEqual(self.execute_local(script), {'ok': 'yes'})
        with self.assertRaisesRegex(codex.JobError, 'failed'):
            self.execute_local(script + 'sys.exit(1)')

    def test_stalled_process_is_stopped(self):
        with self.assertRaisesRegex(codex.JobError, 'timed out'):
            self.execute_local('import time; time.sleep(5)', timeout=.04)


class SchedulingTests(unittest.TestCase):
    def setUp(self):
        warm_reader()
        self.visit = Visit()
        self.research = Research(self.visit, 3, 'offline')
        self.release = threading.Event()
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.fetch = stack.enter_context(patch('reveal_research.fetch_page'))
        self.model = stack.enter_context(patch('reveal_codex.read_source'))
        stack.enter_context(patch('reveal_codex.discover', return_value={
            'identity': {'name': NAME}, 'findings': []}))
        self.addCleanup(self.finish)

    def finish(self):
        self.visit.stop()
        self.release.set()
        for pool in (self.research.fetch, self.research.agents):
            pool.shutdown(wait=True)

    def test_profile_with_image_is_read_before_backlogged_articles(self):
        def fetch(lead, cancel):
            if lead.url == PROFILE:
                return Page(PROFILE, NAME, (NAME,), (NAME,))
            self.release.wait(3)
            raise ValueError('Offline')

        self.fetch.side_effect = fetch
        self.model.side_effect = ValueError('No model support')
        leads = [Lead(f'https://example.com/{i}') for i in range(6)]
        self.research.begin([*leads, Lead(PROFILE, ('https://example.org/portrait.jpg',))])
        with self.visit.changed:
            self.assertTrue(self.visit.changed.wait_for(lambda: self.visit.name == NAME, timeout=.6))

    def test_two_ready_publishers_use_name_workers_while_first_three_links_stall(self):
        def fetch(lead, cancel):
            if lead.url in (ARTICLE, PROFILE):
                return Page(lead.url, NAME)
            self.release.wait(3)
            raise ValueError('Offline')

        def read(page, cancel, model, *, name_only):
            if not name_only:
                self.release.wait(3)
                raise ValueError('Findings still busy')
            return dict(name=NAME, source=page.url, quote=NAME, linkage='Fictional credit',
                        confidence='high', ambiguity='')

        self.fetch.side_effect = fetch
        self.model.side_effect = read
        self.research.begin([Lead(f'https://example.com/{i}') for i in range(3)]
                            + [Lead(PROFILE), Lead(ARTICLE)])
        with self.visit.changed:
            self.assertTrue(self.visit.changed.wait_for(lambda: self.visit.name == NAME, timeout=.6))
            self.assertTrue(set(self.visit.anchors) <= {ARTICLE, PROFILE})

    def test_one_good_source_launches_eight_and_a_line_arrives_before_the_rest(self):
        self.research.close()
        self.research = Research(self.visit, 8, 'offline')
        page = Page(PROFILE, 'Intro ' * 900 + NAME + ' built a rain harp.')
        self.fetch.return_value = page
        proof = dict(name=NAME, source=PROFILE, quote=NAME, linkage='Individual profile',
                     confidence='high', ambiguity='')
        self.model.side_effect = lambda *a, name_only: proof if name_only else dict(identity=proof, findings=[])
        all_started = threading.Event()
        started = []
        lock = threading.Lock()

        def search(name, anchors, topic, cancel, model):
            with lock:
                started.append((name, anchors, topic))
                position = len(started)
                if position == 8:
                    all_started.set()
            if position == 1:
                all_started.wait(2)
                fact = dict(proof, text='Built a rain harp.', category='project',
                            quote=NAME + ' built a rain harp.')
                return dict(identity=proof, findings=[fact, fact])
            self.release.wait(4)
            return dict(identity=proof, findings=[])

        with patch('reveal_codex.discover', side_effect=search):
            self.research.begin([Lead(PROFILE)])
            try:
                self.assertTrue(all_started.wait(1))
                with self.visit.changed:
                    self.assertTrue(self.visit.changed.wait_for(lambda: self.visit.facts, timeout=1))
                    self.assertEqual(self.visit.screen()['facts'], ['Built a rain harp.'])
                    self.assertEqual(self.visit.phase, 'research')
                self.assertEqual(len({t for _, _, t in started}), 8)
                self.assertTrue(all(n == NAME and a[0]['quote'] == NAME for n, a, _ in started))
                self.assertEqual(self.research.peak_agents, 8)
            finally:
                self.release.set()

    def test_ambiguous_or_unquoted_identity_cannot_start_research(self):
        self.fetch.return_value = Page(PROFILE, NAME)
        proof = dict(name=NAME, source=PROFILE, quote=NAME, linkage='Profile',
                     confidence='high', ambiguity='Multiple people')
        self.model.side_effect = lambda *a, name_only: proof if name_only else dict(
            identity=dict(proof, ambiguity='', quote=NAME+' from another page'), findings=[])
        with patch('reveal_codex.discover') as swarm:
            self.research.begin([Lead(PROFILE)])
            with self.visit.changed:
                self.assertTrue(self.visit.changed.wait_for(lambda: self.visit.phase == 'complete', timeout=1))
            swarm.assert_not_called()
            self.assertFalse(self.visit.name)

    def test_a_later_name_cannot_replace_selection_or_mix_lines_or_start_another_swarm(self):
        other = 'Elio Drake'
        run = self.visit
        run.research = self.research
        with patch('reveal_codex.discover', return_value={'identity': {'name': NAME}, 'findings': []}) as jobs:
            for url, name, text in ((PROFILE, NAME, 'Built a harp.'), (ARTICLE, other, 'Built a drum.')):
                page = Page(url, name + ' ' + text)
                proof = dict(source=url, quote=name, linkage='Individual credit', task='read',
                             confidence='high', ambiguity='')
                run.identify(name, proof, page)
                run.finding(name, dict(category='project', text=text), dict(proof, quote=text), True)
            with run.changed:
                self.assertTrue(run.changed.wait_for(lambda: run.phase == 'complete', timeout=2))
            self.assertEqual(jobs.call_count, 8)
            self.assertTrue(all(call.args[0] == NAME for call in jobs.call_args_list))
            self.assertLessEqual(self.research.peak_agents, 3)
            self.assertEqual(run.screen(), dict(visit=run.id, name=NAME, facts=['Built a harp.']))
            self.assertEqual(set(run.anchors), {PROFILE})
