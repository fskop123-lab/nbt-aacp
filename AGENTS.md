# For everybody who works on this repository, people and AI agents

## What this is

A fork of [valinet/nbt-aacp](https://github.com/valinet/nbt-aacp): CarPlay and Android Auto for the original BMW NBT head unit
(iDrive 4, QNX). The fork adds one thing: the **NBT Easy Installer**, a Windows app for owners who are not technicians.

- valinet's part: `src/`, `scripts/`, `config/`, `patches/`, `experiments/`, `radxa/`, `tools/`, `docs/*.md`, `README.md`, and
  most of `installer/`. Improve those at valinet's, not here.
- Our part: the files below.

| File | What |
|---|---|
| `installer/nbt_easy.py` | The app: window, download, messages. `VERSION`, `NEWEST`, `INSTALLERS`, `TESTED` are at the top |
| `installer/cars.py` | Which head unit is it, does it work. Knowledge only |
| `installer/usb_stick.py` | Sticks for installing without the cable, NBT and CIC. Pinned releases |
| `installer/nbt_aa_installer_150.py` | valinet's installer of 2026.12.24.150, unchanged, only for its USB function |
| `installer/nbt_ssh_unlock.py` | The one-time SSH step, for "Unlock SSH (first time)" |
| `installer/check_upstream.py` | For the owner: is there a release of valinet the app cannot install |
| `installer/test_*.py` | Tests, all without a car |
| `installer/build_easy_windows.ps1`, `build_easy_mac.sh`, `easy.ico` | Building the app |
| `installer/RELEASE_NOTES.md` | Text of the next release |
| `.github/workflows/easy-installer.yml` | Tests, `.exe`, draft release |
| `.github/workflows/upstream-watch.yml` | Weekly look at valinet's releases |
| `.github/README.md` | The front page. GitHub shows it instead of `README.md`, which stays valinet's |
| `docs/companion/` | [Compatibility](docs/companion/COMPATIBILITY.md), [roadmap](docs/companion/ROADMAP.md), [updating](docs/companion/UPDATING.md) |

## Rules

**This software runs in real cars. A mistake can leave somebody with a dead screen.**

1. **`installer/nbt_aa_installer.py` stays byte for byte valinet's.** It is what writes to the car. It only changes by taking over a
   newer one of his: [docs/companion/UPDATING.md](docs/companion/UPDATING.md). `test_nbt_easy.py` checks it.
2. **Do not change `installer/nbt_ssh_unlock.py`, `src/` or `scripts/`, or any command that is sent to the car,** without the
   owner's clear yes for that change.
3. **Nothing public without the owner's yes:** no push to a public branch, no release, no issue, no comment. Ask with what
   changes and where it goes. A finished task, a green test or a reminder of a tool is not a yes.
4. **Infotainment only,** on cars of the user or with the owner's permission. No ways around security locks, activation codes,
   speed locks or theft protection, and no files, keys or certificates that belong to others.
5. **Say what is proven.** "Tested" means on a real car or, for what needs no car, on real Windows. The pretend car of the tests does
   not count. `TESTED` in `nbt_easy.py` and the table of the front page say the same (a test compares them).
6. **Branches:** `main` is what people get. It may hold things not tried in a car yet, when it uses the original projects' own way
   and says so. Own experiments (a new HUD display, for example) go into `experimental`.
7. **No personal data** in code, commits, logs, pictures: VIN, names, e-mail addresses, street names, Wi-Fi names, passwords. The
   app itself must not store or send any of it either. The reply of a BMW on the network contains the VIN: keep the address only.
8. **Do not merge valinet's changes by the way.** That is a task of its own.

## How the app is made

- Python 3.8+, `tkinter`, and `paramiko` 3.x (version 4 cannot talk to the NBT any more). Nothing else.
- Work happens in a thread (`App.work`). It talks to the window only through the queue that `App.pump` empties. Never touch a
  widget from a thread.
- Everything that goes wrong becomes one short title and one text that says **what it means for the car and what to do next**
  (`Trouble`, `Stages`, the `left_...` functions). Only write what the order of the steps in `nbt_aa_installer.py` makes certain.
- A download counts only after its SHA-256 fits. Releases that need another way to install are not offered.
- Buttons that change the car are not blocked for people who know what they do. They explain and ask.
- Colors in `UI`, sizes through `px()` (sharp at 100 to 200 %), and the window must fit 1366 x 768.
- Texts for people without technical knowledge: short, the important word in bold, no jargon, no "simply".

## Working on it

```
pip install "paramiko>=3.4,<4"
cd installer
python nbt_easy.py                  the app
python test_nbt_easy.py             download, install, errors, on a pretend car
python test_nbt_ssh_unlock.py       the SSH step
python test_companion.py            car check, versions, emergency stick, texts that must agree
python test_nbt_easy_window.py      the real window, clicked through. On Linux: xvfb-run -a python test_nbt_easy_window.py
```

`test_nbt_easy_window.py` takes names of parts, to run one of them or several next to each other.

1. Run all four before and after. For a bug: first a test that shows it.
2. Changed the window? Look at it, at 100 % and at 150 %.
3. Changed what the app can do? Then `.github/README.md`, `installer/RELEASE_NOTES.md` and `installer/README.md` too.
4. Small commits that say what changes for the user. Read the whole diff once for personal data before anything goes out.

## Words

**NBT, CIC, NBT Evo**: generations of BMW head units, see [compatibility](docs/companion/COMPATIBILITY.md). **ENET cable**: OBD plug
to network plug. **Coding**: switching functions of the car with a tool like E-Sys. **Slot a / b**: the two places for a version on
the car, one of them is running. **Proven**: a version that ran for 2 minutes. **Release**: valinet's, unless "of the app".
