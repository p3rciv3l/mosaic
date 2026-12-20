#!/usr/bin/env python3
"""Run the mirror from one participant-facing page. Use --live to enable a real search."""

import argparse
from collections import deque
from functools import partial
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
import os
from pathlib import Path
import re
import secrets
import signal
import shutil
import subprocess
import sys
import tempfile
import threading
import time

from mirror_capture import DEFAULT_MODEL, FACE_MODEL
from mirror_desktop import DesktopTest
from mirror_download import download, wait_for_pdf
from mirror_live import current_capture, follow, select_burst
from mirror_lens import parallel_search
from mirror_presence import Config
from mirror_prompt import confirm
from mirror_queue import sha256_image
from mirror_uploads import open_archive, record_upload
import reveal_codex as codex
from mirror_agents import ASTRA, SLOTS, STANDARD, ULTRA
from reveal_research import Research, ShownFacts, Visit
from reveal_sources import MAX_REPORT, NoSources, Page, read_report, space, warm_reader

STATIC = Path(__file__).resolve().with_name('static')
NAME_TARGET_MS = 45_000
MAX_ATTEMPTS = 4


def background(fn, *args):
    threading.Thread(target=fn, args=args, daemon=True).start()


def open_display(url):
    """Give the installation a window of its own for single-window sharing."""
    if sys.platform == 'darwin' and Path('/Applications/Google Chrome.app').is_dir():
        result = subprocess.run(['/usr/bin/open', '-na', 'Google Chrome', '--args', '--app=' + url])
        if result.returncode == 0:
            return
    import webbrowser
    webbrowser.open_new(url)


class Installation:
    def __init__(self, args, *, archive=None, agent_settings=None):
        self.args = args
        self.archive = archive
        self.agent_settings = agent_settings
        self.upload_count = 0
        self.ready = secrets.token_hex(16)
        self.lock = threading.RLock()
        self.arrival = threading.Condition(self.lock)
        self.current = self.last_capture = None
        self.search_build = None  # Changes only the starting point for a new visitor.
        self.displays = {}
        self.owner = None
        self.camera_lock = threading.Lock()
        self.camera_stop = None
        self.camera_phase = None
        self.last_frame = None
        self.browser_lock = threading.Lock()
        self.shutdown = threading.Event()
        self.last_display = time.monotonic()
        self.finished_at = None
        self.attempt = 1
        self.fresh_start = False
        self.consumed = False
        self.last_progress = None
        self.history = ShownFacts(replay=not (args.once or args.fixed)) if args.live else None
        self.stills = deque(args.stills or ())
        self.session = None
        if args.playwright and not args.desktop:
            from mirror_playwright import SessionBrowser
            self.session = SessionBrowser(args.downloads)
        self.desktop = (DesktopTest(args.downloads, args.minutes or 10,
                                    owner_authorized=args.authorize_chrome_self_test,
                                    participant=args.participant_visit, playwright=args.playwright)
                        if args.desktop else None)

    def close(self):
        with self.lock:
            self.shutdown.set()
            self.close_camera()
            if self.current:
                self.end(self.current)
            if self.history:
                self.history.clear()
            if self.desktop:
                self.desktop.close()
            if self.session:
                self.session.close()

    def painted(self, data, display):
        """Use the server clock on both sides of the display round trip."""
        with self.lock:
            run = self.current
            if (not run or display != self.owner or display not in self.displays
                    or data.get('id') != run.id):
                raise ValueError('No current display for this visit.')
            with run.lock:
                revision = data.get('revision', 0)
                if type(revision) is not int or revision != run.revision:
                    raise ValueError('The displayed name changed.')
                if not run.name or run.hidden or run.cancel.is_set():
                    raise ValueError('No visible name.')
                if 'line' in data:
                    run.line_painted(data['line'], revision)
                    return
                if revision:
                    run.timings.setdefault('nameUpdatedPainted', round(time.monotonic() - run.started, 4))
                if run.painted_ms is not None:
                    return
                run.painted_ms = math.ceil((time.monotonic() - run.started) * 1000)
                if self.args.live and self.args.source is not None and not self.args.fixed:
                    score = 'PASS' if run.painted_ms <= NAME_TARGET_MS else 'MISS'
                    print(f'Time to name {run.painted_ms} ms  {score}  target {NAME_TARGET_MS} ms', flush=True)
                elif self.args.source is not None:
                    print(f'Rehearsal time to name {run.painted_ms} ms', flush=True)

    def idle(self):
        if self.consumed:
            return {'phase': 'finished'}
        if self.camera_phase == 'camera_error':
            return {'phase': 'camera_error', 'arm': self.ready, 'mode': self.args.mode}
        if self.camera_phase:
            return {'phase': self.camera_phase}
        if self.args.source is not None:
            if self.desktop:
                return {'arm': self.ready, 'mode': self.args.mode,
                        'chrome': not self.desktop.owner_authorized,
                        'handsFree': self.desktop.owner_authorized}
            return {'arm': self.ready, 'mode': self.args.mode, 'chrome': bool(self.session)}
        return {'ready': self.ready, 'mode': self.args.mode, 'chrome': bool(self.session)}

    def activate(self, run, display):
        with self.arrival:
            self.current = run
            self.owner = display
            self.arrival.notify_all()

    def watch(self):
        while not self.shutdown.wait(.2):
            with self.lock:
                now = time.monotonic()
                if (self.desktop and now >= self.desktop.expires
                        and not (self.current and self.current.name and self.args.minutes is None)):
                    print('Desktop test expired.', flush=True)
                    self.close()
                    return
                if (self.desktop and self.desktop.arrival_deadline is not None
                        and now >= self.desktop.arrival_deadline):
                    print('No selection within 60 seconds. Self-test disarmed.', flush=True)
                    self.close()
                    return
                if self.args.once:
                    if self.current:
                        with self.current.lock:
                            view = self.current.screen()
                            progress = (self.current.phase, bool(view.get('name')), len(view.get('facts', [])))
                    else:
                        progress = (self.camera_phase or 'waiting', False, 0)
                    if progress != self.last_progress:
                        print(f'Self-test {progress[0]}  name ready={progress[1]}  lines={progress[2]}', flush=True)
                        self.last_progress = progress
                wireless_timeout = getattr(self.args.source, 'disconnect_timeout', None)
                display_stale = now - self.last_display >= (wireless_timeout or 5)
                if self.camera_stop:
                    limit = wireless_timeout or {'preparing': 160, 'opening': 20}.get(self.camera_phase, 3)
                    if display_stale or now - self.last_frame > limit:
                        self.close_camera('camera_error' if now - self.last_frame > limit else None)
                        continue
                run = self.current
                if not run:
                    continue
                if (self.args.once and not self.args.fixed and run.painted_ms is None
                        and not run.deadline_reported and (now - run.started) * 1000 > NAME_TARGET_MS):
                    run.deadline_reported = True
                    print(f'No display acknowledgment after {NAME_TARGET_MS} ms. Current stage {run.phase}.',
                          flush=True)
                external = self.args.presence_file
                stale = (external and current_capture(external) != run.capture_id)
                if (stale or (self.args.minutes is not None and run.elapsed() >= self.args.minutes * 60)
                        or display_stale):
                    self.end(run)
                    continue
                if run.phase in ('complete', 'no_match', 'blocked'):
                    if self.finished_at is None:
                        self.finished_at = now
                        print(f'Visit {run.phase}. Timings in seconds except steadyMs {run.timings}', flush=True)
                    delay = 14 if run.name else 5
                    if now - self.finished_at >= delay and (not run.name or not self.args.tracking):
                        self.end(run)

    def end(self, run):
        with self.lock:
            if self.current is run:
                self.current = None
                if self.camera_stop:
                    self.camera_phase = 'wait_clear'
                else:
                    self.owner = None
                self.ready = secrets.token_hex(16)
                self.finished_at = None
                if self.args.once and run.consent and run.painted_ms is None:
                    print(f'Time to name MISS  no display acknowledgment  target {NAME_TARGET_MS} ms',
                          flush=True)
                with run.lock:
                    if self.history and run.history is self.history:
                        self.history.save(run)
                    run.stop()
                    if getattr(self.args, 'retry', None) is not None:
                        self.args.retry.clear()
                if self.args.once and self.consumed:
                    self.close_camera('finished')

    def arm(self, data, display):
        """Start local presence detection. This endpoint never consents to a search."""
        with self.lock:
            if (self.shutdown.is_set() or self.args.source is None or self.owner or self.consumed
                    or display not in self.displays
                    or data.get('arm') != self.ready or data.get('mode') != self.args.mode):
                raise ValueError('Camera unavailable.')
            self.owner = display
            self.camera_stop = threading.Event()
            self.camera_phase = ('preparing' if self.desktop and self.desktop.owner_authorized
                                 and self.desktop.worker is None else 'opening')
            self.last_frame = self.last_display = time.monotonic()
            background(self.camera, self.camera_stop)

    def close_camera(self, phase=None):
        with self.lock:
            if self.camera_stop:
                self.camera_stop.set()
                self.camera_stop = None
                if self.current:
                    self.end(self.current)
                self.camera_phase = phase
                self.owner = None
                self.ready = secrets.token_hex(16)
                if self.desktop:
                    self.desktop.close()
                    self.shutdown.set()

    def camera(self, stop):
        def update(phase, images=None, steady_ms=None, steady_at=None):
            with self.lock:
                if stop.is_set():
                    return
                self.last_frame = time.monotonic()
                run = self.current
                if (self.args.participant_visit and phase == 'multiple' and run is None
                        and not self.consumed):
                    # follow() has discarded the ambiguous burst and reset its
                    # steady window. Keep the original arming deadline.
                    self.camera_phase = 'wait_solo'
                    return
                if (self.desktop and self.desktop.owner_authorized
                        and phase in ('multiple', 'interrupted')):
                    print('Ambiguous camera view. Visit stopped.', flush=True)
                    self.close_camera('finished')
                    return
                if phase == 'uncertain':
                    if run:
                        with run.lock:
                            run.frames = ()
                            run.hint = ''
                    return
                if phase in ('departed', 'cleared', 'interrupted'):
                    if run:
                        self.end(run)
                    self.camera_phase = 'wait_clear' if phase == 'interrupted' else 'position'
                    if self.consumed:
                        self.close_camera()
                elif phase == 'absent':
                    # Do not authorize an absent participant's frame. An established
                    # reveal remains visible until follow() reports a full clear.
                    if run and (run.phase in ('selected', 'locked', 'intake') or
                                (self.args.playwright and run.phase == 'browser'
                                 and 'fileSelected' not in run.timings)):
                        run.hide_for_absence(True)
                elif phase in ('hidden', 'present'):
                    if run:
                        run.hide_for_absence(phase == 'hidden')
                elif phase in ('selected', 'retake'):
                    if getattr(self.args, 'retry', None) and self.args.retry.reset.is_set():
                        return
                    prior, hint = (), ''
                    build = self.search_build
                    mode = STANDARD
                    if phase == 'retake':
                        if (not run or run.phase != 'retrying' or self.attempt >= MAX_ATTEMPTS
                                or not self.args.retry.ready(self.last_frame)):
                            return
                        prior, hint = run.frames, run.hint
                        build = run.search_build
                        mode = run.agent_mode
                        self.fresh_start = run.history is None
                        self.end(run)
                        self.attempt += 1
                        run = None
                    elif not run:
                        self.attempt = 1
                        if self.agent_settings:
                            mode = self.agent_settings.read()
                    if run or self.consumed or self.shutdown.is_set():
                        return
                    if self.desktop and self.desktop.owner_authorized and (
                            self.owner not in self.displays or self.last_frame - self.last_display > 2
                            or steady_at is None or steady_ms is None
                            or self.last_frame - (steady_at + steady_ms / 1000) > .6):
                        self.close_camera('finished')
                        return
                    new_visit = build.Visit if build else Visit
                    run = new_visit(demo=not self.args.live, history=None if self.fresh_start else self.history,
                                    steady_at=steady_at, visit_id=self.desktop.visit_id if self.desktop else None)
                    run.search_build = build
                    run.agent_mode = mode
                    self.fresh_start = False
                    if self.session and getattr(self.args, 'foreground', False):
                        run.frames = tuple(images) + prior
                        run.hint = hint
                    if self.desktop:
                        run.scratch = self.desktop.claim()
                    self.activate(run, self.owner)
                    self.consumed = self.args.fixed or self.args.desktop
                    self.camera_phase = 'occupied'
                    run.timings['steadyMs'] = steady_ms
                    run.timings['selected'] = run.elapsed()
                    if self.desktop and self.desktop.owner_authorized:
                        print(f'Fresh camera frame selected at {run.elapsed()} s.', flush=True)
                        run.selected = images
                        self.start_selection(run, self.desktop.launch_time)
                    elif self.args.mode == 'camera-demo':
                        background(rehearse, run)
                    else:
                        run.selected = images
                        run.status('selected' if self.args.live else 'locked')
                else:
                    self.camera_phase = phase

        # The native chooser needs focus after the display opens. Playwright
        # normally prepared its window before the display was launched.
        if self.desktop and self.desktop.owner_authorized and self.desktop.worker is None:
            try:
                self.desktop.prepare(self.args.browser_model, stop)
            except Exception as exc:
                if not stop.is_set():
                    reason = str(exc) if isinstance(exc, codex.JobError) else type(exc).__name__
                    print(f'Browser preparation stopped ({reason}). Camera stayed off.', flush=True)
                    self.close_camera('finished')
                return
            with self.lock:
                if stop.is_set() or self.owner not in self.displays:
                    self.close_camera('finished')
                    return
                self.camera_phase = 'opening'
                self.last_frame = time.monotonic()
        try:
            with self.camera_lock:
                if not stop.is_set():
                    follow(self.args, stop, update)
            phase = 'finished'
        except Exception as exc:
            if stop.is_set():
                return
            print(f'Camera stopped ({type(exc).__name__}). Check the device and camera access.', flush=True)
            phase = 'camera_error'
        with self.lock:
            if self.camera_stop is stop:
                self.close_camera(phase)

    def start_selection(self, run, launch_time=None, *, prearranged=False):
        """Consume the owner's single launch decision or a participant's switch press."""
        with run.lock:
            if self.args.once:
                self.consumed = True
            if self.args.participant_visit:
                if self.desktop.participant_grant is None:
                    raise ValueError('Participant visit has not been claimed.')
                run.consent = self.desktop.participant_grant
            else:
                run.consent = dict(search=True, publicReveal=True, selfTest=self.args.once and not prearranged,
                                   googleLens=prearranged and self.args.live and bool(self.session),
                                   cumulative=prearranged and self.args.live and bool(self.session),
                                   chrome=bool(self.desktop or self.session), at=launch_time or time.time(),
                                   source=('verbal consent' if prearranged else
                                           'self-test launch' if launch_time is not None else 'switch'))
            if launch_time is None:
                run.timings['approved'] = run.elapsed()
            run.status('intake')
            background(self.begin, run)

    def start(self, data, *, display, prearranged=False):
        with self.lock:
            if self.desktop and self.desktop.owner_authorized:
                raise ValueError('This one-time test is camera-triggered.')
            if (self.shutdown.is_set() or display not in self.displays
                    or (self.desktop and time.monotonic() >= self.desktop.expires)):
                raise ValueError('Reconnect the mirror and try again.')
            if self.session and data.get('chrome') is not True:
                raise ValueError('Chrome control was not authorized for this visit.')
            if self.args.source is not None:
                run = self.current
                if (not self.args.live or not run or self.owner != display or run.hidden
                        or (self.desktop and data.get('chrome') is not True)
                        or data.get('id') != run.id or data.get('agreed') is not True
                        or run.phase != 'selected' or not run.selected or time.monotonic() - self.last_frame > .6):
                    raise ValueError('No current selection.')
                self.start_selection(run, prearranged=prearranged)
                return run.id
            if (self.current or self.consumed or data.get('ready') != self.ready or data.get('mode') != self.args.mode
                    or data.get('agreed') is not True):
                raise ValueError('The mirror has already moved on.')
            capture = None
            if self.args.presence_file:
                capture = current_capture(self.args.presence_file)
                if not capture or capture == self.last_capture:
                    raise ValueError('Wait for a new, steady visit.')
                self.last_capture = capture
            run = Visit(capture_id=capture, demo=not self.args.live, history=self.history)
            if self.args.live:
                run.consent = dict(search=not self.args.report, publicReveal=True,
                                   chrome=bool(self.session), at=time.time())
            self.activate(run, display)
            still = self.stills.popleft() if self.stills else None
            self.consumed = self.args.fixed or bool(still and not self.stills)
            self.last_display = time.monotonic()
            background(self.begin, run, still)
            return run.id

    def begin(self, run, still=None):
        try:
            if self.args.report:
                with self.args.report.open('rb') as stream:
                    self.report(run, stream.read(MAX_REPORT + 1))
            elif still or self.args.photo:
                self.handoff(run, [still] if still else self.args.photo)
            elif self.args.presence_file:
                path = self.args.presence_file.parent / run.capture_id / 'manifest.json'
                self.handoff(run, select_burst(path, self.args.upload_count))
            elif self.args.source is not None:
                with run.lock:
                    if run.cancel.is_set() or not run.consent.get('search'):
                        return
                    if self.desktop and self.desktop.owner_authorized and run.hidden:
                        raise ValueError('No current self-test participant.')
                    if self.args.assisted or self.desktop:
                        report = self.args.downloads / f'mirror-{run.id}.pdf'
                        if report.exists() or report.is_symlink():
                            raise ValueError('Expected a new report.')
                        run.report_after_ns = time.time_ns()
                    if not run.scratch:
                        run.scratch = tempfile.TemporaryDirectory(prefix='mirror-visit-')
                    photos = []
                    for i, image in enumerate(run.frames or run.selected):
                        path = (self.desktop.photo if self.desktop else
                                Path(run.scratch.name) / f'frame-{i + 1:02d}.jpg')
                        staging = path.with_suffix('.part')
                        with staging.open('xb') as stream:
                            os.fchmod(stream.fileno(), 0o600)
                            stream.write(image)
                        staging.replace(path)
                        photos.append(path)
                    run.selected.clear()
                    self.handoff(run, photos)
            else:
                rehearse(run)
        except Exception as exc:
            self.fail(run, exc)

    def finish_attempt(self, run, outcome):
        """A confirmed miss permits a fresh capture of the tracked visitor only."""
        if not getattr(self.args, 'foreground', False) or not self.args.live:
            run.status(outcome)
            return
        with run.lock:
            submitted = 'searchStarted' in run.timings
            if run.cancel.is_set() or run.name or run.phase in ('retrying', 'exhausted'):
                return
            expected = ('no_match',) if submitted else ('poor_quality', 'picker_timeout', 'start_timeout')
            researched = (outcome == 'unresolved' and run.pdf_hash and 'researchComplete' in run.timings)
            if not researched and ('reportRequested' in run.timings or outcome not in expected):
                run.status('blocked')
                return
            if run is not self.current or self.shutdown.is_set():
                return
            if run.scratch:
                run.scratch.cleanup()
                run.scratch = None
            run.photos.clear()
            run.hashes.clear()
            if self.attempt >= MAX_ATTEMPTS:
                run.frames = ()
                run.hint = ''
                run.status('exhausted', outcome)
                print(f'All {MAX_ATTEMPTS} tries ended without verified information.', flush=True)
                return
            now = time.monotonic()
            run.timings['retryQueued'] = now - run.started
            self.args.retry.schedule(now)
            run.status('retrying', outcome)
            print(f'Try {self.attempt} ended ({outcome}). Waiting before the next photo.', flush=True)

    def fail(self, run, exc):
        if not run.cancel.is_set():
            self.stop_pending_report(run)
            reason = str(exc) if (self.desktop or self.session) and isinstance(exc, codex.JobError) else type(exc).__name__
            print(f'Visit stopped at {run.phase} ({reason}).', flush=True)
            if run.phase == 'browser' and getattr(self.args, 'foreground', False):
                if 'pickerTimedOut' in run.timings:
                    return self.finish_attempt(run, 'picker_timeout')
                if 'startTimedOut' in run.timings:
                    return self.finish_attempt(run, 'start_timeout')
            run.status('blocked')

    @staticmethod
    def stop_pending_report(run):
        with run.lock:
            if run.report_pending:
                run.report_pending = False
                if run.research:
                    run.research.close()

    def handoff(self, run, photos):
        """Start at most one job for the burst and keep checking presence."""
        with run.lock:
            if run.cancel.is_set() or run.photos:
                return
            run.hashes = [sha256_image(p) for p in photos]
            if self.session:
                run.report_after_ns = time.time_ns()
                if not run.scratch:
                    # Download staging always lives alongside the private frame,
                    # never beside an operator's original or recorder manifest.
                    run.scratch = tempfile.TemporaryDirectory(prefix='mirror-visit-')
                    source, = photos
                    copy = Path(run.scratch.name) / ('frame-01' + source.suffix.lower())
                    shutil.copyfile(source, copy)
                    if sha256_image(copy) != run.hashes[0]:
                        raise ValueError('Source changed during handoff.')
                    photos = [copy]
            run.photos = [p.resolve() for p in photos]
            # Wireless visits already have a callback with dashboard visit numbers.
            if (self.archive is not None and self.args.playwright and not run.demo
                    and not getattr(run, 'on_upload', None)):
                self.upload_count += 1
                run.on_upload = partial(record_upload, self.upload_count, self.attempt, archive=self.archive)
            if run.demo:
                background(rehearse, run)
            else:
                run.status('browser')
                if self.session and getattr(self.args, 'foreground', False):
                    run.on_sources = partial(self.early_sources, run)
                run.timings['photoReady'] = round(time.monotonic() - run.started, 4)
                background(self.chrome, run)

    def watch_download(self, run, done, existing):
        """The only filename we can attribute before Chrome returns is the per-visit one."""
        name = f'mirror-{run.id}.pdf'
        path = self.args.downloads / name
        if name in existing:
            return
        try:
            pdf = wait_for_pdf(path, run.cancel, done=done, after_ns=run.report_after_ns)
        except OSError:
            if self.args.assisted:
                raise
            return  # The CLI can still confirm the download itself.
        with run.lock:
            if not pdf or done.is_set() or run.cancel.is_set() or run.phase != 'browser':
                return
            run.timings['pdfReady'] = run.elapsed()
            run.status('reading')
        self.report(run, pdf)

    def chrome(self, run):
        with self.browser_lock:
            if run.cancel.is_set():
                return
            previous = approval = None
            done = threading.Event()
            try:
                if self.args.assisted:
                    print('Self-test input', *(str(p) for p in run.photos), flush=True)
                    print('Expected report', self.args.downloads / f'mirror-{run.id}.pdf', flush=True)
                    self.watch_download(run, done, set())
                    if run.phase == 'browser' and not run.cancel.is_set():
                        run.status('blocked')
                    return
                driver = self.desktop or self.session
                existing = (set() if driver else
                            {p.name for p in self.args.downloads.iterdir() if p.suffix.lower() == '.pdf'})
                # Playwright verifies its own report and rejects stale or duplicate reports.
                # A directory notification must not race that confirmation.
                if not self.args.playwright:
                    background(self.watch_download, run, done, existing)
                while not run.cancel.is_set():
                    run.status('browser')
                    step = (driver.search(run) if driver else
                            codex.browser(run, previous, approval, run.cancel, self.args.browser_model))
                    with run.lock:
                        if run.phase != 'browser' or run.cancel.is_set():
                            return
                        status = step['status']
                        if status == 'downloaded':
                            done.set()
                        elif status == 'no_match' or (status == 'poor_quality' and getattr(self.args, 'foreground', False)):
                            self.stop_pending_report(run)
                            self.finish_attempt(run, status)
                            return
                        elif driver:
                            self.stop_pending_report(run)
                            print(f'Browser search stopped ({status}). No second search submitted.', flush=True)
                            run.status('blocked')
                            return
                        else:
                            if self.args.once:
                                print(f'Browser paused ({status}) at {space(step["stage"])[:80]}', flush=True)
                            run.status('verification')
                    if status == 'downloaded':
                        pdf = download(self.args.downloads, step['filename'], existing, run.cancel,
                                       after_ns=run.report_after_ns)
                        run.timings['pdfReady'] = round(time.monotonic() - run.started, 4)
                        if self.args.playwright:
                            print(f"Time to PDF {run.timings['pdfReady']:.3f} s", flush=True)
                        self.report(run, pdf)
                        return
                    if not confirm(step, run.cancel):
                        run.status('blocked')
                        return
                    with run.lock:
                        if run.cancel.is_set():
                            return
                        previous, approval = step, None
                        if status in ('captcha', 'terms'):
                            approval = dict(action=status, description=space(step['note'])[:500], at=time.time())
                            run.approvals.append(approval)
            except Exception as exc:
                with run.lock:
                    if run.phase in ('browser', 'verification'):
                        self.fail(run, exc)
            finally:
                done.set()
                if self.desktop and self.desktop.worker:
                    self.desktop.worker.close()

    def research_for(self, run):
        if run.research:
            return run.research
        build = getattr(run, 'search_build', None)
        wireless = self.args.live and getattr(self.args, 'foreground', False)
        model, workers = self.args.model, self.args.workers
        reviewer = self.args.browser_model if wireless else None
        if wireless and run.agent_mode == ASTRA:
            model = reviewer = ULTRA
            workers = SLOTS[ASTRA]
        search = None
        if wireless and self.session and not self.session.lens_paused:
            search = partial(build.parallel_search if build else parallel_search, self.session, reviewer)
        research = build.Research if build else Research
        return research(run, workers, model, continuous=self.args.live,
                        review_model=reviewer, image_search=search,
                        on_unresolved=self.finish_attempt if wireless else None)

    def early_sources(self, run, leads):
        with run.lock:
            if (run is not self.current or run.cancel.is_set() or run.hidden or run.phase != 'browser'
                    or 'searchStarted' not in run.timings or not leads
                    or run.consent.get('publicReveal') is not True):
                return
            self.research_for(run).begin(leads, early=True)

    def report(self, run, pdf):
        run.status('reading', 'Reading report links.')
        run.timings['reportParseStarted'] = round(time.monotonic() - run.started, 4)
        wireless = self.args.live and getattr(self.args, 'foreground', False)
        try:
            build = getattr(run, 'search_build', None)
            leads = (build.read_report if build else read_report)(pdf)
        except NoSources as exc:
            if not wireless:
                self.fail(run, exc)
                return
            leads = []
        except Exception as exc:
            self.fail(run, exc)
            return
        with run.lock:
            if run.cancel.is_set():
                return
            run.pdf_hash = hashlib.sha256(pdf).hexdigest()
            run.timings['report'] = round(time.monotonic() - run.started, 4)
            run.note = f'{len(leads)} distinct source pages.'
            if run.scratch:
                run.scratch.cleanup()
                run.scratch = None
            self.research_for(run).begin(leads)


def rehearse(run):
    """Local timing demo. No files, camera, browser automation, or paid calls."""
    run.status('research', 'Fictional rehearsal')
    name = 'Mara Vale'
    url = 'https://example.org/rehearsal'
    lines = ['Built a harp that plays when it rains.',
             'Recorded the sound of 47 bridges at dawn.',
             'Turned a decommissioned bus into a printing press.',
             'Printed an atlas of streets that no longer exist.',
             'Held a concert inside an empty water tower.']
    page = Page(url, ' '.join([name, *lines]), (name,), (name,))
    proof = dict(source=url, quote=name, linkage='Fictional rehearsal.', confidence='high',
                 ambiguity='', task='demo')
    run.identify(name, proof, page)
    for line in lines:
        if run.cancel.is_set():
            return
        run.finding(name, dict(text=line, category='project'), dict(proof, quote=line), True)
    run.status('complete', 'Fictional rehearsal')


def handler(app, hosts):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def send(self, body, code=200, mime='application/json'):
            if not isinstance(body, bytes):
                body = json.dumps(body).encode()
            self.send_response(code)
            self.send_header('Content-Type', mime + '; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.send_header('X-Frame-Options', 'DENY')
            self.send_header('Content-Security-Policy', "default-src 'self'; style-src 'unsafe-inline'; "
                             "script-src 'self' 'unsafe-inline'; base-uri 'none'; form-action 'none'")
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def local(self):
            host = self.headers.get('Host')
            return host in hosts and self.headers.get('Origin', 'http://' + host) == 'http://' + host

        def events(self, display):
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            last, heartbeat = None, 0
            if display:
                with app.lock:
                    app.displays[display] = self
            try:
                while not app.shutdown.is_set():
                    with app.lock:
                        if display and app.displays.get(display) is not self:
                            return
                        run = app.current
                        if app.owner and app.owner != display:
                            view, version = {'phase': 'busy'}, run.version if run else 0
                        elif run:
                            with run.lock:
                                view, version = run.screen(), run.version
                        else:
                            view, version = app.idle(), 0
                    if view != last or time.monotonic() >= heartbeat:
                        self.wfile.write(('data: ' + json.dumps(view) + '\n\n').encode())
                        self.wfile.flush()
                        if run and view.get('facts') and view != last:
                            run.sent(view['facts'], view.get('revision', 0))
                        now = time.monotonic()
                        with app.lock:
                            if display and app.owner == display:
                                app.last_display = now
                        last, heartbeat = view, now + 1
                    if run:
                        with run.changed:
                            run.changed.wait_for(lambda: run.version != version, timeout=1)
                    else:
                        with app.arrival:
                            # Wake immediately on a fresh visit, even when the
                            # page was idle between stills. Poll only diagnostics.
                            app.arrival.wait_for(
                                lambda: app.current is not None or app.shutdown.is_set(),
                                timeout=.02 if app.camera_stop else .1)
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                with app.lock:
                    if display and app.displays.get(display) is self:
                        del app.displays[display]

        def do_GET(self):
            if not self.local():
                return self.send({}, 403)
            if self.path == '/':
                return self.send((STATIC / 'reveal.html').read_bytes(), mime='text/html')
            stream = re.fullmatch(r'/events(?:\?display=([0-9a-f]{32}))?', self.path)
            if stream:
                return self.events(stream[1])
            self.send({}, 404)

        def do_POST(self):
            if not self.local() or self.headers.get('Content-Type') != 'application/json':
                return self.send({}, 403)
            if self.path not in ('/camera', '/start', '/painted', '/leave'):
                return self.send({}, 404)
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= 512:
                    raise ValueError('Invalid request size.')
                data = json.loads(self.rfile.read(length))
                if not isinstance(data, dict):
                    raise ValueError('Invalid request.')
                display = data.get('display')
                if not isinstance(display, str) or not display:
                    raise ValueError('Reload the mirror to reconnect.')
                if self.path == '/camera':
                    app.arm(data, display)
                    return self.send({'ok': True})
                if self.path == '/start':
                    return self.send({'visit': app.start(data, display=display)})
                if self.path == '/painted':
                    app.painted(data, display)
                    return self.send({'ok': True})
                with app.lock:
                    run = app.current
                    if not run or app.owner != display or data.get('id') != run.id:
                        raise ValueError('Visit already ended.')
                    app.end(run)
                self.send({'ok': True})
            except (ValueError, TypeError) as exc:
                self.send({'error': str(exc)}, 400)
    return Handler


def settings(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=8878)
    parser.add_argument('--open', action='store_true', help='Open the mirror in a new browser window')
    parser.add_argument('--workers', type=int, choices=range(3, SLOTS[STANDARD]+1), default=SLOTS[STANDARD],
                        help='Maximum simultaneous Luna jobs across extraction and discovery')
    parser.add_argument('--model', default='gpt-6-luna')
    parser.add_argument('--browser-model', default='gpt-6.3-astra')
    parser.add_argument('--playwright', action='store_true',
                        help='Use visible Chrome via port 9222, or the dedicated profile with --desktop')
    parser.add_argument('--minutes', type=int, help='Optional maximum minutes per visit')
    parser.add_argument('--downloads', type=Path, default=Path.home() / 'Downloads')
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--live', action='store_true', help='Enable PimEyes and real public research')
    parser.add_argument('--once', action='store_true', help='End camera capture after a single live self-test')
    handoff = parser.add_mutually_exclusive_group()
    handoff.add_argument('--assisted', action='store_true',
                         help='Use the current browser session to supply the one-off test report')
    handoff.add_argument('--desktop', action='store_true',
                         help='Prepare a desktop browser for one live camera visit')
    authorization = parser.add_mutually_exclusive_group()
    authorization.add_argument('--authorize-chrome-self-test', action='store_true',
                        help='Authorize Chrome once, send my first steady camera photo to PimEyes '
                             'and reveal my public results automatically on this private test')
    authorization.add_argument('--participant-visit', action='store_true',
                        help='Authorize one pre-arranged visit after the participant opted in to '
                             'the camera, PimEyes search, 24-hour local photo review and public display')
    modes.add_argument('--select-only', action='store_true', help='Automatic local camera selection only')
    inputs = parser.add_mutually_exclusive_group()
    inputs.add_argument('--source', '--camera-device', help='Camera index, video file or stream URL')
    inputs.add_argument('--presence-file', type=Path, help='Use a separate running recorder and its saved burst')
    inputs.add_argument('--photo', type=Path, nargs='+', help='One to five provided photographs')
    inputs.add_argument('--stills', type=Path, nargs='+',
                        help='Ordered stills, one approved Playwright visit per file, no camera')
    inputs.add_argument('--report', type=Path, help='Start with the downloaded PDF')
    parser.add_argument('--detector', type=Path, default=DEFAULT_MODEL)
    parser.add_argument('--fps', type=float, default=30)
    parser.add_argument('--dwell', type=float, default=.24)
    parser.add_argument('--leave', type=float, default=2.5)
    parser.add_argument('--clear-after', type=float, default=10.,
                        help='Seconds continuously absent before clearing an integrated reveal')
    parser.add_argument('--shots', type=int, default=5)
    parser.add_argument('--interval', type=float, default=.03)
    parser.add_argument('--upload-count', type=int, default=1, help='Best distinct frames to include in one search')
    parser.add_argument('--roi', nargs=4, type=float, default=(.1,.05,.9,.95))
    args = parser.parse_args(argv)
    if args.authorize_chrome_self_test and not args.desktop:
        parser.error('--authorize-chrome-self-test requires --live --once --desktop')
    if args.participant_visit and not args.desktop:
        parser.error('--participant-visit requires --live --once --desktop')
    if args.playwright and args.desktop and not (args.authorize_chrome_self_test or args.participant_visit):
        parser.error('--playwright requires one authorized desktop visit')
    if args.playwright and (not args.live or args.report or args.assisted or
                            args.upload_count != 1 or len(args.photo or ()) > 1):
        parser.error('--playwright requires --live and one image per visit')
    if args.stills and (not args.playwright or args.once or not all(p.is_file() for p in args.stills)):
        parser.error('--stills requires --live --playwright and existing files')
    if args.desktop:
        if (not args.once or args.upload_count != 1
                or (args.source is not None and not args.source.isdecimal())):
            parser.error('--desktop requires --live --once with one photo from a local camera')
    if (args.assisted or args.desktop or args.playwright) and not args.downloads.is_dir():
        parser.error('choose an existing --downloads folder for the test report')
    if args.once and (not args.live or args.photo or args.report or args.presence_file):
        parser.error('--once requires a live camera')
    if args.assisted and not args.once:
        parser.error('--assisted is only for a one-time self-test with --live --once')
    if (args.minutes is not None and not 1 <= args.minutes <= 120) or not 2 <= args.fps <= 60:
        parser.error('choose 1–120 minutes per visit and 2–60 FPS')
    if not math.isfinite(args.clear_after) or args.clear_after <= 0:
        parser.error('--clear-after must be a positive number of seconds')
    if args.select_only:
        args.clear_after = None
    if (args.photo or args.report) and not args.live:
        parser.error('--photo and --report require --live to enable real research')
    if args.photo and (len(args.photo) > 5 or not all(p.is_file() for p in args.photo)):
        parser.error('choose one to five existing photos')
    if args.report and not args.report.is_file():
        parser.error('choose an existing report')
    if not 1 <= args.upload_count <= min(5, args.shots):
        parser.error('--upload-count must be between 1 and the burst size, at most 5')
    if args.select_only and args.presence_file:
        parser.error('--select-only needs a camera or video source')
    if (args.live or args.select_only) and not (args.photo or args.stills or args.report or args.presence_file or args.source is not None):
        args.source = '0'
    args.tracking = bool(args.presence_file or args.source is not None)
    args.fixed = bool(args.photo or args.report or
                      (args.live and args.source and not args.source.isdecimal()
                       and '://' not in args.source and Path(args.source).is_file()))
    if args.source is not None and (not args.detector.is_file() or not FACE_MODEL.is_file()):
        parser.error('Run uv run python mirror_capture.py --download-model first.')
    try:
        args.capture = Config(dwell=args.dwell, leave=args.leave, shots=args.shots,
                              interval=args.interval, roi=tuple(args.roi), center_shift=.045,
                              scale_ratio=1.3, dropout=max(.2, 1.2 / args.fps))
    except ValueError as exc:
        parser.error(str(exc))
    if args.report:
        args.mode = 'report'
    elif args.photo or args.stills:
        args.mode = 'photo'
    elif args.presence_file:
        args.mode = 'burst' if args.live else 'burst-demo'
    elif args.select_only:
        args.mode = 'local'
    elif args.live:
        args.mode = 'live'
    else:
        args.mode = 'camera-demo' if args.tracking else 'demo'
    return args


def main():
    args = settings()
    archive = None
    if args.playwright and sys.platform == 'darwin':
        print('Confirm consent before capture. This Mac keeps each photo selected in Chrome '
              'for operator review for 24 hours, even with no match. Run mosaic uploads to view.', flush=True)
        archive = open_archive()
    app = Installation(args, archive=archive)
    hosts = set()
    try:
        for event in (signal.SIGHUP, signal.SIGTERM):
            signal.signal(event, lambda *_: app.shutdown.set())
        with ThreadingHTTPServer(('127.0.0.1', args.port), handler(app, hosts)) as server:
            hosts.update(f'{host}:{server.server_port}' for host in ('localhost', '127.0.0.1'))
            url = f'http://127.0.0.1:{server.server_port}/'
            print(f'Mirror ({args.mode})  {url}', flush=True)
            if app.session:
                try:
                    app.session.prepare(app.shutdown)
                except codex.JobError as exc:
                    raise SystemExit(f'Browser setup failed ({exc}). No image submitted.') from None
                print('Playwright connected. Each visit needs a fresh participant approval. '
                      'Escape ends the visit. Ctrl+C clears session history.', flush=True)
            if app.desktop:
                print('Preparing', 'Playwright' if args.playwright else 'Codex', 'before capture...', flush=True)
                if app.desktop.owner_authorized:
                    label = 'One pre-arranged participant visit.' if args.participant_visit else 'Private self-test.'
                    print(label, 'Keep everyone else out of view. The first steady photo '
                          'will be sent to PimEyes and matching public information displayed. '
                          'Matches can be wrong. Ctrl+C cancels.', flush=True)
                # Playwright can control a background window. Open it before
                # the mirror so the audience display gets focus at startup.
                if not app.desktop.owner_authorized or (args.playwright and args.open):
                    try:
                        app.desktop.prepare(args.browser_model, app.shutdown)
                    except (OSError, codex.JobError, ValueError, KeyError) as exc:
                        message = str(exc) if isinstance(exc, codex.JobError) else type(exc).__name__
                        raise SystemExit(f'Browser setup failed ({message}). Camera stayed off.') from None
                if not app.desktop.owner_authorized:
                    print('Focus the mirror and stand still. Press Space once after selection. '
                          'Stay in view until the reveal. Ctrl+C stops the test.', flush=True)
            if args.live:
                background(warm_reader)
            background(app.watch)
            if args.open:
                background(open_display, url)
            server.timeout = .2
            while not app.shutdown.is_set():
                server.handle_request()
    except KeyboardInterrupt:
        pass
    finally:
        app.close()


if __name__ == '__main__':
    main()
