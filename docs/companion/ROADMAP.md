# Roadmap

Goal: a free, open-source app that makes the community's CarPlay and Android Auto projects usable for BMW owners who are not
technicians. State: 25 December 2026. Dates are not promised.

Rules for everything here:

- Infotainment only, on cars that are ours or whose owner said yes. Nothing that gets around a security lock of the car.
- What is experimental stays out of the normal version until it was reviewed and ran on a real car.
- The app says what is tested and what is not.

## How it is built, and how it should grow

```
 window (nbt_easy.py: App)            four steps, messages, what a mishap means for the car
   |
   +-- cars.py                        which screen is it, does it work: only knowledge, no car
   +-- release handling               which releases fit, download, SHA-256
   +-- valinet's installer            the only code that writes CarPlay / Android Auto to the car, unchanged
   +-- nbt_ssh_unlock.py              the one-time SSH step
```

One rule keeps this safe: **knowledge, download and writing to the car are separate**. For another kind of head unit:

- **One entry in `cars.py`** (exists for all kinds today) with how to recognise it.
- **One module per kind** with the same few actions: check, install, restart, go back, uninstall, collect logs. It uses that
  project's own official release and its own way to install. For a CIC that is "make a USB stick and read the report on it", with
  no cable at all, so it must not share the NBT's code for writing.
- **Off until proven**: a new kind first comes in a separate test version, marked as a pre-release.

Do not build the common frame before the second kind really comes. With one kind it would be guessing.

## Done in 1.0-beta1

- Four steps, one clear next step at any time, "Does it work in my car?", what is tested, get help
- Newest release that fits by default, older ones in a list, test versions marked, SHA-256 check, download goes on after a break
- Says after an error what it means for the car, saves logs, back to previous version, uninstall
- One `.exe`, nothing to unpack. Tells you when there is a newer version of the app
- A weekly look at valinet's releases

## Phase 1: the NBT, solid (now)

- [ ] Whole run on a real F10: connect, install, restart, back, uninstall. Then the emergency USB stick
- [ ] Publish 1.0-beta1, collect reports
- [ ] Take over valinet's new installer (2026.12.24.150 and later) for the cable way: [UPDATING.md](UPDATING.md)
- [ ] Error numbers people can search for and quote ("E12: the cable has no signal")
- [ ] German texts

## Phase 2: the NBT, simpler (needs tests in cars)

- [ ] Install from a USB stick: built (`usb_stick.py`, release 2026.12.24.150 without SRM), now try it in a car
- [ ] Without coding ("SRM"), as a marked experimental choice, not for software of 2012
- [ ] Read-only recognition of the head unit over the ENET cable, as a second check next to the owner's answer

## Phase 3: the CIC (needs research and a car)

The app writes the projects' own sticks since 25 December 2026, nobody has tried that in a car. Still open:

- [ ] Which exact CIC and software is in the test car (photo of the version page, wide or small screen)
- [ ] May the needed identity files be used at all, and does an owner have a clean way to get them? If not, the CIC stays at
      "information and links"
- [ ] Is there a tried way back when a CIC does not start any more? Today we know of none
- [ ] Do the USB dropouts have a fix

If yes to all: a separate page that checks the coding with the owner, makes the USB stick from the project's official release, and
reads the report on it afterwards.

## Phase 4: NBT Evo and EntryNav2 (information and links)

For NBT Evo the best advice for most people is BMW's own CarPlay. The community projects need SSH access that they do not provide,
and this app will not offer a way around the lock. Pointing to the right project is useful, installing is not planned.

## Later: making iDrive your own

A direction, not a promise. What was found on 25 December 2026:

| Idea | State | Note |
|---|---|---|
| Choices inside the CarPlay / Android Auto page (what the cluster and the HUD show) | Works, in the app under "Cluster and HUD" | The safest place to add more |
| Own small pages and gauges on the NBT | Other projects do it: [myNBT](https://github.com/Kammelleon/myNBT-iD4-Apps), [NBT Classic Builder](https://github.com/vertetigr/nbt-classic-builder) | They add a folder and leave BMW's files alone. A "hello" page with an uninstall would be a good first own step |
| Apps on NBT Evo | [NBT Manager](https://github.com/NBTFoundry/manager) | Changes one of BMW's start files |
| Apps on the CIC | [CIC Plugin Framework](https://github.com/josemalm32/cic-plugin-framework) | A plugin that crashes at start can keep a CIC restarting |
| Themes: colors, icons, backgrounds of BMW's own menus | NBT Evo only, no test in a car reported. Not known for NBT and CIC | Replaces BMW's files, so a mistake can stop the screen from starting. Last on the list |
| Start logo or animation | Reported for NBT Evo | Same risk |

Order if this starts: more choices in our own page, then an own small page, and BMW's files only if there is a tried way back.

## Decided against, for now

| Idea | Why |
|---|---|
| Update valinet's installer automatically | It is what writes to the car. A person reads it first. The weekly check only reports |
| Releases of other people in the list | None passed the review yet: [UPDATING.md](UPDATING.md#releases-of-other-people) |
| Include the car software in the `.exe` | Bigger, sooner out of date, and more license duties. Downloading at the click with a SHA-256 check is cleaner |
| A paid certificate against the Windows warning | About 10 US dollars a month, for private persons only in the USA and Canada, and the warning stays at first. Free signing for open source (SignPath) does not accept the PolyForm license |
| Turn on the coding for the owner | Other tools do that, and it touches other units of the car |
