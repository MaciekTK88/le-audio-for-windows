# Installing LE Audio for Windows

For people who are not developers: one installer, then a setup guide. For
developers, building the installer is at the end. Everyday use is in
[USAGE.md](USAGE.md).

## What you need

- Windows 11 (Windows 10 2004 or newer should work but is not tested), 64-bit.
- An Intel Bluetooth card, exactly one of:
  - **Intel AX211** (USB ID 8087:0033): tested.
  - **Intel AX210** (USB ID 8087:0032) or **Intel BE200** (USB ID 8087:0036):
    **experimental and untested.** The app accepts them, but nobody has tried
    them with it yet. Please report how it goes (GitHub issue, *Compatibility
    report*).

  Other cards (for example the AX200 and AX201) are not supported.
- LE Audio headphones or earbuds (tested: Technics EAH-AZ100).
- An administrator account (the installer and the one-time driver step ask
  for admin rights).

While the app uses the card, Windows' own Bluetooth is off. The tray menu's
**Card mode** gives the card back to Windows (mouse, phone, other
headphones) in a few seconds, and back again.

## Install

1. Run `LE-Audio-for-Windows-<version>-setup.exe`.
   - To check the download (optional): releases built by GitHub Actions also
     have `SHA256SUMS.txt`. In PowerShell,
     `Get-FileHash .\LE-Audio-for-Windows-<version>-setup.exe` must show the
     same hash (upper case there, lower case in the file).
   - The installer is not code-signed, so Windows SmartScreen may say
     "Windows protected your PC": click **More info > Run anyway**.
   - Windows asks for admin rights: the app goes to
     `C:\Program Files\LE Audio for Windows` (always there, see "Why Program
     Files" below).
2. Leave **Start LE Audio for Windows** ticked on the last page. A
   headphones icon appears in the notification area (perhaps under the ^
   arrow), and the **setup guide** opens (on a first install; later only while a step
   is missing, and always from the tray menu > **Setup guide...**).

The Start menu has **LE Audio for Windows**. The tray menu has **Start with
Windows**, **Desktop shortcut** and **Setup guide...**.

## The setup guide (once)

Each step is checked by itself and turns to *Done*; the window updates as you
go. You can close it and open it again from the tray menu > **Setup guide...**.

1. **Bluetooth card.** The card has to use the WinUSB driver. You do this
   once with the free tool Zadig (it needs admin rights):
   1. Download Zadig from <https://zadig.akeo.ie/> and run it.
   2. Menu **Options**, tick **List All Devices**.
   3. Pick **Intel(R) Wireless Bluetooth(R)**. **Check the USB ID boxes:
      `8087` and the ID the setup guide names for your card, third box
      empty.** That is `0033` for the AX211; `0032` (AX210) and `0036`
      (BE200) are experimental and untested. If you see anything else, stop:
      the wrong device could be your keyboard.
   4. On the right of the green arrow choose **WinUSB** (not libusbK, not
      libusb-win32), click **Replace Driver**, wait for the success message.

   Afterwards the tray switches between LE Audio and Windows Bluetooth by
   itself (*Card mode*; the first switch asks for admin rights once, later
   ones need no prompt). On a standard (non-administrator) Windows account,
   where an administrator types their password into that prompt, every
   switch asks again: prompt-free switching is set up only for the account
   that accepts the prompt itself.
2. **Intel firmware.** Click **Read the licence and download**, read Intel's
   licence and **Accept and download** (about 17 MB from kernel.org's Linux
   firmware collection, the version the app was tested with). The firmware is
   loaded into the card's memory at every start; nothing is written to the card.
3. **Sound output.** Windows plays to a sound output and the app sends it to
   your headphones. Either:
   - **VB-CABLE** (recommended, free): download it from
     <https://vb-audio.com/Cable/>, unzip, right-click
     `VBCABLE_Setup_x64.exe` > *Run as administrator* > **Install Driver**,
     restart. Then *Control Panel > Sound > Playback*: rename **CABLE Input**
     to `LE Audio`, *Advanced*: **48000 Hz**, and turn **Audio enhancements
     off** (details in [USAGE.md](USAGE.md), section 1); or
   - an output you do not otherwise listen to (for example *Realtek Digital
     Output* with nothing plugged in): pick it in the list and click **Use the
     output picked below**.
4. **Headphones.** **Pair new headphones...**: put them in pairing mode,
   pick them, **Pair**.

Then take the headphones out of the case: they connect and play.

## Where things are

| What | Where |
|---|---|
| The app (read-only) | `C:\Program Files\LE Audio for Windows\` (`python\` is the app's own Python; `docs\` these guides) |
| Your settings, paired headphones, firmware | `%LOCALAPPDATA%\LE Audio for Windows\` (`state\`, `firmware\`) |
| Logs | `%LOCALAPPDATA%\LE Audio for Windows\reports\` (tray menu > **Open log**) |

Command-line tools for troubleshooting, from a terminal:

```powershell
& "C:\Program Files\LE Audio for Windows\python\python.exe" -m leaudio.card_mode status
```

(`-m leaudio.driver_check` shows the card's driver the same way.)

## Update

Run the new installer. It quits the running app first, replaces the program
folder and starts the new version; your settings, paired headphones and
firmware stay.

## Uninstall

*Settings > Apps > Installed apps > LE Audio for Windows > Uninstall* (or
*Control Panel > Programs*). The uninstaller:

1. quits the app;
2. if the card is on WinUSB, asks **"Give the Bluetooth card back to Windows
   Bluetooth?"**: say **Yes** unless you want to keep the card on WinUSB.
   Otherwise Windows has no Bluetooth until you follow [ROLLBACK.md](ROLLBACK.md);
3. removes the card-mode scheduled tasks (`\LE Audio for Windows\` in Task
   Scheduler) and your Start with Windows and desktop shortcuts;
4. asks whether to delete your settings, paired headphones and firmware
   (`%LOCALAPPDATA%\LE Audio for Windows`). Keep them if you will install
   again.

On a standard Windows account the uninstaller runs as the administrator who
accepts its prompt, so steps 3 and 4 see that administrator's shortcuts and
folder, not yours: delete your own `LE Audio for Windows` shortcut in
`shell:startup` and the folder `%LOCALAPPDATA%\LE Audio for Windows` by hand
if you want them gone.

A silent uninstall (`unins000.exe /SILENT`) asks nothing: the card goes back
to Windows Bluetooth, your data stays.

What other tools left behind, if you want it gone too (all need admin rights):

- **Zadig's WinUSB driver package** stays in Windows' driver store (it lets
  *Card mode* switch without Zadig). To remove it: `pnputil /enum-drivers`,
  find the entry with *Provider Name: libwdi* (for example `oem175.inf`), then
  `pnputil /delete-driver oem175.inf` (with your number) while the card is on
  Intel's driver.
- **Zadig's certificate**: `certlm.msc` > *Trusted Root Certification
  Authorities* and *Trusted Publishers* > *Certificates* >
  `USB\VID_8087&PID_0033 (libwdi autogenerated)` > Delete (`PID_0032` on an
  AX210, `PID_0036` on a BE200).
- **VB-CABLE**: run its setup again as administrator > **Remove Driver**.
- Windows Bluetooth pairings are not touched. If the headphones were paired
  with Windows before, they still are.

## Why it is built this way

- **Python from python.org's "embeddable" build, not a frozen exe**
  (PyInstaller). Every program file is either signed by the Python Software
  Foundation or comes unchanged from a published package, so antivirus tools
  have far less reason to flag it than a self-extracting PyInstaller exe; the
  app runs exactly the code the developers test (`python -m leaudio.tray`),
  including the elevated card-mode switch. Tcl/Tk (for the setup and pairing
  windows) comes from python.org's own `tcltk.msi`.
- **Program Files, per machine.** The card-mode switch runs the app's Python
  with admin rights from a scheduled task. If that Python lived in a folder
  the user can write to, any program running as the user could change it and
  get admin rights without a prompt. In Program Files only administrators
  can. The installer does not offer another folder, and the app checks the
  permissions of its folder (and the folders above it) before it registers
  or starts those tasks; if anyone but administrators could change a file,
  each switch asks for admin rights instead. The app's Python also ignores
  `PYTHONPATH` and the user's own site-packages for the same reason, and the
  elevated switch writes its log only into the install folder
  (`card-mode\`), never into a folder an environment variable could point
  elsewhere.
- **The driver step stays the user's.** Zadig is a well-known tool that shows
  exactly what it changes; the app never installs a driver for a device on
  its own.

## For developers: building the installer

**Releases are built by CI**, not on a developer's PC:
`.github/workflows/release.yml` runs `scripts\setup.ps1`, the tests and
`scripts\build_app.ps1` (below) on GitHub's `windows-latest` runner. To make
a release:

1. Set `version` in `pyproject.toml` and add a `## [<version>]` section to
   `CHANGELOG.md` (a test checks that it is there). Merge to `main`.
2. Tag that commit and push the tag:
   ```powershell
   git tag v<version>
   git push origin v<version>
   ```
3. The workflow builds `LE-Audio-for-Windows-<version>-setup.exe` and
   `SHA256SUMS.txt`, checks that the bundle's `leaudio-app.json` records the
   tag's commit, and creates a **draft** release with both files and the
   `CHANGELOG.md` section as its notes (0.x versions are marked as
   pre-releases). A tag that does not match `pyproject.toml` fails the build.
4. Check the draft (download, compare with `SHA256SUMS.txt`, install), then
   publish it on GitHub.

A build without a release: *Actions > Release > Run workflow* (or
`gh workflow run release.yml --ref <branch>`); the installer and
`SHA256SUMS.txt` are the run's artifact (`gh run download <run id>`). Pull
requests that change the build (the workflow, `packaging\`, `pyproject.toml`,
the build and setup scripts) are built the same way.

### Building it yourself

Prerequisites: the developer environment (`scripts\setup.ps1`: `.venv` with
Python 3.13, `third_party\bumble` and `third_party\liblc3` at the pinned
commits, MinGW-w64 `gcc` on PATH for liblc3). Then, from the repository root:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\build_app.ps1
```

No admin rights; it does not touch the card. Output:

- `build\app\LE Audio for Windows\`: the app folder (runs in place:
  `build\app\LE Audio for Windows\python\pythonw.exe -m leaudio.tray`);
- `build\installer\LE-Audio-for-Windows-<version>-setup.exe`.

`-NoInstaller` stops after the app folder. Steps:

1. Checks that `.venv` runs the same Python minor version as the bundle and
   that Bumble and liblc3 are at the pinned commits (`scripts\pins.ps1`).
2. Builds wheels for Bumble, lc3py (liblc3 with gcc, cached per commit in
   `build\wheels`) and this package.
3. Unpacks Python's embeddable zip and extracts `tcltk.msi`
   (`msiexec /a`, no admin) into `python\`; checks the PSF signatures.
   `python313._pth` lists `Lib` and `Lib\site-packages` and no `import site`.
4. Downloads the wheels in `packaging\constraints.txt` from PyPI with
   `pip download --require-hashes` into `build\wheels\pypi` (each must match
   its SHA-256 there), then installs them and our own wheels **offline**
   (`--no-index`) into `python\Lib\site-packages` with pip `--target`; fails
   if anything unpinned gets in or a pinned package is not installed. numpy
   is not in the app (only `leaudio-latency` needs it: the `tools` extra).
5. Writes `python\leaudio-app.json` (version, commit, pins), which makes
   `leaudio.paths` treat the folder as the packaged app; copies the icon and
   these docs; precompiles all bytecode (the app's Python never writes any).
6. Smoke test with the bundled Python: isolation flags, imports of
   everything the tray uses, Tcl/Tk, libusb, LC3.
7. Installs Inno Setup into `third_party\innosetup` (portable mode, pinned
   and signature-checked) if missing and compiles `packaging\installer.iss`.

Downloads are pinned with SHA-256 in `scripts\pins.ps1` (cached in
`build\cache`) and `packaging\constraints.txt`. To move to a newer Python,
Bumble or package version: change the pin, rebuild `.venv` with
`scripts\setup.ps1`, run the tests, then update `pins.ps1` /
`constraints.txt`. After changing `constraints.txt` (or the Python minor
version), write its hashes again: `.venv\Scripts\python scripts\pin_hashes.py`
downloads the Windows wheel of each pin for the bundle's Python and records
its SHA-256 (it does not run anything from them). The hashes in the file are
the reviewable part: compare a changed one with the digest PyPI shows for that
file.

To try a build without touching your real pairing keys, set
`LEAUDIO_DATA_DIR` to an empty folder before starting it (and quit the
developer tray first: only one tray can run).
