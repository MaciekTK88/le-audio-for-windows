# Decisions

Append new ones at the end, with a date and a reason.

## 2026-11-30: No custom kernel driver

A kernel driver needs Microsoft's signature or test mode with Secure Boot off. Test mode breaks games with anti-cheat. Every bug is a blue screen. Instead the card moves to WinUSB and everything runs as a normal program.

## 2026-11-30: Bumble as the Bluetooth software

It supports the AX211 and WinUSB and has LE Audio building blocks. BTstack was rejected (see `FINDINGS.md`).

## 2026-11-30: Control in Python, audio possibly in Rust or C

Pairing, connecting and stream setup happen once, so they can be in Python. If Python cannot send frames every 10 ms evenly enough, the audio path moves to a separate Rust or C program. That program holds the USB card, sends the audio packets itself and relays the rest to Bumble over a local connection (Bumble supports a TCP transport). The Rust-or-C decision comes after the stage 3 measurements.

## 2026-11-30: Stages 1 and 2 first

Both are the same whatever the audio path is written in. Stage 2 gives the earbuds' real minimum latency. Whether the project makes sense for gaming depends on it.

## 2026-11-30: Everything in English

The user asked to switch the project from Polish to English: code, comments, docs and messages to the user.

## 2026-11-30: Our own firmware download instead of `bumble-intel-fw-download`

Bumble's tool fails on names that are WHENCE links (see `FINDINGS.md`). `az100-fetch-firmware` reads WHENCE, pins one linux-firmware commit and records SHA-256 in `firmware/MANIFEST.json`.

## 2026-11-30: Bumble from a local clone at a pinned commit

`scripts/setup.ps1` clones Bumble into `third_party/bumble` at c58b8f6 and installs it with `pip install -e`. The code we read and the code we run are the same, and we can patch Bumble locally if LE Audio needs it.

## 2026-11-30: Restore point before Zadig is optional

Replaces "the user creates a restore point" in the stage 1 plan (`STATUS.md`). C: has only 3.6 GB free, and a restore point grows with every change after it. It is not needed to undo the driver switch: the Intel driver package stays in the driver store (`oem197.inf`), and `ROLLBACK.md` restores it through Device Manager. Zadig does not touch anything else in the system.

## 2026-11-30: Work around Bumble's bootloader bulk-event bug in our code

Firmware loading needs the workaround described in `FINDINGS.md`. It lives in `src/az100/intel_card.py` (in git) instead of a local edit in `third_party/bumble` (not in git), so every session and clone gets it. Later stages should use `intel_card.make_driver` as the `Host.reset` driver factory, so firmware loads after every restart. Drop the workaround if Bumble fixes the bug upstream.

## 2026-11-30: Stage 2 result: go on to stage 3

The AZ100 asks for at least 20 ms presentation delay and, with target latency "low latency", 8–15 ms max transport latency (see `FINDINGS.md`). The floor is about 35–45 ms before PC-side delay, against an estimated 150–250 ms over Bluetooth Classic today. Worth continuing. Stage 3 uses target latency "low latency" and 7.5 ms frames; 32 kHz (RTN 2, 8 ms) vs 48 kHz (RTN 5, 15 ms) is decided by measurement.

## 2026-11-30: Our own LE identity, not the card's public address

We pair and connect as a static random address with our own IRK (`state/identity.json`), with `identity_address_type=RANDOM`. Windows uses the card's public address, so both can stay bonded with the earbuds (up to 4 LE Audio devices) and switching between them does not need re-pairing each time.

## 2026-11-30: Stage 4 captures Windows audio with WASAPI loopback (no driver)

`az100-play` records a Windows output device in loopback with PyAudioWPatch. Recommended device: "Realtek Digital Output" (S/PDIF), unmuted, nothing plugged in. Windows (games) play to it and the earbuds get it, and its volume slider is the earbud volume. No virtual audio driver needs installing (VB-Cable would add one more buffer, about 10 ms). Clock drift between Windows audio and the radio is handled by `capture.FrameReader` (jitter buffer near a target, one-to-three-sample linear stretch per 7.5 ms frame). If loopback turns out to add too much latency or jitter, the fallbacks are VB-Cable or a native WASAPI capture in Rust/C.

## 2026-11-30: Default QoS RTN 2 / max transport latency 8 ms (replaces "earbuds' QoS preference" in unicast.open_session's use)

The earbuds ask for RTN 5 / 15 ms at 48 kHz (transport latency 12.7 ms). RTN 2 / 8 ms gives 5.2 ms with about the same loss (right earbud 1–2 % flushed in every setting, inaudible so far), so the tools default to it (`--rtn 0 --max-transport-latency-ms 0` restores the earbuds' preference). Sound quality is unchanged: 48_5 stays (the user wants nothing below normal AAC; 32 kHz settings are ruled out). The jitter buffer stays at 15 ms (Windows' 10 ms period makes smaller values underrun).

## 2026-11-30: Queue depth 1 by default; stretch a slightly short ring instead of cutting to silence

`--depth` defaults to 1 (was 2) for `az100-tone`, `az100-play` and `az100-latency`: one SDU interval less latency (6.6 ms measured), clean with the realtime hints (run 3 in `FINDINGS.md`). `--depth 2` remains for a busy PC. The one glitch the user heard in that run was a late Windows burst (not depth 1), so `capture.FrameReader` now stretches a ring up to a quarter frame short instead of padding it with zeros and priming again. The jitter buffer target stays at 15 ms.

## 2026-11-30: Pace both CIS together and do not wait for a late completion of one earbud

`az100-play` waits for room on both CIS with `unicast.CigPacer`. Once one CIS's completion is in, the other gets 1.5 ms (`--cis-grace-ms`), then the SDU goes out anyway, at most one SDU over the queue depth. The AX211 reports the completion of an SDU the earbud did not acknowledge ~11 ms late (`FINDINGS.md`); this keeps queue depth 1 (6.6 ms less latency than depth 2) free of the dropouts that caused. Rejected: a deadline from our own timer (it fought the completions' jitter), and depth 2 (it also avoids them, but costs 7.5 ms).

## 2026-11-30: Everyday use through a tray app, with VB-Cable as the "AZ100" sound output

`az100-tray` (windowless, started from the user's Startup folder when "Start with Windows" is ticked) keeps the card loaded, connects the earbuds when they leave the case, streams the "AZ100" playback device and makes it the Windows default output while streaming (back afterwards; optional). The AZ100 device is VB-Cable's "CABLE Input", renamed, captured with WASAPI loopback: no extra latency against any other output, and it replaces the "Realtek Digital Output" stand-in from stage 4. Rejected: renaming Realtek Digital Output (the user wants a dedicated device); our own virtual audio driver (a kernel driver needs Microsoft attestation signing with an EV certificate, or test-signing mode, which needs Secure Boot off and is refused by game anti-cheat systems; months of work for the same behaviour). Revisit a driver only for things VB-Cable cannot do: hiding the device while the earbuds are away, or a shorter engine period.

## 2026-11-30: The Bose through a card mode switch, not through our own A2DP

The user wants the AZ100 (LE Audio) and the AAC-only Bose QC headphones on the one AX211, one at a time, and no second adapter. The tray switches the card's driver: **LE Audio** (WinUSB, our stack, `az100-tray`) or **Windows Bluetooth** (Intel's driver: the Bose with AAC, its microphone, A/V sync, Windows' own Bluetooth toggle, other devices). `card_mode.py`: LE Audio by DiInstallDevice of the libwdi package; Windows by uninstalling the device entry and scanning, so Windows installs its best-ranked (Intel) driver, as `ROLLBACK.md` does by hand. Only USB 8087:0033 and only those two kinds of package are accepted. A one-time UAC prompt registers two scheduled tasks for prompt-free switches. (Replaced 2026-12-01: only the installed app in a protected folder gets those tasks, see "Prompt-free card switching only for a protected install".) Rejected: A2DP inside our app (no microphone, no lip-sync compensation, ffmpeg AAC, days of work); a second USB adapter (not wanted by the user); native LE Audio (needs Intel Smart Sound, which this i7-14700K desktop does not have). The native Bluetooth toggle cannot show our stack (third-party radio managers are no longer supported); the tray has its own on/off for LE Audio mode.

## 2026-12-01: Usable by other people with other LE Audio headphones

- Earbud buttons go to Windows' current media session through WinRT's media transport controls (the API behind the media flyout), not synthetic media keys: no input injection (anti-cheat friendly) and the real playing/paused state for the earbuds. Media keys remain the fallback without WinRT.
- Pairing from the tray (scan, pick, pair, find set members by RSI) replaces `az100-earbuds-info` for users; several saved headphones, the first that shows up is used.
- Stereo headsets: plan the streams from PACS (channel counts, locations) and the number of sink ASEs, as BAP allows, instead of assuming one channel per earbud.
- Audio modes are about latency versus dropouts (the LC3 bitrate is capped by the headphones), so the third mode is "Most stable", not "Best quality".
- Not done (yet): a one-click installer (today: Python, a C compiler for LC3, Zadig, optional VB-Cable), Bluetooth adapters other than Intel AX2xx, phone-call controls and the microphone (would need TBS/CCP and a source stream).

## 2026-12-01: The app is called "LE Audio for Windows"

It works with LE Audio headphones in general, not only the AZ100, so the user renamed it. Python package `az100` -> `leaudio`, commands `az100-*` -> `leaudio-*` (`leaudio-tray`, `leaudio-play`, `leaudio-card-mode`, ...), project `le-audio-for-windows`, Startup shortcut "LE Audio for Windows.lnk" (an old "AZ100 LE Audio.lnk" is moved over when the tray starts), scheduled tasks under `\LE Audio for Windows\` (the old `\AZ100\` tasks are removed by the one-time admin setup, which the next card-mode switch asks for). State in `state/` and logs in `reports/` keep their places. Older entries in FINDINGS and DECISIONS keep the old command names as they were run. The repository folder is still `az100-le-audio`.

## 2026-12-01: Installer: python.org's embeddable Python + pinned wheels + Inno Setup, per machine

For people who are not developers (task 13, `docs/INSTALL.md`). `scripts/build_app.ps1` assembles `build/app/LE Audio for Windows/` and Inno Setup packs it into `LE-Audio-for-Windows-<version>-setup.exe`.

- **Embeddable Python, not PyInstaller.** The official embeddable zip (3.13.14, same minor version as `.venv`) with python.exe, pythonw.exe and the stdlib DLLs signed by the PSF; Tcl/Tk from python.org's `tcltk.msi` for the tkinter windows; packages installed with pip `--target` from wheels only (versions in `packaging/constraints.txt`, Bumble and lc3py built from the pinned commits; lc3py's wheel is prebuilt, so users need no compiler). Reasons: PyInstaller's unsigned bootloader exes are a common antivirus false positive, which would hit exactly the users this is for; the app runs the same `python -m leaudio.tray` / `-m leaudio.card_mode` as in development, so the elevated card-mode switch, autostart and Bumble's dynamic imports need no frozen-app special cases; nothing to discover with hooks. Cost: no custom .exe (shortcuts start `pythonw.exe -m leaudio.tray` with the app icon; Task Manager shows "pythonw.exe"), and Tcl/Tk is added by hand.
- **No `import site` in `python313._pth`.** In `._pth` mode Python ignores PYTHONPATH and the registry, but `import site` would still add the user's `%APPDATA%\Python\Python313\site-packages` (measured: `site.ENABLE_USER_SITE` stays True). The paths are listed in the `._pth` instead. Bytecode is precompiled (`unchecked-hash`), because this Python never writes any.
- **Per machine in Program Files (one UAC prompt), data per user in `%LOCALAPPDATA%\LE Audio for Windows`.** The card-mode scheduled tasks run the app's Python with highest privileges on demand; in a user-writable folder (per-user install, or `.venv` in a checkout) any program running as the user could change that code and get admin rights without a prompt. `leaudio.paths` finds the packaged app by `leaudio-app.json` next to python.exe; a checkout keeps `firmware/`, `reports/`, `state/` in the repository. `card_mode.tasks_installed()` now only counts tasks that run this copy's Python, so a checkout and the packaged app do not use each other's tasks.
- **Inno Setup** (free, small scripts, per-machine or per-user installs, uninstaller registered in Settings > Apps), fetched by the build into `third_party/innosetup` in portable mode (pinned 7.1.1, SHA-256 = GitHub's digest, signature checked). Rejected: a plain zip (no Start menu entry, no uninstaller, and users would unpack it somewhere user-writable, see above); MSI/WiX (much more work for the same result).
- **First-run guide in the tray (`setup_window.py`) instead of installer pages.** It checks each step live and stays reachable from the tray menu: Zadig (explained, the user's own admin step, with the 8087/0033 check spelled out), Intel's firmware (download from linux-firmware at the pinned commit only after the user has read Intel's licence; no git needed any more), a playback device (VB-CABLE, or any existing output picked from a list, so VB-CABLE is really optional now), pairing. Not done: installing WinUSB without Zadig (e.g. Windows' inbox `winusb.inf` through SetupAPI, which would avoid Zadig's self-signed root certificate): possible, but needs testing on the card.
- **Uninstall cleans up after asking:** quits the tray, offers to give the card back to Windows Bluetooth (default yes; silent uninstall does it), removes the scheduled tasks and the user's shortcuts to this install, offers to delete the user's data (default no). Zadig's driver package and certificate and VB-CABLE stay; `INSTALL.md` says how to remove them.
- numpy moved to the optional extra `tools` (only `leaudio-latency` uses it); `scripts/setup.ps1` installs `[test,tools]`.

## 2026-12-01: Publish on GitHub, Apache-2.0, fresh history

The user wants other people to be able to use the app. Decisions:
- License Apache-2.0, the same as Bumble and liblc3 (it has a patent grant). Dependencies and their licenses are in `THIRD_PARTY_NOTICES.md`; the LGPL parts (pystray, python-libusb1, libusb) stay separate, replaceable files. Intel's firmware, VB-CABLE and Zadig are not distributed: the user downloads them.
- The old history contained the user's e-mail address and the Bluetooth addresses of their devices, so the public repository starts with one fresh commit. The old history stays in the local branch `private-history`. Addresses in tracked files are placeholders now.
- The icon shows headphones instead of the Bluetooth logo (a Bluetooth SIG trademark).
- AX210 and BE200 support is left for later: Bumble supports both, but they are untested, and the code that picks the card would conflict with the unmerged installer branch. **Replaced 2026-12-02** ("AX210 and BE200 accepted, experimental", below).
- The repository starts private, for the user's review; the user makes it public.

## 2026-12-01: Prompt-free card switching only for a protected install (replaces the task part of "The Bose through a card mode switch")

From the code review (task 15). The scheduled tasks run Python with admin rights, and anyone can start them. Registered for a developer checkout, they ran code from the user's own folders (`src\leaudio` installed with `pip -e`, `.venv`, the repository as working directory), so any program running as the user could edit that code, start the task and get admin rights without a prompt.

- The tasks are registered (and started) only for the installed app whose folder, everything in it and the folders above it, only administrators can change: `acl.install_protected` reads the owner and DACL of each and accepts only SYSTEM, Administrators and TrustedInstaller as writers. It reads security descriptors instead of trying a write, so the elevated side gets the same answer as the user's tray and checks again before it registers anything. Deny ACEs are not counted and any other writer is refused: stricter than Windows' own check, on the safe side.
- A checkout (and an install in a folder users can change) switches with a UAC prompt every time. The elevated switch of a checkout removes tasks an older version registered for it.
- The installer always uses Program Files (`DisableDirPage=yes`): folders under a drive root inherit "Authenticated Users: Modify".
- Tasks are registered only if the account that accepted the prompt is the account that asked (`--for-sid`); with a standard account and an administrator's password, tasks for the administrator would not switch for the user.
- The elevated side writes its log and result only to `paths.ADMIN_DIR` (the install folder's `card-mode\`, a checkout's `reports\`), never to a folder that `LEAUDIO_DATA_DIR` or `LOCALAPPDATA` (user-settable, and inherited by the task) could point anywhere. The firmware-reload flag is written by the user's side before it asks for LE Audio mode.
- The uninstaller (elevated) deletes only `LE Audio for Windows` under the known LocalAppData folder of its account, not a folder taken from an environment variable.

## 2026-12-01: No hash pins for the build's packages yet (code review, task 15) (replaced 2026-12-02 by "Release builds in CI, PyPI wheels pinned by hash")

The review suggested `pip install --require-hashes` for `scripts/build_app.ps1`. Not done now: the hashes must come from the exact Windows wheels the build installs, and only a full build (downloads, Inno Setup) can check the result, which belongs with the next release build. The remaining risk is small: `packaging/constraints.txt` pins every package with `==`, the build refuses any distribution that is not pinned and takes wheels only, and PyPI never lets a published file be replaced; only a wheel added later to an existing release could slip in. Do it with the next release: `pip download` the pinned wheels for `win_amd64`/`cp313`, record `--hash=sha256:...` per line, install with `--require-hashes`.

## 2026-12-01: Windows Bluetooth mode keeps the paired devices' entries (disable, install, enable)

Adds to the card-mode decision (2026-11-30, "Mode switch"): towards Windows Bluetooth the switch first disables the card (`CM_Disable_DevNode`, not persistent, so a reboot undoes it), installs Intel's package on the disabled device (`DiInstallDevice`) and enables it again. The old way, uninstalling the card's device entry and scanning, also deletes the device entries of every paired device, and Windows then sets each one up again with Windows Update searches (21-45 s, FINDINGS 2026-12-01), which is when the user could not add devices. If any step fails or Intel's driver does not start within 20 s, the card is enabled again and the old way runs as the fallback. A direct `DiInstallDevice` on the running WinUSB device needed a reboot on 2026-11-30; on a disabled device nothing has to be stopped, which should avoid that. Not yet tried on the card (user's test).
- (Same day, after the user's test.) **Both directions now disable, install, enable.** Towards LE Audio, a Bluetooth device in use (headphones playing) vetoes stopping Windows' stack; DiInstallDevice on the running card then left the switch half done until a reboot. The disable asks first: vetoed means nothing changes and the tray says to stop the playback or disconnect the device (`SwitchBlocked`). A half-done switch (`DN_NEED_RESTART`, `card_mode.restart_pending`) no longer counts as done: choosing the same mode again runs the switch again, and the tray's "could not open the card" says so.

## 2026-12-01: One UI thread with one Tk root for all windows

Replaces "a tkinter window in its own thread" (pairing window, setup guide). A `tk.Tk` freed in another thread makes Tcl abort the process, and Python's cyclic garbage collector frees objects in whatever thread runs it; with one root per window thread that is only a matter of time (it crashed the installed app at a stream start, FINDINGS 2026-12-01). `leaudio.ui` keeps one hidden root for the app's whole run in one thread running its main loop; windows are `Toplevel`s built there through `ui.call`, other threads hand over data through queues, and `ui.stop()` at quit frees Tk in its own thread. Tests open and close the real windows and then collect garbage in another thread.

## 2026-12-02: Keep Intel's firmware after Windows Bluetooth mode (no restart into the bootloader)

Replaces the restart into the bootloader after Windows Bluetooth mode (`link.card()` with the `reload-firmware` flag, 2026-11-30), which loaded linux-firmware's `ibt-1040-0041` instead of the firmware Intel's driver had loaded. It failed once in six times and left the card off the USB bus until a restart or power-off (FINDINGS 2026-12-02), a much worse outcome than running Intel's build, which has the same LE features. Now the card keeps the running firmware until the next PC start; the flag is no longer written, a leftover is deleted. To check (user): no extra dropouts when streaming right after a switch from Windows Bluetooth; if there are, revisit. A card that stopped answering is recognised (`driver_check.STUCK`: no card, and a "Device Descriptor Request Failed" device on its port) and the tray says to restart Windows instead of asking about the BIOS.

## 2026-12-02: Release builds in CI, PyPI wheels pinned by hash

Task 16. Replaces "No hash pins for the build's packages yet" (2026-12-01), which had put the pins off until the next release build; with releases built unattended by CI, that is now.

- **Releases come from GitHub Actions** (`.github/workflows/release.yml`), not from the maintainer's PC: a pushed tag `v<version>` builds on `windows-latest` with the same `setup.ps1` + `build_app.ps1` as on a PC, after the tests. It creates a **draft** release with the installer, `SHA256SUMS.txt` and the version's `CHANGELOG.md` section (`scripts/release_notes.py`). The maintainer publishes it by hand, so nothing reaches users without a person looking. The tag must equal `pyproject.toml`'s version, and the bundle's `leaudio-app.json` must record the tag's commit without `+changes`. 0.x versions are drafted as pre-releases, like v0.1.0.
- **Least privilege:** the workflow has `contents: read`; only the `release` job (tags only, `ubuntu-latest`, no build code runs there) has `contents: write`. `persist-credentials: false`, no caches (a poisoned cache could reach a release), and only GitHub's own actions (`checkout`, `setup-python`, `upload-artifact`, `download-artifact`, by major tag like `tests.yml`) plus the preinstalled `gh`.
- **workflow_dispatch** builds the same files and only uploads them as an artifact. **Pull requests that change the build** (workflow, `packaging/`, `pyproject.toml`, the build/setup/pin scripts) build too. That is a check that pins and hashes still work before a tag, and it is what lets GitHub dispatch the workflow from a branch before it is on `main`.
- **Hashes:** `packaging/constraints.txt` records the SHA-256 of the one Windows wheel per pin (`scripts/pin_hashes.py`, for `win_amd64` and the bundle's CPython). `build_app.ps1` downloads with `pip download --require-hashes --no-deps` and installs **offline** (`--no-index`) from those files and our own wheels. A dependency missing from the list fails the build instead of coming from PyPI unchecked, and the build also fails if a pin is not installed. Only the one wheel per pin is listed, not every file of the release, because the bundle has exactly one target.
- The hashes can't stay in a `--constraint` file: pip then switches on hash checking for every requirement, including our own Bumble, lc3py and le-audio-for-windows wheels, which are built on the spot and not reproducible (FINDINGS 2026-12-02).
- **Not pinned (left on purpose):** the build backends pip fetches to build our own wheels (setuptools, setuptools-scm, wheel, meson-python, meson, ninja, in pip's isolated build environments) and `.venv`'s packages. They run during the build but are not bundled, so a compromised one could still change what goes into our wheels. Pinning them needs `--no-build-isolation` with hashed build requirements: worth doing if the build gets more inputs, not now. The same goes for signed build provenance (`actions/attest-build-provenance`) and code signing (SmartScreen).

## 2026-12-02: AX210 and BE200 accepted, experimental (replaces "AX210 and BE200 support is left for later", 2026-12-01)

Session peaceful-sinoussi-a8029b, task 17 (numbered 16 on its branch). The installer branch is merged, so the card selection no longer conflicts with it. The maintainer has only an AX211: nothing on the new cards could be tried.

- **One list of cards** (`src/leaudio/cards.py`): Intel AX211 8087:0033 (tested), AX210 8087:0032 and BE200 8087:0036 (experimental, untested). The same three IDs as Bumble's `INTEL_USB_PRODUCTS` (a test checks this). Others (AX200, AX201, ...) stay out: Bumble's firmware loader does not handle them.
- **The present card is found at run time**, by its Windows device instance id: SetupAPI in `card_mode` (driver switch, tray polling, setup guide), Get-PnpDevice in `driver_check` (before opening). Its PID gives the Bumble transport (`usb:8087:XXXX`) and the SetupAPI device. The CLI tools' `--transport` default is now "the present card's".
- **Exactly one, or nothing.** An instance id counts only if it starts with `USB\VID_8087&PID_XXXX\` for a listed PID (no interface `&MI_xx`, no other PID). With none or more than one present, the driver switch raises before it disables anything (`_CardDevice`), `link.card` refuses to open the card, `current_mode` is unknown, and the setup guide says to unplug the extra one. The app never picks one of two. This keeps the safety rule from `CLAUDE.md`: only the one known card is ever touched.
- **If Windows cannot be asked** (PowerShell fails, state UNKNOWN), `link.card` opens the AX211's transport, as before. Rare, and the error then names the transport.
- **The AX211 path is unchanged:** the same device is found, the same transport opened, the same driver packages picked; only messages and one log line ("Intel card: mode ..., variant ..., firmware ...") were added. Checked read-only on this PC (FINDINGS 2026-12-02).
- **Experimental means said everywhere a user meets it:** the setup guide (a note under step 1, and the Zadig step names this PC's exact USB ID), a log warning at each card start, README, INSTALL, STAGE1_GUIDE, USAGE, SECURITY, the installer's first page and the issue forms.
