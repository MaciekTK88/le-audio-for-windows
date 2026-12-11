# Tasks

Before starting a task, put yourself down as its owner (session name or id, and the date). When done, change the state and append the result to `FINDINGS.md`.

## Locks

| Resource | Held by | Since |
|---|---|---|
| Bluetooth card (AX211) | free (but the user's tray app `leaudio-tray` may hold it, or the card may be in Windows Bluetooth mode: ask the user first) | |

## List

| # | Task | Stage | Owner | State |
|---|---|---|---|---|
| 1 | User guide: restore point, Zadig, way back | 1 | session 0c84cf41 (2026-11-30) | done: `docs/STAGE1_GUIDE.md`, followed by the user (card on WinUSB) |
| 2 | Python environment with Bumble (venv, libusb) | 1 | session 0c84cf41 (2026-11-30) | done: `scripts/setup.ps1` |
| 3 | Download AX211 firmware from linux-firmware into `firmware/` | 1 | session 0c84cf41 (2026-11-30) | done: `leaudio-fetch-firmware`, 43 files from linux-firmware 3c804b1 |
| 4 | Script: load firmware and read card capabilities | 1 | session 0c84cf41 (2026-11-30) | done: `leaudio-card-info` PASS on the real card (with the Bumble bootloader workaround, see `FINDINGS.md`) |
| 5 | Script: pair the AZ100 and read PACS/ASCS/CSIS | 2 | session 0c84cf41 (2026-11-30) | done: `leaudio-earbuds-info`, both earbuds paired and read, latency limits in `FINDINGS.md` |
| 6 | Build liblc3 for Windows (for Python or Rust/C) | 3 | session 0c84cf41 (2026-11-30) | done: lc3py built from third_party/liblc3 by `scripts/setup.ps1` |
| 7 | Stream logic: ASE configuration, CIG with two CIS, test tone | 3 | session 0c84cf41 (2026-11-30) | done: `unicast.py` + `leaudio-tone`, tone heard on both earbuds |
| 8 | Latency measurement | 3 | session 0c84cf41 (2026-11-30) | done: `leaudio-latency`; AZ100 path 143.2 ms vs wired 124.0 ms with the same mic (+19 ms); best estimate about 80 ms absolute |
| 9 | Capture audio from Windows and send it (Python, then possibly Rust/C) | 4 | session 0c84cf41 (2026-11-30) | works: `leaudio-play` (WASAPI loopback, Python); tuned to about +9 ms over wired (RTN 2 / 8 ms, depth 1, CIG pacing); 2-minute music runs clean |
| 10 | Everyday use: tray app, auto-connect, Windows output, start with Windows | 4 | session 0c84cf41 (2026-11-30) | works: `leaudio-tray`, `docs/USAGE.md`; VB-Cable AZ100 device not installed yet |
| 11 | Card modes: LE Audio or Windows Bluetooth (Bose) from the tray | 4 | session 0c84cf41 (2026-11-30) | works both ways without reboot: `leaudio-card-mode`, tray *Card mode* |
| 12 | For other people: earbud buttons, pairing from the tray, other LE Audio headphones, audio modes | 4 | session 0c84cf41 (2026-12-01) | buttons and pairing tested on the AZ100; stereo headsets in simulation only; installer not started |
| 13 | Installer for non-developers: packaged Python + deps, Start menu, first-run guide, uninstall (`scripts/build_app.ps1`, `docs/INSTALL.md`) | 4 | session jovial-feynman-ceec89 (2026-12-01) | tested by the user (2026-12-01): install, update over it, setup guide, pairing, streaming, card modes, uninstall with clean-up; two fixes on the way (`[UninstallRun]` Check, one UI thread for Tk), see FINDINGS (needs the user, admin); `docs/INSTALL.md` |
| 14 | Publish on GitHub: README, Apache-2.0 license, third-party notices, headphones icon, addresses masked, fresh history | - | session 0c84cf41 (2026-12-01) | private repo `MaciekTK88/le-audio-for-windows` for the user's review; the user makes it public |
| 15 | Fixes from the code review (admin tasks only for a protected install, reconnect without hangs, lost bonds, pairing start, realtime hints, media control writes, ...) | - | code-review session (2026-12-01) | done in code, 156 tests pass (incl. the stream-end bug from the user's log); not yet tested on the card (list in `STATUS.md`, "Next step"); skipped: hash pins for the build (`DECISIONS.md`) |
| 16 | Release builds in CI (`.github/workflows/release.yml`: tag → draft release with installer, SHA256SUMS.txt, CHANGELOG notes) and hash pins for the bundled PyPI wheels (review B5) | - | session optimistic-aryabhata-56efed (2026-12-02) | done, merged (PR MaciekTK88/le-audio-for-windows#1); dispatch build green (installer artifact, checksum checked); no tag pushed, no release made |
| 17 | Intel AX210 (8087:0032) and BE200 (8087:0036), experimental: card found at run time, exactly one or nothing, docs and Zadig steps | - | session peaceful-sinoussi-a8029b (2026-12-02) | done, merged (PR MaciekTK88/le-audio-for-windows#2); works on the AX211 (user, 2026-12-02); untested on the new cards (nobody here has one): tester checklist in `STATUS.md` |
| 18 | Second code review: bugs and improvements (no card) | - | review session (2026-12-06) | done in code: all findings fixed, 246 tests pass (`FINDINGS.md`, "Second code review"; `DECISIONS.md` 2026-12-06); not yet tried on the card (list in `STATUS.md`, "Next step") |
| 19 | Dropouts under heavy CPU load / radio loss bursts: pacer, MMCSS, diagnostics (no card) | - | cpu-load session (2026-12-09) | done in code, 250 tests pass (`FINDINGS.md`, `DECISIONS.md` 2026-12-09); not yet tried on the card (list in `STATUS.md`, "Next step") |
| 20 | Earbud refuses at stream setup (reason 0x14): no card restarts, longer pauses, clear status (no card) | - | cpu-load session (2026-12-10) | done in code, 253 tests pass (`DECISIONS.md` 2026-12-10); the tray picks it up at its next start |
| 21 | Leave the headphones alone while a phone uses them: hold off until the PC plays sound (no card) | - | cpu-load session (2026-12-10) | done in code, 256 tests pass (`DECISIONS.md` 2026-12-10); to try with the phone (list in `STATUS.md`, "Next step") |
| 22 | Issue 3 (Vivo TWS 5 Pro, AX211: paired once, no sound): LC3 setting and audio context from the headphones' PACS, capabilities in the log (no card) | - | issue-3 session (2026-12-10) | done in code, 261 tests pass (`FINDINGS.md`, `DECISIONS.md` 2026-12-10); needs a tester with the Vivo (or other non-AZ100 headphones) and their tray log (`STATUS.md`, "Next step") |
| 23 | Connecting problems in the user's log (23:07-23:11): tray crash in `playing()` (COM double release), stream setup that waited for timeouts on a gone earbud (and Quit leaving links open), put-away earbud counted as busy (no card) | - | issue-3 session (2026-12-10) | done in code, 266 tests pass (`FINDINGS.md`, `DECISIONS.md` 2026-12-10); 2026-12-11: worked (sound 9 s after start, 75 min stream, no crash); 15 s stream end when both earbuds go into the case fixed after that, 267 tests pass, needs a tray restart; checks in `STATUS.md`, "Next step" |

Tasks 2, 3 and 6 do not touch the card and can run in parallel.
