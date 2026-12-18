"""Display state machine: idle -> searching -> ready -> shown -> cleared.

A result (and the profile text shown with it) is only ever read for the subject
currently in front, keyed by inputId, so a late result for someone else can never
display. Text appears only after `dwell` seconds of continuous presence. If the worker
heartbeat goes stale the phase is 'fallback' (the page plays its artwork loop).

The profile is the name and lines a participant chose to have displayed. It is supplied
at check-in and stored in <state>/profiles/<inputId>.json; forget() deletes it.
"""

import json
from pathlib import Path
import re
import threading
import time

from mirror_queue import put_json

ID_RE = re.compile(r'^[0-9a-f]{64}$')
MAX_NAME = 80
MAX_FACTS = 200
MAX_FACT_LEN = 300


def check_id(input_id):
    if not isinstance(input_id, str) or not ID_RE.match(input_id):
        raise ValueError('inputId must be 64 lowercase hex characters')
    return input_id


def clean_profile(obj):
    if not isinstance(obj, dict):
        raise ValueError('profile must be an object with "name" and "facts"')
    name, facts = obj.get('name'), obj.get('facts', [])
    if not isinstance(name, str) or not name.strip() or len(name) > MAX_NAME:
        raise ValueError(f'profile name must be 1-{MAX_NAME} characters')
    if not isinstance(facts, list) or len(facts) > MAX_FACTS:
        raise ValueError(f'profile facts must be a list of at most {MAX_FACTS} lines')
    if any(not isinstance(f, str) or len(f) > MAX_FACT_LEN for f in facts):
        raise ValueError(f'each fact must be text of at most {MAX_FACT_LEN} characters')
    return {'name': ' '.join(name.split()),
            'facts': [' '.join(f.split()) for f in facts if f.strip()]}


class Presenter:
    def __init__(self, state_dir, clock=time.time, dwell=2.5, stale_after=10.0,
                 presence_file=None, presence_stale_after=3.0):
        self.state_dir = Path(state_dir)
        self.clock = clock
        self.dwell = dwell
        self.stale_after = stale_after
        self.subject = None
        self.since = None
        self.lock = threading.Lock()
        self.presence_file = Path(presence_file) if presence_file else None
        self.presence_stale_after = presence_stale_after
        self.capture_id = None

    def _presence(self):
        if not self.presence_file:
            return None
        try:
            data = json.loads(self.presence_file.read_text('utf-8'))
            age = self.clock() - float(data['ts'])
            if (data.get('occupied') is True and isinstance(data.get('captureId'), str)
                    and data['captureId'] and -1 <= age <= self.presence_stale_after):
                return data
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            pass
        return None

    def _path(self, kind, input_id):
        return self.state_dir / kind / f'{input_id}.json'

    def present(self, input_id, profile=None):
        check_id(input_id)
        presence = self._presence()
        if self.presence_file and presence is None:
            raise ValueError('no stable captured visitor is currently in frame')
        if profile is not None:
            cleaned = clean_profile(profile)
            self._path('profiles', input_id).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            put_json(self._path('profiles', input_id), cleaned)
        with self.lock:
            new_capture_id = presence['captureId'] if presence else None
            if self.subject != input_id or self.capture_id != new_capture_id:
                self.subject = input_id
                self.since = self.clock()
            self.capture_id = new_capture_id

    def leave(self):
        with self.lock:
            self.subject = None
            self.since = None
            self.capture_id = None

    def update_profile(self, input_id, profile):
        """Replace approved display text only for the still-current participant."""
        check_id(input_id)
        cleaned = clean_profile(profile)
        with self.lock:
            if self.subject != input_id:
                raise ValueError('participant is no longer in front')
            self._path('profiles', input_id).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            put_json(self._path('profiles', input_id), cleaned)

    def forget(self, input_id):
        """Withdraw: delete this participant's profile and result, and clear the display."""
        check_id(input_id)
        with self.lock:
            if self.subject == input_id:
                self.subject = None
                self.since = None
        for kind in ('profiles', 'results'):
            self._path(kind, input_id).unlink(missing_ok=True)

    def _read(self, kind, input_id):
        try:
            data = json.loads(self._path(kind, input_id).read_text('utf-8'))
        except (FileNotFoundError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def _worker_alive(self):
        try:
            ts = json.loads((self.state_dir / 'status.json').read_text('utf-8'))['ts']
            return self.clock() - float(ts) < self.stale_after
        except (FileNotFoundError, ValueError, KeyError, TypeError):
            return False

    def snapshot(self):
        with self.lock:
            if self.subject and self.presence_file:
                presence = self._presence()
                if presence is None or presence['captureId'] != self.capture_id:
                    # Clearing the screen never deletes retained profiles or images.
                    self.subject = None
                    self.since = None
                    self.capture_id = None
            subject, since = self.subject, self.since
        alive = self._worker_alive()
        result = self._read('results', subject) if subject else None
        if result is not None and result.get('inputId') != subject:
            result = None
        if subject and result is not None:
            if self.clock() - since >= self.dwell:
                snap = {'phase': 'shown', 'workerAlive': alive, 'result': result}
                profile = self._read('profiles', subject)
                if profile is not None:
                    snap['profile'] = profile
                return snap
            return {'phase': 'ready', 'workerAlive': alive}
        if not alive:
            return {'phase': 'fallback', 'workerAlive': False}
        return {'phase': 'searching' if subject else 'idle', 'workerAlive': True}
