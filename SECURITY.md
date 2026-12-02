# Security

## Reporting a vulnerability

Please report security problems privately: on GitHub, open the repository's
**Security** tab and choose **Report a vulnerability**. Do not open a public
issue for them. You will get an answer as soon as possible; this is a
one-person hobby project, so please allow a few days.

Only the newest version on `main` (and the newest release, once there is one)
gets fixes.

## What runs with admin rights

The app is a normal user-mode program. Admin rights are needed only to switch
the Bluetooth card's driver (tray menu > *Card mode*), and Windows asks for
them with a UAC prompt:

- The switch only ever touches one USB device: the Intel Bluetooth card,
  found by its USB ID in a fixed list (`8087:0033` AX211; experimental:
  `8087:0032` AX210, `8087:0036` BE200; `src/leaudio/cards.py`). If none or
  more than one of them is present, it refuses and changes nothing. It only
  installs one of two driver packages that Windows already has: Zadig's
  WinUSB package or Intel's Bluetooth package (`src/leaudio/card_mode.py`).
- Switching without a prompt (scheduled tasks that run the switch elevated) is
  set up only for an installed copy whose folder only administrators can
  change, normally Program Files (`src/leaudio/acl.py`). A copy run from
  source asks for admin rights on every switch, because its code lives in the
  user's own folders.
- The elevated side writes its log and result only next to the code it runs,
  never into folders chosen by the user's environment.

## What the app does not do

- It installs no kernel driver of its own: the card runs on WinUSB,
  Microsoft's signed driver, and test signing stays off.
- It writes nothing to the card. Intel's firmware is loaded into the card's
  RAM at every start.
- It does not include Intel's firmware, VB-CABLE or Zadig; you download them
  yourself.
- Pairing keys and the headphones' addresses stay on your PC (in the app's data
  folder, `state/` when run from source). The tray log hides most of each
  Bluetooth address.
