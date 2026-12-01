# Status

Last update: 2026-11-30

## Where we are

**2026-12-01: prepared for GitHub** (`README.md`, Apache-2.0 `LICENSE`, `THIRD_PARTY_NOTICES.md`, fresh history; see `DECISIONS.md` and `CLAUDE.md`, "The repository is public").

**Stages 1 and 2 are done, and the first LE Audio stream works (2026-11-30, session 0c84cf41).**

- Stage 1: the AX211 is on WinUSB. Bumble loads `ibt-1040-0041` from linux-firmware with our bootloader workaround (`src/leaudio/intel_card.py`). The card supports CIS central.
- Stage 2: `leaudio-earbuds-info` pairs both AZ100 earbuds (LE Secure Connections, Just Works, our own static identity), reads PACS/ASCS/CSIS and probes the ASEs. Both reconnect later without pairing mode. **Latency floor: presentation delay 20 ms + max transport latency 8–15 ms (target "low latency") + 7.5 ms frame, about 35–45 ms before PC-side delay.** Details in `FINDINGS.md`, sections "AX211 on WinUSB" and "AZ100 over LE Audio from Bumble".

- Stage 3: `leaudio-tone` streams LC3 48 kHz / 7.5 ms to both earbuds over two CIS; the user heard it, a steady tone had no audible dropouts. Transport latency 12.7 ms; computed budget about 52 ms.
- **Stage 4 works (2026-11-30): `leaudio-play` plays Windows audio on both earbuds** (WASAPI loopback of "Realtek Digital Output", jitter buffer 15 ms following the radio clock). Steady state: 0 underruns, 0 drift corrections. **Measured (2026-11-30, `leaudio-latency`): about 19 ms slower than wired headphones on the PC's front jack** (143.2 vs 124.0 ms with the same webcam mic, whose own delay is about 60 ms). Best estimate of the absolute latency: about 80 ms from Windows to the ear (up to about 121 ms if the earbuds add processing beyond their 20 ms presentation delay).
- **Latency tuning (2026-11-30): about +9 ms over wired headphones** (was +19 ms), best estimate about 70 ms absolute. Sound quality unchanged (48 kHz LC3, 117 B). Defaults now RTN 2 / max transport latency 8 ms, queue depth 1, jitter buffer 15 ms; the process runs at HIGH priority with GC frozen. 60 s of music: no send gaps, one glitch from a late Windows burst, now concealed by stretching (`FINDINGS.md`).
- **Depth 1 without dropouts (2026-11-30):** the AX211 reports an SDU the earbud did not acknowledge ~11 ms late, which made the next SDU miss its slot. Both CIS are now paced together and a late completion of one earbud is not waited for (`unicast.CigPacer`). Two 2-minute music runs: 0 missed events; the user heard it as clean. `leaudio-play --trace` explains any send gap hop by hop.
- **Everyday use (2026-11-30): `leaudio-tray`** (guide: `docs/USAGE.md`). Tray icon, connects the earbuds when they leave the case, reconnects after the case, switches the Windows default output to the AZ100 device while streaming, can start with Windows. Tested on the card with Realtek Digital Output as the device; VB-Cable (the real AZ100 device) still to be installed by the user.
- **Card modes (2026-11-30):** tray menu *Card mode* switches the card between LE Audio (AZ100, our stack) and Windows Bluetooth (Bose and other devices, Windows' own toggle) in 2–7 s, no reboot, no prompt after a one-time admin setup (`leaudio-card-mode`). Tested both ways on the card; the Bose plays in Windows mode.
- **For other people (2026-12-01):** earbud buttons control Windows media (tested on the AZ100); pairing new headphones from the tray (tested: AZ100 set); several saved headphones; stereo headsets that are one device (simulation only); audio modes Low latency / Balanced / Most stable. Next big step for other users: an installer.
- **Installer (2026-12-01, task 13):** `scripts/build_app.ps1` builds `build/installer/LE-Audio-for-Windows-0.1.0-setup.exe` (24 MB: python.org's embeddable Python 3.13 + Tcl/Tk + pinned wheels incl. a prebuilt lc3py, Inno Setup, per machine in Program Files, data in `%LOCALAPPDATA%\LE Audio for Windows`). First start opens a setup guide in the tray app (Zadig explained, firmware download after Intel's licence, VB-CABLE or an existing output, pairing); uninstall offers to give the card back to Windows Bluetooth. The built app starts and quits on this PC; the installer and uninstaller themselves are not run yet (admin, the user's step). `docs/INSTALL.md`.

While the card is on WinUSB, Windows has no Bluetooth (Bose headphones included). The way back is in `ROLLBACK.md`; afterwards the AZ100 needs to be paired with Windows again once.

## Plan by stage

Each stage should answer whether it is worth going further.

1. **Card over WinUSB.** Done. Criterion met: the card works and reports CIS central support.
2. **Connection to the AZ100.** Done. Criterion met: the real lower bound is known (above), and it is worth continuing (`DECISIONS.md`).
3. **Test tone.** Set up streams to both earbuds, send an LC3 tone and measure latency.
4. **Audio from Windows.** Capture audio from Windows (e.g. VB-Cable), encode to LC3 and send it. Possibly an audio path in Rust or C.

## Next step

- Installer: the user runs `LE-Audio-for-Windows-0.1.0-setup.exe` once (install, setup guide, uninstall) on this PC; then a fresh PC. Later: code signing (SmartScreen), WinUSB without Zadig (inbox `winusb.inf`, needs a card test), other Intel AX2xx cards.

- Longer listening (gaming sessions): `missed slots` should stay at 0; radio losses show as `unacked`.
- More latency: send each SDU just before its ISO event instead of right after the previous one completes (the controller queue still holds up to 7.5 ms); a lower Windows engine period (IAudioClient3, native code) to get below the 15 ms jitter buffer.
- Tray app: switch to the VB-Cable AZ100 device once installed (`device` in `state/service.json`); faster stream setup (about 7.5 s now, mostly GATT discovery on every connection).
- Rust/C only if measurements show Python adds latency or jitter (so far encode 0.1 ms per frame, sending follows the radio).
