"""What the Easy Installer knows and makes without a car: python installer/test_companion.py   (needs paramiko)

The compatibility answers (cars.py), a newer version of the app, the emergency stick, the session log, and the check for
new releases of valinet (check_upstream.py).
"""
import hashlib
import io
import json
import os
import re
import sys
import tempfile
import zipfile
from pathlib import Path, PureWindowsPath

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cars  # noqa: E402
import check_upstream  # noqa: E402
import nbt_easy as easy  # noqa: E402
from test_nbt_easy import BOOT_OLD, FAILED, check, fails, made_up_release, offline  # noqa: E402

HERE = Path(__file__).resolve().parent


def test_cars():
    wanted = {
        'NBT_O16255A': ('nbt', True, 'Yes'), ' nbt_l15184a ': ('nbt', True, 'Yes'), 'NBT L15184A': ('nbt', True, 'Yes'),
        'NBT\\_O16255A': ('nbt', True, 'Yes'), 'Road Map EUROPE Next 2022-1 NBT_O16255A': ('nbt', True, 'Yes'),
        'NBT_J14275A': ('nbt', True, 'Most likely'), 'NBT_C12341I': ('nbt', True, 'Partly'), 'NBT_E12999I': ('nbt', True, 'Partly'),
        'Road Map EUROPE EAST Next 2022-1': ('nbt', True, 'Right screen'), 'HU_NBT': ('nbt', None, 'Most likely an NBT'),
        'NBT Evolution': ('evo', False, ''), 'NBT EVOLUTION 2017': ('evo', False, ''), 'NBT 2': ('evo', False, ''), 'NBT-2': ('evo', False, ''),
        'NBT2': ('evo', False, ''), 'HU_NBT2': ('evo', False, ''), 'NBT i-Drive 6': ('evo', False, ''), 'NBT iDrive v6': ('evo', False, ''),
        'NBT 2016': ('nbt', None, ''), 'NBT_016255A': ('nbt', True, 'Yes, this works'), '016255A': ('nbt', None, 'Does the line'),
        'NBT_Z19001A': ('', None, 'Not rec'), 'hello': ('', None, 'Not rec'), 'F10': ('', None, 'Not rec'), '': ('', None, ''),
        # the same number without what stands before it: could be another head unit
        'O16255A': ('nbt', None, 'Does the line'), 'Z19001A': ('nbt', None, 'Does the line'),
        # everything else is never a yes
        'NBTevo_P17502I': ('evo', False, ''), 'NBTEVO_O16255A': ('evo', False, ''), 'Road Map Europe EVO 2022-1': ('evo', False, ''),
        'Road Map Europe PREMIUM 2020': ('cic', False, ''), 'CIC': ('cic', False, ''), 'Road Map Europe MOTION 2019': ('other', False, 'This looks like the small CIC'),
        'iDrive 4': ('nbt', None, 'Most likely an NBT'), 'ID4': ('nbt', None, ''), 'NBTevo ID4': ('evo', False, ''),
        'ID3': ('cic', False, ''), 'iDrive 3': ('cic', False, ''), 'CIC MID': ('other', False, ''), 'iDrive 7': ('other', False, ''),
        'Road Map Europe WAY 2024-1': ('other', False, 'This looks like an EntryNav2'), 'NBTevo_Y21432J': ('evo', False, ''),
        'Road Map Europe LIVE 2023': ('other', False, ''), 'CCC': ('other', False, ''), 'M-ASK': ('other', False, ''),
        'Road Map Europe ROUTE 2020': ('other', False, 'This looks like an EntryNav'), 'EntryNav2': ('other', False, ''), 'ID6': ('evo', False, ''),
    }
    wrong = [(said, cars.look_up(said)) for said, (key, good, title) in wanted.items()
             if cars.look_up(said)[:2] != (key, good) or not cars.look_up(said).title.startswith(title)]
    check(not wrong, 'cars: %d answers %s' % (len(wanted), wrong))
    check('Legacy (F6)' in cars.look_up('NBT_B13322A').text and 'Legacy' not in cars.look_up('NBT_O16255A').text,
          'cars: the sound setting only where owners needed it')
    check(all(re.fullmatch(r'[A-Z]\d{5}[A-Z]', v) for v in cars.NBT) and [f[0] for f in cars.FAMILIES] == ['nbt', 'cic', 'evo', 'other'],
          'cars: the table is in order')


def test_app_versions():
    keys = [easy.app_key(v) for v in ('1.0-beta1', '1.0-beta2', '1.0-beta10', '1.0', '1.0.1', '1.1-beta1', '1.1', '2.0')]
    check(None not in keys and keys == sorted(keys) and easy.app_key('nonsense') is None, 'app: versions in order')
    check(easy.app_key(easy.VERSION) is not None, 'app: its own version is one of them')

    def page(*tags, **more):
        return lambda url, *a: json.dumps([dict({'tag_name': t}, **more) for t in tags]).encode()
    check(easy.newer_app(page('easy-v9.0', 'easy-v9.1-beta1', 'v2026.12.24.150-aaaa', 'easy-vX')) == '9.1-beta1', 'app: a newer one is seen')
    check(easy.newer_app(page('easy-v' + easy.VERSION, 'easy-v0.9')) is None and easy.newer_app(page()) is None, 'app: this one is the newest')
    check(easy.newer_app(page('easy-v9.0', draft=True)) is None, 'app: a draft is not out')
    check(easy.newer_app(offline) is None and easy.newer_app(lambda url: b'<html>') is None, 'app: no internet, no word about it')
    check(easy.recommended([{'tag_name': 'b', 'prerelease': True}, {'tag_name': 'a'}])['tag_name'] == 'a'
          and easy.recommended([{'tag_name': 'b', 'prerelease': True}])['tag_name'] == 'b', 'versions: a test version only when there is no other')


def test_stick():
    stick = Path(tempfile.mkdtemp(prefix='easy-stick-'))
    (stick / 'holiday.jpg').write_bytes(b'x')
    check(fails(lambda: easy.make_stop_stick(stick), 'That is a folder'), 'stick: a folder is refused')
    check(fails(lambda: easy.make_stop_stick(stick / 'gone'), 'cannot be opened'), 'stick: pulled out')
    check(fails(lambda: easy.make_stop_stick(Path(stick.anchor) if os.name != 'nt' else os.environ['SystemDrive'] + '\\'),
                'drive of this computer'), 'stick: the drive of this computer is refused')
    if os.name == 'nt':
        check(easy.drive_kind(os.environ['SystemDrive'] + '\\') == (3, 'NTFS'), 'stick: Windows tells what a drive is')
    real, system, kind = os.path.ismount, os.environ.get('SystemDrive'), easy.drive_kind
    os.path.ismount, os.environ['SystemDrive'] = lambda path: True, 'Q:'        # as if it were another drive
    try:
        for told, word in (((3, 'NTFS'), 'drive of this computer'), ((4, ''), 'network drive'), ((2, 'EXFAT'), 'needs FAT32'), ((2, 'NTFS'), 'needs FAT32')):
            easy.drive_kind = lambda drive, told=told: told
            check(fails(lambda: easy.make_stop_stick(stick), word) and not (stick / 'disable_aacp.txt').exists(), 'stick: refused, %s %s' % told)
        easy.drive_kind = lambda drive: (2, 'FAT32')
        listdir, os.listdir = os.listdir, lambda path: (_ for _ in ()).throw(PermissionError(13, 'no'))
        try:
            check(fails(lambda: easy.make_stop_stick(stick), 'could not be read'), 'stick: cannot be read')
        finally:
            os.listdir = listdir
        target = easy.make_stop_stick(stick)
        check(target == stick / 'disable_aacp.txt' and target.is_file() and (stick / 'holiday.jpg').read_bytes() == b'x',
              'stick: the file is on it, the rest untouched')
        check(easy.make_stop_stick(stick) == target, 'stick: a second time does no harm')
        (stick / 'upd12345.bin').write_bytes(b'x')
        check(fails(lambda: easy.make_stop_stick(stick), 'update file'), 'stick: not one with an update file on it')
    finally:
        os.path.ismount, easy.drive_kind = real, kind
        if system:
            os.environ['SystemDrive'] = system
    loader = HERE.parent / 'src' / 'idrive' / 'aa_loader.c'
    if loader.is_file():
        check('#define STICK "%s"' % easy.STICK_FILE in loader.read_text(encoding='utf-8'), 'stick: the name the loader looks for')


def test_log():
    folder = Path(tempfile.mkdtemp(prefix='easy-log-'))
    easy.SessionLog(folder).write('first')
    second = easy.SessionLog(folder)
    second.write('second')
    check('second' in second.path.read_text() and 'first' in (folder / 'session-before.log').read_text(), 'log: this session and the one before')
    (folder / 'a file').write_text('')
    easy.SessionLog(folder / 'a file').write('nowhere')
    check(True, 'log: no place for it is no error')
    check('PolyForm Noncommercial' in easy.full_texts() and '# Notices' in easy.full_texts(), 'license: the full texts are there')


def test_upstream():
    def valinet(tag, script=None, extra=None, prerelease=False, manifest=True):
        data = made_up_release(None, tag, BOOT_OLD, script)
        if extra or not manifest:
            old, out = zipfile.ZipFile(io.BytesIO(data)), io.BytesIO()
            with zipfile.ZipFile(out, 'w') as new:
                for name in old.namelist():
                    content = old.read(name)
                    if name.endswith('manifest.json'):
                        if not manifest:
                            continue
                        told = json.loads(content)
                        told['files'].append({'source': 'x', 'target': extra, 'mode': '644', 'sha256': ''})
                        content = json.dumps(told)
                    new.writestr(name, content)
            data = out.getvalue()
        page = [{'tag_name': t, 'prerelease': prerelease and t == tag, 'published_at': '2026-12-24T00:00:00Z',
                 'assets': [{'name': 'NBT-%s-python.zip' % t}]} for t in (tag, 'v2026.12.13.1-aaaa')]
        return lambda url, *a: json.dumps(page).encode() if url == easy.RELEASES else data
    title, report = check_upstream.look(valinet('v2026.12.14.48-bbbb'))
    check(title is None and 'Nothing to do' in report, 'upstream: a release the app can install')
    title, report = check_upstream.look(valinet('v2027.1.5.1-cccc', script=b'new'))
    check('v2027.1.5.1' in title and '**new**' in report and 'v2026.12.13.1' in report, 'upstream: a new installer needs a look')
    title, report = check_upstream.look(valinet('v2027.1.5.1-cccc'))
    check(title and 'raising `NEWEST`' in report, 'upstream: only the number has to be raised')
    title, report = check_upstream.look(valinet('v2026.12.14.48-bbbb', extra='/var/opt/sys/srm.cfg'))
    check(title and '/var/opt/sys/srm.cfg' in report, 'upstream: files for other places are named')

    title, report = check_upstream.look(valinet('v2027.1.6.1-dddd', manifest=False))
    check(title and 'packed in a new way' in title and 'v2026.12.13.1' in report, 'upstream: packed in a new way, said and no crash')


def test_every_order():
    """Nothing runs, and any mix of files in the two slots: a version that is known to run is never written over, unless
    both are (then the older one, as always)."""
    kinds = {'empty': (), 'half': ('unproven',), 'crashed': (easy.MAIN_PLUGIN, 'unproven'), 'crashed later': (easy.MAIN_PLUGIN, 'unproven', 'proven'),
             'never ran': (easy.MAIN_PLUGIN,), 'good': (easy.MAIN_PLUGIN, 'proven')}
    real, wrong, count, went = easy.engine.install, [], 0, []
    easy.engine.install = lambda nbt, log, slot=None: went.append(slot)
    try:
        for selected in ('a', 'b', None):
            for info in ('none', 'disabled', None):
                for a in kinds:
                    for b in kinds:
                        files = {'%s/slot-%s/%s' % (easy.RT_DIR, s, name) for s, kind in (('a', a), ('b', b)) for name in kinds[kind]}
                        text = {easy.engine.SLOT_FILE: selected, easy.SLOT_INFO: info and 'running=%s\nselected=none' % info}

                        def run(command, check=True):
                            path = command.split("'")[1]
                            if command.startswith('test -e'):
                                return (0 if path in files else 1), b'', b''
                            return 0, (text[path] or '').encode(), b''
                        easy.install_version(type('Nbt', (), {'run': staticmethod(run)}), print)
                        first = selected or 'a'
                        target = went.pop() or first            # valinet's rule when nothing runs
                        here, count = {'a': a, 'b': b}, count + 1
                        if here[target] == 'good' and not (a == b and target != first):
                            wrong.append((selected, info, a, b, target))
    finally:
        easy.engine.install = real
    check(count == 324 and not wrong, 'install: %d mixes of slots, a good version is never written over %s' % (count, wrong[:3]))


def test_usb():
    """The sticks for installing without the cable, from made-up releases."""
    import tarfile
    import usb_stick as usb
    from test_nbt_easy import github
    check(hashlib.sha256(Path(usb.v150.__file__).read_bytes().replace(b'\r\n', b'\n')).hexdigest()
          == '9d9fa7dd40f3136033ea20a3b418ed54217e833fa5d283bd8e0c8e1620500ec0', 'usb: valinet\'s installer of .150 is unchanged')
    real, easy.check_stick = easy.check_stick, lambda drive: (Path(drive), os.listdir(drive))
    cache, engine_dir = Path(tempfile.mkdtemp()), easy.engine.payload_dir
    new = lambda: Path(tempfile.mkdtemp(prefix='stick-'))
    old = usb.CIC_CARPLAY, usb.CIC_ANDROID
    try:
        stick = new()
        easy.make_stick('nbt', stick, print, github(usb.NBT_TAG, made_up_release(None, usb.NBT_TAG, BOOT_OLD)), cache)
        with tarfile.open(stick / 'UPD12345.BIN') as tar:
            names = [m.name.split('/423/114/')[-1] for m in tar.getmembers()]
            request = tar.extractfile(tar.getmembers()[-1]).read()
        check(names[-1].endswith('NbtAndroidAutoUpdate/request') and request == b'install auto\n', 'usb nbt: the order to install comes last')
        check(all(n.startswith(('opt/hmi/data/rw/NbtAndroidAutoUpdate/', 'opt/hmi/data/rw/Plugins/NbtAndroidAuto/')) for n in names[2:]),
              'usb nbt: only the two folders, no SRM')
        check(easy.engine.payload_dir is engine_dir and not easy.downloaded(cache), 'usb nbt: the steps with the cable do not see that release')
        easy.make_stick('nbt-off', stick, print, None, cache)
        with tarfile.open(stick / 'UPD12345.BIN') as tar:
            check(tar.extractfile(tar.getmembers()[-1]).read() == b'uninstall\n', 'usb nbt: the uninstall')
        (stick / 'UPD54321.BIN').touch()
        check(fails(lambda: easy.make_stick('nbt-off', stick, print, None, cache), 'Another update file'), 'usb nbt: another update on the stick')

        def pack(*files):
            out = io.BytesIO()
            with zipfile.ZipFile(out, 'w') as archive:
                for name in files:
                    archive.writestr(name, name)
            return out.getvalue()
        data = pack('copie_scr.sh', 'CPL/fw/x.bin', 'CPLSET/maxfps.txt')
        usb.CIC_CARPLAY = usb.CIC_CARPLAY[0], hashlib.sha256(data).hexdigest()
        stick, asked = new(), []
        (stick / 'MFI').mkdir()
        (stick / 'CPLSET').mkdir()
        (stick / 'CPLSET' / 'maxfps.txt').write_text('20')
        for _ in range(2):
            easy.make_stick('cic-carplay', stick, print, lambda url: asked.append(url) or data, cache)
        check((stick / 'copie_scr.sh').read_text() == 'copie_scr.sh' and (stick / 'CPL/fw/x.bin').is_file() and len(asked) == 1
              and (stick / 'CPLSET/maxfps.txt').read_text() == '20', 'usb cic: written, downloaded once, own settings kept')
        other = pack('copie_scr.sh', 'AAP/a')
        check(fails(lambda: easy.make_stick('cic-android', new(), print, lambda url: other, cache), 'not the file this app knows'), 'usb cic: another SHA-256')
        usb.CIC_ANDROID = usb.CIC_ANDROID[0], hashlib.sha256(other).hexdigest()
        check(fails(lambda: easy.make_stick('cic-android', stick, print, lambda url: other, cache), 'empty stick')
              and not (stick / 'AAP').exists(), 'usb cic: not next to another install')

        def odd(*files):
            try:
                usb.cic_stick(new(), pack(*files))
            except usb.v150.InstallError as exc:
                return str(exc)
        check('bad name' in odd('copie_scr.sh', '../x') and 'new way' in odd('folder/x'), 'usb cic: odd packages')
        stick = new()
        (stick / 'disable_aacp.txt').touch()
        check(fails(lambda: easy.make_stick('nbt', stick, print, None, cache), 'emergency stick'), 'usb: not on the emergency stick')
    finally:
        easy.check_stick, easy.engine.payload_dir = real, engine_dir
        usb.CIC_CARPLAY, usb.CIC_ANDROID = old


def test_private():
    home, easy.Path.home = Path.home, staticmethod(lambda: PureWindowsPath('C:\\Users\\Jan Muster'))
    try:
        for text, wanted in (
                ('saved: C:/Users/Jan Muster/Desktop/x.zip', 'saved: ~/Desktop/x.zip'),
                (r"[Errno 13] no: 'C:\\Users\\Jan Muster\\AppData\\x'", r"[Errno 13] no: '~\\AppData\\x'"),
                (r'in C:\Users\Jan Muster\Downloads', r'in ~\Downloads'), (r'c:\users\JANMUS~1\AppData\Temp', r'~\AppData\Temp'),
                ('E:/UPD45678.part, UPD45678.bin', 'E:/UPD......part, UPD......bin'), ('VIN WBA' + 'FR9C50BC' + '123456', 'VIN (VIN)'),
                (r'C:\Users\Jan Musterfrau\x, C:\Users\Jan Musterfrau', r'~\x, C:\Users\Jan Musterfrau'),
                ('Slot A (2026.12.14.48-be19f03d)\nE:/disable_aacp.txt', 'Slot A (2026.12.14.48-be19f03d)\nE:/disable_aacp.txt')):
            check(easy.private(text) == wanted, 'private: %s' % easy.private(text))
    finally:
        easy.Path.home = home


def test_texts():
    """What the app, the front page and the other pages say has to agree."""
    root = HERE.parent
    front = (root / '.github/README.md').read_text(encoding='utf-8')
    table = re.findall(r'^\| (.+) \| (%s) \|$' % '|'.join(map(re.escape, easy.TESTED_WORDS.values())), front, re.M)
    check(table == [(what, easy.TESTED_WORDS[state]) for what, state in easy.TESTED], 'texts: "What is tested" is the same on the front page')
    check('/releases/latest/download/NBT-Easy-Installer.exe' in front and '## Help' in front, 'texts: what the app and people look for is there')
    pages = [root / '.github/README.md', root / 'AGENTS.md', root / 'installer/RELEASE_NOTES.md', *(root / 'docs/companion').glob('*.md')]
    gone = []
    for page in pages:
        for link in re.findall(r'(?:\]\(|src=")([^)"\s]+)', page.read_text(encoding='utf-8')):
            target, _, part = link.partition('#')
            if link.startswith('http') or not target:
                continue
            file = root / target[1:] if target.startswith('/') else page.parent / target
            if not file.exists() or part and '## ' + part.replace('-', ' ') not in file.read_text(encoding='utf-8').lower():
                gone.append((page.name, link))
    check(not gone, 'texts: every link in the repository leads somewhere %s' % gone)
    own = set(re.findall(re.escape(easy.HOME) + r'/blob/main/([\w./-]+)', (HERE / 'nbt_easy.py').read_text(encoding='utf-8')))
    own |= set(re.findall(r"HOME \+ '/blob/main/([\w./-]+)'", (HERE / 'nbt_easy.py').read_text(encoding='utf-8')))
    check(own and all((root / p).is_file() for p in own), 'texts: the pages the app opens are there %s' % sorted(own))
    check('**%d.%d.%d.%d**' % easy.NEWEST in (root / 'docs/companion/UPDATING.md').read_text(encoding='utf-8'), 'texts: UPDATING.md names the release the app stops at')


if __name__ == '__main__':
    for test in (test_cars, test_app_versions, test_stick, test_log, test_upstream, test_every_order, test_usb, test_private, test_texts):
        test()
    print('FAILED: %d' % len(FAILED) if FAILED else 'all passed')
    sys.exit(1 if FAILED else 0)
