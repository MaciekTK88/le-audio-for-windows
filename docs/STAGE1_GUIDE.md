# Stage 1 guide: switch the Bluetooth card to WinUSB

You do the steps that need administrator rights (Zadig, and the optional restore point). After that, the card can be read with `leaudio-card-info`.

## What changes

- While the card is on WinUSB, Windows has **no Bluetooth**. The Bose QC Headphones and any other Bluetooth device will not work through Windows until you go back ([ROLLBACK.md](ROLLBACK.md)).
- Wi-Fi is a separate device with its own driver and is not touched.
- Nothing is written to the card permanently. Our firmware goes into its RAM and is gone after a restart.

## Before you start

Already done on this PC on 2026-11-30: `scripts\setup.ps1` (environment in `.venv`) and `leaudio-fetch-firmware` (firmware in `firmware\`). On a fresh checkout, run them first:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
```

```powershell
.venv\Scripts\leaudio-fetch-firmware
```

## 1. Restore point (optional)

You can skip this. Zadig only adds a small WinUSB driver package and points this one device at it. The Intel driver package stays in the Windows driver store (`oem197.inf`), and [ROLLBACK.md](ROLLBACK.md) brings it back through Device Manager, with no restore point needed.

A restore point starts small but grows with every file that changes afterwards, and Windows needs free space on C: to create it. With little free space (C: had 3.6 GB free on 2026-11-30), skip it. If you want one anyway:

1. Open Start, type **Create a restore point** and open it. The System Properties window opens on the System Protection tab.
2. If Protection for the C: drive says **Off**: select C:, click **Configure...**, choose **Turn on system protection**, move **Max Usage** down to a small value, click **OK**.
3. Click **Create...**, type `Before AX211 WinUSB`, click **Create**.
4. Wait for "The restore point was created successfully".

## 2. Switch the driver in Zadig

1. Download Zadig from its official site, https://zadig.akeo.ie/, and run it. Allow it to make changes (UAC prompt).
2. Menu **Options**, tick **List All Devices**. Without this, Zadig hides devices that already have a driver.
3. In the device list, choose **Intel(R) Wireless Bluetooth(R)**.
4. **Check the USB ID before going on.** The boxes next to "USB ID" must show `8087` and `0033` (Intel AX211), and the third box must be empty. If you see anything else, stop. The wrong device could be, for example, your keyboard.
   - Experimental and untested: an **Intel AX210** shows `8087` `0032`, an **Intel BE200** shows `8087` `0036`. The app accepts these too (exactly one card present), but nobody has tried them with it yet.
5. On the left of the green arrow, Zadig shows the current (Intel) driver. On the right, choose **WinUSB** (not libusbK, not libusb-win32, not USB Serial).
6. Click **Replace Driver** and wait. It can take a minute or two. Zadig then reports success.

## 3. Check

```powershell
.venv\Scripts\leaudio-check-driver
```

Expected: `OK: the card uses WinUSB and is ready for Bumble.` In Device Manager the card is now under **Universal Serial Bus devices** instead of **Bluetooth**.

## 4. Read the card

Tell Claude the driver is switched. The session that reads the card takes the `Bluetooth card` lock in [TASKS.md](TASKS.md) and runs:

```powershell
.venv\Scripts\leaudio-card-info
```

It loads firmware into RAM (a few seconds), reads what the card supports and ends with `Result: PASS` or `Result: FAIL`. The full report is saved in `reports\` (not in git, because it contains the card's address).

| Exit code | Meaning |
|---|---|
| 0 | PASS: the card can be the central of CIS streams (stage 1 criterion met) |
| 1 | FAIL: the card is missing something LE Audio needs (failed lines are listed) |
| 2 | Setup problem: driver is not WinUSB, the card cannot be opened, or a timeout |
| 3 | Firmware cannot be loaded: file missing, or Bumble does not know the card's hardware variant |

## If something goes wrong

- **"Could not open usb:8087:0033"** (`0032` on an AX210, `0036` on a BE200): check `leaudio-check-driver`. Make sure no other program uses the card (another session, a `bumble-*` tool).
- **Timeout**: restart the computer. That resets the card (firmware in RAM is gone), and the WinUSB driver stays.
- **"does not accept hardware variant 0x.."**: do not force anything yourself. The session reading the card writes this into `FINDINGS.md` and decides about `--allow-variant`.
- **Bluetooth works in Windows again by itself**: Windows Update has put the Intel driver back. Repeat step 2.
- **To go back to normal**: [ROLLBACK.md](ROLLBACK.md).
