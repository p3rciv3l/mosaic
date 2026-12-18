"""Wake on a Chrome download and accept only a complete, bounded report."""

from contextlib import ExitStack
import os
from pathlib import Path
import select
import stat
import time

from reveal_sources import MAX_REPORT


def completed_pdf(file, after_ns=None):
    """Read a stable, complete PDF without following a symlink or a partial download."""
    try:
        info = file.lstat()
        if (not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_REPORT
                or (after_ns is not None and info.st_mtime_ns < after_ns)):
            return None
        with os.fdopen(os.open(file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
            opened = os.fstat(stream.fileno())
            if not os.path.samestat(info, opened):
                return None
            stream.seek(max(0, info.st_size - 1024))
            if b'%%EOF' not in stream.read(1024):
                return None
            stream.seek(0)
            pdf = stream.read(MAX_REPORT + 1)
            if (len(pdf) == info.st_size and pdf.startswith(b'%PDF-')
                    and os.fstat(stream.fileno()).st_mtime_ns == info.st_mtime_ns):
                return pdf
    except FileNotFoundError:
        return None


def wait_for_pdf(file, cancel, *, after_ns=None, done=None, deadline=None):
    # Register before inspecting the path so an atomic rename cannot be missed.
    # Directory events contain no file data. Only open the expected report.
    with ExitStack() as resources:
        changes = None
        if hasattr(select, 'kqueue') and hasattr(os, 'O_EVTONLY'):
            try:
                directory = os.open(file.parent, os.O_EVTONLY)
                resources.callback(os.close, directory)
                queue = select.kqueue()
                resources.callback(queue.close)
                event = select.kevent(directory, filter=select.KQ_FILTER_VNODE,
                                      flags=select.KQ_EV_ADD | select.KQ_EV_CLEAR,
                                      fflags=select.KQ_NOTE_WRITE)
                queue.control([event], 0, 0)
                changes = queue
            except OSError:
                pass  # Fall back to polling when directory notifications are unavailable.
        while not cancel.is_set() and not (done and done.is_set()):
            if pdf := completed_pdf(file, after_ns):
                return pdf
            if deadline is not None and time.monotonic() >= deadline:
                return None
            if changes and not file.exists():
                try:
                    changes.control(None, 1, .2)
                    continue
                except OSError:
                    changes = None
            # Writes inside a partial file may not trigger a directory change.
            cancel.wait(.02)


def download(path, name, previous, cancel, *, after_ns=None):
    if (not name or name != Path(name).name or not name.lower().endswith('.pdf')
            or name in previous or '\x00' in name):
        raise ValueError('The new PDF could not be verified.')
    file = path / name
    if pdf := wait_for_pdf(file, cancel, after_ns=after_ns, deadline=time.monotonic() + 6):
        return pdf
    raise ValueError('Could not find a completed report in the configured Downloads folder.')
