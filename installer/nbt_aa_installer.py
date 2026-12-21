#!/usr/bin/env python3
"""NBT Android Auto installer.

Writes the Android Auto package (service + iDrive's "CarPlay / Android Auto" page, opened by holding BACK) to a BMW NBT head unit over
SSH. The user only enters the head unit's IP address and the root password; nothing is stored on the computer.

What it changes on the head unit (and nothing else):
  /var/opt/hmi/data/rw/NbtAndroidAutoRT/        settings, vid.dpi, logs/, snapshots/, the slot file, and the
                                                two slots slot-a/ and slot-b/: each a complete version (the real
                                                plugin, its XML and texts, boot.sh, the programs, the certificates)
  /var/opt/hmi/data/rw/Plugins/NbtAndroidAuto/  the loader libNbtAndroidAuto.so and the manifest: iDrive loads the
                                                loader, which loads the plugin of a slot (src/idrive/aa_loader.c)
Slots (user 2026-12-06): an install goes into one slot, by default the one not running, so the running version stays
as the fallback; --slot a|b (or the window's Slot field) chooses. The slot's "unproven" mark is set first, then the
files are written, then the mark is removed and the slot file names the slot: the loader never starts a half-written
slot, and a slot whose start did not run 2 minutes (a crash) is not started again; once it has run 2 minutes, the
plugin leaves "proven" in it and its starts are no longer checked (user 2026-12-11), until the next install into it
removes "proven". Every file is written as
<name>.tmp, read back and compared byte by byte, and only then renamed into place. The loader and the manifest change
together: written into NbtAndroidAutoRT/plugin.new and swapped in with two renames. Uninstall removes exactly these
two directories. In memory only (gone at the next reboot): the loader's link /fs/ram3/nbt-aa-slot, boot.sh's link of
the CarPlay call library for natp (/opt/speech/lib/liba2i_client.so), /fs/ram3, /dev/shmem.

GUI:  python3 nbt_aa_installer.py
CLI:  python3 nbt_aa_installer.py --cli install|uninstall|logs|reboot [--host 169.254.199.99] [--slot a|b] [--dry-run]
Needs: Python 3.8+ with tkinter (GUI) and paramiko (pip install paramiko). The release builds bundle both.
"""
import argparse
import getpass
import hashlib
import io
import json
import locale
import os
import posixpath
import queue
import re
import shlex
import socket
import struct
import sys
import threading
import time
import zipfile
from pathlib import Path

try:
    import paramiko
except ImportError:  # shown nicely by the GUI / CLI below
    paramiko = None

APP_NAME = 'NBT Android Auto Installer'
DEFAULT_HOST = '169.254.199.99'
RT_DIR = '/var/opt/hmi/data/rw/NbtAndroidAutoRT'
PLUGIN_DIR = '/var/opt/hmi/data/rw/Plugins/NbtAndroidAuto'
SLOT_FILE = RT_DIR + '/slot'                    # "a" / "b": the slot the loader starts
SLOT_INFO = '/fs/ram3/nbt-aa-slot-info'         # the loader, this boot: running=a|b|none|disabled
SLOT_LINK = '/fs/ram3/nbt-aa-slot'              # the loader's link to the running slot
NATIVE_DIR = '/fs/ram3/nbt-aa-native'           # native_service's folder in RAM: its programs' logs of this boot
SLOT_MARK = 'unproven'
SLOT_PROVEN = 'proven'                          # the plugin, after the slot's first 2 minutes: no mark from then on

# --------------------------------------------------------------------------------------------------------------------
# The safety net (user 2026-12-07, after the slot cleanup ran rm -rf on <slot>/. and <slot>/..): every command is
# checked before it is sent. A command that changes files may name only paths inside our two folders (and the
# loader's two RAM files); no '.' or '..' in a path, no wildcards, no variables, a relative path only after a cd into
# our folders; slay only for our own programs. Anything else is refused and nothing of that command reaches the head
# unit. The dry run (--dry-run) sends only the commands that read (READS) and prints the others.
# Also refused (2026-12-11; each of these got through before, test_installer_guard.py): a program the installer does
# not run (reboot, dd, ... were not looked at, only the programs in CHANGES and slay were), a command substitution
# (` or $( outside single quotes), a quoted operator ('&&' is a word to the shell, a separator to shlex: it hid
# "rm -rf '<ours>/x' '&&' cat /opt" as cat), an operator shlex returns as one run (');' and '&&(' hid the rm after them
# among the words before them; '>|' and '&>' write to a file), a slay naming any program not ours (only the last name
# was looked at); a cd counts only for what follows it with && (cd x || rm y, (cd x); rm y run rm elsewhere).
CHANGES = {'rm', 'rmdir', 'mv', 'cp', 'touch', 'mkdir', 'chmod', 'ln'}
READS = {'uname', 'test', 'ls', 'cksum', 'cat', 'pidin', 'grep', 'sed', 'true', 'sloginfo', 'tail'}
OTHERS = {'cd', 'echo', 'slay'}                 # the only other programs the installer runs (checked below)
OUR_PROGRAMS = {'native_service', 'nbt_cluster'}
SEPARATORS = {'&&', '||', ';', '(', ')', '|', '&'}
OPERATOR_CHARS = '();<>|&'                      # shlex's punctuation_chars


def simple_commands(command):
    """[(words, redirect targets, the separator after it)] of a shell command line, split at && || ; ( ) | &.
    ValueError for an operator the check does not know."""
    lex = shlex.shlex(command, posix=True, punctuation_chars=True)
    lex.whitespace_split = True
    result, words, targets, redirect = [], [], [], None
    for token in list(lex) + [';']:
        if token in SEPARATORS:
            if words or targets:
                result.append((words, targets, token))
            words, targets = [], []
        elif token in ('>', '>>', '>&'):
            redirect = token
        elif redirect:
            if not (redirect == '>&' and (token.isdigit() or token == '-')):   # 2>&1: a descriptor, no file
                targets.append(token)
            redirect = None
        elif token and all(c in OPERATOR_CHARS for c in token):
            raise ValueError('a shell operator the check does not follow: %s' % token)
        else:
            words.append(token)
    return result


def live_syntax(command):
    """A command substitution (` or $( outside single quotes) or a quoted operator in command, or None."""
    state, start, i = None, 0, 0
    while i < len(command):
        c = command[i]
        if state != "'" and c == '\\':
            i += 2
            continue
        if state != "'" and (c == '`' or command.startswith('$(', i)):
            return 'a command substitution'
        if c in '\'"' and state in (None, c):
            if state and command[start:i] and all(p in OPERATOR_CHARS for p in command[start:i]):
                return 'a quoted shell operator: %s' % command[start - 1:i + 1]
            state, start = (None if state else c), i + 1
        i += 1
    return None


def refused(command, root=''):
    """Why command must not be sent, or None."""
    allowed = [RT_DIR, PLUGIN_DIR, SLOT_LINK, SLOT_INFO] + ([root + RT_DIR, root + PLUGIN_DIR] if root else [])
    problem = live_syntax(command)
    if problem:
        return problem
    try:
        commands = simple_commands(command)
    except ValueError as exc:
        return 'cannot read the command (%s)' % exc
    cwd = None

    def outside(path):
        if any(c in path for c in '*?[$`~'):
            return 'a wildcard or variable in %s' % path
        if not path.startswith('/'):
            if cwd is None:
                return 'a relative path without a cd into our folders: %s' % path
            path = cwd + '/' + path
        if any(part in ('.', '..') for part in path.split('/')):
            return "'.' or '..' in %s" % path
        path = posixpath.normpath(path)
        if not any(path == a or path.startswith(a + '/') for a in allowed):
            return 'outside our folders: %s' % path
        return None

    last = '&&'
    for words, targets, after in commands:
        if last != '&&':
            cwd = None                             # a cd holds only for what follows it with &&
        last = after
        while words and '=' in words[0] and not words[0].startswith('/'):
            words = words[1:]                      # VAR=value before the program
        for target in targets:
            if target == '/dev/null':
                continue
            problem = outside(target)
            if problem:
                return 'writes ' + problem
        if not words:
            continue
        verb, args = posixpath.basename(words[0]), [w for w in words[1:] if not w.startswith('-')]
        if verb not in CHANGES | READS | OTHERS:
            return 'a program the installer does not run: %s' % verb
        if verb == 'cd':
            problem = outside(args[0]) if args else 'cd without a folder'
            if problem:
                return problem
            cwd = posixpath.normpath(args[0] if args[0].startswith('/') else (cwd or '') + '/' + args[0])
        elif verb in CHANGES:
            if verb == 'chmod':
                args = args[1:]                    # the mode
            if not args:
                return '%s without a path' % verb
            for arg in args:
                if arg == '2':                     # the 2 of 2>/dev/null
                    continue
                problem = outside(arg)
                if problem:
                    return '%s: %s' % (verb, problem)
        elif verb == 'slay':
            names = [w for i, w in enumerate(words[1:], 1) if not w.startswith('-') and words[i - 1] != '-s']
            if not names or any(n not in OUR_PROGRAMS for n in names):
                return 'slay of a program that is not ours: %s' % ' '.join(words)
    return None


def reads_only(command):
    """True when every part of command only reads (the dry run sends these)."""
    try:
        commands = simple_commands(command)
    except ValueError:
        return False
    for words, targets, _ in commands:
        if any(t not in ('/dev/null',) for t in targets):
            return False
        if words and posixpath.basename(words[0]) not in READS:
            return False
    return True


def payload_dir():
    base = Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parent))
    return base / 'payload'


# --------------------------------------------------------------------------------------------------------------------
# texts
def _is_german():
    names = [os.environ.get(k, '') for k in ('LC_ALL', 'LC_MESSAGES', 'LANG')]
    try:
        names.append(locale.getlocale()[0] or '')
    except ValueError:
        pass
    if sys.platform == 'win32':
        try:
            import ctypes
            if ctypes.windll.kernel32.GetUserDefaultUILanguage() & 0x3ff == 0x07:
                return True
        except Exception:
            pass
    return any(n.lower().startswith(('de', 'german')) for n in names)


GERMAN = _is_german()
T = {
    'host': ('IP-Adresse des NBT', 'NBT IP address'),
    'port': ('Port', 'Port'),
    'user': ('Benutzer', 'User'),
    'password': ('Passwort', 'Password'),
    'install': ('Installieren / Aktualisieren', 'Install / Update'),
    'uninstall': ('Deinstallieren', 'Uninstall'),
    'logs': ('Diagnose-Logs speichern', 'Save diagnostic logs'),
    'reboot': ('Head Unit neu starten', 'Reboot head unit'),
    'intro': ('Laptop per Ethernet (ENET) mit dem Auto verbinden, Zuendung an, IP und root-Passwort eingeben.',
              'Connect the laptop to the car via Ethernet (ENET), ignition on, enter IP and root password.'),
    'confirm_uninstall': ('Android Auto wirklich vom NBT entfernen?', 'Really remove Android Auto from the NBT?'),
    'confirm_reboot': ('Head Unit wirklich neu starten?', 'Really reboot the head unit?'),
    'done_install': ('Fertig. Jetzt das iDrive neu starten (Knopf "Head Unit neu starten" oder Ein/Aus-Knopf ca. 30 s '
                     'halten). Danach: BACK gedrueckt halten oeffnet CarPlay / Android Auto.',
                     'Done. Now restart iDrive (the "Reboot head unit" button, or hold the power button for about '
                     '30 s). Then: hold BACK to open CarPlay / Android Auto.'),
    'done_uninstall': ('Entfernt. Nach dem naechsten iDrive-Neustart ist alles weg.',
                       'Removed. Everything is gone after the next iDrive restart.'),
    'busy': ('Bitte warten ...', 'Please wait ...'),
    'rebooting': ('Starte die Head Unit neu (nbt_reset) ...', 'Rebooting the head unit (nbt_reset) ...'),
    'reboot_no_bin': ('nbt_reset ist auf der Head Unit noch nicht installiert, versuche direkten Reset ueber ENET ...',
                      'nbt_reset is not installed on the head unit yet, trying direct reset over ENET ...'),
    'gateway_searching': ('Suche das Gateway des Autos (HSFZ) ...', 'Searching for the car\'s gateway (HSFZ) ...'),
    'gateway_found': ('Gateway gefunden: %s', 'Gateway found: %s'),
    'gateway_none': ('Kein Gateway gefunden: ENET-Kabel und Zuendung pruefen, oder Passwort fuer SSH eingeben.',
                     'No gateway found: check the ENET cable and ignition, or enter the SSH password.'),
    'reboot_via_gateway': ('Sende den Reset ueber das Gateway %s (direkt vom Laptop) ...',
                           'Sending the reset through the gateway %s (directly from the laptop) ...'),
    'rebooted': ('Die Head Unit startet neu.', 'The head unit is rebooting.'),
    'no_paramiko': ('Das Python-Paket "paramiko" fehlt: pip install paramiko',
                    'The Python package "paramiko" is missing: pip install paramiko'),
    'error': ('Fehler', 'Error'),
    'slot': ('Installieren in Slot', 'Install into slot'),
    'slot_auto': ('Automatisch', 'Automatic'),
    'slot_hint': ('Automatisch nimmt den Slot, der nicht laeuft. Die jetzige Version bleibt im anderen.',
                  'Automatic uses the slot that is not running. Your current version stays in the other one.'),
    'subtitle': ('Installer fuer das BMW NBT', 'Installer for the BMW NBT'),
    'ready': ('Bereit', 'Ready'),
    'keep_on': ('Zuendung anlassen und das Kabel nicht abziehen.', 'Keep the ignition on and the cable plugged in.'),
    'bad_port': ('Der Port muss eine Zahl sein, normalerweise 22.', 'The port must be a number, normally 22.'),
    'no_payload': ('Installationspaket fehlt', 'Installation package missing'),
    'no_payload_more': ('Der Ordner "payload" gehoert neben den Installer. Das Release noch einmal komplett entpacken.',
                        'The "payload" folder belongs next to the installer. Unpack the whole release again.'),
    'doing_install': ('Installiere ...', 'Installing ...'),
    'doing_uninstall': ('Deinstalliere ...', 'Uninstalling ...'),
    'doing_logs': ('Speichere die Logs ...', 'Saving the logs ...'),
    'doing_reboot': ('Starte die Head Unit neu ...', 'Rebooting the head unit ...'),
    'ok_install': ('Installiert', 'Installed'),
    'ok_uninstall': ('Deinstalliert', 'Uninstalled'),
    'ok_logs': ('Logs gespeichert', 'Logs saved'),
    'ok_reboot': ('Neustart gesendet', 'Reboot sent'),
    'failed_install': ('Nicht installiert', 'Install failed'),
    'failed_uninstall': ('Nicht deinstalliert', 'Uninstall failed'),
    'failed_logs': ('Logs nicht gespeichert', 'Logs not saved'),
    'failed_reboot': ('Kein Neustart', 'Reboot failed'),
    'slot_target': ('Installiere in Slot %s (laeuft gerade: %s)', 'Installing into slot %s (running now: %s)'),
    'slot_none': ('keiner', 'none'),
    'slot_done': ('Slot %s ist komplett und wird ab dem naechsten Start verwendet.',
                  'Slot %s is complete and is used from the next start on.'),
    'logs_pending': ('Achtung: Version %s ist installiert, laeuft aber noch nicht, diese Logs sind von der alten. Erst '
                     'die Head Unit neu starten (Knopf "Head Unit neu starten"), dann die Logs erneut speichern.',
                     'Note: version %s is installed but not running yet, so these logs are of the old one. Reboot the '
                     'head unit first (the "Reboot head unit" button), then save the logs again.'),
    'old_payload': ('Das Paket ist von vor den Slots (2026-12-06): mit make_payload.py neu bauen.',
                    'The package is from before the slots (2026-12-06): rebuild it with make_payload.py.'),
}


def tr(key):
    return T[key][0 if GERMAN else 1]


class InstallError(Exception):
    pass


# --------------------------------------------------------------------------------------------------------------------
# SSH access (exec channels only: the NBT's sshd has no reliable SFTP)
class Nbt:
    def __init__(self, host, port, user, password=None, key_file=None, log=print, dry_run=False):
        self.log = log
        self.root = ''          # install / uninstall / save_logs set it (a test directory below which they work)
        self.dry_run = dry_run
        self.client = paramiko.SSHClient()
        # Lay users cannot verify host keys; the link is a direct cable to the car. The fingerprint is logged.
        self.client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        try:
            pkey = paramiko.RSAKey.from_private_key_file(key_file) if key_file else None
            self.client.connect(host, port=port, username=user, password=password, pkey=pkey,
                                disabled_algorithms={'pubkeys': ['rsa-sha2-512', 'rsa-sha2-256']} if pkey else None,
                                look_for_keys=False, allow_agent=False, timeout=20, banner_timeout=60,
                                auth_timeout=60)
        except paramiko.AuthenticationException:
            raise InstallError('Login failed: wrong user or password.' if not GERMAN else
                               'Anmeldung fehlgeschlagen: Benutzer oder Passwort falsch.')
        except paramiko.SSHException as exc:
            if 'host key' in str(exc).lower():
                raise InstallError('The NBT only offers ssh-rsa host keys, which paramiko %s no longer supports. '
                                   'Use paramiko 3.x: pip install "paramiko>=3.4,<4"' % paramiko.__version__)
            raise InstallError('SSH error: %s' % exc)
        except (socket.timeout, OSError) as exc:
            raise InstallError(('No connection to %s:%d (%s). Cable, IP address and ignition?' if not GERMAN else
                                'Keine Verbindung zu %s:%d (%s). Kabel, IP-Adresse und Zuendung pruefen.')
                               % (host, port, exc))
        key = self.client.get_transport().get_remote_server_key()
        self.log('SSH %s@%s:%d  host key %s %s' % (user, host, port, key.get_name(),
                                                   hashlib.sha256(key.asbytes()).hexdigest()[:32]))
        self.client.get_transport().set_keepalive(15)

    def close(self):
        self.client.close()

    def run(self, command, stdin=b'', timeout=120, check=True):
        problem = refused(command, self.root)
        if problem:
            raise InstallError('Refused, nothing of it sent to the head unit (%s): %s' % (problem, command))
        if self.dry_run and not reads_only(command):
            self.log('  dry run, not sent: %s' % command)
            return 0, b'', b''
        return self.execute(command, stdin, timeout, check)

    def execute(self, command, stdin, timeout, check):
        """The command over an exec channel (only through run, which checks it first)."""
        channel = self.client.get_transport().open_session(timeout=20)
        channel.settimeout(timeout)
        channel.exec_command(command)
        if stdin:
            view = memoryview(stdin)
            for offset in range(0, len(view), 32768):
                channel.sendall(view[offset:offset + 32768])
        channel.shutdown_write()
        out, err = bytearray(), bytearray()
        deadline = time.monotonic() + timeout
        while True:
            while channel.recv_ready():
                out.extend(channel.recv(65536))
            while channel.recv_stderr_ready():
                err.extend(channel.recv_stderr(65536))
            # done at EOF, not at the exit status: OpenSSH sends that as soon as the command exits, ahead of output
            # still in its buffer (session.c, session_exit_message), so a 1 MB read-back came back short whenever
            # the link was slower than the head unit (against a local OpenSSH behind 100 Mbit: every time)
            if (channel.eof_received or channel.closed) and channel.exit_status_ready() \
                    and not channel.recv_ready() and not channel.recv_stderr_ready():
                break
            if time.monotonic() > deadline:
                channel.close()
                raise InstallError('Timeout: ' + command)
            time.sleep(0.02)
        code = channel.recv_exit_status()
        channel.close()
        if check and code != 0:
            raise InstallError('Command failed (%d): %s\n%s' % (code, command, (err or out).decode('utf-8', 'replace')))
        return code, bytes(out), bytes(err)

    def put(self, data, target, mode):
        """Write data to target atomically: target.tmp, read back, compare, chmod, rename."""
        tmp = target + '.tmp'
        if self.dry_run:
            problem = refused("cat > '%s'" % tmp, self.root)
            if problem:
                raise InstallError('Refused (%s): %s' % (problem, target))
            self.log('  dry run, not written: %s (%d bytes)' % (target, len(data)))
            return
        self.run("cat > '%s'" % tmp, stdin=data)
        _, back, _ = self.run("cat '%s'" % tmp)
        if back != data:
            self.run("rm -f '%s'" % tmp, check=False)
            raise InstallError('Read-back mismatch: %s (%d of %d bytes back)' % (target, len(back), len(data)))
        self.run("chmod %s '%s' && mv '%s' '%s'" % (mode, tmp, tmp, target))


# --------------------------------------------------------------------------------------------------------------------
def _crc_table():
    table = []
    for i in range(256):
        c = i << 24
        for _ in range(8):
            c = ((c << 1) ^ 0x04C11DB7) if c & 0x80000000 else (c << 1)
        table.append(c & 0xFFFFFFFF)
    return table


_CRC_TABLE = _crc_table()


def posix_cksum(data):
    """The POSIX cksum CRC (what `cksum` prints first): CRC-32/CKSUM over the data and its length."""
    crc = 0
    for b in data:
        crc = ((crc << 8) & 0xFFFFFFFF) ^ _CRC_TABLE[((crc >> 24) ^ b) & 0xFF]
    n = len(data)
    while n:
        crc = ((crc << 8) & 0xFFFFFFFF) ^ _CRC_TABLE[((crc >> 24) ^ (n & 0xFF)) & 0xFF]
        n >>= 8
    return (~crc) & 0xFFFFFFFF


def installed_sums(nbt, targets):
    """{target: (crc, size)} of the files already on the head unit, from one `cksum` call. Empty when the head unit has
    no cksum or its output is not the POSIX form: then every file is written, as before."""
    code, out, _ = nbt.run('cksum ' + ' '.join("'%s'" % t for t in targets) + ' 2>/dev/null', check=False)
    sums = {}
    for line in out.decode('utf-8', 'replace').splitlines():
        parts = line.split(None, 2)
        if len(parts) == 3 and parts[0].isdigit() and parts[1].isdigit():
            sums[parts[2]] = (int(parts[0]), int(parts[1]))
    return sums


def load_manifest():
    directory = payload_dir()
    manifest_path = directory / 'manifest.json'
    if not manifest_path.exists():
        raise InstallError('Payload missing: ' + str(manifest_path))
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    for entry in manifest['files']:
        data = (directory / entry['source']).read_bytes()
        if hashlib.sha256(data).hexdigest() != entry['sha256']:
            raise InstallError('Payload damaged: ' + entry['source'])
        entry['data'] = data
    return manifest


def preflight(nbt, log, root):
    code, out, _ = nbt.run('uname -s; uname -m; uname -r', check=False)
    info = out.decode('utf-8', 'replace').split()
    log('System: ' + ' '.join(info))
    if not info or info[0] != 'QNX':
        raise InstallError('This is not a QNX head unit (uname: %s).' % ' '.join(info))
    checks = [
        ("test -d '%s/var/opt/hmi/data/rw'" % root, 'HMI data directory /var/opt/hmi/data/rw', True),
        ("test -x '%s/opt/mm/bin/NmeCmdLine'" % root, 'Cinemo NmeCmdLine (video decoder)', True),
        ("test -f '%s/opt/mm/lib/cinemo/cinemo_classes.xml'" % root, 'Cinemo configuration', True),
        ("test -f '%s/opt/sys/lib/libsys_dsi_colibry.so.3'" % root, 'DSI library (iDrive controller)', False),
        ("test -e '%s/dev/DisplayManager:0'" % root, 'DisplayManager', False),
    ]
    for command, what, required in checks:
        ok = nbt.run(command, check=False)[0] == 0
        log(('  ok      ' if ok else ('  MISSING ' if required else '  warning ')) + what)
        if required and not ok:
            raise InstallError('Unsupported head unit: %s not found. Only the original NBT is supported.' % what)
    if nbt.run('test -d /opt/hmi/ID5/data/ro/Plugins/NbtAad -o -d /var/opt/hmi/data/rw/Plugins/NbtAad',
               check=False)[0] == 0:
        log('  warning another Android Auto solution (NbtAad) is installed - do not run both at once')
    probe = root + RT_DIR + '/.write-test'
    nbt.run("mkdir -p '%s' '%s'" % (root + RT_DIR, root + PLUGIN_DIR))
    if nbt.run("touch '%s' && rm -f '%s'" % (probe, probe), check=False)[0] != 0:
        raise InstallError('The HMI data directory is read-only.')


def slot_state(nbt, root=''):
    """(running, selected): the slot the loader started at this boot ('a', 'b' or None, from its info file in RAM) and
    the one the slot file names ('a' when it is missing, as the loader reads it)."""
    running = None
    if not root:
        _, out, _ = nbt.run("cat '%s'" % SLOT_INFO, check=False)
        for line in out.decode('ascii', 'replace').splitlines():
            if line.startswith('running=') and line[8:9] in ('a', 'b'):
                running = line[8]
    _, out, _ = nbt.run("cat '%s'" % (root + SLOT_FILE), check=False)
    selected = 'b' if out.decode('ascii', 'replace').strip().lower().startswith('b') else 'a'
    return running, selected


def listing(nbt, folder):
    """The names in a folder on the head unit, without '.' and '..': its ls lists them for root (car 2026-12-07: the
    slot cleanup took them for old files, and 'rm -rf <slot>/.' removed the slot just written)."""
    _, out, _ = nbt.run("ls '%s'" % folder, check=False)
    return [n for n in out.decode('utf-8', 'replace').split() if n not in ('.', '..') and '/' not in n]


def write_files(nbt, log, entries, force):
    """entries with 'path' (where it goes): written unless the head unit has the same content (CRC and size as
    `cksum` reports; force writes everything)."""
    sums = {} if force else installed_sums(nbt, [e['path'] for e in entries])
    skipped = 0
    for entry in entries:
        name = entry['path'].split('/')[-1]
        if sums.get(entry['path']) == (posix_cksum(entry['data']), len(entry['data'])):
            nbt.run("chmod %s '%s'" % (entry['mode'], entry['path']))
            log('  same  %-46s %8d bytes' % (name, len(entry['data'])))
            skipped += 1
            continue
        log('  write %-46s %8d bytes' % (name, len(entry['data'])))
        nbt.put(entry['data'], entry['path'], entry['mode'])
    return skipped


def install_plugin_folder(nbt, log, root, entries, force):
    """Plugins/NbtAndroidAuto: the loader and the manifest, nothing else. Left alone when it holds exactly these with
    the same content; else both are written into NbtAndroidAutoRT/plugin.new and swapped in with one command (two
    renames), so iDrive finds the old pair, no folder (it loads nothing) or the new pair, never one of each."""
    folder = root + PLUGIN_DIR
    names = sorted(e['path'].split('/')[-1] for e in entries)
    present = listing(nbt, folder)
    sums = {} if force else installed_sums(nbt, [e['path'] for e in entries])
    if sorted(present) == names and all(
            sums.get(e['path']) == (posix_cksum(e['data']), len(e['data'])) for e in entries):
        for name in names:
            log('  same  %-46s' % name)
        return
    staging, old = root + RT_DIR + '/plugin.new', root + RT_DIR + '/plugin.old'
    nbt.run("rm -rf '%s' '%s' && mkdir -p '%s'" % (staging, old, staging))
    for entry in entries:
        name = entry['path'].split('/')[-1]
        log('  write %-46s %8d bytes' % (name, len(entry['data'])))
        nbt.put(entry['data'], staging + '/' + name, entry['mode'])
    # one command: the head unit finishes it even if the connection drops right after
    nbt.run("(test ! -d '%s' || mv '%s' '%s') && mv '%s' '%s' && rm -rf '%s'" % (folder, folder, old, staging, folder, old))
    log('  %s: the loader and the manifest swapped in' % PLUGIN_DIR)


def install(nbt, log, root='', force=False, slot=None):
    nbt.root = root
    manifest = load_manifest()
    if manifest.get('layout') != 'slots':
        raise InstallError(tr('old_payload'))
    log('Package %s, %d files' % (manifest.get('version', '?'), len(manifest['files'])))
    preflight(nbt, log, root)
    nbt.run("chmod 700 '%s'" % (root + RT_DIR))
    running, selected = slot_state(nbt, root)
    # by default the slot not running: the running version stays as the fallback (nothing running from a slot, as
    # before the first install with slots: the slot file's, a)
    target = slot or ('b' if running == 'a' else 'a' if running == 'b' else selected)
    log(tr('slot_target') % (target.upper(), running.upper() if running else tr('slot_none')))
    slot_dir = '%s%s/slot-%s' % (root, RT_DIR, target)
    plugin, rest = [], []
    for entry in manifest['files']:
        entry = dict(entry, path=root + entry['target'].replace('{slot}', '%s/slot-%s' % (RT_DIR, target)))
        (plugin if entry['path'].startswith(root + PLUGIN_DIR + '/') else rest).append(entry)
    # 1. the mark first: from here until the slot is complete, the loader does not start it; "proven" goes, the new
    #    version proves itself again (2 minutes, aa_loader.c)
    nbt.run("mkdir -p '%s' && touch '%s/%s' && rm -f '%s/%s'" % (slot_dir, slot_dir, SLOT_MARK, slot_dir, SLOT_PROVEN))
    for directory in sorted({e['path'].rsplit('/', 1)[0] for e in rest}):
        nbt.run("mkdir -p '%s'" % directory)     # every target directory exists before the first write
    skipped = write_files(nbt, log, rest, force)
    log('  %d of %d files unchanged, not written again' % (skipped, len(rest)))
    # files of an older version that this package does not have (boot.sh would still start a program it finds)
    keep = {e['path'].split('/')[-1] for e in rest if e['path'].startswith(slot_dir + '/')} | {SLOT_MARK, 'version'}
    for name in listing(nbt, slot_dir):
        if name not in keep:
            log('  remove %s (not in this package)' % name)
            nbt.run("rm -rf '%s/%s'" % (slot_dir, name), check=False)
    # the package version alone (user 2026-12-07: the commit says more than the install date); About shows it
    nbt.put(('%s\n' % manifest.get('version', '?')).encode('ascii'), slot_dir + '/version', '644')
    # 2. complete: the mark goes, then the slot file names the slot (the last step of the slot)
    nbt.run("rm -f '%s/%s'" % (slot_dir, SLOT_MARK))
    nbt.put((target + '\n').encode('ascii'), root + SLOT_FILE, '644')
    log(tr('slot_done') % target.upper())
    # 3. the loader and the manifest (unchanged after the first install with slots)
    install_plugin_folder(nbt, log, root, plugin, force)
    # 4. before the slots (until 2026-12-06) the programs, boot.sh and the plugin's files were in the package folder
    #    itself: gone now that the loader is in place (settings and logs stay)
    moved = sorted({e['path'].split('/')[-1] for e in rest if e['path'].startswith(slot_dir + '/')} | {'VERSION'})
    nbt.run("cd '%s' && rm -f %s" % (root + RT_DIR, ' '.join("'%s'" % n for n in moved)), check=False)
    # the running slot: this install and the reboot after it are no crash (as nbt_reset does before its reset)
    if not root:
        nbt.run("rm -f '%s/%s'" % (SLOT_LINK, SLOT_MARK), check=False)
    dpi = root + RT_DIR + '/vid.dpi'
    nbt.run("test -f '%s' || echo 100 > '%s'" % (dpi, dpi))
    nbt.run("rm -f '%s/disabled'" % (root + RT_DIR))
    # the car's gateway address, stored until 2026-12-07 for nbt_reset: it now talks to the head unit's own diagnostic
    # server (src/idrive/reboot/hsfz.h)
    nbt.run("rm -f '%s/gateway'" % (root + RT_DIR), check=False)
    _, out, _ = nbt.run("ls -l '%s' '%s' '%s'" % (root + RT_DIR, slot_dir, root + PLUGIN_DIR), check=False)
    log(out.decode('utf-8', 'replace').rstrip())
    log(tr('done_install'))


def uninstall(nbt, log, root=''):
    nbt.root = root
    preflight_root = root + '/var/opt/hmi/data/rw'
    if nbt.run("test -d '%s'" % preflight_root, check=False)[0] != 0:
        raise InstallError('HMI data directory not found.')
    nbt.run("test -d '%s' && touch '%s/disabled'" % (root + RT_DIR, root + RT_DIR), check=False)
    if not root:
        log('  stopping the Android Auto service')
        nbt.run('slay -f -Q -s TERM native_service', check=False)
        nbt.run('slay -f -Q -s TERM nbt_cluster', check=False)     # hides its cluster graphics on exit
        time.sleep(3)
    if not root:
        nbt.run("rm -f '%s' '%s'" % (SLOT_LINK, SLOT_INFO), check=False)   # the loader's, in RAM
    for directory in (PLUGIN_DIR, RT_DIR):
        nbt.run("rm -r '%s'" % (root + directory), check=False)
        still = nbt.run("test -e '%s'" % (root + directory), check=False)[0] == 0
        log('  %s %s' % ('NOT removed' if still else 'removed', directory))
        if still:
            raise InstallError('Could not remove ' + directory)
    log(tr('done_uninstall'))


def newest_logs(names, kind, count=2):
    """The count newest session logs of a kind among names: <kind>-<session>.log, the session counting up."""
    found = sorted((int(n[len(kind) + 1:-4]), n) for n in names
                   if n.startswith(kind + '-') and n.endswith('.log') and n[len(kind) + 1:-4].isdigit())
    return [n for _, n in found[-count:]]


def pending_version(slot_info, slot_file, boot_log, slot_versions):
    """The version installed since this boot began, which only a reboot starts; None when the one running is the one
    installed. slot_info: the loader's file of this boot (running=, selected=; missing: no loader ran, as with a
    package from before the slots); slot_file: the slot file now; boot_log: boot.sh's log of this boot ("version V
    (slot-x)" at each start of it); slot_versions: the text of each slot's version file, by slot letter.
    (2026-12-13, issue 147 downstream: .31 installed without a reboot, so the saved logs were all of the old package.)"""
    info = dict(line.split('=', 1) for line in slot_info.splitlines() if '=' in line)
    now = 'b' if slot_file.strip().lower().startswith('b') else 'a'
    installed = (slot_versions.get(now) or '').strip().split('\n')[0].strip()
    if not installed:
        return None
    if 'running' not in info or info.get('selected') != now:
        return installed                 # no loader at this boot, or the slot file changed since: an install since
    started = [line.split()[1] for line in boot_log.splitlines() if line.startswith('version ') and len(line.split()) > 1]
    if info.get('running') == now and started and started[-1] != installed:
        return installed                 # the running slot was written again since
    return None                          # (running another slot than the selected one: the loader's fallback)


def save_logs(nbt, log, target_zip, root=''):
    nbt.root = root
    sources = []
    for directory in (root + RT_DIR + '/logs', root + RT_DIR + '/logs.prev', root + RT_DIR + '/snapshots'):
        if nbt.run("test -d '%s'" % directory, check=False)[0] == 0:
            sources += [directory + '/' + name for name in listing(nbt, directory)]
    sources += ['/fs/ram3/nbt-aa-plugin.log', '/fs/ram3/nbt-aa-boot.log', '/fs/ram3/nbt-aa-state', '/fs/ram3/nbt-cluster.log',
                NATIVE_DIR + '/native.log', SLOT_INFO, root + SLOT_FILE, root + RT_DIR + '/slot-a/version',
                root + RT_DIR + '/slot-b/version', root + RT_DIR + '/vid.dpi', '/fs/ram3/nbt-reboot.log']
    # this boot's session logs as they are now, from RAM (2026-12-13): logs/ has only the copy boot.sh makes when the
    # state changes (<kind>-last.log: not the end of a session still running, and of two sessions only the last), and
    # knob-tail.log 200 lines, often only MOST traffic. The two newest of each kind and the end of knob.log. (With
    # persistent logging they are in logs/ and none is in RAM.)
    if not root:
        names = listing(nbt, NATIVE_DIR)
        for kind in ('carplay', 'nbt_decoder', 'capture'):
            sources += [NATIVE_DIR + '/' + name for name in newest_logs(names, kind)]
    count = 0
    texts = {}
    with zipfile.ZipFile(target_zip, 'w', zipfile.ZIP_DEFLATED) as archive:
        for path in sources:
            code, data, _ = nbt.run("cat '%s'" % path, check=False)
            if code == 0:
                archive.writestr(path.lstrip('/'), data)
                texts[path] = data.decode('utf-8', 'replace')
                count += 1
        if not root:
            code, data, _ = nbt.run("tail -4000 '%s/knob.log'" % NATIVE_DIR, check=False)
            if code == 0 and data:
                archive.writestr(NATIVE_DIR.lstrip('/') + '/knob.log', data)
                count += 1
        pending = None if root else pending_version(
            texts.get(SLOT_INFO, ''), texts.get(SLOT_FILE, ''), texts.get('/fs/ram3/nbt-aa-boot.log', ''),
            {s: texts.get(RT_DIR + '/slot-%s/version' % s, '') for s in 'ab'})
        _, data, _ = nbt.run('uname -a; ls -l %s %s/slot-a %s/slot-b %s; pidin 2>&1 | grep -e native_service -e nbt_ '
                             '-e NmeCmdLine' % (root + RT_DIR, root + RT_DIR, root + RT_DIR, root + PLUGIN_DIR),
                             check=False)
        if pending:
            data = ('installed, not running yet: %s\n' % pending).encode() + data
        archive.writestr('overview.txt', data)
        # the system log as it is now, unfiltered: logs/slog-tail.txt keeps only display and audio lines, so the USB
        # (io-usb, vdev-medialaunch) and camera lines (DECODER.md: "missed frame mode on" before "NEW STREAM") were
        # never in a ZIP
        _, data, _ = nbt.run('sloginfo 2>/dev/null | tail -3000', check=False)
        archive.writestr('slog.txt', data)
    log('%d files saved: %s' % (count, target_zip))
    if pending:
        log(tr('logs_pending') % pending)


def _enet_source(nbt_host):
    """Local 169.254.x.x address facing the NBT (None if the route points elsewhere, e.g. a VPN), so direct ENET
    packets leave through the ENET adapter rather than Wi-Fi."""
    try:
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        probe.connect((nbt_host, 9))
        ip = probe.getsockname()[0]
        probe.close()
        if ip.startswith('169.254.'):
            return ip
    except OSError:
        pass
    return None


def _discover_gateway(source, timeout=4.0):
    """HSFZ identification broadcast on UDP 6811 -> gateway IP, or None."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    if source:
        try:
            sock.bind((source, 0))
        except OSError:
            pass
    sock.settimeout(timeout)
    try:
        sock.sendto(struct.pack('>IH', 0, 0x0011), ('169.254.255.255', 6811))
        _, addr = sock.recvfrom(512)
        return addr[0]
    except OSError:
        return None
    finally:
        sock.close()


def _recv_exact(sock, n, deadline):
    data = b''
    while len(data) < n:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ConnectionError('timeout')
        sock.settimeout(remaining)
        try:
            chunk = sock.recv(n - len(data))
        except socket.timeout:
            raise ConnectionError('timeout')
        if not chunk:
            raise ConnectionError('the gateway closed the connection')
        data += chunk
    return data


def reset_from_laptop(host, log, kind=1, timeout=5.0):
    """Fallback reboot when SSH or nbt_reset is unavailable: discover the car's gateway via HSFZ 6811 broadcast and
    send UDS 11 01 (hardReset) for ECU 0x63 to port 6801, matching scripts/nbt_reset.py."""
    source = _enet_source(host)
    log(tr('gateway_searching'))
    gateway = _discover_gateway(source)
    if not gateway:
        raise InstallError(tr('gateway_none'))
    log(tr('gateway_found') % gateway)
    log(tr('reboot_via_gateway') % gateway)
    try:
        sock = socket.create_connection((gateway, 6801), timeout=timeout,
                                        source_address=(source, 0) if source else None)
    except OSError as exc:
        raise InstallError('cannot reach the gateway %s: %s' % (gateway, exc))
    try:
        payload = bytes([0xF4, 0x63, 0x11, kind])
        frame = struct.pack('>IH', len(payload), 0x0001) + payload
        sock.sendall(frame)
        retries = 0
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                hdr = _recv_exact(sock, 6, deadline)
                length, ctrl = struct.unpack('>IH', hdr)
                if length > 4096:
                    raise InstallError('invalid HSFZ frame length (%d)' % length)
                body = _recv_exact(sock, length, deadline)
            except ConnectionError:
                break
            if ctrl == 0x0002:                    # gateway ack of our request
                continue
            if ctrl == 0x0012:                    # alive check -> reply with our tester address
                sock.sendall(struct.pack('>IHB', 1, 0x0013, 0xF4))
                continue
            if ctrl != 0x0001 or len(body) < 2:
                continue
            uds = body[2:]
            if uds[:2] == bytes([0x51, kind]):
                log('the head unit accepted the reset (51 %02X), it is rebooting now' % kind)
                return
            if len(uds) >= 3 and uds[0] == 0x7F and uds[1] == 0x11:
                if uds[2] == 0x78:                # responsePending: wait longer
                    deadline = time.monotonic() + timeout
                    continue
                if uds[2] == 0x21 and retries < 3:  # busyRepeatRequest: retry shortly
                    retries += 1
                    time.sleep(0.25)
                    sock.sendall(frame)
                    deadline = time.monotonic() + timeout
                    continue
                raise InstallError('the head unit refused the reset (7F 11 %02X)' % uds[2])
            raise InstallError('unexpected answer from the gateway: %s' % uds.hex(' '))
        raise InstallError('no answer from the gateway')
    finally:
        sock.close()


def ssh_reset(nbt, log):
    """Reboot through nbt_reset on the head unit (UDS 11 01 to 127.0.0.1:6801, also clears the running slot's
    unproven mark). Returns True on success, False if nbt_reset is not installed yet (exit 127)."""
    log(tr('rebooting'))
    transport = nbt.client.get_transport()
    channel = transport.open_session(timeout=20)
    channel.exec_command("R='%s'; S='%s'; test -x $S/nbt_reset || S=$R/slot-`sed 1q $R/slot 2>/dev/null`; "
                         "test -x $S/nbt_reset || S=$R; test -x $S/nbt_reset || exit 127; "
                         "LD_LIBRARY_PATH=/opt/sys/lib:/lib:/usr/lib $S/nbt_reset"
                         % (RT_DIR, SLOT_LINK))
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if channel.exit_status_ready():
            code = channel.recv_exit_status()
            if code == 127:
                return False
            if code != 0:
                err = channel.recv_stderr(65536) if channel.recv_stderr_ready() else b''
                out = channel.recv(65536) if channel.recv_ready() else b''
                raise InstallError('nbt_reset failed (%d): %s' % (code, (out + err).decode('utf-8', 'replace')))
            break
        if channel.closed or not transport.is_active():
            break
        time.sleep(0.1)
    return True


def reboot(nbt, log, host=DEFAULT_HOST):
    """Reboot the head unit. Preferred: nbt_reset on the head unit over SSH (talks to 127.0.0.1:6801 and clears the
    running slot's unproven mark). Fallback when nbt is None or nbt_reset is not installed yet: direct HSFZ UDS 11 01
    over ENET through the car's gateway."""
    if nbt is not None:
        if ssh_reset(nbt, log):
            log(tr('rebooted'))
            return
        log(tr('reboot_no_bin'))
    reset_from_laptop(host, log)
    log(tr('rebooted'))


# --------------------------------------------------------------------------------------------------------------------
def run_cli(args):
    if args.dry_run and args.cli == 'reboot':
        print('  dry run, no reboot')
        return
    if args.cli == 'reboot' and paramiko is None:
        reboot(None, print, host=args.host)
        return
    if paramiko is None:
        sys.exit(tr('no_paramiko'))
    password = None if args.key else getpass.getpass('%s %s@%s: ' % (tr('password'), args.user, args.host))
    if args.cli == 'reboot' and not password and not args.key:
        reboot(None, print, host=args.host)
        return
    nbt = Nbt(args.host, args.port, args.user, password=password, key_file=args.key, dry_run=args.dry_run)
    try:
        if args.dry_run:
            print('DRY RUN: only commands that read are sent; everything else is printed')
        if args.cli == 'logs':
            save_logs(nbt, print, args.output or 'nbt-aa-logs-%s.zip' % time.strftime('%Y%m%d-%H%M%S'),
                      args.root)
        elif args.cli == 'install':
            install(nbt, print, args.root, force=args.force, slot=args.slot)
        elif args.cli == 'reboot':
            reboot(nbt, print, host=args.host)
        else:
            uninstall(nbt, print, args.root)
    finally:
        nbt.close()


# The window's colours: light controls on the left, the dark "screen" with the state and the log on the right.
UI = {
    'panel': '#EEF1F3', 'field': '#FFFFFF', 'line': '#B9C4CB', 'ink': '#16232B', 'muted': '#51616B',
    'accent': '#0B5C94', 'accent_hover': '#094B79', 'hover': '#DFE5E9', 'off': '#8A979F', 'danger': '#A3271C',
    'screen': '#10232D', 'screen_text': '#C9D6DD', 'screen_strong': '#FFFFFF', 'trough': '#274350',
    'ok': '#7FD6A0', 'warn': '#F2C063', 'bad': '#FF9A8C',
}


def log_tag(line):
    """The colour of a log line: 'bad', 'warn', 'ok', 'strong' or '' (plain)."""
    text = line.strip()
    if text.startswith((tr('error') + ':', 'MISSING', 'NOT removed')):
        return 'bad'
    if text.startswith(('warning', 'Note:', 'Achtung:')):
        return 'warn'
    if text in (tr('done_install'), tr('done_uninstall'), tr('rebooted')):
        return 'ok'
    return 'strong' if text.startswith('---') else ''


def ui_style(root, tk, ttk):
    """The ttk styles; returns (px, fonts): px scales a length to the display, as Tk does itself for fonts only."""
    from tkinter import font as tkfont
    scale = max(1.0, root.winfo_fpixels('1i') / 96.0)

    def px(n):
        return int(round(n * scale))

    base = tkfont.nametofont('TkDefaultFont')
    # macOS counts 72 points to the inch: the same number is smaller there
    size = 13 if sys.platform == 'darwin' else 10
    family = base.actual('family')
    fixed = next((f for f in ('Consolas', 'Menlo', 'DejaVu Sans Mono') if f in tkfont.families(root)),
                 tkfont.nametofont('TkFixedFont').actual('family'))
    base.configure(size=size)
    fonts = {
        'title': tkfont.Font(root, family=family, size=size + 6, weight='bold'),
        'state': tkfont.Font(root, family=family, size=size + 8, weight='bold'),
        'bold': tkfont.Font(root, family=family, size=size, weight='bold'),
        'small': tkfont.Font(root, family=family, size=size - 1),
        'log': tkfont.Font(root, family=fixed, size=size - 1),
    }
    style = ttk.Style(root)
    style.theme_use('clam')     # the one theme that takes colours on Windows, macOS and Linux
    c = UI
    style.configure('.', background=c['panel'], foreground=c['ink'], font=base, focuscolor=c['accent'])
    style.configure('Title.TLabel', font=fonts['title'])
    style.configure('Muted.TLabel', foreground=c['muted'], font=fonts['small'])
    style.configure('TEntry', fieldbackground=c['field'], bordercolor=c['line'], lightcolor=c['field'],
                    darkcolor=c['field'], insertcolor=c['ink'], padding=(px(7), px(6)))
    style.map('TEntry', bordercolor=[('disabled', c['line']), ('focus', c['accent'])],
              lightcolor=[('disabled', c['panel']), ('focus', c['accent'])],
              darkcolor=[('disabled', c['panel']), ('focus', c['accent'])], fieldbackground=[('disabled', c['panel'])],
              foreground=[('disabled', c['off'])])

    def button(name, back, text, border, hover, pad, font=base):
        style.configure(name, background=back, foreground=text, bordercolor=border, lightcolor=back, darkcolor=back,
                        relief='raised', borderwidth=1, padding=pad, font=font, focuscolor=text)
        fills = [('disabled', c['panel']), ('pressed', hover), ('active', hover)]
        style.map(name, background=fills, lightcolor=fills, darkcolor=fills,
                  foreground=[('disabled', c['off'])], relief=[],
                  bordercolor=[('disabled', c['panel'] if border == c['panel'] else c['line'])])

    button('TButton', c['field'], c['ink'], c['line'], c['hover'], (px(12), px(7)))
    button('Primary.TButton', c['accent'], '#FFFFFF', c['accent'], c['accent_hover'], (px(12), px(10)), fonts['bold'])
    button('Danger.TButton', c['panel'], c['danger'], c['panel'], c['hover'], (px(12), px(7)))
    # the slot: three buttons side by side, the chosen one filled
    style.layout('Slot.TRadiobutton', style.layout('Toolbutton'))
    style.configure('Slot.TRadiobutton', background=c['field'], bordercolor=c['line'], lightcolor=c['field'],
                    darkcolor=c['field'], relief='raised', borderwidth=1, anchor='center', padding=(px(10), px(6)))
    fills = [('disabled', 'selected', c['off']), ('disabled', c['panel']), ('selected', c['accent']),
             ('active', c['hover'])]
    style.map('Slot.TRadiobutton', background=fills, lightcolor=fills, darkcolor=fills, relief=[],
              foreground=[('selected', '#FFFFFF'), ('disabled', c['off'])],
              bordercolor=[('focus', c['ink']), ('disabled', c['line']), ('selected', c['accent'])])
    style.configure('Screen.Horizontal.TProgressbar', background='#5BB0E0', troughcolor=c['trough'],
                    bordercolor=c['trough'], lightcolor='#5BB0E0', darkcolor='#5BB0E0', borderwidth=0, thickness=px(6))
    style.layout('Screen.Vertical.TScrollbar', [('Vertical.Scrollbar.trough', {'sticky': 'ns', 'children': [
        ('Vertical.Scrollbar.thumb', {'expand': '1', 'sticky': 'nswe'})]})])
    style.configure('Screen.Vertical.TScrollbar', background='#48636F', troughcolor=c['screen'],
                    bordercolor=c['screen'], lightcolor='#48636F', darkcolor='#48636F', gripcount=0, width=px(10))
    # nothing to scroll: the thumb disappears
    gone = [('disabled', c['screen']), ('active', '#64818E')]
    style.map('Screen.Vertical.TScrollbar', background=gone, lightcolor=gone, darkcolor=gone)
    return px, fonts


def run_gui(args):
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    if sys.platform == 'win32':     # sharp text on scaled displays, instead of a window Windows enlarges
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
    root = tk.Tk()
    root.title(APP_NAME)
    root.configure(background=UI['panel'])
    px, fonts = ui_style(root, tk, ttk)
    root.columnconfigure(1, weight=1)
    root.rowconfigure(0, weight=1)

    # --- left: what to connect to and what to do
    side = ttk.Frame(root, padding=(px(22), px(16)))
    side.grid(row=0, column=0, sticky='ns')
    side.columnconfigure(0, weight=1)
    ttk.Label(side, text='CarPlay / Android Auto', style='Title.TLabel').grid(row=0, column=0, sticky='w')
    package = ttk.Label(side, text=tr('subtitle'), style='Muted.TLabel', wraplength=px(290))
    package.grid(row=1, column=0, sticky='w', pady=(px(2), px(14)))

    fields, inputs = {}, []
    form = ttk.Frame(side)
    form.grid(row=2, column=0, sticky='ew')
    form.columnconfigure(0, weight=1)
    for key, default, show, row, column, chars in [('host', args.host, '', 0, 0, 22), ('port', str(args.port), '', 0, 1, 7),
                                                   ('password', '', '\u2022', 2, 0, 22), ('user', args.user, '', 2, 1, 7)]:
        gap = (0, px(10)) if column == 0 else 0
        ttk.Label(form, text=tr(key)).grid(row=row, column=column, sticky='w', padx=gap)
        fields[key] = tk.StringVar(value=default)
        entry = ttk.Entry(form, textvariable=fields[key], show=show, width=chars, font='TkDefaultFont')
        entry.grid(row=row + 1, column=column, sticky='ew', padx=gap, pady=(px(3), px(10)))
        inputs.append(entry)
        if key == 'password':
            entry.focus_set()

    # the slot to install into (2026-12-06): by default the one not running
    ttk.Label(side, text=tr('slot')).grid(row=3, column=0, sticky='w')
    slots = ttk.Frame(side)
    slots.grid(row=4, column=0, sticky='ew', pady=(px(4), px(5)))
    fields['slot'] = tk.StringVar(value=args.slot or '')
    for column, (value, text) in enumerate([('', tr('slot_auto')), ('a', 'A'), ('b', 'B')]):
        slots.columnconfigure(column, weight=2 if not value else 1)
        choice = ttk.Radiobutton(slots, text=text, value=value, variable=fields['slot'], style='Slot.TRadiobutton')
        choice.grid(row=0, column=column, sticky='ew', padx=(0 if not column else px(4), 0))
        inputs.append(choice)
    ttk.Label(side, text=tr('slot_hint'), style='Muted.TLabel', wraplength=px(290),
              justify='left').grid(row=5, column=0, sticky='w', pady=(0, px(12)))

    # --- right: the state in large type, the log below it
    screen = tk.Frame(root, background=UI['screen'], padx=px(26), pady=px(16))
    screen.grid(row=0, column=1, sticky='nsew')
    screen.columnconfigure(0, weight=1)
    screen.rowconfigure(3, weight=1)
    state = tk.Label(screen, background=UI['screen'], font=fonts['state'], anchor='w', justify='left')
    state.grid(row=0, column=0, columnspan=2, sticky='ew')
    detail = tk.Label(screen, background=UI['screen'], foreground=UI['screen_text'], anchor='nw', justify='left',
                      height=3)
    detail.grid(row=1, column=0, columnspan=2, sticky='ew', pady=(px(6), 0))
    bar = ttk.Progressbar(screen, style='Screen.Horizontal.TProgressbar')
    bar.grid(row=2, column=0, columnspan=2, sticky='ew', pady=(px(10), px(14)))
    bar.grid_remove()
    screen.rowconfigure(2, minsize=px(29))      # the log stays where it is when the bar comes and goes
    output = tk.Text(screen, height=8, width=20, state='disabled', wrap='word', font=fonts['log'], relief='flat',
                     borderwidth=0, highlightthickness=0, background=UI['screen'], foreground=UI['screen_text'],
                     selectbackground=UI['accent'], selectforeground='#FFFFFF', spacing1=px(2))
    output.grid(row=3, column=0, sticky='nsew')
    scroll = ttk.Scrollbar(screen, style='Screen.Vertical.TScrollbar', command=output.yview)
    scroll.grid(row=3, column=1, sticky='ns')
    output.configure(yscrollcommand=scroll.set)
    for tag, colour in (('bad', 'bad'), ('warn', 'warn'), ('ok', 'ok'), ('strong', 'screen_strong')):
        output.tag_configure(tag, foreground=UI[colour])

    def fit(event):
        for label in (state, detail):
            label.configure(wraplength=max(px(200), event.width - 2 * px(26)))

    screen.bind('<Configure>', fit)

    def show(text, more='', colour='screen_strong'):
        state.configure(text=text, foreground=UI[colour])
        detail.configure(text=more)

    messages = queue.Queue()        # from the worker: (kind, text)
    buttons = {}
    total = [0]                     # the package's files, for the progress of an install

    def log(text):
        messages.put(('log', str(text)))

    def write(text):
        output.configure(state='normal')
        for line in text.split('\n'):
            line = re.sub(r' +(\d+ bytes)$', r'  \1', line)     # the size column is for the terminal's width
            output.insert('end', line + '\n', log_tag(line))
        output.see('end')
        output.configure(state='disabled')

    def idle(action, ok, text):
        bar.stop()
        bar.grid_remove()
        for widget in inputs + list(buttons.values()):
            widget.configure(state='normal')
        show(tr('ok_' + action if ok else 'failed_' + action), text, 'ok' if ok else 'bad')
        # after an install the reboot is what is left to do
        after_install = ok and action == 'install'
        buttons['reboot'].configure(style='Primary.TButton' if after_install else 'TButton')
        buttons['install'].configure(style='TButton' if after_install else 'Primary.TButton')

    def pump():
        while not messages.empty():
            kind, text = messages.get()
            if kind == 'log':
                write(text)
                if str(bar.cget('mode')) == 'determinate' and text.startswith(('  write ', '  same ')):
                    bar.step(1)
            else:
                idle(kind, *text)
        root.after(100, pump)

    def start(action, extra=None):
        # the reboot also works without SSH: no paramiko or no password, then over ENET
        if paramiko is None and action != 'reboot':
            messagebox.showerror(tr('error'), tr('no_paramiko'))
            return
        try:
            port = int(fields['port'].get())
        except ValueError:
            messagebox.showerror(tr('error'), tr('bad_port'))
            return
        host, user, password = fields['host'].get().strip(), fields['user'].get().strip(), fields['password'].get()
        slot = fields['slot'].get() or None
        use_ssh = action != 'reboot' or (paramiko is not None and bool(password or args.key))
        for widget in inputs + list(buttons.values()):
            widget.configure(state='disabled')
        show(tr('doing_' + action), tr('keep_on') if action in ('install', 'uninstall') else tr('busy'))
        if action == 'install' and total[0]:
            bar.configure(mode='determinate', maximum=total[0] + 1, value=0)    # + 1: step() wraps at the maximum
        else:
            bar.configure(mode='indeterminate')
            bar.start(15)
        bar.grid()
        log('--- ' + time.strftime('%H:%M:%S') + ' ' + tr('doing_' + action))

        def work():
            nbt, ok, last = None, False, ['']

            def note(text):         # the last line said is what the window shows as the result
                last[0] = str(text)
                log(text)

            try:
                if use_ssh:
                    nbt = Nbt(host, port, user, password=password or None, key_file=args.key, log=note)
                if action == 'logs':
                    save_logs(nbt, note, extra, args.root)
                elif action == 'install':
                    install(nbt, note, args.root, slot=slot)
                elif action == 'reboot':
                    reboot(nbt, note, host=host)
                else:
                    uninstall(nbt, note, args.root)
                ok = True
            except InstallError as exc:
                last[0] = str(exc)
                log('%s: %s' % (tr('error'), exc))
            except Exception as exc:  # unexpected: show it instead of dying silently
                last[0] = '%s: %s' % (type(exc).__name__, exc)
                log('%s: %s' % (tr('error'), last[0]))
            finally:
                if nbt:
                    nbt.close()
                text = last[0].split('\n')[0]
                messages.put((action, (ok, text if len(text) <= 240 else text[:237] + '...')))

        threading.Thread(target=work, daemon=True).start()

    def do_uninstall():
        if messagebox.askyesno(APP_NAME, tr('confirm_uninstall')):
            start('uninstall')

    def do_logs():
        target = filedialog.asksaveasfilename(defaultextension='.zip',
                                              initialfile='nbt-aa-logs-%s.zip' % time.strftime('%Y%m%d-%H%M%S'))
        if target:
            start('logs', target)

    def do_reboot():
        if messagebox.askyesno(APP_NAME, tr('confirm_reboot')):
            start('reboot')

    side.rowconfigure(9, weight=1)      # empty: Uninstall at the bottom, away from the others
    for row, key, command, look, gap in [(6, 'install', lambda: start('install'), 'Primary.TButton', px(8)),
                                         (7, 'reboot', do_reboot, 'TButton', px(8)),
                                         (8, 'logs', do_logs, 'TButton', px(8)),
                                         (10, 'uninstall', do_uninstall, 'Danger.TButton', 0)]:
        buttons[key] = ttk.Button(side, text=tr(key), command=command, style=look)
        buttons[key].grid(row=row, column=0, sticky='new', pady=(0, gap))

    show(tr('ready'), tr('intro'))
    try:
        manifest = json.loads((payload_dir() / 'manifest.json').read_text(encoding='utf-8'))
        total[0] = len(manifest['files'])
        package.configure(text='%s\n%s' % (tr('subtitle'), manifest.get('version', '?')))
        log('Package: %s (%d files)' % (manifest.get('version', '?'), total[0]))
    except Exception as exc:
        log('%s: payload: %s' % (tr('error'), exc))
        show(tr('no_payload'), tr('no_payload_more'), 'bad')
    if paramiko is None:
        log(tr('no_paramiko'))
        show(tr('error'), tr('no_paramiko'), 'bad')
    root.update_idletasks()
    # never lower than the left column needs: its last buttons would be cut off
    least_w, least_h = side.winfo_reqwidth() + px(360), side.winfo_reqheight()
    root.minsize(least_w, least_h)
    root.geometry('%dx%d' % (max(least_w, min(px(940), root.winfo_screenwidth() - px(80))),
                             max(least_h, min(px(600), root.winfo_screenheight() - px(80)))))
    pump()
    root.mainloop()


def main():
    parser = argparse.ArgumentParser(description=APP_NAME)
    parser.add_argument('--cli', choices=['install', 'uninstall', 'logs', 'reboot'], help='run without a window')
    parser.add_argument('--host', default=DEFAULT_HOST)
    parser.add_argument('--port', type=int, default=22)
    parser.add_argument('--user', default='root')
    parser.add_argument('--output', help='logs: target zip file')
    parser.add_argument('--force', action='store_true', help='install: write every file, also the unchanged ones')
    parser.add_argument('--dry-run', action='store_true',
                        help='send only the commands that read; print the ones that would change something')
    parser.add_argument('--slot', type=str.lower, choices=['a', 'b'],
                        help='install: into this slot (default: the one not running; the other keeps its version)')
    # development only: key login and installing below a test directory (e.g. in a QNX build VM)
    parser.add_argument('--key', help=argparse.SUPPRESS)
    parser.add_argument('--root', default='', help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.cli:
        try:
            run_cli(args)
        except InstallError as exc:
            sys.exit('%s: %s' % (tr('error'), exc))
    else:
        run_gui(args)


if __name__ == '__main__':
    main()
