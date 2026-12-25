**CarPlay and Android Auto on the original BMW NBT, in four steps.** An unofficial, free helper for Windows: it downloads
[valinet's nbt-aacp](https://github.com/valinet/nbt-aacp), puts it on your car and checks that it runs. All the car
software is by valinet and contributors.

## Beta: read this first

- **It changes your head unit, at your own risk.** In the worst case the screen stops working. Charge the battery first.
- **Only the original NBT (iDrive 4, about 2013-2016).** Not CIC, not NBT Evo, not EntryNav. To check: Menu > Navigation >
  OPTION > Navigation system version. The map name must have **NEXT** in it.
- Your car needs two things once, before this works: **SSH unlocked** and **REMOTE_HMI and TERMINAL_UI coded on**. The app
  explains both under "What do I need?". It cannot do the coding, and you bring your own unlock file.

## You need

- A Windows laptop
- An **ENET cable** (OBD plug to Ethernet plug). USB "K+DCAN" cables and Bluetooth or Wi-Fi OBD dongles do not work
- A good USB cable for your phone

## Start

1. Download **NBT-Easy-Installer.exe** below and open it. Windows warns because the app is not signed: More info > Run anyway.
2. Click **Get newest version** at home, on Wi-Fi.
3. In the car: ENET cable in, ignition on. Then **Find my car**, **Install**, **Restart iDrive**.
4. Leave the ignition on and do not lock the car until the app says "Ready to use".

**Something wrong?** "Back to previous version" returns to the version before. Emergency off switch: a FAT32 USB stick with a
file named `disable_aacp.txt` on it, plugged in while iDrive restarts, and nothing of this project is loaded.

Free for noncommercial use: see LICENSE and NOTICE.md. Not affiliated with BMW, Apple or Google.
