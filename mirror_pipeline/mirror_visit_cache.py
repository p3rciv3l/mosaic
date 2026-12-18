#!/usr/bin/env python3
"""Small retained profile/history store, keyed by a participant-supplied return ID."""

import argparse
from datetime import datetime, timezone
import fcntl
import hashlib
import json
from pathlib import Path
import sys
import uuid

from mirror_queue import put_json
from mirror_state import clean_profile


class VisitCache:
    def __init__(self, root=Path('session-cache')):
        self.root = Path(root)

    def folder(self, participant_id):
        if not isinstance(participant_id, str) or not participant_id.strip():
            raise ValueError('participant ID cannot be empty')
        return self.root / hashlib.sha256(participant_id.encode()).hexdigest()

    def save(self, participant_id, profile, research=None, capture=None):
        profile = clean_profile(profile)
        folder = self.folder(participant_id)
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        history = folder / 'history'
        history.mkdir(exist_ok=True, mode=0o700)
        record = {
            'schemaVersion': 1, 'participantId': participant_id,
            'savedAt': datetime.now(timezone.utc).isoformat(),
            'profile': profile, 'research': research, 'capture': capture,
        }
        with (folder / '.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            # Immutable records are authoritative; no stale latest pointer after a crash.
            name = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ-') + uuid.uuid4().hex + '.json'
            put_json(history / name, record)
        return record

    def history(self, participant_id):
        return [json.loads(p.read_text('utf-8'))
                for p in sorted((self.folder(participant_id) / 'history').glob('*.json'))]

    def latest(self, participant_id):
        paths = sorted((self.folder(participant_id) / 'history').glob('*.json'))
        if not paths:
            raise ValueError('no cached profile for that participant ID')
        return json.loads(paths[-1].read_text('utf-8'))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path('session-cache'))
    sub = parser.add_subparsers(dest='command', required=True)
    save = sub.add_parser('save', help='append approved profile and optional research/capture metadata')
    save.add_argument('participant_id')
    save.add_argument('--profile', type=Path, required=True)
    save.add_argument('--research', type=Path, help='full sourced research JSON to retain for next time')
    save.add_argument('--capture', type=Path, help='saved capture manifest to associate with this visit')
    get = sub.add_parser('get', help='read the latest cached result; no search')
    get.add_argument('participant_id')
    get.add_argument('--profile-only', action='store_true')
    history = sub.add_parser('history', help='all prior saved research and profiles for this return ID')
    history.add_argument('participant_id')
    args = parser.parse_args(argv)
    cache = VisitCache(args.root)
    try:
        if args.command == 'save':
            profile = json.loads(args.profile.read_text('utf-8'))
            research = json.loads(args.research.read_text('utf-8')) if args.research else None
            capture = None
            if args.capture:
                manifest = json.loads(args.capture.read_text('utf-8'))
                capture = {'captureId': manifest['captureId'], 'manifest': str(args.capture.resolve())}
            result = cache.save(args.participant_id, profile, research, capture)
        elif args.command == 'get':
            result = cache.latest(args.participant_id)
            if args.profile_only:
                result = result['profile']
        else:
            result = cache.history(args.participant_id)
        print(json.dumps(result, indent=2))
    except (OSError, ValueError, KeyError) as exc:
        print(f'Cache error: {exc}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
