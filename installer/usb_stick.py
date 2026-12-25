"""Installing with a USB stick instead of the cable. This only writes files to a stick; the car does the rest.

NBT: valinet's own function (nbt_aa_installer_150.py, his file of 2026.12.24.150, unchanged) writes UPD12345.BIN. In the car
Settings > Software update puts it on the head unit, and at the next start valinet's loader moves it into the slot that is not
in use. Always without "SRM", his experimental way around the coding: that one has no proven way back.

CIC: the release of the project itself, unchanged, unpacked onto the stick. Which release is written here with its SHA-256.
"""
import hashlib
import io
import os
import re
import zipfile
from pathlib import Path, PurePosixPath

import nbt_aa_installer_150 as v150

NBT_TAG = 'v2026.12.24.150-31509936'        # the release that was looked at for this. Another one: read what changed first
MARGIN = 5 * 1024 * 1024


def _no_other_update(drive):
    """The NBT takes any UPD*.BIN it finds: ours has to be the only one."""
    others = [p.name for p in Path(drive).iterdir()
              if re.fullmatch(r'UPD.*\.BIN', p.name, re.IGNORECASE) and p.name.upper() != v150.USB_BIN]
    if others:
        raise v150.InstallError('Another update file is on this stick (%s). Use an empty stick.' % ', '.join(others))


def nbt_stick(drive, folder=None, log=print):
    """Write the install (folder: the downloaded release), or without folder the uninstall. Returns the file."""
    _no_other_update(drive)
    manifest = {}
    if folder:
        v150.payload_dir = lambda: Path(folder) / 'payload'
        manifest = v150.load_manifest()         # checks every file's SHA-256
        need = sum(len(f['data']) for f in manifest['files']) + MARGIN
        if v150.shutil.disk_usage(drive).free < need:
            raise v150.InstallError('The stick is too full: %d MB have to be free.' % (need // 1048576 + 1))
    return v150.write_usb_update(str(drive), manifest, 'auto', srm=False, action='install' if folder else 'uninstall', log=log)


# --- CIC: (address, SHA-256 as GitHub shows it, 25 December 2026). Another release: read what changed, then change both.
CIC_CARPLAY = ('https://github.com/wdijahah/bmw-cic-mmi/releases/download/2026.12.16/cic_install-2026.12.16.zip',
               '6199277b1ae6190f34f132b78c424fb382edde3bd5d58c75f1a4b37ddf956a34')
CIC_ANDROID = ('https://github.com/josemalm32/bmw-cic-androidauto/releases/download/1.1.3/AAPlugin-1.1.3.zip',
               'aa186519c56946203c95786815c6e589d07cbd34d2d445f24f9f47b7a801dc9e')
CIC_ANDROID_OFF = ('https://github.com/josemalm32/bmw-cic-androidauto/releases/download/1.1.3/AAPlugin-Uninstaller-1.1.3.zip',
                   '30640919ba3f893bd1aa49cd3b23d3381ce251be09af3196073ca10f09ade007')
START = 'copie_scr.sh'                  # what a CIC looks for on a stick
# what the owner or an earlier run leaves on the stick (names in small letters)
KEEP = re.compile(r'\.|system volume information$|\$recycle\.bin$|mfi$|cplset$|cicver$|uninstall$|(aa|cp)logs$|aadump$|aalegacy$|'
                  r'(install|instmenu|cplinstall|aainstall|aauninstall|aasettings|cicinfo|maxfps|keymap|video|driver|gps)\.txt$')


def get_zip(source, fetch, cache):
    """The project's zip, from this computer when it is here. Never one with another SHA-256."""
    address, wanted = source
    kept = Path(cache) / (wanted[:12] + '.zip')
    if kept.is_file() and hashlib.sha256(kept.read_bytes()).hexdigest() == wanted:
        return kept.read_bytes()
    data = fetch(address)
    if hashlib.sha256(data).hexdigest() != wanted:
        raise v150.InstallError('The download is not the file this app knows, so it was not used. Try again. If it stays like '
                                'this, get a newer version of this app.')
    kept.parent.mkdir(parents=True, exist_ok=True)
    kept.write_bytes(data)
    return data


def cic_stick(drive, data):
    """Unpack the zip onto the stick, START last: a stick that is not complete does nothing. Each file is read back."""
    drive, files = Path(drive), []
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for info in archive.infolist():
            parts = PurePosixPath(info.filename.replace('\\', '/')).parts
            if info.is_dir():
                continue
            if not parts or any(p in ('..', '/') or ':' in p for p in parts):
                raise v150.InstallError('The download has a file with a bad name: %s' % info.filename)
            files.append((parts, archive.read(info)))
    if not any(parts[0].lower() == START for parts, _ in files):
        raise v150.InstallError('The download is packed in a new way this app does not know.')
    ours = {parts[0].lower() for parts, _ in files}
    others = [p.name for p in drive.iterdir() if p.name.lower() not in ours and not KEEP.match(p.name.lower())]
    if others:
        raise v150.InstallError('Something else is on this stick (%s). Use an empty stick: some installs clear it.'
                                % ', '.join(sorted(others)[:4]))
    if v150.shutil.disk_usage(drive).free < sum(len(content) for _, content in files) + MARGIN:
        raise v150.InstallError('The stick is too full. Use an empty one.')
    start = drive / START
    if start.exists():
        start.unlink()
    for parts, content in sorted(files, key=lambda f: f[0][0].lower() == START):
        target = drive.joinpath(*parts)
        if parts[0].lower() == 'cplset' and target.exists():        # the owner's settings
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, 'wb') as file:
            file.write(content)
            file.flush()
            os.fsync(file.fileno())
        if target.read_bytes() != content:
            raise v150.InstallError('The stick did not keep %s in one piece. Try another stick.' % parts[-1])
    return start
