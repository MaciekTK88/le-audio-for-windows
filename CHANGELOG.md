# Changelog

All notable changes to this project. Versions follow
[Semantic Versioning](https://semver.org/); before 1.0, minor versions may
change how things work.

## [Unreleased]

## [0.3.0] - 2026-12-20

### Added

- Choose **Release headphones for phone** in the tray to disconnect the PC
  and pause automatic connections. Choose **Reconnect headphones** to switch
  back. The pause lasts until the app restarts.

### Changed

- After a short connection, retries wait for sustained PC audio. Continuous
  background sound can trigger only one retry. A timeout just as streaming
  starts reopens the card session while keeping the retry delay.
- Both earbuds now go through service discovery together. Balanced mode queues
  one extra 7.5 ms frame per earbud to absorb late writes.

### Fixed

- The sender encodes both channels before sending either. Stereo timing
  corrections require two fresh, matching readings and drain one frame at
  a time. When the card reports stale timing data, the app checks for a
  persistent extra queued frame and checks loss counters before correcting.
- A connection lost during handoff no longer leaves the PC streaming to
  the remaining earbud or sending a final frame to a disconnected earbud.

## [0.2.0] - 2026-12-11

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
- The Bluetooth card starts about 2 seconds faster: the app asks Windows
  for the card through SetupAPI and runs PowerShell only to explain a
  problem.
- Each Windows account gets its own pair of tasks for prompt-free card
  switching. After this update the first switch asks for admin rights once
  more, to register them.
- The log says why a stream ended (quit, earbud left, or a request from the
  tray) instead of "earbud left" for everything but Quit.

### Fixed

- Starting a stream no longer waits 30 seconds or more when an earbud leaves
  during the start, and a request from the tray (Quit too) stops the start
  at once. Quitting during a start used to leave the earbuds connected to
  the card.
- When the headphones do not answer at the start of a stream, the tray tries
  again after 5 seconds instead of 30.
- Putting both earbuds into the case at the same moment ended the stream
  only after 15 seconds; now at once.
- Headphones other than the Technics AZ100 that pair but play nothing (issue 3:
  Vivo TWS 5 Pro). The app sent every pair of headphones the AZ100's LC3
  setting (48 kHz, 7.5 ms frames). It now asks the headphones what they take
  and uses the closest setting (for example 10 ms frames, or 24 kHz), and the
  "unspecified" audio context when they do not offer "media". Headphones
  that take nothing the app can send get a clear message instead of card
  restarts. The log lists what the headphones reported, for bug reports.
- Headphones in use by a phone no longer say "connected" every few seconds.
  After two connections in a row that end quickly, the app leaves them alone
  until the PC plays sound or you click *Reconnect headphones*. An earbud
  that refuses the stream ("low resources") no longer restarts the Bluetooth
  card ("Card error, restarting").
- Sound breaking up on both earbuds when one earbud loses several packets
  in a row (more often under load): the other earbud no longer waits for
  it. The streaming threads now run at real-time (MMCSS) priority while
  streaming, like Windows' own audio, so programs running above normal
  priority cannot hold them up. The 30-second log lines also show skipped
  sends, stalls and the longest send gap.
- A card that stopped responding ("Unknown USB Device (Device Descriptor
  Request Failed)") is recognised: the tray says to restart Windows instead
  of asking about the BIOS.
- A new *Audio mode* applies whole to the next stream. Before, only the
  buffer and queue depth changed; the LC3 setting and the radio settings
  stayed those of the mode the card started with until the card restarted.
- Headphones that disconnect while pairing end that attempt with a message
  in the pairing window instead of restarting the Bluetooth card, and
  *Search again* works afterwards.
- *Card mode* and *Bluetooth* off work while the pairing window is open.
- After the setup guide downloads the firmware, the card loads at once
  instead of up to 15 seconds later.
- The tray no longer adds three internal listeners to the card session with
  every stream.
- The streaming priority and garbage-collector settings are undone when a
  stream fails while starting.

### Security

- The driver switch still touches only one device: the present card from a
  fixed list of USB IDs (`src/leaudio/cards.py`). With none or more than one
  of them present, it refuses and changes nothing.
- The uninstall clean-up, which runs with admin rights, finds the user's
  Temp folder through Windows' known folder instead of the `TEMP` variable,
  and creates its log fresh: it never writes through a file or link that
  was already there.
- The GitHub Actions workflows pin GitHub's own actions by commit instead of
  by a tag that can be moved.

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

[0.3.0]: https://github.com/MaciekTK88/le-audio-for-windows/releases/tag/v0.3.0
[0.2.0]: https://github.com/MaciekTK88/le-audio-for-windows/releases/tag/v0.2.0
[0.1.0]: https://github.com/MaciekTK88/le-audio-for-windows/releases/tag/v0.1.0
