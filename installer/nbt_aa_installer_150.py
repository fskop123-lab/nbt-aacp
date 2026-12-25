#!/usr/bin/env python3
"""NBT Android Auto installer.

Installs the Android Auto package (service + iDrive's "CarPlay / Android Auto" page, opened by holding BACK) on a
BMW NBT head unit either over SSH or by writing a generated USB SWIP update file (for a slot A/B, optionally with
SRM support). In SSH mode the user enters the head unit's IP address and root password; nothing is stored on the
computer. In USB mode the installer builds the SWIP tar from its bundled payload and writes it to a USB drive or
folder; the SWIP extractor on the head unit writes it to /var.

What it changes on the head unit (and nothing else):
  /var/opt/hmi/data/rw/NbtAndroidAutoRT/        settings, vid.dpi, logs/, snapshots/, the slot file, and the
                                                two slots slot-a/ and slot-b/: each a complete version (the real
                                                plugin, its XML and texts, boot.sh, the programs, the certificates)
  /var/opt/hmi/data/rw/Plugins/NbtAndroidAuto/  the loader libNbtAndroidAuto.so and the manifest: iDrive loads the
                                                loader, which loads the plugin of a slot (src/idrive/aa_loader.c)
Installs and uninstalls are staged under /var/opt/hmi/data/rw/NbtAndroidAutoUpdate/ with a request file
(`install a|b` or `uninstall`), applied on the next start by the shared boot service (src/srm/aa_service.h):
the SRM guard in SRM mode, or the normal loader libNbtAndroidAuto.so in coded mode. The service swaps the whole
chosen slot (the other stays as fallback), swaps Plugins/NbtAndroidAuto, and moves shared files into place.
Uninstall is a request too: the service removes the SRM files, plugin folders and staging before the plugin loads.
The slot's "unproven"/"proven" 2-minute proof then works as before. Every SSH file is written as <name>.tmp, read
back and compared, and renamed; USB updates are written atomically with SHA-256 read-back.

GUI:  python3 nbt_aa_installer.py
CLI:  python3 nbt_aa_installer.py --cli install|uninstall|logs|reboot [--method ssh|usb] [--host 169.254.199.99]
          [--slot a|b] [--srm] [--drive E:|folder] [--format] [--dry-run]
Needs: Python 3.8+ with tkinter (GUI) and paramiko (pip install paramiko) for SSH mode. The release builds bundle both.
"""
import argparse
import ctypes
import getpass
import hashlib
import io
import json
import locale
import os
import posixpath
import queue
import shlex
import shutil
import socket
import struct
import subprocess
import sys
import tarfile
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
SRM_DIR = '/var/opt/sys'
SRM_CFG = SRM_DIR + '/srm.cfg'
SRM_GUARD = SRM_DIR + '/libnbt_aa_guard.so'
SRM_FILES = (SRM_GUARD, SRM_CFG)                # global; the hook lives in each slot (slot-<x>/libnbt_aa_hook.so)
SRM_HOOK_LEGACY = SRM_DIR + '/libnbt_aa_hook.so'  # old global location, removed if still present
SRM_MARK = '/fs/ram3/nbt-aa-srm'                # the guard's marker of this boot, in RAM
SRM_LOG = '/fs/ram3/nbt-aa-srm-hook.log'        # the hook's fallback log, in RAM
UPDATE_DIR = '/var/opt/hmi/data/rw/NbtAndroidAutoUpdate'   # staged package + request for the boot service
USB_BIN = 'UPD12345.BIN'                        # BMW NBT Settings > Software update looks for UPD*.BIN
USB_BIN_LEGACY = ('NBT_AACP.BIN', 'NBT_AACP_SRM.BIN', 'NBT_AACP_UNINSTALL.BIN')
SWIP_PREFIX = 'SWIP_000014AF_002_255_077.xml'
SWIP_IDENT = '423/114'
SWIP_LINK_TARGET = '/var'
SWIP_MTIME = 1735689600  # 2025-01-01 00:00:00 UTC, as UPD12345.BIN
DRIVE_REMOVABLE = 2
FAT32 = 'FAT32'
SIZE_MIN = 1024 * 1024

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
OUR_PROGRAMS = {'native_service', 'nbt_cluster', 'nbt_remote'}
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
    allowed = [RT_DIR, PLUGIN_DIR, UPDATE_DIR, SLOT_LINK, SLOT_INFO] + (
        [root + RT_DIR, root + PLUGIN_DIR, root + UPDATE_DIR] if root else [])
    allowed_files = set()
    for path in SRM_FILES + (SRM_HOOK_LEGACY, SRM_MARK, SRM_LOG):
        for prefix in (('', root) if root else ('',)):
            allowed_files.add(prefix + path)
            allowed_files.add(prefix + path + '.tmp')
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
        if path in allowed_files:
            return None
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
    'done_uninstall': ('Deinstallation vorgemerkt. Nach dem naechsten iDrive-Neustart ist alles weg.',
                       'Uninstall queued. Everything is gone after the next iDrive restart.'),
    'done_uninstall_now': ('Entfernt. Jetzt das iDrive neu starten.', 'Removed. Now restart iDrive.'),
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
    'slot': ('Slot', 'Slot'),
    'slot_auto': ('der nicht laufende (Standard)', 'the one not running (default)'),
    'slot_target': ('Installiere in Slot %s (laeuft gerade: %s)', 'Installing into slot %s (running now: %s)'),
    'slot_none': ('keiner', 'none'),
    'slot_done': ('Slot %s ist komplett und wird ab dem naechsten Start verwendet.',
                  'Slot %s is complete and is used from the next start on.'),
    'slot_staged_auto': ('Paket vorgemerkt (Slot: der nicht laufende); wird beim naechsten Start installiert.',
                         'Update staged (slot not in use); applied on the next start.'),
    'slot_staged': ('Paket fuer Slot %s vorgemerkt; wird beim naechsten Start installiert.',
                    'Update staged for slot %s; applied on the next start.'),
    'logs_pending': ('Achtung: Version %s ist installiert, laeuft aber noch nicht, diese Logs sind von der alten. Erst '
                     'die Head Unit neu starten (Knopf "Head Unit neu starten"), dann die Logs erneut speichern.',
                     'Note: version %s is installed but not running yet, so these logs are of the old one. Reboot the '
                     'head unit first (the "Reboot head unit" button), then save the logs again.'),
    'old_payload': ('Das Paket ist von vor den Slots (2026-12-06): mit make_payload.py neu bauen.',
                    'The package is from before the slots (2026-12-06): rebuild it with make_payload.py.'),
    'srm': ('Mit SRM installieren (ohne REMOTE_HMI-Codierung)', 'Install with SRM (without REMOTE_HMI coding)'),
    'srm_none': ('Keine SRM-Dateien im Paket: Installer/Payload neu bauen.',
                 'No SRM files in this package: rebuild the installer/payload.'),
    'srm_done': ('SRM-Dateien installiert (Slot-Hook, /var/opt/sys/libnbt_aa_guard.so, srm.cfg)',
                 'SRM files installed (slot hook, /var/opt/sys/libnbt_aa_guard.so, srm.cfg)'),
    'srm_removed': ('SRM-Dateien entfernt (falls vorhanden).',
                    'SRM files removed (if present).'),
    'method': ('Methode', 'Method'),
    'method_ssh': ('SSH (Head Unit)', 'SSH (head unit)'),
    'method_usb': ('USB-Stick', 'USB stick'),
    'usb_target': ('USB-Laufwerk oder Ordner', 'USB drive or folder'),
    'browse': ('Durchsuchen ...', 'Browse ...'),
    'refresh': ('Aktualisieren', 'Refresh'),
    'usb_format': ('Laufwerk zuerst als FAT32 formatieren (loescht alles darauf)',
                   'Format the drive as FAT32 first (erases everything on it)'),
    'usb_write': ('USB-Update schreiben', 'Write USB update'),
    'usb_need_target': ('Bitte USB-Laufwerk oder Ordner waehlen.', 'Choose a USB drive or folder.'),
    'usb_need_slot': ('Bitte Slot A oder B waehlen.', 'Choose slot A or B.'),
    'confirm_format': ('Laufwerk %s als FAT32 formatieren? ALLE Daten darauf werden geloescht.',
                       'Format drive %s as FAT32? ALL DATA on it will be erased.'),
    'usb_done': ('Fertig. Stick ins Auto stecken und iDrive: Einstellungen > Software-Update starten, danach die Head Unit neu starten.',
                 'Done. Plug the drive into the car USB port and start iDrive: Settings > Software update, then reboot the head unit.'),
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


# --------------------------------------------------------------------------------------------------------------------
# USB SWIP updates: build the tar from the same payload and write it to a USB drive or folder
def _swip_regular(name, mode, data):
    info = tarfile.TarInfo(name)
    info.type = tarfile.REGTYPE
    info.mode = mode
    info.uid = info.gid = 0
    info.uname = info.gname = 'root'
    info.mtime = SWIP_MTIME
    info.size = len(data)
    return info


def _entry_target(entry):
    return entry['target']


def staged_entries(manifest, slot, srm=False):
    """[(path under UPDATE_DIR, mode string, bytes)] for the boot service (slot/plugin/rt/sys)."""
    if slot not in ('a', 'b', 'auto'):
        raise InstallError('Install needs slot A, B or auto.')
    entries = []
    for entry in manifest['files']:
        target, mode, data = entry['target'], entry['mode'], entry['data']
        if target.startswith('{slot}/'):
            rel = 'slot/' + target[len('{slot}/'):]
        elif target.startswith(PLUGIN_DIR + '/'):
            rel = 'plugin/' + target[len(PLUGIN_DIR) + 1:]
        elif target.startswith(RT_DIR + '/'):
            rel = 'rt/' + target[len(RT_DIR) + 1:]
        elif target in SRM_FILES:
            if not srm:
                continue
            rel = 'sys/' + target.rsplit('/', 1)[1]
        else:
            raise InstallError('payload target not supported by the boot service: ' + target)
        entries.append((rel, mode, data))
    entries.append(('slot/version', '644', ('%s\n' % manifest.get('version', '?')).encode('ascii')))
    return entries


def bootstrap_entries(manifest, srm=False):
    """[(absolute target under /var, mode string, bytes)] written directly so the service can run next boot."""
    if srm:
        found = {e['target']: e for e in manifest['files'] if e['target'] in SRM_FILES}
        if any(target not in found for target in SRM_FILES):
            raise InstallError(tr('srm_none'))
        return [(target, found[target]['mode'], found[target]['data']) for target in SRM_FILES]
    plugin = [e for e in manifest['files'] if e['target'].startswith(PLUGIN_DIR + '/')]
    if not any(e['target'].endswith('/libNbtAndroidAuto.so') for e in plugin) or \
       not any(e['target'].endswith('/NbtAndroidAuto.manifest') for e in plugin):
        raise InstallError('payload is missing the loader or its manifest')
    return [(e['target'], e['mode'], e['data']) for e in plugin]


def build_swip_update(manifest, slot=None, srm=False, action='install'):
    """The SWIP tar: staged files under NbtAndroidAutoUpdate, bootstrap files, request last."""
    root_under_var = UPDATE_DIR[len('/var/'):]
    entries = []
    if action == 'uninstall':
        entries.append((root_under_var + '/request', 0o644, b'uninstall\n'))
    else:
        if slot is None:
            slot = 'auto'
        if slot not in ('a', 'b', 'auto'):
            raise InstallError('Install needs slot A, B or auto.')
        for rel, mode, data in staged_entries(manifest, slot, srm):
            entries.append((root_under_var + '/' + rel, int(mode, 8), data))
        for target, mode, data in bootstrap_entries(manifest, srm):
            if not target.startswith('/var/'):
                raise InstallError('bootstrap target outside /var: ' + target)
            entries.append((target[len('/var/'):], int(mode, 8), data))
        entries.append((root_under_var + '/request', 0o644, ('install %s\n' % slot).encode('ascii')))
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode='w', format=tarfile.GNU_FORMAT) as tar:
        link = tarfile.TarInfo('%s/%s' % (SWIP_PREFIX, SWIP_IDENT))
        link.type = tarfile.SYMTYPE
        link.linkname = SWIP_LINK_TARGET
        link.mode = 0o777
        link.uid = link.gid = 0
        link.uname = link.gname = 'root'
        link.mtime = SWIP_MTIME
        tar.addfile(link)
        tar.addfile(_swip_regular(SWIP_PREFIX, 0o644, b''))
        for name, mode, data in entries:
            tar.addfile(_swip_regular('%s/%s/%s' % (SWIP_PREFIX, SWIP_IDENT, name), mode, data),
                        io.BytesIO(data))
    return out.getvalue()

def _win_kernel32():
    k32 = ctypes.WinDLL('kernel32', use_last_error=True)
    k32.GetLogicalDrives.restype = ctypes.c_uint32
    k32.GetDriveTypeW.argtypes = [ctypes.c_wchar_p]
    k32.GetDriveTypeW.restype = ctypes.c_uint32
    k32.GetVolumeInformationW.argtypes = [
        ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_uint32),
        ctypes.c_wchar_p, ctypes.c_uint32]
    k32.GetVolumeInformationW.restype = ctypes.c_int
    k32.GetDiskFreeSpaceExW.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_ulonglong),
                                        ctypes.POINTER(ctypes.c_ulonglong), ctypes.POINTER(ctypes.c_ulonglong)]
    k32.GetDiskFreeSpaceExW.restype = ctypes.c_int
    return k32


def volume_info(root):
    """(label, filesystem, serial, total, free) for a Windows drive root like 'E:\\'; None on failure/elsewhere."""
    if os.name != 'nt':
        return None
    k32 = _win_kernel32()
    label = ctypes.create_unicode_buffer(261)
    fs = ctypes.create_unicode_buffer(261)
    serial = ctypes.c_uint32(0)
    ok = k32.GetVolumeInformationW(root, label, 261, ctypes.byref(serial), None, None, fs, 261)
    if not ok:
        return None
    total = ctypes.c_ulonglong(0)
    free = ctypes.c_ulonglong(0)
    k32.GetDiskFreeSpaceExW(root, ctypes.byref(free), ctypes.byref(total), None)
    return {'root': root, 'label': label.value, 'fs': fs.value, 'serial': serial.value,
            'total': total.value, 'free': free.value, 'removable': k32.GetDriveTypeW(root) == DRIVE_REMOVABLE}


def list_drives(removable_only=True):
    """[{root, label, fs, serial, total, free, removable}] of Windows drives."""
    if os.name != 'nt':
        return []
    k32 = _win_kernel32()
    mask = k32.GetLogicalDrives()
    out = []
    for i in range(26):
        if not mask & (1 << i):
            continue
        root = '%s:\\' % chr(ord('A') + i)
        dtype = k32.GetDriveTypeW(root)
        if removable_only and dtype != DRIVE_REMOVABLE:
            continue
        info = volume_info(root)
        if info:
            info['removable'] = dtype == DRIVE_REMOVABLE
            out.append(info)
    return out


def _windows_drive_root(root):
    if os.name != 'nt':
        return None
    stripped = str(root).rstrip('\\/')
    if len(stripped) == 2 and stripped[0].isalpha() and stripped[1] == ':':
        return stripped.upper() + '\\'
    return None


def check_drive(root, allow_fixed=False, allow_unformatted=False):
    """Validate a Windows removable drive root or an existing folder; returns (root with separator, info)."""
    root = str(root)
    drive_root = _windows_drive_root(root)
    if drive_root:
        k32 = _win_kernel32()
        mask = k32.GetLogicalDrives()
        bit = 1 << (ord(drive_root[0].upper()) - ord('A'))
        if not (mask & bit):
            raise InstallError('drive %s is not available' % drive_root)
        dtype = k32.GetDriveTypeW(drive_root)
        if dtype != DRIVE_REMOVABLE and not allow_fixed:
            raise InstallError('%s is not a removable drive (type %d); refusing to touch a fixed disk'
                               % (drive_root, dtype))
        info = volume_info(drive_root)
        if not info:
            if allow_unformatted:
                return drive_root, {'root': drive_root, 'label': '', 'fs': 'RAW', 'serial': 0,
                                    'total': 0, 'free': 0, 'removable': dtype == DRIVE_REMOVABLE}
            raise InstallError('cannot read the volume information of %s' % drive_root)
        return drive_root, info
    if os.name == 'nt' and len(root.rstrip('\\/')) == 2 and root[1] == ':':
        raise InstallError('%s is not an available drive' % root)
    path = Path(root)
    if not path.is_dir():
        raise InstallError('folder %s does not exist' % path)
    return str(path) + os.sep, {'root': str(path), 'label': '', 'fs': '?', 'serial': 0,
                                'total': 0, 'free': shutil.disk_usage(path).free, 'removable': True}


def format_fat32(root, log=print):
    """Format a Windows drive root as FAT32 (PowerShell Format-Volume first, format.com fallback)."""
    if os.name != 'nt':
        raise InstallError('FAT32 formatting is only implemented on Windows; format the stick yourself')
    drive_root = _windows_drive_root(root)
    if not drive_root:
        raise InstallError('Formatting needs a drive root like E:, not a folder.')
    letter = drive_root[0].upper()
    if letter == 'C':
        raise InstallError('refusing to format C:')
    info0 = volume_info(drive_root)
    if info0 and info0.get('total', 0) > 32 * 1024 ** 3:
        raise InstallError('%s is larger than 32 GB; Windows built-in tools only format FAT32 up to 32 GB '
                           '(use a smaller stick or a third-party FAT32 formatter)' % drive_root)
    log('formatting %s as FAT32 (all data on it will be erased)...' % drive_root)
    errors = []
    formatted = False
    ps = ("$ErrorActionPreference='Stop'; "
          "Format-Volume -DriveLetter '%s' -FileSystem FAT32 -NewFileSystemLabel 'NBT_AA' "
          "-Confirm:$false -Force | Out-Null" % letter)
    try:
        r = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', ps],
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=300)
        if r.returncode == 0:
            formatted = True
        else:
            errors.append('Format-Volume: ' + r.stdout.decode('utf-8', 'replace').strip()[:300])
    except (OSError, subprocess.SubprocessError) as exc:
        errors.append('powershell: %s' % exc)
    if not formatted:
        try:
            r = subprocess.run(['format.com', letter + ':', '/FS:FAT32', '/Q', '/Y', '/V:NBT_AA'],
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=300)
            if r.returncode == 0:
                formatted = True
            else:
                errors.append('format.com: ' + r.stdout.decode('utf-8', 'replace').strip()[:300])
        except (OSError, subprocess.SubprocessError) as exc:
            errors.append('format.com: %s' % exc)
    if not formatted:
        raise InstallError('could not format %s as FAT32 (run as administrator?): %s'
                           % (drive_root, '; '.join(errors) or 'format command failed'))
    info = None
    for _ in range(20):
        info = volume_info(drive_root)
        if info and info['fs'].upper() == FAT32:
            break
        time.sleep(0.5)
    if not info or info['fs'].upper() != FAT32:
        raise InstallError('could not verify FAT32 on %s after formatting (filesystem is %s)'
                           % (drive_root, (info or {}).get('fs')))
    log('formatted %s as FAT32 (label %s)' % (drive_root, info.get('label', '')))
    return info


def write_usb_update(target, manifest, slot=None, srm=False, action='install', log=print,
                     format_first=False, allow_fixed=False):
    """Build the selected SWIP update and write it atomically as UPD12345.BIN to a folder or formatted USB drive."""
    name = USB_BIN
    if action == 'uninstall':
        data = build_swip_update(manifest, action='uninstall')
    else:
        if slot is None:
            slot = 'auto'
        data = build_swip_update(manifest, slot, srm)
    root, info = check_drive(target, allow_fixed=allow_fixed, allow_unformatted=format_first)
    if format_first:
        info = format_fat32(root, log)
    elif info['fs'].upper() != FAT32:
        log('warning: %s is %s, not FAT32; the head unit may not read the update file' % (root, info['fs']))
    digest = hashlib.sha256(data).hexdigest()
    if action == 'uninstall':
        detail = 'uninstall'
    elif slot == 'auto':
        detail = 'slot auto (not in use), %s' % ('with SRM' if srm else 'without SRM')
    else:
        detail = 'slot %s, %s' % (slot.upper(), 'with SRM' if srm else 'without SRM')
    log('update file: %s (%d bytes, SHA-256 %s, version %s, %s)'
        % (name, len(data), digest[:16], manifest.get('version', '?'), detail))
    destination = Path(root) / name
    tmp = Path(root) / (name + '.tmp')
    with open(tmp, 'wb') as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, destination)
    back = hashlib.sha256(destination.read_bytes()).hexdigest()
    if back != digest:
        raise InstallError('read-back of %s does not match what was written' % destination)
    log('verified %s (SHA-256 %s)' % (destination, back[:16]))
    for old_name in USB_BIN_LEGACY:
        old = Path(root) / old_name
        if old.is_file():
            log('removing other update file %s' % old)
            old.unlink()
    log(tr('usb_done'))
    return destination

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


def install_srm(nbt, log, root, entries, force):
    """Bootstrap the global SRM files (guard and srm.cfg) before the guard can run the service next boot."""
    if not entries:
        raise InstallError(tr('srm_none'))
    log('SRM support:')
    write_files(nbt, log, entries, force)
    nbt.run("rm -f '%s'" % (root + SRM_HOOK_LEGACY), check=False)
    log(tr('srm_done'))


def queue_request(nbt, log, root, text):
    base = root + UPDATE_DIR
    nbt.run("mkdir -p '%s'" % base)
    nbt.put(text.encode('ascii'), base + '/request', '644')


def install(nbt, log, root='', force=False, slot=None, srm=False):
    nbt.root = root
    manifest = load_manifest()
    if manifest.get('layout') != 'slots':
        raise InstallError(tr('old_payload'))
    if srm and not any(e['target'] in SRM_FILES for e in manifest['files']):
        raise InstallError(tr('srm_none'))
    log('Package %s, %d files' % (manifest.get('version', '?'), len(manifest['files'])))
    preflight(nbt, log, root)
    if srm and nbt.run("test -d '%s'" % (root + SRM_DIR), check=False)[0] != 0:
        raise InstallError('SRM directory %s not found on the head unit.' % (root + SRM_DIR))
    nbt.run("chmod 700 '%s'" % (root + RT_DIR))
    request_slot = 'auto' if slot in (None, '', 'auto') else slot
    if request_slot not in ('a', 'b', 'auto'):
        raise InstallError('Install needs slot A, B or auto.')
    log('Slot: ' + (tr('slot_auto') if request_slot == 'auto' else request_slot.upper()))
    # stage the complete package under UPDATE_DIR; the guard (SRM) or loader (normal) applies it before the
    # next start's plugin load. The request is written last; 'auto' is resolved there.
    base = root + UPDATE_DIR
    nbt.run("rm -r '%s'" % base, check=False)
    nbt.run("mkdir -p '%s'" % base)
    staged = staged_entries(manifest, request_slot, srm)
    for directory in sorted({posixpath.dirname(posixpath.join(base, rel)) for rel, _, _ in staged}):
        nbt.run("mkdir -p '%s'" % directory)
    entries = [{'path': base + '/' + rel, 'mode': mode, 'data': data} for rel, mode, data in staged]
    write_files(nbt, log, entries, True)
    # bootstrap the files that have to exist before the service can run at the next boot
    bootstrap = bootstrap_entries(manifest, srm)
    boot_entries = [dict({'path': root + target_path, 'mode': mode, 'data': data})
                    for target_path, mode, data in bootstrap]
    if srm:
        install_srm(nbt, log, root, boot_entries, force)
    else:
        install_plugin_folder(nbt, log, root, boot_entries, force)
    nbt.put(('install %s\n' % request_slot).encode('ascii'), base + '/request', '644')
    log(tr('slot_staged_auto') if request_slot == 'auto' else tr('slot_staged') % request_slot.upper())
    log(tr('done_install'))


def reads_requests(nbt, root=''):
    """The package on the head unit applies a queued request at its next start: the SRM guard is there, or the loader
    is one with the boot service (it names UPDATE_DIR; the loaders before it do not). The loader is read and looked
    through here: the head unit's own tools are not the same everywhere (the emulator's image has no grep)."""
    if nbt.run("test -f '%s'" % (root + SRM_GUARD), check=False)[0] == 0:
        return True
    code, data, _ = nbt.run("cat '%s/libNbtAndroidAuto.so'" % (root + PLUGIN_DIR), check=False)
    return code == 0 and posixpath.basename(UPDATE_DIR).encode('ascii') in data


def uninstall(nbt, log, root=''):
    nbt.root = root
    preflight_root = root + '/var/opt/hmi/data/rw'
    if nbt.run("test -d '%s'" % preflight_root, check=False)[0] != 0:
        raise InstallError('HMI data directory not found.')
    if not root:
        log('  stopping the Android Auto service')
        nbt.run('slay -f -Q -s TERM native_service', check=False)
        nbt.run('slay -f -Q -s TERM nbt_cluster', check=False)
        nbt.run('slay -f -Q -s TERM nbt_remote', check=False)
        time.sleep(3)
    if reads_requests(nbt, root):
        queue_request(nbt, log, root, 'uninstall\n')
        log(tr('done_uninstall'))
        return
    # a package from before the boot service (3e429a15, 2026-12): its loader reads no request (discussion 249: "it
    # says queued, you restart and nothing happens"). Removed here, as the installer of that time did.
    log('  a package from before the boot service: removed now')
    nbt.run("test -d '%s' && touch '%s/disabled'" % (root + RT_DIR, root + RT_DIR), check=False)
    if not root:
        nbt.run("rm -f '%s' '%s'" % (SLOT_LINK, SLOT_INFO), check=False)   # the loader's, in RAM
    for directory in (PLUGIN_DIR, RT_DIR, UPDATE_DIR):
        nbt.run("rm -r '%s'" % (root + directory), check=False)
        still = nbt.run("test -e '%s'" % (root + directory), check=False)[0] == 0
        log('  %s %s' % ('NOT removed' if still else 'removed', directory))
        if still:
            raise InstallError('Could not remove ' + directory)
    log(tr('done_uninstall_now'))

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
                NATIVE_DIR + '/native.log', NATIVE_DIR + '/wifi.log', NATIVE_DIR + '/wifi.log.1', NATIVE_DIR + '/iapgate.log', NATIVE_DIR + '/btlink.log', '/fs/ram3/nbt-keygen.log', SLOT_INFO, SRM_MARK, SRM_LOG, root + SRM_CFG, root + SLOT_FILE, root + RT_DIR + '/slot-a/version',
                root + RT_DIR + '/slot-b/version', root + UPDATE_DIR + '/request', root + UPDATE_DIR + '/slot/version', root + RT_DIR + '/vid.dpi', '/fs/ram3/nbt-reboot.log']
    # this boot's session logs as they are now, from RAM (2026-12-13): logs/ has only the copy boot.sh makes when the
    # state changes (<kind>-last.log: not the end of a session still running, and of two sessions only the last), and
    # knob-tail.log 200 lines, often only MOST traffic. Every session's (until 2026-12-24 the two newest: the one
    # that dropped was gone; about 1 MB an hour) and the end of knob.log. (With persistent logging they are in logs/ and
    # none is in RAM.)
    if not root:
        sources += [NATIVE_DIR + '/' + name for name in listing(nbt, NATIVE_DIR)
                    if name.startswith(('carplay-', 'nbt_decoder-', 'capture-')) and name.endswith('.log')]
    # after a restart (car 2026-12-15: "no signal", then a restart, none of it in the zip), what stays on flash: the
    # watchdog's report (wd_err_*: CPU use and every thread) in /var/dump, whose cores overview.txt only lists, and the
    # first and last snapshot of gpu-watch.sh's newest freeze folder (the graphics hang)
    for folder in ('/var/dump', '/var/dump/save'):
        sources += [folder + '/' + name for name in listing(nbt, folder) if name.endswith('.log')]
    freezes = sorted(n for n in listing(nbt, root + RT_DIR) if n.startswith('freeze-'))
    if freezes:
        folder = root + RT_DIR + '/' + freezes[-1]
        snaps = sorted(listing(nbt, folder))
        for snap in sorted({snaps[0], snaps[-1]}) if snaps else []:
            sources += [folder + '/' + snap + '/' + name for name in listing(nbt, folder + '/' + snap)]
    count = 0
    texts = {}
    # under another name until it is complete (2026-12-17: two ZIPs were copied off while the last entries, knob.log
    # and slog.txt, were still being read from the car: no directory, "not a zipfile")
    with zipfile.ZipFile(target_zip + '.part', 'w', zipfile.ZIP_DEFLATED) as archive:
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
        if not root and not pending and texts.get(UPDATE_DIR + '/request', '').startswith('install '):
            staged_ver = texts.get(UPDATE_DIR + '/slot/version', '').strip().split('\n')[0].strip()
            if staged_ver:
                pending = staged_ver
        _, data, _ = nbt.run('uname -a; ls -l %s %s/slot-a %s/slot-b %s /var/dump /var/dump/save; pidin 2>&1 | '
                             'grep -e native_service -e nbt_ -e NmeCmdLine'
                             % (root + RT_DIR, root + RT_DIR, root + RT_DIR, root + PLUGIN_DIR),
                             check=False)
        if pending:
            data = ('installed, not running yet: %s\n' % pending).encode() + data
        archive.writestr('overview.txt', data)
        # the system log as it is now, unfiltered: logs/slog-tail.txt keeps only display and audio lines, so the USB
        # (io-usb, vdev-medialaunch) and camera lines (DECODER.md: "missed frame mode on" before "NEW STREAM") were
        # never in a ZIP
        _, data, _ = nbt.run('sloginfo 2>/dev/null | tail -3000', check=False)
        archive.writestr('slog.txt', data)
    os.replace(target_zip + '.part', target_zip)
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
    if args.method == 'usb':
        if args.cli not in ('install', 'uninstall'):
            raise InstallError('--method usb is only for --cli install or --cli uninstall')
        if not args.drive:
            raise InstallError('USB method needs --drive <drive root or folder>')
        manifest = load_manifest()
        action = args.cli
        usb_slot = args.slot or 'auto'
        if action == 'install' and usb_slot not in ('a', 'b', 'auto'):
            raise InstallError('USB install needs --slot a, --slot b or --slot auto')
        if args.dry_run:
            if action == 'uninstall':
                data = build_swip_update(manifest, action='uninstall')
                label = 'uninstall'
            else:
                data = build_swip_update(manifest, usb_slot, srm=args.srm)
                label = 'slot %s, %s' % (usb_slot.upper(), 'with SRM' if args.srm else 'without SRM')
            print('DRY RUN: would write %s (%d bytes, SHA-256 %s, %s) to %s' % (
                USB_BIN,
                len(data), hashlib.sha256(data).hexdigest()[:16], label, args.drive))
            return
        write_usb_update(args.drive, manifest, usb_slot, srm=args.srm, action=action,
                         format_first=args.format)
        return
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
            install(nbt, print, args.root, force=args.force, slot=args.slot, srm=args.srm)
        elif args.cli == 'reboot':
            reboot(nbt, print, host=args.host)
        else:
            uninstall(nbt, print, args.root)
    finally:
        nbt.close()

def run_gui(args):
    import tkinter as tk
    from tkinter import filedialog, messagebox, scrolledtext, ttk

    root = tk.Tk()
    root.title(APP_NAME)
    root.minsize(660, 500)
    frame = ttk.Frame(root, padding=12)
    frame.pack(fill='both', expand=True)
    ttk.Label(frame, text=tr('intro'), wraplength=600).grid(row=0, column=0, columnspan=4, sticky='w', pady=(0, 10))
    fields = {}
    method_ssh, method_usb = tr('method_ssh'), tr('method_usb')
    fields['method'] = tk.StringVar(value=method_usb if args.method == 'usb' else method_ssh)
    ttk.Label(frame, text=tr('method')).grid(row=1, column=0, sticky='w', pady=2)
    method_combo = ttk.Combobox(frame, textvariable=fields['method'], values=[method_ssh, method_usb],
                                state='readonly', width=32)
    method_combo.grid(row=1, column=1, sticky='w', pady=2)
    ssh_entries = []
    for row, (key, default, show) in enumerate([('host', args.host, ''), ('port', str(args.port), ''),
                                                 ('user', args.user, ''), ('password', '', '*')], start=2):
        ttk.Label(frame, text=tr(key)).grid(row=row, column=0, sticky='w', pady=2)
        var = tk.StringVar(value=default)
        entry = ttk.Entry(frame, textvariable=var, show=show, width=34)
        entry.grid(row=row, column=1, sticky='w', pady=2)
        fields[key] = var
        ssh_entries.append(entry)
    # slot: both SSH and USB default to the one not in use ('auto'), or explicit A / B
    ttk.Label(frame, text=tr('slot')).grid(row=6, column=0, sticky='w', pady=2)
    default_slot = {'a': 'A', 'b': 'B'}.get(args.slot or '', tr('slot_auto'))
    fields['slot'] = tk.StringVar(value=default_slot)
    slot_combo = ttk.Combobox(frame, textvariable=fields['slot'], values=[tr('slot_auto'), 'A', 'B'],
                              state='readonly', width=32)
    slot_combo.grid(row=6, column=1, sticky='w', pady=2)
    ttk.Label(frame, text=tr('usb_target')).grid(row=7, column=0, sticky='w', pady=2)
    fields['usb_target'] = tk.StringVar()
    usb_combo = ttk.Combobox(frame, textvariable=fields['usb_target'], values=[], state='normal', width=27)
    usb_combo.grid(row=7, column=1, sticky='w', pady=2)
    browse_btn = ttk.Button(frame, text=tr('browse'), command=lambda: browse_usb())
    browse_btn.grid(row=7, column=2, sticky='w', padx=(4, 0), pady=2)
    refresh_btn = ttk.Button(frame, text=tr('refresh'), command=lambda: refresh_usb_drives())
    refresh_btn.grid(row=7, column=3, sticky='w', padx=(4, 0), pady=2)
    fields['format'] = tk.BooleanVar(value=bool(getattr(args, 'format', False)))
    chk_format = ttk.Checkbutton(frame, text=tr('usb_format'), variable=fields['format'])
    chk_format.grid(row=8, column=0, columnspan=4, sticky='w', pady=2)
    fields['srm'] = tk.BooleanVar(value=bool(args.srm))
    srm_check = ttk.Checkbutton(frame, text=tr('srm'), variable=fields['srm'])
    srm_check.grid(row=9, column=0, columnspan=4, sticky='w', pady=2)
    buttons = ttk.Frame(frame)
    buttons.grid(row=10, column=0, columnspan=4, sticky='w', pady=10)
    output = scrolledtext.ScrolledText(frame, height=16, state='disabled', font=('Courier', 9))
    output.grid(row=11, column=0, columnspan=4, sticky='nsew')
    frame.rowconfigure(11, weight=1)
    frame.columnconfigure(3, weight=1)
    messages = queue.Queue()
    working = False

    def log(text):
        messages.put(str(text))

    def current_method():
        return 'usb' if fields['method'].get() == method_usb else 'ssh'

    def refresh_usb_drives():
        roots = [d['root'] for d in list_drives(removable_only=True)
                 if not d.get('total') or d['total'] >= SIZE_MIN]
        usb_combo.configure(values=roots)
        if roots and not fields['usb_target'].get().strip():
            fields['usb_target'].set(roots[0])

    def browse_usb():
        initial = fields['usb_target'].get().strip()
        start_dir = initial if initial and os.path.isdir(initial) else (os.path.expanduser('~') or '/')
        chosen = filedialog.askdirectory(initialdir=start_dir)
        if chosen:
            fields['usb_target'].set(chosen)

    def apply_method():
        nonlocal working
        usb = current_method() == 'usb'
        choices = [tr('slot_auto'), 'A', 'B']
        if fields['slot'].get() not in choices:
            fields['slot'].set(choices[0])
        slot_combo.configure(values=choices)
        for widget in ssh_entries:
            widget.configure(state='disabled' if usb or working else 'normal')
        for widget, normal in ((method_combo, 'readonly'), (slot_combo, 'readonly'), (srm_check, 'normal')):
            widget.configure(state='disabled' if working else normal)
        for widget in (usb_combo, browse_btn, refresh_btn, chk_format):
            widget.configure(state='disabled' if working or not usb else 'normal')
        btn_install.configure(text=tr('usb_write') if usb else tr('install'))
        btn_install.configure(state='disabled' if working else 'normal')
        btn_uninstall.configure(state='disabled' if working else 'normal')
        for button in (btn_logs, btn_reboot):
            button.configure(state='disabled' if working or usb else 'normal')

    def pump():
        nonlocal working
        while not messages.empty():
            item = messages.get()
            if item == '\0done':
                working = False
                apply_method()
                continue
            output.configure(state='normal')
            output.insert('end', item + '\n')
            output.see('end')
            output.configure(state='disabled')
        root.after(100, pump)

    def start(action, extra=None):
        nonlocal working
        method = current_method()
        if action in ('install', 'uninstall') and method == 'usb':
            slot = None
            srm = bool(fields['srm'].get())
            if action == 'install':
                slot = {'A': 'a', 'B': 'b'}.get(fields['slot'].get(), 'auto')
            target = fields['usb_target'].get().strip()
            if not target:
                messagebox.showerror(tr('error'), tr('usb_need_target'))
                return
            do_format = bool(fields['format'].get())
            if do_format and not messagebox.askyesno(APP_NAME, tr('confirm_format') % target,
                                                     icon='warning', default='no'):
                return
            working = True
            apply_method()
            log('--- ' + time.strftime('%H:%M:%S') + ' ' + tr('busy'))

            def work_usb():
                try:
                    manifest = load_manifest()
                    write_usb_update(target, manifest, slot, srm=srm, action=action, log=log,
                                     format_first=do_format)
                except InstallError as exc:
                    log('%s: %s' % (tr('error'), exc))
                except Exception as exc:
                    log('%s: %s: %s' % (tr('error'), type(exc).__name__, exc))
                finally:
                    messages.put('\0done')

            threading.Thread(target=work_usb, daemon=True).start()
            return
        if method != 'ssh':
            return
        if paramiko is None:
            messagebox.showerror(tr('error'), tr('no_paramiko'))
            return
        try:
            port = int(fields['port'].get())
        except ValueError:
            messagebox.showerror(tr('error'), 'Port?')
            return
        host, user, password = fields['host'].get().strip(), fields['user'].get().strip(), fields['password'].get()
        slot = {'A': 'a', 'B': 'b'}.get(fields['slot'].get())
        srm = bool(fields['srm'].get())
        working = True
        apply_method()
        log('--- ' + time.strftime('%H:%M:%S') + ' ' + tr('busy'))

        def work():
            nbt = None
            try:
                nbt = Nbt(host, port, user, password=password or None, key_file=args.key, log=log)
                if action == 'logs':
                    save_logs(nbt, log, extra, args.root)
                elif action == 'install':
                    install(nbt, log, args.root, slot=slot, srm=srm)
                else:
                    uninstall(nbt, log, args.root)
            except InstallError as exc:
                log('%s: %s' % (tr('error'), exc))
            except Exception as exc:  # unexpected: show it instead of dying silently
                log('%s: %s: %s' % (tr('error'), type(exc).__name__, exc))
            finally:
                if nbt:
                    nbt.close()
                messages.put('\0done')

        threading.Thread(target=work, daemon=True).start()

    def do_uninstall():
        if messagebox.askyesno(APP_NAME, tr('confirm_uninstall')):
            start('uninstall')

    def do_logs():
        if current_method() != 'ssh':
            return
        target = filedialog.asksaveasfilename(defaultextension='.zip',
                                              initialfile='nbt-aa-logs-%s.zip' % time.strftime('%Y%m%d-%H%M%S'))
        if target:
            start('logs', target)

    def do_reboot():
        nonlocal working
        if current_method() != 'ssh':
            return
        if not messagebox.askyesno(APP_NAME, tr('confirm_reboot')):
            return
        try:
            port = int(fields['port'].get())
        except ValueError:
            messagebox.showerror(tr('error'), 'Port?')
            return
        host, user, password = fields['host'].get().strip(), fields['user'].get().strip(), fields['password'].get()
        use_ssh = paramiko is not None and bool(password or args.key)
        working = True
        apply_method()
        log('--- ' + time.strftime('%H:%M:%S') + ' ' + tr('busy'))

        def work():
            nbt = None
            try:
                if use_ssh:
                    nbt = Nbt(host, port, user, password=password or None, key_file=args.key, log=log)
                reboot(nbt, log, host=host)
            except InstallError as exc:
                log('%s: %s' % (tr('error'), exc))
            except Exception as exc:
                log('%s: %s: %s' % (tr('error'), type(exc).__name__, exc))
            finally:
                if nbt:
                    nbt.close()
                messages.put('\0done')

        threading.Thread(target=work, daemon=True).start()

    btn_install = ttk.Button(buttons, text=tr('install'), command=lambda: start('install'))
    btn_uninstall = ttk.Button(buttons, text=tr('uninstall'), command=do_uninstall)
    btn_logs = ttk.Button(buttons, text=tr('logs'), command=do_logs)
    btn_reboot = ttk.Button(buttons, text=tr('reboot'), command=do_reboot)
    for column, button in enumerate((btn_install, btn_uninstall, btn_logs, btn_reboot)):
        button.grid(row=0, column=column, padx=(0, 8))
    def on_method():
        apply_method()
        if current_method() == 'usb':
            refresh_usb_drives()

    method_combo.bind('<<ComboboxSelected>>', lambda event: on_method())
    apply_method()
    refresh_usb_drives()
    try:
        manifest = json.loads((payload_dir() / 'manifest.json').read_text(encoding='utf-8'))
        log('Package: %s (%d files)' % (manifest.get('version', '?'), len(manifest['files'])))
    except Exception as exc:
        log('%s: payload: %s' % (tr('error'), exc))
    if paramiko is None:
        log(tr('no_paramiko'))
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
    parser.add_argument('--method', choices=['ssh', 'usb'], default='ssh',
                        help='install method: ssh (head unit, default) or usb (write a SWIP update to --drive)')
    parser.add_argument('--slot', type=str.lower, choices=['a', 'b', 'auto'],
                        help='install: slot A, B or auto (the one not in use/default)')
    parser.add_argument('--srm', action='store_true',
                        help='install: also write the SRM support (/var/opt/sys/libnbt_aa_guard.so, srm.cfg; hook is in the slot)')
    parser.add_argument('--drive',
                        help='USB method: target drive root (E:) or folder to receive the generated update file')
    parser.add_argument('--format', action='store_true',
                        help='USB method: format the target drive as FAT32 first (erases it)')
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
