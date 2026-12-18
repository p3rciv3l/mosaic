#!/usr/bin/env python3
"""One-key check-in station for the show.

  mirror_station.py                # name search + one camera frame
  mirror_station.py --no-search    # lines typed by hand + one camera frame
  mirror_station.py --photo x.png  # use a fixed image instead of the camera (testing)

Per participant: Enter -> their name -> (optional) a web search they asked for -> they
drop any lines they don't want -> one camera frame -> shown on the mirror -> Enter when
they step away, which clears the mirror. Data is retained by default; use
--delete-on-leave to delete it. Nothing is captured or searched until a person asks here.
"""

import argparse
import contextlib
from pathlib import Path
import sys
import tempfile

from mirror_checkin import (
    DEFAULT_INBOX,
    DEFAULT_SERVER,
    CheckinError,
    check_in,
    forget,
    grab_camera_frame,
    post,
)
from mirror_profile_search import MODEL, SearchError, cost_line

CANCELLED = object()


class Station:
    """One participant at a time. Every side effect is injected, so the flow is testable."""

    def __init__(self, ask, say, capture, check_in, leave, forget, search=None, keep=True):
        self.ask = ask              # ask(prompt) -> str
        self.say = say              # say(text)
        self.capture = capture      # capture() -> context manager yielding a photo Path
        self.check_in = check_in    # check_in(photo, profile) -> inputId
        self.leave = leave          # leave()
        self.forget = forget        # forget(inputId)
        self.search = search        # search(name, hint) -> draft, or None for typed lines only
        self.keep = keep

    def typed_profile(self, name):
        self.say('Type the lines to show, one per line. Blank line to finish.')
        facts = []
        while line := self.ask('> ').strip():
            facts.append(line)
        return {'name': name, 'facts': facts}

    def ask_drops(self, count):
        while True:
            answer = self.ask('Lines to drop (like "2 5"), Enter keeps all, x cancels: ').strip().lower()
            if answer == 'x':
                return CANCELLED
            try:
                numbers = {int(token) for token in answer.replace(',', ' ').split()}
            except ValueError:
                self.say('Numbers only.')
                continue
            if all(1 <= number <= count for number in numbers):
                return numbers
            self.say(f'Use numbers from 1 to {count}.')

    def searched_profile(self, name):
        hint = self.ask('One detail to tell them apart (school, city, job): ').strip()
        agreed = self.ask(f'Did {name} ask for this search, and agree to see the result '
                          'on the mirror? [y/N] ')
        if agreed.strip().lower() != 'y':
            self.say('No search run.')
            return CANCELLED
        self.say('Searching. This can take a minute...')
        try:
            draft = self.search(name, hint)
        except SearchError as exc:
            self.say(f'Search failed: {exc}')
            return self.typed_profile(name)
        if 'usage' in draft:
            self.say(cost_line(draft['usage']))
        if not draft['facts']:
            self.say(f"Nothing could be tied to them. {draft['note']}".strip())
            return self.typed_profile(name)
        self.say(f"\n{draft['name']}")
        if not draft['confident']:
            self.say(f"NOT SURE this is the right person. {draft['note']}".strip())
        for number, fact in enumerate(draft['facts'], 1):
            self.say(f"{number:>3}. {fact['text']}\n      {fact['source']}")
        dropped = self.ask_drops(len(draft['facts']))
        if dropped is CANCELLED:
            return CANCELLED
        kept = [fact['text'] for number, fact in enumerate(draft['facts'], 1) if number not in dropped]
        return {'name': draft['name'], 'facts': kept}

    def visit(self):
        """One participant, start to finish. Returns 'shown' or 'cancelled'."""
        name = self.ask('Name to show (blank = no text): ').strip()
        profile = None
        if name:
            profile = self.searched_profile(name) if self.search else self.typed_profile(name)
            if profile is CANCELLED:
                self.say('Cancelled. Nothing was captured or shown.')
                return 'cancelled'
        with self.capture() as photo:
            input_id = self.check_in(photo, profile)
        try:
            self.say('Checked in. It appears on the mirror after the dwell.')
            self.ask('Press Enter when they step away: ')
        finally:
            self.leave()
            if not self.keep:
                self.forget(input_id)
                self.say('Cleared. Their photo, text and result were deleted.')
            else:
                self.say('Cleared. Saved data retained for this session.')
        return 'shown'


def camera_capture(device):
    @contextlib.contextmanager
    def capture():
        with tempfile.TemporaryDirectory() as scratch:
            photo = Path(scratch) / 'frame.jpg'
            grab_camera_frame(photo, device)
            yield photo
    return capture


def fixed_capture(path):
    @contextlib.contextmanager
    def capture():
        yield path
    return capture


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--no-search', action='store_true', help='type the lines by hand; no API calls')
    parser.add_argument('--backend', choices=['codex', 'claude'], default='codex')
    parser.add_argument('--model', help='optional model override for the selected backend')
    parser.add_argument('--photo', type=Path, help='use this image instead of the camera (testing)')
    parser.add_argument('--camera-device', type=int, default=0)
    retention = parser.add_mutually_exclusive_group()
    retention.add_argument('--keep', action='store_true', default=True,
                           help='keep photo, text and result after departure (default)')
    retention.add_argument('--delete-on-leave', dest='keep', action='store_false',
                           help='delete station photo, text and result after departure')
    parser.add_argument('--inbox', type=Path, default=DEFAULT_INBOX)
    parser.add_argument('--server', default=DEFAULT_SERVER)
    args = parser.parse_args()

    search = None
    if not args.no_search:
        if args.backend == 'codex':
            from mirror_codex_search import draft_profile
            def search(name, hint):
                return draft_profile(name, hint, model=args.model)
        else:
            from mirror_profile_search import draft_profile
            def search(name, hint):
                return draft_profile(name, hint, model=args.model or MODEL)

    def leave():
        post(args.server, '/leave')

    try:
        leave()  # also checks the display is running before anyone steps up
    except CheckinError as exc:
        print(f'{exc}\nStart the worker and the display first (see README.md).', file=sys.stderr)
        return 1

    station = Station(
        ask=input, say=print,
        capture=fixed_capture(args.photo) if args.photo else camera_capture(args.camera_device),
        check_in=lambda photo, profile: check_in(photo, profile, args.inbox, args.server),
        leave=leave,
        forget=lambda input_id: forget(input_id, args.inbox, args.server),
        search=search, keep=args.keep,
    )
    print('Mirror station ready.' + ('' if search is None else
          f' Name search uses {args.backend} ({args.model or "default model"}).'))
    while True:
        try:
            if input('\nEnter = next participant, q = quit: ').strip().lower() == 'q':
                break
            station.visit()
        except CheckinError as exc:
            print(f'Could not check in: {exc}')
        except (EOFError, KeyboardInterrupt):
            print()
            break
    return 0


if __name__ == '__main__':
    sys.exit(main())
