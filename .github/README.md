# NBT Easy Installer

**Apple CarPlay and Android Auto on the original BMW NBT screen, with a few clicks.** A free Windows app that downloads the
community's software, puts it on your car and checks that it runs. No command line.

### [⬇ Download NBT-Easy-Installer.exe](https://github.com/fskop123-lab/nbt-aacp/releases/latest/download/NBT-Easy-Installer.exe)

One file, nothing to unpack or install. [All versions, checksums and notes](https://github.com/fskop123-lab/nbt-aacp/releases)

<img src="/docs/companion/images/app.png" width="760" alt="The window of the app: Download, Connect, Install and Restart as four steps on the left, what to do now on the right">

> [!WARNING]
> **This is a beta and it changes your head unit, at your own risk.** In the worst case the screen stops working. Use it only
> on a car that is yours or whose owner said yes. See [what is tested](#what-is-tested) before you start.

## Does it work in my car?

Look on the iDrive screen: **Menu > Navigation > OPTION > Navigation system version**.

| You see | Your screen is | This app |
|---|---|---|
| **NEXT** in the map name, a line that starts with **NBT_** | NBT (iDrive 4, about 2012-2016) | ✅ made for it |
| **PREMIUM** in the map name | CIC (iDrive 3, about 2009-2013) | 🧪 with a USB stick only, not tried by us yet |
| **EVO** in the map name, or **NBTevo_** | NBT Evo (iDrive 5 and 6, about 2014-2020) | ❌ no |
| Anything else | Another head unit | ❌ no |

The app has the same check: click **Does it work in my car?** and type what you see. The year of the car alone does not tell.
More about each kind, and what exists for it: [Compatibility](/docs/companion/COMPATIBILITY.md).

## What you need

- A Windows laptop
- An empty **USB stick** (FAT32, 32 GB or less). Or, for the NBT, an **ENET cable** (OBD plug on one end, network plug on the
  other). USB "K+DCAN" cables, Bluetooth and Wi-Fi OBD dongles do
  not work
- A USB cable for the phone that carries data
- Once per car: **REMOTE_HMI** and **TERMINAL_UI** turned on in the coding. For the cable also
  **SSH unlocked**. The app cannot do the coding

## With a USB stick (easiest)

1. Open the app and click **Install with a USB stick**. Windows warns because the app is not signed: *More info > Run anyway*.
2. Choose your screen and the stick. The app downloads the software, writes the stick and checks it.
3. Do in the car what the window says.

NBT software by valinet, CIC software by [wdijahah](https://github.com/wdijahah/bmw-cic-mmi) (CarPlay) and
[josemalm32](https://github.com/josemalm32/bmw-cic-androidauto) (Android Auto), each downloaded from their own page. CarPlay on a
CIC needs two Apple identity files that nobody here provides.

## With an ENET cable (NBT, more checks)

1. **Download**, at home on Wi-Fi: open the app and click **Get newest version**. Windows warns because the app is not signed:
   *More info > Run anyway*.
2. **Connect**, in the car: ENET cable in, ignition on, battery well charged. Click **Find my car**.
3. **Install.**
4. **Restart.** Leave the ignition on until the app says **Ready to use**. Then plug in the phone, or hold **BACK**.

## What is tested

| | |
|---|---|
| CarPlay and Android Auto on the original NBT | Reported by owners |
| Download, check and choice of versions, on Windows | Tested |
| Connect, install, restart and the 2-minute check with this app | Not on a real car yet |
| Back to previous version, uninstall and save logs with this app | Not on a real car yet |
| Unlock SSH with this app | Not on a real car yet |
| Emergency USB stick | Not on a real car yet |
| Install with a USB stick, NBT and CIC | Not on a real car yet |

"Reported by owners" means valinet's own installer: [133 reports, 118 of them working](https://github.com/valinet/nbt-aacp/blob/main/docs/COMPATIBILITY.md)
(24 December 2026). Everything is also tried on a pretend car before each version of the app.

## If something goes wrong

- The cable came out, or the app shows an error: it tells you what that means for the car and what to do next. Do not restart
  the car's screen before you have read it.
- A new version does not start properly: at the next start the car uses the version before, if there is one. You can also click
  **Back to previous version**.
- You want it gone: **Uninstall** removes the two folders it made.

## Help

- Ask in [Discussions](https://github.com/fskop123-lab/nbt-aacp/discussions). In the app, **Get help** copies the details to
  paste there. Never post your VIN, or a photo with your number plate on it.
- Known problems of CarPlay and Android Auto in the car (sound, wireless, cluster):
  [valinet's guide](https://github.com/valinet/nbt-aacp#troubleshooting)

## Who made this

All the software in an NBT is by **[valinet and contributors](https://github.com/valinet/nbt-aacp)**, based on
[JayJay3071's nbt-android-auto](https://github.com/JayJay3071/nbt-android-auto) and
[nanaisu's NBT-AAD](https://github.com/Sq00ky/Supra-iDrive6-Android-Auto). This is an unofficial fork of it that adds the app.
Their [readme](/README.md) is still here.

Free for noncommercial use: [PolyForm Noncommercial 1.0.0](/LICENSE), with parts under [GPL-3.0](/LICENSE-GPL-3.0.txt), see
[NOTICE.md](/NOTICE.md). Not for sale. Not affiliated with BMW, Apple or Google.

**For developers:** [AGENTS.md](/AGENTS.md) (start here, also for AI agents), [roadmap](/docs/companion/ROADMAP.md),
[how to take over a new release of valinet](/docs/companion/UPDATING.md), [about the app](/installer/README.md).
