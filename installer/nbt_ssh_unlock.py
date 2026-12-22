#!/usr/bin/env python3
"""Help unlock SSH on a stock original NBT, so the installer can reach it (unofficial, for a fork of valinet/nbt-aacp).

A stock NBT answers no SSH login. It has to be opened once. There are several ways to get that first shell: free over
the OBD/ENET cable but experimental and unofficial (valinet is adding supported OBD unlock upstream); the free serial
port if you open the unit (docs/SSH-ACCESS-SERIAL.md); or paid FeatureInstaller. The way this app supports, documented
on Bimmerfest and used by deathwalker80/nbt-companion-classic and others, is the USB file method - no opening the unit:

    1 You make the unlock file with HU Tool (Patching -> NBT-SSH -> Generate): a small `UPDxxxxx.bin`.
    2 prepare_stick() copies THAT file onto an empty FAT32 stick, named UPD + 5 digits, and reads it back. Eject the
      stick before it is pulled out.
    3 In the car: stick in, Settings -> Software update -> Update software. It ends with an error. That is expected.
    4 Restart the head unit with the stick still in. About two minutes later SSH answers on port 31.
    5 make_permanent() runs the head unit's own `sysetshell` to set SYS_DEBUG=0x01 and store it, so SSH stays open
      (then on port 22) after the stick comes out. This is the same key the serial method sets (docs/SSH-ACCESS-SERIAL.md).
      It counts as done only when a second sysetshell, started after the store, reads the value back.

WHAT THIS DOES NOT DO: it does NOT make or contain the `UPDxxxxx.bin` unlock file. You bring your own - make it free
with HU Tool (a closed third-party program) or bring one you trust. prepare_stick() sanity-checks the file before it
writes it, but it cannot prove a file is the RIGHT one: a wrong or broken .bin is the main brick risk. Step 5 only
keeps open an SSH that step 4 already opened; it unlocks nothing by itself, and it is the head unit's own command on
your own car.

This changes the head unit's configuration and can, like everything here, go wrong. You do it at your own risk. After
it, BMW diagnostics (ISTA) logs an "accessed without authorisation" fault; it is harmless and reversible (revert()).

Licence: as installer/nbt_aa_installer.py (LICENSE, NOTICE.md): free, noncommercial.
"""
import os
import re
import socket
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import nbt_aa_installer as engine  # noqa: E402
from nbt_aa_installer import InstallError  # noqa: E402

UNLOCK_PORT = 31                       # SSH after the USB unlock, before it is made permanent
NORMAL_PORT = 22                       # SSH once SYS_DEBUG is stored and the stick is out
SYS_KEY = 'SYS_DEBUG'
MAX_BIN = 2 * 1024 * 1024              # a real UPDxxxxx.bin is a few hundred KB; anything huge is wrong
MIN_BIN = 1024                         # a real one is hundreds of KB; a handful of bytes is a stub, not an unlock file

# Signatures of common WRONG files people pick by mistake. A real unlock .bin is a tar archive, none of these.
_WRONG_MAGIC = (
    (b'\x89PNG', 'a PNG image'), (b'\xff\xd8\xff', 'a JPEG photo'), (b'GIF8', 'a GIF image'),
    (b'%PDF', 'a PDF'), (b'PK\x03\x04', 'a ZIP archive'), (b'Rar!', 'a RAR archive'),
    (b'7z\xbc\xaf\x27', 'a 7-Zip archive'), (b'MZ', 'a Windows .exe'), (b'\x7fELF', 'a Linux program'),
)


# --------------------------------------------------------------------------------------------------------------------
# the USB stick (no car)
def stick_name(digits=None):
    """UPDxxxxx.bin. iDrive wants exactly UPD + 5 digits, or it says 'no USB device with software'."""
    text = re.sub(r'\D', '', digits or '')[-5:] or '12345'
    return 'UPD%05d.bin' % int(text)


def _is_texty(chunk):
    """True if every byte is printable text or ordinary whitespace (so the file is text, not a binary blob)."""
    allowed = set(range(32, 127)) | {9, 10, 13}
    return bool(chunk) and all(b in allowed for b in chunk)


def _looks_wrong(data):
    """A short reason the bytes are clearly NOT an NBT unlock file, or None. Catches an obviously wrong pick - a photo,
    an archive, a text file - BEFORE it goes near the car. It cannot prove a file IS the right one."""
    for magic, what in _WRONG_MAGIC:
        if data.startswith(magic):
            return 'That file is %s, not an NBT unlock file.' % what
    head = data[:65536]
    if b'\x00' not in head and _is_texty(head):
        return ('That file looks like plain text, not a binary unlock file. If you downloaded "UPDxxxxx.bin.txt", '
                'it may still be text or base64 - use the real binary .bin.')
    return None


def prepare_stick(source_bin, stick_dir, digits=None):
    """Copy the user's own unlock file onto the stick, named right, and read it back. Nothing on the stick is formatted
    or deleted. Sanity-checks the file first (an obviously wrong pick is refused before it ever reaches the car, but
    this cannot prove a file is the RIGHT one). Returns the path written. Raises InstallError on anything off."""
    source = Path(source_bin)
    if not source.is_file():
        raise InstallError('That unlock file does not exist: %s' % source)
    if source.suffix.lower() != '.bin':
        raise InstallError('The unlock file HU Tool makes ends in .bin. This one does not: %s' % source.name)
    data = source.read_bytes()
    if not data:
        raise InstallError('The unlock file is empty.')
    if len(data) > MAX_BIN:
        raise InstallError('That file is far too big to be an NBT unlock file (%d bytes). Stopped.' % len(data))
    if len(data) < MIN_BIN:
        raise InstallError('That file is only %d bytes - far too small to be a real NBT unlock file. Stopped.'
                           % len(data))
    wrong = _looks_wrong(data)
    if wrong:
        raise InstallError(wrong + ' Nothing was written to the stick.')
    target = Path(stick_dir)
    if not target.is_dir():
        raise InstallError('That is not a folder (is the USB stick plugged in?): %s' % target)
    written = target / stick_name(digits)
    part = written.with_suffix('.part')         # the car must never find a half-written UPDxxxxx.bin
    try:
        try:
            with open(part, 'wb') as out:
                out.write(data)
                out.flush()
                os.fsync(out.fileno())          # onto the stick now, not whenever the computer gets to it
            if part.read_bytes() != data:
                raise InstallError('The stick did not keep the file in one piece. Try another stick, FAT32 formatted.')
            os.replace(part, written)
            _sync_folder(target)
        finally:
            if part.exists():
                part.unlink()
    except OSError as exc:
        raise InstallError('The stick could not be written (%s). Is it full, write-protected or pulled out?' % exc)
    return written


def _sync_folder(folder):
    """The new name onto the stick too. Windows has no such call for a folder, and writes to a stick at once."""
    if os.name == 'posix':
        handle = os.open(str(folder), os.O_RDONLY)
        try:
            os.fsync(handle)
        except OSError:
            pass                                # some file systems cannot; ejecting the stick does it then
        finally:
            os.close(handle)

# --------------------------------------------------------------------------------------------------------------------
# 2 Connect
def ssh_port(host, ports=(UNLOCK_PORT, NORMAL_PORT), timeout=1.5):
    """The first of ports where something answers, or None. After the unlock SSH is on 31; once permanent, on 22."""
    for port in ports:
        try:
            socket.create_connection((host, port), timeout=timeout).close()
            return port
        except OSError:
            pass
    return None


# --------------------------------------------------------------------------------------------------------------------
# make it permanent, over an SSH that the USB unlock has already opened
# The head unit's own sysetshell, the same commands as the serial method (docs/SSH-ACCESS-SERIAL.md), fed on stdin.
SET_LINES = 'connect\nlogin Diagnose\ngetk {0}\nsetk {0}=0x{1:02x}\ngetk {0}\nstore\nexit\n'
READ_LINES = 'connect\nlogin Diagnose\ngetk {0}\nexit\n'
_COMPLAINT = re.compile(r'\b(error|fail\w*|denied|refused|invalid|unknown|not (permitted|allowed|found))\b', re.I)


def require_nbt(nbt):
    """InstallError unless this is an original NBT. Only reads."""
    system = nbt.run('uname -s', check=False)[1].decode('ascii', 'replace').strip()
    if system != 'QNX':
        raise InstallError('Something answered, but it is not a BMW head unit (%s).' % (system or 'no name'))
    if nbt.run("test -x '/opt/mm/bin/NmeCmdLine' && test -d '/var/opt/hmi/data/rw'", check=False)[0] != 0:
        raise InstallError('This is a head unit, but not an original NBT (an NBT Evo, for example). It cannot be '
                           'used with this project.')


def _sysetshell(nbt, lines, timeout=30):
    """Run sysetshell with these lines. Returns its whole output. Goes over a raw channel, like ssh_reset, so it is not
    held back by run()'s safety check (which only allows the project's folders)."""
    channel = nbt.client.get_transport().open_session(timeout=20)
    channel.settimeout(timeout)
    channel.exec_command('sysetshell')
    channel.sendall(lines.encode('ascii'))
    channel.shutdown_write()
    out = bytearray()
    deadline = time.monotonic() + timeout
    while True:
        while channel.recv_ready():
            out.extend(channel.recv(65536))
        if channel.exit_status_ready() and not channel.recv_ready():
            break
        if time.monotonic() > deadline:
            channel.close()
            raise InstallError('The head unit did not answer the sysetshell command in time.')
        time.sleep(0.05)
    while channel.recv_ready():
        out.extend(channel.recv(65536))
    channel.close()
    return out.decode('utf-8', 'replace')


def _reads_one(text):
    """The last SYS_DEBUG value sysetshell printed (0 or 1), or None if it never did, or complained instead. Our own
    "setk SYS_DEBUG=0x01" is no answer, should the head unit repeat what it is sent."""
    text = re.sub(r'setk\s+%s\s*=\s*\w+' % SYS_KEY, '', text)
    value = None
    for part in text.split(SYS_KEY)[1:]:
        found = re.match(r'(\D{0,80}?)(?:0x)?0*([01])\b', part)
        if _COMPLAINT.search(found.group(1) if found else part):
            value = None
        elif found:
            value = int(found.group(2))
    return value


def _store(nbt, value):
    """Set SYS_DEBUG and store it. Returns (True when it is stored, what the head unit said). The value read before the
    store proves nothing about it: a second sysetshell has to read it back, and the first must not have complained."""
    said = _sysetshell(nbt, SET_LINES.format(SYS_KEY, value))
    again = _sysetshell(nbt, READ_LINES.format(SYS_KEY))
    good = _reads_one(said) == value and _reads_one(again) == value and not _COMPLAINT.search(said)
    return good, '%s\n(read again:)\n%s' % (said.strip(), again.strip())


def make_permanent(nbt, log=print):
    """Set and store SYS_DEBUG=1 so SSH stays open after the stick comes out. Returns True when the head unit confirms
    it. Raises InstallError if it could not. Run this only once you are already in over SSH (port 31 after the unlock)."""
    require_nbt(nbt)
    log('Making SSH permanent (SYS_DEBUG=1) ...')
    good, said = _store(nbt, 1)
    if not good:
        raise InstallError('The head unit did not confirm that this is stored. Leave the stick in: without it SSH can '
                           'close again. Try once more. What it said:\n' + said)
    log('Done. SSH stays open; after you take the stick out it answers on port 22.')
    return True


def revert(nbt, log=print):
    """Put SYS_DEBUG back to 0 (SSH locked again at the next full power-off). Returns True when confirmed."""
    require_nbt(nbt)
    log('Setting SSH back to locked (SYS_DEBUG=0) ...')
    good, said = _store(nbt, 0)
    if not good:
        raise InstallError('The head unit did not confirm the change. What it said:\n' + said)
    log('Done. Clear the ISTA fault too if you want it gone for good.')
    return True


# --------------------------------------------------------------------------------------------------------------------
STEPS = """Unlock SSH on a stock NBT - once per car. Some cars are already open; this app checks first.
This app does NOT make or contain the unlock file - you bring your own (see step 1).

  1. Get your unlock file: a small UPDxxxxx.bin. Make it free with HU Tool (Patching > NBT-SSH > Generate),
     or bring one you trust. A wrong or broken file is the one thing that can brick the unit - this app
     checks the file is plausible, but cannot prove it is the right one for your car.
  2. This app copies it onto an empty FAT32 USB stick, named right, and checks it before you use it.
     Eject the stick before you pull it out.
  3. In the car, ignition on: stick in, iDrive > Settings > Software update > Update software.
     It ends with an error on screen. That error is EXPECTED - it does not mean it failed.
  4. Restart the head unit (this app does it over the cable). A few minutes later SSH answers on port 31.
     If not, leave the stick in with ignition on, wait 30-40 min undisturbed, then "Find SSH" again.
  5. This app stores SYS_DEBUG=1 so SSH stays open for good (port 22). Take the stick out.

Then run the normal installer. After this, BMW diagnostics logs a harmless 'unauthorised access' note.
Free alternatives, not built in: an OBD/ENET unlock exists but is experimental (better to wait for
valinet's official support); the serial port is free but opens the unit; FeatureInstaller is paid."""


def main(argv=None):
    import argparse
    import getpass
    parser = argparse.ArgumentParser(description='Help unlock SSH on a stock original NBT (you bring the HU Tool file).')
    parser.add_argument('command', choices=['steps', 'stick', 'permanent', 'revert', 'find'])
    parser.add_argument('--bin', help='stick: your own UPDxxxxx.bin from HU Tool')
    parser.add_argument('--to', help='stick: the USB stick folder to write it to')
    parser.add_argument('--vin5', help='stick: 5 digits for the file name (e.g. the last 5 of the VIN)')
    parser.add_argument('--host', default=engine.DEFAULT_HOST)
    parser.add_argument('--port', type=int, help='permanent/revert: 31 right after the unlock, else found by itself')
    args = parser.parse_args(argv)

    if args.command == 'steps':
        print(STEPS)
        return 0
    if args.command == 'stick':
        if not args.bin or not args.to:
            raise SystemExit('stick needs --bin <your UPDxxxxx.bin> and --to <USB stick folder>')
        print('Wrote', prepare_stick(args.bin, args.to, args.vin5))
        print('Eject the stick before you pull it out.')
        return 0
    if args.command == 'find':
        port = ssh_port(args.host)
        print('SSH answers on port %d' % port if port else 'No SSH yet. Is the stick in and the head unit restarted?')
        return 0 if port else 1

    if engine.paramiko is None:
        raise SystemExit(engine.tr('no_paramiko'))
    port = args.port or ssh_port(args.host)
    if not port:
        raise SystemExit('No SSH found. Do steps 1-4 first (run: %s steps).' % parser.prog)
    password = getpass.getpass('Head unit root password: ')
    nbt = engine.Nbt(args.host, port, 'root', password=password, log=lambda text: None)
    try:
        (make_permanent if args.command == 'permanent' else revert)(nbt, print)
    finally:
        nbt.close()
    return 0


if __name__ == '__main__':
    sys.exit(main())
