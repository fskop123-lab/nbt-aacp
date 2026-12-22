"""Tests for nbt_ssh_unlock, without a car: python installer/test_nbt_ssh_unlock.py   (needs paramiko and a sh)

The fake car gains a pretend `sysetshell`: it keeps a SYS_DEBUG value, answers getk, takes setk, and keeps it on store,
so make_permanent and revert can be checked end to end. prepare_stick is checked on a temp folder standing in for the
stick. The real UPDxxxxx.bin is never made here: the app does not make it.
"""
import os
import socket
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import nbt_aa_installer as engine  # noqa: E402
import nbt_ssh_unlock as unlock  # noqa: E402
from test_nbt_easy import FakeCar, PASSWORD, check, quiet, FAILED  # noqa: E402

InstallErrors = (engine.InstallError, RuntimeError)


class UnlockCar(FakeCar):
    """A fake car that also answers the head unit's sysetshell, so SYS_DEBUG can be set and stored."""

    def __init__(self, **kw):
        self.sysdebug = 0            # what 'store' has kept
        self.stored = 0              # how many times store was called
        self.echo = False            # repeats every line it is sent
        self.store_works = True
        super().__init__(**kw)

    def sysetshell(self, stdin):
        pending, out = self.sysdebug, []
        for line in stdin.splitlines():
            line = line.strip()
            if self.echo:
                out.append('> ' + line)
            if line.startswith('getk') and unlock.SYS_KEY in line:
                out.append('%s = 0x%02x' % (unlock.SYS_KEY, pending))
            elif line.startswith('setk') and unlock.SYS_KEY in line:
                pending = int(line.split('=')[-1], 0) & 1
            elif line == 'store' and self.store_works:
                self.sysdebug, self.stored = pending, self.stored + 1
                out.append('stored')
        return '\n'.join(out) + '\n'

    def run(self, channel, command):
        if command == 'sysetshell':
            self.sent.append(command)
            stdin = bytearray()
            while True:
                block = channel.recv(65536)
                if not block:
                    break
                stdin.extend(block)
            channel.sendall(self.sysetshell(stdin.decode('utf-8', 'replace')).encode())
            channel.send_exit_status(0)
            channel.close()
            return
        return super().run(channel, command)


def test_stick():
    work = Path(tempfile.mkdtemp(prefix='ssh-stick-'))
    good = work / 'UPD00042.bin'
    good.write_bytes(b'\x00NBTSSH\xff' * 1000)            # binary (has NUL and high bytes), well over MIN_BIN
    stick = work / 'stick'
    stick.mkdir()
    written = unlock.prepare_stick(good, stick, digits='WBA12345')     # last 5 digits -> 12345
    check(written.name == 'UPD12345.bin' and written.read_bytes() == good.read_bytes(),
          'stick: the file is copied and named UPD12345.bin')
    check(len(list(stick.iterdir())) == 1, 'stick: nothing else is touched on the stick')
    check(unlock.stick_name('') == 'UPD12345.bin' and unlock.stick_name('987654321') == 'UPD54321.bin',
          'stick: the name is always UPD + 5 digits')
    check(fails_u(lambda: unlock.prepare_stick(work / 'nope.bin', stick), 'does not exist'),
          'stick: a missing file is explained')
    (work / 'wrong.txt').write_bytes(b'x')
    check(fails_u(lambda: unlock.prepare_stick(work / 'wrong.txt', stick), '.bin'),
          'stick: only a .bin is accepted')
    (work / 'empty.bin').write_bytes(b'')
    check(fails_u(lambda: unlock.prepare_stick(work / 'empty.bin', stick), 'empty'),
          'stick: an empty file is refused')
    (work / 'huge.bin').write_bytes(b'0' * (unlock.MAX_BIN + 1))
    check(fails_u(lambda: unlock.prepare_stick(work / 'huge.bin', stick), 'too big'),
          'stick: an absurdly large file is refused')
    (work / 'tiny.bin').write_bytes(b'\x00\x01\x02\x03')
    check(fails_u(lambda: unlock.prepare_stick(work / 'tiny.bin', stick), 'small'),
          'stick: a too-small stub file is refused')
    (work / 'photo.bin').write_bytes(b'\x89PNG\r\n\x1a\n' + b'\x00' * 2000)
    check(fails_u(lambda: unlock.prepare_stick(work / 'photo.bin', stick), 'image'),
          'stick: an image renamed to .bin is caught before the car')
    (work / 'astext.bin').write_bytes(b'this is just text, not a real unlock file, no null bytes here ' * 40)
    check(fails_u(lambda: unlock.prepare_stick(work / 'astext.bin', stick), 'text'),
          'stick: a text file (e.g. a .bin.txt) is caught')
    check(len(list(stick.iterdir())) == 1, 'stick: a refused file writes nothing to the stick')
    synced, real_sync, real_replace = [], os.fsync, os.replace

    def pulled_out(*names):
        raise OSError('device not ready')
    try:
        os.fsync = lambda handle: (synced.append('sync'), real_sync(handle))
        os.replace = lambda *names: (synced.append('name'), real_replace(*names))
        unlock.prepare_stick(good, stick, digits='11111')
        check(synced[:2] == ['sync', 'name'], 'stick: the file is on the stick before it gets its real name')
        os.fsync = pulled_out
        check(fails_u(lambda: unlock.prepare_stick(good, stick, digits='22222'), 'could not be written'),
              'stick: pulled out too early is explained')
        check(not [p for p in stick.iterdir() if '22222' in p.name], 'stick: and leaves no half-written file')
    finally:
        os.fsync, os.replace = real_sync, real_replace
    check(fails_u(lambda: unlock.prepare_stick(good, work / 'no-stick'), 'not a folder'),
          'stick: a missing stick folder is explained')


def fails_u(call, part):
    try:
        call()
    except InstallErrors as exc:
        return part.lower() in str(exc).lower()
    return False


def test_find():
    car = UnlockCar()
    try:
        check(unlock.ssh_port('127.0.0.1', (car.port,)) == car.port, 'find: SSH is found where it answers')
        with socket.socket() as free:
            free.bind(('127.0.0.1', 0))
            shut = free.getsockname()[1]
        check(unlock.ssh_port('127.0.0.1', (shut,), timeout=0.3) is None, 'find: nothing where SSH is silent')
    finally:
        car.close()


def connect(car):
    return engine.Nbt('127.0.0.1', car.port, 'root', password=PASSWORD, log=quiet)


def test_permanent():
    car = UnlockCar()
    nbt = connect(car)
    try:
        check(_reads(), 'permanent: the SYS_DEBUG value is read out of sysetshell output')
        check(unlock.make_permanent(nbt, quiet) and car.sysdebug == 1 and car.stored == 1,
              'permanent: SYS_DEBUG is set to 1 and stored')
        check(unlock.revert(nbt, quiet) and car.sysdebug == 0 and car.stored == 2,
              'revert: SYS_DEBUG is set back to 0 and stored')
    finally:
        nbt.close()
        car.close()


def test_permanent_refused():
    car = UnlockCar()
    car.sysetshell = lambda stdin: 'SYS_DEBUG = 0x00\n'      # a head unit that does not take the change
    nbt = connect(car)
    try:
        check(fails_u(lambda: unlock.make_permanent(nbt, quiet), 'did not confirm'),
              'permanent: it says so when the head unit did not take the change')
    finally:
        nbt.close()
        car.close()


def test_permanent_doubtful():
    """What must not be taken for a success."""
    car = UnlockCar()
    nbt = connect(car)
    try:
        car.store_works = False                              # takes the value, but does not keep it
        check(fails_u(lambda: unlock.make_permanent(nbt, quiet), 'did not confirm'),
              'permanent: a value that is not kept is no success')
        car.store_works = car.echo = True
        check(unlock.make_permanent(nbt, quiet) and car.sysdebug == 1, 'permanent: works when the head unit repeats every line')
        car.sysetshell = lambda stdin: ''.join('> %s\n%s' % (line, 'error: access denied\n' if 'k ' in line else '')
                                               for line in stdin.splitlines())
        check(fails_u(lambda: unlock.make_permanent(nbt, quiet), 'did not confirm'),
              'permanent: our own command repeated is no answer')
        car.sysetshell = lambda stdin: 'SYS_DEBUG = 0x01\n' + ('store: write failed\n' if 'store' in stdin else '')
        check(fails_u(lambda: unlock.make_permanent(nbt, quiet), 'did not confirm'),
              'permanent: a store that complains is no success')
    finally:
        nbt.close()
        car.close()


def test_permanent_wrong_car():
    for what, options, part in (('an NBT Evo', {'evo': True}, 'not an original NBT'),
                                ('a Linux box', {'system': 'Linux'}, 'not a BMW head unit')):
        car = UnlockCar(**options)
        nbt = connect(car)
        try:
            check(fails_u(lambda: unlock.make_permanent(nbt, quiet), part) and 'sysetshell' not in car.sent,
                  'permanent: %s is left alone' % what)
        finally:
            nbt.close()
            car.close()


def _reads():
    return (unlock._reads_one('SYS_DEBUG = 0x00\nSYS_DEBUG = 0x01\nstored') == 1
            and unlock._reads_one('> getk SYS_DEBUG\n0x01\n') == 1
            and unlock._reads_one('SYS_DEBUG: 1\nSYS_DEBUG: 0') == 0
            and unlock._reads_one('nothing here') is None)


if __name__ == '__main__':
    test_stick()
    test_find()
    test_permanent()
    test_permanent_refused()
    test_permanent_doubtful()
    test_permanent_wrong_car()
    print('FAILED: %d' % len(FAILED) if FAILED else 'all passed')
    sys.exit(1 if FAILED else 0)
