#!/usr/bin/env python3
"""Offline queue and JSON handoff for the mirror.

Extended from mirror_search.py. No network, no face detection, no face matching:
the default search is a mock. Inputs are test images or photos a participant
supplied after opting in.

Changes from the original:
  * strict image validation (PNG IHDR/IEND, JPEG SOI/EOI) so truncated files are caught
  * a file still being written is retried, never quarantined (TransientInput + settle time)
  * corrupt inputs are quarantined to <state>/quarantine/ with a reason file
  * scan_once() split out of watch() so the lanes are testable with a fake clock
  * status.json heartbeat so the display can fall back to artwork if the worker dies
  * search backend is a parameter (default: mock_search)
"""

import argparse
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import random
import sys
import tempfile
import time

MIN_GAP = 9.0
AMBIENT_RANGE = (25.0, 35.0)
SUFFIXES = {'.jpg', '.jpeg', '.png'}
MAX_IMAGE_BYTES = 32 * 1024 * 1024
SETTLE_SECONDS = 0.5
PNG_SIG = b'\x89PNG\r\n\x1a\n'
PNG_END = b'\x00\x00\x00\x00IEND\xaeB`\x82'


class TransientInput(ValueError):
    """The file may still be changing. Retry later; do not quarantine."""


def put_json(path, value, durable=True):
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent,
                                         prefix='.tmp-', delete=False) as stream:
            tmp = Path(stream.name)
            json.dump(value, stream, separators=(',', ':'), allow_nan=False)
            stream.write('\n')
            stream.flush()
            if durable:
                os.fsync(stream.fileno())
        os.replace(tmp, path)
        if durable:
            directory = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def sha256_image(path):
    suffix = path.suffix.lower()
    if suffix not in SUFFIXES or path.is_symlink() or not path.is_file():
        raise ValueError('expected a regular .jpg, .jpeg, or .png file')
    with path.open('rb') as stream:
        before = os.fstat(stream.fileno())
        head = stream.read(16)
        if suffix == '.png':
            if head[:8] != PNG_SIG or head[12:16] != b'IHDR':
                raise ValueError('incorrect PNG header')
        elif not head.startswith(b'\xff\xd8\xff'):
            raise ValueError('incorrect JPEG signature')
        stream.seek(0)
        digest = hashlib.sha256()
        total = 0
        tail = b''
        while chunk := stream.read(65536):
            total += len(chunk)
            if total > MAX_IMAGE_BYTES:
                raise ValueError('image exceeds 32 MiB')
            digest.update(chunk)
            tail = (tail + chunk)[-16:]
        after = os.fstat(stream.fileno())
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise TransientInput('image changed while it was being read')
    if suffix == '.png':
        if not tail.endswith(PNG_END):
            raise ValueError('truncated PNG (no IEND)')
    elif not tail.rstrip(b'\x00').endswith(b'\xff\xd9'):
        raise ValueError('truncated JPEG (no EOI)')
    return digest.hexdigest()


def mock_search(sample_id):
    return {
        'mock': True,
        'inputId': sample_id,
        'matches': [{
            'sourceUrl': 'https://example.invalid/mirror-demo',
            'thumbnailUrl': 'https://example.invalid/mirror-demo.png',
            'similarity': 0.93,
            'quality': 0.88,
            'faceHash': 'mock-face-001',
            'groupId': 'mock-group-001',
        }],
    }


class Queue:
    def __init__(self, root, clock=time.time, sleep=time.sleep, draw=random.uniform,
                 search=mock_search, emit=None):
        self.root = root
        self.results = root / 'results'
        self.results.mkdir(mode=0o700, exist_ok=True)
        self.checkpoint = root / 'checkpoint.json'
        self.clock = clock
        self.sleep = sleep
        self.draw = draw
        self.search = search
        self.emit = emit or (lambda result: print(
            json.dumps(result, separators=(',', ':')), flush=True))
        self.processed = 0
        try:
            self.state = json.loads(self.checkpoint.read_text(encoding='utf-8'))
        except FileNotFoundError:
            self.state = {'lastStart': None, 'nextAmbientStart': None}
        for key in ('lastStart', 'nextAmbientStart'):
            if self.state[key] is not None and (
                not isinstance(self.state[key], (int, float)) or not math.isfinite(self.state[key])
            ):
                raise ValueError('invalid checkpoint timestamps')

    def remaining(self, priority):
        deadlines = [self.clock()]
        if self.state['lastStart'] is not None:
            deadlines.append(self.state['lastStart'] + MIN_GAP)
        if not priority and self.state['nextAmbientStart'] is not None:
            deadlines.append(self.state['nextAmbientStart'])
        return max(0, max(deadlines) - self.clock())

    def process(self, path, priority):
        sample_id = sha256_image(path)
        dest = self.results / (sample_id + '.json')
        if dest.exists():
            return False
        while (remaining := self.remaining(priority)) > 0:
            self.sleep(min(remaining, 30))
        now = self.clock()
        self.state['lastStart'] = now
        if not priority:
            self.state['nextAmbientStart'] = now + self.draw(*AMBIENT_RANGE)
        put_json(self.checkpoint, self.state)
        result = self.search(sample_id)
        put_json(dest, result)
        self.processed += 1
        self.emit(result)
        return True

    def quarantine(self, path, reason):
        qdir = self.root / 'quarantine'
        qdir.mkdir(mode=0o700, exist_ok=True)
        dest = qdir / f'{int(self.clock() * 1000)}-{path.name}'
        try:
            os.replace(path, dest)
            put_json(dest.with_name(dest.name + '.reason.json'), {'reason': reason})
        except OSError as exc:
            print(f'Could not quarantine {path.name!r}: {exc}', file=sys.stderr)

    def heartbeat(self):
        put_json(self.root / 'status.json', {
            'ts': time.time(),
            'pid': os.getpid(),
            'lastStart': self.state['lastStart'],
            'nextAmbientStart': self.state['nextAmbientStart'],
            'processed': self.processed,
        }, durable=False)


def scan_once(lanes, queue, scanned, settle=SETTLE_SECONDS):
    """One pass over the lanes (priority first). Returns the number of searches run."""
    ran = 0
    current = set()
    for priority, lane in lanes:
        found = []
        for path in lane.iterdir():
            if path.suffix.lower() not in SUFFIXES or path.is_symlink():
                continue
            try:
                stat = path.stat()
                if path.is_file():
                    current.add(path)
                    found.append((stat.st_mtime_ns, path.name, stat.st_size, path))
            except FileNotFoundError:
                continue
        for mtime, _, size, path in sorted(found):
            if queue.remaining(priority) > 0:
                break
            if scanned.get(path) == (mtime, size):
                continue
            if settle and time.time() - mtime / 1e9 < settle:
                continue  # may still be written; look again next pass
            try:
                ran += bool(queue.process(path, priority))
            except TransientInput as exc:
                print(f'Input busy, will retry ({path.name!r}): {exc}', file=sys.stderr)
                continue
            except FileNotFoundError as exc:
                print(f'Input vanished ({path.name!r}): {exc}', file=sys.stderr)
            except ValueError as exc:
                print(f'Input quarantined ({path.name!r}): {exc}', file=sys.stderr)
                queue.quarantine(path, str(exc))
            scanned[path] = (mtime, size)
    for stale in [p for p in scanned if p not in current]:
        del scanned[stale]
    return ran


def watch(directory, priority_inbox, queue):
    lanes = [(True, priority_inbox), (False, directory)] if priority_inbox else [(False, directory)]
    for _, lane in lanes:
        lane.mkdir(mode=0o700, parents=True, exist_ok=True)
    scanned = {}
    last_beat = 0.0
    while True:
        scan_once(lanes, queue, scanned)
        if time.time() - last_beat >= 1.0:
            queue.heartbeat()
            last_beat = time.time()
        time.sleep(0.25)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('image', type=Path, nargs='?')
    parser.add_argument('--watch', type=Path, nargs='?', const=Path('incoming'))
    parser.add_argument('--priority-inbox', type=Path, help='second watch folder for priority images')
    parser.add_argument('--state-dir', type=Path, default=Path('.mirror-demo'))
    parser.add_argument('--priority', action='store_true',
                        help='skip the ambient wait, never the 9-second floor')
    parser.add_argument('--demo-only', action='store_true',
                        help='confirm that inputs are test images or opt-in participant photos, and the '
                             'watcher is not connected to a camera capturing passersby')
    args = parser.parse_args()
    if (args.image is None) == (args.watch is None):
        parser.error('choose one image or --watch [DIRECTORY]')
    if args.watch is not None and args.priority:
        parser.error('--priority requires a single image')
    if args.priority_inbox is not None and (
            args.watch is None or args.watch.resolve() == args.priority_inbox.resolve()):
        parser.error('--priority-inbox requires a different --watch folder')
    if not args.demo_only:
        parser.error('--demo-only is required; use synthetic images or images supplied by a person '
                     'who opted in')
    try:
        root = args.state_dir
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (root / '.lock').open('a', encoding='utf-8') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                print('Another demo process is using this state directory. Stop it first.', file=sys.stderr)
                return 2
            queue = Queue(root)
            if args.watch is not None:
                watch(args.watch, args.priority_inbox, queue)
            elif not queue.process(args.image, args.priority):
                print('Already processed. See the saved JSON in results/.', file=sys.stderr)
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f'Demo stopped: {exc}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
