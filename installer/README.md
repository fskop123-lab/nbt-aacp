# NBT CarPlay / Android Auto installer

Installs CarPlay and Android Auto on an original BMW NBT (QNX, coded with REMOTE_HMI and TERMINALUI active).
Afterwards **holding BACK** on any iDrive screen opens **CarPlay / Android Auto** (there is no menu entry). The installer only needs SSH access to the NBT: IP address and root password. The password
is not stored anywhere. Its window is in German or English, following the computer's language.

## First: SSH access

The stock NBT does not accept SSH logins, so SSH has to be unlocked once:

- with **FeatureInstaller**. It can take several attempts, and the last step sometimes reports errors although SSH
  works: test the connection afterwards, e.g. `ssh root@169.254.199.99`;
- or yourself through the debug serial port: [../docs/SSH-ACCESS-SERIAL.md](../docs/SSH-ACCESS-SERIAL.md).

The root password is given in this forum thread (about the NBT Evo in the Toyota Supra):
[SSH access guide (supramkv.com)](https://www.supramkv.com/threads/ssh-access-guide-supra-nbtevo-headunit.24190/).

Unlocking SSH changes the head unit's configuration. Like everything here, you do it at your own risk.

## Use

1. Connect the laptop to the car with the ENET cable, ignition on. The NBT usually answers at `169.254.199.99`.
2. Start the installer:
   - Windows: `NBT-AndroidAuto-Installer.exe`
   - macOS: `NBT-AndroidAuto-Installer.app`; the first time open it with right-click → Open (the app is not signed).
3. Enter the IP address and the password, click **Install / Update**.
4. Restart iDrive — click **Reboot head unit** or hold the power button for about 30 s.
5. Plug in the phone: it comes up by itself at the first connection after the car starts; later hold BACK.

**Update:** run the installer of the new release the same way; settings are kept. **Uninstall** removes exactly the
two installed folders. **Save diagnostic logs** downloads the logs as a zip, e.g. for a bug report.

## Slots and the USB stick

The NBT keeps two complete versions, **slot A** and **slot B**. An install goes into the slot that is not running, so
the version you had stays next to it; the **Slot** field (`--slot a` / `--slot b` on the command line) chooses one,
e.g. to keep a version you trust in A and try new ones in B. The new slot is used from the next start of iDrive.
iDrive's **Settings > About** shows the version in each slot and which one is in use, and switches to the other one
with **Reboot and use slot B** (or A).

A newly installed slot whose start did not run 2 minutes (iDrive or the head unit went down) is taken for broken and
not started again: the other slot is started instead, or nothing when that one is empty or broken too. About shows
it. Choosing a slot again (About, installing into it) gives it another try. Reboots through the page, the installer
and `nbt_reset` do not count; resetting the head unit by hand within 2 minutes of iDrive's start does. Once a slot has
run 2 minutes, this check is over for that version: later short starts (the car woken by a door and asleep again)
do not count. Installing into the slot starts the check again.

If iDrive does not come up properly, a **USB stick** (FAT32) switches this project off without a laptop: put a file
named `disable_aacp.txt` at its root (its content does not matter; Windows Explorer, when it hides extensions, shows it
as `disable_aacp`), plug the stick into the car's USB port and restart iDrive. While the stick is in, nothing of this
project is loaded (no page, no service), whatever else is set. The stick is only looked at, never written to. Take it
out and restart: everything is as before. Take it out before you install as well: the NBT Easy Installer notices the
stick, valinet's own installer does not, and can then write over the version you have. Not tried in the car yet: whether
the NBT has mounted the stick (`/fs/usb0`) by the time iDrive loads the plugin.

## What is written to the NBT

| Folder | Content |
|---|---|
| `/var/opt/hmi/data/rw/NbtAndroidAutoRT/` | Settings files, CarPlay pairing (`carplay/`), `logs/`, `snapshots/`, the slot file `slot`, and the two slots `slot-a/` and `slot-b/`: each a complete version (the iDrive plugin and its pages, `boot.sh`, the programs, the certificates) |
| `/var/opt/hmi/data/rw/Plugins/NbtAndroidAuto/` | The small loader iDrive loads, which loads the plugin of a slot, and its manifest |

Every file is written as `.tmp` first, read back, compared byte by byte and only then renamed. The slot being written
is marked first and only named in the slot file once it is complete, so a lost connection never leaves a half
version in use; the loader and the manifest are swapped in together. No other system file is changed. In memory only,
gone at the next reboot: the loader's link `/fs/ram3/nbt-aa-slot` to the running slot; at every boot `boot.sh` links the CarPlay call library as the car's
hands-free engine's `/opt/speech/lib/liba2i_client.so` (process manager link, docs/CARPLAY.md; only with "Maintain
Bluetooth" ticked in iDrive's Advanced settings, unticked by default since 2026-12-03), and the service keeps
its state in `/fs/ram3` and `/dev/shmem`. After **Uninstall**, reboot the head unit: the hands-free engine keeps the
library loaded until then (it only passes the car's audio through while no CarPlay call runs).

## Without the app (Windows, macOS, Linux)

```
pip3 install "paramiko>=3.4,<4"
python3 nbt_aa_installer.py
python3 nbt_aa_installer.py --cli install
```

The first line installs paramiko (version 4 no longer supports the NBT's old `ssh-rsa`), the second opens the window,
the third installs from the terminal (`--slot a` / `--slot b` the slot);
`--cli reboot` reboots the head unit (over SSH via `nbt_reset`, clearing the running slot's `unproven` mark; if no password is given or `nbt_reset` is not installed yet, it falls back to a direct HSFZ UDS 11 01 reset over ENET). The `payload/` folder must be next to the script.

## For developers

- `python installer/make_payload.py [version]` collects the build's files into `installer/payload/`, with
  `manifest.json` (SHA-256 per file): `slot/` the files of a slot (target `{slot}/<name>`), `plugin/` the loader and
  the manifest, `rt/` the files both slots share. The folder is not checked in.
- The package version, which the installer writes into the slot (`version`) and Settings > About shows, is named as
  the GitHub builds name it: `2026.12.07.17-b345a1ff` there (UTC date, run number, 8 characters of the commit),
  `2026.12.07-b345a1ff` from a build here; then `+CLEAN` when the working tree had no change and the commit is on
  GitHub, else `+DIRTY` (modified or new files, or commits not pushed yet). `make_payload.py` without a version
  makes it so; `build_all.py` makes it before it builds.
- `installer/build_windows.ps1` builds the Windows .exe, `installer/build_mac.sh` the app on a Mac.
- For tests in a QNX VM there are hidden options `--key <ssh-key>` and `--root <test folder>`, which install below a
  test folder instead of the system.

## The Easy Installer (beginner, one window)

`nbt_easy.py` is an unofficial, simpler front end for people who just want CarPlay without the command line. One window,
four steps: **Download** (gets valinet's newest official release this app can install and checks its SHA-256), **Connect**,
**Install**, **Restart**. Around them: does it work in my car, cluster/HUD options, back to the previous version, save logs,
uninstall, get help. What goes to the car goes through `nbt_aa_installer.py` and its safety check, so it changes nothing outside
the project's two folders. The one exception is separate: **Unlock SSH (first time)**, below, stores a setting of the head unit
itself. The app builds no car software and bundles none.

What is tested in a car and what is not: `TESTED` in `nbt_easy.py`, in the app under "What do I need?", and on the
[front page](https://github.com/fskop123-lab/nbt-aacp).

It installs with its own copy of `nbt_aa_installer.py`, never with the one in the download. Releases that need another way to
install (`NEWEST`) are not offered. When one comes with a version of that file the app does not know (`INSTALLERS`), it says so and
asks before it installs. What to do when valinet changes his installer: [../docs/companion/UPDATING.md](../docs/companion/UPDATING.md).

A download that breaks off goes on from where it was, by itself or at the next click; what is there is in
`<tag>.<checksum>.download` next to the versions until it is complete and checked. When a step on the car goes wrong, the
app says what that means for the car (`Stages` and the `left_...` functions in `nbt_easy.py`): only what the order of the
steps in `nbt_aa_installer.py` makes certain, so read those again after merging a new one. `test_lost` pulls the cable at
each stage and restarts the pretend car to see whether it was true.

Run it: `pip install "paramiko>=3.4,<4"` then `python nbt_easy.py`. The **easy-installer** GitHub Action
(`.github/workflows/easy-installer.yml`) tests it, builds the Windows `.exe` (one file, nothing to unpack) and a Python zip,
starts the `.exe` once on Windows, and attaches both to the run. No QNX toolchain or secrets needed, so it runs on a fork. To
build locally: `installer/build_easy_windows.ps1` (Windows) or `installer/build_easy_mac.sh` (macOS). `LICENSE` and `NOTICE.md`
go with the app, because the license asks for it: they are inside the `.exe` under "License and credits".

Working on it, with the tests: [../AGENTS.md](../AGENTS.md).

### Unlock SSH (first time, one button)

A stock NBT answers no SSH login, and **this app cannot pick that lock**. Some units are already unlocked — the wizard
checks first and tells you if you can skip it. Otherwise the **Unlock SSH (first time)** button walks through the
documented no-open-unit USB method (as deathwalker80/nbt-companion-classic and others do it):

1. You get the unlock file: a small `UPDxxxxx.bin`. Make it **free** with **HU Tool** (`Patching > NBT-SSH > Generate`),
   or bring one you trust. **This app does not make or contain that file; you bring your own.** A wrong or broken `.bin`
   is the main brick risk, so the app sanity-checks it (size, and that it is a binary unlock file, not a photo, an
   archive or a renamed `.bin.txt`) before it ever reaches the car — but it cannot prove a file is the *right* one.
2. The app copies it onto an empty FAT32 stick, named `UPD` + 5 digits, and reads it back. Eject the stick before you
   pull it out: a half-written file is a broken one.
3. In the car: stick in, `Settings > Software update > Update software`. It ends with an error — that is expected.
4. The app restarts the head unit over the ENET cable (this works with no SSH yet). A few minutes later SSH answers on
   port 31. If it does not, leave the stick in with ignition on, wait 30–40 min undisturbed, then **Find SSH** again.
5. The app runs the head unit's own `sysetshell` to set and store `SYS_DEBUG=0x01` (the same key the serial method sets,
   see [../docs/SSH-ACCESS-SERIAL.md](../docs/SSH-ACCESS-SERIAL.md)), so SSH stays open (then on port 22) after the stick
   comes out. It then starts `sysetshell` again and reads the value back; without that it does not call it done. Keep the
   stick until you have connected once after a restart. Step 5 only keeps open an SSH that step 4 opened; it unlocks
   nothing by itself.

Afterwards BMW diagnostics (ISTA) logs a harmless "accessed without authorisation" fault; it is reversible. The
command-line form is `python nbt_ssh_unlock.py steps` (and `stick`, `find`, `permanent`, `revert`).

**Other ways to get that first shell** (not built into this app): a free unlock over the **OBD/ENET** cable exists but is
experimental and unofficial — valinet is adding supported OBD unlock upstream, so it is better to wait for that than to
ship an unverified exploit; the **serial port** method is free but means opening the unit
([../docs/SSH-ACCESS-SERIAL.md](../docs/SSH-ACCESS-SERIAL.md)); **FeatureInstaller** works but is **paid** (a feature
code, not an FSC). The default NBT root password is often `ts&SK412`.
