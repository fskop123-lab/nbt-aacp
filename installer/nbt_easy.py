#!/usr/bin/env python3
"""NBT Easy Installer: the four steps of an install in one window (unofficial, from a fork of valinet/nbt-aacp).

    1 Download   the newest official release from GitHub, checked against its SHA-256 sums, kept for use without internet
    2 Connect    finds the head unit on the ENET cable (port 22, or 31 as HU Tool sets it) and says what is wrong if not
    3 Install    nbt_aa_installer.install(), unchanged: into the slot not running, read back, compared
    4 Restart    and waits until the new version has passed its 2-minute check

and under them: cluster / HUD options, back to the previous version, logs, uninstall.

Everything that touches the car goes through nbt_aa_installer.Nbt.run / put and so through its safety check: nothing
outside the project's two folders is ever changed. The password is only kept in the window while it is open. It cannot
unlock SSH or code the car: both have to be done once before (installer/README.md).

Licence: as installer/nbt_aa_installer.py (LICENSE, NOTICE.md): free, noncommercial.
"""
import hashlib
import io
import json
import os
import queue
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath

import nbt_aa_installer as engine
import nbt_ssh_unlock as unlock
from nbt_aa_installer import RT_DIR, SLOT_FILE, SLOT_INFO, SLOT_MARK, SLOT_PROVEN, InstallError

TITLE = 'NBT Easy Installer'
LATEST = 'https://api.github.com/repos/valinet/nbt-aacp/releases/latest'
DOWNLOADS = 'https://github.com/valinet/nbt-aacp/releases/download/'
MAX_DOWNLOAD = 100 * 1024 * 1024
PORTS = (22, 31)                       # 31: SSH unlocked with a USB file made by HU Tool (README, Requirements)
MAIN_PLUGIN = 'libNbtAndroidAutoMain.so'

# Files boot.sh looks for in the package folder. Only the ones the installed version's boot.sh names are offered.
OPTIONS = [
    ('hud-6wa', 'Show the arrow in the windscreen HUD too (6WA cluster with HUD)'),
    ('hud-6wa-eta', 'HUD top line: arrival time and song instead of the street'),
    ('hud-6wa-media', 'HUD top line: song also without a route'),
]
CLUSTERS = [('', 'Detect by itself (normal)'), ('cluster-6wa', 'Always 6WA'), ('cluster-6wb', 'Always 6WB')]

NEEDS = """BEFORE YOU START (once per car)

1.  An original NBT, 2013-2016 F-series.
    Not CIC, not NBT Evo. Check: Menu > Navigation > press OPTION > Navigation system version.
    The map name must contain the word NEXT.

2.  REMOTE_HMI and TERMINAL_UI active in the HU_NBT coding.
    Some cars have them on already, others do not. If you do not know: this app tells you after
    the restart when iDrive did not load CarPlay. Then turn them on with a coding tool (E-Sys and
    others). This app cannot do it.

3.  SSH unlocked on the head unit.
    Usual ways: FeatureInstaller, HU Tool, or the free serial-port method in the project's docs.
    Or use "Unlock SSH (first time)" in this app: you need a USB stick and an unlock file you make
    yourself with HU Tool. Step 2 tells you if it is still locked.

EVERY TIME

-   A Windows laptop and an ENET cable (OBD port to the laptop's network port).
    Bluetooth and ordinary Wi-Fi OBD dongles do not work: this needs a network link to the head unit.
    Wi-Fi ENET adapters are not tested.
-   Ignition on, battery well charged.
-   For the phone: a good USB cable that carries data.

NOT NEEDED

-   A USB stick for the install. The files go over the ENET cable.
    (Besides unlocking SSH, a stick is only the emergency off switch: FAT32, with a file named disable_aacp.txt on it.
    Plug it in and restart iDrive, and nothing of this project is loaded.)

This is experimental software that changes your head unit. You use it at your own risk."""


NOT_LOADED = ('The files are on the head unit, but iDrive did not load them. Most likely REMOTE_HMI and TERMINAL_UI are '
              'not active in the coding: see "What do I need?". Turn them on, then restart iDrive.')


# --------------------------------------------------------------------------------------------------------------------
# 1 Download
def cache_dir():
    base = os.environ.get('LOCALAPPDATA') if sys.platform == 'win32' else os.environ.get('XDG_CACHE_HOME')
    return Path(base or Path.home() / '.cache') / 'nbt-easy-installer'


def fetch(url, progress=None):
    request = urllib.request.Request(url, headers={'User-Agent': 'nbt-easy-installer'})
    with urllib.request.urlopen(request, timeout=30) as answer:
        total = int(answer.headers.get('Content-Length') or 0)
        data = bytearray()
        while True:
            block = answer.read(65536)
            if not block:
                break
            data.extend(block)
            if len(data) > MAX_DOWNLOAD:
                raise InstallError('The download is far bigger than a release should be. Stopped.')
            if progress and total:
                progress(len(data) / total)
    if total and len(data) != total:
        raise InstallError('The download stopped halfway. Try again.')
    return bytes(data)


def version_key(name):
    """v2026.12.14.48-be19f03d -> (2026, 12, 14, 48)"""
    return tuple(int(n) for n in re.findall(r'\d+', name.split('-')[0]))


def downloaded(cache=None):
    """The releases already on this computer, newest first."""
    cache = Path(cache or cache_dir())
    found = [p for p in cache.glob('v*') if (p / 'payload' / 'manifest.json').is_file()]
    return sorted(found, key=lambda p: version_key(p.name), reverse=True)


def use_release(folder):
    """Point the engine at a downloaded release and check every file of it. Returns its version."""
    engine.payload_dir = lambda: Path(folder) / 'payload'
    manifest = engine.load_manifest()
    if manifest.get('layout') != 'slots':
        raise InstallError('This release is packed in a way this app does not know. Get a newer NBT Easy Installer, '
                           'or use the official installer.')
    return manifest.get('version', Path(folder).name)


def unpack(data, folder):
    """The payload/ folder of the release's -python.zip into folder. The scripts in the zip are left out: only this
    app's own copy of the installer runs."""
    folder = Path(folder)
    part = folder.with_name(folder.name + '.part')
    shutil.rmtree(part, ignore_errors=True)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for info in archive.infolist():
            parts = PurePosixPath(info.filename.replace('\\', '/')).parts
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
    shutil.rmtree(folder, ignore_errors=True)
    os.replace(part, folder)


def get_latest(log, progress=None, cache=None, fetch=fetch):
    """Download the newest official release unless it is here already. Returns (folder, version, note)."""
    cache = Path(cache or cache_dir())
    try:
        release = json.loads(fetch(LATEST).decode('utf-8'))
    except (urllib.error.URLError, OSError) as exc:
        have = downloaded(cache)
        if not have:
            raise InstallError('No internet, and no version has been downloaded yet. Do step 1 once at home. (%s)' % exc)
        log('No internet (%s): using the version already here' % exc)
        return have[0], use_release(have[0]), 'no internet, using the one already downloaded'
    tag = str(release.get('tag_name', ''))
    if not re.fullmatch(r'v[0-9A-Za-z.\-]+', tag):
        raise InstallError('GitHub answered with a release name this app does not understand: %r' % tag)
    folder = cache / tag
    if (folder / 'payload' / 'manifest.json').is_file():
        try:
            return folder, use_release(folder), 'already the newest'
        except InstallError as exc:
            log('%s: downloading it again' % exc)
    asset = next((a for a in release.get('assets', []) if str(a.get('name', '')).endswith('-python.zip')), None)
    if not asset:
        raise InstallError('The newest release has no package this app can use.')
    name = asset['name']
    sums = {}
    for line in fetch(DOWNLOADS + tag + '/SHA256SUMS.txt').decode('utf-8', 'replace').splitlines():
        words = line.split()
        if len(words) >= 2:
            sums[words[-1].lstrip('*')] = words[0].lower()
    log('Downloading %s' % name)
    data = fetch(DOWNLOADS + tag + '/' + name, progress)
    digest = hashlib.sha256(data).hexdigest()
    wanted = {sums.get(name), str(asset.get('digest') or 'sha256:' + digest).split(':')[-1].lower()}
    if wanted != {digest}:
        raise InstallError('The download does not match its checksum. Try again.')
    log('Checksum OK: %s' % digest)
    unpack(data, folder)
    return folder, use_release(folder), 'downloaded'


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
        raise InstallError('The cable works and the car answers, but the head unit does not let this app in. Either '
                           'iDrive is still starting (wait a minute, try again) or SSH was never unlocked on it. '
                           'If it was never unlocked, use "Unlock SSH (first time)". See also "What do I need?".')
    raise InstallError('No car found. Check that the ENET cable is in on both ends and the ignition is on, then wait '
                       'a minute and try again. A VPN can also get in the way.')


def read_car(nbt):
    """What is on the head unit. Only reads."""
    system = nbt.run('uname -s', check=False)[1].decode('ascii', 'replace').strip()
    if system != 'QNX':
        raise InstallError('Something answered, but it is not a BMW head unit (%s).' % (system or 'no name'))
    if nbt.run("test -x '/opt/mm/bin/NmeCmdLine' && test -d '/var/opt/hmi/data/rw'", check=False)[0] != 0:
        raise InstallError('This is a head unit, but not an original NBT (an NBT Evo, for example). It cannot be '
                           'used with this project.')
    running, selected = engine.slot_state(nbt)
    versions = {}
    for slot in 'ab':
        if exists(nbt, '%s/slot-%s/%s' % (RT_DIR, slot, MAIN_PLUGIN)):
            text = nbt.run("cat '%s/slot-%s/version'" % (RT_DIR, slot), check=False)[1].decode('ascii', 'replace')
            versions[slot] = text.strip().split('\n')[0] or 'unknown version'
    return {'running': running, 'selected': selected, 'versions': versions}


def exists(nbt, path):
    return nbt.run("test -e '%s'" % path, check=False)[0] == 0


def describe(car):
    if not car['versions']:
        return 'Connected. Nothing installed yet.'
    now = car['running'] or car['selected']
    text = 'Connected. Installed: %s' % car['versions'].get(now, 'nothing')
    if car['selected'] != now and car['selected'] in car['versions']:
        text += ' (restart iDrive to start %s)' % car['versions'][car['selected']]
    return text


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
                if running and running != wanted:
                    raise RuntimeError('The new version did not start, so the head unit went back to %s by itself. '
                                       'Save the logs and report it.' % car['versions'].get(running, 'the old one'))
                if running and exists(nbt, '%s/slot-%s/%s' % (RT_DIR, running, SLOT_PROVEN)):
                    return car['versions'].get(running, '?')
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
    raise RuntimeError('No answer about the 2-minute check. Look at the iDrive screen: a green box means it is fine.')


# --------------------------------------------------------------------------------------------------------------------
# the look: light controls on the left, the dark "screen" with the state and the details on the right
UI = {
    'panel': '#EEF1F3', 'field': '#FFFFFF', 'line': '#B9C4CB', 'ink': '#16232B', 'muted': '#51616B',
    'accent': '#0B5C94', 'accent_hover': '#094B79', 'hover': '#DFE5E9', 'off': '#8A979F', 'danger': '#A3271C',
    'screen': '#10232D', 'screen_text': '#C9D6DD', 'strong': '#FFFFFF', 'trough': '#274350', 'bar': '#5BB0E0',
    'thumb': '#48636F', 'ok': '#7FD6A0', 'bad': '#FF9A8C',
}


def sharp_text():
    """Windows: draw at the display's own resolution, not enlarged (blurry). Before the first window."""
    if sys.platform == 'win32':
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass


def set_style(root, ttk):
    """The ttk styles. Returns (px, fonts); px() scales a length to the display (Tk does that for fonts only)."""
    from tkinter import font as tkfont
    scale = max(1.0, root.winfo_fpixels('1i') / 96.0)

    def px(n):
        return int(round(n * scale))

    base = tkfont.nametofont('TkDefaultFont')
    size = 13 if sys.platform == 'darwin' else 10        # macOS counts 72 points to the inch, the others 96
    family = base.actual('family')
    fixed = next((f for f in ('Consolas', 'Menlo', 'DejaVu Sans Mono') if f in tkfont.families(root)),
                 tkfont.nametofont('TkFixedFont').actual('family'))
    base.configure(size=size)
    fonts = {
        'base': base,
        'title': tkfont.Font(root, family=family, size=size + 5, weight='bold'),
        'state': tkfont.Font(root, family=family, size=size + 8, weight='bold'),
        'step': tkfont.Font(root, family=family, size=size + 1, weight='bold'),
        'bold': tkfont.Font(root, family=family, size=size, weight='bold'),
        'small': tkfont.Font(root, family=family, size=size - 1),
        'log': tkfont.Font(root, family=fixed, size=size - 1),
    }
    c = UI
    style = ttk.Style(root)
    style.theme_use('clam')     # the one theme that takes colours on Windows, macOS and Linux
    style.configure('.', background=c['panel'], foreground=c['ink'], font=base, focuscolor=c['accent'])
    style.configure('Head.TLabel', font=fonts['title'])
    style.configure('Step.TLabel', font=fonts['step'])
    style.configure('Mute.TLabel', foreground=c['muted'], font=fonts['small'])
    style.configure('TSeparator', background=c['line'])
    style.configure('TEntry', fieldbackground=c['field'], bordercolor=c['line'], lightcolor=c['field'],
                    darkcolor=c['field'], insertcolor=c['ink'], padding=(px(6), px(4)))
    style.map('TEntry', bordercolor=[('focus', c['accent'])], lightcolor=[('focus', c['accent'])],
              darkcolor=[('focus', c['accent'])])

    def button(name, back, text, border, hover, pad, font, off):
        style.configure(name, background=back, foreground=text, bordercolor=border, lightcolor=back, darkcolor=back,
                        relief='raised', borderwidth=1, padding=pad, font=font, focuscolor=text)
        fills = [('disabled', off), ('pressed', hover), ('active', hover)]
        style.map(name, background=fills, lightcolor=fills, darkcolor=fills, relief=[],
                  foreground=[('disabled', c['off'])],
                  bordercolor=[('disabled', c['line'] if off == c['panel'] != border else off)])

    pad, slim = (px(10), px(5)), (px(2), px(3))
    button('TButton', c['field'], c['ink'], c['line'], c['hover'], pad, base, c['panel'])
    button('Accent.TButton', c['accent'], '#FFFFFF', c['accent'], c['accent_hover'], pad, fonts['bold'], c['panel'])
    button('Quiet.TButton', c['panel'], c['accent'], c['panel'], c['hover'], slim, base, c['panel'])
    button('Danger.TButton', c['panel'], c['danger'], c['panel'], c['hover'], slim, base, c['panel'])
    button('Screen.TButton', c['trough'], '#FFFFFF', c['trough'], '#35586A', pad, base, c['trough'])
    for name in ('TRadiobutton', 'TCheckbutton'):
        style.configure(name, indicatorsize=px(13), indicatormargin=(0, 0, px(8), 0), padding=(0, px(3)),
                        indicatorbackground=c['field'], indicatorforeground='#FFFFFF',
                        upperbordercolor=c['muted'], lowerbordercolor=c['muted'])
        style.map(name, background=[('active', c['panel'])], indicatorbackground=[('selected', c['accent'])])
    style.configure('TProgressbar', background=c['bar'], troughcolor=c['trough'], bordercolor=c['trough'],
                    lightcolor=c['bar'], darkcolor=c['bar'], borderwidth=0, thickness=px(6))
    style.layout('Screen.Vertical.TScrollbar', [('Vertical.Scrollbar.trough', {'sticky': 'ns', 'children': [
        ('Vertical.Scrollbar.thumb', {'expand': '1', 'sticky': 'nswe'})]})])
    style.configure('Screen.Vertical.TScrollbar', background=c['thumb'], troughcolor=c['screen'],
                    bordercolor=c['screen'], lightcolor=c['thumb'], darkcolor=c['thumb'], gripcount=0, width=px(10))
    fills = [('disabled', c['screen']), ('active', '#64818E')]      # nothing to scroll: no thumb
    style.map('Screen.Vertical.TScrollbar', background=fills, lightcolor=fills, darkcolor=fills)
    return px, fonts


# --------------------------------------------------------------------------------------------------------------------
# the window
class App:
    STEPS = [('Download', 'Get newest version'), ('Connect', 'Find my car'),
             ('Install', 'Install / Update'), ('Restart', 'Restart iDrive')]

    def __init__(self, hosts=None, ports=PORTS):
        import tkinter as tk
        from tkinter import filedialog, messagebox, ttk
        self.tk, self.ttk, self.box, self.files = tk, ttk, messagebox, filedialog
        self.hosts, self.ports = hosts, ports
        self.events = queue.Queue()
        self.busy = False
        self.release = self.address = self.car = self.login = None
        sharp_text()
        self.root = root = tk.Tk()
        root.title(TITLE)
        root.configure(background=UI['panel'])
        self.px, self.fonts = px, fonts = set_style(root, ttk)
        root.columnconfigure(1, weight=1)
        root.rowconfigure(0, weight=1)

        # --- left: the four steps, the other actions below them
        side = ttk.Frame(root, padding=(px(20), px(14)))
        side.grid(row=0, column=0, sticky='ns')
        side.columnconfigure(0, weight=1, minsize=px(370))
        ttk.Label(side, text='CarPlay and Android Auto', style='Head.TLabel').grid(row=0, column=0, sticky='w')
        ttk.Label(side, style='Mute.TLabel', wraplength=px(370), justify='left',
                  text='For the BMW NBT. Unofficial helper: installs the official nbt-aacp releases by valinet and '
                       'contributors.').grid(row=1, column=0, sticky='w', pady=(px(2), px(8)))
        self.buttons, self.status = [], []
        commands = [self.do_download, self.do_connect, self.do_install, self.do_restart]
        for i, (name, action) in enumerate(self.STEPS):
            step = ttk.Frame(side)
            step.grid(row=2 + i, column=0, sticky='ew', pady=(0, px(8)))
            step.columnconfigure(1, weight=1)
            ttk.Label(step, text='%d' % (i + 1), style='Step.TLabel', width=2).grid(row=0, column=0, sticky='w')
            ttk.Label(step, text=name, style='Step.TLabel').grid(row=0, column=1, sticky='w')
            button = ttk.Button(step, text=action, command=commands[i], width=19)
            button.grid(row=0, column=2, sticky='e')
            line = ttk.Label(step, style='Mute.TLabel', wraplength=px(340), justify='left')
            line.grid(row=1, column=1, columnspan=2, sticky='w', pady=(px(2), 0))
            self.status.append(line)
            self.buttons.append(button)
            if i == 1:
                login = ttk.Frame(step)
                login.grid(row=2, column=1, columnspan=2, sticky='ew', pady=(px(5), 0))
                login.columnconfigure(1, weight=1)
                ttk.Label(login, text='Password (never saved)').grid(row=0, column=0, padx=(0, px(8)))
                self.password = tk.StringVar()
                entry = ttk.Entry(login, textvariable=self.password, show='\u2022', width=14, font=fonts['base'])
                entry.grid(row=0, column=1, sticky='ew')
                entry.bind('<Return>', lambda event: self.do_connect())
        ttk.Separator(side, orient='horizontal').grid(row=6, column=0, sticky='ew', pady=(px(2), px(6)))
        extra = ttk.Frame(side)
        extra.grid(row=7, column=0, sticky='ew')
        extra.columnconfigure((0, 1), weight=1, uniform='extra')
        self.extras = []
        for text, command, row, column in [
                ('Cluster and HUD...', self.do_options, 0, 1), ('Back to previous version', self.do_back, 1, 0),
                ('Save logs', self.do_logs, 1, 1), ('Uninstall', self.do_uninstall, 2, 0),
                ('Unlock SSH (first time)...', self.do_unlock, 0, 0)]:
            button = ttk.Button(extra, text=text, command=command,
                                width=0,
                                style='Danger.TButton' if text == 'Uninstall' else 'Quiet.TButton')
            button.grid(row=row, column=column, sticky='w')
            self.extras.append(button)

        # --- right: the state in large type, the details below it
        screen = tk.Frame(root, background=UI['screen'], padx=px(26), pady=px(16))
        screen.grid(row=0, column=1, sticky='nsew')
        screen.columnconfigure(0, weight=1)
        screen.rowconfigure(1, minsize=px(104))      # room for the long messages: the details stay in place
        screen.rowconfigure(2, minsize=px(34))       # and when the bar comes and goes
        screen.rowconfigure(3, weight=1)
        self.state = tk.Label(screen, background=UI['screen'], font=fonts['state'], anchor='w')
        self.state.grid(row=0, column=0, sticky='w')
        ttk.Button(screen, text='What do I need?', command=self.show_needs, style='Screen.TButton').grid(
            row=0, column=1, columnspan=2, sticky='e')
        self.message = tk.Label(screen, background=UI['screen'], foreground=UI['screen_text'], anchor='nw',
                                justify='left')
        self.message.grid(row=1, column=0, columnspan=3, sticky='new', pady=(px(8), 0))
        self.bar = ttk.Progressbar(screen, maximum=1.0)
        self.bar.grid(row=2, column=0, columnspan=3, sticky='ew', pady=px(8))
        self.bar.grid_remove()
        self.output = tk.Text(screen, height=8, width=20, state='disabled', wrap='word', font=fonts['log'],
                              relief='flat', borderwidth=0, highlightthickness=0, background=UI['screen'],
                              foreground=UI['screen_text'], selectbackground=UI['accent'],
                              selectforeground='#FFFFFF', spacing1=px(2))
        self.output.grid(row=3, column=0, columnspan=2, sticky='nsew')
        self.output.tag_configure('bad', foreground=UI['bad'])
        scroll = ttk.Scrollbar(screen, style='Screen.Vertical.TScrollbar', command=self.output.yview)
        scroll.grid(row=3, column=2, sticky='ns')
        self.output.configure(yscrollcommand=scroll.set)
        screen.bind('<Configure>', lambda event: self.message.configure(
            wraplength=max(px(200), event.width - 2 * px(26))))
        self.set_status(0, 'Needs internet. You can do this at home.')
        self.set_status(1, 'ENET cable in, ignition on. Type the password, then click.')
        self.set_status(2, 'Do steps 1 and 2 first.')
        self.set_status(3, 'After the install.')
        have = downloaded()
        if have:
            try:
                self.release = (have[0], use_release(have[0]))
                self.set_status(0, 'Ready: %s. Click to look for a newer one.' % self.release[1])
            except InstallError as exc:
                self.write(str(exc))
        self.show_state('Ready', message='Four steps, from top to bottom. New here? Read "What do I need?" first.')
        self.refresh()
        # never lower than the left side needs (with two lines at every step): its last buttons would be cut off
        root.update_idletasks()
        lines = sum(line.winfo_reqheight() for line in self.status)
        least_h = side.winfo_reqheight() + 4 * (2 * fonts['small'].metrics('linespace') + px(2)) - lines
        least_w = side.winfo_reqwidth() + px(380)
        root.minsize(least_w, least_h)
        root.geometry('%dx%d' % (max(least_w, min(px(980), root.winfo_screenwidth() - px(80))),
                                 max(least_h, min(px(600), root.winfo_screenheight() - px(80)))))
        self.pump()

    # --- helpers; everything the worker thread says goes through the queue
    def log(self, text):
        self.events.put(lambda: self.write(str(text)))

    def say(self, step, text):
        self.events.put(lambda: self.set_status(step, text))

    def progress(self, part):
        self.events.put(lambda: self.show_part(part))

    def show_part(self, part):
        self.bar.stop()
        self.bar.configure(mode='determinate', value=part)

    def show_state(self, text, colour='strong', message=None):
        """The large line on the screen, and the text under it (None: as it is)."""
        self.state.configure(text=text, foreground=UI[colour])
        if message is not None:
            self.message.configure(text=message)

    def write(self, text):
        self.output.configure(state='normal')
        for line in text.split('\n'):
            line = re.sub(r' +(\d+ bytes)$', r'  \1', line)      # the size column is for a terminal's width
            self.output.insert('end', line + '\n', 'bad' if line.startswith('Error: ') else '')
        self.output.see('end')
        self.output.configure(state='disabled')

    def set_status(self, step, text):
        self.message.configure(text=text)        # in full on the screen, two lines of it at the step
        self.status[step].configure(text=text if len(text) <= 88 else text[:86].rsplit(' ', 1)[0] + ' ...')

    def refresh(self):
        def state(widget, on):
            widget.configure(state='normal' if on and not self.busy else 'disabled')
        installed = bool(self.car and self.car['versions'])
        state(self.buttons[0], True)
        state(self.buttons[1], True)
        state(self.buttons[2], self.release and self.car)
        state(self.buttons[3], installed)
        state(self.extras[0], installed)
        state(self.extras[1], installed and previous_slot(self.car))
        state(self.extras[2], self.car)
        state(self.extras[3], installed)
        state(self.extras[4], True)              # unlock SSH: a one-time setup, available before connecting
        following = self.next_step()
        for i, button in enumerate(self.buttons):
            button.configure(style='Accent.TButton' if i == following else 'TButton')

    def next_step(self):
        """The step whose button is filled (only the look; None: nothing left to do)."""
        if not self.release:
            return 0
        if not self.car:
            return 1
        now = self.car['versions'].get(self.car['selected'])
        if now != self.release[1]:
            return 2
        return 3 if self.car['running'] != self.car['selected'] else None

    def pump(self):
        while not self.events.empty():
            self.events.get()()
        self.root.after(80, self.pump)

    def work(self, step, job, done=None):
        """job() in a thread; done(its result) in the window. An error goes to the step's line."""
        if self.busy:
            return
        self.busy = True
        self.bar.configure(mode='indeterminate', value=0)
        self.bar.start(15)
        self.bar.grid()
        self.show_state('Working ...')
        self.refresh()

        def finish(result, error):
            self.busy = False
            self.bar.stop()
            self.bar.grid_remove()
            self.show_state('Needs your attention' if error else 'Done', 'bad' if error else 'ok')
            if error:
                self.set_status(step, error)
                self.write('Error: ' + error)
            elif done:
                done(result)
            self.refresh()

        def run():
            result = error = None
            try:
                result = job()
            except (InstallError, RuntimeError) as exc:
                error = str(exc)
            except Exception as exc:      # unexpected: show it instead of dying silently
                error = '%s: %s' % (type(exc).__name__, exc)
            self.events.put(lambda: finish(result, error))

        threading.Thread(target=run, daemon=True).start()

    def background(self, job, done=None, fail=None):
        """Like work(), but for the unlock window: errors go to fail() (its own status line), not a step line."""
        if self.busy:
            return
        self.busy = True
        self.refresh()

        def finish(result, error):
            self.busy = False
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
            except (InstallError, RuntimeError) as exc:
                error = str(exc)
            except Exception as exc:
                error = '%s: %s' % (type(exc).__name__, exc)
            self.events.put(lambda: finish(result, error))

        threading.Thread(target=run, daemon=True).start()

    def open(self):
        """A new SSH connection with the login that worked in step 2."""
        host, port, password = self.login
        return engine.Nbt(host, port, 'root', password=password, log=lambda text: None)

    def with_car(self, job):
        """job(nbt) on a connection, then read the car again."""
        def run():
            nbt = self.open()
            try:
                result = job(nbt)
                car = read_car(nbt)
            finally:
                nbt.close()
            self.events.put(lambda: setattr(self, 'car', car))
            return result
        return run

    # --- the steps
    def show_needs(self):
        window = self.tk.Toplevel(self.root)
        window.title('What do I need?')
        window.configure(background=UI['panel'])
        px = self.px
        text = self.tk.Text(window, width=92, height=30, wrap='word', padx=px(22), pady=px(16),
                            font=self.fonts['base'], background=UI['panel'], foreground=UI['ink'], relief='flat',
                            borderwidth=0, highlightthickness=0, spacing1=px(2))
        text.tag_configure('head', font=self.fonts['step'])
        for line in NEEDS.split('\n'):
            text.insert('end', line + '\n', 'head' if line.isupper() or line.startswith('BEFORE YOU') else '')
        text.configure(state='disabled')
        scroll = self.ttk.Scrollbar(window, command=text.yview)
        scroll.pack(side='right', fill='y')
        text.configure(yscrollcommand=scroll.set)
        text.pack(side='left', fill='both', expand=True)

    def do_download(self):
        def done(result):
            self.release = result[:2]
            self.set_status(0, 'Ready: %s (%s)' % (result[1], result[2]))
            if self.car:
                self.set_status(2, 'Ready to install.')
        self.set_status(0, 'Looking for the newest version ...')
        self.work(0, lambda: get_latest(self.log, self.progress), done)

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
            nbt = engine.Nbt(host, port, 'root', password=password, log=self.log)
            try:
                return (host, port, password), read_car(nbt)
            finally:
                nbt.close()

        def done(result):
            self.login, self.car = result
            self.set_status(1, describe(self.car))
            self.set_status(2, 'Ready to install.' if self.release else 'Do step 1 first.')
            if self.car['versions']:
                self.set_status(3, 'Ready.')
        self.work(1, job, done)

    def do_install(self):
        if not self.box.askyesno(TITLE, 'Before you go on:\n\n'
                                 '  - battery charged, ignition on\n'
                                 '  - an original NBT (the map name has NEXT in it)\n'
                                 '  - you accept that this is experimental and at your own risk\n\n'
                                 'Install %s now?' % self.release[1]):
            return
        total = len(engine.load_manifest()['files'])
        count = [0]

        def log(text):
            self.log(text)
            if str(text).startswith(('  write ', '  same  ')):
                count[0] += 1
                self.progress(min(1.0, count[0] / total))
                self.say(2, 'Copying file %d of %d. Leave the cable in.' % (min(count[0], total), total))

        def done(result):
            self.bar.configure(value=1.0)
            self.set_status(1, describe(self.car))
            self.set_status(2, 'Done. The old version is still there if you want it back.'
                            if previous_slot(self.car) else 'Done.')
            self.set_status(3, 'Now restart iDrive.')
        self.set_status(2, 'Starting ...')
        self.work(2, self.with_car(lambda nbt: engine.install(nbt, log)), done)

    def do_restart(self):
        if not self.box.askyesno(TITLE, 'Restart iDrive now?\n\nA new version then checks itself for 2 minutes. Leave '
                                 'the ignition on and do not lock the car until this window says it is done.'):
            return
        password = self.login[2]

        def connect():
            host, port = find_car(lambda text: None, self.hosts, self.ports)
            return engine.Nbt(host, port, 'root', password=password, log=lambda text: None)

        def job():
            nbt = self.open()
            try:
                engine.reboot(nbt, self.log, host=self.login[0])
            finally:
                nbt.close()
            version = wait_until_good(connect, lambda text: self.say(3, text))
            nbt = connect()
            try:
                return version, read_car(nbt)
            finally:
                nbt.close()

        def done(result):
            version, self.car = result
            self.set_status(1, describe(self.car))
            self.set_status(3, 'All good, %s is running. Plug in the phone; hold BACK to open CarPlay / Android Auto. '
                               'The first connection can take 3 minutes.' % version)
        self.set_status(3, 'Restarting ...')
        self.work(3, job, done)

    # --- under the steps
    def do_options(self):
        self.message.configure(text='Reading the settings ...')
        self.work(3, self.with_car(read_options), self.show_options)

    def show_options(self, result):
        known, on = result
        self.show_state('Ready', message='')
        window = self.tk.Toplevel(self.root)
        window.title('Cluster and HUD')
        window.transient(self.root)
        px = self.px
        window.configure(background=UI['panel'])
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
            self.work(3, self.with_car(lambda nbt: write_options(nbt, self.log, wanted)),
                      lambda changed: self.set_status(3, 'Saved. Restart iDrive to use it.' if changed
                                                      else 'Nothing changed.'))
        self.ttk.Button(frame, text='Save', command=save, style='Accent.TButton').pack(anchor='e')

    def do_back(self):
        slot = previous_slot(self.car)
        if self.box.askyesno(TITLE, 'Go back to %s?\n\nThe version you have now stays on the head unit too.'
                             % self.car['versions'][slot]):
            self.work(3, self.with_car(lambda nbt: go_back(nbt, self.log)),
                      lambda version: self.set_status(3, 'Restart iDrive to go back to %s.' % version))

    def do_logs(self):
        target = self.files.asksaveasfilename(defaultextension='.zip',
                                              initialfile='nbt-aa-logs-%s.zip' % time.strftime('%Y%m%d-%H%M%S'))
        if target:
            self.work(3, self.with_car(lambda nbt: engine.save_logs(nbt, self.log, target)),
                      lambda result: self.set_status(3, 'Logs saved. They can hold private things (street names, '
                                                        'phone names): look before you post them.'))

    def do_uninstall(self):
        if self.box.askyesno(TITLE, 'Remove CarPlay / Android Auto and all its settings from the head unit?'):
            def done(result):
                self.set_status(1, describe(self.car))
                self.set_status(3, 'Removed. Hold the power button for about 30 seconds to restart iDrive.')
            self.work(3, self.with_car(lambda nbt: engine.uninstall(nbt, self.log)), done)

    def do_unlock(self):
        """A one-time wizard: prepare the user's own HU Tool stick, restart over the cable, then make SSH permanent.
        The app never makes the unlock file; the user brings their own (see nbt_ssh_unlock)."""
        tk, ttk, px = self.tk, self.ttk, self.px
        host = (self.hosts or [engine.DEFAULT_HOST])[0]
        pick = {'bin': None, 'stick': None, 'found': None}
        win = tk.Toplevel(self.root)
        win.title('Unlock SSH (first time)')
        win.transient(self.root)
        win.configure(background=UI['panel'])
        frame = ttk.Frame(win, padding=px(20))
        frame.pack(fill='both', expand=True)
        intro = tk.Text(frame, width=88, height=13, wrap='word', padx=0, pady=0, font=self.fonts['base'],
                        background=UI['panel'], foreground=UI['ink'], relief='flat', borderwidth=0,
                        highlightthickness=0, spacing1=px(2))
        intro.insert('1.0', unlock.STEPS)
        intro.configure(state='disabled')
        intro.pack(fill='x')
        status = ttk.Label(frame, font=self.fonts['bold'], wraplength=px(640), justify='left',
                           text='You bring your own UPDxxxxx.bin, made by HU Tool. This app does not make it.')

        def say(text):
            status.configure(text=text)

        row1 = ttk.Frame(frame)
        row1.pack(fill='x', pady=(px(10), 0))
        binlbl = ttk.Label(row1, text='no file chosen', style='Mute.TLabel')

        def choose_bin():
            path = self.files.askopenfilename(title='Your UPDxxxxx.bin from HU Tool',
                                              filetypes=[('NBT unlock file', '*.bin'), ('All files', '*.*')])
            if path:
                pick['bin'] = path
                binlbl.configure(text=os.path.basename(path))
        ttk.Button(row1, text='1. Choose unlock file (.bin)', command=choose_bin).pack(side='left')
        binlbl.pack(side='left', padx=px(8))

        row2 = ttk.Frame(frame)
        row2.pack(fill='x', pady=(px(6), 0))
        sticklbl = ttk.Label(row2, text='no stick chosen', style='Mute.TLabel')

        def choose_stick():
            path = self.files.askdirectory(title='The USB stick (its drive)')
            if path:
                pick['stick'] = path
                sticklbl.configure(text=path)
        ttk.Button(row2, text='2. Choose USB stick', command=choose_stick).pack(side='left')
        sticklbl.pack(side='left', padx=px(8))

        row3 = ttk.Frame(frame)
        row3.pack(fill='x', pady=(px(6), 0))
        ttk.Label(row3, text='Last 5 of VIN (optional):').pack(side='left')
        vin = tk.StringVar()
        ttk.Entry(row3, textvariable=vin, width=10, font=self.fonts['base']).pack(side='left', padx=px(6))

        def prepare():
            if not pick['bin'] or not pick['stick']:
                say('Choose your .bin file and the USB stick first.')
                return
            digits = vin.get()                    # read the field here, not in the worker thread (Tk is not thread-safe)
            self.background(lambda: unlock.prepare_stick(pick['bin'], pick['stick'], digits),
                            lambda written: say('Stick ready: %s. Put it in the car: Settings > Software update > '
                                                'Update software (it ends with an error, that is normal). Then step 4.'
                                                % os.path.basename(str(written))), say)
        ttk.Button(row3, text='3. Prepare stick', command=prepare).pack(side='left', padx=(px(12), 0))

        row4 = ttk.Frame(frame)
        row4.pack(fill='x', pady=(px(10), 0))

        def restart():
            say('Restarting the head unit over the cable. Leave the stick in.')
            self.background(lambda: engine.reboot(None, self.log, host=host),
                            lambda _: say('Restarting. About 2 minutes after it comes back, click step 5.'), say)
        ttk.Button(row4, text='4. Restart head unit', command=restart).pack(side='left')

        def find():
            def ok(found):
                pick['found'] = found
                say('SSH is open on %s port %d. Type the head unit password, then step 6.' % found)
            self.background(lambda: find_car(self.log, self.hosts, self.ports), ok, say)
        ttk.Button(row4, text='5. Find SSH', command=find).pack(side='left', padx=(px(8), 0))

        row5 = ttk.Frame(frame)
        row5.pack(fill='x', pady=(px(10), 0))
        ttk.Label(row5, text='Head unit password:').pack(side='left')
        ttk.Entry(row5, textvariable=self.password, show='\u2022', width=22, font=self.fonts['base']).pack(side='left', padx=px(6))

        def permanent():
            password = self.password.get()
            if not password:
                say('Type the head unit password first.')
                return

            def job():
                found = pick['found'] or find_car(lambda text: None, self.hosts, self.ports)
                nbt = engine.Nbt(found[0], found[1], 'root', password=password, log=self.log)
                try:
                    return unlock.make_permanent(nbt, self.log)
                finally:
                    nbt.close()
            self.background(job, lambda _: say('SSH is permanent. Take the stick out, close this window, and use '
                                               '"Find my car". From now on it is just plug in and click.'), say)
        ttk.Button(row5, text='6. Make SSH permanent', command=permanent).pack(side='left', padx=(px(12), 0))

        status.pack(anchor='w', pady=(px(14), 0))
        ttk.Button(frame, text='Close', command=win.destroy).pack(anchor='e', pady=(px(10), 0))


def main():
    if engine.paramiko is None:
        sys.exit(engine.tr('no_paramiko'))
    App().root.mainloop()


if __name__ == '__main__':
    main()
