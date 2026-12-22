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
RELEASES = 'https://api.github.com/repos/valinet/nbt-aacp/releases?per_page=100'
OLDEST = (2026, 12, 8)                 # releases before that are packed another way: use_release() refuses them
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
    return get_release(release, log, progress, cache, fetch)


def list_releases(fetch=fetch):
    """The official releases this app can install, newest first, as GitHub describes them."""
    try:
        found = json.loads(fetch(RELEASES).decode('utf-8'))
    except (urllib.error.URLError, OSError) as exc:
        raise InstallError('The list of versions could not be loaded. It needs internet. (%s)' % exc)
    usable = [r for r in found if re.fullmatch(r'v[0-9A-Za-z.\-]+', str(r.get('tag_name', '')))
              and version_key(r['tag_name']) >= OLDEST and not r.get('draft')
              and any(str(a.get('name', '')).endswith('-python.zip') for a in r.get('assets', []))]
    return sorted(usable, key=lambda r: version_key(r['tag_name']), reverse=True)


def get_release(release, log, progress=None, cache=None, fetch=fetch):
    """Download this release unless it is here already. Returns (folder, version, note)."""
    cache = Path(cache or cache_dir())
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
        raise InstallError('This release has no package this app can use.')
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
        raise InstallError('The cable works, but the head unit does not let this app in:\n'
                           '- iDrive is still starting: wait a minute, try again.\n'
                           '- SSH was never unlocked: use "Unlock SSH (first time)".')
    raise InstallError('No car found. Check these, then try again:\n'
                       '- ENET cable in at both ends.\n'
                       '- Ignition on for a minute.\n'
                       '- VPN off.')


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
    for name, back in (('TEntry', side), ('Now.TEntry', now)):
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


# What stands out in the large message: for people who only glance at it.
BOLD = re.compile('|'.join((
    'iDrive is still starting', 'SSH was never unlocked', 'wait a minute', 'ENET cable in', 'Ignition on', '(?:leave the )?ignition on',
    'VPN off', 'REMOTE_HMI and TERMINAL_UI', 'do not lock the car', 'Leave the cable in', 'type its password',
    'hold BACK', 'Hold the power button', 'Now restart iDrive', 'Restart iDrive', 'needs internet', 'No internet',
    'wrong user or password', r'\b20\d\d\.\d+\.\d+[\w.+-]*\w', r'"[^"\n]+"')))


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
class App:
    STEPS = [('Download', 'Get newest version'), ('Connect', 'Find my car'),
             ('Install', 'Install / Update'), ('Restart', 'Restart iDrive')]
    # the large line: before a step, while it runs, after it, when it went wrong
    BEFORE = ['Get the newest version', 'Connect to your car', 'Ready to install', 'Restart iDrive']
    TITLES = [('Downloading', 'Downloaded', 'Download failed'), ('Connecting', 'Connected', 'Not connected'),
              ('Installing', 'Installed', 'Install failed'), ('Restarting', 'Ready to use', 'Restart not confirmed')]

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
        root.configure(background=UI['side'])
        dark_title(root)
        self.px, self.fonts, self.images = px, fonts, _ = set_style(root, ttk)
        self.online = None          # the releases on GitHub, once the list was asked for
        self.failed = None          # the step that went wrong last
        self.picked = False         # the version was chosen by hand: then also an older one is the next step
        self.opened = False         # the details were opened by an error, not by hand
        root.columnconfigure(1, weight=1)
        root.rowconfigure(0, weight=1)

        # --- left: the four steps, the other actions below them
        side = ttk.Frame(root, padding=(px(12), px(14)))
        side.grid(row=0, column=0, sticky='ns')
        side.columnconfigure(0, weight=1, minsize=px(386))
        ttk.Label(side, text='CarPlay and Android Auto', style='Head.TLabel').grid(
            row=0, column=0, sticky='w', padx=px(10))
        ttk.Label(side, style='Mute.TLabel', wraplength=px(366), justify='left',
                  text='Unofficial helper for valinet\'s nbt-aacp releases').grid(row=1, column=0, sticky='w', padx=px(10), pady=(px(2), px(8)))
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
        ttk.Button(screen, text='What do I need?', command=self.show_needs, style='Page.TButton').grid(
            row=0, column=1, sticky='e')
        self.state = text('state', 'text')
        self.state.grid(row=1, column=0, columnspan=2, sticky='w', pady=(px(4), px(2)))
        self.message = Message(screen, tk, fonts)
        self.message.box.grid(row=2, column=0, columnspan=2, sticky='new')
        self.bar = ttk.Progressbar(screen, maximum=1.0)
        self.bar.grid(row=3, column=0, columnspan=2, sticky='ew')
        self.bar.grid_remove()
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
        self.copy = ttk.Button(foot, text='Copy details', style='Page.TButton', command=self.copy_details)
        self.set_status(0, 'Needs internet. You can do this at home.')
        self.set_status(1, 'ENET cable in, ignition on. Type the password, then click.')
        self.set_status(2, 'Newest version, or choose another one here.')
        self.set_status(3, 'After an install, or any time you want.')
        have = downloaded()
        if have:
            try:
                self.release = (have[0], use_release(have[0]))
                self.set_status(0, 'Ready: %s. Click to look for a newer one.' % self.release[1])
            except InstallError as exc:
                self.write(str(exc))
        self.refresh()
        self.show_next()
        if not have:
            self.message.configure(text='You can do this at home, it only needs internet. New here? Read "What do I '
                                        'need?" first.')
        # never lower than the left side needs (with two lines at three of the steps): its last buttons would be cut off
        root.update_idletasks()
        lines = sum(line.winfo_reqheight() for line in self.status)
        least_h = side.winfo_reqheight() + 7 * fonts['small'].metrics('linespace') + 4 * px(2) - lines
        least_w = side.winfo_reqwidth() + px(430)
        root.minsize(least_w, least_h)
        root.geometry('%dx%d' % (max(least_w, min(px(1040), root.winfo_screenwidth() - px(80))),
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
        self.root.clipboard_clear()
        self.root.clipboard_append(self.output.get('1.0', 'end').strip() + '\n')
        self.copy.configure(text='Copied')

    def write(self, text):
        self.output.configure(state='normal')
        colour = 'bad' if text.startswith('Error: ') else ''
        for line in text.split('\n'):
            line = re.sub(r' +(\d+ bytes)$', r'  \1', line)      # the size column is for a terminal's width
            self.output.insert('end', line + '\n', colour)
        self.output.see('end')
        self.output.configure(state='disabled')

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
        if not self.up_to_date():
            return 2
        return 3 if self.car['running'] != self.car['selected'] else None

    def up_to_date(self):
        """The car has the version chosen here; or a newer one, unless this one was chosen by hand."""
        there = self.car['versions'].get(self.car['selected']) if self.car and self.release else None
        if not there or there == self.release[1]:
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
        lines = []
        for action, _, name in self.choices:
            name = name if action == 'list' else name[1:]
            notes = (['on the car'] if name in there else []) + (['not downloaded'] if action == 'get' else [])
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
            self.work(0, lambda: get_release(what, self.log, self.progress), self.picked_version,
                      ('Downloading', 'Downloaded', 'Download failed'))
        else:
            try:
                self.picked_version((what, use_release(what)))
            except InstallError as exc:
                if self.release:
                    use_release(self.release[0])        # back to the one before
                self.refresh()
                self.show_state('Version not usable', 'bad', '%s. Use "Get newest version".' % exc)

    def picked_version(self, result):
        self.release, self.picked, self.failed = result[:2], True, None
        self.set_status(0, 'Ready: %s. Click to look for a newer one.' % self.release[1])
        self.set_status(2, 'Ready to install %s.' % self.release[1])
        self.refresh()
        self.show_next()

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

    def lacks_version(self, text):
        """True, and said so, when an action on the installed version has none: not connected, or nothing installed."""
        if not self.car:
            self.need(1, text)
        elif not self.car['versions']:
            self.show_state('Nothing installed yet', message='There is no version on the car. Install one first.')
        return not (self.car and self.car['versions'])

    def pump(self):
        while not self.events.empty():
            self.events.get()()
        self.link.tick()
        self.root.after(40, self.pump)

    def work(self, step, job, done=None, titles=None):
        """job() in a thread; done(its result) in the window. An error goes to the step's line. titles: the large line
        (while it runs, after it, when it went wrong) of a job that is not the step itself."""
        if self.busy:
            return
        self.busy = True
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

        def finish(result, error):
            self.busy = False
            self.bar.stop()
            self.bar.grid_remove()
            self.link.show(moving=False)
            if error and error.startswith('Found the head unit'):       # no password typed yet: nothing went wrong
                self.show_state('Type the password', step=shown)
                self.set_status(step, error)
            elif error:
                self.failed = step if own else None
                self.show_state(titles[2], 'bad', step=shown)
                self.set_status(step, error)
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
        window.configure(background=UI['side'])
        dark_title(window)
        px = self.px
        text = self.tk.Text(window, width=92, height=30, wrap='word', padx=px(22), pady=px(16),
                            font=self.fonts['base'], background=UI['side'], foreground=UI['text'], relief='flat',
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
            self.release, self.picked = result[:2], False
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
        if not self.release:
            self.need(0, 'There is no version on this computer to install yet. Download one first.')
            return
        if not self.car:
            self.need(1, 'Connect to your car first, then install. ENET cable in, ignition on, password typed.')
            return
        if not self.box.askyesno(TITLE, 'Before you go on:\n\n'
                                 '  - battery charged, ignition on\n'
                                 '  - an original NBT (the map name has NEXT in it)\n'
                                 '  - you accept that this is experimental and at your own risk\n\n'
                                 '%sInstall %s now?' % (
                                     'This version is on the car already. That is fine, it is installed again.\n\n'
                                     if self.release[1] in self.car['versions'].values() else '', self.release[1])):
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

    def restart_only(self):
        """A restart with no version of this project to wait for: not connected (then through the car's gateway, without
        a password), or nothing installed."""
        login = self.login if self.car else None
        if not self.box.askyesno(TITLE, 'Restart iDrive now? It is gone for a minute or two.' + (
                '' if login else '\n\nYou are not connected, so this app cannot see what is installed. If you installed a '
                'version in the last few minutes, connect first (step 2): a restart during its 2-minute check can '
                'make the car go back to the version before.')):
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
        if self.lacks_version('Connect to your car first, then change the cluster and HUD settings.'):
            return
        self.message.configure(text='Reading what the installed version can do.')
        self.work(3, self.with_car(read_options), self.show_options,
                  ('Reading settings', 'Settings', 'Settings not read'))

    def show_options(self, result):
        known, on = result
        self.show_next()
        window = self.tk.Toplevel(self.root)
        window.title('Cluster and HUD')
        window.transient(self.root)
        px = self.px
        window.configure(background=UI['side'])
        dark_title(window)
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
                                                      else 'Nothing changed.'),
                      ('Saving settings', 'Settings saved', 'Settings not saved'))
        self.ttk.Button(frame, text='Save', command=save, style='Accent.TButton').pack(anchor='e')

    def do_back(self):
        if self.lacks_version('Connect to your car first, then go back to the previous version.'):
            return
        slot = previous_slot(self.car)
        if not slot:
            self.show_state('No previous version', message='Only one version is on the car. After the next update you can '
                                                           'go back to this one.')
            return
        if self.box.askyesno(TITLE, 'Go back to %s?\n\nThe version you have now stays on the head unit too.'
                             % self.car['versions'][slot]):
            self.work(3, self.with_car(lambda nbt: go_back(nbt, self.log)),
                      lambda version: self.set_status(3, 'Restart iDrive to go back to %s.' % version),
                      ('Going back', 'Ready to go back', 'Not changed'))

    def do_logs(self):
        if not self.car:
            self.need(1, 'Connect to your car first, then save its logs.')
            return
        target = self.files.asksaveasfilename(defaultextension='.zip',
                                              initialfile='nbt-aa-logs-%s.zip' % time.strftime('%Y%m%d-%H%M%S'))
        if target:
            self.work(3, self.with_car(lambda nbt: engine.save_logs(nbt, self.log, target)),
                      lambda result: self.set_status(3, 'Logs saved. They can hold private things (street names, '
                                                        'phone names): look before you post them.'),
                      ('Saving logs', 'Logs saved', 'Logs not saved'))

    def do_uninstall(self):
        if self.lacks_version('Connect to your car first, then uninstall.'):
            return
        if self.box.askyesno(TITLE, 'Remove CarPlay / Android Auto and all its settings from the head unit?'):
            def done(result):
                self.set_status(1, describe(self.car))
                self.set_status(3, 'Removed. Hold the power button for about 30 seconds to restart iDrive.')
            self.work(3, self.with_car(lambda nbt: engine.uninstall(nbt, self.log)), done,
                      ('Removing', 'Removed', 'Not removed'))

    def do_unlock(self):
        """A one-time wizard: prepare the user's own HU Tool stick, restart over the cable, then make SSH permanent.
        The app never makes the unlock file; the user brings their own (see nbt_ssh_unlock)."""
        tk, ttk, px = self.tk, self.ttk, self.px
        host = (self.hosts or [engine.DEFAULT_HOST])[0]
        pick = {'bin': None, 'stick': None, 'found': None}
        win = tk.Toplevel(self.root)
        win.title('Unlock SSH (first time)')
        win.transient(self.root)
        win.configure(background=UI['side'])
        dark_title(win)
        frame = ttk.Frame(win, padding=px(20))
        frame.pack(fill='both', expand=True)
        intro = tk.Text(frame, width=88, height=16, wrap='word', padx=0, pady=0, font=self.fonts['base'],
                        background=UI['side'], foreground=UI['text'], relief='flat', borderwidth=0,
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
        ttk.Label(row5, text='default is often  ts&SK412', style='Mute.TLabel').pack(side='left', padx=px(8))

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

        def _already(port):             # if SSH already answers, this whole wizard is unnecessary - say so up front
            if port:
                say('Good news: this car already answers SSH on port %d - you do NOT need to unlock it. '
                    'Close this window and use "Find my car", then Install.' % port)
        self.background(lambda: unlock.ssh_port(host), _already, lambda _: None)

        ttk.Button(frame, text='Close', command=win.destroy).pack(anchor='e', pady=(px(10), 0))


def main():
    if engine.paramiko is None:
        sys.exit(engine.tr('no_paramiko'))
    App().root.mainloop()


if __name__ == '__main__':
    main()
