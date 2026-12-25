#!/usr/bin/env python3
"""NBT Easy Installer: the four steps of an install in one window (unofficial, from a fork of valinet/nbt-aacp).

    1 Download   the newest official release from GitHub, checked against its SHA-256 sums, kept for use without internet
    2 Connect    finds the head unit on the ENET cable (port 22, or 31 as HU Tool sets it) and says what is wrong if not
    3 Install    nbt_aa_installer.install(), unchanged: into the slot not running, read back, compared
    4 Restart    and waits until the new version has passed its 2-minute check

and under them: cluster / HUD options, back to the previous version, logs, uninstall.

The install goes through nbt_aa_installer.Nbt.run / put and so through its safety check: nothing outside the project's
two folders is changed. One thing is not part of the install and does change something else: "Unlock SSH (first time)"
stores the head unit's own SYS_DEBUG setting (nbt_ssh_unlock.py). The password is only kept in the window while it is
open. It cannot make the unlock file or code the car (installer/README.md).

Licence: as installer/nbt_aa_installer.py (LICENSE, NOTICE.md): free, noncommercial.
"""
import hashlib
import http.client
import io
import json
import os
import queue
import re
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
import webbrowser
import zipfile
from collections import deque
from pathlib import Path, PurePosixPath

import cars
import nbt_aa_installer as engine
import nbt_ssh_unlock as unlock
import usb_stick
from nbt_aa_installer import RT_DIR, SLOT_FILE, SLOT_INFO, SLOT_MARK, SLOT_PROVEN, InstallError

TITLE = 'NBT Easy Installer'
VERSION = '1.0-beta1'                  # of this app; a release of it has the tag easy-v<VERSION>
HOME = 'https://github.com/fskop123-lab/nbt-aacp'
APP_RELEASES = 'https://api.github.com/repos/fskop123-lab/nbt-aacp/releases?per_page=30'
STICK_FILE = 'disable_aacp.txt'        # as valinet's loader looks for it (src/idrive/aa_loader.c), in these places:
STICK_PLACES = ('/fs/usb0', '/fs/usb1')
LONG = 180                             # seconds: both waits at a restart are about 2 minutes, then it is worth a word
LATEST = 'https://api.github.com/repos/valinet/nbt-aacp/releases/latest'
RELEASES = 'https://api.github.com/repos/valinet/nbt-aacp/releases?per_page=100'
TAGGED = 'https://api.github.com/repos/valinet/nbt-aacp/releases/tags/'
# The newest release our nbt_aa_installer.py can install. From 2026.12.24.150 on a release is staged and put in place by a
# boot service, and brings files for /var/opt/sys: this installer refuses those, half way. Raise it with that file.
NEWEST = (2026, 12, 14, 48)
OLDEST = (2026, 12, 8)                 # releases before that are packed another way: use_release() refuses them
DOWNLOADS = 'https://github.com/valinet/nbt-aacp/releases/download/'
MAX_DOWNLOAD = 100 * 1024 * 1024
PORTS = (22, 31)                       # 31: SSH unlocked with a USB file made by HU Tool (README, Requirements)
MAIN_PLUGIN = 'libNbtAndroidAutoMain.so'

# valinet's nbt_aa_installer.py as it came with the releases since OLDEST (SHA-256 with \n line ends, newest first; the
# first is the copy this app uses, test_nbt_easy.py checks that). A release that comes with one not listed here may need
# installing in a way this app does not know: it says so. After an update from valinet: add the new one at the top.
INSTALLERS = (
    '0fd6eac69e8cfe1ff79e9c603b557a082817881dc6d0c05dadc001b196883923',     # 2026-12-13
    '8288bb967c8fa48a3fb1d330492ed1de23afa5c2354e537a309c1927d84b0480',     # 2026-12-12
    'b165458bc59e83f14232c6c8e6e57fa574ac9c0402335e5e9e0fdd5bb23f0728',     # 2026-12-12
    '08c3ae0a16771c525d45ae925efd4120405875eef6723968c1edf913c779bcbb',     # 2026-12-11
    '48e66c803f5be495936bb9a53b11acc8ba784d11557487ae9eb9f5906e3359b4',     # 2026-12-11
    'bab956224040ef5d456f6e501872708e5df536bdd565edb420ab342e13920297',     # 2026-12-08
)
INSTALLER_MARK = 'installer.sha256'     # next to a release's payload/: which one it came with

# Files boot.sh looks for in the package folder. Only the ones the installed version's boot.sh names are offered.
OPTIONS = [
    ('hud-6wa', 'Show the arrow in the windscreen HUD too (6WA cluster with HUD)'),
    ('hud-6wa-eta', 'HUD top line: arrival time and song instead of the street'),
    ('hud-6wa-media', 'HUD top line: song also without a route'),
]
CLUSTERS = [('', 'Detect by itself (normal)'), ('cluster-6wa', 'Always 6WA'), ('cluster-6wb', 'Always 6WB')]

# (heading, [(what, in bold; the rest)])
NEEDS = [
    ('Once per car', [
        ('The original NBT (iDrive 4), or a CIC with the wide screen.', 'Not NBT Evo. "Does it work in my car?" tells you in a '
         'minute.'),
        ('Only for the cable: SSH unlocked.', 'Not sure? Just try step 2, it tells you. If it is locked, use "Unlock SSH (first time)".'),
        ('REMOTE_HMI and TERMINAL_UI on in the coding.', 'Not sure? Install first, this app tells you after the restart. '
         'If they are off, turn them on with a coding tool such as E-Sys. This app cannot do that.')]),
    ('Every time', [
        ('A USB stick, or a laptop and an ENET cable.', 'Stick: empty, FAT32, 32 GB or less. Cable: from the OBD port to the network port. Bluetooth and Wi-Fi OBD dongles do not '
         'work.'),
        ('Ignition on, battery well charged.', ''),
        ('A good USB cable for the phone.', 'One that carries data, not only power.')]),
    ('Good to know', [
        ('Experimental, at your own risk.', 'This changes your head unit.'),
        ('Emergency USB stick.', 'Plugged in while iDrive restarts, it keeps everything of this project switched off. The '
         'code for it is there, but no car has confirmed it yet: do not rely on it alone.')]),
]

# What is proven and what is not: (what, 'yes' tried on a car by us, 'others' owners report it with valinet's own
# installer, 'no' only on the pretend car of the tests). Change a line only for something seen on a real car.
TESTED = [
    ('CarPlay and Android Auto on the original NBT', 'others'),
    ('Download, check and choice of versions, on Windows', 'yes'),
    ('Connect, install, restart and the 2-minute check with this app', 'no'),
    ('Back to previous version, uninstall and save logs with this app', 'no'),
    ('Unlock SSH with this app', 'no'),
    ('Emergency USB stick', 'no'),
    ('Install with a USB stick, NBT and CIC', 'no'),
]
TESTED_WORDS = {'yes': 'Tested', 'others': 'Reported by owners', 'no': 'Not on a real car yet'}


LICENSE = ('Free for noncommercial use, under the PolyForm Noncommercial License 1.0.0:\n'
           'https://polyformproject.org/licenses/noncommercial/1.0.0\n\n'
           'Required Notice: Copyright (c) 2026 the NBT Android Auto contributors\n\n'
           'Required Notice: Copyright (c) 2026 nanaisu - NBT-AAD\n'
           '(https://github.com/Sq00ky/Supra-iDrive6-Android-Auto)\n\n'
           'This window is an unofficial front end. The car software and the installer in it are by valinet and '
           'contributors: https://github.com/valinet/nbt-aacp\n\n'
           'In this app: Python, Tcl/Tk, paramiko (LGPL 2.1) and the libraries it needs. BMW, CarPlay and Android Auto are '
           'trademarks of their owners, who have nothing to do with this app.')


def full_texts():
    """LICENSE and NOTICE.md: packed into the .exe, next to this file in the Python version, one folder up in the repository."""
    here, texts = Path(__file__).resolve().parent, []
    for name in ('LICENSE', 'NOTICE.md'):
        found = [p for p in (Path(getattr(sys, '_MEIPASS', here)) / name, here / name, here.parent / name) if p.is_file()]
        texts.append(found[0].read_text(encoding='utf-8') if found else '%s: see %s/blob/main/%s' % (name, HOME, name))
    return '\n\n'.join(texts)


NOT_LOADED = ('The files are on the head unit, but iDrive did not load them. Most likely REMOTE_HMI and TERMINAL_UI are '
              'not active in the coding: see "What do I need?". Turn them on, then restart iDrive.')


# --------------------------------------------------------------------------------------------------------------------
# 1 Download
def cache_dir():
    base = os.environ.get('LOCALAPPDATA') if sys.platform == 'win32' else os.environ.get('XDG_CACHE_HOME')
    return Path(base or Path.home() / '.cache') / 'nbt-easy-installer'


class Damaged(InstallError):
    """A download that is here, but not in one piece any more."""


TROUBLE = (OSError, ValueError, http.client.HTTPException)      # what asking GitHub can end in (URLError is an OSError)


def why(exc):
    """What went wrong with the internet, in words that help."""
    if isinstance(exc, urllib.error.HTTPError):
        if exc.code in (403, 429):
            return 'GitHub has had too many requests from this network. Wait up to an hour, or use another network'
        return 'GitHub answered with an error (%d). Try again later' % exc.code
    if isinstance(exc, (ValueError, ssl.SSLError)) or isinstance(getattr(exc, 'reason', None), ssl.SSLError):
        return ('No safe connection to GitHub. On hotel or guest Wi-Fi: open a web browser and sign in there first. Also '
                'check the date of this computer')
    return 'No internet (%s)' % getattr(exc, 'reason', exc)


def ask_github(url, fetch):
    """GitHub's answer, a dict or a list."""
    answer = json.loads(fetch(url).decode('utf-8'))
    if not isinstance(answer, (dict, list)):
        raise ValueError('not an answer from GitHub')
    return answer


def receive(url, data, progress, part):
    """What the server sends, added to data (a bytearray) and to the file part. With something in data already only the
    rest is asked for. progress(bytes here, bytes in all or 0)."""
    headers = {'User-Agent': 'nbt-easy-installer'}
    if data:
        headers['Range'] = 'bytes=%d-' % len(data)
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30) as answer:
        span = re.match(r'bytes (\d+)-\d+/(\d+)', answer.headers.get('Content-Range') or '')
        if data and not (answer.status == 206 and span and int(span.group(1)) == len(data)):
            forget(data, part)
            if answer.status == 206:
                raise ConnectionError('the wrong piece was sent')
        total = int(span.group(2)) if data else int(answer.headers.get('Content-Length') or 0)
        while True:
            if progress:
                progress(len(data), total)
            block = answer.read1(65536)         # what is there, not waiting for all of it: a slow line shows as slow
            if not block:
                break
            data.extend(block)
            if len(data) > MAX_DOWNLOAD:
                forget(data, part)
                raise InstallError('The download is far bigger than a release should be. Stopped.')
            if part:
                try:
                    with open(part, 'ab') as kept:
                        kept.write(block)
                except OSError:                 # only for a later try; a gap would be noticed by the checksum
                    pass
    if total and len(data) != total:
        raise ConnectionError('it stopped halfway')


def forget(data, part):
    data.clear()
    if part:
        part.unlink(missing_ok=True)


def fetch(url, progress=None, part=None, sleep=time.sleep):
    """The bytes at url. part: a file that keeps what has arrived, so that a download cut short goes on from there: by
    itself as long as more keeps coming, else the next time it is asked for."""
    data = bytearray(part.read_bytes()) if part and part.is_file() else bytearray()
    arrived, tries = False, 0
    while True:
        before = len(data)
        try:
            receive(url, data, progress, part)
            return bytes(data)
        except (OSError, http.client.HTTPException) as exc:
            code = getattr(exc, 'code', 500)
            if code == 416 and data:            # there is no "rest" of what is here: from the start
                forget(data, part)
                continue
            more = len(data) > before
            arrived, tries = arrived or more, 1 if more else tries + 1
            if not part or not arrived or code < 500 or tries > 5:
                raise
        sleep(min(2 ** tries, 15))


def length(seconds):
    return '%d:%02d' % divmod(int(seconds), 60)


class Pace:
    """How a download is going, in words: from what arrived in the last 10 seconds."""

    def __init__(self, clock=time.monotonic):
        self.clock, self.seen, self.start = clock, deque(), None
        self.done = self.total = 0

    def add(self, done, total):
        now = self.clock()
        if done < self.done:                    # it had to start over
            self.seen.clear()
        if self.start is None:
            self.start = now
        if not self.seen or done != self.done:
            self.seen.append((now, done))
        self.done, self.total = done, total

    def text(self):
        now = self.clock()
        here = '%.1f of %.1f MB' % (self.done / 1e6, self.total / 1e6) if self.total else '%.1f MB' % (self.done / 1e6)
        if self.total and self.done >= self.total:
            return '%s. Checking it ...' % here
        quiet = now - self.seen[-1][0] if self.seen else 0
        if quiet >= 5:
            return ('%s. Nothing new for %d seconds, still trying.\nWhat is here is kept. Slow Wi-Fi? Move closer, or use '
                    "your phone's hotspot." % (here, quiet))
        while len(self.seen) > 2 and now - self.seen[0][0] > 10:
            self.seen.popleft()
        if self.total and self.start is not None and now - self.start >= 2:
            since, first = self.seen[0]
            if self.done > first and now > since:
                left = (self.total - self.done) * (now - since) / (self.done - first)
                if left <= 55:
                    return '%s, about %d seconds left' % (here, 5 * max(1, -(-left // 5)))
                minutes = int(-(-left // 60))
                return '%s, about %d minute%s left' % (here, minutes, '' if minutes == 1 else 's')
        return here


def version_key(name):
    """v2026.12.14.48-be19f03d -> (2026, 12, 14, 48)"""
    return tuple(int(n) for n in re.findall(r'\d+', name.split('-')[0]))


def fits(tag):
    """Not newer than what this app can install."""
    return version_key(tag)[:len(NEWEST)] <= NEWEST


def downloaded(cache=None):
    """The releases already on this computer, newest first."""
    cache = Path(cache or cache_dir())
    found = [p for p in cache.glob('v*')
             if (p / 'payload' / 'manifest.json').is_file() and p.suffix != '.part' and fits(p.name)]      # .part: an unpacking cut short
    return sorted(found, key=lambda p: version_key(p.name), reverse=True)


def use_release(folder):
    """Point the engine at a downloaded release and check every file of it. Returns its version."""
    engine.payload_dir = lambda: Path(folder) / 'payload'
    try:
        manifest = engine.load_manifest()
    except (InstallError, OSError, ValueError, KeyError, TypeError) as exc:
        what = 'missing: %s' % os.path.basename(exc.filename) if getattr(exc, 'filename', None) else str(exc)
        raise Damaged('The download of %s is damaged. An antivirus program can do that.\nNext: get it again. (%s)' % (
            Path(folder).name.lstrip('v'), what))
    if manifest.get('layout') != 'slots':
        raise InstallError('This release is packed in a way this app does not know. Get a newer NBT Easy Installer, '
                           'or use the official installer.')
    return manifest.get('version', Path(folder).name)


def newer_installer(folder):
    """True when this release came with an installer this app has never seen."""
    try:
        return (Path(folder) / INSTALLER_MARK).read_text().strip() not in INSTALLERS
    except OSError:
        return False                    # downloaded by an earlier version of this app: not known


def unpack(data, folder):
    """The payload/ folder of the release's -python.zip into folder. The scripts in the zip are left out: only this
    app's own copy of the installer runs. Which one was in there is written down for newer_installer()."""
    folder, mark = Path(folder), 'none'
    part = folder.with_name(folder.name + '.part')
    shutil.rmtree(part, ignore_errors=True)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for info in archive.infolist():
            parts = PurePosixPath(info.filename.replace('\\', '/')).parts
            if not info.is_dir() and 'payload' not in parts and parts[-1:] == ('nbt_aa_installer.py',):
                mark = hashlib.sha256(archive.read(info).replace(b'\r\n', b'\n')).hexdigest()
            if info.is_dir() or 'payload' not in parts:
                continue
            inside = parts[parts.index('payload'):]
            if any(p == '..' or ':' in p for p in inside):
                raise InstallError('The download has a file with a bad name: %s' % info.filename)
            target = part.joinpath(*inside)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(archive.read(info))
    if not (part / 'payload' / 'manifest.json').is_file():
        raise InstallError('The download has no install files in it.')
    (part / INSTALLER_MARK).write_text(mark + '\n')
    shutil.rmtree(folder, ignore_errors=True)
    os.replace(part, folder)


def get_latest(log, progress=None, cache=None, fetch=fetch):
    """Download the newest official release unless it is here already. Returns (folder, version, note)."""
    cache = Path(cache or cache_dir())
    try:
        release = ask_github(LATEST, fetch)
    except TROUBLE as exc:
        for folder in downloaded(cache):
            try:
                version = use_release(folder)
            except InstallError as damaged:
                log(str(damaged))
                continue
            log('%s: using the version already here' % why(exc))
            return folder, version, 'GitHub cannot be reached, using the one already here'
        raise InstallError('%s. No version has been downloaded yet: do step 1 once at home.' % why(exc))
    newest = str(release.get('tag_name', ''))
    if re.fullmatch(r'v\d[0-9A-Za-z.\-]+', newest) and not fits(newest):
        log('%s is out, but this app cannot install it yet. Using the newest one it can.' % newest)
        fitting = list_releases(fetch)
        if not fitting:
            raise InstallError('The newest version needs a newer NBT Easy Installer. Get that first.')
        folder, version, _ = get_release(recommended(fitting), log, progress, cache, fetch)
        return folder, version, 'the newest one this app can install'
    return get_release(release, log, progress, cache, fetch)


def get_tagged(tag, log, progress=None, cache=None, fetch=fetch):
    """Like get_latest, for the release with this tag."""
    try:
        release = ask_github(TAGGED + tag, fetch)
    except TROUBLE as exc:
        raise InstallError('%s.' % why(exc))
    return get_release(release, log, progress, cache, fetch)


def list_releases(fetch=fetch):
    """The official releases this app can install, newest first, as GitHub describes them."""
    try:
        found = ask_github(RELEASES, fetch)
    except TROUBLE as exc:
        raise InstallError('The list of versions could not be loaded, it needs internet. %s.' % why(exc))
    usable = [r for r in found if isinstance(r, dict) and re.fullmatch(r'v[0-9A-Za-z.\-]+', str(r.get('tag_name', '')))
              and version_key(r['tag_name']) >= OLDEST and fits(r['tag_name']) and not r.get('draft')
              and any(str(a.get('name', '')).endswith('-python.zip') for a in r.get('assets', []))]
    return sorted(usable, key=lambda r: version_key(r['tag_name']), reverse=True)


def recommended(releases):
    """The one of list_releases() to take without a wish of one's own: the newest that is not marked as a test version."""
    return next((r for r in releases if not r.get('prerelease')), releases[0])


def app_key(version):
    """1.0-beta1 < 1.0-beta2 < 1.0 < 1.0.1 < 1.1; None when it is no version of this app."""
    found = re.fullmatch(r'(\d+)\.(\d+)(?:\.(\d+))?(?:-beta(\d+))?', version)
    return found and tuple(int(n or 0) for n in found.groups()[:3]) + (int(found.group(4) or 10 ** 6),)


def newer_app(fetch=fetch):
    """The version of a newer release of this app, or None; None too when that cannot be found out now."""
    try:
        found = ask_github(APP_RELEASES, fetch)
        tags = [str(r.get('tag_name', '')) for r in found if isinstance(r, dict) and not r.get('draft')]
    except Exception:           # only a hint: whatever is wrong with it, the download it comes after goes on
        return None
    known = [(app_key(tag[6:]), tag[6:]) for tag in tags if tag.startswith('easy-v') and app_key(tag[6:])]
    newest = max(known, default=(app_key(VERSION), None))
    return newest[1] if newest[0] > app_key(VERSION) else None


def get_release(release, log, progress=None, cache=None, fetch=fetch):
    """Download this release unless it is here already. Returns (folder, version, note)."""
    cache = Path(cache or cache_dir())
    tag = str(release.get('tag_name', ''))
    if not re.fullmatch(r'v[0-9A-Za-z.\-]+', tag):
        raise InstallError('GitHub answered with a release name this app does not understand: %r' % tag)
    folder = cache / tag
    if (folder / 'payload' / 'manifest.json').is_file() and (folder / INSTALLER_MARK).is_file():
        try:
            return folder, use_release(folder), 'already the newest'
        except InstallError as exc:
            log('%s: downloading it again' % exc)
    asset = next((a for a in release.get('assets', []) if str(a.get('name', '')).endswith('-python.zip')), None)
    if not asset:
        raise InstallError('This release has no package this app can use.')
    name = asset['name']
    sums, part = {}, None
    try:
        for line in fetch(DOWNLOADS + tag + '/SHA256SUMS.txt').decode('utf-8', 'replace').splitlines():
            words = line.split()
            if len(words) >= 2:
                sums[words[-1].lstrip('*')] = words[0].lower()
        log('Downloading %s' % name)
        cache.mkdir(parents=True, exist_ok=True)
        part = cache / ('%s.%s.download' % (tag, re.sub('[^0-9a-f]', '', sums.get(name, ''))[:12]))
        data = fetch(DOWNLOADS + tag + '/' + name, progress, part)
    except TROUBLE as exc:
        kept = part.stat().st_size if part and part.is_file() else 0
        raise InstallError('The download stopped. %s.%s' % (
            why(exc), '\nNext: try again. The %.1f MB that are here are kept, it goes on from there.' % (kept / 1e6)
            if kept else ''))
    digest = hashlib.sha256(data).hexdigest()
    wanted = {sums.get(name), str(asset.get('digest') or 'sha256:' + digest).split(':')[-1].lower()}
    if wanted != {digest}:
        part.unlink(missing_ok=True)
        raise InstallError('The download does not match its checksum. Try again.')
    log('Checksum OK: %s' % digest)
    unpack(data, folder)
    for kept in cache.glob('*.download'):
        kept.unlink(missing_ok=True)
    return folder, use_release(folder), 'downloaded'


def drive_kind(drive):
    """(Windows' number for the kind of drive: 2 a stick, 3 a drive in the computer, 4 a network drive, 5 a CD; how it is
    formatted, '' when Windows does not say). None where there is no Windows."""
    if sys.platform != 'win32':
        return None
    import ctypes
    windows, root, name = ctypes.windll.kernel32, Path(drive).resolve().anchor, ctypes.create_unicode_buffer(64)
    told = windows.GetVolumeInformationW(root, None, 0, None, None, None, name, len(name))
    return windows.GetDriveTypeW(root), name.value.upper() if told else ''


def check_stick(drive):
    """The Path of a USB stick a car can read, and the names on it. Everything else is refused."""
    drive = Path(drive)
    if not drive.is_dir():
        raise InstallError('This drive cannot be opened. Is the stick still in?')
    if drive.resolve() != Path(drive.resolve().anchor) and not os.path.ismount(drive):
        raise InstallError('That is a folder. Choose the stick itself (its drive letter): the file has to be on the top '
                           'level of the stick.')
    system = os.environ.get('SystemDrive')
    if system and drive.resolve().drive.lower() == system.lower() or drive.resolve() == Path('/'):
        raise InstallError('That is the drive of this computer, not a USB stick.')
    kind, formatted = drive_kind(drive) or (2, '')
    if kind != 2:
        raise InstallError('Windows says that is not a USB stick, but %s. Choose the stick, or try another one.' % (
            {3: 'a drive of this computer', 4: 'a network drive', 5: 'a CD or DVD'}.get(kind, 'something else')))
    if formatted not in ('', 'FAT32', 'FAT'):
        raise InstallError('This stick is formatted as %s, and the car needs FAT32. Take a stick of 32 GB or less and '
                           'format it in Windows Explorer: right-click the stick > Format > FAT32. That deletes what is on '
                           'it.' % formatted)
    try:
        names = os.listdir(drive)
    except OSError as exc:
        raise InstallError('The stick could not be read (%s). Is it still in?' % (exc.strerror or exc))
    return drive, names


def make_stop_stick(drive):
    """The file valinet's loader looks for at the root of a USB stick: with it nothing of the project is loaded. Only adds
    this one file. Returns its path."""
    drive, names = check_stick(drive)
    if any(re.fullmatch(r'UPD\w*\.BIN', name, re.IGNORECASE) for name in names):
        raise InstallError('There is an update file (UPD...) on this stick, and the car could start it again. Use another '
                           'stick.')
    target = drive / STICK_FILE
    try:
        with open(target, 'ab') as file:
            file.flush()
            os.fsync(file.fileno())
    except OSError as exc:
        raise InstallError('The stick could not be written (%s). Is it write-protected?' % (exc.strerror or exc))
    return target


def private(text):
    """text without the name of the Windows account and without digits of the VIN: people post what they see here."""
    text = re.sub(r'[A-Z]:[\\/]+Users[\\/]+[^\\/:*?"<>|\r\n]+(?=[\\/])', '~', text, flags=re.IGNORECASE)
    home = str(Path.home())
    if len(home) > 3:
        for way in {home, home.replace('\\', '\\\\'), home.replace('\\', '/')}:
            text = re.sub(re.escape(way) + r'(?!\w)', '~', text, flags=re.IGNORECASE)
    text = re.sub(r'\bUPD(?!12345\b)\d{5}(?!\d)', 'UPD.....', text, flags=re.IGNORECASE)     # often the last digits of the VIN
    return re.sub(r'\b(?:WB[ASXY]|WMW|5UX|5YM|4US|3MW)[A-HJ-NPR-Z0-9]{14}\b', '(VIN)', text, flags=re.IGNORECASE)


class SessionLog:
    """What "Show details" shows, kept in a file as well: for when the window is gone. The session before stays too."""

    def __init__(self, folder=None):
        self.path = Path(folder or cache_dir()) / 'session.log'
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self.path.is_file():
                os.replace(self.path, self.path.with_name('session-before.log'))
            self.write('%s %s, %s' % (TITLE, VERSION, time.strftime('%Y-%m-%d %H:%M')))
        except OSError:
            pass

    def write(self, text):
        try:
            with open(self.path, 'a', encoding='utf-8') as file:
                file.write(text + '\n')
        except OSError:                         # a full disk is no reason to stop an install
            pass


# --------------------------------------------------------------------------------------------------------------------
# 2 Connect
def answers(host, port, timeout=1.5):
    try:
        socket.create_connection((host, port), timeout=timeout).close()
        return True
    except OSError:
        return False


def neighbours():
    """The 169.254.x.x addresses this computer has just talked to (its ARP table): after a restart the head unit
    sometimes takes another address than 169.254.199.99. Reads a table, scans nothing."""
    try:
        text = subprocess.run(['arp', '-a'], capture_output=True, timeout=10,
                              creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)).stdout.decode('ascii', 'replace')
    except (OSError, subprocess.SubprocessError):
        return []
    own = set(re.findall(r'(169\.254\.\d+\.\d+) ---', text))     # Windows: "Interface: 169.254.3.4 --- 0x5"
    found = []
    for address in re.findall(r'169\.254\.\d+\.\d+', text):
        if address not in own and address not in found and not address.endswith('.255'):
            found.append(address)
    return found


def find_car(log, hosts=None, ports=PORTS):
    """(host, port) of the first address where SSH answers. InstallError says why there is none."""
    tried = list(hosts or [engine.DEFAULT_HOST])
    for host in tried:
        for port in ports:
            log('Trying %s port %d' % (host, port))
            if answers(host, port):
                return host, port
    source = engine._enet_source(engine.DEFAULT_HOST)
    gateway = engine._discover_gateway(source) if source else None      # also fills the ARP table
    for host in neighbours():
        if host in tried or host == gateway:
            continue
        for port in ports:
            log('Trying %s port %d' % (host, port))
            if answers(host, port):
                return host, port
    if gateway:
        log('The car (gateway %s) answers, the head unit does not' % gateway)
        raise InstallError('The cable works, but the head unit does not let this app in:\n'
                           '- iDrive is still starting: wait a minute, try again.\n'
                           '- SSH was never unlocked: use "Unlock SSH (first time)".')
    raise InstallError('No car found. Check these, then try again:\n'
                       '- ENET cable in at both ends.\n'
                       '- Ignition on for a minute.\n'
                       '- VPN off.')


def read_car(nbt):
    """What is on the head unit. Only reads."""
    unlock.require_nbt(nbt)
    running, selected = engine.slot_state(nbt)
    versions, broken, stick = {}, None, any(exists(nbt, '%s/%s' % (place, STICK_FILE)) for place in STICK_PLACES)
    for slot in 'ab':
        if exists(nbt, '%s/slot-%s/%s' % (RT_DIR, slot, MAIN_PLUGIN)):
            text = nbt.run("cat '%s/slot-%s/version'" % (RT_DIR, slot), check=False)[1].decode('ascii', 'replace')
            versions[slot] = text.strip().split('\n')[0] or 'unknown version'
    if selected != running and selected in versions and exists(nbt, '%s/slot-%s/%s' % (RT_DIR, selected, SLOT_MARK)):
        broken = versions.pop(selected)     # half written, or it crashed: iDrive does not start it, so neither offer that
    return {'running': running, 'selected': selected, 'versions': versions, 'broken': broken, 'stick': stick,
            'off': None if running else switched_off(nbt, stick)}


# Why the loader started nothing on purpose: (what step 2 says, what to do now)
OFF = {
    'stick': ('switched off by the emergency stick', 'take the emergency stick out, then restart iDrive'),
    'file': ('switched off, as after an uninstall that was not finished', 'install again, or uninstall'),
    'over': ('switched off until iDrive starts again', 'restart iDrive'),
}


def switched_off(nbt, stick):
    """A key of OFF, or None: the loader says of this start that it was told to load nothing (aa_loader.c, info())."""
    if 'running=disabled' not in nbt.run("cat '%s'" % SLOT_INFO, check=False)[1].decode('ascii', 'replace'):
        return None
    return 'stick' if stick else 'file' if exists(nbt, '%s/disabled' % RT_DIR) else 'over'


def exists(nbt, path):
    return nbt.run("test -e '%s'" % path, check=False)[0] == 0


def describe(car):
    if not car['versions']:
        return ('Connected. %s is on the car, but iDrive does not start it: it is not complete, or it crashed at its first '
                'start.' % car['broken'] if car['broken'] else 'Connected. Nothing installed yet.')
    now = car['running'] or (car['selected'] if car['selected'] in car['versions'] else next(iter(car['versions'])))
    text = 'Connected. Installed: %s' % car['versions'].get(now, 'nothing')
    if car['off']:
        return '%s, but %s.' % (text, OFF[car['off']][0])
    if car['selected'] != now and car['selected'] in car['versions']:
        text += ' (restart iDrive to start %s)' % car['versions'][car['selected']]
    return text


def install_version(nbt, log):
    """valinet's install, never over the version that is known to run. By itself it writes next to the one that runs NOW;
    when none does (the emergency stick is in, the coding is gone, iDrive is still starting) it writes into the selected
    slot, whatever is there."""
    (running, selected), slot = engine.slot_state(nbt), None
    has = lambda name: exists(nbt, '%s/slot-%s/%s' % (RT_DIR, selected, name))
    if not running and has(MAIN_PLUGIN) and has(SLOT_PROVEN) and not has(SLOT_MARK):
        slot = 'b' if selected == 'a' else 'a'
    engine.install(nbt, log, slot=slot)


# --------------------------------------------------------------------------------------------------------------------
# after the install
def previous_slot(car):
    """The slot "back to the previous version" would use, or None."""
    other = 'b' if car['selected'] == 'a' else 'a'
    return other if other in car['versions'] else None


def go_back(nbt, log):
    """Name the other slot in the slot file, as About > "Reboot and use slot B" does. Never a slot that is marked:
    that one is half written or crashed at its first start."""
    car = read_car(nbt)
    slot = previous_slot(car)
    if not slot:
        raise InstallError('There is no previous version on the head unit.')
    if exists(nbt, '%s/slot-%s/%s' % (RT_DIR, slot, SLOT_MARK)):
        raise InstallError('The previous version (%s) never passed its 2-minute check, so going back to it is not '
                           'safe. Nothing was changed.' % car['versions'][slot])
    nbt.put((slot + '\n').encode('ascii'), SLOT_FILE, '644')
    log('Slot %s (%s) is used from the next start on' % (slot.upper(), car['versions'][slot]))
    return car['versions'][slot]


def read_options(nbt):
    """(the options the version that starts next knows, those that are on)."""
    _, selected = engine.slot_state(nbt)
    boot = nbt.run("cat '%s/slot-%s/boot.sh'" % (RT_DIR, selected), check=False)[1].decode('utf-8', 'replace')
    names = [name for name, _ in OPTIONS] + [name for name, _ in CLUSTERS if name]
    known = {n for n in names if re.search(r'\$P/%s(?![\w-])' % re.escape(n), boot)}
    return known, {n for n in known if exists(nbt, '%s/%s' % (RT_DIR, n))}


def write_options(nbt, log, wanted):
    """Switch the options so that exactly wanted are on. Returns True when something changed."""
    known, on = read_options(nbt)
    for name in sorted((set(wanted) & known) - on):
        nbt.run("touch '%s/%s'" % (RT_DIR, name))
        log('on:  %s' % name)
    for name in sorted(on - set(wanted)):
        path = '%s/%s' % (RT_DIR, name)
        line = nbt.run("cat '%s'" % path, check=False)[1].decode('ascii', 'replace').strip()
        nbt.run("rm -f '%s'" % path)
        log('off: %s%s' % (name, ' (it had this line in it: %s)' % line if line else ''))
    return (set(wanted) & known) != on


class SwitchedOff(RuntimeError):
    """iDrive is back and was told to load nothing. Nothing went wrong."""

    def __init__(self, car):
        off, self.car = car['off'], car
        self.title = 'Emergency stick is in' if off == 'stick' else 'Switched off'
        super().__init__('iDrive is back, without CarPlay / Android Auto: %s.%s\nNext: %s.' % (
            OFF[off][0], ' So the stick works.' if off == 'stick' else '', OFF[off][1]))


def wait_until_good(connect, say, clock=time.monotonic, sleep=time.sleep, down_limit=150, limit=600,
                    load_limit=240):
    """After a restart: wait for the head unit to go, come back, and mark the version as proven. connect() returns an
    Nbt or raises InstallError. Returns the version that runs."""
    start = clock()
    gone, back = False, None
    while clock() - start < limit:
        nbt = None
        try:
            nbt = connect()
            if gone:
                back = back or clock()
                car = read_car(nbt)
                running, wanted = car['running'], car['selected']
                if car['off']:
                    raise SwitchedOff(car)
                if running and running != wanted:
                    raise RuntimeError('The new version did not start, so the head unit went back to %s by itself. '
                                       'Save the logs and report it.' % car['versions'].get(running, 'the old one'))
                if running and exists(nbt, '%s/slot-%s/%s' % (RT_DIR, running, SLOT_PROVEN)):
                    return car['versions'].get(running, '?')
                if not running and 'running=none' in nbt.run("cat '%s'" % SLOT_INFO, check=False)[1].decode('ascii', 'replace'):
                    raise RuntimeError('iDrive is back, without CarPlay / Android Auto: %s crashed at its first start or is not '
                                       'complete, so iDrive leaves it out.\nNext: save the logs and report it. Then uninstall, '
                                       'or install another version.' % (car['broken'] or 'the version on it'))
                # the loader writes this file at every start, whatever it then starts: without it iDrive never ran it
                if clock() - back > load_limit and not exists(nbt, SLOT_INFO):
                    raise RuntimeError(NOT_LOADED)
                say('It is back. Checking the new version for 2 minutes: leave the ignition on, do not lock the car.')
            elif clock() - start > down_limit:
                raise RuntimeError('The head unit does not seem to have restarted. Hold the power button for about '
                                   '30 seconds.')
        except (InstallError, OSError, EOFError):
            if not gone:
                say('Restarting. This takes a minute or two.')
            gone = True
        finally:
            if nbt:
                nbt.close()
        sleep(5)
    raise RuntimeError('No answer about the 2-minute check. Look at the iDrive screen: a green box means it is fine.\n'
                       'Next: connect again. Step 2 then shows which version runs.')


# --------------------------------------------------------------------------------------------------------------------
# when something went wrong: what is on the car now. Only what is certain.
LOST, SILENT = 'The connection to the car was lost.', 'The car stopped answering.'


class Trouble(RuntimeError):
    """An error at another step, or with another large line, than the job it happened in."""

    def __init__(self, text, step=None, title=None):
        super().__init__(text)
        self.step, self.title = step, title


def said(exc):
    return str(exc) if isinstance(exc, (InstallError, RuntimeError)) else '%s: %s' % (type(exc).__name__, exc)


class Stages:
    """How far engine.install() got, from what it logs."""
    BEFORE, WRITING, LAST_STEPS, DONE = range(4)

    def __init__(self):
        self.stage, self.running = self.BEFORE, None

    def log(self, text):
        for target in 'AB':
            for running in ('A', 'B', engine.tr('slot_none')):
                if text == engine.tr('slot_target') % (target, running):
                    self.stage, self.running = self.WRITING, running.lower()
        if self.stage == self.WRITING and text.endswith(' files unchanged, not written again'):
            self.stage = self.LAST_STEPS
        elif text == engine.tr('done_install'):
            self.stage = self.DONE

    def left(self, before, now):
        """before, now: what read_car() said before the install and after it failed (None: no answer any more)."""
        if self.stage == self.BEFORE:
            return 'No version on your car was changed.'
        if self.stage == self.DONE:
            raise Trouble('The install is complete, only the connection was lost after it.\n'
                          'Next: connect again, then restart iDrive.', 1, 'Connection lost')
        runs = before['versions'].get(self.running)
        runs = 'Your car still runs %s. ' % runs if runs and (not now or now['running'] == self.running) else ''
        again = 'install again' if now else 'check the cable, then install again'
        if self.stage == self.WRITING:
            return '%sThe unfinished copy next to it will not start.\nNext: %s.' % (runs, again) if runs else (
                'The unfinished copy on the car will not start.\nNext: %s.' % again)
        return '%sThe new files are there, but the last steps are not finished.\nNext: %s, before you restart iDrive.' % (
            runs, again)


def left_unchanged(before, now):
    return 'Nothing was changed on your car.'


def left_options(before, now):
    return 'Some of the settings may be changed already.\nNext: open "Cluster and HUD..." again to see them.'


def left_uninstall(before, now):
    return 'Part of it may be removed already.\nNext: uninstall again.'


def left_back(before, now):
    if not now:
        return ('It is not certain whether the car got it.\nNext: check the cable, then connect again. Step 2 shows which '
                'version starts next.')
    if now['selected'] != before['selected']:
        return 'The car is set to the previous version all the same.\nNext: restart iDrive.'
    return 'Nothing was changed on your car.'


# --------------------------------------------------------------------------------------------------------------------
# the look: one dark scheme, graphite with the red of an F10's instrument lighting at night (measured in
# a photo: 'accent' the needles, 'lit' where they glow most). As red is the accent, what failed is in the yellow of a
# warning light. Colours by what they are for.
UI = {
    'page': '#17191C', 'side': '#1F2226', 'raised': '#2C3035', 'hover': '#3A3F46', 'field': '#131517',
    'line': '#4A5058', 'text': '#F2F3F4', 'soft': '#C9CDD2', 'muted': '#9FA5AC', 'off': '#7D848C',
    'accent': '#C73123', 'accent_hover': '#D93425', 'on_accent': '#FFFFFF', 'lit': '#DE3425', 'now': '#351D1B',
    'ok': '#74D3A0', 'on_ok': '#08220F', 'bad': '#F2C14E', 'on_bad': '#241A02', 'glass': '#0C0D0F', 'unlit': '#22262B',
}
TILES = ('#DE3425', '#74D3A0', '#6DB7E8', '#C9CDD2', '#6DB7E8', '#C9CDD2', '#DE3425', '#74D3A0')


def sharp_text():
    """Windows: draw at the display's own resolution, not enlarged (blurry). Before the first window."""
    if sys.platform == 'win32':
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass


def picture(root, width, height, back, boxes):
    """An image of round-cornered boxes with smooth edges (Tk draws curves jagged). A box: (x, y, w, h, radius, fill,
    line colour or None, line width); later boxes on top. A circle is a box with radius w / 2."""
    def rgb(colour):
        return tuple(int(colour[i:i + 2], 16) for i in (1, 3, 5))

    pixels = [[rgb(back)] * width for _ in range(height)]
    for x, y, w, h, radius, fill, line, thick in boxes:
        fill, line = rgb(fill), rgb(line or fill)
        for row in range(max(0, int(y)), min(height, int(y + h) + 1)):
            for column in range(max(0, int(x)), min(width, int(x + w) + 1)):
                dx = abs(column + 0.5 - x - w / 2.0) - w / 2.0 + radius
                dy = abs(row + 0.5 - y - h / 2.0) - h / 2.0 + radius
                edge = (max(dx, 0) ** 2 + max(dy, 0) ** 2) ** 0.5 + min(max(dx, dy), 0) - radius
                part = min(1.0, max(0.0, 0.5 - edge))
                if part:
                    inner = min(1.0, max(0.0, 0.5 - edge - thick))
                    old = pixels[row][column]
                    pixels[row][column] = tuple(
                        int(round(old[i] * (1 - part) + (line[i] * (1 - inner) + fill[i] * inner) * part))
                        for i in range(3))
    import tkinter as tk
    image = tk.PhotoImage(master=root, width=width, height=height)
    image.put(' '.join('{%s}' % ' '.join('#%02x%02x%02x' % p for p in row) for row in pixels))
    return image


def set_style(root, ttk):
    """The ttk styles. Returns (px, fonts, images); px() scales a length to the display (Tk does that for fonts
    only); the images must be kept, Tk forgets them otherwise."""
    from tkinter import font as tkfont
    scale = max(1.0, root.winfo_fpixels('1i') / 96.0)

    def px(n):
        return int(round(n * scale))

    base = tkfont.nametofont('TkDefaultFont')
    size = 13 if sys.platform == 'darwin' else 10        # macOS counts 72 points to the inch, the others 96
    family, have = base.actual('family'), set(tkfont.families(root))
    large = next((f for f in ('Segoe UI Variable Display', 'Segoe UI') if f in have), family)
    fixed = next((f for f in ('Consolas', 'Menlo', 'DejaVu Sans Mono') if f in have),
                 tkfont.nametofont('TkFixedFont').actual('family'))
    base.configure(size=size)
    fonts = {
        'base': base,
        'state': tkfont.Font(root, family=large, size=size + 18, weight='bold'),
        'title': tkfont.Font(root, family=large, size=size + 5, weight='bold'),
        'lead': tkfont.Font(root, family=family, size=size + 1),
        'step': tkfont.Font(root, family=family, size=size + 1, weight='bold'),
        'bold': tkfont.Font(root, family=family, size=size, weight='bold'),
        'small': tkfont.Font(root, family=family, size=size - 1),
        'log': tkfont.Font(root, family=fixed, size=size - 1),
    }
    c, images = UI, []
    style = ttk.Style(root)
    style.theme_use('clam')     # the one theme that takes colours on Windows, macOS and Linux
    style.configure('.', background=c['side'], foreground=c['text'], font=base, focuscolor=c['accent'])
    style.configure('Head.TLabel', font=fonts['title'])
    style.configure('Step.TLabel', font=fonts['step'])
    style.configure('Mute.TLabel', foreground=c['muted'], font=fonts['small'])
    style.configure('TSeparator', background=c['line'])

    def box(back, fill, line, radius=6, thick=1, wide=None):
        side = px(wide or 2 * radius + 12)
        images.append(picture(root, side, side, back, [(0, 0, side, side, px(radius), fill, line, px(thick))]))
        return images[-1]

    def skin(name, normal, *states):
        style.element_create(name, 'image', normal, *states, border=px(7), padding=0, sticky='nswe')

    # the steps: a plain row, and the tinted one of the step to do now
    skin('Now.row', box(c['side'], c['now'], None, 9))
    style.layout('Now.Row.TFrame', [('Now.row', {'sticky': 'nswe'})])
    style.configure('Now.TFrame', background=c['now'])
    style.configure('Now.TLabel', background=c['now'])
    style.configure('Now.Step.TLabel', background=c['now'])
    style.configure('Now.Mute.TLabel', background=c['now'], foreground=c['text'])
    style.configure('Failed.Now.Mute.TLabel', foreground=c['bad'])

    def button(name, back, fill, text, line, hover, pad, font, off_line):
        """back: the colour the button stands on, for its corners."""
        skin(name + '.skin', box(back, fill, line), ('disabled', box(back, back, off_line)),
             ('pressed', box(back, hover, line)), ('active', box(back, hover, line)),
             ('focus', box(back, fill, c['text'], thick=2)))
        style.layout(name, [(name + '.skin', {'sticky': 'nswe', 'children': [
            ('Button.padding', {'sticky': 'nswe', 'children': [('Button.label', {'sticky': 'nswe'})]})]})])
        style.configure(name, background=fill, foreground=text, padding=pad, font=font, anchor='center')
        style.map(name, background=[('disabled', back), ('pressed', hover), ('active', hover)],
                  foreground=[('disabled', c['off'])])

    pad, slim = (px(12), px(7)), (px(6), px(4))
    side, page, now = c['side'], c['page'], c['now']
    button('TButton', side, c['raised'], c['text'], None, c['hover'], pad, base, side)
    button('Accent.TButton', side, c['accent'], c['on_accent'], None, c['accent_hover'], pad, fonts['bold'], side)
    button('Now.Accent.TButton', now, c['accent'], c['on_accent'], None, c['accent_hover'], pad, fonts['bold'], now)
    button('Quiet.TButton', side, side, c['soft'], None, c['raised'], slim, base, side)
    button('Danger.TButton', side, side, c['muted'], None, c['raised'], slim, base, side)
    button('Page.TButton', page, c['raised'], c['text'], None, c['hover'], pad, base, page)
    button('Page.Accent.TButton', page, c['accent'], c['on_accent'], None, c['accent_hover'], pad, fonts['bold'], page)
    button('Here.Quiet.TButton', side, side, c['text'], None, c['raised'], slim, fonts['bold'], side)
    for name, back in (('TEntry', side), ('Now.TEntry', now), ('Page.TEntry', page)):
        skin(name + '.skin', box(back, c['field'], c['line']), ('focus', box(back, c['field'], c['lit'], thick=2)))
        style.layout(name, [(name + '.skin', {'sticky': 'nswe', 'children': [
            ('Entry.padding', {'sticky': 'nswe', 'children': [('Entry.textarea', {'sticky': 'nswe'})]})]})])
        style.configure(name, padding=(px(9), px(6)), insertcolor=c['text'], foreground=c['text'],
                        selectbackground=c['accent'], selectforeground=c['on_accent'])
    for name in ('TRadiobutton', 'TCheckbutton'):
        style.configure(name, indicatorsize=px(13), indicatormargin=(0, 0, px(8), 0), padding=(0, px(3)),
                        indicatorbackground=c['field'], indicatorforeground=c['on_accent'],
                        upperbordercolor=c['muted'], lowerbordercolor=c['muted'])
        style.map(name, background=[('active', c['side'])], indicatorbackground=[('selected', c['accent'])])
    for name, fill in (('Bar.trough', c['raised']), ('Bar.pbar', c['lit'])):
        images.append(picture(root, px(24), px(8), page, [(0, 0, px(24), px(8), px(4), fill, None, 0)]))
        style.element_create(name, 'image', images[-1], border=(px(4), 0), sticky='nswe')
    style.layout('Horizontal.TProgressbar', [('Bar.trough', {'sticky': 'ew', 'children': [
        ('Bar.pbar', {'side': 'left', 'sticky': ''})]})])
    for name, back in (('Page.Vertical.TScrollbar', page), ('Vertical.TScrollbar', side)):
        thumb = c['line']
        style.layout(name, [('Vertical.Scrollbar.trough', {'sticky': 'ns', 'children': [
            ('Vertical.Scrollbar.thumb', {'expand': '1', 'sticky': 'nswe'})]})])
        style.configure(name, background=thumb, troughcolor=back, bordercolor=back, lightcolor=thumb,
                        darkcolor=thumb, gripcount=0, width=px(10))
        fills = [('disabled', back), ('active', c['off'])]      # nothing to scroll: no thumb
        style.map(name, background=fills, lightcolor=fills, darkcolor=fills)
    # the choice of a version, and its list (no ttk widget)
    style.configure('TCombobox', padding=(px(9), px(5)), arrowsize=px(14), relief='flat')
    for option in ('fieldbackground', 'background', 'bordercolor', 'lightcolor', 'darkcolor'):
        style.map('TCombobox', **{option: [('disabled', side), ('active', c['hover']), ('', c['raised'])]})
    style.map('TCombobox', foreground=[('disabled', c['off']), ('', c['text'])],
              arrowcolor=[('disabled', c['off']), ('', c['soft'])], selectbackground=[('', c['raised'])],
              selectforeground=[('', c['text'])], bordercolor=[('focus', c['text']), ('', c['raised'])])
    for option, value in (('background', c['raised']), ('foreground', c['text']), ('selectBackground', c['accent']),
                          ('selectForeground', c['on_accent']), ('font', base), ('borderWidth', 0),
                          ('highlightThickness', 0)):
        root.option_add('*TCombobox*Listbox.' + option, value)
    return px, fonts, images


def dark_title(window):
    """Windows: the title bar in dark too (Windows 10 20H1 and later; others keep theirs)."""
    if sys.platform == 'win32':
        try:
            import ctypes
            window.update_idletasks()
            on = ctypes.c_int(1)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(ctypes.windll.user32.GetParent(window.winfo_id()), 20,
                                                       ctypes.byref(on), ctypes.sizeof(on))
        except Exception:
            pass


def app_icon(root):
    """Windows: the app's own icon, from the .exe or from easy.ico next to this file."""
    if sys.platform == 'win32':
        try:
            root.iconbitmap(default=sys.executable if getattr(sys, 'frozen', False) else
                            str(Path(__file__).with_name('easy.ico')))
        except Exception:
            pass


def call_back(window):
    """Windows: the taskbar button flashes until the window is looked at, unless it is in front already."""
    if sys.platform == 'win32':
        try:
            import ctypes
            from ctypes import wintypes

            class Flash(ctypes.Structure):
                _fields_ = [('size', wintypes.UINT), ('window', wintypes.HWND), ('how', wintypes.DWORD),
                            ('count', wintypes.UINT), ('pause', wintypes.DWORD)]
            user = ctypes.windll.user32
            user.GetParent.restype = user.GetForegroundWindow.restype = wintypes.HWND
            user.GetParent.argtypes = [wintypes.HWND]
            top, front = user.GetParent(window.winfo_id()), user.GetForegroundWindow()
            ours = wintypes.DWORD()
            user.GetWindowThreadProcessId(wintypes.HWND(front), ctypes.byref(ours))
            if ours.value != os.getpid():       # in front: this window, or a pop-up of it
                user.FlashWindowEx(ctypes.byref(Flash(ctypes.sizeof(Flash), top, 3 | 12, 0, 0)))
        except Exception:
            pass


# What stands out in the large message: for people who only glance at it.
BOLD = re.compile('|'.join((
    'iDrive is still starting', 'SSH was never unlocked', 'wait a minute', 'ENET cable in', 'Ignition on',
    '(?:leave the )?ignition on', r'Next: [^\n]+', r'ts&SK412', 'FAT32', 'It ends with an error', '[Ll]eave the stick in',
    'can brick the unit', 'Eject (?:it first|the stick)', r'HU Tool(?: \([^)\n]+\))?', 'Settings > Software update > Update software',
    'Wait a few minutes', 'wait 30-40 minutes', 'Take the stick out', 'Serial port', 'FeatureInstaller',
    'OBD / ENET cable', 'get a newer NBT Easy Installer first', 'The stick is ready', 'Only one version is on the car',
    'VPN off', 'REMOTE_HMI and TERMINAL_UI', 'do not lock the car', 'Leave the cable in', 'type its password',
    'hold BACK', 'Hold the power button', 'Now restart iDrive', 'Restart iDrive', 'needs internet', 'No internet',
    'wrong user or password', 'Your car still runs', 'No version on your car was changed', 'Nothing was changed on your car',
    'This try changed nothing on your car', 'will not start', 'still trying', 'longer than usual', 'install is complete', r'\b20\d\d\.\d+\.\d+[\w.+-]*\w', r'"[^"\n]+"')))


class Message:
    """The text under the large line: read only, as high as it needs, with the words of BOLD in bold."""

    def __init__(self, parent, tk, fonts):
        self.text = ''
        self.box = tk.Text(parent, height=5, width=20, wrap='word', state='disabled', font=fonts['lead'], relief='flat',
                           borderwidth=0, highlightthickness=0, padx=0, pady=0, background=UI['page'], takefocus=0,
                           foreground=UI['soft'], selectbackground=UI['accent'], selectforeground=UI['on_accent'],
                           cursor='arrow')
        self.box.tag_configure('bold', font=fonts['step'], foreground=UI['text'])
        self.box.bind('<Configure>', lambda event: self.fit())

    def configure(self, text):
        self.text = text
        self.box.configure(state='normal')
        self.box.delete('1.0', 'end')
        end = 0
        for found in BOLD.finditer(text):
            self.box.insert('end', text[end:found.start()], '', found.group(), 'bold')
            end = found.end()
        self.box.insert('end', text[end:])
        self.box.configure(state='disabled')
        self.fit()

    def fit(self):
        lines = self.box.tk.call(self.box, 'count', '-displaylines', '1.0', 'end')
        lines = int(lines[0] if isinstance(lines, tuple) else lines or 1)
        if int(self.box.cget('height')) != max(5, lines):
            self.box.configure(height=max(5, lines))


class Link:
    """The picture on the screen: this laptop, the cable and the head unit, as the app last saw them."""

    def __init__(self, parent, tk, px, fonts):
        self.px, self.fonts, self.phase = px, fonts, 0
        self.version = self.car = self.car_version = ''
        self.state, self.running, self.moving = 'off', False, False
        self.canvas = tk.Canvas(parent, background=UI['page'], highlightthickness=0, height=px(150), width=px(300))
        self.canvas.bind('<Configure>', lambda event: self.draw())
        line, dark, thick = UI['muted'], UI['glass'], px(2)

        def draw(width, height, boxes):
            return picture(parent, px(width), px(height), UI['page'],
                           [tuple(px(v) for v in b[:5]) + (b[5], b[6], thick) for b in boxes])

        def tiles(on):
            return [(20 + 38 * (i % 4), 17 + 32 * (i // 4), 24, 24, 6, TILES[i] if on else UI['unlit'], None)
                    for i in range(8)]

        package = [(47, 24, 26, 26, 6, UI['lit'], None)]
        laptop = [(10, 2, 100, 70, 7, dark, line), (0, 76, 120, 8, 4, line, None)]
        unit = [(0, 2, 178, 82, 9, dark, line)]
        self.images = {('laptop', False): draw(120, 86, laptop), ('laptop', True): draw(120, 86, laptop + package),
                       ('unit', False): draw(178, 86, unit + tiles(False)), ('unit', True): draw(178, 86, unit + tiles(True)),
                       'dot': draw(10, 10, [(0, 0, 10, 10, 5, UI['lit'], None)])}

    def show(self, **now):
        """version: downloaded here; state: 'off', 'on', 'lost'; car, car_version: the lines under the head unit;
        running: that version runs; moving: something is going over the cable."""
        vars(self).update(now)
        self.draw()

    def draw(self):
        canvas, px = self.canvas, self.px
        width, height = canvas.winfo_width(), canvas.winfo_height()
        canvas.delete('all')
        if width < px(330) or height < px(130):
            return
        margin = max(0, (width - px(520)) // 2)
        left, right, top = margin, width - margin, max(0, (height - px(134)) // 2)
        middle = top + px(43)
        canvas.create_image(left, top, anchor='nw', image=self.images['laptop', bool(self.version)])
        canvas.create_image(right, top, anchor='ne', image=self.images['unit', self.running])
        start, end = left + px(122), right - px(180)
        colour = {'on': UI['ok'], 'lost': UI['bad']}.get(self.state, UI['line'])
        if self.state == 'on' or self.moving:
            canvas.create_line(start, middle, end, middle, fill=UI['line'] if self.moving else colour, width=px(3))
        else:                       # not connected: a gap in the cable
            gap = px(9)
            centre = (start + end) // 2
            for a, b, plug in ((start, centre - gap, centre - gap), (centre + gap, end, centre + gap)):
                canvas.create_line(a, middle, b, middle, fill=colour, width=px(3))
                canvas.create_line(plug, middle - px(7), plug, middle + px(7), fill=colour, width=px(3))
        if self.moving:
            for i in range(3):
                part = (self.phase / 60.0 + i / 3.0) % 1.0
                canvas.create_image(start + px(5) + (end - start - px(10)) * part, middle, image=self.images['dot'])
        for x, name, below in ((left + px(60), 'This laptop', self.version or 'Nothing downloaded'),
                               (right - px(89), 'Your BMW', self.car_version or self.car)):
            canvas.create_text(x, top + px(98), text=name, fill=UI['text'], font=self.fonts['bold'], anchor='n')
            canvas.create_text(x, top + px(116), text=below, fill=UI['muted'], font=self.fonts['small'], anchor='n')

    def tick(self):
        if self.moving:
            self.phase = (self.phase + 1) % 60
            self.draw()


# --------------------------------------------------------------------------------------------------------------------
# the window
class Unlock:
    """The window that opens SSH on a stock NBT, one page at a time. Nothing is locked: every page can be opened from the
    marks at the top. The work is nbt_ssh_unlock's; the unlock file is the user's own, this app never makes it."""
    PAGES = [
        ('File', 'Get your unlock file',
         'A small file named UPDxxxxx.bin. This app does not make it.\n'
         '- Free: make it with HU Tool (Patching > NBT-SSH > Generate).\n'
         '- Only use a file you trust. A wrong one can brick the unit, and this app cannot tell if it is the right one '
         'for your car.'),
        ('Stick', 'Put it on a USB stick',
         'Use an empty stick, formatted as FAT32. This app copies the file, names it right and checks the copy.\n'
         '- Eject the stick before you pull it out: a half-written file can brick the unit.'),
        ('Update', 'Run it in the car',
         '- Ignition on, stick in.\n'
         '- iDrive: Settings > Software update > Update software.\n'
         '- It ends with an error. That is normal, it does not mean it failed.'),
        ('Restart', 'Restart iDrive',
         'Leave the stick in, connect the ENET cable, then restart. A few minutes after that SSH should be open.'),
        ('Keep', 'Keep SSH open',
         'One last thing: without this, SSH can close again when the stick comes out.'),
    ]
    OTHER = ('This window uses the USB stick way. Others, not in this app:\n'
             '- Serial port: free, but you have to open the unit.\n'
             '- FeatureInstaller: paid.\n'
             '- OBD / ENET cable: experimental. Better wait until valinet supports it.')

    def __init__(self, app):
        self.app, self.page, self.busy = app, 0, False
        self.source = self.stick = self.written = self.found = self.over = None
        self.seen = self.restarted = False      # past the update in the car; the restart was sent
        tk, ttk, px, fonts = app.tk, app.ttk, app.px, app.fonts
        self.window = app.popup('Unlock SSH (first time)')
        self.window.columnconfigure(0, weight=1)

        # --- the marks of the pages
        top = ttk.Frame(self.window, padding=(px(18), px(12)))
        top.grid(row=0, column=0, sticky='ew')
        self.marks = []
        for i, (name, _, _) in enumerate(self.PAGES):
            top.columnconfigure(i, weight=1)
            cell = ttk.Frame(top)
            cell.grid(row=0, column=i)
            mark = ttk.Label(cell, compound='center', font=fonts['bold'])
            mark.pack(side='left', padx=(0, px(2)))
            mark.bind('<Button-1>', lambda event, i=i: self.busy or self.show(i))
            button = ttk.Button(cell, text=name, width=0, style='Quiet.TButton', command=lambda i=i: self.show(i))
            button.pack(side='left')
            self.marks.append((mark, button))

        # --- the page
        page = tk.Frame(self.window, background=UI['page'], padx=px(32), pady=px(20))
        page.grid(row=1, column=0, sticky='nsew')
        page.columnconfigure(0, weight=1, minsize=px(580))
        page.rowconfigure(2, minsize=px(118))
        page.rowconfigure(3, minsize=px(92))
        page.rowconfigure(4, minsize=px(16))

        def text(parent, font, colour, **more):
            return tk.Label(parent, background=UI['page'], foreground=UI[colour], font=fonts[font], anchor='w',
                            justify='left', padx=0, **more)
        self.where = text(page, 'bold', 'soft')
        self.where.grid(row=0, column=0, sticky='w')
        self.title = text(page, 'state', 'text')
        self.title.grid(row=1, column=0, sticky='w', pady=(px(2), px(2)))
        self.message = Message(page, tk, fonts)
        self.message.box.grid(row=2, column=0, sticky='new')
        fields = tk.Frame(page, background=UI['page'])
        fields.grid(row=3, column=0, sticky='new')
        fields.columnconfigure(1, weight=1)
        self.digits, self.lines = tk.StringVar(), {}
        for row, (key, name) in enumerate((('file', 'Unlock file'), ('stick', 'USB stick'),
                                           ('vin', 'Last 5 of the VIN (optional)'), ('password', 'Head unit password'))):
            label = text(fields, 'base', 'soft', text=name)
            label.grid(row=row, column=0, sticky='w', padx=(0, px(14)), pady=px(3))
            if key in ('file', 'stick'):
                value = text(fields, 'bold', 'text')
            else:
                value = ttk.Entry(fields, font=fonts['base'], width=24, style='Page.TEntry',
                                  textvariable=self.digits if key == 'vin' else app.password,
                                  show='' if key == 'vin' else '\u2022')
                value.bind('<Return>', lambda event: self.primary.invoke())
            value.grid(row=row, column=1, sticky='w', pady=px(3))
            self.lines[key] = (label, value)
        self.hint = text(fields, 'small', 'muted', text='Often it is ts&SK412. It is never saved.')
        self.hint.grid(row=4, column=1, sticky='w')
        self.bar = ttk.Progressbar(page, mode='indeterminate')
        self.bar.grid(row=4, column=0, sticky='ew')
        self.bar.grid_remove()
        foot = tk.Frame(page, background=UI['page'])
        foot.grid(row=5, column=0, sticky='ew', pady=(px(8), 0))
        self.back = ttk.Button(foot, text='Back', style='Page.TButton', command=lambda: self.show(self.page - 1))
        self.primary = ttk.Button(foot, style='Page.Accent.TButton')
        self.primary.pack(side='right')
        self.second = ttk.Button(foot, style='Page.TButton')
        self.skip = ttk.Button(foot, text='Skip', style='Page.TButton', command=lambda: self.show(self.page + 1))
        self.show(0)
        app.place(self.window)
        self.look()

    def alive(self):
        return bool(self.window.winfo_exists())

    def show(self, page, message=None, title=None, colour='text'):
        """This page; with another title and message when something happened on it."""
        self.page, self.over = page, None
        self.seen = self.seen or page > 2
        self.where.configure(text='Unlock SSH, %d of %d' % (page + 1, len(self.PAGES)))
        self.title.configure(text=title or self.PAGES[page][1], foreground=UI[colour])
        self.message.configure(text=message or self.PAGES[page][2])
        self.refresh()
        if page == 4 and not self.busy:
            self.lines['password'][1].focus_set()

    def finish(self, title, message):
        """Nothing left to do here."""
        self.show(4, message, title, 'ok')
        self.over = True
        self.where.configure(text='Unlock SSH')
        self.refresh()

    def refresh(self):
        app, page = self.app, self.page
        done = [self.over or self.source, self.over or self.written, self.over or self.seen, self.over or self.found,
                self.over]
        for i, (mark, button) in enumerate(self.marks):
            state = 'done' if done[i] else 'now' if i == page else 'later'
            mark.configure(image=app.marks[state, False], text='\u2713' if done[i] else str(i + 1), foreground=UI[
                {'done': 'on_ok', 'now': 'on_accent', 'later': 'muted'}[state]])
            button.configure(style='Here.Quiet.TButton' if i == page and not self.over else 'Quiet.TButton')
        shown = () if self.over else {0: ('file',) if self.source else (), 1: ('file', 'stick', 'vin'),
                                      4: ('password',)}.get(page, ())
        for key, widgets in self.lines.items():
            for widget in widgets:
                widget.grid() if key in shown else widget.grid_remove()
        self.hint.grid() if 'password' in shown else self.hint.grid_remove()
        self.lines['file'][1].configure(text=self.short(os.path.basename(self.source or '') or 'not chosen yet'))
        self.lines['stick'][1].configure(text=self.short(self.stick or 'not chosen yet'))

        # one filled button: what to do now. Next to it what else there is.
        second = None
        if self.over:
            first = ('Close', self.window.destroy) if app.car else ('Connect to my car', self.connect)
        elif page == 0:
            first = ('Next', lambda: self.show(1)) if self.source else ('Choose the file...', self.choose_file)
            second = ('Other file...', self.choose_file) if self.source else (
                'Other ways', lambda: self.show(0, self.OTHER, 'Other ways to unlock'))
        elif page == 1:
            first = ('Write the stick', self.write) if self.stick else ('Choose the stick...', self.choose_stick)
            second = ('Other stick...', self.choose_stick) if self.stick else None
        elif page == 2:
            first = ('I saw the error', lambda: self.show(3))
        elif page == 3:
            first, second = ('Restart iDrive', self.restart), ('Find SSH', self.find)
            if self.restarted:
                first, second = second, ('Restart again', self.restart)
        else:
            first = ('Keep SSH open', self.keep)
            second = ('Connect to my car', self.connect) if self.found and not app.car else None
        self.primary.configure(text=first[0], command=first[1])
        for button, on in ((self.second, second), (self.skip, page in (0, 1, 3) and not self.over
                                                   and first[0] != 'Next'), (self.back, page and not self.over)):
            button.pack_forget()
            if on:
                button.pack(side='left' if button is self.back else 'right', padx=(0, self.app.px(8)))
        if second:
            self.second.configure(text=second[0], command=second[1])
        for button in [b for _, b in self.marks] + [self.primary, self.second, self.skip, self.back]:
            button.configure(state='disabled' if self.busy else 'normal')

    @staticmethod
    def short(text):
        return text if len(text) <= 46 else '...' + text[-43:]

    def run(self, title, message, job, done, failed):
        """job() in the background; failed: the large line when it went wrong. The window can be closed meanwhile."""
        if self.app.busy:
            self.message.configure(text='The other window is still working. Wait until it is done, then try again.')
            return
        self.busy = True
        self.show(self.page, message, title)
        self.bar.grid()
        self.bar.start(15)

        def ended(show):
            def end(result):
                self.busy = False
                if self.alive():
                    self.bar.stop()
                    self.bar.grid_remove()
                    show(result)
            return end
        self.app.background(job, ended(done), ended(
            failed if callable(failed) else lambda error: self.show(self.page, error, failed, 'bad')))

    def look(self):
        """Some cars are open already: then say so, unless the user has started. Not a job: nothing waits for it."""
        app = self.app
        host = (app.hosts or [engine.DEFAULT_HOST])[0]
        if app.car:
            self.finish('Already unlocked', 'You are connected to your car. There is nothing to unlock.')
            return

        def tell(port):
            if not port or not self.alive() or self.busy or self.page or self.source:
                return
            if port == unlock.UNLOCK_PORT:
                self.found = (host, port)
                self.show(4, 'Your car already lets this app in, on port %d. Only this is left: without it, SSH can close '
                             'again when the stick comes out.' % port)
            else:
                self.finish('Already unlocked', 'Your car already answers. You do not need to unlock it.\n'
                                                'Next: connect, then install.')
        threading.Thread(target=lambda: app.events.put(lambda port=unlock.ssh_port(host, app.ports): tell(port)),
                         daemon=True).start()

    # --- the pages' actions
    def choose_file(self):
        path = self.app.files.askopenfilename(parent=self.window, title='Your UPDxxxxx.bin from HU Tool',
                                              filetypes=[('NBT unlock file', '*.bin'), ('All files', '*.*')])
        if path and self.alive():
            self.source, self.written = path, None
            self.show(0)

    def choose_stick(self):
        path = self.app.files.askdirectory(parent=self.window, title='The USB stick (its drive)')
        if path and self.alive():
            self.stick, self.written = path, None
            self.show(1)

    def write(self):
        if not self.source:
            self.show(0, 'Choose the unlock file first, then the stick.')
            return
        source, stick, digits = self.source, self.stick, self.digits.get()      # not in the thread: Tk

        def done(written):
            self.written = written
            self.show(2, 'The stick is ready (%s). Eject it first, then take it to the car.\n%s' % (
                os.path.basename(str(written)), self.PAGES[2][2]))
        self.run('Writing the stick', 'Copying the file and checking the copy.',
                 lambda: unlock.prepare_stick(source, stick, digits), done, 'Stick not ready')

    def restart(self):
        host = (self.app.hosts or [engine.DEFAULT_HOST])[0]

        def done(_):
            self.restarted = True
            self.show(3, '- Leave the stick in and the ignition on.\n- Wait a few minutes, until iDrive is back.\n'
                         '- Then click "Find SSH".', 'iDrive is restarting')
        self.run('Restarting iDrive', 'Sending the restart over the cable. Leave the stick in.',
                 lambda: engine.reboot(None, self.app.log, host=host), done, 'Restart not sent')

    def find(self):
        def done(found):
            self.found = found
            self.show(4, 'It worked, SSH is open (%s, port %d).\n%s' % (found + (self.PAGES[4][2],)))

        def failed(error):
            self.restarted = True
            self.show(3, '- Just restarted? Wait a few minutes, then "Find SSH" again.\n'
                         '- Still nothing? Leave the stick in and the ignition on, wait 30-40 minutes without touching '
                         'anything, then "Find SSH" again.' if 'never unlocked' in error else error, 'Not open yet'
                      if 'never unlocked' in error else 'Car not found', 'bad')
        self.run('Looking for SSH', 'Leave the stick in.',
                 lambda: find_car(self.app.log, self.app.hosts, self.app.ports), done, failed)

    def keep(self):
        app, password, found = self.app, self.app.password.get(), self.found
        if not password:
            self.show(4, 'Type the head unit password first.')
            return

        def job():
            host, port = found or find_car(lambda text: None, app.hosts, app.ports)
            nbt = engine.Nbt(host, port, 'root', password=password, log=app.log)
            try:
                return unlock.make_permanent(nbt, app.log)
            finally:
                nbt.close()
        self.run('Keeping SSH open', 'Storing the setting on the head unit. Leave the cable in.', job,
                 lambda _: self.finish('SSH stays open', 'The head unit confirmed that it is stored.\n- Take the stick out.\n'
                                                         '- Next: connect, then install.\n- Keep the stick until '
                                                         'you have connected once after a restart.'), 'Not stored')

    def connect(self):
        if self.app.busy:
            return
        self.window.destroy()
        self.app.do_connect()


class UsbStick:
    """Installing without the cable: choose what, write the stick, read what to do in the car."""
    CIC = ('- Start the car and wait until iDrive is fully up. Only then plug the stick in, at the glovebox USB port.\n')
    CIC_NEEDS = ('- Only the CIC with the wide screen (8.8" or 10.2").\n'
                 '- REMOTE_HMI has to be on in the coding, or nothing shows up.\n')
    RISK = '- New, and not tried in a car by us. If the screen does not start any more after it, we know of no sure repair.'
    # key, in the list, what to know before, in the car
    WHAT = [
        ('nbt', 'NBT: install CarPlay and Android Auto',
         '- Only for the NBT: the version line on the iDrive screen starts with NBT_.\n'
         '- REMOTE_HMI and TERMINAL_UI have to be on in the coding, or nothing shows up.\n' + RISK,
         '- Ignition on, engine running or battery well charged. Stick in.\n'
         '- iDrive: Settings > Software update > Update software. Do not switch anything off.\n'
         '- An error at the end does not have to mean it failed. Go on.\n'
         '- Take the stick OUT. Hold the volume knob for about 30 seconds, until iDrive restarts.\n'
         '- Leave it on for 3 minutes. Then plug in the phone, or hold BACK.'),
        ('nbt-off', 'NBT: remove it again', '- Takes CarPlay / Android Auto off, with its settings.',
         '- Ignition on, stick in. iDrive: Settings > Software update > Update software.\n'
         '- Take the stick OUT. Hold the volume knob for about 30 seconds, until iDrive restarts.'),
        ('cic-carplay', 'CIC: check it, install or remove CarPlay',
         CIC_NEEDS + '- A menu opens in the car and says if your CIC is supported. Nothing is installed before you choose it.\n'
         '- CarPlay needs two Apple identity files that the project does not include, and this app has none either. Without '
         'them CarPlay will not run.\n' + RISK,
         CIC + '- A menu opens. Read the top line: "CIC Supported" or "CIC Unsupported".\n'
         '- Only looking? Choose Close and take the stick out.\n'
         '- Else choose Install. Leave the stick in until the CIC has restarted by itself.\n'
         '- Then: Multimedia > Apple CarPlay. The same menu also has Uninstall.'),
        ('cic-android', 'CIC: install Android Auto',
         CIC_NEEDS + '- It installs AT ONCE when you plug the stick in, without asking. Check the CIC with the CarPlay stick '
         'first.\n' + RISK,
         CIC + '- It starts by itself and shows its progress. Do not switch anything off.\n'
         '- Leave the stick in until the CIC has restarted by itself. Then take it out.\n'
         '- Plug in the phone: Multimedia > Android Auto.\n'
         '- An error? The file AAINSTALL.TXT on the stick says why.'),
        ('cic-android-off', 'CIC: remove Android Auto', '- Use another stick than for the install, an empty one.',
         CIC + '- Leave the stick in until the CIC has restarted by itself. Then take it out.'),
    ]
    CREDIT = {'nbt': 'valinet', 'cic-carplay': 'wdijahah', 'cic-android': 'josemalm32'}

    def __init__(self, app):
        self.app, self.busy = app, False
        tk, ttk, px, fonts = app.tk, app.ttk, app.px, app.fonts
        self.window = app.popup('Install with a USB stick')
        page = tk.Frame(self.window, background=UI['page'], padx=px(28), pady=px(20))
        page.pack()
        self.title = tk.Label(page, font=fonts['title'], background=UI['page'], anchor='w', padx=0)
        self.title.pack(fill='x')
        tk.Frame(page, background=UI['page'], width=px(570), height=0).pack()       # how wide the texts below are
        self.choice = tk.StringVar(self.window, value='')
        self.list = tk.Frame(page, background=UI['page'])
        self.list.pack(fill='x', pady=(px(8), px(8)))
        for key, name, _, _ in self.WHAT:
            tk.Radiobutton(self.list, text=name, value=key, variable=self.choice, command=self.show, font=fonts['base'],
                           background=UI['page'], foreground=UI['text'], activebackground=UI['page'],
                           activeforeground=UI['text'], selectcolor=UI['side'], highlightthickness=0, borderwidth=0,
                           anchor='w', padx=0, pady=px(3)).pack(fill='x')
        self.text = tk.Label(page, font=fonts['base'], background=UI['page'], foreground=UI['soft'], anchor='nw',
                             justify='left', padx=0, wraplength=px(560), width=1, height=11)
        self.text.pack(fill='x')
        gap = tk.Frame(page, background=UI['page'], height=px(24))
        gap.pack(fill='x')
        gap.pack_propagate(False)
        self.bar = ttk.Progressbar(gap, mode='indeterminate')
        low = tk.Frame(page, background=UI['page'], width=px(560))
        low.pack(fill='x')
        self.main = ttk.Button(low, style='Page.Accent.TButton', command=self.write)
        self.main.pack(side='right')
        ttk.Button(low, text='Close', style='Page.TButton', command=self.window.destroy).pack(side='left')
        self.show()
        app.place(self.window)

    def alive(self):
        return bool(self.window.winfo_exists())

    def what(self):
        return next((w for w in self.WHAT if w[0] == self.choice.get()), None)

    def show(self):
        if self.busy:
            return
        what = self.what()
        by = self.CREDIT.get(what[0].replace('-off', '')) if what else None
        self.title.configure(text='No cable needed', foreground=UI['text'])
        self.text.configure(text='You make the stick here, the car does the rest. Choose what to do.\n\nNot sure which '
                            'screen you have? Close this and click "Does it work in my car?".\n\nUse an EMPTY stick, '
                            'formatted as FAT32, 32 GB or less.' if not what else
                            '%s\n- Software by %s, downloaded from their page.' % (what[2], by))
        self.main.configure(text='Choose the stick...', state='normal' if what else 'disabled')

    def write(self):
        app, what = self.app, self.what()
        if app.busy:
            self.text.configure(text='The other window is still working. Wait until it is done, then try again.')
            return
        path = app.files.askdirectory(parent=self.window, title='The USB stick (its drive)')
        if not path or not self.alive():
            return
        self.busy = True
        for button in self.list.winfo_children() + [self.main]:
            button.configure(state='disabled')
        self.title.configure(text='Making the stick', foreground=UI['text'])
        self.text.configure(text='Downloading the software if it is not here yet, then writing and checking the stick. '
                            'Leave it in.')
        self.bar.pack(fill='x', pady=self.app.px(6))
        self.bar.start(15)

        def end(title, colour, text):
            self.busy = False
            if self.alive():
                self.bar.stop()
                self.bar.pack_forget()
                for button in self.list.winfo_children() + [self.main]:
                    button.configure(state='normal')
                self.main.configure(text='Make another one...')
                self.title.configure(text=title, foreground=UI[colour])
                self.text.configure(text=text)
        app.background(lambda: make_stick(what[0], path, app.log),
                       lambda _: end('The stick is ready', 'ok', '- Eject it in Windows before you pull it out.\n' + what[3]),
                       lambda error: end('Stick not ready', 'bad', error))


def make_stick(kind, path, log, fetch=fetch, cache=None):
    """Write the stick for one of UsbStick.WHAT."""
    drive, names = check_stick(path)
    if STICK_FILE in [name.lower() for name in names]:
        raise InstallError('This is the emergency stick: it switches everything off. Use another one.')
    cache = Path(cache or cache_dir())
    try:
        if kind == 'nbt-off':
            return usb_stick.nbt_stick(drive, None, log)
        if kind == 'nbt':
            folder, before = cache / usb_stick.NBT_TAG, engine.payload_dir
            if not (folder / 'payload' / 'manifest.json').is_file():
                try:
                    get_tagged(usb_stick.NBT_TAG, log, cache=cache, fetch=fetch)
                finally:
                    engine.payload_dir = before         # the steps with the cable go on with the release chosen there
            try:
                return usb_stick.nbt_stick(drive, folder, log)
            except (InstallError, ValueError, KeyError) as exc:
                if 'Payload' not in str(exc):
                    raise
                shutil.rmtree(folder, ignore_errors=True)
                raise InstallError('The download was damaged and is gone now. Try again to get it once more.')
        source = {'cic-carplay': usb_stick.CIC_CARPLAY, 'cic-android': usb_stick.CIC_ANDROID,
                  'cic-android-off': usb_stick.CIC_ANDROID_OFF}[kind]
        log('Getting %s' % source[0])
        try:
            data = usb_stick.get_zip(source, fetch, cache)
        except TROUBLE as exc:
            raise InstallError('The download stopped. %s.' % why(exc))
        target = usb_stick.cic_stick(drive, data)
        log('Written and checked: %s' % drive)
        return target
    except (InstallError, usb_stick.v150.InstallError) as exc:
        raise InstallError(str(exc))
    except OSError as exc:
        raise InstallError('The stick could not be written (%s). Is it write-protected, or pulled out?' % (exc.strerror or exc))


class App:
    STEPS = [('Download', 'Get newest version'), ('Connect', 'Find my car'),
             ('Install', 'Install / Update'), ('Restart', 'Restart iDrive')]
    # the large line: before a step, while it runs, after it, when it went wrong
    BEFORE = ['Get the newest version', 'Connect to your car', 'Ready to install', 'Restart iDrive']
    TITLES = [('Downloading', 'Downloaded', 'Download failed'), ('Connecting', 'Connected', 'Not connected'),
              ('Installing', 'Installed', 'Install failed'), ('Restarting', 'Ready to use', 'Restart not confirmed')]

    def __init__(self, hosts=None, ports=PORTS):
        import tkinter as tk
        from tkinter import filedialog, ttk
        self.tk, self.ttk, self.files = tk, ttk, filedialog
        self.hosts, self.ports = hosts, ports
        self.events = queue.Queue()
        self.busy = False
        self.live, self.live_shown, self.pace = None, 0, Pace()
        self.release = self.address = self.car = self.login = None
        sharp_text()
        self.root = root = tk.Tk()
        root.title('%s %s' % (TITLE, VERSION))
        root.configure(background=UI['side'])
        dark_title(root)
        app_icon(root)
        self.px, self.fonts, self.images = px, fonts, _ = set_style(root, ttk)
        self.online = None          # the releases on GitHub, once the list was asked for
        self.failed = None          # the step that went wrong last
        self.broken = None          # the tag of a damaged download: step 1 then gets that one again
        self.went_back = False      # the user went back to an older version: do not push the newer one
        self.picked = False         # the version was chosen by hand: then also an older one is the next step
        self.unlocking = self.needs = self.checking = self.sticking = None      # those windows, while open
        self.app_out = None         # the version of a newer release of this app, once seen
        self.kept, self.faults = SessionLog(), set()
        root.report_callback_exception = self.unexpected
        self.opened = False         # the details were opened by an error, not by hand
        root.columnconfigure(1, weight=1)
        root.rowconfigure(0, weight=1)

        # --- left: the four steps, the other actions below them
        side = ttk.Frame(root, padding=(px(12), px(14)))
        side.grid(row=0, column=0, sticky='ns')
        side.columnconfigure(0, weight=1, minsize=px(386))
        ttk.Label(side, text='CarPlay and Android Auto', style='Head.TLabel').grid(
            row=0, column=0, sticky='w', padx=px(10))
        self.usb = ttk.Button(side, text='Install with a USB stick', style='Accent.TButton', command=self.do_usb)
        self.usb.grid(row=1, column=0, sticky='ew', padx=px(10), pady=(px(8), px(8)))
        self.marks = self.draw_marks()
        self.buttons, self.status, self.rows, self.full = [], [], [], [''] * 4
        commands = [self.do_download, self.do_connect, self.do_install, self.do_restart]
        for i, (name, action) in enumerate(self.STEPS):
            step = ttk.Frame(side, padding=(px(10), px(4), px(8), px(5)))
            step.grid(row=2 + i, column=0, sticky='ew')
            step.columnconfigure(1, weight=1)
            mark = ttk.Label(step)
            mark.grid(row=0, column=0, sticky='w', padx=(0, px(10)))
            title = ttk.Label(step, text=name, style='Step.TLabel')
            title.grid(row=0, column=1, sticky='w')
            button = ttk.Button(step, text=action, command=commands[i], width=18)
            button.grid(row=0, column=2, sticky='e')
            line = ttk.Label(step, style='Mute.TLabel', wraplength=px(328), justify='left')
            line.grid(row=1, column=1, columnspan=2, sticky='w', pady=(px(2), 0))
            self.status.append(line)
            self.buttons.append(button)
            row = {'row': step, 'mark': mark, 'title': title}
            if i == 1:
                login = ttk.Frame(step)
                login.grid(row=2, column=1, columnspan=2, sticky='ew', pady=(px(5), 0))
                login.columnconfigure(1, weight=1)
                label = ttk.Label(login, text='Password (never saved)')
                label.grid(row=0, column=0, padx=(0, px(8)))
                self.password = tk.StringVar()
                entry = ttk.Entry(login, textvariable=self.password, show='\u2022', width=14, font=fonts['base'])
                entry.grid(row=0, column=1, sticky='ew')
                entry.bind('<Return>', lambda event: self.do_connect())
                row.update(login=login, label=label, entry=entry)
            if i == 2:              # which version: those on this computer, and on request all on GitHub
                self.choice = ttk.Combobox(step, state='readonly', font=fonts['base'])
                self.choice.grid(row=2, column=1, columnspan=2, sticky='ew', pady=(px(5), 0))
                self.choice.bind('<<ComboboxSelected>>', lambda event: self.pick_version())
            self.rows.append(row)
        ttk.Separator(side, orient='horizontal').grid(row=6, column=0, sticky='ew', padx=px(10), pady=(px(6), px(4)))
        extra = ttk.Frame(side)
        extra.grid(row=7, column=0, sticky='ew', padx=px(4))
        extra.columnconfigure((0, 1), weight=1, uniform='extra')
        self.extras = []
        for text, command, row, column in [
                ('Cluster and HUD...', self.do_options, 0, 1), ('Back to previous version', self.do_back, 1, 0),
                ('Save logs', self.do_logs, 1, 1), ('Uninstall', self.do_uninstall, 2, 0),
                ('Emergency stick...', self.do_stick, 2, 1),
                ('Unlock SSH (first time)...', self.do_unlock, 0, 0)]:
            button = ttk.Button(extra, text=text, command=command, width=0,
                                style='Danger.TButton' if text == 'Uninstall' else 'Quiet.TButton')
            button.grid(row=row, column=column, sticky='w')
            self.extras.append(button)

        # --- right: the step, its state in large type, one message; below it the picture, or the details instead
        screen = tk.Frame(root, background=UI['page'], padx=px(32), pady=px(22))
        screen.grid(row=0, column=1, sticky='nsew')
        screen.columnconfigure(0, weight=1)
        screen.rowconfigure(2, minsize=px(92))       # room for the long messages: what is below stays in place
        screen.rowconfigure(3, minsize=px(24))       # and when the bar comes and goes
        screen.rowconfigure(4, weight=1)

        def text(font, colour, **more):
            return tk.Label(screen, background=UI['page'], foreground=UI[colour], font=fonts[font], anchor='w',
                            justify='left', padx=0, **more)

        self.where = text('bold', 'soft')
        self.where.grid(row=0, column=0, sticky='w')
        top = tk.Frame(screen, background=UI['page'])
        top.grid(row=0, column=1, sticky='e')
        ttk.Button(top, text='Does it work in my car?', command=self.show_check, style='Page.TButton').pack(side='left')
        ttk.Button(top, text='What do I need?', command=self.show_needs, style='Page.TButton').pack(
            side='left', padx=(px(8), 0))
        self.state = text('state', 'text')
        self.state.grid(row=1, column=0, columnspan=2, sticky='w', pady=(px(4), px(2)))
        self.message = Message(screen, tk, fonts)
        self.message.box.grid(row=2, column=0, columnspan=2, sticky='new')
        self.bar = ttk.Progressbar(screen, maximum=1.0)
        self.bar.grid(row=3, column=0, columnspan=2, sticky='ew')
        self.bar.grid_remove()
        self.help = ttk.Button(screen, style='Page.TButton')            # offer(): when there is one thing that helps now
        self.help.grid(row=3, column=0, columnspan=2, sticky='w')
        self.help.grid_remove()
        self.link = Link(screen, tk, px, fonts)
        self.link.canvas.grid(row=4, column=0, columnspan=2, sticky='nsew')
        self.details = tk.Frame(screen, background=UI['page'])
        self.details.grid(row=4, column=0, columnspan=2, sticky='nsew', pady=(px(8), 0))
        self.details.columnconfigure(0, weight=1)
        self.details.rowconfigure(0, weight=1)
        self.output = tk.Text(self.details, height=4, width=20, state='disabled', wrap='word', font=fonts['log'],
                              relief='flat', borderwidth=0, highlightthickness=0, background=UI['page'],
                              foreground=UI['soft'], selectbackground=UI['accent'],
                              selectforeground=UI['on_accent'], spacing1=px(2))
        self.output.grid(row=0, column=0, sticky='nsew')
        self.output.tag_configure('bad', foreground=UI['bad'])
        scroll = ttk.Scrollbar(self.details, style='Page.Vertical.TScrollbar', command=self.output.yview)
        scroll.grid(row=0, column=1, sticky='ns')
        self.output.configure(yscrollcommand=scroll.set)
        self.details.grid_remove()
        foot = tk.Frame(screen, background=UI['page'])
        foot.grid(row=5, column=0, columnspan=2, sticky='w', pady=(px(10), 0))
        self.toggle = ttk.Button(foot, text='Show details', style='Page.TButton',
                                 command=lambda: self.show_details(not self.details.winfo_ismapped()))
        self.toggle.pack(side='left')
        self.ask_us = ttk.Button(foot, text='Get help', style='Page.TButton', command=self.get_help)
        self.ask_us.pack(side='left', padx=(px(8), 0))
        self.copy = ttk.Button(foot, text='Copy details', style='Page.TButton', command=self.copy_details)
        self.set_status(0, 'Needs internet. You can do this at home.')
        self.set_status(1, 'ENET cable in, ignition on. Type the password, then click.')
        self.set_status(2, 'Newest version, or choose another one here.')
        self.set_status(3, 'After an install, or any time you want.')
        have, damaged = downloaded(), None
        if have:
            try:
                self.release = (have[0], use_release(have[0]))
                self.set_status(0, 'Ready: %s. Click to look for a newer one.' % self.release[1])
            except Damaged as exc:
                damaged = exc
            except InstallError as exc:
                self.write(str(exc))
        self.refresh()
        self.show_next()
        if damaged:
            self.need_again(have[0], damaged)
        if not damaged:
            self.show_state('USB stick or cable?', message='- Easiest: "Install with a USB stick". No cable, and the only way for a '
                            'CIC.\n- With an ENET cable (NBT only): the four steps on the left. More to check and to repair.\n'
                            'New here? Start with "Does it work in my car?".')
        # never lower than the left side needs (with two lines at three of the steps): its last buttons would be cut off
        root.update_idletasks()
        lines = sum(line.winfo_reqheight() for line in self.status)
        least_h = side.winfo_reqheight() + 7 * fonts['small'].metrics('linespace') + 4 * px(2) - lines
        least_w = side.winfo_reqwidth() + px(430)
        root.minsize(least_w, least_h)
        root.geometry('%dx%d' % (max(least_w, min(px(1040), root.winfo_screenwidth() - px(80))),
                                 max(least_h, min(px(600), root.winfo_screenheight() - px(80)))))
        root.protocol('WM_DELETE_WINDOW', self.close)
        self.pump()

    # --- helpers; everything the worker thread says goes through the queue
    def log(self, text):
        self.events.put(lambda: self.write(str(text)))

    def say(self, step, text):
        self.events.put(lambda: self.set_status(step, text))

    def progress(self, part):
        self.events.put(lambda: self.show_part(part))

    def receiving(self, done, total):
        """A download: called for every piece."""
        def show():
            self.pace.add(done, total)
            self.live = lambda: (0, self.pace.text())
            if total:
                self.show_part(done / total)
        self.events.put(show)

    def waiting(self, step, text):
        """A wait that cannot be measured: what is going on, and how long it already takes."""
        def show():
            if self.waits_for == text:
                return
            self.waits_for, since = text, time.monotonic()

            def words():
                gone = time.monotonic() - since
                return step, '%s\n%s' % (text, '%s so far.' % length(gone) if gone < LONG else
                                         'It takes longer than usual (%s). Leave the cable in and the ignition on. This '
                                         'window stops waiting by itself after about 10 minutes.' % length(gone))
            self.live, self.live_shown = words, 0
        self.events.put(show)

    def show_live(self):
        if self.live and time.monotonic() - self.live_shown >= 0.5:
            self.live_shown = time.monotonic()
            step, text = self.live()
            if text != self.message.text:
                self.set_status(step, text)

    def show_part(self, part):
        self.bar.stop()
        self.bar.configure(mode='determinate', value=part)

    def draw_marks(self):
        """The round marks of the steps, by (state, on the tinted row)."""
        px, c, marks = self.px, UI, {}
        for state, fill, line in (('done', c['ok'], None), ('now', c['accent'], None), ('failed', c['bad'], None),
                                  ('later', c['side'], c['line'])):
            for tinted in (False, True):
                marks[state, tinted] = picture(self.root, px(26), px(26), c['now'] if tinted else c['side'],
                                               [(0, 0, px(26), px(26), px(13), fill, line, px(1.5))])
        return marks

    def show_state(self, text, colour='text', message=None, step=None):
        """The large line on the screen, the step above it and the text under it (None: as it is)."""
        self.where.configure(text='' if step is None else 'Step %d of %d' % (step + 1, len(self.STEPS)))
        self.state.configure(text=text, foreground=UI[colour])
        self.help.grid_remove()
        if message is not None:
            self.message.configure(text=message)

    def show_next(self):
        """Nothing going on: the step to do now."""
        step = self.next_step()
        if step is None:
            self.show_state('Ready to use', 'ok', 'Your car runs %s. You can still install again or restart iDrive '
                            'whenever you like.' % self.car['versions'][self.car['running']])
        else:
            self.show_state(self.BEFORE[step], message=self.full[step], step=step)

    def then(self):
        """The line that says what comes next, for after a step."""
        step = self.next_step()
        if self.car and self.car['off'] and self.car['versions'] and step == (2 if self.car['off'] == 'file' else 3):
            return 'Next: %s.' % OFF[self.car['off']][1]
        return ('Nothing left to do.' if step is None else
                ('Next: get the newest version.', 'Next: plug the ENET cable into the car and connect.',
                 'Next: install %s.' % (self.release[1] if self.release else ''), 'Next: restart iDrive.')[step])

    def offer(self, text, command):
        """One button under the message, until the next thing happens."""
        self.help.configure(text=text, command=command)
        self.help.grid()

    def unexpected(self, *what):
        """An error nobody thought of, in something the window did: without this it would go unseen in the .exe."""
        text = ''.join(traceback.format_exception(*what)).strip()
        if text in self.faults:                 # the same one again and again, from the clock of the window
            return
        self.faults.add(text)
        self.write('Error: a fault in the window of this app, not in your car.\n' + text)
        self.message.configure(text='Something in the window of this app went wrong. That is not a fault in your car.\n'
                                    'Next: click "Get help" and paste the details there.')

    def browse(self, address):
        self.write('Opening %s' % address)
        if not webbrowser.open(address):
            self.message.configure(text='No web browser opened. The address is: %s' % address)

    def get_help(self):
        """The help of this project, with the details ready to be pasted."""
        if self.ask('Get help', 'Your web browser opens the help of this project on GitHub. Asking there needs a free '
                    'GitHub account.\n\nThe details of this session are copied: paste them into your question. They have no '
                    'password in them. Look through them first, everybody can read what you post.', 'Copy and open'):
            self.copy_details()
            self.browse(HOME + '#help')

    def show_details(self, on, by_error=False):
        self.opened = on and by_error
        if on:
            self.link.canvas.grid_remove()
            self.details.grid()
            self.copy.configure(text='Copy details')
            self.copy.pack(side='left', padx=(self.px(8), 0))
            self.output.see('end')
        else:
            self.details.grid_remove()
            self.copy.pack_forget()
            self.link.canvas.grid()
        self.toggle.configure(text='Hide details' if on else 'Show details')

    def copy_details(self):
        system = 'Windows build %d' % sys.getwindowsversion().build if sys.platform == 'win32' else sys.platform
        text = '%s %s, %s\n%s\n' % (TITLE, VERSION, system, self.output.get('1.0', 'end').strip())
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.copy.configure(text='Copied')

    def write(self, text):
        text = private(text)
        self.output.configure(state='normal')
        colour = 'bad' if text.startswith('Error: ') else ''
        for line in text.split('\n'):
            line = re.sub(r' +(\d+ bytes)$', r'  \1', line)      # the size column is for a terminal's width
            self.output.insert('end', line + '\n', colour)
        self.output.see('end')
        self.output.configure(state='disabled')
        self.kept.write(text)

    def set_status(self, step, text):
        self.full[step] = text
        self.message.configure(text=text)        # in full on the screen, its first line at the step
        text = text.split('\n')[0].rstrip(':')
        self.status[step].configure(text=text if len(text) <= 88 else text[:86].rsplit(' ', 1)[0] + ' ...')

    def refresh(self):
        # nothing is locked for a step not done yet: the action then says what it needs. Only while a job runs.
        for widget in self.buttons + self.extras:
            widget.configure(state='disabled' if self.busy else 'normal')
        self.choice.configure(state='disabled' if self.busy else 'readonly')
        self.show_steps()

    def show_steps(self):
        """The look of the steps (done, now, later, failed) and the picture, from what is known."""
        following, car = self.next_step(), self.car
        current = self.up_to_date()
        starts = bool(car and car['versions'] and car['running'] == car['selected'])
        same = bool(car and self.release and self.release[1] in car['versions'].values())
        done = [bool(self.release), bool(car), current, current and starts]
        self.show_versions()
        for i, row in enumerate(self.rows):
            failed = i == self.failed
            now = failed or (i == following and self.failed is None)
            state = 'failed' if failed else 'now' if now else 'done' if done[i] else 'later'
            tint = 'Now.' if now else ''
            row['row'].configure(style='Now.Row.TFrame' if now else 'TFrame')
            row['mark'].configure(image=self.marks[state, now], compound='center', style=tint + 'TLabel',
                                  font=self.fonts['bold'],
                                  text={'done': '\u2713', 'failed': '!'}.get(state, str(i + 1)),
                                  foreground=UI[{'done': 'on_ok', 'failed': 'on_bad', 'now': 'on_accent',
                                                 'later': 'muted'}[state]])
            row['title'].configure(style=tint + 'Step.TLabel', text=self.STEPS[i][0] + (' failed' if failed else ''))
            self.status[i].configure(style='Failed.Now.Mute.TLabel' if failed else tint + 'Mute.TLabel')
            # "Try again" not at the restart: that would restart the car once more, and says so
            self.buttons[i].configure(style='Now.Accent.TButton' if now else 'TButton',
                                      text='Try again' if failed and i < 3 else
                                      'Install again' if i == 2 and same else self.STEPS[i][1])
            if 'login' in row:
                row['login'].configure(style=tint + 'TFrame')
                row['label'].configure(style=tint + 'TLabel')
                row['entry'].configure(style=tint + 'TEntry')
        installed = car['versions'].get(car['running'] or car['selected'], '') if car else ''
        self.link.show(version=self.release[1].split('-')[0] if self.release else '',
                       state='on' if car else 'lost' if self.failed == 1 else 'off',
                       car='Nothing installed yet' if car else 'Not connected', car_version=installed.split('-')[0],
                       running=starts)

    def next_step(self):
        """The step to do now, whose button is filled (only a hint, every button works; None: nothing left to do)."""
        if not self.release:
            return 0
        if not self.car:
            return 1
        if self.car['off'] and self.car['versions']:
            return 2 if self.car['off'] == 'file' or (self.picked and not self.up_to_date()) else 3
        if not self.up_to_date():
            return 2
        return 3 if self.car['running'] != self.car['selected'] else None

    def up_to_date(self):
        """The car has the version chosen here; or a newer one, unless this one was chosen by hand."""
        there = self.car['versions'].get(self.car['selected']) if self.car and self.release else None
        if not there or there == self.release[1] or self.went_back:
            return bool(there)
        return not self.picked and version_key(there) >= version_key(self.release[1])

    def show_versions(self):
        """The versions to choose from: (what to do, with what, the line in the list)."""
        there = {v.split('+')[0] for v in self.car['versions'].values()} if self.car else set()
        here = downloaded()
        self.choices = [('use', p, p.name) for p in here]
        if self.online is None:
            self.choices.append(('list', None, 'Show all versions on GitHub ...'))
        else:
            names = {p.name for p in here}
            self.choices += [('get', r, r['tag_name']) for r in self.online if r['tag_name'] not in names]
            self.choices.sort(key=lambda c: version_key(c[2]), reverse=True)
        lines, online = [], {r['tag_name']: r for r in self.online or []}
        best = recommended(self.online)['tag_name'] if self.online else None
        for action, _, name in self.choices:
            test = online.get(name, {}).get('prerelease')
            notes = ['recommended'] if name == best else ['test version'] if test else []
            name = name if action == 'list' else name[1:]
            notes += (['on the car'] if name in there else []) + (['not downloaded'] if action == 'get' else [])
            lines.append(name + (' (%s)' % ', '.join(notes) if notes else ''))
        self.choice.configure(values=lines, height=min(12, len(lines)))
        now = [i for i, c in enumerate(self.choices) if self.release and c[1] == self.release[0]]
        if now:
            self.choice.current(now[0])
        else:
            self.choice.set('Choose a version')

    def pick_version(self):
        action, what, _ = self.choices[self.choice.current()]
        self.choice.selection_clear()
        if action == 'list':
            self.load_versions()
        elif action == 'get':
            self.message.configure(text='Getting %s from GitHub.' % what['tag_name'][1:])
            self.work(0, lambda: get_release(what, self.log, self.receiving), self.picked_version,
                      ('Downloading', 'Downloaded', 'Download failed'))
        else:
            try:
                self.picked_version((what, use_release(what)))
            except Damaged as exc:
                self.picked = True
                self.need_again(what, exc)
            except InstallError as exc:
                if self.release:
                    use_release(self.release[0])        # back to the one before
                self.refresh()
                self.show_state('Version not usable', 'bad', '%s. Use "Get newest version".' % exc)

    def picked_version(self, result):
        self.release, self.picked, self.failed = result[:2], True, None
        self.broken, self.went_back = None, False
        self.set_status(0, 'Ready: %s. Click to look for a newer one.' % self.release[1])
        self.set_status(2, 'Ready to install %s.' % self.release[1])
        self.refresh()
        self.show_next()
        self.message.configure(text=self.full[2] + self.too_new())

    def load_versions(self):
        def done(releases):
            self.online = releases
            self.message.configure(text='Choose one from the list at step 3. Older ones can have faults that are fixed '
                                        'in the newest.')
            self.root.after(150, self.open_list)
        self.message.configure(text='Asking GitHub which versions there are.')
        self.work(0, list_releases, done, ('Loading versions', 'Pick a version', 'No list of versions'))

    def open_list(self):
        if not self.busy:
            self.choice.focus_set()
            self.choice.event_generate('<Down>')

    def need(self, step, text):
        """An action that needs a step first: say so and point there."""
        self.failed = None
        if self.opened:
            self.show_details(False)
        self.refresh()
        self.show_state(self.BEFORE[step], message=text, step=step)
        if step == 1 and not self.password.get():
            self.rows[1]['entry'].focus_set()

    def need_again(self, folder, why):
        """This download is damaged: step 1 gets the same one again."""
        self.write('Error: %s' % why)
        self.release, self.broken, self.failed = None, Path(folder).name, 0
        self.set_status(0, str(why))
        self.refresh()
        self.show_state('Download damaged', 'bad', step=0)

    def too_new(self):
        """A line for the message when the chosen version came with an installer this app does not know, or ''."""
        return ('\nThis version is newer than this app: get a newer NBT Easy Installer first.'
                if self.release and newer_installer(self.release[0]) else '')

    def tell_app(self):
        """A newer release of this app: say so, with a button to its page."""
        if self.app_out:
            self.message.configure(text='%s\nThere is a newer version of this app: %s.' % (self.message.text, self.app_out))
            self.offer('Get the new app', lambda: self.browse(HOME + '/releases'))

    def lacks_version(self, text):
        """True, and said so, when an action on the installed version has none: not connected, or nothing installed."""
        if not self.car:
            self.need(1, text)
        elif not self.car['versions']:
            self.show_state('Nothing installed yet', message='There is no version on the car. Install one first.')
        return not (self.car and self.car['versions'])

    def pump(self):
        try:
            while not self.events.empty():
                self.events.get()()
            self.show_live()
            self.link.tick()
        finally:                    # whatever went wrong in one of them: without this the window would hang for good
            self.next_pump = self.root.after(40, self.pump)

    # --- the other windows
    def popup(self, title):
        """A new window, hidden until place(). Escape closes it."""
        window = self.tk.Toplevel(self.root)
        window.withdraw()
        window.title(title)
        window.configure(background=UI['side'])
        window.resizable(False, False)
        window.transient(self.root)
        window.bind('<Escape>', lambda event: window.destroy())
        dark_title(window)
        return window

    def place(self, window):
        """Show it over the middle of the main window, all of it on the screen."""
        window.update_idletasks()
        at = []
        for size, own, start, screen in (
                (self.root.winfo_width(), window.winfo_reqwidth(), self.root.winfo_rootx(), window.winfo_screenwidth()),
                (self.root.winfo_height(), window.winfo_reqheight(), self.root.winfo_rooty(),
                 window.winfo_screenheight() - self.px(40))):
            at.append(max(0, min(start + (size - own) // 2, screen - own)))
        window.geometry('+%d+%d' % tuple(at))
        window.deiconify()
        window.lift()
        window.focus_set()

    def ask(self, title, text, yes, careful=False):
        """True when the button named by yes was clicked. careful: Enter does not do it."""
        px, answer = self.px, []
        window = self.popup(TITLE)
        page = self.tk.Frame(window, background=UI['page'], padx=px(28), pady=px(22))
        page.pack()
        for line, font, colour in ((title, 'title', 'text'), (text, 'lead', 'soft')):
            self.tk.Label(page, text=line, font=self.fonts[font], background=UI['page'], foreground=UI[colour],
                          wraplength=px(430), justify='left', anchor='w', padx=0).pack(fill='x', pady=(0, px(8)))
        self.tk.Frame(page, background=UI['page'], width=px(430)).pack()

        def choose():
            answer.append(True)
            window.destroy()
        go = self.ttk.Button(page, text=yes, style='Page.Accent.TButton', command=choose)
        go.pack(side='right', pady=(px(10), 0))
        no = self.ttk.Button(page, text='Cancel', style='Page.TButton', command=window.destroy)
        no.pack(side='right', padx=(0, px(8)), pady=(px(10), 0))
        for button in (go, no):
            button.bind('<Return>', lambda event, button=button: button.invoke())
        self.place(window)
        (no if careful else go).focus_set()
        if not window.winfo_viewable():     # shown already: waiting for it would never end
            window.wait_visibility()
        window.grab_set()
        window.wait_window()
        return bool(answer)

    def close(self):
        if not self.busy or self.ask('Still working', 'Closing now stops it half way. Better wait until it is done.',
                                     'Close anyway', careful=True):
            self.root.after_cancel(self.next_pump)
            self.root.destroy()

    def work(self, step, job, done=None, titles=None):
        """job() in a thread; done(its result) in the window. An error goes to the step's line. titles: the large line
        (while it runs, after it, when it went wrong) of a job that is not the step itself."""
        if self.busy:
            return
        self.busy, started = True, time.monotonic()
        self.live, self.waits_for, self.pace = None, None, Pace()
        self.bar.configure(mode='indeterminate', value=0)
        self.bar.start(15)
        self.bar.grid()
        own = titles is None                    # the step itself, not something under "More" that reports there
        titles, shown = titles or self.TITLES[step], step if own else None
        self.failed = None
        if self.opened:
            self.show_details(False)
        self.show_state(titles[0], step=shown)
        self.refresh()
        self.link.show(moving=step > 0)         # the download does not go over the cable

        def finish(result, exc):
            self.busy, self.live = False, None
            error = said(exc) if exc else None
            if time.monotonic() - started > 5:
                call_back(self.root)
            self.bar.stop()
            self.bar.grid_remove()
            self.link.show(moving=False)
            if error and error.startswith('Found the head unit'):       # no password typed yet: nothing went wrong
                self.show_state('Type the password', step=shown)
                self.set_status(step, error)
                self.message.configure(text=error + '\nOften it is ts&SK412. This app never saves it.')
                self.rows[1]['entry'].focus_set()
            elif error:
                at = getattr(exc, 'step', None)
                at = step if at is None else at
                self.failed = at if own else None
                self.show_state(getattr(exc, 'title', None) or titles[2], 'bad', step=at if own else None)
                if own:
                    self.set_status(at, error)
                else:
                    self.message.configure(text=error)
                if 'never unlocked' in error:
                    self.offer('Unlock SSH...', self.do_unlock)
                self.write('Error: ' + error)
                self.show_details(True, by_error=True)
            else:
                self.show_state(titles[1], 'ok', step=shown)
                if done:
                    done(result)
            self.refresh()

        def run():
            result = error = None
            try:
                result = job()
            except Exception as exc:      # also what nobody expected: show it instead of dying silently
                error = exc
            self.events.put(lambda: finish(result, error))

        threading.Thread(target=run, daemon=True).start()

    def background(self, job, done=None, fail=None):
        """Like work(), but for the unlock window: errors go to fail() (its own status line), not a step line."""
        if self.busy:
            return
        self.busy, started = True, time.monotonic()
        self.refresh()

        def finish(result, error):
            self.busy = False
            if time.monotonic() - started > 5:
                call_back(self.root)
            if error:
                self.write('Error: ' + error)
                if fail:
                    fail(error)
            elif done:
                done(result)
            self.refresh()

        def run():
            result = error = None
            try:
                result = job()
            except Exception as exc:
                error = said(exc)
            self.events.put(lambda: finish(result, error))

        threading.Thread(target=run, daemon=True).start()

    def open(self):
        """A new SSH connection with the login that worked in step 2."""
        host, port, password = self.login
        return engine.Nbt(host, port, 'root', password=password, log=lambda text: None)

    def with_car(self, job, left=left_unchanged):
        """job(nbt) on a connection, then read the car again. When it goes wrong, left(before, now) says what that means
        for the car; now is a second look at it, None when it does not answer any more."""
        def run():
            before = self.car
            try:
                nbt = self.open()
            except Exception as exc:
                raise RuntimeError('%s\nThis try changed nothing on your car.' % said(exc))
            try:
                result = job(nbt)
                car = read_car(nbt)
            except Exception as exc:
                transport, words = nbt.client.get_transport(), said(exc)
                if not (transport and transport.is_active()):
                    self.log(words)
                    words = LOST
                elif words.startswith('Timeout: '):
                    self.log(words)
                    words = SILENT
                nbt.close()
                now = self.look_again()
                state = left(before, now)
                text = words if state in words or 'Nothing was changed.' in words else words + '\n' + state
                raise RuntimeError(text + ('\nNext: check the cable, then try again.' if 'Next: ' not in text and
                                           words in (LOST, SILENT) else ''))
            finally:
                nbt.close()
            self.events.put(lambda: setattr(self, 'car', car))
            return result
        return run

    def look_again(self):
        """What is on the car after something went wrong, or None. Only reads."""
        if not answers(*self.login[:2]):
            return None
        try:
            nbt = self.open()
            try:
                car = read_car(nbt)
            finally:
                nbt.close()
        except Exception:
            return None
        self.events.put(lambda: setattr(self, 'car', car))
        return car

    # --- the steps
    def show_needs(self):
        if self.needs and self.needs.winfo_exists():
            self.needs.lift()
            return
        px, fonts = self.px, self.fonts
        self.needs = window = self.popup('What do I need?')
        page = self.tk.Frame(window, background=UI['page'], padx=px(28), pady=px(16))
        page.pack()
        page.columnconfigure(1, minsize=px(560))

        def text(line, font, colour, **more):
            return self.tk.Label(page, text=line, font=fonts[font], background=UI['page'], foreground=UI[colour],
                                 anchor='w', justify='left', padx=0, pady=0, wraplength=px(560), **more)
        row = 0
        for heading, items in NEEDS:
            text(heading, 'title', 'text').grid(row=row, column=0, columnspan=2, sticky='w', pady=(px(8), px(4)))
            row += 1
            for what, more in items:
                self.tk.Frame(page, background=UI['lit'], width=px(6), height=px(6)).grid(
                    row=row, column=0, sticky='nw', padx=(px(2), px(12)), pady=(px(7), 0))
                text(what, 'bold', 'text').grid(row=row, column=1, sticky='w')
                if more:
                    text(more, 'base', 'soft').grid(row=row + 1, column=1, sticky='w')
                self.tk.Frame(page, background=UI['page'], height=px(6)).grid(row=row + 2, column=1)
                row += 3
        low = self.tk.Frame(page, background=UI['page'])
        low.grid(row=row, column=1, sticky='w')
        self.ttk.Button(low, text='What is tested?', style='Page.TButton', command=self.show_tested).pack(side='left')
        self.ttk.Button(low, text='License and credits', style='Page.TButton', command=self.show_license).pack(
            side='left', padx=(px(8), 0))
        self.ttk.Button(page, text='Close', style='Page.TButton', command=window.destroy).grid(
            row=row, column=1, sticky='e')
        self.place(window)

    def show_tested(self):
        window, px = self.popup('What is tested?'), self.px
        page = self.tk.Frame(window, background=UI['page'], padx=px(28), pady=px(20))
        page.pack()

        def text(row, column, line, font, colour, **more):
            self.tk.Label(page, text=line, font=self.fonts[font], background=UI['page'], foreground=UI[colour], anchor='w',
                          justify='left', padx=0).grid(row=row, column=column, sticky='w', pady=px(3), **more)
        text(0, 0, '%s %s' % (TITLE, VERSION), 'title', 'text', columnspan=2)
        for row, (what, state) in enumerate(TESTED, 1):
            text(row, 0, what, 'base', 'soft')
            text(row, 1, TESTED_WORDS[state], 'bold', {'yes': 'ok', 'others': 'soft', 'no': 'bad'}[state], padx=(px(24), 0))
        text(len(TESTED) + 1, 0, 'Everything is also tried on a pretend car before each version of this app.', 'small',
             'muted', columnspan=2)
        self.ttk.Button(page, text='Close', style='Page.TButton', command=window.destroy).grid(
            row=len(TESTED) + 2, column=1, sticky='e', pady=(px(12), 0))
        self.place(window)

    def show_check(self):
        """Which screen has the car, and does it work: the owner reads a line off iDrive, cars.look_up() answers."""
        if self.checking and self.checking.winfo_exists():
            self.checking.lift()
            return
        tk, px, fonts = self.tk, self.px, self.fonts
        self.checking = window = self.popup('Does it work in my car?')
        page = tk.Frame(window, background=UI['page'], padx=px(28), pady=px(20))
        page.pack()

        def text(line, font, colour, gap=0, **more):
            label = tk.Label(page, text=line, font=fonts[font], background=UI['page'], foreground=UI[colour], anchor='w',
                             justify='left', padx=0, wraplength=px(560), **more)
            label.pack(fill='x', pady=(px(gap), 0))
            return label
        text('Look it up in the car', 'title', 'text')
        text('Ignition on, then on the iDrive screen:', 'base', 'soft', 4)
        text(cars.WHERE, 'bold', 'text', 2)
        text('Type the last line of that page here, or the map name:', 'base', 'soft', 10)
        said = tk.StringVar(window)
        entry = self.ttk.Entry(page, textvariable=said, font=fonts['lead'], style='Page.TEntry')
        entry.pack(fill='x', pady=(px(6), 0))
        title = text(' ', 'title', 'text', 12)
        more = text(' ', 'base', 'soft', 2, height=4)
        more.configure(anchor='nw')

        def show(*_):
            answer = cars.look_up(said.get())
            colour = {True: 'ok', False: 'bad', None: 'text'}[answer.good]
            title.configure(text=answer.title or 'For example: NBT_O16255A', foreground=UI[colour if answer.title else 'muted'])
            more.configure(text=answer.text)
        said.trace_add('write', show)
        show()
        tk.Frame(page, background=UI['line'], height=1).pack(fill='x', pady=(px(8), px(4)))
        text('Which screen is it?', 'step', 'text', 4)
        for key, name, years, look, there, _ in cars.FAMILIES:
            row = tk.Frame(page, background=UI['page'])
            row.pack(fill='x', pady=(px(8), 0))
            row.columnconfigure(1, weight=1)
            for column, line, font, colour in ((0, name, 'bold', 'ok' if key == 'nbt' else 'text'), (1, years, 'base', 'muted')):
                tk.Label(row, text=line, font=fonts[font], background=UI['page'], foreground=UI[colour], anchor='w',
                         padx=0).grid(row=0, column=column, sticky='w', padx=(0, px(10)))
            tk.Label(row, text='%s %s' % (look, there), font=fonts['base'], background=UI['page'], foreground=UI['soft'],
                     anchor='w', justify='left', padx=0, wraplength=px(560)).grid(row=1, column=0, columnspan=2, sticky='w')
        low = tk.Frame(page, background=UI['page'])
        low.pack(fill='x', pady=(px(16), 0))
        self.ttk.Button(low, text='More about each kind', style='Page.TButton',
                        command=lambda: self.browse(HOME + '/blob/main/docs/companion/COMPATIBILITY.md')).pack(side='left')
        self.ttk.Button(low, text='Close', style='Page.TButton', command=window.destroy).pack(side='right')
        self.place(window)
        entry.focus_set()

    def do_usb(self):
        if self.sticking and self.sticking.alive():
            self.sticking.window.lift()
        else:
            self.sticking = UsbStick(self)

    def do_stick(self):
        """The emergency stick: one empty file, made here, no car needed."""
        if not self.ask('Make an emergency stick?', 'Plugged in while iDrive restarts, it is meant to keep everything of this '
                        'project switched off. Without the stick everything is as before.\n\n- Use a USB stick formatted as '
                        'FAT32. Nothing on it is deleted.\n- No car has confirmed yet that it works. Try it once while all is '
                        'well: stick in, then step 4 here. It works if this window then says "Emergency stick is in". '
                        'If it says anything else, do not count on the stick.\n- Take it out after that, and restart '
                        'iDrive again.', 'Choose the stick'):
            return
        drive = self.files.askdirectory(parent=self.root, title='The USB stick (its drive)')
        if not drive:
            return
        try:
            target = make_stop_stick(drive)
        except InstallError as exc:
            self.show_state('Stick not ready', 'bad', '%s' % exc)
            return
        self.write('Written: %s' % target)
        self.show_state('Emergency stick ready', 'ok', '%s is on it. Eject the stick before you pull it out.\nNext: try it '
                        'once in the car, while all is well.' % STICK_FILE)

    def show_license(self):
        window, px = self.popup('License and credits'), self.px
        page = self.tk.Frame(window, background=UI['page'], padx=px(28), pady=px(22))
        page.pack()
        self.tk.Label(page, text=LICENSE, font=self.fonts['base'], background=UI['page'], foreground=UI['soft'],
                      wraplength=px(500), justify='left', anchor='w', padx=0).pack(fill='x', pady=(0, px(14)))
        self.ttk.Button(page, text='Full texts', style='Page.TButton', command=self.show_texts).pack(side='left')
        self.ttk.Button(page, text='Close', style='Page.TButton', command=window.destroy).pack(side='right')
        self.place(window)

    def show_texts(self):
        """LICENSE and NOTICE.md, which are in the .exe."""
        window, px = self.popup('License and notices'), self.px
        window.columnconfigure(0, weight=1)
        page = self.tk.Text(window, width=100, height=26, wrap='word', font=self.fonts['log'], relief='flat', borderwidth=0,
                            highlightthickness=0, padx=px(16), pady=px(12), background=UI['page'], foreground=UI['soft'],
                            selectbackground=UI['accent'], selectforeground=UI['on_accent'])
        page.grid(row=0, column=0, sticky='nsew')
        page.insert('1.0', full_texts())
        page.configure(state='disabled')
        scroll = self.ttk.Scrollbar(window, style='Page.Vertical.TScrollbar', command=page.yview)
        scroll.grid(row=0, column=1, sticky='ns')
        page.configure(yscrollcommand=scroll.set)
        self.place(window)

    def do_download(self):
        again = self.broken

        def done(result):
            self.release, self.broken = result[:2], None
            if not again:                       # else it is the one chosen before
                self.picked = self.went_back = False
            self.set_status(0, 'Ready: %s (%s)' % (result[1], 'downloaded again' if again else result[2]))
            if self.car:
                self.set_status(2, 'Ready to install.')
            self.message.configure(text='%s is on this laptop.\n%s%s' % (result[1], self.then(), self.too_new()))
            self.tell_app()

        def job():
            result = get_tagged(again, self.log, self.receiving) if again else get_latest(self.log, self.receiving)
            self.app_out = newer_app()
            return result
        self.set_status(0, 'Getting %s again ...' % again.lstrip('v') if again else 'Looking for the newest version ...')
        self.work(0, job, done)

    def do_connect(self):
        if self.busy:           # Enter in the password box while a job runs: it still needs the login
            return
        password = self.password.get()
        self.car = self.login = None

        def job():
            self.say(1, 'Looking for the car ...')
            host, port = find_car(self.log, self.hosts, self.ports)
            if not password:
                raise InstallError('Found the head unit at %s. Now type its password and click again.' % host)
            self.say(1, 'Found it at %s. Logging in ...' % host)
            try:
                nbt = engine.Nbt(host, port, 'root', password=password, log=self.log)
            except InstallError as exc:
                if 'Login failed' in str(exc) or 'Anmeldung' in str(exc):
                    raise InstallError('%s\nOften it is ts&SK412.' % exc)
                raise
            try:
                return (host, port, password), read_car(nbt)
            finally:
                nbt.close()

        def done(result):
            self.login, self.car = result
            self.set_status(1, describe(self.car))
            self.set_status(2, 'Do step 1 first.' if not self.release else
                            'Ready to install.' if not self.up_to_date() else 'Your car is up to date.')
            self.message.configure(text='%s\n%s' % (describe(self.car), self.then()))
        self.work(1, job, done)

    def do_install(self):
        if not self.release:
            self.need(0, 'There is no version on this computer to install yet. Download one first.')
            return
        if not self.car:
            self.need(1, 'Connect to your car first, then install. ENET cable in, ignition on, password typed.')
            return
        try:
            use_release(self.release[0])        # still in one piece, and the one the engine installs
        except Damaged as exc:
            self.need_again(self.release[0], exc)
            return
        car, version = self.car, self.release[1]
        again, new = version in car['versions'].values(), newer_installer(self.release[0])
        waiting = car['versions'].get(car['selected']) if car['running'] not in (None, car['selected']) else None
        if not self.ask('Install %s%s?' % (version, ' again' if again else ''),
                        '- Battery charged, ignition on.\n'
                        '- This is an original NBT (the map name has NEXT in it).\n'
                        '- You accept that this is experimental and at your own risk.' + (
                            '\n- It replaces %s, which is waiting for a restart.' % waiting
                            if waiting and waiting != version else '') + (
                            '\n- The emergency stick is in the car. Take it out before you restart iDrive.'
                            if car['off'] == 'stick' else '') + (
                            '\n\nThis version is newer than this app, which may not install it right. Safer: cancel and '
                            'get a newer NBT Easy Installer, or use valinet\'s own installer.' if new else ''),
                        'Install anyway' if new else 'Install', careful=new):
            return
        total = len(engine.load_manifest()['files'])
        count, stages = [0], Stages()

        def log(text):
            self.log(text)
            stages.log(str(text))
            if str(text).startswith(('  write ', '  same  ')):
                count[0] += 1
                self.progress(min(1.0, count[0] / total))
                self.say(2, 'Copying file %d of %d. Leave the cable in.' % (min(count[0], total), total))

        def done(result):
            self.bar.configure(value=1.0)
            self.went_back = False
            self.set_status(1, describe(self.car))
            self.set_status(2, 'Done. The old version is still there if you want it back.'
                            if previous_slot(self.car) else 'Done.')
            self.set_status(3, 'Now restart iDrive.')
            self.message.configure(text='%s is on the car, but does not run yet.\n%s' % (
                self.release[1], self.then() if self.car['off'] else 'Next: restart iDrive.'))
        self.set_status(2, 'Starting ...')
        self.work(2, self.with_car(lambda nbt: install_version(nbt, log), stages.left), done)

    def restart_only(self):
        """A restart with no version of this project to wait for: not connected (then through the car's gateway, without
        a password), or nothing installed."""
        login = self.login if self.car else None
        if not self.ask('Restart iDrive?', 'It is gone for a minute or two.' + (
                '' if login else '\n\nYou are not connected. If you installed a version in the last few minutes, cancel '
                'and connect first (step 2): a restart during its 2-minute check can make the car go back to the version '
                'before.'), 'Restart'):
            return

        def job():
            nbt = self.open() if login else None
            try:
                engine.reboot(nbt, self.log, host=login[0] if login else (self.hosts or [engine.DEFAULT_HOST])[0])
            finally:
                if nbt:
                    nbt.close()
        self.message.configure(text='Sending the restart. Leave the cable in.')
        self.work(3, job, lambda result: self.set_status(3, 'Restart sent. iDrive is back in a minute or two.'),
                  ('Restarting', 'Restart sent', 'Restart not sent'))

    def do_restart(self):
        if not (self.car and self.car['versions']):
            self.restart_only()
            return
        if not self.ask('Restart iDrive?', '- The new version checks itself for 2 minutes after that.\n'
                        '- Leave the ignition on and do not lock the car until this window says it is done.' + (
                            '\n- Take the emergency stick out first, else CarPlay / Android Auto stays off.'
                            if self.car['off'] == 'stick' else ''), 'Restart'):
            return
        password = self.login[2]

        def connect():
            host, port = find_car(lambda text: None, self.hosts, self.ports)
            return engine.Nbt(host, port, 'root', password=password, log=lambda text: None)

        def job():
            try:
                nbt = self.open()
            except Exception as exc:
                raise RuntimeError('%s\nThe restart was not sent.' % said(exc))
            try:
                stick = any(exists(nbt, '%s/%s' % (place, STICK_FILE)) for place in STICK_PLACES)
                engine.reboot(nbt, self.log, host=self.login[0])
            finally:
                nbt.close()
            self.waiting(3, 'Restart sent. Leave the cable in and the ignition on.')
            try:
                version = wait_until_good(connect, lambda text: self.waiting(3, text))
            except SwitchedOff as exc:
                return exc, exc.car, False
            except RuntimeError:
                self.look_again()               # what is on the car now, for the next step
                raise
            car = self.look_again()
            if not car:
                raise Trouble('%s runs and passed its check, only the connection was lost after it.\nNext: connect again '
                              'if you want to change something.' % version, 1, 'Connection lost')
            return version, car, stick and car['stick']

        def done(result):
            version, self.car, ignored = result
            self.set_status(1, describe(self.car))
            if isinstance(version, SwitchedOff):
                self.show_state(version.title, step=3)
                self.set_status(3, str(version))
                return
            if ignored:
                self.show_state('Emergency stick did not work', step=3)
                self.set_status(3, 'iDrive is back and %s is running, although the emergency stick is in. Do not count on the '
                                   'stick in this car.\nTo switch everything off, use "Uninstall".' % version)
                return
            self.set_status(3, 'All good, %s is running. Plug in the phone; hold BACK to open CarPlay / Android Auto. '
                               'The first connection can take 3 minutes.' % version)
        self.set_status(3, 'Restarting ...')
        self.work(3, job, done)

    # --- under the steps
    def do_options(self):
        if self.lacks_version('Connect to your car first, then change the cluster and HUD settings.'):
            return
        self.message.configure(text='Reading what the installed version can do.')
        self.work(3, self.with_car(read_options), self.show_options,
                  ('Reading settings', 'Settings', 'Settings not read'))

    def show_options(self, result):
        known, on = result
        self.show_next()
        window, px = self.popup('Cluster and HUD'), self.px
        frame = self.ttk.Frame(window, padding=px(20))
        frame.pack()
        self.ttk.Label(frame, text='Which instrument cluster?', style='Step.TLabel').pack(anchor='w')
        cluster = self.tk.StringVar(value=next((n for n, _ in CLUSTERS if n and n in on), ''))
        for name, text in CLUSTERS:
            if not name or name in known:
                self.ttk.Radiobutton(frame, text=text, value=name, variable=cluster).pack(anchor='w')
        self.ttk.Label(frame, text='Head-up display', style='Step.TLabel').pack(anchor='w', pady=(px(14), 0))
        ticks = {}
        for name, text in OPTIONS:
            if name in known:
                ticks[name] = self.tk.BooleanVar(value=name in on)
                self.ttk.Checkbutton(frame, text=text, variable=ticks[name]).pack(anchor='w')
        if not ticks:
            self.ttk.Label(frame, text='The installed version has no HUD options here.').pack(anchor='w')
        self.ttk.Label(frame, style='Mute.TLabel', wraplength=px(420), justify='left',
                       text='Only what the installed version supports is listed. Everything else is in iDrive under '
                            'CarPlay / Android Auto > OPTION > Settings.').pack(anchor='w', pady=(px(12), px(10)))

        def save():
            wanted = {name for name, tick in ticks.items() if tick.get()} | ({cluster.get()} - {''})
            window.destroy()
            self.work(3, self.with_car(lambda nbt: write_options(nbt, self.log, wanted), left_options),
                      lambda changed: self.set_status(3, 'Saved. Restart iDrive to use it.' if changed
                                                      else 'Nothing changed.'),
                      ('Saving settings', 'Settings saved', 'Settings not saved'))
        self.ttk.Button(frame, text='Save', command=save, style='Accent.TButton').pack(anchor='e')
        self.place(window)

    def do_back(self):
        if self.lacks_version('Connect to your car first, then go back to the previous version.'):
            return
        slot = previous_slot(self.car)
        if not slot:
            self.show_state('No previous version', message='Only one version is on the car. After the next update you can '
                                                           'go back to this one.')
            return
        if self.ask('Go back to %s?' % self.car['versions'][slot],
                    'The version you have now stays on the head unit too.', 'Go back'):
            def done(version):
                self.went_back = True
                self.set_status(1, describe(self.car))
                self.set_status(2, 'You went back. Install the newer one again whenever you like.')
                self.set_status(3, 'Restart iDrive to go back to %s.' % version)
            self.work(3, self.with_car(lambda nbt: go_back(nbt, self.log), left_back), done,
                      ('Going back', 'Ready to go back', 'Not changed'))

    def do_logs(self):
        if not self.car:
            self.need(1, 'Connect to your car first, then save its logs.')
            return
        target = self.files.asksaveasfilename(defaultextension='.zip',
                                              initialfile='nbt-aa-logs-%s.zip' % time.strftime('%Y%m%d-%H%M%S'))
        if target:
            self.work(3, self.with_car(lambda nbt: engine.save_logs(nbt, self.log, target)),
                      lambda result: self.message.configure(text='They can hold private things (street names, phone '
                                                                'names): look before you post them.'),
                      ('Saving logs', 'Logs saved', 'Logs not saved'))

    def do_uninstall(self):
        if not (self.car and self.car['broken']) and self.lacks_version('Connect to your car first, then uninstall.'):
            return
        if self.ask('Uninstall?', 'This removes CarPlay / Android Auto and all its settings from the head unit.',
                    'Uninstall', careful=True):
            def done(result):
                self.set_status(1, describe(self.car))
                self.set_status(3, 'Removed. Hold the power button for about 30 seconds to restart iDrive.')
            self.work(3, self.with_car(lambda nbt: engine.uninstall(nbt, self.log), left_uninstall), done,
                      ('Removing', 'Removed', 'Not removed'))

    def do_unlock(self):
        if self.unlocking and self.unlocking.alive():
            self.unlocking.window.lift()
        else:
            self.unlocking = Unlock(self)


def main():
    if engine.paramiko is None:
        sys.exit(engine.tr('no_paramiko'))
    App().root.mainloop()


if __name__ == '__main__':
    main()
