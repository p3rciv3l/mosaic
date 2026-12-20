"""Phone operator for one live receiver. Private to a trusted Wi-Fi network."""

import secrets
import time
from pathlib import Path
from aiohttp import web
from mirror_agents import LABELS
from reveal_research import allowed, space
from mirror_terminal import log

PHONE = Path(__file__).resolve().with_name('static') / 'control.html'


class PhoneControl:
    def __init__(self, station):
        self.station = station
        self.origin = f'http://{station.host}:{station.port}'
        self.secret = secrets.token_urlsafe(32)
        self.serial = 0
        self.last_hint = -10.

    @property
    def link(self):
        return self.origin + '/control#' + self.secret

    async def handle(self, request):
        if request.headers.get('Host') != self.origin.removeprefix('http://'):
            raise web.HTTPForbidden()
        if request.method == 'GET':
            return web.Response(text=PHONE.read_text(), content_type='text/html',
                                headers={'Content-Security-Policy': "default-src 'none'; script-src 'unsafe-inline'; "
                                         "style-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'"})
        auth = request.headers.get('Authorization', '')
        if (request.headers.get('Origin') != self.origin or request.content_type != 'application/json'
                or not auth.isascii() or not secrets.compare_digest(auth, 'Bearer ' + self.secret)):
            raise web.HTTPForbidden()
        try:
            data = await request.json()
        except ValueError:
            raise web.HTTPBadRequest() from None
        if not isinstance(data, dict):
            raise web.HTTPBadRequest()
        return web.json_response(self.dispatch(data))

    def dispatch(self, data):
        """Only act on the exact visit and on-screen revision the phone saw."""
        app, peer = self.station.live_app, self.station.visit
        action = data.get('action')
        settings = app.agent_settings
        if action == 'agents':
            # This is a receiver preference, independent of the current visitor.
            mode = data.get('mode')
            if (not settings or set(data) != {'action', 'mode'} or
                    not isinstance(mode, str) or mode not in LABELS):
                raise web.HTTPBadRequest()
            try:
                settings.save(mode)
            except OSError:
                raise web.HTTPServiceUnavailable() from None
            log('PHONE', 'Next visitor · ' + LABELS[mode])
            return dict(ok=True)
        if set(data) - {'action', 'target', 'hint'}:
            raise web.HTTPBadRequest()
        if action not in ('status', 'hint', 'correct', 'incorrect', 'wipe'):
            raise web.HTTPBadRequest()
        team = dict(nextMode=settings.read()) if settings and action == 'status' else {}
        with app.lock:
            if (not peer or not peer.started or peer.done.is_set() or app.owner != peer.display
                    or peer.frames.paused or time.monotonic() - peer.last_ping > 2):
                if action != 'status':
                    raise web.HTTPConflict()
                return dict(stage='Waiting for iPad', **team)
            run = app.current
            with (run.lock if run else app.lock):
                if run and (run.cancel.is_set() or run.hidden or not run.consent.get('publicReveal')):
                    if action != 'status':
                        raise web.HTTPConflict()
                    return dict(stage='Waiting for visitor', **team)
                current = f'{run.id}.{run.revision}' if run else peer.display
                active = bool(run and run.phase not in ('retrying', 'exhausted', 'blocked'))
                painted = bool(active and run.name and run.research and not run.research.closed.is_set()
                               and run.painted_ms is not None and (not run.revision or
                               'nameUpdatedPainted' in run.timings))
                target = f'{current}.{self.serial}.{int(painted)}'
                if action == 'status':
                    if run and settings:
                        team['activeMode'] = run.agent_mode
                    stage = ('Looking for another match' if painted and run.frozen else
                             'Confirmed' if painted and run.confirmed else
                             'Name on screen' if painted else 'Searching' if active else
                             'Waiting for next photo' if run and run.phase == 'retrying' else
                             'Search stopped' if run and run.phase == 'blocked' else 'Waiting for visitor')
                    return dict(stage=stage, target=target, vote=painted, hint=active,
                                attempt=app.attempt if run else 0, number=peer.visit_count, **team)
                if data.get('target') != target or peer.retry.reset.is_set():
                    raise web.HTTPConflict()
                if action == 'wipe':
                    peer.retry.reset.set()
                    if run:
                        run.history = None
                        app.end(run)
                    app.fresh_start = True
                    peer.last_visit = peer.last_outcome = None
                    peer.frames.failed_visit = False
                    peer.force_blank = True
                    app.camera_phase = 'position'
                else:
                    if not active or (action != 'hint' and not painted):
                        raise web.HTTPConflict()
                    if action == 'hint':
                        text = data.get('hint')
                        if not isinstance(text, str) or not allowed(space(text), 120):
                            raise web.HTTPBadRequest()
                        if time.monotonic() - self.last_hint < 2:
                            raise web.HTTPTooManyRequests()
                        self.last_hint = time.monotonic()
                        run.hint = space(text)
                    if run.research:
                        run.research.guide(action)
                    run.notify()
                self.serial += 1
                log('PHONE', dict(correct='Current result locked.', incorrect='Checking other credits.',
                                  hint='Search guidance received.', wipe='Cleared. Waiting for a fresh frame.')[action])
                return dict(ok=True)
