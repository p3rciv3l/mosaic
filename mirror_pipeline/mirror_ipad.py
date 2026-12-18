"""Pair one iPad with Mosaic over Wi-Fi. Rehearse unless --live-visits is explicit."""

import argparse
import asyncio
import base64
from contextlib import suppress
import hashlib
import ipaddress
import json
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

from mirror_reveal import MAX_ATTEMPTS, Installation, background, settings, warm_reader
from reveal_codex import JobError
from mirror_terminal import Console, log

SITE = 'https://p3rciv3l.github.io/mosaic/?v=9'
PORT = 8879
STATIC = Path(__file__).resolve().with_name('static')
PAIR_TTL = 15 * 60
OPERATOR_TIMINGS = ('selected', 'pickerRequested', 'pickerTimedOut', 'fileSelected',
                    'startTimedOut', 'searchStarted', 'resultsVisible', 'reportRequested', 'pdfVerified',
                    'report', 'firstSource', 'firstDiscovery', 'firstFactPainted')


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
    log('CHECK', f'Testing visits, PDF parsing and {args.workers}-worker research with local fixtures.')
    checks = unittest.defaultTestLoader.loadTestsFromNames([
        'test_terminal',
        'test_ipad.PeerTests.test_prearranged_session_needs_live_entry_and_one_fresh_selection_per_visit',
        'test_research_latency.ReportTests.test_luna_gets_source_text_and_only_the_matched_credit_without_web_search',
        'test_research_latency.SchedulingTests.test_one_good_source_launches_eight_and_a_line_arrives_before_the_rest',
        'test_continuous_research',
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


class WirelessFrames:
    """One slot between the asynchronous decoder and the blocking detector."""

    def __init__(self):
        self.origin = time.monotonic()
        self.condition = threading.Condition()
        self.slot = None
        self.closed = False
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

    def read(self, timeout=3):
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
    """One peer, camera, display owner and visit history per pairing."""

    def __init__(self, diagnostic=False, live_app=None, preview=False):
        self.preview = preview
        self.visit_count = 0
        self.app = live_app or Installation(settings(
            ['--source', 'ipad'] + (['--select-only'] if diagnostic else [])))
        args = self.app.args
        self.frames = args.source = WirelessFrames()
        self.retry = args.retry = threading.Event()
        self.native = False
        self.pending = None
        args.foreground = True
        args.monitor = self.monitor
        self.progress = {}
        self.timings = {}
        self.left = False
        self.painted = None
        self.last_visit = None
        self.ready = False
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
                self.done.set()

    def monitor(self, reason, empty, count, tracking=None):
        self.progress = dict(reason=reason, empty=round(empty, 1), visible=count, tracking=tracking)

    def on_track(self, track):
        if track.kind != 'video' or self.video is not None:
            self.done.set()
            return
        self.video = asyncio.create_task(self.receive(track))

    async def receive(self, track):
        try:
            while not self.done.is_set():
                frame = await track.recv()
                if frame.width * frame.height > 1920 * 1080:
                    break
                self.frames.push(frame.to_ndarray(format='bgr24'))
        except MediaStreamError:
            pass
        except Exception as exc:
            # Do not re-raise a failed decoder task during peer cleanup.
            log('VIDEO', f'Video stream failed ({type(exc).__name__}). Disconnecting the iPad.')
        finally:
            self.done.set()

    def on_channel(self, channel):
        if channel.label != 'mosaic' or self.channel is not None:
            self.done.set()
            return
        self.channel = channel
        channel.on('close', self.done.set)
        channel.on('message', self.message)

    async def camera_frame(self):
        nonce = secrets.token_hex(8)
        future = asyncio.get_running_loop().create_future()
        self.pending = (nonce.encode(), bytearray(), future)
        try:
            if self.channel.readyState != 'open':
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
                elif action == 'ready' and data.get('mode') == (
                        'live-verbal-v2' if self.app.args.live else 'rehearsal'):
                    self.ready = True
                    self.native = data.get('still') is True
                elif action == 'stop':
                    self.done.set()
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
            app.start(dict(id=run.id, agreed=True, chrome=True), display=self.display,
                      prearranged=True)
            self.submissions += 1
            if app.attempt == 1:
                self.visit_count += 1
            print(f'Visit {self.visit_count} · attempt {app.attempt}/{MAX_ATTEMPTS} · fresh photo.', flush=True)

    def display_view(self, run):
        """Keep transport interruptions separate from browser cancellation."""
        app = self.app
        if run:
            if run.id != self.last_visit:
                self.last_visit = run.id
                self.last_outcome = ''
            # A corrected name needs a new iPad confirmation. Read the screen
            # and the matching acknowledgment before research can revise it.
            with run.lock:
                view = run.screen()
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
            view = dict(phase='handoff', visit=run.id)
        view['mode'] = app.args.mode
        status = view.get('phase', 'Connected')
        if view.get('name'):
            if self.painted is None:
                self.last_outcome = ''
                status = 'sending'
            else:
                status = 'revealed' if app.args.live else 'Fictional reveal'
                self.last_outcome = status
        elif status == 'retrying' and self.retry.is_set():
            status = 'recapturing'
        elif status in ('blocked', 'no_match', 'poor_quality', 'picker_timeout', 'start_timeout', 'complete'):
            self.last_outcome = status
        elif not run and self.last_visit and not self.last_outcome:
            self.last_outcome = 'not_shown'
        if status == 'wait_clear' and self.last_outcome and self.last_outcome != 'revealed':
            status = self.last_outcome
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
        self.retry_reason = run.note if run and run.phase == 'retrying' else ''
        return view

    def diagnostics(self):
        return dict(status=self.status, attempt=self.app.attempt, limit=MAX_ATTEMPTS,
                    visits=self.visit_count, retryReason=self.retry_reason,
                    clearAfter=self.app.args.clear_after or self.app.args.capture.leave,
                    **self.progress)

    async def run(self):
        app = self.app
        self.loop = asyncio.get_running_loop()
        previous, last_diagnostics, heartbeat = None, None, 0
        while not self.done.is_set():
            now = time.monotonic()
            ch = self.channel
            if not self.started:
                if now - self.created > 180 or (not self.channel and now - self.created > 25):
                    return
                if not (ch and ch.readyState == 'open' and self.frames.received):
                    await asyncio.sleep(.05)
                    continue
                if not self.ready:
                    if now - self.last_ping > 8:
                        return
                    self.status = 'paired'
                    if now >= heartbeat:
                        ch.send(json.dumps(dict(phase='paired', mode=app.args.mode, preview=self.preview)))
                        heartbeat = now + 1
                    await asyncio.sleep(.05)
                    continue
                # Keep setup and preview frames out of the selection window.
                with self.frames.condition:
                    self.frames.slot = None
                self.last_ping = now
                with app.lock:
                    if self.native and app.args.live:
                        app.args.snapshot = self.snapshot
                    app.displays[self.display] = ch
                    app.arm(app.idle(), self.display)
                background(app.watch)
                self.started = True
                print(f'Connected · {self.frames.size} · {app.args.mode}', flush=True)
            if now - self.last_ping > 4 or ch.readyState != 'open' or ch.bufferedAmount > 65536:
                return
            with app.lock:
                if app.camera_stop is None:
                    return
                run = app.current
                if run and app.args.live:
                    self.submit(run, now)
                view = self.display_view(run)
                if self.status != 'wait_clear':
                    self.left = False
            if self.preview and app.args.live:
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

    async def close(self):
        self.done.set()
        try:
            await asyncio.to_thread(self.app.close)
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
        self.preview = preview
        # The QR labels the Start button before connecting. The paired Mac
        # must still confirm the same mode before the iPad can arm a visit.
        mode = 'live' if live_app else 'local' if diagnostic else 'camera-demo'
        self.site = f'{SITE}&mode={mode}' + ('&preview=1' if preview else '')
        self.diagnostic = diagnostic
        self.live_app = live_app
        self.finished = asyncio.Event()
        self.visit = self.task = None
        self.rotate()

    def rotate(self):
        self.code = code_for(self.host)
        self.expiry = time.monotonic() + PAIR_TTL
        self.stamp = secrets.token_hex(8)

    async def pairing(self, request):
        if request.headers.get('Host') != f'{self.host}:{PORT}':
            raise web.HTTPForbidden()
        if request.method == 'GET':
            return web.Response(text=(STATIC / 'pair.html').read_text(), content_type='text/html')
        if request.headers.get('Origin') != f'http://{self.host}:{PORT}':
            raise web.HTTPForbidden()
        raw = await request.text()
        if self.finished.is_set() or self.visit is not None or time.monotonic() >= self.expiry:
            raise web.HTTPConflict()
        code = self.code
        try:
            offer = unseal(code, raw, b'offer')
        except (ValueError, InvalidTag):
            raise web.HTTPForbidden() from None
        visit = self.visit = WirelessVisit(self.diagnostic, self.live_app, self.preview)
        self.rotate()  # an old offer cannot be replayed, even after a disconnect
        try:
            answer = await asyncio.wait_for(visit.answer(offer), 12)
        except BaseException:
            await self.finish(visit)
            raise
        self.task = asyncio.create_task(self.serve(visit))
        return web.Response(text=seal(code, answer, b'answer'))

    async def serve(self, visit):
        try:
            await visit.run()
        finally:
            await self.finish(visit)

    async def finish(self, visit):
        try:
            await visit.close()
        finally:
            self.visit = self.task = None
            if self.live_app:
                self.finished.set()
                log('SESSION', 'Live session disconnected. Further searches disabled.')
            else:
                self.rotate()
                log('SESSION', 'Disconnected. Scan the new code to reconnect.')

    async def shutdown(self, app):
        if self.visit:
            self.visit.done.set()
        if self.task:
            await self.task

    async def operator(self, request):
        if request.headers.get('Host') != f'127.0.0.1:{PORT}' or request.remote != '127.0.0.1':
            raise web.HTTPForbidden()
        if not self.visit and time.monotonic() >= self.expiry:
            self.rotate()
        if request.path == '/':
            html = (STATIC / 'wireless.html').read_text()
            if self.live_app:
                html = html.replace('Wireless rehearsal', 'Live visits').replace(
                    'Fictional results only.', 'Verbal consent before entry. Up to four automatic searches per visit.')
            return web.Response(text=html, content_type='text/html')
        if request.path == '/qr':
            if self.visit:
                raise web.HTTPConflict()
            img = qrcode.make(self.site + '#' + self.code, image_factory=SvgPathImage)
            return web.Response(body=img.to_string(), content_type='image/svg+xml')
        if not self.visit:
            return web.json_response(dict(code=self.code, stamp=self.stamp, site=self.site))
        return web.json_response(self.status())

    def status(self):
        visit = self.visit
        if not visit:
            return {}
        frames = visit.frames
        progress = visit.diagnostics()
        if self.live_app:
            run = self.live_app.current
            progress.update(workers=self.live_app.args.workers, activeWorkers=0)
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
                            lines=sum('paintedAt' in fact for fact in run.visible_facts()),
                            errors=len(failures),
                            workerErrors=sum(kind in ('name', 'full', 'discovery') for kind in failures))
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
    local = web.Application(middlewares=[no_cache])
    for path in ('/', '/qr', '/status'):
        local.router.add_get(path, station.operator)
    lan = web.Application(middlewares=[no_cache], client_max_size=32768)
    lan.router.add_get('/pair', station.pairing)
    lan.router.add_post('/pair', station.pairing)
    lan.on_shutdown.append(station.shutdown)
    runners = []
    try:
        for app, addr in ((local, '127.0.0.1'), (lan, host)):
            runner = web.AppRunner(app, access_log=None)
            runners.append(runner)
            await runner.setup()
            await web.TCPSite(runner, addr, PORT).start()
        url = f'http://127.0.0.1:{PORT}/'
        print(f'Mosaic · open {url} on this Mac for the QR code. Ctrl+C stops.', flush=True)
        if launch:
            subprocess.run(['open', '-a', 'Google Chrome', url], check=True)
        console = Console()
        while not station.finished.is_set():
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
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--check', action='store_true', help='Verify setup without starting a live visit')
    modes.add_argument('--select-only', action='store_true', help='Show camera diagnostics instead of a reveal')
    modes.add_argument('--live-visits', action='store_true',
                       help='I will obtain verbal consent before each arrival for automatic capture, '
                            'PimEyes search, public display and in-session redisplay.')
    options = parser.parse_args()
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
        ip = ipaddress.IPv4Address(options.address or wifi_address())
        if ip.is_loopback or ip.is_unspecified or ip.is_multicast:
            raise ValueError('Choose your Mac Wi-Fi address')
        if options.live_visits:
            live = Installation(settings(['--source', 'ipad', '--live', '--playwright']))
            log('LIVE', 'Obtain verbal consent before anyone enters view. '
                'Allow the connection in regular Chrome if prompted.')
            log('CHROME', 'Connecting to signed-in Chrome and checking PimEyes…')
            live.session.prepare(live.shutdown)
            log('CHROME', 'PimEyes upload controls found. Keep the search tab open.')
            background(warm_reader)
            log('RESEARCH', f'Up to {live.args.workers} {live.args.model} workers ready. '
                'A verified PDF starts source checks. A supported name starts parallel discovery.')
        asyncio.run(serve(str(ip), options.select_only, options.open, live, options.preview))
    except KeyboardInterrupt:
        pass
    except JobError as exc:
        raise SystemExit(f'Chrome setup stopped. {exc}') from None
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        raise SystemExit(f'Check Wi-Fi and port {PORT}. {exc}') from None
    finally:
        if live:
            live.close()
