#!/usr/bin/env python3
"""Localhost display page for the mirror. Binds 127.0.0.1 only, serves no files from disk.

  GET  /          the page (artwork loop until someone checks in and dwells)
  GET  /state     {"phase": ..., "result": ...}
  POST /presence  {"inputId": "<64 hex>", "profile": {"name": ..., "facts": [...]}}
                  participant checked in and is in front; profile is optional
  POST /leave     participant left (also: press Escape on the page)
  POST /forget    {"inputId": "<64 hex>"}   delete that participant's profile and result

If the participant supplied a profile, the page shows their name and lines. Otherwise a
mock result is labelled as demo data. Text is inserted with textContent only.
"""

import argparse
import contextlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
from urllib.parse import urlparse

from mirror_state import Presenter
from mirror_tracking import FaceTracker

MAX_BODY = 128 * 1024  # a full profile (200 lines x 300 chars) fits

PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>mirror</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
  html, body { margin: 0; height: 100%; background: #07070a; color: #f2efe8;
    font-family: -apple-system, "Helvetica Neue", sans-serif; overflow: hidden; }
  #art { position: fixed; inset: 0; opacity: 1; transition: opacity 1.2s;
    background: radial-gradient(circle at 30% 40%, #3a2a1a, transparent 55%),
                radial-gradient(circle at 70% 60%, #1a2a3a, transparent 55%), #07070a;
    background-size: 160% 160%; animation: drift 24s ease-in-out infinite alternate; }
  @keyframes drift { from { background-position: 0% 0%; } to { background-position: 100% 100%; } }
  body[data-phase="shown"] #art { opacity: 0.08; }
  #out { position: fixed; inset: 0; display: flex; flex-direction: column;
    align-items: center; justify-content: center; gap: 1.2rem; text-align: center; padding: 8vw; }
  #out .tag { font-size: 1.1rem; letter-spacing: .3em; text-transform: uppercase; color: #c9a86a; }
  #out .big { font-size: clamp(2rem, 6vw, 4.5rem); line-height: 1.15; }
  #out .small { font-size: 1.2rem; color: #9a968c; }
  /* Participant profile: name on top, lines below. Everything wraps inside the padding,
     so nothing runs off the sides; extra lines clip at the bottom. */
  #out.profile { justify-content: flex-start; align-items: flex-start; text-align: left;
    gap: .5rem; overflow: hidden; }
  #out .name { font-size: clamp(3rem, 11vw, 8rem); font-weight: 700; letter-spacing: -0.05em;
    line-height: .95; color: #fff; overflow-wrap: anywhere; margin-bottom: 1.2rem; }
  #out .fact { font-size: clamp(1.1rem, 2.6vw, 2rem); line-height: 1.1; color: #ff1414;
    overflow-wrap: anywhere; }
  /* Long profiles sink into the dark at the bottom instead of being cut mid-line. */
  #fade { position: fixed; left: 0; right: 0; bottom: 0; height: 24vh; pointer-events: none;
    background: linear-gradient(to bottom, rgba(7, 7, 10, 0), #07070a 85%);
    opacity: 0; transition: opacity .6s; }
  body[data-phase="shown"] #fade { opacity: 1; }
</style></head>
<body data-phase="idle">
<div id="art"></div><div id="out"></div><div id="fade"></div>
<script>
const out = document.getElementById('out');
let fails = 0;
function line(cls, text) {
  const d = document.createElement('div');
  d.className = cls; d.textContent = text;
  out.appendChild(d);
}
function render(s) {
  document.body.dataset.phase = s.phase;
  out.textContent = ''; out.className = '';
  if (s.phase === 'searching') { line('small', 'searching\\u2026'); return; }
  if (s.phase !== 'shown' || !s.result) return;
  const p = s.profile;
  if (p && typeof p.name === 'string') {
    out.className = 'profile';
    line('name', p.name);
    (Array.isArray(p.facts) ? p.facts : []).forEach(f => line('fact', String(f)));
    return;
  }
  const r = s.result, m = (r.matches || [])[0];
  if (r.mock) line('tag', 'demo result \\u00b7 mock data');
  if (!m) { line('big', 'no match'); return; }
  let host = '';
  try { host = new URL(m.sourceUrl).hostname; } catch (e) { host = String(m.sourceUrl); }
  line('big', host);
  line('small', 'similarity ' + m.similarity + ' \\u00b7 quality ' + m.quality);
}
async function tick() {
  try {
    const res = await fetch('/state', { cache: 'no-store' });
    render(await res.json()); fails = 0;
  } catch (e) { if (++fails >= 3) render({ phase: 'fallback' }); }
}
addEventListener('keydown', e => { if (e.key === 'Escape') fetch('/leave', { method: 'POST' }); });
setInterval(tick, 500); tick();
</script><script src="/overlay.js"></script></body></html>
"""


def make_handler(presenter, allowed_hosts):
    tracker = FaceTracker()
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, code, body, ctype='application/json'):
            data = body if isinstance(body, bytes) else body.encode('utf-8')
            self.send_response(code)
            self.send_header('Content-Type', ctype + '; charset=utf-8')
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(data)

        def _host_ok(self):
            return self.headers.get('Host', '') in allowed_hosts

        def do_GET(self):
            if not self._host_ok():
                return self._send(403, '{"error":"bad host"}')
            path = urlparse(self.path).path
            if path == '/':
                return self._send(200, PAGE, 'text/html')
            if path == '/state':
                return self._send(200, json.dumps(presenter.snapshot()))
            if path == '/overlay.js':
                script = Path(__file__).with_name('static') / 'overlay.js'
                return self._send(200, script.read_text('utf-8'), 'application/javascript')
            self._send(404, '{"error":"not found"}')

        def do_POST(self):
            if not self._host_ok():
                return self._send(403, '{"error":"bad host"}')
            path = urlparse(self.path).path
            try:
                length = int(self.headers.get('Content-Length') or 0)
            except ValueError:
                return self._send(400, '{"error":"bad Content-Length"}')
            if length < 0 or length > MAX_BODY:
                self.close_connection = True
                return self._send(413, '{"error":"body too large"}')
            if path == '/track':
                try:
                    boxes = tracker.detect(self.rfile.read(length))
                    return self._send(200, json.dumps({'boxes': boxes}))
                except (ValueError, ImportError):
                    return self._send(400, '{"error":"tracking unavailable or invalid frame"}')
            try:
                body = json.loads(self.rfile.read(length) or b'{}')
                if not isinstance(body, dict):
                    raise ValueError('body must be a JSON object')
                if path == '/presence':
                    presenter.present(body.get('inputId'), body.get('profile'))
                elif path == '/leave':
                    presenter.leave()
                elif path == '/forget':
                    presenter.forget(body.get('inputId'))
                elif path == '/profile':
                    if body.get('approved') is not True:
                        raise ValueError('participant approval is required')
                    presenter.update_profile(body.get('inputId'), body.get('profile'))
                else:
                    return self._send(404, '{"error":"not found"}')
            except (ValueError, TypeError) as exc:
                return self._send(400, json.dumps({'error': str(exc)}))
            self._send(200, '{"ok":true}')

    return Handler


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--state-dir', type=Path, default=Path('.mirror-demo'))
    parser.add_argument('--port', type=int, default=8877)
    parser.add_argument('--dwell', type=float, default=2.5, help='seconds of presence before text shows')
    parser.add_argument('--presence-file', type=Path,
                        help='capture worker presence.json; clear on departure or stale heartbeat')
    args = parser.parse_args()
    presenter = Presenter(args.state_dir, dwell=args.dwell, presence_file=args.presence_file)
    hosts = {f'127.0.0.1:{args.port}', f'localhost:{args.port}'}
    try:
        server = ThreadingHTTPServer(('127.0.0.1', args.port), make_handler(presenter, hosts))
    except OSError as exc:
        print(f'Cannot start on port {args.port}: {exc.strerror}. Pick another with --port '
              f'(and pass the same one to mirror_checkin.py --server).', file=sys.stderr)
        return 1
    print(f'Mirror display on http://127.0.0.1:{args.port}/', file=sys.stderr)
    with contextlib.suppress(KeyboardInterrupt):
        server.serve_forever()
    return 0


if __name__ == '__main__':
    sys.exit(main())
