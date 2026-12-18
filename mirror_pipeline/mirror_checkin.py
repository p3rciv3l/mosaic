#!/usr/bin/env python3
"""Opt-in check-in: a participant supplies a photo (or presses a trigger to take one).

  mirror_checkin.py photo.png --profile me.json
  mirror_checkin.py photo.png --name "Sample Person" --fact "First line" --fact "Second line"
  mirror_checkin.py --camera --profile me.json     # one frame, only when this command is run
  mirror_checkin.py --forget <inputId>             # participant withdraws: delete their data

Copies the photo atomically into the priority inbox, then tells the display who is in
front and what they chose to have shown (profile: {"name": ..., "facts": [...]}).
There is no face detection and no background capture: nothing is captured unless a
person runs this on purpose. For a show, mirror_station.py wraps this in a one-key loop.
"""

import argparse
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import urllib.error
import urllib.request

from mirror_queue import sha256_image
from mirror_state import check_id, clean_profile

DEFAULT_SERVER = 'http://127.0.0.1:8877'
DEFAULT_INBOX = Path('priority-incoming')


class CheckinError(Exception):
    """Something the operator can fix: bad photo, camera unavailable, display not running."""


def grab_camera_frame(dest, device=0, warmup=15):
    """Save one frame from the camera to `dest`. The first frames are dark, so skip them."""
    try:
        import cv2
    except ImportError:
        raise CheckinError('camera capture needs OpenCV: run `uv sync` in this folder') from None
    capture = cv2.VideoCapture(device)
    try:
        if not capture.isOpened():
            raise CheckinError('camera not available. On macOS, allow the terminal app under '
                               'System Settings > Privacy & Security > Camera, then try again')
        frame = None
        for _ in range(warmup):
            ok, latest = capture.read()
            if ok:
                frame = latest
        if frame is None:
            raise CheckinError('camera opened but returned no frame')
        if not cv2.imwrite(str(dest), frame, [cv2.IMWRITE_JPEG_QUALITY, 92]):
            raise CheckinError(f'could not write the frame to {dest}')
    finally:
        capture.release()


def post(server, path, payload=None):
    req = urllib.request.Request(server + path, method='POST',
                                 data=json.dumps(payload or {}).encode(),
                                 headers={'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            resp.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode('utf-8', 'replace')
        raise CheckinError(f'display refused {path}: {exc.code} {detail}') from None
    except urllib.error.URLError as exc:
        raise CheckinError(f'display not reachable at {server}: {exc.reason}') from None


def check_in(photo, profile=None, inbox=DEFAULT_INBOX, server=DEFAULT_SERVER, send=post):
    """Queue `photo` and tell the display this person is in front. Returns the inputId."""
    try:
        if profile is not None:
            profile = clean_profile(profile)
        input_id = sha256_image(photo)  # validates the file too
        inbox.mkdir(mode=0o700, parents=True, exist_ok=True)
        final = inbox / f'checkin-{input_id[:12]}{photo.suffix.lower()}'
        staging = inbox / f'.tmp-checkin-{input_id[:12]}'
        shutil.copyfile(photo, staging)
        os.replace(staging, final)  # atomic: the watcher never sees a half-written file
    except (ValueError, OSError) as exc:
        raise CheckinError(str(exc)) from None
    payload = {'inputId': input_id}
    if profile is not None:
        payload['profile'] = profile
    send(server, '/presence', payload)
    return input_id


def forget(input_id, inbox=DEFAULT_INBOX, server=DEFAULT_SERVER, send=post):
    """Delete this participant's inbox photo, stored profile and result."""
    try:
        check_id(input_id)
    except ValueError as exc:
        raise CheckinError(str(exc)) from None
    for leftover in inbox.glob(f'checkin-{input_id[:12]}.*'):
        leftover.unlink()
    send(server, '/forget', {'inputId': input_id})


def load_profile(args, parser):
    if args.profile is not None:
        if args.name is not None or args.fact:
            parser.error('use --profile or --name/--fact, not both')
        return json.loads(args.profile.read_text(encoding='utf-8'))
    if args.name is not None:
        return {'name': args.name, 'facts': args.fact}
    if args.fact:
        parser.error('--fact needs --name')
    return None


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('photo', type=Path, nargs='?')
    parser.add_argument('--camera', action='store_true', help='take one frame now (participant-triggered)')
    parser.add_argument('--forget', metavar='INPUT_ID',
                        help="delete this participant's photo, profile and result")
    parser.add_argument('--profile', type=Path, help='JSON file: {"name": "...", "facts": ["...", ...]}')
    parser.add_argument('--name', help='name to show (instead of --profile)')
    parser.add_argument('--fact', action='append', default=[], help='a line to show; repeat for more')
    parser.add_argument('--inbox', type=Path, default=DEFAULT_INBOX)
    parser.add_argument('--server', default=DEFAULT_SERVER)
    args = parser.parse_args()
    if sum([args.photo is not None, args.camera, args.forget is not None]) != 1:
        parser.error('give exactly one of: a photo path, --camera, or --forget INPUT_ID')

    try:
        if args.forget is not None:
            forget(args.forget, args.inbox, args.server)
            print(f'forgot {args.forget}', file=sys.stderr)
            return 0
        profile = load_profile(args, parser)
        with tempfile.TemporaryDirectory() as scratch:
            photo = args.photo
            if args.camera:
                photo = Path(scratch) / 'frame.jpg'
                grab_camera_frame(photo)
            print(check_in(photo, profile, args.inbox, args.server))
    except (CheckinError, ValueError, OSError) as exc:
        raise SystemExit(f'Check-in failed: {exc}') from None
    return 0


if __name__ == '__main__':
    sys.exit(main())
