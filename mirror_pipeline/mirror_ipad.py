"""Pair one iPad with Mosaic over Wi-Fi. Rehearse unless --live-visits is explicit."""

import argparse
import asyncio
import base64
from contextlib import suppress
from functools import partial
import hashlib
import ipaddress
import json
import math
from pathlib import Path
import secrets
import socket
import subprocess
import threading
import time

from aiohttp import web
from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription, MediaStreamError
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import qrcode
from qrcode.image.svg import SvgPathImage

from mirror_agents import ASTRA, LABELS, SLOTS, AgentSettings
from mirror_foreground import PhotoRetry
from mirror_control import PhoneControl
from mirror_reveal import MAX_ATTEMPTS, Installation, background, settings, warm_reader
from mirror_parallel import ParticipantReview
from reveal_codex import JobError
from mirror_terminal import Console, log
from mirror_uploads import open_archive, record_upload

SITE = 'https://p3rciv3l.github.io/mosaic/?v=19'
START_DELAY = 10
LINK_TIMEOUT = 30
PORT = 8879
MAC_PORT = 8880
STATIC = Path(__file__).resolve().with_name('static')
MAC_ASSETS = ('ipad.js', 'ipad.css', 'ipad-display.js', 'mosaic.svg', 'mosaic-180.png',
              'mosaic.webmanifest', 'mirror_pipeline/static/reveal.html',
              'mirror_pipeline/static/waterfall-preview.html')
PAIR_TTL = 15 * 60
OPERATOR_TIMINGS = ('selected', 'pickerRequested', 'pickerTimedOut', 'fileSelected',
                    'startTimedOut', 'searchStarted', 'resultsVisible', 'publicLinks', 'reportRequested', 'pdfVerified',
                    'report', 'firstScout', 'firstSource', 'lensStarted', 'lensFinished',
                    'astraStarted', 'astraReviewed', 'astraApproved', 'astraFailed', 'astraUnresolved',
                    'firstDiscovery', 'firstFactPainted')


def prepare_detectors():
    """Fetch the two version-checked models on a new installation."""
    from mirror_capture import (DEFAULT_MODEL, MODEL_URL, MODEL_SHA256, FACE_MODEL,
                                FACE_URL, FACE_SHA256, download_model)
    for path, url, checksum in ((DEFAULT_MODEL, MODEL_URL, MODEL_SHA256),
                                (FACE_MODEL, FACE_URL, FACE_SHA256)):
        if not path.exists():
            print(f'Downloading {path.name}…', flush=True)
            download_model(path, url, checksum)
        if hashlib.sha256(path.read_bytes()).hexdigest() != checksum:
            raise ValueError(f'Unexpected detector checksum for {path.name}.')


def check_setup():
    """Exercise the pipeline with local fixtures only. Keep any active pairing intact."""
    import unittest
    args = settings(['--source', 'ipad', '--live', '--playwright'])
    log('CHECK', f'Testing visits, PDF parsing and teams of {args.workers} and {SLOTS[ASTRA]} with local fixtures.')
    checks = unittest.defaultTestLoader.loadTestsFromNames([
        'test_terminal',
        'test_uploads',
        'test_ipad.PeerTests.test_live_start_waits_ten_seconds_discards_setup_video_and_keeps_pinging',
        'test_ipad.PeerTests.test_wifi_gaps_pause_then_recover_or_timeout_at_thirty_seconds',
        'test_ipad.PeerTests.test_three_second_retry_countdown_and_departure',
        'test_foreground.ForegroundTests.test_retry_only_samples_frames_after_three_full_seconds',
        'test_ipad.PeerTests.test_four_fresh_attempts_then_wait_for_departure',
        'test_ipad.PeerTests.test_final_source_failure_waits_for_next_person',
        'test_ipad.PeerTests.test_completed_report_without_a_person_retries_even_with_an_exact_image',
        'test_ipad.PeerTests.test_ipad_reconnect_keeps_one_chrome_attachment_and_requires_a_fresh_match',
        'test_return_visits',
        'test_ipad.PeerTests.test_prearranged_session_needs_live_entry_and_one_fresh_selection_per_visit',
        'test_research_latency.ReportTests.test_luna_gets_source_text_and_only_the_matched_credit_without_web_search',
        'test_research_latency.ReportTests.test_single_source_first_list_recovers_a_shortened_extensionless_image',
        'test_research_latency.SchedulingTests.test_one_good_source_launches_eight_and_a_line_arrives_before_the_rest',
        'test_continuous_research',
        'test_source_recovery',
        'test_astra',
        'test_agents',
        'test_control',
        'test_early_search',
        'test_lens',
        'test_mac',
        'test_session_browser.SessionBrowserTests.test_lens_uses_only_the_authorized_report_url_on_one_separate_tab',
        'test_session_browser.SessionBrowserTests.test_google_challenge_pauses_only_lens_for_the_rest_of_the_session',
        'test_session_browser.SessionBrowserTests.test_disconnected_chrome_before_new_visit_gets_a_fresh_tab_and_no_repeat',
        'test_session_browser.SessionBrowserTests.test_lost_connection_during_submission_never_replays_the_photo',
        'test_session_browser.SessionBrowserTests.test_departure_while_waiting_for_chrome_aborts_before_upload',
        'test_session_browser.SessionBrowserTests.test_refused_reconnect_does_not_spam_permission_requests',
    ])
    if not unittest.TextTestRunner(buffer=True).run(checks).wasSuccessful():
        raise SystemExit('Local checks failed.')
    print('Local pipeline checks passed. No camera, live search or model call was used.')
    if subprocess.run(['codex', 'login', 'status'], capture_output=True).returncode:
        raise SystemExit('Run codex login before live research.')
    print('Codex CLI is signed in. Real provider access is checked during a live visit.')


def wifi_address():
    """Ask macOS for the Wi-Fi hardware port, even if a VPN owns the default route."""
    ports = subprocess.check_output(['networksetup', '-listallhardwareports'], text=True)
    for block in ports.split('\n\n'):
        if 'Hardware Port: Wi-Fi' in block:
            device = block.split('Device: ')[1].splitlines()[0]
            return subprocess.check_output(['ipconfig', 'getifaddr', device], text=True).strip()
    raise ValueError('Wi-Fi address unavailable')


def code_for(host):
    # Four IPv4 bytes plus 11 random bytes fit in 24 base32 characters.
    return base64.b32encode(socket.inet_aton(host) + secrets.token_bytes(11)).decode()


def cipher(code):
    return AESGCM(hashlib.sha256(('mosaic-v1/' + code).encode()).digest())


def seal(code, message, kind):
    nonce = secrets.token_bytes(12)
    data = nonce + cipher(code).encrypt(nonce, message.encode(), kind)
    return base64.urlsafe_b64encode(data).decode()


def unseal(code, text, kind):
    raw = base64.b64decode(text, altchars=b'-_', validate=True)
    if len(raw) < 29:
        raise ValueError('Short pairing message')
    return cipher(code).decrypt(raw[:12], raw[12:], kind).decode()


class RecentUploads:
    """Short-lived copies of the verified JPEGs selected in regular Chrome."""
    lifetime = 120

    def __init__(self):
        self.lock = threading.Lock()
        self.rows = []
        self.closed = False

    def add(self, visit, attempt, photo, hashes, *, archive=None):
        with self.lock:
            if self.closed:
                return
            jpeg = record_upload(visit, attempt, photo, hashes, archive=archive)
            if not jpeg or not jpeg.startswith(b'\xff\xd8\xff'):
                return
            at = int(time.time() * 1000)
            self.rows.append((time.monotonic() + self.lifetime, dict(
                visit=visit, attempt=attempt, at=at, expires=at+self.lifetime*1000, jpeg=jpeg)))
        log('REVIEW', f'Visit {visit} · attempt {attempt} available under Recent uploads for 2 min.')

    def expire(self):
        with self.lock:
            now, wall = time.monotonic(), time.time()*1000
            self.rows[:] = [(until, row) for until, row in self.rows if until > now and row['expires'] > wall]

    def snapshot(self):
        self.expire()
        with self.lock:
            return [dict(row, jpeg=base64.b64encode(row['jpeg']).decode('ascii'))
                    for _, row in reversed(self.rows)]

    def close(self):
        with self.lock:
            self.closed = True
            self.rows.clear()


class WirelessFrames:
    """One slot between the asynchronous decoder and the blocking detector."""

    disconnect_timeout = LINK_TIMEOUT

    def __init__(self):
        self.origin = time.monotonic()
        self.condition = threading.Condition()
        self.slot = None
        self.closed = False
        self.paused = False
        self.failed_visit = False
        self.received = self.overwritten = 0
        self.size = ''

    def push(self, frame):
        with self.condition:
            if self.closed:
                return
            self.size = f'{frame.shape[1]} × {frame.shape[0]}'
            self.overwritten += self.slot is not None
            self.received += 1
            self.slot = time.monotonic() - self.origin, frame
            self.condition.notify()

    def read(self, timeout=LINK_TIMEOUT):
        with self.condition:
            self.condition.wait_for(lambda: self.closed or self.slot is not None, timeout)
            if self.closed or self.slot is None:
                raise RuntimeError('Wireless feed ended')
            result, self.slot = self.slot, None
            return result

    def close(self):
        with self.condition:
            self.closed = True
            self.slot = None
            self.condition.notify_all()


class WirelessVisit:
    """One peer, camera and display owner per pairing."""

    def __init__(self, diagnostic=False, live_app=None, preview=False, uploads=None):
        self.preview = preview
        self.uploads = uploads
        self.visit_count = 0
        self.display_attempt = 1
        self.app = live_app or Installation(settings(
            ['--source', 'ipad'] + (['--select-only'] if diagnostic else [])))
        args = self.app.args
        self.frames = args.source = WirelessFrames()
        self.retry = args.retry = PhotoRetry()
        self.native = False
        self.pending = None
        args.foreground = True
        if live_app and args.live:
            args.clear_after = 3.0
        args.monitor = self.monitor
        self.progress = {}
        self.timings = {}
        self.left = False
        self.painted = None
        self.last_visit = None
        self.force_blank = False
        self.ready = False
        self.start_at = 0
        self.remaining = self.restored = 0
        self.disconnect_reason = ''
        self.submissions = 0
        self.last_outcome = ''
        self.display = secrets.token_hex(16)
        self.peer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        self.channel = None
        self.video = None
        self.done = asyncio.Event()
        self.last_ping = self.created = time.monotonic()
        self.started = False
        self.status = 'Connecting'
        self.retry_reason = ''
        self.peer.on('datachannel', self.on_channel)
        self.peer.on('track', self.on_track)

        @self.peer.on('connectionstatechange')
        def state():
            if self.peer.connectionState in ('failed', 'closed'):
                self.disconnect(f'WebRTC connection {self.peer.connectionState}.')

    def disconnect(self, reason):
        if not self.done.is_set():
            self.disconnect_reason = reason
            self.done.set()

    def monitor(self, reason, empty, count, tracking=None):
        self.progress = dict(reason=reason, empty=round(empty, 1), visible=count, tracking=tracking)

    def on_track(self, track):
        if track.kind != 'video' or self.video is not None:
            self.disconnect('Unexpected media track.')
            return
        self.video = asyncio.create_task(self.receive(track))

    async def receive(self, track):
        try:
            while not self.done.is_set():
                frame = await track.recv()
                if frame.width * frame.height > 1920 * 1080:
                    self.disconnect('Video exceeded the 1080p limit.')
                    break
                self.frames.push(frame.to_ndarray(format='bgr24'))
        except MediaStreamError:
            self.disconnect('iPad video track ended.')
        except Exception as exc:
            # Do not re-raise a failed decoder task during peer cleanup.
            self.disconnect(f'Video decoder failed ({type(exc).__name__}).')
        finally:
            self.disconnect('Video reader stopped.')

    def on_channel(self, channel):
        if channel.label != 'mosaic' or self.channel is not None:
            self.disconnect('Unexpected data channel.')
            return
        self.channel = channel
        channel.on('close', lambda: self.disconnect('WebRTC data channel closed.'))
        channel.on('message', self.message)

    async def camera_frame(self):
        nonce = secrets.token_hex(8)
        future = asyncio.get_running_loop().create_future()
        self.pending = (nonce.encode(), bytearray(), future)
        try:
            if self.done.is_set() or self.frames.paused or self.channel.readyState != 'open':
                return None
            self.channel.send(json.dumps({'still': nonce}))
            return await asyncio.wait_for(future, 1.1)
        except asyncio.TimeoutError:
            return None
        finally:
            self.pending = None

    def snapshot(self):
        # Called from the detector thread. Video reception stays on the event loop.
        import cv2
        import numpy as np
        request = asyncio.run_coroutine_threadsafe(self.camera_frame(), self.loop)
        try:
            payload = request.result(timeout=1.25)
        except TimeoutError:
            request.cancel()
            return None
        if not payload or self.done.is_set():
            return None
        return cv2.imdecode(np.frombuffer(payload, dtype=np.uint8), cv2.IMREAD_COLOR)

    def message(self, raw):
        if self.done.is_set():
            return
        if isinstance(raw, bytes):
            if self.pending and 17 < len(raw) <= 16017:
                nonce, buffer, future = self.pending
                if raw[:16] == nonce and not future.done():
                    if len(buffer)+len(raw)-17 > 1_500_000:
                        future.set_result(None)
                        return
                    buffer.extend(raw[17:])
                    if raw[16] == 1:
                        future.set_result(buffer)
            return
        if not isinstance(raw, str) or len(raw) > 1024:
            return
        try:
            data = json.loads(raw)
            if not isinstance(data, dict):
                return
            action = data.get('action')
            with self.app.lock:
                if action == 'ping':
                    self.last_ping = self.app.last_display = time.monotonic()
                elif action == 'ready' and not self.ready and data.get('mode') == (
                        'live-verbal-v2' if self.app.args.live else 'rehearsal'):
                    self.ready = True
                    self.start_at = time.monotonic() + (START_DELAY if self.app.args.live else 0)
                    self.native = data.get('still') is True
                elif action == 'stop':
                    self.disconnect({
                        'hidden': 'Safari moved to the background.',
                        'camera': 'iPad camera stopped.',
                        'timeout': 'iPad received no Mac updates for 30 s.',
                        'page': 'iPad page closed.'
                    }.get(data.get('reason'), 'iPad requested a stop.'))
                elif action == 'painted':
                    self.app.painted(data, self.display)
                elif action == 'leave' and not self.app.args.live:
                    run = self.app.current
                    if run and run.id == data.get('id') and self.app.owner == self.display:
                        self.left = True
                        self.app.end(run)
        except (ValueError, TypeError):
            # Ignore stale acknowledgments from a previous visit.
            pass

    async def answer(self, offer):
        await self.peer.setRemoteDescription(RTCSessionDescription(sdp=offer, type='offer'))
        if self.video is None or self.done.is_set():
            raise ValueError('Expected one video track')
        await self.peer.setLocalDescription(await self.peer.createAnswer())
        return self.peer.localDescription.sdp

    def submit(self, run, now):
        """Only the local live launcher can enable prearranged visits."""
        app = self.app
        with app.lock, run.lock:
            if (not self.ready or not self.started or self.done.is_set() or not app.session
                    or not app.args.live or app.current is not run or run.phase != 'selected'):
                return
            if (run.hidden or len(run.selected) != 1 or now - self.last_ping > 2
                    or now - app.last_frame > .6 or now - run.started > 2):
                app.end(run)
                return
            if self.uploads:
                number = self.visit_count + int(app.attempt == 1)
                run.on_upload = partial(self.uploads.add, number, app.attempt, archive=app.archive)
            app.start(dict(id=run.id, agreed=True, chrome=True), display=self.display,
                      prearranged=True)
            self.submissions += 1
            if app.attempt == 1:
                self.visit_count += 1
            print(f'Visit {self.visit_count} · attempt {app.attempt}/{MAX_ATTEMPTS} · '
                  f'{len(run.frames)} photo(s) selected for this search.', flush=True)

    def display_view(self, run):
        """Keep transport interruptions separate from browser cancellation."""
        app = self.app
        # The camera thread can advance the attempt before this display poll.
        # Publish the number and its timings together.
        self.display_attempt = app.attempt
        self.remaining = 0
        if run:
            if run.id != self.last_visit:
                self.last_visit = run.id
                self.last_outcome = ''
            # A corrected name needs a new iPad confirmation. Read the screen
            # and the matching acknowledgment before research can revise it.
            with run.lock:
                view = run.screen()
                if view.get('phase') == 'retrying':
                    self.remaining = math.ceil(self.retry.remaining(time.monotonic()))
                self.timings = {k: run.timings[k] for k in OPERATOR_TIMINGS if k in run.timings}
                self.painted = run.painted_ms
                if run.revision:
                    updated = run.timings.get('nameUpdatedPainted')
                    self.painted = None if updated is None else round(updated * 1000)
        else:
            view = app.idle()
            if app.camera_phase != 'wait_clear':
                self.timings = {}
                self.painted = self.last_visit = None
                self.last_outcome = ''
        if run and self.progress.get('reason') == 'handoff':
            run.clear_review()
            view = dict(phase='handoff', visit=run.id)
        view['mode'] = app.args.mode
        self.restored = view.get('flash', 0)
        status = view.get('phase', 'Connected')
        if view.get('name'):
            if self.painted is None:
                self.last_outcome = ''
                status = 'sending'
            else:
                status = 'revealed' if app.args.live else 'Fictional reveal'
                self.last_outcome = status
        elif status == 'retrying' and not self.remaining and self.retry.is_set():
            status = 'recapturing'
        elif status in ('blocked', 'no_match', 'poor_quality', 'picker_timeout', 'start_timeout',
                        'complete', 'exhausted'):
            self.last_outcome = status
        elif not run and self.last_visit and not self.last_outcome:
            self.last_outcome = 'not_shown'
        if status == 'wait_clear' and self.last_outcome and self.last_outcome != 'revealed':
            status = self.last_outcome
        self.frames.failed_visit = app.args.live and status == 'exhausted'
        if status == 'browser' and run:
            if 'reportRequested' in run.timings:
                status = 'report_pending'
            elif 'searchStarted' in run.timings:
                status = 'searching'
            elif 'fileSelected' in run.timings:
                status = 'uploaded'
            elif 'pickerRequested' in run.timings:
                status = 'opening_picker'
        self.status = status
        self.retry_reason = run.note if run and run.phase in ('retrying', 'exhausted') else ''
        return view

    def diagnostics(self):
        return dict(status=self.status, attempt=self.display_attempt, limit=MAX_ATTEMPTS,
                    visits=self.visit_count, retryReason=self.retry_reason,
                    remaining=self.remaining, restored=self.restored,
                    clearAfter=self.app.args.clear_after or self.app.args.capture.leave,
                    **self.progress)

    def current_view(self, now):
        """Keep sending heartbeats throughout setup and brief interruptions."""
        app = self.app
        if not self.ready or now < self.start_at:
            self.status = 'starting' if self.ready else 'paired'
            self.remaining = math.ceil(max(0, self.start_at - now))
            return None, dict(phase='paired', mode=app.args.mode, preview=self.preview)

        with app.lock:
            if not self.started:
                # Discard setup video and start the detector only once per pairing.
                with self.frames.condition:
                    self.frames.slot = None
                if self.native and app.args.live:
                    app.args.snapshot = self.snapshot
                app.displays[self.display] = self.channel
                app.arm(app.idle(), self.display)
                if not app.args.live:
                    background(app.watch)
                self.started = True
                print(f'Connected · {self.frames.size} · {app.args.mode}', flush=True)
            if app.camera_stop is None:
                return None, None
            if self.force_blank:
                self.force_blank = False
                return None, dict(phase='reset', mode=app.args.mode)
            # Blank stale output without interpreting a transport gap as departure.
            self.frames.paused = now - self.last_ping > 2 or now - app.last_frame > 2
            if self.frames.paused:
                self.status, self.remaining = 'stalled', 0
                return None, dict(phase='hidden', mode=app.args.mode)
            run = app.current
            if run and app.args.live:
                self.submit(run, now)
            view = self.display_view(run)
            if self.status != 'wait_clear':
                self.left = False
            return run, view

    async def run(self):
        app = self.app
        self.loop = asyncio.get_running_loop()
        previous, last_diagnostics, heartbeat = None, None, 0
        congested_at = None
        while not self.done.is_set():
            now = time.monotonic()
            ch = self.channel
            if ch and ch.readyState in ('closing', 'closed'):
                return self.disconnect('WebRTC data channel closed.')
            if now - self.last_ping >= LINK_TIMEOUT:
                return self.disconnect(f'No iPad ping for {LINK_TIMEOUT} s.')
            if not (ch and ch.readyState == 'open' and self.frames.received):
                if now - self.created >= LINK_TIMEOUT:
                    return self.disconnect('Video or data channel never opened.')
                await asyncio.sleep(.05)
                continue
            if not self.ready and now - self.created > 180:
                return self.disconnect('iPad display did not start within 3 minutes.')
            if self.started and now - app.last_frame >= LINK_TIMEOUT:
                return self.disconnect(f'No processed video frame for {LINK_TIMEOUT} s.')
            if self.ready and ch.bufferedAmount > 65536:
                if congested_at is None:
                    congested_at = now
                if now - congested_at >= LINK_TIMEOUT:
                    return self.disconnect(f'Display channel backed up for {LINK_TIMEOUT} s.')
                self.frames.paused = True
                self.status = 'stalled'
                await asyncio.sleep(.05)
                continue
            congested_at = None
            run, view = self.current_view(now)
            if view is None:
                return self.disconnect('Camera processing stopped. Check the video log.')
            if self.ready and self.preview and app.args.live:
                info = self.diagnostics()
                if info != last_diagnostics:
                    ch.send(json.dumps({'diagnostics': info}))
                    last_diagnostics = info
            if previous != view or now >= heartbeat:
                ch.send(json.dumps(view))
                if run and view.get('facts') and previous != view:
                    run.sent(view['facts'], view.get('revision', 0))
                previous, heartbeat = view, now + 1
            await asyncio.sleep(.025)

    def detach(self):
        """Disarm this peer without ending the Mac's Chrome session or history."""
        app = self.app
        with app.lock:
            app.close_camera()
            if app.current:
                app.end(app.current)
            app.owner = app.camera_phase = None
            app.attempt = 1
            self.retry.clear()
            self.frames.close()
        # Wait for the old reader to exit before replacing its callbacks.
        # The visit is cancelled and the browser lock serializes any cleanup
        # still in progress with the next visit's first browser action.
        with app.camera_lock:
            app.args.source = 'ipad'
            app.args.snapshot = app.args.monitor = app.args.retry = None

    async def close(self, *, keep_session=False):
        self.done.set()
        if self.pending and not self.pending[2].done():
            self.pending[2].set_result(None)
        try:
            await asyncio.to_thread(self.detach if keep_session else self.app.close)
        finally:
            self.frames.close()
            self.app.displays.clear()
            if self.video:
                self.video.cancel()
                with suppress(asyncio.CancelledError, MediaStreamError):
                    await self.video
            await self.peer.close()


class Station:
    def __init__(self, host, diagnostic=False, live_app=None, preview=False):
        self.host = host
        self.mac = host == '127.0.0.1'
        self.preparing = False
        self.chrome_ready = not self.mac
        self.port = MAC_PORT if self.mac else PORT
        self.preview = preview
        # The QR labels the Start button before connecting. The paired Mac
        # must still confirm the same mode before the iPad can arm a visit.
        mode = 'live' if live_app else 'local' if diagnostic else 'camera-demo'
        self.site = f'http://{host}:{self.port}/' if self.mac else (
            f'{SITE}&mode={mode}' + ('&preview=1' if preview else ''))
        self.diagnostic = diagnostic
        self.live_app = live_app
        self.uploads = RecentUploads() if live_app else None
        self.control = PhoneControl(self) if live_app and not self.mac else None
        self.last_disconnect = ''
        self.finished = asyncio.Event()
        self.visit = self.task = None
        self.rotate()

    def rotate(self):
        self.code = code_for(self.host)
        self.expiry = time.monotonic() + PAIR_TTL
        self.stamp = secrets.token_hex(8)

    def mac_app(self):
        """Serve the checked-out camera UI and signaling on loopback only."""
        if not self.mac:
            raise ValueError('The laptop preview requires loopback.')
        app = web.Application(middlewares=[no_cache], client_max_size=32768)
        app.router.add_get('/', self.mac_page)
        for name in MAC_ASSETS:
            app.router.add_get('/' + name, self.mac_page)
        app.router.add_get('/status', self.operator)
        app.router.add_post('/pair', self.pairing)
        app.on_shutdown.append(self.shutdown)
        return app

    async def mac_page(self, request):
        if request.headers.get('Host') != f'{self.host}:{self.port}' or request.remote != self.host:
            raise web.HTTPForbidden()
        root = STATIC.parents[1]
        if request.path == '/':
            mode = 'live' if self.live_app else 'camera-demo'
            html = (root / 'index.html').read_text().replace('<html lang="en">',
                f'<html lang="en" data-mac-mode="{mode}">').replace('Mosaic · iPad', 'Mosaic · Mac')
            return web.Response(text=html, content_type='text/html')
        return web.FileResponse(root / request.path[1:])

    async def pairing(self, request):
        if request.headers.get('Host') != f'{self.host}:{self.port}' or (
                self.mac and request.remote != self.host):
            raise web.HTTPForbidden()
        if request.method == 'GET':
            html = (STATIC / 'pair.html').read_text()
            # Cached iPad pages promised only two minutes. Correct that on
            # the Mac-served pairing page before forwarding their live offer.
            if self.live_app and request.query.get('notice') != '24h':
                html = html.replace('<button hidden>', '<button>')
            return web.Response(text=html, content_type='text/html')
        if request.headers.get('Origin') != f'http://{self.host}:{self.port}':
            raise web.HTTPForbidden()
        raw = await request.text()
        if self.preparing or self.finished.is_set() or self.visit is not None or time.monotonic() >= self.expiry:
            raise web.HTTPConflict()
        code = self.code
        try:
            offer = unseal(code, raw, b'offer')
        except (ValueError, InvalidTag):
            raise web.HTTPForbidden() from None
        if self.live_app and not self.chrome_ready:
            self.preparing = True
            try:
                log('CHROME', 'Allow the connection in regular Chrome if prompted.')
                await asyncio.to_thread(self.live_app.session.prepare, self.live_app.shutdown)
                self.chrome_ready = True
            except (JobError, OSError) as exc:
                from mirror_playwright import SessionBrowser
                log('CHROME', f'Could not prepare Chrome. {exc}')
                self.live_app.session = SessionBrowser(self.live_app.args.downloads)
                raise web.HTTPServiceUnavailable() from None
            finally:
                self.preparing = False
            if self.finished.is_set() or request.transport is None or code != self.code:
                raise web.HTTPConflict()
        visit = self.visit = WirelessVisit(self.diagnostic, self.live_app, self.preview, self.uploads)
        self.rotate()  # an old offer cannot be replayed, even after a disconnect
        try:
            answer = await asyncio.wait_for(visit.answer(offer), 12)
        except BaseException:
            visit.disconnect('WebRTC pairing failed.')
            await self.finish(visit)
            raise
        self.task = asyncio.create_task(self.serve(visit))
        return web.Response(text=seal(code, answer, b'answer'))

    async def serve(self, visit):
        try:
            await visit.run()
        except Exception as exc:
            visit.disconnect(f'Receiver error ({type(exc).__name__}).')
        finally:
            await self.finish(visit)

    async def finish(self, visit):
        keep_session = bool(self.live_app and self.live_app.session and not self.finished.is_set())
        try:
            await visit.close(keep_session=keep_session)
        except BaseException:
            self.finished.set()
            raise
        finally:
            self.visit = self.task = None
        if self.live_app and self.live_app.shutdown.is_set():
            self.finished.set()
        if not self.finished.is_set():
            self.rotate()
            self.last_disconnect = visit.disconnect_reason or 'iPad disconnected.'
            detail = ' Chrome stays attached.' if keep_session else ''
            again = 'Click Start camera to reconnect.' if self.mac else 'Scan the fresh QR to reconnect.'
            log('SESSION', f'{self.last_disconnect} Last stage {visit.status}.{detail} {again}')

    async def shutdown(self, app):
        self.finished.set()
        if self.uploads:
            self.uploads.close()
        if self.visit:
            self.visit.done.set()
        if self.task:
            await self.task

    async def operator(self, request):
        if request.headers.get('Host') != f'127.0.0.1:{self.port}' or request.remote != '127.0.0.1':
            raise web.HTTPForbidden()
        if request.path == '/participant':
            if (request.headers.get('Origin') != f'http://127.0.0.1:{PORT}'
                    or request.content_type != 'application/json'):
                raise web.HTTPForbidden()
            try:
                data = await request.json()
            except ValueError:
                raise web.HTTPBadRequest() from None
            if not isinstance(data, dict):
                raise web.HTTPBadRequest()
            return web.json_response(self.participant(data))
        if not self.visit and time.monotonic() >= self.expiry:
            self.rotate()
        if request.path == '/uploads':
            if (not self.uploads or request.method != 'POST' or
                    request.headers.get('Origin') != f'http://127.0.0.1:{PORT}'):
                raise web.HTTPForbidden()
            return web.json_response(self.uploads.snapshot())
        if request.path == '/':
            html = (STATIC / 'wireless.html').read_text()
            if self.live_app:
                html = html.replace('<details id="phone" hidden>', '<details id="phone">')
                html = html.replace('<details id="uploads" hidden>', '<details id="uploads">')
                html = html.replace('Wireless rehearsal', 'Live visits').replace(
                    'Fictional results only.', 'Get verbal consent for up to four PimEyes searches with earlier '
                    'photos included on retries, Google Lens for public report image links, operator guidance, '
                    'public display and 24 hours of photo review on this Mac.')
            return web.Response(text=html, content_type='text/html')
        if request.path in ('/qr', '/control-qr'):
            if request.path == '/control-qr':
                if not self.control:
                    raise web.HTTPNotFound()
                link = self.control.link
            elif self.visit:
                raise web.HTTPConflict()
            else:
                link = self.site + '#' + self.code
            img = qrcode.make(link, image_factory=SvgPathImage)
            return web.Response(body=img.to_string(), content_type='image/svg+xml')
        if not self.visit:
            state = dict(code=self.code, stamp=self.stamp, site=self.site,
                         status='mac_ready' if self.mac else 'waiting', disconnected=self.last_disconnect)
            if self.live_app and self.live_app.agent_settings:
                state['nextMode'] = self.live_app.agent_settings.read()
            return web.json_response(state)
        state = self.status()
        if self.live_app and not self.mac:
            state['participant'] = self.participant()
        return web.json_response(state)

    def participant(self, data=None):
        """Only the local dashboard can request or approve a participant page."""
        app, visit = self.live_app, self.visit
        if not app or not visit or visit.done.is_set():
            if data is not None:
                raise web.HTTPConflict()
            return None
        with app.lock:
            run = app.current
            if run and app.owner == visit.display:
                with run.lock:
                    if visit.status == 'revealed' and visit.progress.get('reason') != 'handoff':
                        try:
                            return ParticipantReview.handle(run, data)
                        except ValueError:
                            raise web.HTTPBadRequest() from None
                    run.clear_review()
            if data is not None:
                raise web.HTTPConflict()
            return None

    def status(self):
        visit = self.visit
        if not visit:
            return dict(status='mac_ready') if self.mac else {}
        frames = visit.frames
        progress = visit.diagnostics()
        if self.live_app:
            run = self.live_app.current
            progress.update(workers=self.live_app.args.workers, activeWorkers=0)
            settings = getattr(self.live_app, 'agent_settings', None)
            if settings:
                mode = run.agent_mode if run else settings.read()
                progress['agentMode'] = mode
                if mode == ASTRA:
                    progress['workers'] = SLOTS[mode]
            if run:
                with run.lock:
                    progress['elapsed'] = run.elapsed()
                    pool = run.research
                    if pool:
                        progress['activeWorkers'] = pool.active_agents
                        failures = [task['kind'] for task in run.tasks.values()
                                    if task['status'] not in ('queued', 'running', 'done', 'skipped', 'cancelled')]
                        progress['research'] = dict(
                            jobs=pool.jobs, peak=pool.peak_agents,
                            lines=sum('paintedAt' in fact for fact in run.display_rows()),
                            errors=len(failures),
                            sourceRetries=run.source_retries, sourceIssue=run.source_issue,
                            workerErrors=sum(kind in ('scout', 'name', 'full', 'discovery', 'parallel', 'astra', 'lens')
                                             for kind in failures))
        if visit.left:
            progress['reason'] = 'left'
        return dict(size=frames.size, attempts=visit.submissions, outcome=visit.last_outcome,
                    timings=visit.timings, painted=visit.painted, count=frames.received,
                    skipped=frames.overwritten, **progress)


@web.middleware
async def no_cache(request, handler):
    response = await handler(request)
    response.headers.update({'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer',
                             'X-Frame-Options': 'DENY', 'X-Content-Type-Options': 'nosniff'})
    return response


async def serve(host, diagnostic, launch, live_app=None, preview=False):
    station = Station(host, diagnostic, live_app, preview)
    if live_app:
        # The live installation is shared across iPad connections.
        background(live_app.watch)
    if station.mac:
        endpoints = [(station.mac_app(), host)]
    else:
        local = web.Application(middlewares=[no_cache], client_max_size=8192)
        for path in ('/', '/qr', '/status'):
            local.router.add_get(path, station.operator)
        if live_app:
            local.router.add_post('/participant', station.operator)
            local.router.add_post('/uploads', station.operator)
        lan = web.Application(middlewares=[no_cache], client_max_size=32768)
        if station.control:
            local.router.add_get('/control-qr', station.operator)
            lan.router.add_get('/control', station.control.handle, allow_head=False)
            lan.router.add_post('/control', station.control.handle)
        lan.router.add_get('/pair', station.pairing)
        lan.router.add_post('/pair', station.pairing)
        lan.on_shutdown.append(station.shutdown)
        endpoints = [(local, '127.0.0.1'), (lan, host)]
    runners = []
    if live_app:
        from mirror_update import Updates
        # Only the Mac loopback application accepts local search updates.
        endpoints[0][0].router.add_post('/_update', Updates(live_app, station.port).handle)
    try:
        for app, addr in endpoints:
            runner = web.AppRunner(app, access_log=None)
            runners.append(runner)
            await runner.setup()
            await web.TCPSite(runner, addr, station.port).start()
        url = f'http://127.0.0.1:{station.port}/'
        purpose = 'the Mac camera preview' if station.mac else 'the QR code'
        print(f'Mosaic · open {url} on this Mac for {purpose}. Ctrl+C stops.', flush=True)
        if launch and station.mac:
            subprocess.run(['open', '-na', 'Google Chrome', '--args', '--app=' + url], check=True)
        elif launch:
            subprocess.run(['open', '-a', 'Google Chrome', url], check=True)
        console = Console()
        while not station.finished.is_set():
            if station.uploads:
                station.uploads.expire()
            console.update(station.status(), time.monotonic())
            try:
                await asyncio.wait_for(station.finished.wait(), timeout=.2)
            except asyncio.TimeoutError:
                pass
    finally:
        for runner in reversed(runners):
            await runner.cleanup()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--open', action='store_true', help='Show the QR code in regular Chrome')
    parser.add_argument('--preview', action='store_true', help='Show a mirrored camera feed on the iPad for testing')
    parser.add_argument('--address', help='Mac Wi-Fi IPv4 address, automatically detected by default')
    parser.add_argument('--mac', action='store_true', help='Camera and mirror on this Mac only')
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--check', action='store_true', help='Verify setup without starting a live visit')
    modes.add_argument('--select-only', action='store_true', help='Show camera diagnostics instead of a reveal')
    modes.add_argument('--live-visits', action='store_true',
                       help='I will obtain verbal consent before each arrival for automatic capture, '
                            'PimEyes search, Google Lens lookup of public report image links, '
                            '24-hour local photo review, public display and in-session redisplay.')
    options = parser.parse_args()
    if options.mac and (options.address or options.select_only):
        parser.error('--mac uses the local camera preview and a loopback address.')
    try:
        log('SETUP', 'Checking face and body detectors…')
        prepare_detectors()
        log('SETUP', 'Both detectors verified.')
    except (OSError, ValueError) as exc:
        raise SystemExit(f'Could not prepare camera models. {exc}') from None
    if options.check:
        try:
            check_setup()
        except FileNotFoundError as exc:
            raise SystemExit(f'Missing setup dependency. {exc}') from None
        raise SystemExit(0)
    settings(['--source', 'ipad'])
    live = None
    try:
        ip = ipaddress.IPv4Address('127.0.0.1' if options.mac else options.address or wifi_address())
        if not options.mac and (ip.is_loopback or ip.is_unspecified or ip.is_multicast):
            raise ValueError('Choose your Mac Wi-Fi address')
        if options.live_visits:
            log('LIVE', 'Obtain verbal consent including cumulative photos and operator hints before entry. '
                'Allow the connection in regular Chrome if prompted.')
            log('LENS', 'Include Google Lens in verbal consent. Only a public image link from each '
                'verified report can be sent to Google.')
            log('REVIEW', 'Include 24-hour photo storage on this Mac in consent, even for no matches. '
                'Run mosaic uploads to review.')
            live = Installation(settings(['--source', 'ipad', '--live', '--playwright']),
                                archive=open_archive(), agent_settings=AgentSettings())
            if not options.mac:
                log('CHROME', 'Connecting to signed-in Chrome and checking PimEyes…')
                live.session.prepare(live.shutdown)
                log('CHROME', 'PimEyes ready. Keep Chrome and Terminal open. '
                    'The approved connection stays open across iPad reconnects.')
            background(warm_reader)
            log('RESEARCH', 'Next visitor · ' + LABELS[live.agent_settings.read()])
        asyncio.run(serve(str(ip), options.select_only, options.open, live, options.preview or options.mac))
    except KeyboardInterrupt:
        pass
    except JobError as exc:
        raise SystemExit(f'Chrome setup stopped. {exc}') from None
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        if options.mac:
            raise SystemExit(f'Check Chrome and local port {MAC_PORT}. {exc}') from None
        raise SystemExit(f'Check Wi-Fi and port {PORT}. {exc}') from None
    finally:
        if live:
            live.close()
