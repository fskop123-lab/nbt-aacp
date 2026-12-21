#!/usr/bin/env python3
"""Help unlock SSH on a stock original NBT, so the installer can reach it (unofficial, for a fork of valinet/nbt-aacp).

A stock NBT answers no SSH login. It has to be opened once. The way this does it, documented on Bimmerfest and used by
deathwalker80/nbt-companion-classic and others, needs no opening of the head unit:

    1 You make the unlock file with HU Tool (Patching -> NBT-SSH -> Generate): a small `UPDxxxxx.bin`.
    2 prepare_stick() copies THAT file onto an empty FAT32 stick, named UPD + 5 digits, and reads it back.
    3 In the car: stick in, Settings -> Software update -> Update software. It ends with an error. That is expected.
    4 Restart the head unit with the stick still in. About two minutes later SSH answers on port 31.
    5 make_permanent() runs the head unit's own `sysetshell` to set SYS_DEBUG=0x01 and store it, so SSH stays open
      (then on port 22) after the stick comes out. This is the same key the serial method sets (docs/SSH-ACCESS-SERIAL.md).

WHAT THIS DOES NOT DO: it does NOT make or contain the `UPDxxxxx.bin` unlock file. That file is made by HU Tool, a
closed third-party program. You bring your own. Step 5 only keeps open an SSH that step 4 already opened; it unlocks
nothing by itself, and it is the head unit's own command on your own car.

This changes the head unit's configuration and can, like everything here, go wrong. You do it at your own risk. After
it, BMW diagnostics (ISTA) logs an "accessed without authorisation" fault; it is harmless and reversible (revert()).

Licence: as installer/nbt_aa_installer.py (LICENSE, NOTICE.md): free, noncommercial.
"""
import os
import re
import shutil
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


# --------------------------------------------------------------------------------------------------------------------
# the USB stick (no car)
def stick_name(digits=None):
    """UPDxxxxx.bin. iDrive wants exactly UPD + 5 digits, or it says 'no USB device with software'."""
    text = re.sub(r'\D', '', digits or '')[-5:] or '12345'
    return 'UPD%05d.bin' % int(text)


def prepare_stick(source_bin, stick_dir, digits=None):
    """Copy the user's own HU Tool unlock file onto the stick, named right, and read it back. Nothing on the stick is
    formatted or deleted. Returns the path written. Raises InstallError on anything off."""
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
    target = Path(stick_dir)
    if not target.is_dir():
        raise InstallError('That is not a folder (is the USB stick plugged in?): %s' % target)
    written = target / stick_name(digits)
    written.write_bytes(data)
    if written.read_bytes() != data:
        raise InstallError('The stick did not keep the file in one piece. Try another stick, FAT32 formatted.')
    return written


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
SET_LINES = 'connect\nlogin Diagnose\ngetk %s\nsetk %s=0x%02x\ngetk %s\nstore\nexit\n'


def _sysetshell(nbt, value, timeout=30):
    """Run sysetshell with the lines to set SYS_DEBUG to value and store it. Returns its whole output. Goes over a raw
    channel, like ssh_reset, so it is not held back by run()'s safety check (which only allows the project's folders)."""
    channel = nbt.client.get_transport().open_session(timeout=20)
    channel.settimeout(timeout)
    channel.exec_command('sysetshell')
    channel.sendall((SET_LINES % (SYS_KEY, SYS_KEY, value, SYS_KEY)).encode('ascii'))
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
    """The last SYS_DEBUG value sysetshell printed (0 or 1), or None if it never did."""
    found = re.findall(r'%s\D+0?x?0*([01])\b' % SYS_KEY, text)
    return int(found[-1]) if found else None


def make_permanent(nbt, log=print):
    """Set and store SYS_DEBUG=1 so SSH stays open after the stick comes out. Returns True when the head unit confirms
    it. Raises InstallError if it could not. Run this only once you are already in over SSH (port 31 after the unlock)."""
    log('Making SSH permanent (SYS_DEBUG=1) ...')
    text = _sysetshell(nbt, 1)
    if _reads_one(text) != 1:
        raise InstallError('The head unit did not confirm SSH is permanent. It is probably still on until you reboot. '
                           'What it said:\n' + text.strip())
    log('Done. SSH stays open; after you take the stick out it answers on port 22.')
    return True


def revert(nbt, log=print):
    """Put SYS_DEBUG back to 0 (SSH locked again at the next full power-off). Returns True when confirmed."""
    log('Setting SSH back to locked (SYS_DEBUG=0) ...')
    text = _sysetshell(nbt, 0)
    if _reads_one(text) != 0:
        raise InstallError('The head unit did not confirm the change. What it said:\n' + text.strip())
    log('Done. Clear the ISTA fault too if you want it gone for good.')
    return True


# --------------------------------------------------------------------------------------------------------------------
STEPS = """Unlock SSH on a stock NBT (once per car). This app does NOT make the unlock file; you bring your own.

  1. Make the unlock file with HU Tool:  Patching > NBT-SSH > Generate  ->  a small UPDxxxxx.bin.
  2. This app copies it onto an empty FAT32 USB stick, named right, and reads it back.
  3. In the car, ignition on: stick in, iDrive > Settings > Software update > Update software.
     It ends with an error. That is normal.
  4. Restart the head unit with the stick still in (this app can do it, or hold the power button ~30 s).
     About two minutes later SSH answers on port 31.
  5. This app then sets SYS_DEBUG and stores it, so SSH stays open. Take the stick out.

Then run the normal installer. After this, BMW diagnostics logs a harmless 'unauthorised access' fault."""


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
