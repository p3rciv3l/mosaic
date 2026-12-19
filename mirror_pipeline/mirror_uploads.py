"""Private, time-limited review of files accepted by the Playwright picker."""

import hashlib
import os
from pathlib import Path
import plistlib
import secrets
import stat
import subprocess
import sys
import time

from mirror_terminal import log


LABEL = 'local.mosaic.expire-uploads'
UPLOAD_NAME = r'.*/Mosaic-[0-9]{8}-[0-9]{6}-v[0-9]+-a[0-9]+-[a-f0-9]{12}\.(jpe?g|png)(\.part)?'


def private_folder(folder):
    info = folder.lstat()
    if folder.parent.is_symlink() or not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise OSError('Expected a local folder owned by the current user.')
    if stat.S_IMODE(info.st_mode) != 0o700:
        folder.chmod(0o700)


def cleanup_command(folder):
    # launchd runs the system binary directly. No shell, project or Python
    # installation is needed to expire copies after the receiver stops.
    return ['/usr/bin/find', '-E', str(folder), '-maxdepth', '1', '-type', 'f',
            '-regex', UPLOAD_NAME, '!', '-newermt', '24 hours ago', '-delete']


def install_cleanup(folder, agents):
    command = cleanup_command(folder)
    subprocess.run(command, check=True)
    agents.mkdir(mode=0o700, exist_ok=True)
    plist = agents / (LABEL + '.plist')
    job = dict(Label=LABEL, ProgramArguments=command, StartInterval=60, RunAtLoad=True)
    if not plist.exists():
        with plist.open('xb') as stream:
            os.fchmod(stream.fileno(), 0o600)
            plistlib.dump(job, stream)
    if plist.is_symlink() or plistlib.loads(plist.read_bytes()) != job:
        raise OSError(f'Unexpected cleanup configuration at {plist}.')
    domain = f'gui/{os.getuid()}'
    check = subprocess.run(['/bin/launchctl', 'print', f'{domain}/{LABEL}'], capture_output=True)
    if check.returncode:
        subprocess.run(['/bin/launchctl', 'bootstrap', domain, str(plist)], check=True)


def open_archive():
    """Called only by the Mac launchers, never by rehearsal or test visits."""
    library = Path.home() / 'Library'
    parent = library / 'Application Support' / 'Mosaic'
    folder = parent / 'Uploads'
    try:
        if parent.is_symlink():
            raise OSError('Unexpected Mosaic folder link.')
        parent.mkdir(mode=0o700, exist_ok=True)
        folder.mkdir(mode=0o700, exist_ok=True)
        private_folder(folder)
        attributes = subprocess.check_output(['/usr/bin/xattr', str(folder)], text=True).splitlines()
        if 'com.apple.metadata:com_apple_backup_excludeItem' not in attributes:
            subprocess.run(['/usr/bin/tmutil', 'addexclusion', str(folder)], check=True)
        install_cleanup(folder, library / 'LaunchAgents')
    except (OSError, subprocess.CalledProcessError, plistlib.InvalidFileException) as exc:
        raise SystemExit(f'Could not prepare private 24-hour upload storage. {exc}') from None
    return folder


def save_copy(folder, visit, attempt, suffix, data):
    private_folder(folder)
    stamp = time.strftime('%Y%m%d-%H%M%S')
    name = f'Mosaic-{stamp}-v{visit:02d}-a{attempt}-{secrets.token_hex(6)}{suffix}'
    dest = folder / name
    # Publish only complete files. The same cleanup rule covers interrupted writes.
    staging = dest.with_name(name + '.part')
    with staging.open('xb') as stream:
        try:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(data)
            stream.flush()
            staging.replace(dest)
        except OSError:
            staging.unlink(missing_ok=True)
            raise


def record_upload(visit, attempt, photo, hashes, *, archive=None):
    """Read once after picker success. The dashboard can reuse the same bytes."""
    try:
        if photo.is_symlink() or not photo.is_file():
            raise OSError
        data = photo.read_bytes()
    except OSError:
        log('REVIEW', 'Photo unavailable after selection.')
        return None
    suffix = photo.suffix.lower()
    jpeg = suffix in ('.jpg', '.jpeg') and data.startswith(b'\xff\xd8\xff')
    png = suffix == '.png' and data.startswith(b'\x89PNG\r\n\x1a\n')
    if not (jpeg or png) or hashes != [hashlib.sha256(data).hexdigest()]:
        log('REVIEW', 'Skipped an unverified photo.')
        return None
    if archive is not None:
        try:
            save_copy(archive, visit, attempt, suffix, data)
        except OSError as exc:
            # A disk failure after selection must never cause another submission.
            log('REVIEW', f'Could not save the 24-hour copy ({type(exc).__name__}).')
        else:
            log('REVIEW', f'Visit {visit} · attempt {attempt} saved for 24 hours. Run mosaic uploads.')
    return data


if __name__ == '__main__':
    if sys.platform != 'darwin':
        raise SystemExit('Open upload history on the Mac running Mosaic.')
    subprocess.run(['/usr/bin/open', str(open_archive())], check=True)
