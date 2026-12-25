# Taking over a new release of valinet

The app needs no update for most of valinet's releases. On **Get newest version** it asks GitHub and takes the newest release
it can install. Work is only needed when valinet's **installer** changed, because this app installs with its own copy of it
(`installer/nbt_aa_installer.py`), never with one it downloaded.

## How you notice

- The **upstream-watch** action looks every Monday, and when you start it by hand (Actions > upstream-watch > Run workflow). It
  opens one issue when there is a release the app cannot install. In a fork, GitHub keeps scheduled actions off until you turn
  them on in the Actions tab, and turns them off again after 60 days without a change in the repository.
- Or by hand: `python installer/check_upstream.py`

Until somebody does the steps below, the app goes on offering the last release it can install. Nobody gets stuck.

This only reports, on purpose. Taking over a new way to write to a car is a decision for a person who has read it.

## What to do

1. **Read what changed.** The release notes, and:

   ```
   git remote add upstream https://github.com/valinet/nbt-aacp      (once)
   git fetch upstream
   git diff HEAD upstream/main -- installer/nbt_aa_installer.py
   ```

2. **Only the hash is new, the way to install is the same?** (Texts, a fix.) Copy the file over, unchanged:
   `git checkout upstream/main -- installer/nbt_aa_installer.py`. Add its SHA-256 at the top of `INSTALLERS` in
   `installer/nbt_easy.py` and raise `NEWEST`. `test_nbt_easy.py` prints the hash and fails until it is there.
3. **It installs in another way?** Then also go through these, they are written for the way before:
   - `Stages` and the `left_...` functions in `nbt_easy.py`: what a broken cable means for the car at each moment
   - `wait_until_good`: how the app knows that the new version runs
   - `go_back` and `previous_slot`: the way back
   - `switched_off` and `install_version`: how the app sees the emergency stick, and which slot it then installs into
   - `OPTIONS`: which files the car's `boot.sh` looks for
   - `NEEDS` and the front page, if the car needs something else than before
4. **Refresh the versions owners reported** in `installer/cars.py` from valinet's `docs/COMPATIBILITY.md`, with the date in
   `SEEN`.
5. **Run all tests** (see [AGENTS.md](../../AGENTS.md)).
6. **Try it on a real car** before `NEWEST` goes up in a published version: install, restart, 2 minutes, back to previous
   version, uninstall. Then change the lines in `TESTED`.
7. **Publish** (below).

## Open: 2026.12.24.150 and later

State 25 December 2026: the app stops at **2026.12.14.48**. From .150 on:

- The installer puts most files into a waiting folder on the head unit, and a new service there moves them into place at the next
  start. The loader and its manifest are still written at once. The package still calls itself `slots`, so that word does not
  tell the two ways apart.
- It brings files for `/var/opt/sys` too, outside the two folders the older installer allows itself.
- New next to it: installing from a USB stick, and a way without coding ("SRM"). valinet calls both new, with only a few cars so
  far, and [the document about SRM](https://github.com/valinet/nbt-aacp/blob/main/docs/SRM.md) "experimental". The release notes
  also say that the last fixes were mostly tested on a PC.
- Reports of the first day: works on an F30 of 2013. One 2012 car on which SRM cannot start. One i3 of 2017 on which the check
  after the install never appeared, cause open. One F25 that lost its arrows in the head-up display.
- The author of another fork took three of its changes out again, because the screen flashed and the head unit restarted. Whether
  .150 has a fix for that is not known.
- SRM has no proven way back: the emergency stick is read by the same file whose loss would stop iDrive from starting. It also
  replaces a file that some SSH unlocks need (port 31).

Plan: take over the installer for the cable way first, test it on a car, then raise `NEWEST`. USB stick and SRM only after that,
as a choice of their own, marked experimental, and SRM not for NBT software of 2012.

## Releases of other people

The app offers valinet's releases only. Others may be added for people who know what they want, one version at a time, when all
of this is true:

1. The package has the same layout, and it comes with an `nbt_aa_installer.py` that is in `INSTALLERS`.
2. Somebody of this project read what is different from valinet's and wrote it down.
3. Repository, version **and SHA-256 are written in our code**. Never "the newest" of a repository we do not know.
4. The license allows it, and its notices are shown.
5. It is about infotainment only. Nothing that gets around a lock or a speed limit of the car.
6. It ran on a real car of ours, and the list says so.

Looked at on 25 December 2026: **none is offered yet.**

| Fork | Why not now |
|---|---|
| [JayJay3071/nbt-android-auto](https://github.com/JayJay3071/nbt-android-auto) v2026.12.14 | The closest one: same layout, same way to install. But all its releases are marked as test versions, this one was tried with CarPlay only, and it has nothing a beginner misses in valinet's .48 |
| [Metsavend/nbt-aacp](https://github.com/Metsavend/nbt-aacp) | The new way to install, no checksum file, and an option that gets around a speed lock |
| [PCichowczyc/nbt-aacp](https://github.com/PCichowczyc/nbt-aacp) | Test builds, tried on one F11 |
| [zikson/nbt-aacp](https://github.com/zikson/nbt-aacp) | Its author says it is not for other cars |
| [aurimelisprojects/nbt-wireless](https://github.com/aurimelisprojects/nbt-wireless) | An add-on, not a full package. Works only with certain versions |

## Publishing a version of the app

1. Set `VERSION` in `installer/nbt_easy.py`, update `installer/RELEASE_NOTES.md`, and `TESTED` with the same lines in
   `.github/README.md` (a test compares them).
2. Push. The **easy-installer** action tests, builds and starts the `.exe` on Windows.
3. Actions > easy-installer > Run workflow, with **draft** on. It makes a draft release with the `.exe`, the Python version and
   `SHA256SUMS.txt`. Nobody else sees a draft.
4. Read the draft, then **Publish**. Leave "Set as a pre-release" **off**, also for a beta: the download button of the front page
   points to the latest release, and GitHub leaves pre-releases out of that.
5. The app tells people who have an older version that there is a new one.
