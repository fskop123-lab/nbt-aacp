"""NBT Easy Installer without a car: python installer/test_nbt_easy.py   (needs paramiko and a sh, e.g. Git's)

FakeCar is an SSH server on this computer. It runs the commands it gets with a real sh, on a temporary folder standing
in for the head unit's file system, and restarts as aa_loader.c does: /fs/ram3 empty, the slot chosen, "unproven" set,
"proven" after a while. With --real <release folder> the install runs with a downloaded release instead of a made-up one.
"""
import hashlib
import http.server
import io
import json
import logging
import os
import re
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import zipfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import paramiko  # noqa: E402
import nbt_aa_installer as engine  # noqa: E402
import nbt_easy as easy  # noqa: E402

PASSWORD = 'only-for-this-test'
logging.getLogger('paramiko').setLevel(logging.CRITICAL)      # a port probe is no login: paramiko prints a traceback
FAILED = []


def check(ok, what):
    print(('ok    ' if ok else 'FAIL  ') + what, flush=True)
    if not ok:
        FAILED.append(what)


def fails(call, part):
    try:
        call()
    except (InstallErrors) as exc:
        return part.lower() in str(exc).lower()
    return False


InstallErrors = (engine.InstallError, RuntimeError)


def find_sh():
    for path in (shutil.which('sh'), r'C:\Program Files\Git\bin\sh.exe', r'C:\Program Files\Git\usr\bin\sh.exe'):
        if path and os.path.exists(path):
            return path
    sys.exit('needs a sh')


def is_reset(command):
    """engine.ssh_reset()'s command, not one that only names the file nbt_reset (the install writes it)."""
    return command.endswith('$S/nbt_reset')


class FakeCar(paramiko.ServerInterface):
    PLACES = ('/var/opt/hmi', '/fs/ram3', '/fs/usb0', '/fs/usb1', '/opt/mm', '/opt/sys', '/opt/hmi', '/var/dump')

    def __init__(self, prove_after=0.5, system='QNX', evo=False, coded=True):
        self.sh, self.key = find_sh(), paramiko.RSAKey.generate(2048)
        self.root = Path(tempfile.mkdtemp(prefix='fakecar-'))
        self.prefix = self.root.as_posix()
        self.prove_after, self.system, self.coded = prove_after, system, coded
        self.crash = set()            # slots whose start goes wrong
        self.blind = False            # True: the stick is mounted too late, the loader does not see it
        self.sent, self.boots = [], 0
        self.cut = None               # words of a command at which the cable comes out; put_back() ends that
        for folder in ('var/opt/hmi/data/rw/Plugins', 'opt/mm/lib/cinemo', 'opt/mm/bin', 'opt/sys/lib'):
            (self.root / folder).mkdir(parents=True)
        if not evo:
            (self.root / 'opt/mm/bin/NmeCmdLine').write_bytes(b'#!/bin/sh\n')
            (self.root / 'opt/mm/bin/NmeCmdLine').chmod(0o755)
        (self.root / 'opt/mm/lib/cinemo/cinemo_classes.xml').write_bytes(b'x')
        self.down = False             # True while iDrive is "restarting": the one socket stays, but refuses logins
        self.server = socket.socket()
        self.server.bind(('127.0.0.1', 0))
        self.server.listen(8)
        self.port = self.server.getsockname()[1]
        threading.Thread(target=self.accept, args=(self.server,), daemon=True).start()
        self.boot()

    def at(self, path):
        return self.root / path.lstrip('/')

    def boot(self):
        """What aa_loader.c does at a start of iDrive."""
        self.boots += 1
        shutil.rmtree(self.at('/fs/ram3'), ignore_errors=True)
        self.at('/fs/ram3').mkdir(parents=True)
        if self.coded:                # else iDrive loads no plugin at all
            self.load()

    def load(self):
        if (self.at(easy.STICK_PLACES[0]) / easy.STICK_FILE).exists() and not self.blind or (self.at(engine.RT_DIR) / 'disabled').exists():
            self.at(engine.SLOT_INFO).write_text('running=disabled\nselected=none\n')
            return
        slot_file = self.at(engine.SLOT_FILE)
        selected = slot_file.read_text().strip() if slot_file.exists() else 'a'
        folder = lambda s: self.at('%s/slot-%s' % (engine.RT_DIR, s))
        valid = lambda s: (folder(s) / easy.MAIN_PLUGIN).exists() and not (folder(s) / 'unproven').exists()
        other = 'b' if selected == 'a' else 'a'
        run = selected if valid(selected) else other if valid(other) else None
        if run and run in self.crash:         # iDrive went down once: marked, so the next start takes the other one
            (folder(run) / 'unproven').touch()
            run = other if valid(other) else None
        self.at(engine.SLOT_INFO).write_text('running=%s\nselected=%s\n' % (run or 'none', selected))
        if run and not (folder(run) / 'proven').exists():
            (folder(run) / 'unproven').touch()

            def prove():
                (folder(run) / 'unproven').unlink()
                (folder(run) / 'proven').touch()
            threading.Timer(self.prove_after, prove).start()

    def accept(self, server):
        while True:
            try:
                client, _ = server.accept()
            except OSError:
                return
            threading.Thread(target=self.serve, args=(client,), daemon=True).start()

    def serve(self, client):
        if self.down:                         # iDrive is restarting: refuse the login, so the installer sees it down
            client.close()
            return
        transport = paramiko.Transport(client)
        transport.add_server_key(self.key)
        try:
            transport.start_server(server=self)
        except (paramiko.SSHException, EOFError, OSError):
            pass                              # a port probe

    def stick(self, there):
        """The emergency stick, put in or taken out."""
        place = self.at(easy.STICK_PLACES[0])
        shutil.rmtree(place, ignore_errors=True)
        if there:
            place.mkdir(parents=True)
            (place / easy.STICK_FILE).touch()

    def restart(self):
        """iDrive goes down, then comes back. The one socket stays up (no rebind: on Windows a rebind can dual-bind a
        port in TIME_WAIT and the new socket then never gets the connections); logins are refused while down."""
        self.down = True
        time.sleep(1.0)
        self.boot()
        self.down = False

    # paramiko's side
    def check_auth_password(self, username, password):
        return paramiko.AUTH_SUCCESSFUL if (username, password) == ('root', PASSWORD) else paramiko.AUTH_FAILED

    def check_channel_request(self, kind, chanid):
        return paramiko.OPEN_SUCCEEDED

    def check_channel_exec_request(self, channel, command):
        threading.Thread(target=self.run, args=(channel, command.decode()), daemon=True).start()
        return True

    def put_back(self):
        self.cut, self.down = None, False

    def run(self, channel, command):
        if self.cut and self.cut in command:
            self.down = True
            channel.get_transport().close()
            return
        self.sent.append(command)
        if is_reset(command):                 # before reading stdin: ssh_reset() leaves it open
            time.sleep(0.2)                   # paramiko confirms the command only after check_channel_exec_request returns
            try:
                channel.send_exit_status(0)
                channel.close()
            except (paramiko.SSHException, EOFError, OSError):
                pass                          # the installer hangs up at the exit status: restart all the same
            threading.Thread(target=self.restart, daemon=True).start()
            return
        stdin = bytearray()
        while True:
            block = channel.recv(65536)
            if not block:
                break
            stdin.extend(block)
        if command.startswith('uname'):
            full = {'uname -s': self.system, 'uname -m': 'x86pc', 'uname -r': '6.5.0', 'uname -a': self.system + ' nbt 6.5.0 x86pc'}
            code, out = 0, ''.join(full[part.strip()] + '\n' for part in command.split(';') if part.strip() in full).encode()
        else:
            # in one pass: /opt/hmi is also the end of /var/opt/hmi
            command = re.sub('|'.join(self.PLACES), lambda m: self.prefix + m.group(), command)
            done = subprocess.run([self.sh, '-c', command], input=bytes(stdin), capture_output=True,
                                  creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            code, out = done.returncode, done.stdout
            if command.startswith('cksum'):
                out = out.replace(self.prefix.encode(), b'')
        channel.sendall(out)
        channel.send_exit_status(code)
        channel.close()

    def close(self):
        self.down = True
        self.server.close()
        time.sleep(self.prove_after + 0.1)
        shutil.rmtree(self.root, ignore_errors=True)


def made_up_release(cache, tag, boot, script=None):
    """A small release as make_payload.py lays it out, as the bytes of its -python.zip. script: the installer in it."""
    rt = '{slot}/'
    files = {'slot/libNbtAndroidAutoMain.so': (rt + easy.MAIN_PLUGIN, tag.encode() * 50, '755'),
             'slot/boot.sh': (rt + 'boot.sh', boot.encode(), '755'),
             'plugin/libNbtAndroidAuto.so': (engine.PLUGIN_DIR + '/libNbtAndroidAuto.so', b'loader' * 9, '755'),
             'plugin/NbtAndroidAuto.manifest': (engine.PLUGIN_DIR + '/NbtAndroidAuto.manifest', b'<manifest/>', '644')}
    manifest = {'layout': 'slots', 'version': tag[1:], 'files': [
        {'source': s, 'target': t, 'mode': m, 'sha256': hashlib.sha256(d).hexdigest()} for s, (t, d, m) in files.items()]}
    data = io.BytesIO()
    with zipfile.ZipFile(data, 'w') as archive:
        archive.writestr('Installer/nbt_aa_installer.py', script or Path(engine.__file__).read_bytes())
        archive.writestr('Installer/payload/manifest.json', json.dumps(manifest))
        for source, (_, content, _) in files.items():
            archive.writestr('Installer/payload/' + source, content)
    return data.getvalue()


def github(tag, data, sums=None, digest=None):
    """A stand-in for fetch(): one release."""
    name = 'NBT-%s-python.zip' % tag
    good = hashlib.sha256(data).hexdigest()

    def fetch(url, progress=None, part=None):
        if url in (easy.LATEST, easy.TAGGED + tag):
            return json.dumps({'tag_name': tag, 'assets': [
                {'name': 'NBT.exe'}, {'name': name, 'digest': 'sha256:' + (digest or good)}]}).encode()
        if url.endswith('SHA256SUMS.txt'):
            return ('%s *%s\n' % (sums or good, name)).encode()
        assert url == easy.DOWNLOADS + tag + '/' + name, url
        fetch.downloads += 1
        return data
    fetch.downloads = 0
    return fetch


def offline(url, progress=None, part=None):
    raise urllib.error.URLError('no internet')


BOOT_OLD = 'test -e $P/cluster-6wa && CA=1\ntest -e $P/cluster-6wb && CA=2\nif test -e $P/hud-6wa; then :; fi\n'
BOOT_NEW = BOOT_OLD + 'test -e $P/hud-6wa-eta && HM=1\n'
quiet = lambda text: None


def test_download():
    cache = Path(tempfile.mkdtemp(prefix='easy-cache-'))
    check(fails(lambda: easy.get_latest(quiet, cache=cache, fetch=offline), 'no internet'), 'download: offline and nothing here is explained')
    one = github('v2026.1.2.9-aaaa', made_up_release(cache, 'v2026.1.2.9-aaaa', BOOT_OLD))
    _, version, note = easy.get_latest(quiet, cache=cache, fetch=one)
    check((version, note) == ('2026.1.2.9-aaaa', 'downloaded'), 'download: %s, %s' % (version, note))
    note = easy.get_latest(quiet, cache=cache, fetch=one)[2]
    check(note == 'already the newest' and one.downloads == 1, 'download: not downloaded twice')
    data = made_up_release(cache, 'v2026.1.2.10-bbbb', BOOT_NEW)
    bad = '0' * 64
    check(fails(lambda: easy.get_latest(quiet, cache=cache, fetch=github('v2026.1.2.10-bbbb', data, sums=bad)), 'checksum'),
          'download: refused when SHA256SUMS.txt does not match')
    check(fails(lambda: easy.get_latest(quiet, cache=cache, fetch=github('v2026.1.2.10-bbbb', data, digest=bad)), 'checksum'),
          "download: refused when GitHub's own digest does not match")
    check(len(easy.downloaded(cache)) == 1, 'download: nothing left of a refused one')
    two = easy.get_latest(quiet, cache=cache, fetch=github('v2026.1.2.10-bbbb', data))[0]
    check(easy.downloaded(cache)[0] == two, 'download: build 10 is newer than build 9')
    check(easy.get_latest(quiet, cache=cache, fetch=offline)[0] == two, 'download: offline uses the newest one here')
    check(not list(cache.rglob('*.py')), 'download: no script from the zip is kept')
    (two / 'payload/slot/boot.sh').write_text('damaged')
    check(fails(lambda: easy.use_release(two), 'damaged'), 'download: a damaged file is noticed')
    easy.get_latest(quiet, cache=cache, fetch=github('v2026.1.2.10-bbbb', data))
    check((two / 'payload/slot/boot.sh').read_text() == BOOT_NEW, 'download: and downloaded again')
    (two / 'payload/slot/boot.sh').unlink()
    check(fails(lambda: easy.use_release(two), 'damaged'), 'download: a file that is gone is noticed')
    check(easy.get_latest(quiet, cache=cache, fetch=offline)[1] == '2026.1.2.9-aaaa', 'download: offline skips a damaged one')
    again = lambda url, progress=None, part=None: github('v2026.1.2.10-bbbb', data)(easy.LATEST if url == easy.TAGGED + 'v2026.1.2.10-bbbb' else url)
    check(easy.get_tagged('v2026.1.2.10-bbbb', quiet, cache=cache, fetch=again)[0] == two and easy.use_release(two),
          'download: that same one can be had again')
    evil = io.BytesIO()
    with zipfile.ZipFile(evil, 'w') as archive:
        archive.writestr('x/payload/../../../evil.txt', 'x')
    check(fails(lambda: easy.unpack(evil.getvalue(), cache / 'v0'), 'bad name'), 'download: a zip that writes elsewhere is refused')
    return cache


def test_installer_known():
    """The release's own installer: is it one this app knows how to stand in for?"""
    own = hashlib.sha256(Path(engine.__file__).read_bytes().replace(b'\r\n', b'\n')).hexdigest()
    check(own == easy.INSTALLERS[0], 'installer: ours is the first in INSTALLERS (after an update from valinet: add it)')
    cache = Path(tempfile.mkdtemp(prefix='easy-newer-'))
    for name, script, newer in (('ours', None, False), ('with Windows line ends', Path(engine.__file__).read_bytes().replace(
            b'\r\n', b'\n').replace(b'\n', b'\r\n'), False), ('a new one', 'raise SystemExit("must never run")', True)):
        easy.unpack(made_up_release(cache, 'v2026.12.20.1-aaaa', BOOT_OLD, script), cache / 'v2026.12.20.1-aaaa')
        check(easy.newer_installer(cache / 'v2026.12.20.1-aaaa') == newer, 'installer: %s is %s' % (name, 'not known' if newer else 'known'))


def test_internet():
    def answer(what):
        def fetch(url, progress=None, part=None):
            if isinstance(what, Exception):
                raise what
            return what
        return fetch
    empty = Path(tempfile.mkdtemp(prefix='easy-none-'))
    for name, what, part in (
            ('a GitHub limit', urllib.error.HTTPError('x', 403, 'rate limit', {}, None), 'too many requests'),
            ('GitHub being down', urllib.error.HTTPError('x', 502, 'bad gateway', {}, None), 'error (502)'),
            ('a Wi-Fi login page', b'<html>sign in</html>', 'sign in there first'),
            ('a Wi-Fi in between', urllib.error.URLError(ssl.SSLCertVerificationError('self signed')), 'sign in there first'),
            ('no internet', urllib.error.URLError('unreachable'), 'no internet')):
        check(all(fails(call, part) for call in (
            lambda: easy.get_latest(quiet, cache=empty, fetch=answer(what)), lambda: easy.list_releases(answer(what)),
            lambda: easy.get_tagged('v1', quiet, cache=empty, fetch=answer(what)))), 'internet: %s is explained' % name)


def test_pace():
    now = [0.0]
    pace = easy.Pace(lambda: now[0])

    def went(seconds, done, total=17000000):
        now[0] += seconds
        pace.add(done, total)
        return pace.text()
    check(went(0, 0) == '0.0 of 17.0 MB' and went(1, 400000) == '0.4 of 17.0 MB', 'pace: no guess in the first 2 seconds')
    check(went(1, 800000) == '0.8 of 17.0 MB, about 45 seconds left', 'pace: %s' % pace.text())
    now[0] += 4
    check('about' in pace.text() and 'Nothing new' not in pace.text(), 'pace: a short pause is no stall')
    now[0] += 4
    check('Nothing new for 8 seconds, still trying' in pace.text() and 'left' not in pace.text(), 'pace: a stall is said, without a guess')
    for _ in range(20):
        went(1, pace.done + 50000)
    check(pace.text() == '1.8 of 17.0 MB, about 6 minutes left', 'pace: it follows the last seconds: %s' % pace.text())
    check(went(1, 100000).startswith('0.1 of 17.0 MB'), 'pace: starting over is no trouble')
    check('Checking' in went(1, 17000000), 'pace: all here')
    pace = easy.Pace(lambda: now[0])
    check(went(0, 9000000).startswith('9.0 of') and went(3, 9000000) == '9.0 of 17.0 MB', 'pace: what was kept is not counted as speed')
    check(went(1, 9500000, 0) == '9.5 MB', 'pace: a size nobody tells is left out')


class Flaky(http.server.BaseHTTPRequestHandler):
    """A server on this computer whose line breaks. cuts: after how many bytes of an answer, one for each request."""
    data, cuts, ranges, asked = bytes(range(256)) * 4000, [], True, []

    def do_GET(self):
        start = int((self.headers.get('Range') or 'bytes=0-')[6:-1])
        Flaky.asked.append(start)
        if start >= len(self.data):
            self.send_error(416)
            return
        if start and self.ranges:
            self.send_response(206)
            self.send_header('Content-Range', 'bytes %d-%d/%d' % (start, len(self.data) - 1, len(self.data)))
        else:
            start = 0
            self.send_response(200)
        rest = self.data[start:]
        self.send_header('Content-Length', str(len(rest)))
        self.end_headers()
        self.wfile.write(rest[:Flaky.cuts.pop(0)] if Flaky.cuts else rest)

    def log_message(self, *what):
        pass


def test_resume():
    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Flaky)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    os.environ['no_proxy'] = '127.0.0.1'
    url, part = 'http://127.0.0.1:%d/x' % server.server_port, Path(tempfile.mkdtemp(prefix='easy-part-')) / 'x.download'
    whole, seen = Flaky.data, []

    def get(cuts, ranges=True, **more):
        Flaky.cuts, Flaky.ranges, Flaky.asked = list(cuts), ranges, []
        return easy.fetch(url, lambda done, total: seen.append((done, total)), sleep=lambda s: None, **more)

    def broken(call):
        try:
            call()
        except easy.TROUBLE:
            return True
        return False
    try:
        check(get([300000, 200000], part=part) == whole and Flaky.asked == [0, 300000, 500000], 'resume: goes on where it broke off, twice')
        check(all(t == len(whole) for _, t in seen) and [d for d, _ in seen] == sorted(d for d, _ in seen), 'resume: the bar never jumps back')
        part.unlink()
        check(broken(lambda: get([300000] + [0] * 9, part=part)) and part.stat().st_size == 300000, 'resume: gives up when nothing more comes, keeps the piece')
        check(len(Flaky.asked) == 6, 'resume: after 5 more tries')
        check(get([], part=part) == whole and Flaky.asked == [300000], 'resume: the next click goes on from there')
        check(get([], part=part) == whole and Flaky.asked == [len(whole), 0], 'resume: a piece that is whole already does not confuse it')
        part.write_bytes(whole[:1000])
        check(get([], ranges=False, part=part) == whole and part.read_bytes() == whole, 'resume: a server that cannot do that sends all')
        check(broken(lambda: get([10])) and len(Flaky.asked) == 1, 'resume: small answers are not kept or repeated')
    finally:
        server.shutdown()
        server.server_close()
    check(broken(lambda: easy.fetch(url, part=part, sleep=None)), 'resume: no server at all is said at once')

    cache = Path(tempfile.mkdtemp(prefix='easy-cache-'))
    tag = 'v2026.12.13.1-aaaa'
    good = github(tag, made_up_release(cache, tag, BOOT_OLD))

    def stops(url, progress=None, part=None):
        if part:
            part.write_bytes(b'x' * 3200000)
            raise ConnectionError('it stopped halfway')
        return good(url)
    check(fails(lambda: easy.get_latest(quiet, cache=cache, fetch=stops), 'The 3.2 MB that are here are kept'), 'resume: said what is kept')
    check(easy.downloaded(cache) == [], 'resume: half a download is no version')
    easy.get_latest(quiet, cache=cache, fetch=good)
    check(not list(cache.glob('*.download')), 'resume: nothing left of it in the end')


def test_older():
    cache = Path(tempfile.mkdtemp(prefix='easy-older-'))
    tags = ['v2026.12.9.17-aaaa', 'v2026.12.14.48-bbbb', 'v2026.12.4.13-cccc', 'v2026.12.8.15-dddd', 'v2026.12.12.1-eeee']
    data = {tag: made_up_release(cache, tag, BOOT_OLD) for tag in tags}

    def fetch(url, progress=None, part=None):
        if url == easy.RELEASES:
            return json.dumps([{'tag_name': t, 'draft': t.endswith('eeee'), 'assets': [{'name': 'NBT-%s-python.zip' % t}]}
                               for t in tags] + [{'tag_name': 'v2026.12.13.40-ffff', 'assets': []},
                                                 {'tag_name': '../evil', 'assets': []}]).encode()
        return github(url.split('/')[-2], data[url.split('/')[-2]])(url, progress)
    found = easy.list_releases(fetch)
    check([r['tag_name'] for r in found] == ['v2026.12.14.48-bbbb', 'v2026.12.9.17-aaaa', 'v2026.12.8.15-dddd'],
          'older: newest first, without drafts, those with no package and those packed the old way')
    folder, version, _ = easy.get_release(found[-1], quiet, cache=cache, fetch=fetch)
    check(version == '2026.12.8.15-dddd' and easy.downloaded(cache) == [folder], 'older: %s downloaded and checked' % version)
    data[tags[0]] += b'x'
    broken = lambda url, progress=None, part=None: github(tags[0], data[tags[0]], sums='0' * 64)(url, progress)
    check(fails(lambda: easy.get_release(found[1], quiet, cache=cache, fetch=broken), 'checksum'), 'older: a wrong checksum is refused')
    check(fails(lambda: easy.list_releases(offline), 'needs internet'), 'older: no internet is explained')


def test_too_new():
    """valinet's release of 2026-12-24 installs in another way: never fetched, never offered, nor used when it is here."""
    cache = Path(tempfile.mkdtemp(prefix='easy-toonew-'))
    new, fit = 'v2026.12.24.150-aaaa', 'v2026.12.14.48-bbbb'
    data = {tag: made_up_release(cache, tag, BOOT_OLD) for tag in (new, fit)}
    asked = []

    def fetch(url, progress=None, part=None):
        asked.append(url)
        if url == easy.RELEASES:
            return json.dumps([{'tag_name': t, 'assets': [{'name': 'NBT-%s-python.zip' % t}]} for t in (new, fit)]).encode()
        return github(new if url == easy.LATEST else fit, data[fit])(url, progress)
    said = []
    _, version, note = easy.get_latest(said.append, cache=cache, fetch=fetch)
    check(version == fit[1:] and 'this app can install' in note and new in said[0], 'too new: the newest that fits instead, and said')
    check(not [u for u in asked if new in u], 'too new: not downloaded')
    easy.unpack(data[new], cache / new)
    check([p.name for p in easy.downloaded(cache)] == [fit] and easy.get_latest(quiet, cache=cache, fetch=offline)[1] == fit[1:],
          'too new: one that is here from before is not used')
    check(easy.fits('v2026.12.14.48-be19f03d') and not easy.fits('v2026.12.14.49-x') and not easy.fits('v2027.1.1.1-x'), 'too new: the border')


def test_car(cache):
    new, old = easy.downloaded(cache)
    car = FakeCar()
    connect = lambda: engine.Nbt('127.0.0.1', car.port, 'root', password=PASSWORD, log=quiet)
    wait = lambda **more: easy.wait_until_good(connect, quiet, sleep=lambda s: time.sleep(0.1), limit=30, **more)

    def install(folder):
        easy.use_release(folder)
        nbt = connect()
        try:
            engine.install(nbt, quiet)
            return easy.read_car(nbt)
        finally:
            nbt.close()

    def restart():
        nbt = connect()
        engine.reboot(nbt, quiet)
        nbt.close()

    def on_car(job):
        nbt = connect()
        try:
            return job(nbt)
        finally:
            nbt.close()

    try:
        check(easy.find_car(quiet, ['127.0.0.1'], (1, car.port)) == ('127.0.0.1', car.port), 'connect: found on the second port')
        check(fails(lambda: engine.Nbt('127.0.0.1', car.port, 'root', password='wrong', log=quiet), 'fehl' if engine.GERMAN else 'login failed'),
              'connect: a wrong password is explained')
        state = on_car(easy.read_car)
        check(state['versions'] == {} and not [c for c in car.sent if not engine.reads_only(c)],
              'connect: an empty car is read, nothing changed on it')
        state = install(old)
        check(state['versions'] == {'a': '2026.1.2.9-aaaa'} and easy.previous_slot(state) is None, 'install: first version in slot A')
        restart()
        check(wait() == '2026.1.2.9-aaaa', 'restart: waited until the 2-minute check passed')
        state = install(new)
        check(state['selected'] == 'b' and state['running'] == 'a' and 'restart iDrive' in easy.describe(state), 'update: into slot B, the old one still runs')
        restart()
        check(wait() == '2026.1.2.10-bbbb', 'update: the new version runs')

        known, on = on_car(easy.read_options)
        check(known == {'cluster-6wa', 'cluster-6wb', 'hud-6wa', 'hud-6wa-eta'} and not on, 'options: only those this version knows')
        check(on_car(lambda n: easy.write_options(n, quiet, {'hud-6wa', 'cluster-6wa', 'hud-6wa-media'})), 'options: switched on')
        check(on_car(easy.read_options)[1] == {'hud-6wa', 'cluster-6wa'}, 'options: exactly the two it knows are on')
        car.at(engine.RT_DIR + '/hud-6wa').write_text('0.63,60,51\n')
        on_car(lambda n: easy.write_options(n, quiet, {'hud-6wa'}))
        check(car.at(engine.RT_DIR + '/hud-6wa').read_text() == '0.63,60,51\n', 'options: a HUD line set by hand survives')
        check(not on_car(lambda n: easy.write_options(n, quiet, {'hud-6wa'})), 'options: no change, nothing to restart for')

        check(on_car(lambda n: easy.go_back(n, quiet)) == '2026.1.2.9-aaaa', 'back: the slot file names the old version')
        restart()
        check(wait() == '2026.1.2.9-aaaa', 'back: the old version runs')
        car.at(engine.RT_DIR + '/slot-b/unproven').touch()
        check(fails(lambda: on_car(lambda n: easy.go_back(n, quiet)), 'not safe'), 'back: never to a version that crashed')
        check(car.at(engine.SLOT_FILE).read_text() == 'a\n', 'back: and nothing was changed')

        install(new)
        car.crash.add('b')
        restart()
        check(fails(wait, 'went back to 2026.1.2.9-aaaa'), 'restart: a version that crashes is reported')
        check(fails(lambda: wait(down_limit=0.5), 'does not seem to have restarted'), 'restart: no restart is noticed')

        target = os.path.join(tempfile.mkdtemp(), 'logs.zip')
        on_car(lambda n: engine.save_logs(n, quiet, target))
        check(zipfile.is_zipfile(target) and PASSWORD.encode() not in Path(target).read_bytes(), 'logs: saved, no password in them')
        real_sleep, engine.time.sleep = engine.time.sleep, lambda s: real_sleep(min(s, 0.05))
        try:
            on_car(lambda n: engine.uninstall(n, quiet))
        finally:
            engine.time.sleep = real_sleep
        check(on_car(easy.read_car)['versions'] == {} and not car.at(engine.PLUGIN_DIR).exists(), 'uninstall: gone')
        check(not any(PASSWORD in c for c in car.sent), 'the password is in no command')
        refused = [c for c in car.sent if engine.refused(c) and not is_reset(c)]
        check(not refused, 'every one of the %d commands passes the safety check: %s' % (len(car.sent), refused))
    finally:
        car.close()


def test_not_coded(cache):
    easy.use_release(easy.downloaded(cache)[0])
    car = FakeCar(coded=False)
    connect = lambda: engine.Nbt('127.0.0.1', car.port, 'root', password=PASSWORD, log=quiet)
    wait = lambda: easy.wait_until_good(connect, quiet, sleep=lambda s: time.sleep(0.1), limit=30, load_limit=1)
    try:
        nbt = connect()
        engine.install(nbt, quiet)
        engine.reboot(nbt, quiet)
        nbt.close()
        check(fails(wait, 'not active in the coding'), 'restart: iDrive not loading it points to the coding')
    finally:
        car.close()


def test_wrong_cars():
    for what, options, part in (('an NBT Evo', {'evo': True}, 'not an original NBT'), ('a Linux box', {'system': 'Linux'}, 'not a BMW head unit')):
        car = FakeCar(**options)
        nbt = engine.Nbt('127.0.0.1', car.port, 'root', password=PASSWORD, log=quiet)
        check(fails(lambda: easy.read_car(nbt), part), 'connect: %s is refused' % what)
        nbt.close()
        car.close()
    source, gateway, near = engine._enet_source, engine._discover_gateway, easy.neighbours
    try:
        easy.neighbours = lambda: []
        engine._enet_source = lambda host: None
        check(fails(lambda: easy.find_car(quiet, ['127.0.0.1'], (1,)), 'no car found'), 'connect: no cable is explained')
        engine._enet_source, engine._discover_gateway = lambda host: '169.254.1.1', lambda source: '169.254.2.2'
        check(fails(lambda: easy.find_car(quiet, ['127.0.0.1'], (1,)), 'never unlocked'), 'connect: locked SSH is told apart from no cable')
    finally:
        engine._enet_source, engine._discover_gateway, easy.neighbours = source, gateway, near


def test_real(folder):
    version = easy.use_release(folder)
    car = FakeCar()
    try:
        nbt = engine.Nbt('127.0.0.1', car.port, 'root', password=PASSWORD, log=quiet)
        engine.install(nbt, quiet)
        check(easy.read_car(nbt)['versions'] == {'a': version}, 'real release: %s installs' % version)
        wrong = []
        for entry in engine.load_manifest()['files']:
            path = car.at(entry['target'].replace('{slot}', engine.RT_DIR + '/slot-a'))
            if not path.is_file() or path.read_bytes() != entry['data']:
                wrong.append(entry['target'])
        check(not wrong, 'real release: all %d files arrive byte for byte %s' % (len(engine.load_manifest()['files']), wrong))
        print('      options it knows: %s' % ', '.join(sorted(easy.read_options(nbt)[0])))
        nbt.close()
    finally:
        car.close()


if __name__ == '__main__':
    if '--real' in sys.argv:
        test_real(Path(sys.argv[sys.argv.index('--real') + 1]))
    else:
        releases = test_download()
        test_installer_known()
        test_internet()
        test_pace()
        test_resume()
        test_older()
        test_too_new()
        test_car(releases)
        test_not_coded(releases)
        test_wrong_cars()
    print('FAILED: %d' % len(FAILED) if FAILED else 'all passed')
    sys.exit(1 if FAILED else 0)
