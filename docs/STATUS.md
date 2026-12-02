# Status

Last update: 2026-12-02

## Where we are

**2026-12-02: releases are built by CI (task 16).** A pushed tag `v<version>` builds the installer on GitHub Actions (`.github/workflows/release.yml`) and creates a draft release with `SHA256SUMS.txt` and the CHANGELOG notes; the maintainer publishes it (`docs/INSTALL.md`, "For developers"). The bundled PyPI wheels are pinned by SHA-256 (`packaging/constraints.txt`) and installed offline. Merged (PR MaciekTK88/le-audio-for-windows#1).

**2026-12-02: Intel AX210 and BE200 accepted, experimental and untested (task 17).** The app finds the present card from a fixed list (`cards.py`: AX211 8087:0033, AX210 8087:0032, BE200 8087:0036) and uses its USB ID; with none or two present it refuses. The AX211 path is unchanged (the user streamed with the PR on this PC's AX211). What a tester should check first: "Next step". Merged (PR MaciekTK88/le-audio-for-windows#2).

**2026-12-01: prepared for GitHub** (`README.md`, Apache-2.0 `LICENSE`, `THIRD_PARTY_NOTICES.md`, fresh history; see `DECISIONS.md` and `CLAUDE.md`, "The repository is public").

**2026-12-01: fixes from the code review (task 15).** Prompt-free card switching (admin scheduled tasks) only for the installed app in a folder only administrators can change; a checkout asks for admin rights on every switch (`DECISIONS.md`). Reconnecting no longer waits forever for headphones in their case (tray requests stop the wait at once), earbuds back in the case end the stream normally instead of restarting the card every third time, earbuds that lost our bond are skipped with a "pair again" message instead of restarting the card, pairing works before the sound output is set up, the streaming tweaks (priority, frozen GC) end with each stream, earbud button writes are answered at once, state files are written whole, the tray log hides most of each Bluetooth address. Not yet tested on the card: test list under "Next step".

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

- **Someone with an AX210 or BE200 (task 17), in this order:**
  1. Setup guide step 1 names the card ("Intel AX210" / "Intel BE200") and the USB ID Zadig must show (`8087 0032` / `8087 0036`); Zadig shows that ID. `leaudio-check-driver` (from source) prints `Card: Intel ... (experimental, untested)`.
  2. After Zadig: the tray log has `Intel card: mode BOOTLOADER, platform 0x37, variant 0x.., firmware ibt-....-...., secure boot ...` and the status gets past "Loading the Bluetooth card". Expected: AX210 variant 0x17 and `ibt-0041-0041`, BE200 variant 0x1C and `ibt-0291-0291`. "hardware variant not supported" or a hang there: report the line (from source, `leaudio-card-info --no-load` prints the same without loading).
  3. `leaudio-card-info` (from source): `Result: PASS` (CIS central and the ISO commands).
  4. Pairing from the tray, then sound on both earbuds; then *Low latency* for a few minutes: any dropouts, and `missed slots`/`unacked` in the log.
  5. *Card mode* > *Windows Bluetooth* and back: Windows' Bluetooth works in between, and LE Audio plays again afterwards (our firmware reloads).

- **On the card, after task 15 (the user):** first remove the old admin tasks (admin PowerShell: `Get-ScheduledTask -TaskPath '\AZ100\','\LE Audio for Windows\' -ErrorAction SilentlyContinue | Unregister-ScheduledTask -Confirm:$false`), quit the tray and start it again from the Start menu. Then:
  1. Earbuds in the case, tray "Waiting for ...": *Card mode > Windows Bluetooth* starts within about a second (before: nothing happened until an earbud came out; confirmed by the user on 2026-12-01 with the old code); from a checkout every switch shows a UAC prompt now. Same for *Pair new headphones*, *Bluetooth* off and *Quit*. Switch back to LE Audio (UAC again); both earbuds play.
  2. While both earbuds play, put them back into the case, take them out again when "Waiting for ..." shows; three times in a row. Each time the tray goes back to "Waiting for ..." within a few seconds, without "Stream failed", "Card error, restarting" or "Loading the Bluetooth card", and the log has no "no ISO link for connection handle" warnings.
  3. Only one earbud out of the case: within about 10 s the tray streams to it ("... left only (mono)").
  4. Both out: music plays; play/pause and next/previous on the earbuds work, also two quick presses.
  5. During item 2: Task Manager > Details > Base priority of pythonw.exe is High while streaming and Normal again while the earbuds are in the case.
  6. *Open log*: Bluetooth addresses appear as `XX:XX:XX:XX:..:..`.
  7. `Get-ScheduledTask -TaskPath '\AZ100\','\LE Audio for Windows\'` lists nothing.

- Installer: the user runs `LE-Audio-for-Windows-0.1.0-setup.exe` once (install, setup guide, uninstall) on this PC; then a fresh PC. Later: code signing (SmartScreen), WinUSB without Zadig (inbox `winusb.inf`, needs a card test), other Intel AX2xx cards.

- Longer listening (gaming sessions): `missed slots` should stay at 0; radio losses show as `unacked`.
- More latency: send each SDU just before its ISO event instead of right after the previous one completes (the controller queue still holds up to 7.5 ms); a lower Windows engine period (IAudioClient3, native code) to get below the 15 ms jitter buffer.
- Tray app: switch to the VB-Cable AZ100 device once installed (`device` in `state/service.json`); faster stream setup (about 7.5 s now, mostly GATT discovery on every connection).
- Rust/C only if measurements show Python adds latency or jitter (so far encode 0.1 ms per frame, sending follows the radio).
