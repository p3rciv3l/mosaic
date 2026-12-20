"""Switch the local search implementation at visitor boundaries, leaving WebRTC running."""
import asyncio
import builtins
import hashlib
import http.client
import inspect
from pathlib import Path
import subprocess
import sys
from types import ModuleType, SimpleNamespace

from aiohttp import web

ROOT = Path(__file__).resolve().parent
MODULES = ('reveal_codex', 'reveal_sources', 'reveal_research', 'mirror_lens', 'mirror_playwright')
FILES = tuple(name + '.py' for name in MODULES) + ('read_report_link.js',)
FIXED = ('mirror_update.py', 'mirror_ipad.py', 'mirror_reveal.py', 'mirror_foreground.py',
         'mirror_live.py', 'mirror_capture.py', 'mirror_presence.py', 'mirror_desktop.py',
         'mirror_download.py', 'mirror_uploads.py', 'mirror_parallel.py', 'mirror_control.py',
         'mirror_agents.py', 'pyproject.toml', 'uv.lock')


def read(root, files):
    snapshot = {}
    for name in files:
        path = root / name
        if path.is_symlink() or not path.is_file():
            raise ValueError('Expected a regular local file: ' + name)
        snapshot[name] = path.read_bytes()
    return snapshot


def digest(files):
    return hashlib.sha256(b''.join(hashlib.sha256(data).digest() for data in files.values())).hexdigest()


def load(root, source):
    """Give each revision its own module globals. Never reload the active modules in place."""
    from reveal_codex import JobError
    from reveal_sources import NoSources
    modules = {}

    def local_import(name, globals=None, locals=None, fromlist=(), level=0):
        if not level and name in modules:
            return modules[name]
        return builtins.__import__(name, globals, locals, fromlist, level)

    for name in MODULES:
        filename = name + '.py'
        module = ModuleType(name)
        module.__file__ = str(root / filename)
        module.__builtins__ = dict(vars(builtins), __import__=local_import)
        exec(compile(source[filename], module.__file__, 'exec'), vars(module))
        # Exceptions cross the boundary to the persistent receiver and Chrome driver.
        if name == 'reveal_codex':
            module.JobError = JobError
        if name == 'reveal_sources':
            module.NoSources = NoSources
        modules[name] = module
    browser = modules['mirror_playwright']
    browser.READ_LINK = source['read_report_link.js'].decode()
    research = modules['reveal_research']
    build = SimpleNamespace(Visit=research.Visit, Research=research.Research,
                            parallel_search=modules['mirror_lens'].parallel_search,
                            read_report=modules['reveal_sources'].read_report,
                            run_search=browser.run_search, search_lens=browser.search_lens)
    visit = build.Visit()
    try:
        if not hasattr(visit, 'frames') or not hasattr(visit, 'hint') or not callable(build.Research.guide):
            raise ValueError('Visit controls changed')
        inspect.signature(build.Research.begin).bind(None, [], early=True)
        inspect.signature(build.run_search).bind(None, visit, None, None, None, validate=None)
        inspect.signature(build.search_lens).bind(None, None, None)
        inspect.signature(build.parallel_search).bind(None, None, visit, None)
        modules['reveal_sources'].warm_reader()
    finally:
        visit.stop()
    return build


class Updates:
    def __init__(self, app, port, root=ROOT):
        self.app, self.port, self.root = app, port, root
        self.version = digest(read(root, FILES))
        self.fixed = digest(read(root, FIXED))
        self.previous = None
        self.lock = asyncio.Lock()

    def prepare(self, expected):
        if digest(read(self.root, FIXED)) != self.fixed:
            raise ValueError('Receiver or tracking files changed. Restart to load them.')
        sources = read(self.root, FILES)
        if digest(sources) != expected:
            raise ValueError('Files changed during the check. Run update again.')
        if expected == self.version:
            return None
        return load(self.root, sources)

    async def handle(self, request):
        if (request.remote != '127.0.0.1' or request.host != f'127.0.0.1:{self.port}'
                or 'Origin' in request.headers or request.can_read_body or request.query):
            raise web.HTTPForbidden()
        expected = request.headers.get('X-Mosaic-Update', '')
        if expected != 'rollback' and (len(expected) != 64 or not all(c in '0123456789abcdef' for c in expected)):
            raise web.HTTPBadRequest()
        async with self.lock:
            if expected == 'rollback':
                if self.previous is None:
                    raise web.HTTPConflict(text='No previous build in this session.')
                version, build = self.previous
            else:
                try:
                    build = await asyncio.to_thread(self.prepare, expected)
                except (Exception, SystemExit) as exc:
                    detail = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
                    raise web.HTTPConflict(text=f'Update rejected. Current code unchanged. {detail}') from None
                if build is None:
                    return web.Response(text='Search code already current. ' + self.version[:12])
                version = expected
            with self.app.lock:
                self.previous = self.version, self.app.search_build
                self.version, self.app.search_build = version, build
            message = f'Search build {version[:12]} applies to the next visitor. Current visits keep their version.'
            print('UPDATE  ' + message, flush=True)
            return web.Response(text=message)


def command(action, port):
    expected = 'rollback'
    if action == 'update':
        expected = digest(read(ROOT, FILES))
        subprocess.run([sys.executable, '-B', '-m', 'unittest', '-b', 'test_astra', 'test_lens',
                        'test_source_recovery', 'test_session_browser', 'test_early_search',
                        'test_control', 'test_agents', 'test_update'], cwd=ROOT, check=True)
    conn = http.client.HTTPConnection('127.0.0.1', int(port), timeout=15)
    try:
        conn.request('POST', '/_update', headers={'X-Mosaic-Update': expected})
        response = conn.getresponse()
        if response.status == 404:
            raise SystemExit('This receiver predates live updates. Restart and pair once when ready.')
        text = response.read().decode()
        if response.status != 200:
            raise SystemExit(text)
        print(text)
    finally:
        conn.close()


if __name__ == '__main__':
    try:
        command(*sys.argv[1:])
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        raise SystemExit(f'Update failed. {exc}') from None
