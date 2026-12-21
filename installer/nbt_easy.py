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
    This app cannot unlock it. It tells you in step 2 if it is still locked.

EVERY TIME

-   A Windows laptop and an ENET cable (OBD port to the laptop's network port).
    Bluetooth and ordinary Wi-Fi OBD dongles do not work: this needs a network link to the head unit.
    Wi-Fi ENET adapters are not tested.
-   Ignition on, battery well charged.
-   For the phone: a good USB cable that carries data.

NOT NEEDED

-   A USB stick. The files go over the ENET cable.
    (A stick is only the emergency off switch: FAT32, with a file named disable_aacp.txt on it.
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
# the window
class App:
    STEPS = [('Download', 'Get newest version'), ('Connect', 'Find my car'),
             ('Install', 'Install / Update'), ('Restart', 'Restart iDrive')]

    def __init__(self, hosts=None, ports=PORTS):
        import tkinter as tk
        from tkinter import filedialog, messagebox, scrolledtext, ttk
        self.tk, self.ttk, self.box, self.files = tk, ttk, messagebox, filedialog
        self.hosts, self.ports = hosts, ports
        self.events = queue.Queue()
        self.busy = False
        self.release = self.address = self.car = self.login = None
        self.root = root = tk.Tk()
        root.title(TITLE)
        root.minsize(720, 600)
        ACCENT, INK, MUTE, LINE, BG = '#1f6feb', '#1b1f24', '#57606a', '#d7dbe0', '#ffffff'
        self.MUTE = MUTE
        root.configure(background=BG)
        style = ttk.Style(root)
        try:
            style.theme_use('clam')               # a flat, modern look that is the same on Windows, Mac and Linux
        except tk.TclError:
            pass
        head_font = 'Segoe UI' if sys.platform == 'win32' else 'TkDefaultFont'
        mono_font = 'Consolas' if sys.platform == 'win32' else 'TkFixedFont'
        for name in ('.', 'TFrame', 'TLabel', 'TCheckbutton', 'TRadiobutton'):
            style.configure(name, background=BG, foreground=INK)
        style.configure('Head.TLabel', font=(head_font, 17, 'bold'), foreground=INK)
        style.configure('Step.TLabel', font=(head_font, 11, 'bold'), foreground=ACCENT)
        style.configure('Mute.TLabel', foreground=MUTE)
        style.configure('TButton', padding=(10, 6))
        style.configure('Accent.TButton', foreground='#ffffff', padding=(10, 7), borderwidth=0)
        style.map('Accent.TButton',
                  background=[('disabled', '#a6c0ef'), ('pressed', '#17509f'), ('active', '#2a7bf0'),
                              ('!disabled', ACCENT)],
                  foreground=[('disabled', '#eef2fb'), ('!disabled', '#ffffff')])
        style.configure('TProgressbar', background=ACCENT, troughcolor='#eef0f3', borderwidth=0, thickness=8)
        style.configure('TSeparator', background=LINE)
        style.configure('TEntry', fieldbackground='#ffffff', padding=3)
        self.mono = (mono_font, 9)
        frame = ttk.Frame(root, padding=20)
        frame.pack(fill='both', expand=True)
        frame.columnconfigure(1, weight=1)
        ttk.Label(frame, text='CarPlay and Android Auto for the BMW NBT', style='Head.TLabel').grid(
            row=0, column=0, columnspan=2, sticky='w')
        ttk.Button(frame, text='What do I need?', command=self.show_needs).grid(row=0, column=2, sticky='e')
        ttk.Label(frame, style='Mute.TLabel',
                  text='Unofficial helper. Installs the official nbt-aacp releases by valinet and contributors.').grid(
            row=1, column=0, columnspan=3, sticky='w', pady=(2, 10))
        ttk.Separator(frame, orient='horizontal').grid(row=1, column=0, columnspan=3, sticky='sew')
        self.buttons, self.status = [], []
        commands = [self.do_download, self.do_connect, self.do_install, self.do_restart]
        for i, (name, action) in enumerate(self.STEPS):
            row = 2 + i * 2
            ttk.Label(frame, text='%d  %s' % (i + 1, name), style='Step.TLabel', width=12).grid(
                row=row, column=0, sticky='nw', pady=(8, 0))
            line = ttk.Label(frame, text='', wraplength=370, justify='left')
            line.grid(row=row, column=1, sticky='w', padx=8, pady=(8, 0))
            button = ttk.Button(frame, text=action, command=commands[i], width=22, style='Accent.TButton')
            button.grid(row=row, column=2, sticky='ne', pady=(6, 0))
            self.status.append(line)
            self.buttons.append(button)
        login = ttk.Frame(frame)
        login.grid(row=5, column=1, columnspan=2, sticky='w', padx=8, pady=(4, 0))
        ttk.Label(login, text='Head unit password:').pack(side='left')
        self.password = tk.StringVar()
        entry = ttk.Entry(login, textvariable=self.password, show='*', width=22)
        entry.pack(side='left', padx=6)
        entry.bind('<Return>', lambda event: self.do_connect())
        ttk.Label(login, text='(never saved)', foreground='#555555').pack(side='left')
        self.bar = ttk.Progressbar(frame, maximum=1.0)
        self.bar.grid(row=10, column=0, columnspan=3, sticky='ew', pady=(16, 10))
        ttk.Separator(frame, orient='horizontal').grid(row=11, column=0, columnspan=3, sticky='ew')
        ttk.Label(frame, text='More', style='Step.TLabel').grid(row=12, column=0, sticky='w', pady=(10, 2))
        extra = ttk.Frame(frame)
        extra.grid(row=13, column=0, columnspan=3, sticky='w', pady=(0, 2))
        self.extras = []
        for text, command in [('Cluster and HUD...', self.do_options), ('Back to previous version', self.do_back),
                              ('Save logs', self.do_logs), ('Uninstall', self.do_uninstall),
                              ('Unlock SSH (first time)...', self.do_unlock)]:
            button = ttk.Button(extra, text=text, command=command)
            button.pack(side='left', padx=(0, 8))
            self.extras.append(button)
        ttk.Label(frame, text='Details', style='Mute.TLabel').grid(row=14, column=0, sticky='w', pady=(12, 2))
        self.output = scrolledtext.ScrolledText(frame, height=8, state='disabled', font=self.mono,
                                                background='#f6f8fa', relief='flat', borderwidth=8)
        self.output.grid(row=15, column=0, columnspan=3, sticky='nsew')
        frame.rowconfigure(15, weight=1)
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
        self.refresh()
        self.pump()

    # --- helpers; everything the worker thread says goes through the queue
    def log(self, text):
        self.events.put(lambda: self.write(str(text)))

    def say(self, step, text):
        self.events.put(lambda: self.set_status(step, text))

    def progress(self, part):
        self.events.put(lambda: self.bar.configure(value=part))

    def write(self, text):
        self.output.configure(state='normal')
        self.output.insert('end', text + '\n')
        self.output.see('end')
        self.output.configure(state='disabled')

    def set_status(self, step, text):
        self.status[step].configure(text=text)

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

    def pump(self):
        while not self.events.empty():
            self.events.get()()
        self.root.after(80, self.pump)

    def work(self, step, job, done=None):
        """job() in a thread; done(its result) in the window. An error goes to the step's line."""
        if self.busy:
            return
        self.busy = True
        self.bar.configure(value=0)
        self.refresh()

        def finish(result, error):
            self.busy = False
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
        text = self.tk.Text(window, width=98, height=36, wrap='word', padx=14, pady=12, font=('Segoe UI', 10))
        text.insert('1.0', NEEDS)
        text.configure(state='disabled')
        text.pack(fill='both', expand=True)

    def do_download(self):
        def done(result):
            self.release = result[:2]
            self.set_status(0, 'Ready: %s (%s)' % (result[1], result[2]))
            if self.car:
                self.set_status(2, 'Ready to install.')
        self.set_status(0, 'Looking for the newest version ...')
        self.work(0, lambda: get_latest(self.log, self.progress), done)

    def do_connect(self):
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
        self.work(3, self.with_car(read_options), self.show_options)

    def show_options(self, result):
        known, on = result
        window = self.tk.Toplevel(self.root)
        window.title('Cluster and HUD')
        window.transient(self.root)
        frame = self.ttk.Frame(window, padding=16)
        frame.pack()
        self.ttk.Label(frame, text='Which instrument cluster?', style='Step.TLabel').pack(anchor='w')
        cluster = self.tk.StringVar(value=next((n for n, _ in CLUSTERS if n and n in on), ''))
        for name, text in CLUSTERS:
            if not name or name in known:
                self.ttk.Radiobutton(frame, text=text, value=name, variable=cluster).pack(anchor='w')
        self.ttk.Label(frame, text='Head-up display', style='Step.TLabel').pack(anchor='w', pady=(12, 0))
        ticks = {}
        for name, text in OPTIONS:
            if name in known:
                ticks[name] = self.tk.BooleanVar(value=name in on)
                self.ttk.Checkbutton(frame, text=text, variable=ticks[name]).pack(anchor='w')
        if not ticks:
            self.ttk.Label(frame, text='The installed version has no HUD options here.').pack(anchor='w')
        self.ttk.Label(frame, foreground='#555555', wraplength=420, justify='left',
                       text='Only what the installed version supports is listed. Everything else is in iDrive under '
                            'CarPlay / Android Auto > OPTION > Settings.').pack(anchor='w', pady=(12, 8))

        def save():
            wanted = {name for name, tick in ticks.items() if tick.get()} | ({cluster.get()} - {''})
            window.destroy()
            self.work(3, self.with_car(lambda nbt: write_options(nbt, self.log, wanted)),
                      lambda changed: self.set_status(3, 'Saved. Restart iDrive to use it.' if changed
                                                      else 'Nothing changed.'))
        self.ttk.Button(frame, text='Save', command=save).pack(anchor='e')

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
        tk, ttk = self.tk, self.ttk
        host = (self.hosts or [engine.DEFAULT_HOST])[0]
        pick = {'bin': None, 'stick': None, 'found': None}
        win = tk.Toplevel(self.root)
        win.title('Unlock SSH (first time)')
        win.transient(self.root)
        frame = ttk.Frame(win, padding=16)
        frame.pack(fill='both', expand=True)
        intro = tk.Text(frame, width=94, height=15, wrap='word', padx=12, pady=10, font=('Segoe UI', 10))
        intro.insert('1.0', unlock.STEPS)
        intro.configure(state='disabled')
        intro.pack(fill='x')
        status = ttk.Label(frame, foreground='#555555', wraplength=660, justify='left',
                           text='You bring your own UPDxxxxx.bin, made by HU Tool. This app does not make it.')

        def say(text):
            status.configure(text=text)

        row1 = ttk.Frame(frame)
        row1.pack(fill='x', pady=(10, 0))
        binlbl = ttk.Label(row1, text='no file chosen', foreground='#555555')

        def choose_bin():
            path = self.files.askopenfilename(title='Your UPDxxxxx.bin from HU Tool',
                                              filetypes=[('NBT unlock file', '*.bin'), ('All files', '*.*')])
            if path:
                pick['bin'] = path
                binlbl.configure(text=os.path.basename(path))
        ttk.Button(row1, text='1. Choose unlock file (.bin)', command=choose_bin).pack(side='left')
        binlbl.pack(side='left', padx=8)

        row2 = ttk.Frame(frame)
        row2.pack(fill='x', pady=(6, 0))
        sticklbl = ttk.Label(row2, text='no stick chosen', foreground='#555555')

        def choose_stick():
            path = self.files.askdirectory(title='The USB stick (its drive)')
            if path:
                pick['stick'] = path
                sticklbl.configure(text=path)
        ttk.Button(row2, text='2. Choose USB stick', command=choose_stick).pack(side='left')
        sticklbl.pack(side='left', padx=8)

        row3 = ttk.Frame(frame)
        row3.pack(fill='x', pady=(6, 0))
        ttk.Label(row3, text='Last 5 of VIN (optional):').pack(side='left')
        vin = tk.StringVar()
        ttk.Entry(row3, textvariable=vin, width=10).pack(side='left', padx=6)

        def prepare():
            if not pick['bin'] or not pick['stick']:
                say('Choose your .bin file and the USB stick first.')
                return
            digits = vin.get()                    # read the field here, not in the worker thread (Tk is not thread-safe)
            self.background(lambda: unlock.prepare_stick(pick['bin'], pick['stick'], digits),
                            lambda written: say('Stick ready: %s. Put it in the car: Settings > Software update > '
                                                'Update software (it ends with an error, that is normal). Then step 4.'
                                                % os.path.basename(str(written))), say)
        ttk.Button(row3, text='3. Prepare stick', command=prepare).pack(side='left', padx=(12, 0))

        row4 = ttk.Frame(frame)
        row4.pack(fill='x', pady=(10, 0))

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
        ttk.Button(row4, text='5. Find SSH', command=find).pack(side='left', padx=(8, 0))

        row5 = ttk.Frame(frame)
        row5.pack(fill='x', pady=(10, 0))
        ttk.Label(row5, text='Head unit password:').pack(side='left')
        ttk.Entry(row5, textvariable=self.password, show='*', width=22).pack(side='left', padx=6)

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
        ttk.Button(row5, text='6. Make SSH permanent', command=permanent).pack(side='left', padx=(12, 0))

        status.pack(anchor='w', pady=(12, 0))
        ttk.Button(frame, text='Close', command=win.destroy).pack(anchor='e', pady=(10, 0))


def main():
    if engine.paramiko is None:
        sys.exit(engine.tr('no_paramiko'))
    App().root.mainloop()


if __name__ == '__main__':
    main()
