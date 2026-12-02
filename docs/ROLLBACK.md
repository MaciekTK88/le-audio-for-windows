# How to restore the normal state

The card is not changed permanently. Firmware goes into its RAM only and is gone after a restart. The Intel driver (`oem197.inf`, version 24.70.0.4) stays installed in the system.

## Back to the Intel driver

Easiest (2026-11-30): tray menu > **Card mode** > **Windows Bluetooth** (or `leaudio-card-mode windows`). It does the steps below for you. To remove the switch tasks as well: `leaudio-card-mode remove-setup`. By hand:

1. Open Device Manager.
2. Under "Universal Serial Bus devices", right-click the Bluetooth card (USB ID 8087 0033, "Intel(R) Wireless Bluetooth(R)"; 8087 0032 on an AX210, 8087 0036 on a BE200).
3. Choose "Uninstall device" and tick "Attempt to remove the driver for this device". This removes only the WinUSB driver of this card.
4. Click "Scan for hardware changes" (Action menu) or restart the computer. Windows picks the Intel driver by itself.

Check: `.venv\Scripts\leaudio-check-driver` should report the Intel driver (service `BTHUSB`).

If that does not help and you made a restore point before stage 1, restore it.

## After going back

- Remove the AZ100 from Windows Bluetooth settings and pair it again. Our first pairing on 2026-11-30 used the card's public address, the same identity Windows uses, so the earbuds most likely replaced Windows' LE bond. Since then we use our own address, so this should be needed only once.
- Bose QC Headphones should work as before.
- Windows Update may restore the Intel driver by itself during the project. Then just switch the card in Zadig again.
