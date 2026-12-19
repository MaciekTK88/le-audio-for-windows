# Using LE Audio headphones every day

The tray app `leaudio-tray` does everything in the background: it loads the
Bluetooth card, connects your LE Audio headphones or earbuds when they come
out of the case or are switched on, plays Windows audio on them and lets go
when they go back. Windows sees a normal sound output (called **LE Audio**,
the app's default; any name works). The earbud buttons control Windows media.

Prerequisites (done once, see `STAGE1_GUIDE.md` and `STATUS.md`): an Intel
AX2xx Bluetooth card on WinUSB and `scripts/setup.ps1` has run. Pair
headphones from the tray (section 3).

Installed with the installer instead ([INSTALL.md](INSTALL.md))? Then its
setup guide did the prerequisites, and the folders this guide calls
`state/` and `reports/` are in `%LOCALAPPDATA%\LE Audio for Windows\`.

Tested with the Technics EAH-AZ100. Other LE Audio headphones use the same
standard (BAP, PACS, ASCS, CSIS, MCP); stereo headsets that are one device
are supported (both channels in one stream, or one stream per side) but
have only been tested against simulated devices so far.

## 1. The LE Audio sound output (once, needs admin)

Windows cannot have a Bluetooth audio device while the card is on WinUSB, so
a virtual sound card stands in for it. Apps play to it; `leaudio-tray` captures
it with WASAPI loopback, which adds no latency compared with any other
output.

1. Download **VB-CABLE** from the official site, <https://vb-audio.com/Cable/>,
   unzip it, right-click `VBCABLE_Setup_x64.exe` > *Run as administrator* >
   **Install Driver**. Reboot.
2. *Control Panel > Sound > Playback*: select **CABLE Input** > *Properties*:
   - *General*: rename it to `LE Audio`; *Change...* the icon to headphones.
   - *Advanced*: **2 channel, 24 bit, 48000 Hz** (the stream needs 48 kHz).
3. Optional: *Recording* tab, disable **CABLE Output** (nothing uses it).
4. *Settings > System > Sound >* the LE Audio device: **Audio enhancements: Off**
   (and Spatial audio off). Loopback records after Windows' sound effects:
   with Realtek's effects on, "Realtek Digital Output" sounded like a big room
   in the earbuds. The tray warns when they are on.

A different name works too: set `"device"` in `state/service.json`.

## 2. Start it

- Start **LE Audio for Windows** from the Start menu (type "LE Audio") or the
  desktop icon. The tray app adds itself to the Start menu when it first runs;
  tray menu > **Desktop shortcut** adds or removes the desktop icon.
- Or run `.venv\Scripts\leaudio-tray.exe` (no console window), or let Windows
  start it: tray menu > **Start with Windows** (a shortcut in your Startup
  folder; untick to remove it).
- The icon (a Bluetooth sign) sits in the notification area, perhaps under
  the ^ arrow:
  - **blue**: streaming
  - **grey**: waiting for the earbuds (take them out of the case)
  - **amber**: loading the card or connecting
  - **red**: something needs you; hover over it or open the menu for the reason

## 3. Pairing headphones

Tray menu > **Pair new headphones...**: put the headphones in pairing mode
(earbuds usually: in the case, lid open, hold the case button), pick them in
the list, **Pair**. Earbuds pair as a set (the second earbud is found by
itself). Close the window and they connect. **Saved headphones** lists what
is paired; each has **Forget**. With several saved headphones, the first one
that shows up is used.

## 4. Every day

- Take the earbuds out of the case: they connect within a few seconds, and
  the sound starts about 8 s later. With **Switch Windows output
  automatically** ticked (default), Windows' default output becomes LE Audio,
  so Spotify, browsers and games that follow the default play on the earbuds.
  Put them back: the stream stops and the previous output comes back.
- One earbud out: it gets a mono mix of both channels.
- Volume: the LE Audio output's volume in Windows is the earbud volume.
- A game that picks its output only at start: start it after the earbuds are
  connected, or choose LE Audio in the game.
- Earbud buttons: play/pause, next, previous control what Windows' media
  flyout controls (Spotify, browsers, ...). Volume gestures change the
  earbuds' own volume.
- **Audio mode**: *Low latency (games)* (default, about 9 ms more than wired
  headphones), *Balanced* (fewer dropouts, about +15 ms), *Most stable (music)*
  (+25 ms). All send the same LC3 bitrate (124 kbps per channel on the AZ100).
- **Reconnect headphones** restarts the stream. **Open log** shows
  `reports/leaudio-tray.log`. **Quit** stops the stream and restores the
  previous output.

## Switching between a phone and this PC

1. Pause PC audio and choose **Release headphones for phone** in the tray.
   Wait for *Released for phone*, then connect from the phone. The PC leaves
   the headphones alone even if a game or browser starts playing.
2. To switch back, disconnect the headphones on the phone and choose
   **Reconnect headphones** in the tray. No need to pair again.

The release lasts for this run of the app. Pairing or turning Bluetooth back
on also resumes automatic connections. To keep the PC disconnected across
restarts, turn **Bluetooth** off in the tray.

If a connection drops soon after it starts, the app waits for sustained PC
audio before retrying. After another drop, it waits for about five seconds
of quiet and new playback. **Reconnect headphones** bypasses the wait.
Putting the earbuds in the case normally resets this behavior.

## Things to know

- The app holds the Bluetooth card while it runs. Quit it from the tray
  before running `leaudio-play`, `leaudio-latency` or other tools on the card.
- While the earbuds are out of the case the stream runs, even in silence
  (instant sound for games); that uses the earbuds' battery like playing.
- Latency is the same as `leaudio-play` (about 9 ms more than wired headphones
  on this PC, `FINDINGS.md`).
- Windows' own Bluetooth stays off while the card is on WinUSB (`ROLLBACK.md`
  for the way back).
- **No sound although the tray says *Streaming*:** put both earbuds into the
  case, close the lid for about 10 seconds and take them out again. Seen once
  (2026-12-07): the earbuds took the audio but played nothing, through
  reconnects and app restarts, until they had been in the case.

| Red status | What to do |
|---|---|
| No playback device named 'LE Audio' | Section 1, or set `device` in `state/service.json` |
| (blue) "Turn off Audio enhancements ... they add reverb" | Section 1, step 4 |
| ... runs at 44100 Hz, the stream needs 48000 Hz | Section 1, step 2, *Advanced* |
| (purple, not red) Windows Bluetooth mode | Tray > *Card mode* > *LE Audio* (also after Windows Update put Intel's driver back) |
| The Bluetooth card stopped responding ... | Restart Windows. Still missing: shut down, switch the PC off at the power supply for 30 s. Or Device Manager > *Universal Serial Bus controllers* > *Unknown USB Device (Device Descriptor Request Failed)* > Uninstall device, then *Action > Scan for hardware changes* |
| The switch to LE Audio is not finished ... | Tray > *Card mode* > *LE Audio* again, or restart Windows |
| Could not switch ... Windows is still using a Bluetooth device ... | Stop the audio playing on Bluetooth headphones or disconnect them in Windows' Bluetooth settings, then switch again |
| Could not open the Bluetooth card (usb:8087:0033 ...) (`0032` AX210, `0036` BE200) | Another tool uses the card; close it |
| More than one supported Intel Bluetooth card is present ... | The app works only with exactly one of the AX211 / AX210 / BE200; unplug the extra one |
| No headphones paired yet / Pair ... again | Tray > *Pair new headphones...* (section 3) |

## Card modes: LE Audio or Windows Bluetooth

The card can serve either our LE Audio stack or Windows' own Bluetooth, one
at a time. Tray menu > **Card mode**:

- **LE Audio headphones (this app)**: what everything above describes. The tray
  menu's **Bluetooth** item turns our Bluetooth on or off; off lets go of the
  card, so the earbuds are free for your phone. A left click on the icon shows
  what the app is doing (a notification); it never turns anything off.
- **Windows Bluetooth (other Bluetooth devices)**: the card goes back to
  Intel's driver. Windows' Bluetooth icon, toggle and settings come back;
  Bluetooth Classic headphones connect as usual (AAC, microphone), and so do
  mice or phones. The tray icon turns purple; a left click opens Windows'
  Bluetooth settings. LE Audio earbuds can connect here too, as an ordinary
  (not low-latency) Bluetooth headset. Paired devices stay set up, so they
  reconnect within seconds of a switch.

A switch takes 2–7 s (plus about 15 s until the earbuds play). Installing a
driver needs admin rights, so when you run the app from source (this guide)
**every switch asks for admin rights** (a UAC prompt). Only the installed app
in Program Files ([INSTALL.md](INSTALL.md)) switches without a prompt after
the first one: it registers two scheduled tasks for that, which run its own
copy of Python with admin rights. A source checkout never gets them: its code
and `.venv` are in your user folders, so any program running as you could
change what such a task runs and get admin rights without a prompt. Older
versions did register them for a checkout (`\AZ100\` or
`\LE Audio for Windows\` in Task Scheduler); the next switch from a checkout
removes them, or `leaudio-card-mode remove-setup` does. `leaudio-card-mode
status` shows the mode, whether prompt-free switching is set up, and the
drivers Windows has for the card.

Only the Bluetooth card is ever touched: the one present device with USB ID
8087:0033 (AX211), or 8087:0032 (AX210) or 8087:0036 (BE200), both
experimental and untested. With none or more than one of them present,
nothing is switched. It only gets the two drivers it already has (Intel's and
the WinUSB one Zadig made).

If a switch ends with "Restart Windows to finish", restart: the switch
completes during the restart. The log is `reports/card-mode.log` in the
checkout (the installed app: `card-mode\card-mode.log` in its folder in
Program Files).
