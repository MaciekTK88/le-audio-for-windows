# LE Audio for Windows

[![Tests](https://github.com/MaciekTK88/le-audio-for-windows/actions/workflows/tests.yml/badge.svg)](https://github.com/MaciekTK88/le-audio-for-windows/actions/workflows/tests.yml)
[![License: Apache 2.0](https://img.shields.io/badge/license-Apache%202.0-blue.svg)](LICENSE)
![Platform: Windows 11](https://img.shields.io/badge/platform-Windows%2011-0078d4.svg)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776ab.svg)

Play Windows audio on **Bluetooth LE Audio** headphones and earbuds (LC3
codec) with **low latency**, on PCs where Windows does not offer LE Audio.

Windows 11 only offers LE Audio when the PC's audio driver supports it (for
Intel that means Intel Smart Sound, found in some laptops). Desktop PCs with
an Intel Bluetooth card usually don't get it, so LE Audio earbuds fall back to
Bluetooth Classic (A2DP), with far more latency. This app takes over the
Bluetooth card and runs LE Audio itself, in user space, with Google's
[Bumble](https://github.com/google/bumble) Bluetooth stack.

> **Status: experimental.** Developed and tested on one PC (Intel AX211,
> Windows 11) with one pair of earbuds (Technics EAH-AZ100). It works there
> every day, but expect rough edges on other hardware. Reports are welcome.

## What it does

- **Low latency:** about 9 ms more than wired headphones on the same PC
  (measured with the same microphone for both; about 70 ms in total by our
  best estimate). Bluetooth Classic is typically far above that.
- **Tray app** that runs in the background. It connects your headphones when
  they come out of the case, plays everything Windows plays, and lets go when
  they go back. It can start with Windows.
- **Windows output switching:** switches the Windows default output to the
  headphones and back automatically.
- **Earbud buttons** control Windows media (play/pause, next, previous) via
  the standard Media Control Profile.
- **Pairing** new LE Audio headphones from the tray. Earbud pairs (CSIS sets)
  and stereo headsets are supported; several headphones can be saved.
- **Audio modes:** *Low latency* (default), *Balanced*, *Most stable*.
- **Card modes:** hand the card back to Windows' own Bluetooth (for
  Bluetooth Classic headphones, mice and so on) in a few seconds and take it
  back, without a reboot.
- **Light:** about 0.4 % of the CPU and 85 MB of memory on the test PC.

## Requirements

- Windows 11, 64-bit (tested on Windows 11 Home).
- An Intel Bluetooth card:
  - **Intel AX211** (USB ID `8087:0033`): tested, used every day.
  - **Intel AX210** (USB ID `8087:0032`) and **Intel BE200** (USB ID
    `8087:0036`): **experimental and untested.** The app accepts them and
    Bumble's firmware loader supports them, but nobody has tried them with
    this app yet. If you have one, please try it and open a *Compatibility
    report* issue, whether it works or not.
  - Exactly one of these must be present: with two, the app refuses to pick.
- LE Audio headphones or earbuds (tested: Technics EAH-AZ100).
- While the app holds the card, **Windows' own Bluetooth is off**: Bluetooth
  mice, keyboards and controllers on the same card stop working until you
  switch the card mode back.

## Known limitations

- **Playback only:** the headphones' microphone is not used yet. For voice
  chat, use another microphone.
- **One tested card model:** only the Intel AX211 has been tested; the AX210
  and BE200 are experimental (see Requirements).
- **Tested with one pair of earbuds.** Stereo headsets (both channels in one
  device) are supported in the code but have only been tested against
  simulated devices.

## Install

**With the installer (recommended):** download
`LE-Audio-for-Windows-<version>-setup.exe` from the
[latest release](https://github.com/MaciekTK88/le-audio-for-windows/releases)
and run it. It brings its own Python; nothing else needs to be installed
first. The installer is not code-signed yet, so Windows SmartScreen may say
"Windows protected your PC": *More info > Run anyway*. A setup guide in the
tray then walks you through the one-time steps: the WinUSB driver (Zadig),
Intel's firmware, a sound output and pairing. Uninstall it from *Settings >
Apps* like any other app. Details: [docs/INSTALL.md](docs/INSTALL.md).

**From source (developers):**

1. Install [Python 3.11+](https://www.python.org/) (tested with 3.13),
   [Git](https://git-scm.com/) and MinGW-w64 `gcc` (it builds liblc3).
2. Get the code and set it up (no admin rights; does not touch the card):
   ```powershell
   git clone https://github.com/MaciekTK88/le-audio-for-windows.git
   cd le-audio-for-windows
   powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
   ```
3. Put the Bluetooth card on Microsoft's WinUSB driver with Zadig, once:
   [docs/STAGE1_GUIDE.md](docs/STAGE1_GUIDE.md). Select only the device with
   USB ID **8087 0033** (AX211), or **8087 0032** (AX210) or **8087 0036**
   (BE200), both untested.
4. Download Intel's firmware (read its license first):
   `.venv\Scripts\leaudio-fetch-firmware`
5. Set up a sound output for the headphones (VB-CABLE recommended) and start
   the tray app: [docs/USAGE.md](docs/USAGE.md). Pair your headphones from the
   tray menu. Run from source, every *Card mode* switch asks for admin rights;
   only the installed app switches without a prompt (USAGE.md says why).

## Safety and undoing it

- Nothing is written to the card. Intel's firmware is loaded into its RAM at
  every start.
- No kernel driver of our own: the card runs on WinUSB, Microsoft's signed
  driver, and test signing stays off. The app is a normal user-mode program.
- To go back to normal Windows Bluetooth: tray menu > *Card mode* > *Windows
  Bluetooth*, or the manual steps in [docs/ROLLBACK.md](docs/ROLLBACK.md).

## How it works

```
Windows audio ──► sound output (e.g. VB-CABLE) ──► WASAPI loopback capture
   ──► LC3 encoder (liblc3) ──► Bumble: BAP unicast, one CIS per earbud
   ──► Intel card on WinUSB (firmware in RAM) ──► earbuds
```

The details, with measurements and the reasons behind each choice, are in
[docs/FINDINGS.md](docs/FINDINGS.md) and [docs/DECISIONS.md](docs/DECISIONS.md).

## Development

- Tests run without the card: `.venv\Scripts\python -m pytest`
- Command-line tools for experiments: `leaudio-card-info`,
  `leaudio-earbuds-info`, `leaudio-tone`, `leaudio-play`, `leaudio-latency`
  (quit the tray app first; only one program can use the card).
- Most of the code was written with [Claude Code](https://claude.com/claude-code).
  [CLAUDE.md](CLAUDE.md) and `docs/` are the notes those sessions share:
  status, tasks, findings and decisions.

## Contributing

Reports are the most useful help right now: the issue tracker has a
**compatibility report** form for your headphones and Bluetooth card, good or
bad. Code contributions are welcome too, see [CONTRIBUTING.md](CONTRIBUTING.md).
Security problems: please report them privately ([SECURITY.md](SECURITY.md)).

## License

Apache License 2.0, see [LICENSE](LICENSE). Third-party software and
trademarks: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

Bluetooth® is a registered trademark of Bluetooth SIG, Inc. This project is
not affiliated with Bluetooth SIG, Intel or Panasonic (Technics).
