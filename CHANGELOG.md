# Changelog

All notable changes to this project. Versions follow
[Semantic Versioning](https://semver.org/); before 1.0, minor versions may
change how things work.

## [Unreleased]

### Added

- **Intel AX210 (USB `8087:0032`) and BE200 (`8087:0036`), experimental and
  untested.** The app finds the present card at run time and uses its USB ID
  for opening it, for the driver switch and in the setup guide's Zadig step.
  Nobody has tried these two cards with the app yet; reports are welcome.
  The AX211 works exactly as before.
- Release installers are built by GitHub Actions from a tag, with
  `SHA256SUMS.txt`; the bundled PyPI wheels are pinned by SHA-256.

### Changed

- A left click on the tray icon shows the status as a notification instead
  of turning Bluetooth on or off (one click right after a card switch used
  to stop the stream). Bluetooth on/off is in the tray menu.
- After Windows Bluetooth mode the card keeps the firmware Intel's driver
  loaded until the next PC start. Restarting the card to load ours once
  left it unresponsive until Windows restarted.

### Fixed

- A card that stopped responding ("Unknown USB Device (Device Descriptor
  Request Failed)") is recognised: the tray says to restart Windows instead
  of asking about the BIOS.

### Security

- The driver switch still touches only one device: the present card from a
  fixed list of USB IDs (`src/leaudio/cards.py`). With none or more than one
  of them present, it refuses and changes nothing.

## [0.1.0] - 2026-12-01

First public preview. **Experimental:** developed and tested on one PC (Intel
AX211, Windows 11) with one pair of earbuds (Technics EAH-AZ100).

### Added

- **Low-latency LE Audio playback** of everything Windows plays: WASAPI
  loopback capture, LC3 at 48 kHz with 7.5 ms frames (Google's liblc3), BAP
  unicast to both earbuds of a pair (one CIS each) or to a stereo headset,
  through Google's Bumble stack on the Intel card (WinUSB, firmware in RAM).
  Measured: about 9 ms more than wired headphones on the same PC.
- **Audio modes:** *Low latency* (default), *Balanced* (the headphones'
  preferred settings) and *Most stable* (more retransmissions and buffer).
- **Tray app:** connects the headphones when they come out of the case and
  lets go when they go back, starts with Windows if you want, switches the
  Windows default output to the headphones and back, shows the state in a
  coloured headphones icon.
- **Earbud buttons** (play/pause, next, previous) control Windows media
  through the Media Control Profile.
- **Pairing from the tray** (LE Secure Connections), earbud sets found by
  their set identity (CSIS); several headphones can be saved, the first that
  shows up plays.
- **Card modes:** give the card back to Windows' own Bluetooth (for
  Bluetooth Classic headphones, mice, phones) and take it back, in about 1-3 s
  and without a reboot. Paired Windows devices stay set up. If a Bluetooth
  device is in use, the switch changes nothing and says what to stop.
- **Setup guide** in the tray for the one-time steps (Zadig, Intel's
  firmware, a sound output, pairing), Start menu entry and desktop shortcut.
- **Windows installer** (`LE-Audio-for-Windows-0.1.0-setup.exe`, attached to
  the release): brings its own Python, installs per machine in Program Files,
  updates in place, and uninstalls from *Settings > Apps* (it offers to give
  the card back to Windows Bluetooth and to delete your data). Tested on the
  developer's PC: install, update over an existing install, uninstall. Not
  code-signed yet. Built with `scripts/build_app.ps1` (Inno Setup).
- **Command-line tools** for experiments: `leaudio-card-info`,
  `leaudio-earbuds-info`, `leaudio-tone`, `leaudio-play`, `leaudio-latency`,
  `leaudio-card-mode`.

### Security

- No kernel driver of our own; nothing is written to the card.
- Admin rights only for the driver switch (UAC). Switching without a prompt
  is set up only for an installed copy whose folder only administrators can
  change.

### Known limitations

- Playback only: the headphones' microphone is not used yet.
- Only the Intel AX211 (USB `8087:0033`) is supported so far.
- Stereo headsets have only been tested against simulated devices.
- While the app holds the card, Windows' own Bluetooth is off.

[0.1.0]: https://github.com/MaciekTK88/le-audio-for-windows/releases/tag/v0.1.0
