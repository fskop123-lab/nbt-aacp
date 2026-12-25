# Which BMW screen do I have, and what exists for it?

State: **25 December 2026**. This field changes every week, so look at the linked project before you rely on a line here.

How sure is each statement:

- **Confirmed**: read in the project's own files, or reported by owners there
- **Reported**: one owner, a shop or a forum says so. We could not check it
- **Not known**: we looked and found nothing

Nothing on this page was tried by us on a CIC, an NBT Evo or anything newer.

## Find out which one you have

**Look at the car's own screen.** The year of the car, the size of the screen and the look of the menu are only hints: units were
swapped, and years overlap.

NBT: `Menu > Navigation > OPTION > Navigation system version`. NBT Evo: `Navigation > Settings > Position and software version`.

| Map name | Version line | Head unit | People also call it | Cars, about |
|---|---|---|---|---|
| **Next** | `NBT_O16255A` | **NBT** | iDrive 4 | 2012-2016 |
| **Premium** (reported) | | **CIC**, wide screen (8.8" or 10.2") | iDrive 3, "ID3" | 2009-2013 |
| **Move**, **Motion** (reported) | | CIC MID or CHAMP2, 6.5" screen | Navigation Business | 2009-2014 |
| **Evo** | `NBTevo_Y21432J` | **NBT Evo** | iDrive 5 and 6, some with iDrive 4 menus | 2014-2020 |
| **Route** | | EntryNav | Navigation Business | 2014-2017 |
| **Way** | | EntryNav2 | Navigation Business | from 2017 |
| **Live** | | MGU | iDrive 7 and newer | from 2018 |

"iDrive 4" alone is not enough: early NBT Evo units have those menus too. The version line tells: `NBT_` or `NBTevo_`.

In the version line, the letter is followed by the year and the week: `O16255A` is from 2016, week 25.

No navigation in the car means none of the wide-screen units: there is no project for those.

**F30/F31:** both exist. Cars with the big navigation had the CIC first and the NBT later. Most sources put the change in the
second half of 2012, for North America in the middle of 2013. They do not agree, so look at the screen.

Option codes help a little: **609** is the big navigation (CIC, NBT, NBT Evo and others), **606** the small one. 609 alone does not tell
which one.

## What exists for each

| Head unit | CarPlay / Android Auto from the community | How it gets into the car | What the owner needs first | This app |
|---|---|---|---|---|
| **NBT** | Both. 133 reports, 118 working (confirmed) | ENET cable. New since 24 December: USB stick | SSH unlocked, coding | **Yes** |
| **CIC**, wide screen | Both, weeks old, changing daily (confirmed) | USB stick in the glovebox port | Coding, and files the projects do not give out | Writes the stick, not tried by us |
| CIC MID, CHAMP2 | Not possible: no video decoder (confirmed for CIC MID) | | | No |
| **NBT Evo**, iDrive 5 and 6 | Android Auto, and extras for CarPlay. CarPlay itself comes from BMW (confirmed) | ENET cable | SSH unlocked, and normally BMW's CarPlay already working | No |
| NBT Evo with iDrive 4 menus | Not known | | | No |
| EntryNav | Not known. Requests for it were closed | | | No |
| EntryNav2 | Both (confirmed) | ENET cable once, then USB stick | SSH access | No |
| MGU | Many cars have both from BMW | | | No |
| Older: CCC, M-ASK | Not known | | | No |

### NBT

- [valinet/nbt-aacp](https://github.com/valinet/nbt-aacp), PolyForm Noncommercial with GPL-3.0 parts. The app installs this one.
- Which NBT versions work, owner by owner:
  [valinet's list](https://github.com/valinet/nbt-aacp/blob/main/docs/COMPATIBILITY.md).
- Known limits: software of 2012 has no music from the phone. Units with a version like ALB095, ALB1166 or N135675 are NBTs made
  by Alpine: they do not start with `NBT_`, are supported, and have few reports.
- What can go wrong, as owners reported it: one unit that kept restarting after several changes at once was replaced, the cause
  was never found. After coding TERMINAL_UI one owner had a black screen until it was turned off again.

### CIC

- CarPlay: [wdijahah/bmw-cic-mmi](https://github.com/wdijahah/bmw-cic-mmi), GPL-3.0 with PolyForm Noncommercial parts
- Android Auto: [josemalm32/bmw-cic-androidauto](https://github.com/josemalm32/bmw-cic-androidauto), PolyForm Noncommercial
- **Only the CIC with the wide screen** (8.8" or 10.2", option 609), called CIC HIGH there. Not the 6.5" one (606).
- **Coding first:** `REMOTE_HMI`, and `SVS` for the voice. On an F30 with the ENET cable and a coding tool.
- **CarPlay needs identity files that the project does not include or hand out.** Without them there is no CarPlay on a CIC. The
  Android Auto download comes with a certificate and key which, another author says, belong to a company. We do not give out,
  link to or help to find such files. This app writes a CIC stick only from the projects' own, unchanged
  releases, and tells the owner that the CarPlay files are missing. valinet's package for the
  NBT includes an identity for Android Auto that its [NOTICE.md](../../NOTICE.md) describes as a public test identity.
- **Each project supports certain software versions of the CIC,** not the same ones, and it changes with every release. Their pages
  have the lists.
- **F30:** software `B1107-501-1123S` is reported working by several owners of 2012 cars. Also reported: the USB port going dead
  after some minutes until the car slept (still open), and nothing happening because the coding is missing.
- **Plugging in one of these sticks is not "only looking".** The Android Auto stick installs at once. Also before anything is
  chosen, a stick can move files off the CIC. Read the project's page first.
- **The way back needs a CIC that still starts.** The projects have an uninstall stick. For a unit that does not start any more we
  found no documented repair.

### NBT Evo

- **CarPlay from BMW first:** with iDrive 5 or 6 menus a dealer or the ConnectedDrive store can often turn it on (reported).
  Whether your car can have it, and what it costs, only they can say. That is the simple and official way.
- Android Auto: [Sq00ky/Supra-iDrive6-Android-Auto](https://github.com/Sq00ky/Supra-iDrive6-Android-Auto). Its guide asks for
  CarPlay that already works, because it uses its Wi-Fi. Ways without it are in the works and less proven. BMW itself offers
  Android Auto from iDrive 7 on, we know of none for the NBT Evo.
- More CarPlay settings: [st1ng/nbtevo-carplay-advanced](https://github.com/st1ng/nbtevo-carplay-advanced). It does not turn
  CarPlay on. Some units, mostly in G-series cars, lost BMW's activation codes after an installation. The cause is not proven, and
  uninstalling does not bring the codes back.
- Both need SSH access, and neither project gives it.

### EntryNav2

- [Jiraiya43/EntryNav2-Android-Auto](https://github.com/Jiraiya43/EntryNav2-Android-Auto) and
  [oguzkarcan/EntryNav2-CarPlay](https://github.com/oguzkarcan/EntryNav2-CarPlay). Both need the unit's root access, which they do
  not provide.

### Without changing the car

[AAIdrive](https://github.com/BimmerGestalt/AAIdrive) shows notifications, music and maps of an Android phone on NBT and NBT Evo
through BMW's own app connection (cars with BMW Apps, about 2014 and newer). It is not Android Auto, and it changes nothing in the
car. Its author calls it finished, so do not expect new features.

### Another app with a similar aim

[kdrcoding/bmw-headunit-carplay](https://github.com/kdrcoding/bmw-headunit-carplay) is a free Windows app (GPL-3.0) for CIC, NBT,
NBT Evo and EntryNav2. It says itself that its steps for anything but the original NBT are not proven in a car yet.

## Cables and connections

| Connection | Good for | Not good for |
|---|---|---|
| **ENET cable** (OBD to network plug) | F-series and newer: installing on NBT, coding. The laptop gives itself an address starting with 169.254 | E-series cars |
| **USB stick** | CIC: the only way. NBT: new since 24 December 2026, few cars yet. EntryNav2: updates | Older NBT releases |
| **USB K+DCAN cable** | Coding and diagnosis, mostly of E-series cars | Installing on an NBT, and E-Sys on an F-series car. It does not replace the ENET cable |
| **Bluetooth OBD dongle** | Reading faults | Installing or coding an NBT with this app |
| **Bluetooth** | Pairing the phone, starting wireless CarPlay | Installing on an NBT |
| **Wi-Fi** | Wireless CarPlay and Android Auto, with a supported USB Wi-Fi stick on the NBT | Installing with this app |
| **"Wired to wireless" boxes** | Android Auto on the NBT, with some of them (reported) | CarPlay on the NBT: its USB port cannot change roles as they need |

A Mac works too: the Python version of the installer runs on macOS and Linux with an ENET cable and a network adapter (reported by
an owner for valinet's installer).

## Can the app find out by itself?

Only partly, and this is not built in yet:

- **In use today:** the owner's answer in *Does it work in my car?*, and after connecting over SSH the app looks for the NBT's own
  folders before it writes anything.
- **Possible, read only, not tested by us:** one diagnostic question over the ENET cable, "which software is in you?". Two
  projects publish lists of the answers for CIC, NBT and NBT Evo, but they do not agree on whether NBT and NBT Evo can be told
  apart that way. It needs one real car of each kind first.
- **Privacy:** the first answer a BMW gives on the network contains the full VIN. The app keeps only the address, and must never
  store, show or send the VIN.

Rule for any future version: it may only install when the owner's answer **and** what the unit says agree. If not, it stops.

## Where this comes from

The projects' own readmes, licenses, releases and discussions on GitHub, read on 25 December 2026. Dates of production, map names
of the CIC and BMW's option codes come from search results of shops, forums and BMW bulletins that we could not open: they are
marked "reported" or "about". Found a mistake? Tell us in
[Discussions](https://github.com/fskop123-lab/nbt-aacp/discussions).
