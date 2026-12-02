# Findings

Confirmed facts. Append new ones at the end of a section, with a date and a source.

Bluetooth device addresses are placeholders (`AA:AA:AA:AA:AA:01` left earbud, `…:02` right earbud, `BB:…` other headphones, `CC:…` our own static address): this file is public. Do not write real addresses, keys or SIRKs here; they belong in `state/` (not in git).

## Computer (2026-11-29, read from the system)

- Motherboard: MSI MAG Z790 Tomahawk WiFi (MS-7D91).
- Windows 11 Home 26H2, build 26300.9974. No Windows Insider settings in the registry (WindowsSelfHost empty).
- Python 3.13.14 (`python` on PATH).
- Bluetooth card: Intel AX211, USB VID 8087 PID 0033, instance `USB\VID_8087&PID_0033\5&3B72E4CF&0&14`. Intel driver 24.70.0.4 from 2026-07-31, `oem197.inf`, section `ibtusb`.
- No Intel Smart Sound Technology. The Intel audio controller (PCI 8086:7A50) runs on Microsoft's generic driver. Onboard audio is Realtek USB Audio (0DB0:A74B).
- Other Bluetooth device: Bose QC Headphones (BB:BB:BB:BB:BB:01).

## Why Windows does not offer LE Audio (2026-11-29)

- Windows hands LE Audio to the vendor's audio driver. For Intel that is Intel Smart Sound, which ships in laptops. Without it the "Use LE Audio when available" option does not appear.
- There is no ViVeTool switch or registry entry that changes this. The LE Audio features from the Insider program (audio sharing) are only for Copilot+ laptops with Snapdragon.
- Sources: support.microsoft.com (Check if a Windows 11 device supports Bluetooth LE Audio), learn.microsoft.com (Bluetooth Low Energy Audio), community.intel.com threads about AX211 and BE200.

## Technics EAH-AZ100 earbuds (2026-11-29, read from the system)

- Paired in Windows as Bluetooth Classic (`AAAAAAAAAA01`) and as two LE devices: `AA:AA:AA:AA:AA:02` and `AA:AA:AA:AA:AA:01` (left and right earbud separately).
- Both expose LE Audio services: PACS 0x1850, ASCS 0x184E, BASS 0x184F, CAS 0x1853, CSIS 0x1846, VCS 0x1844, MICS 0x184D, TMAS 0x1855. Also 0x2454 (unknown) and 0xFE2C (Google Fast Pair). So LE Audio is enabled on the earbuds' side.
- Windows' pairing keys are in a locked part of the registry (`BTHPORT\Parameters\Keys`, access denied). We will have to pair again from Bumble.

## Bumble (google/bumble, commit c58b8f6 from 2026-11-26)

- `bumble/drivers/intel.py`: AX211 (8087:0033) is on the list. Firmware from linux-firmware (`/lib/firmware/intel` or the `BUMBLE_INTEL_FIRMWARE_DIR` variable). Loaded with Intel's Secure Send command to the bootloader, i.e. into RAM only. Firmware must be signed (RSA/ECDSA).
- Windows: officially via WinUSB set in Zadig (`docs/mkdocs/src/platforms/windows.md`).
- LE Audio (ISO) packets go over USB on the same endpoint as Bluetooth data (bulk out) when there are no isochronous endpoints (`bumble/transport/usb.py`).
- Clients for the earbuds' services: `AudioStreamControlServiceProxy` (characteristics only, the configuration logic has to be written), PACS, CSIP, VCS, CAP, TMAP.
- Streams: `Device.setup_cig`, `Device.create_cis`, `CisLink.setup_data_path`, `CisLink.write`, a flow-controlled queue. Example: `examples/run_cig_setup.py`.
- LC3: `lc3py` has prebuilt wheels only for Linux x86_64 and macOS arm64. On Windows liblc3 has to be built.
- Audio from sound cards: `bumble/audio/io.py` via `sounddevice`.
- (2026-11-30, session 0c84cf41, from `bumble/drivers/intel.py`) The firmware file name is `ibt-<CNVI>-<CNVR>.sfi` (+ optional `.ddc`), computed from the card's TLV version info. The driver accepts only hardware variants 0x17 (Typhoon Peak), 0x19 (Garfield Peak) and 0x1C (Gale Peak); any other variant fails with "hardware variant not supported" before anything is sent. Our AX211's variant is not known yet (`az100-card-info` reads it before loading).
- (2026-11-30, session 0c84cf41) `Host.reset()` loads the Intel driver automatically for USB 8087:0033, then reads LE features, supported commands and `LE Read Buffer Size v2` (ISO buffers). `bumble-controller-info` prints the same data.
- (2026-11-30, session 0c84cf41) Bumble's virtual `bumble.controller.Controller` answers the same HCI commands, so card-reading code can be tested without hardware.

## BTstack (bluekitchen/btstack, commit 9edb5d8 from 2026-10-30): rejected

- `chipset/intel`: the newer Intel card mode (TLV), which includes the AX211, is not supported. The code prints "TLV mode is not supported yet".
- Full LE Audio support (BAP, ASCS) is only available on request, commercially. The free "lite" examples only work between two BTstack devices.

## Latency estimates (2026-11-30, not measurements)

- Now, over Bluetooth Classic (AAC/SBC) on Windows: about 150–250 ms.
- Python (Bumble) with VB-Cable: about 70–130 ms.
- Audio path in Rust or C: about 50–90 ms.
- Hard floor: the presentation buffer in the earbuds plus transmission, about 30–60 ms. The earbuds report the real value in PACS (stage 2).

## Environment on Windows (2026-11-30, session 0c84cf41, `scripts/setup.ps1`)

- `python -m venv` with the Microsoft Store Python 3.13.14 works. `pip install -e third_party/bumble` works (long setuptools warnings about package discovery, harmless).
- libusb on Windows comes from the `libusb-package` wheel (`.venv\Lib\site-packages\libusb_package\libusb-1.0.dll`), nothing to install by hand.
- Card state can be read without admin rights: `Get-PnpDevice` + `Get-PnpDeviceProperty` (`DEVPKEY_Device_Service`, `DEVPKEY_Device_DriverInfPath`). On 2026-11-30: class `Bluetooth`, service `BTHUSB`, `oem197.inf`, status OK.
- (2026-11-30, `pnputil /enum-drivers`) The Intel driver package is in the driver store: `oem197.inf` (original `ibtusb.inf`), Intel, 24.70.0.4 from 2026-07-31, signed by Microsoft Windows Hardware Compatibility Publisher. Rolling back from WinUSB reuses it.
- (2026-11-30, `Get-PSDrive`, `df`) C: has 3.6 GB free of 930 GB, D: has 7.7 GB free. System protection on C: looks off (no entries under `SPP\Clients`; listing restore points needs admin). The project uses about 100 MB on C: (`.venv` 62 MB, `third_party` 20 MB, `firmware` 17 MB).

## Firmware from linux-firmware (2026-11-30, session 0c84cf41, WHENCE at commit 3c804b1)

- 6 of the 15 names on Bumble's `INTEL_FW_IMAGE_NAMES` are not files but WHENCE links: `ibt-0040-1050`, `ibt-1040-1050`, `ibt-0040-4150`, `ibt-1040-4150` -> `ibt-{0040,1040}-0041`; `ibt-0040-2120`, `ibt-1040-2120` -> `ibt-{0040,1040}-1020`. `bumble-intel-fw-download` gets HTTP 404 for them. `az100-fetch-firmware` copies the target under the link name.
- `ibt-0040/1040-0041` (and the 1050/4150 links) are `BT_Solar_REL82251_23.50.26393.82251`; `ibt-0040/1040-1020` (and the 2120 links) are `BT_SolarJfp_REL151_22.180.2405.151`.
- The licence is at `LICENSES/LICENCE.ibt_firmware` (not in the root, which returns 404).
- `firmware/` holds 43 files (17 MB) from commit `3c804b10fbda6f0f103cc9007cd7c6a6e5be4c0e`, with SHA-256 in `firmware/MANIFEST.json`.

## AX211 on WinUSB (2026-11-30, session 0c84cf41, `az100-card-info`, reports in `reports/`)

- Zadig installed WinUSB as `oem175.inf` (6.1.7600.16385); the device is now class `USBDevice`, service `WinUSB`.
- Endpoints seen by Bumble: interrupt in 0x81, bulk in 0x82, bulk out 0x02, interface 0. libusb on WinUSB works (`usb:8087:0033`).
- Right after Zadig the card was still running the firmware loaded by Intel's Windows driver (mode OPERATIONAL; build 24, week 29 of 2026, HCI subversion 0x3118). Switching the driver does not reset the card.
- `bumble-intel-util bootloader usb:8087:0033` puts the card back into its bootloader (RAM only); WinUSB stays bound afterwards.
- Bootloader info: platform 0x37, hardware variant 0x19 (GARFIELD_PEAK, accepted by Bumble), CNVI 0x1040, CNVR 0x0041, so firmware `ibt-1040-0041`; secure boot engine ECDSA.
- Bumble bug: loading firmware hangs after the first Secure Send. The bootloader replies on the bulk endpoint, and Bumble's `AclPacketSplitter` (added in e44eaf2, 2026-06-03) reads the 6-byte event `0E 04 01 09 FC 00` as the start of a 2305-byte ACL packet. Workaround in `src/az100/intel_card.py` (pass bulk data through while loading). With it, `ibt-1040-0041.sfi` from linux-firmware loads in 1.7 s.
- linux-firmware `ibt-1040-0041` runs as build 75, week 39 of 2026, HCI/LMP 5.4, subversion 0x314b. Same LE features, commands, codecs and buffers as the Windows driver's firmware.
- **Stage 1 criterion met**: CIS central supported, plus LE Set CIG Parameters, Create CIS, Remove CIG, Setup ISO Data Path, Set Host Feature, Read Buffer Size v2, Read ISO TX Sync, Read ISO Link Quality, ISO test commands.
- Buffers: ISO 8 x 248 bytes, LE ACL 6 x 251, ACL 4 x 1021. LE max data length 251 bytes / 2704 us. 12 advertising sets.
- LE features include 2M PHY, Coded PHY, extended advertising, power control, path loss monitoring, connection subrating, CIS central and peripheral. **No isochronous broadcaster** (no Auracast transmit); irrelevant for unicast to the AZ100.
- `Read Local Supported Codecs v2` lists LC3 with transport LE_CIS and Transparent with LE_CIS. Our plan is to encode LC3 on the PC and send it over HCI (transparent). Whether the LC3 entry means in-controller encoding usable over HCI is not known; probably it is the audio-DSP offload path, which this PC lacks (unverified).
- `LE Read Minimum Supported Connection Interval` is not supported.
- HCI round trip over WinUSB (`HCI_Read_Local_Version_Information`, n=20): median 2.0 ms, min 1.9 ms, max 2.1–6.2 ms.

## AZ100 over LE Audio from Bumble (2026-11-30, session 0c84cf41, `az100-earbuds-info`, reports in `reports/`)

- Chipset: Airoha (DIS manufacturer "Airoha", model "AIROHA-DIS-EXAMPLE"), firmware revision "JNZ1ZE 1.040". GAP name "Technics EAH-AZ100".
- `AA:AA:AA:AA:AA:02` = right earbud (Sink/Source Audio Location FRONT_RIGHT, CSIS rank 2). `AA:AA:AA:AA:AA:01` = left (FRONT_LEFT, rank 1). Both use their public address in advertising.
- Advertising (pairing mode and normal): extended, connectable, undirected, primary and secondary PHY 1M, SID 0; AD types name, service UUIDs, service data (ASCS, BASS, CAS, TMAS), appearance, RSI.
- GATT: GAP, GATT, DIS, Battery, PACS, ASCS, BASS, CAS, CSIS, MICS, TMAS, VCS, 0x2454, 0xFE2C (Fast Pair) and two vendor 128-bit services. ATT MTU 247 accepted. PACS/CSIS need an encrypted link.
- PACS (same on both, Sink and Source identical): 4 LC3 records, one per rate: 16 kHz 30–40 octets, 24 kHz 45–60, 32 kHz 60–80, 48 kHz 75–155; frame durations 7.5 and 10 ms; 1 channel; 1 frame per SDU; metadata preferred context UNSPECIFIED. Supported and available contexts: all, including GAME.
- ASCS: 2 Sink ASEs (ids 1, 2) and 1 Source ASE (id 3) per earbud, all IDLE.
- CSIS: set size 2, SIRK type **plaintext**, lock 1 (unlocked). The SIRK resolves the other earbud's RSI (our `rsi_matches` byte order is right).
- **Latency (Config Codec, Codec Configured state, both earbuds identical):** presentation delay 20–40 ms (preferred also 20–40 ms) for every setting and target latency. Target "low latency": RTN 2 and max transport latency 8 ms (7.5 ms frames, 16–32 kHz) or 10 ms (10 ms frames); at 48 kHz RTN 5 and 15 ms (48_5, 7.5 ms) or 20 ms (48_6, 10 ms). "Balanced" and "high reliability" are the same: RTN 13, 75–100 ms. Preferred PHY 2M, unframed supported.
- Rough floor (frame + max transport latency + min presentation delay, PC side not included): 32 kHz 7.5 ms about 35.5 ms; 48 kHz 7.5 ms about 42.5 ms. Compare about 150–250 ms estimated for Bluetooth Classic now.
- Pairing: LE Secure Connections, Just Works, bonding, works in pairing mode, each earbud paired separately (both are in pairing mode together).
- Outside pairing mode the earbuds only accept connections from a bonded identity. A connect from an unknown address times out at the link layer.
- Bumble pitfall: with `PairingConfig(identity_address_type=None)`, Bumble distributes the controller's **public** address as our identity even when we connect from a static random address. The earbuds then ignore the static address but accept the public one (tested: connect from `D4:E9:…` public, encrypt with the stored LTK, read battery). Since Windows' bond uses the same public identity, our first pairing most likely replaced Windows' LE bond in the earbuds. Fix: `identity_address_type=RANDOM` (`earbuds_info.just_works_pairing`).
- Bumble pitfall: cancelling `Device.connect()` from outside (`asyncio.wait_for`) does not cancel the controller's LE Create Connection; the controller connected later on its own. Use `connect(timeout=...)`, which sends LE Create Connection Cancel.
- The very first run lost the link during service discovery right after pairing; the reason was not captured and it did not happen again.
- (2026-11-30 19:08) Fix verified: after pairing both earbuds with `identity_address_type=RANDOM` (`--forget`), both reconnect outside pairing mode from our static address `CC:CC:CC:CC:CC:01` and encrypt with the stored keys. Both links can be open at the same time. Bonds are in `state/keys.json`, the SIRK and member list in `state/earbuds.json` (not in git).

## LC3 on Windows (2026-11-30, session 0c84cf41)

- `lc3py` has no Windows wheel and no sdist on PyPI for Python 3.13 (`pip index versions lc3py`: none).
- google/liblc3 at f9c127f (2026-10-23) builds as the `lc3py` package with `CC=gcc pip install third_party/liblc3` (meson-python; meson and ninja come from pip; MinGW-w64 gcc 13.2 from PATH). The DLL (`.lc3py.mesonpy.libs/liblc3-1.dll`) imports only KERNEL32 and msvcrt, so no MinGW runtime is needed. `scripts/setup.ps1` does this.
- LC3 at 48 kHz / 7.5 ms: 360 samples per frame, encoder delay 192 samples = 4.0 ms (same 4 ms at 32 kHz / 7.5 ms). A 1 kHz tone survives an encode/decode round trip at 117 bytes (RMS within a few %).
- Bumble marks `Device.setup_cig`, `create_cis` and `accept_cis_request` as experimental (`FutureWarning: Only for testing`). They work against Bumble's own ASCS server in a 3-device virtual test (`tests/test_unicast.py`).
- Bumble c58b8f6 has the opcode for LE Read ISO Link Quality but no command class; `src/az100/unicast.py` defines it.

## First LE Audio stream to the AZ100 (2026-11-30 20:32, session 0c84cf41, `az100-tone`, report `reports/tone-20261130-203208.json`)

- **Works: the user heard the tone on both earbuds.** 48_5 (48 kHz, 7.5 ms, 117 B), target latency low, Config QoS with RTN 5, max transport latency 15 ms, presentation delay 20 ms, context MEDIA. Each earbud: Sink ASE 1, one CIS (left CIS 1 handle 0x900, right CIS 2 handle 0x901), 10 s = 1333 frames each.
- CIS chosen by the AX211: ISO interval 7.5 ms, NSE 3, BN 1, FT 2, max PDU 117, PHY 2M, **transport latency C->P 12.732 ms** for both, CIG sync delay 5.232 ms, CIS sync delay 5.232 / 4.330 ms.
- The AX211 reports Number of Completed Packets for each ISO SDU, so pacing by completions works (0 stalls). Python write interval: mean 7.49 ms, stdev 1.2–1.4 ms, p99 10–11 ms, **max 24.6 ms** (completions sometimes arrive bunched; whether these gaps cause dropouts with queue depth 2 is not known yet). LC3 encode in Python: 0.1 ms per frame (max 0.37 ms).
- ISO link quality after 10 s: left 0 flushed, 127 retransmitted, 8 CRC errors; **right 22 flushed** (1.7 % of SDUs never acknowledged within the flush timeout), 99 retransmitted, 7 CRC errors. tx_unacked 0 on both.
- Latency budget (computed, not measured): frame 7.5 + LC3 delay 4.0 + queue up to 7.5 + transport 12.7 + presentation delay 20 = **about 52 ms** from the first sample of a frame to the earbud's speaker. PC-side capture (stage 4) comes on top.
- Connecting while the earbuds were switched off: `Device.connect(timeout=20)` simply waited; the user switched them on within the timeout and the run went through.
- (2026-11-30 20:36, `az100-tone --continuous --seconds 15`, report `reports/tone-20261130-203600.json`) Steady tone, same settings: left 0 flushed / 62 retransmitted; right **19 of 2000 flushed (0.95 %)** / 112 retransmitted. Write interval stdev 0.87 ms, max 20.2 ms, one gap over 2 intervals per side. **The user heard no clicks or gaps**: the earbuds conceal single lost 7.5 ms frames well. These settings (48_5, RTN 5, queue depth 2) are good enough to go on.
- `az100-tone --file` plays any audio file through ffmpeg (on PATH: ffmpeg n4.4 in `D:\Programy\...`); left/right channels go to the left/right earbud. Tested with generated WAV files in `tests/test_unicast.py`, not yet listened to on the earbuds.

## Capturing Windows audio (2026-11-30, session 0c84cf41, experiments in the scratchpad, `src/az100/capture.py`)

- Audio endpoints on this PC: outputs "M27Q P (NVIDIA High Definition Audio)" (monitor, Windows default) and "Realtek Digital Output (Realtek USB Audio)" (S/PDIF); input "Microphone (Logitech Mic (Communicate STX))" (webcam, usable for an acoustic latency test). No VB-Cable. On 2026-11-30 both outputs were muted at volume 0 (read with pycaw).
- `sounddevice` 0.5.6 (PortAudio 19.7.0-devel) has no WASAPI loopback. `PyAudioWPatch` 0.2.12.9 and `soundcard` both list loopback devices for both outputs. We use PyAudioWPatch (PortAudio callback).
- **WASAPI loopback delivers nothing while nothing plays** (0 callbacks in 1 s of silence), so the stream must send silence itself.
- **Loopback records after mute/volume**: with the output muted at 0, a played click came back at about −106 dBFS (4.8e-6). The captured output must be unmuted; its Windows volume then acts as the earbud volume.
- While playing: callbacks of 120 frames (2.5 ms) at a mean of 2.49 ms, max gap 15–16 ms (the 10 ms WASAPI period, re-chunked by PortAudio). PortAudio reports 22 ms input latency for the loopback stream and 22 ms output latency for a 120-frame output stream.
- `LoopbackCapture` + `FrameReader` smoke test (S/PDIF loopback, consumer every 7.5 ms, target 15 ms): settles within about 2 s, then buffer 9.9–19.9 ms (mean 14.3 ms), no drift corrections for the remaining 6 s, 0 underruns in 10 s.

## Windows audio on the AZ100 (2026-11-30 20:50, session 0c84cf41, `az100-play --device "Realtek Digital Output" --seconds 60`, report `reports/play-20261130-205027.json`)

- **Works: the user heard Windows audio on both earbuds.** Loopback of "Realtek Digital Output" (unmuted, volume 0.26), 48_5, RTN 5, presentation delay 20 ms, jitter buffer target 15 ms, queue depth 2. Transport latency again 12.732 ms on both CIS.
- First ~12 s nothing played in Windows: silence frames, buffer 0. When playback started: 1 underrun at the transition, then squeezing (254 samples in total) brought the buffer to the target within about 3 s.
- Steady state for the last ~35 s: buffer 9.8–22 ms (mean 15.0), **0 underruns, 0 drift corrections**, one send gap over 2 intervals. Totals for 60 s: 8004 frames, 1992 silence frames, 2 underruns.
- Right earbud: 34 flushed SDUs, all in the first 5 s (while sending silence right after setup), then none. Left: 0.
- Latency budget (computed): frame 7.5 + LC3 4 + queue up to 7.5 + transport 12.7 + presentation 20 + jitter buffer 15 = **about 67 ms**, plus the Windows audio engine and loopback period (not measured, probably 10–20 ms). The minimum buffer fill of 9.8 ms suggests the 15 ms target could be lowered by a few ms.

## Latency measurement setup (2026-11-30, session 0c84cf41, dry runs without the earbuds)

- `time.perf_counter()` and PortAudio's stream time are the same clock (QueryPerformanceCounter; difference 5 µs).
- PortAudio WASAPI `input_buffer_adc_time` is not usable: it is 8–15 ms *after* `current_time` in the callback. `az100-latency` derives sample times from block arrivals instead (least delayed block).
- **A->B, from handing a click to Windows ("Realtek Digital Output", 120-frame shared-mode stream) to its arrival in our loopback capture: 18–22 ms**, constant within a run (Windows audio engine + loopback period).
- The Logitech webcam microphone gates noise to near silence (RMS about 2.5e-5), but room noise (speech etc.) reaches raw amplitude 0.2 at 2 kHz. Detection therefore uses a matched filter against the click, a threshold set from the noise in the 1.5 s before the first click, and median-based outlier rejection.

## First acoustic latency measurement (2026-11-30 21:02, session 0c84cf41, `az100-latency`, report `reports/latency-20261130-210157.json`)

- Setup: 48_5, RTN 5, presentation delay 20 ms, jitter buffer 15 ms, queue depth 2; clicks into "Realtek Digital Output" at Windows volume 0.54; one earbud held against the Logitech webcam microphone; 16 of 20 clicks heard (12–15 missed in a row, probably the earbud moved), 0 rejected.
- **A->B (handed to Windows -> our loopback): 19.6 ms**, stdev 0.0.
- **B->C (loopback -> LC3 frame to the controller): 24.1 ms** (23.6–25.1): jitter buffer about 15 ms + one 7.5 ms frame + encode.
- **C->D (frame to the controller -> microphone): 99.5 ms** (98.5–100.0).
- **A->D total: 143.2 ms including the microphone's own delay** (stdev 0.1 ms, extremely constant); 121.2 ms after subtracting the 22 ms input latency PortAudio reports for the mic.
- Expected C->D from the parts: queue up to 7.5 + transport 12.7 + presentation delay 20 + mic 22 = about 55–62 ms. **About 40 ms is unexplained**: either the AZ100 renders later than its declared presentation delay (DSP), or the webcam mic's processing (its noise gate) adds delay that PortAudio does not report. A calibration of the mic with a wired output is needed to split it.
- (2026-11-30 21:05–21:10) After the user plugged wired headphones into the PC's front jack ("Słuchawki (Realtek USB Audio)", a new active output), the Logitech webcam microphone stopped delivering audio: the WASAPI stream opens and reports active, but no callback ever comes and a blocking read hangs (with or without other streams). PnP still says OK. It had worked at 21:02. Probably the webcam was reset when the front jack was plugged in (shared front-panel header). `az100-latency` now stops after 2 s with a clear message when the mic delivers nothing.
- Windows endpoint names on this PC are partly Polish ("Słuchawki", "Głośniki"); the tools now force UTF-8 output so printing them does not crash a piped stdout (cp1252).

## Wired reference and what the latency numbers mean (2026-11-30 21:10, session 0c84cf41, `az100-latency --reference`, report `reports/latency-20261130-211029.json`)

- After replugging the webcam its mic worked again. Clicks into wired headphones on the PC's front jack ("Słuchawki (Realtek USB Audio)", volume 0.4), headphone held against the same Logitech mic, quiet room: **20 of 20 heard, A->D 124.0 ms** (123.8–124.1), click level 6.3 vs noise 1.2e-5.
- **Same mic, same method: AZ100 over our LE Audio path 143.2 ms vs wired front headphones 124.0 ms, so our path is about 19 ms slower than wired headphones on this PC.** The microphone's own delay cancels out in this difference, so it is the most reliable number.
- Splitting the absolute numbers needs one assumption. The radio part C->ear is at least transport 12.7 + presentation delay 20 + average queue wait about 3.75 = about 36.5 ms. If the earbuds render at their declared presentation delay: webcam mic delay about 63 ms (PortAudio reports only 22 ms), wired front headphones about 61 ms from handing audio to Windows to the ear, **AZ100 about 80 ms** (A->B 19.6 + B->C 24.1 + C->ear about 36.5), matching the computed budget. If the earbuds add processing on top, the AZ100 figure is higher, up to about 121 ms (the mic's reported 22 ms as the only mic delay).
- Consequence for tuning: compare runs of `az100-latency` with each other (the mic delay is the same in every run), not with the absolute budget.

## Latency tuning screening, no microphone (2026-11-30 21:15–21:20, session 0c84cf41)

Sound quality kept: 48_5 throughout (48 kHz, 7.5 ms, 117 B = 124.8 kbps per channel). User's condition: nothing below normal AAC.

- **Jitter buffer** (`az100-latency --no-mic --sweep "15:2,10:2,8:2,6:2,10:1,8:1,6:1"`, report `reports/latency-20261130-211651.json`, 12 s per step): B->C 24.5 ms at 15 ms (1 underrun, at the start), 22.5–22.9 ms at 10/8/6 ms but with 19/139/164 underruns per 12 s. A smaller target does not lower the latency much: WASAPI loopback delivers 10 ms bursts, consuming 7.5 ms frames from them needs about 12–15 ms, and every underrun inserts silence that brings the delay back. **Keep 15 ms.** (The real limit is Windows' 10 ms audio engine period.)
- Queue depth 1 does not change B->C (it acts after the send, one ISO interval), but shows more send gaps over 2 intervals (1–6 per 12 s vs 0–3 at depth 2), each a possible missed ISO event.
- **Retransmissions / max transport latency** (`az100-tone --continuous --seconds 15`): RTN 5 / 15 ms (earbuds' preference): transport latency 12.732 ms, NSE 3, FT 2; right 19/2000 flushed. RTN 3 / 10 ms: 7.036 ms, NSE 4, FT 1; right 35/2000 flushed, 3 unacked. **RTN 2 / 8 ms: 5.232 ms, NSE 3, FT 1; right 22/2000 flushed (1.1 %), left 0.** The earbuds accept these QoS values. RTN 2 / 8 ms saves 7.5 ms with about the same loss as before (the right earbud loses 1–2 % per run in every setting).
- **With the microphone** (`az100-latency --rtn 2 --max-transport-latency-ms 8 --sweep "15:2,15:1"`, report `reports/latency-20261130-212018.json`, earbud against the webcam mic): RTN 2 / 8 ms with queue depth 2: **A->D 139.2 ms** (4 clicks; baseline with RTN 5 / 15 ms was 143.2 ms, a different session); then **queue depth 1: 132.6 ms** (5 clicks; the switch is visible click by click: 139.2, 138.4, 136.2, 133.8, 132.6). Depth 1 saves 6.6 ms within the same session. The RTN gain across sessions (4 ms) is smaller than the 7.5 ms the controller reports; the mic's delay may differ by a few ms between sessions, so compare inside one session where possible. Underruns 0–1, flushed 0–1 per 13 s.
- That run detected only 12 of 32 clicks although every click window peaked at 1.5–3.3 (noise before the clicks 4e-5): the old "90th percentile x 15" rule threw them away. Detection now requires 30 % of the median click peak instead, and every run saves the mic recording as `reports/latency-mic-*.wav`.
- With RTN 2 / 8 ms and depth 1 the AZ100 path is about 132.6 ms vs 124.0 ms for wired headphones (same mic, different sessions): **about +9 ms over wired**, down from +19 ms.

## Queue depth 1 with music (2026-11-30 21:24–21:30, session 0c84cf41, `az100-play --depth 1 --seconds 60`, RTN 2 / 8 ms, the user listening)

- Run 1 (plain): send gaps over 2 intervals 9, squeezed 2591 samples, **skipped 4747 samples** (two backlog drops, the larger about 51 ms of audio at 55 s), 2 underruns. Late completions make the controller miss ISO events; the ring then grows and gets squeezed or skipped (audible).
- Run 2 (GC frozen + threshold 50000, link-quality HCI query moved out of the send loop): gaps 3, squeezed 1676, skipped 0, underruns 0.
- Run 3 (+ process HIGH_PRIORITY_CLASS, asyncio thread THREAD_PRIORITY_HIGHEST; needs ctypes HANDLE types, otherwise SetPriorityClass silently fails): **gaps over 2 intervals 0 in all 11 periods, longest send gap 11.8 ms, squeezed 403 (start-up and one event at 55 s), skipped 0, 1 underrun** (with no send gap, probably a gap in Windows' own audio). Right earbud flushed about 20 per run, left 0, as with depth 2.
- So depth 1 needs the realtime hints (`unicast.realtime_hints`, applied by `play.stream_live`). They need no admin rights; the process uses about 0.2 ms CPU per 7.5 ms frame, so HIGH priority should not take time from a game.

## The one glitch at the end of run 3: a late Windows burst, not the radio (2026-11-30 21:35, session 0c84cf41, report `reports/play-20261130-212804.json`)

- The user heard exactly one glitch near the end of run 3. It is the single underrun in the 50–55 s period: the ring held 358–359 samples (fill_min 7.5 ms) when a 360-sample frame was due, i.e. **1–2 samples short**. The send loop had no gap there (longest 8.9 ms) and the capture callback count was normal (2000 per 5 s), so one WASAPI loopback burst arrived a little late.
- The old reader answered any shortfall by padding with zeros and priming again: a hard cut, one silent 7.5 ms frame, a refill to 15 ms (fill max 27.4 ms) and 122 samples squeezed afterwards. That is what was audible.
- In steady state the ring is 10–20 ms full before each read (10 ms bursts against a 15 ms target), so the margin over one frame is only 2.5 ms. Simulation (`FrameReader` with one burst late; 90 cases: 3 different bursts x 30 phases of bursts vs frames): with the old reader, one burst 3 ms late glitched in 8 % of the phases, 4 ms late in 19 %, 5 ms late in 32 %; up to 2.5 ms late never glitched.
- Fix: a ring at most a quarter frame short (90 samples, 1.9 ms) is now stretched to a full frame and playing goes on (`short_reads` in the statistics). In the same simulation, nothing glitches up to 5 ms late, and only 13 % of phases glitch at 6 ms late. Steady random burst jitter up to 5 ms gave no underrun in either reader, because the fill target absorbs it. Test: `tests/test_capture.py::test_one_late_burst_is_concealed_at_every_phase`. Latency is unchanged (same 15 ms target).

## Dropouts at depth 1: the AX211 reports an unacknowledged SDU ~11 ms late (2026-11-30 21:40–22:25, session 0c84cf41, `az100-play --trace`)

- A 3-minute music run at depth 1 (report `reports/play-20261130-214132.json`) had dropouts the user heard ("short dropout, maybe 10 times, various intensity"). Underruns 0 and short reads 0: not the capture side. There were 24 send gaps over 2 SDU intervals, **each one 18.0 ms long (17.98–18.14 ms)**, and about 22 ISO events went out without our SDU (sends counted against elapsed time).
- `az100-play --trace` (new, `src/az100/trace.py`) timestamps every hop: our send, the USB OUT transfer done (libusb thread), the NOCP event off the wire (libusb thread), Bumble handling it in the asyncio loop, the next send. Normal medians: USB OUT 0.6 ms, controller (OUT done to NOCP) 6.4 ms, loop 0.1 ms, ours 0.1 ms. **In almost all gaps the controller hop took 17 ms**; the host side was on time (reports `play-20261130-214744.json`, `play-20261130-215202.json`).
- The cause, from the ISO link-quality counters: **every period with send gaps has a matching rise of Tx_UnACKed_Packets, and the counts match one to one** (24 gaps / +30 unacked, 6/6, 9/10, 0/0 over four runs). When an earbud does not acknowledge an SDU by its flush point, the AX211 reports that completion ~11 ms late, while the other CIS's completion arrives on time. Waiting for it made the next SDU miss its ISO event as well, so one radio loss became a longer dropout. Tx_Flushed_Packets did not move: the controller always had the SDU in time.
- Wi-Fi is not involved: the AX211's Wi-Fi was off from the start (user).
- How often an earbud misses an SDU varies with the radio conditions: 0–30 unacked per 2–3 minutes in these runs, mostly on one earbud at a time.
- Ruled out: a deadline from our own cadence (send once a completion is 1.5 ms overdue). Bumble's one ISO queue emits "flow" for both CIS, so the on-time CIS reset the late one's deadline, and chasing the normal ±2.5 ms jitter of the completions gave 30–160 needless early sends per 5 s. That run had 25 missed events (report `play-20261130-215448.json`). Also tried and dropped: a 0.5 ms GIL switch interval (no measurable gain).
- Fix (`unicast.CigPacer`, `az100-play --cis-grace-ms`, default 1.5): once one CIS has room, the other gets 1.5 ms; then the SDU goes out anyway, at most one over its depth. **Two 2-minute music runs: 3 and 14 unacked SDUs, 3 and 14 sends without waiting, 0 missed events, no send gap over 14.1 ms, 0 underruns** (reports `play-20261130-220441.json`, `play-20261130-222001.json`). The card accepts the next SDU while it handles the unacknowledged one. **The user listened to the second run: "clean".**
- What can still be heard is the unacknowledged SDU itself when the earbud really missed it (7.5 ms, concealed by the earbud's PLC). More retransmissions (RTN 5 / 15 ms, FT 2) would cover more of these, at +7.5 ms transport latency.
- Minor: in every run the asyncio loop handled one completion ~5 ms late at about 46.6 s and 93.4 s (probably a garbage collection at a fixed allocation count). It stays within the slack and caused no missed event.
- asyncio timers on this PC (`wait_for` with a 3.5 ms timeout): 12.2 ms late without timeBeginPeriod, 0.7 ms median / 3.4 ms max late with timeBeginPeriod(1). So the timer resolution request does take effect for our console process.

## Tray app on the real card (2026-11-30 22:34–22:41, session 0c84cf41, `az100-tray`, log `reports/az100-tray.log`)

- Start to streaming: card reset 0.1 s (firmware already in RAM from earlier runs), both earbuds connected 0.5–1.5 s later (they were out of the case), stream set up in 7.5 s (Config Codec ... Streaming; most of it GATT work, a candidate for speeding up), so about 9 s from start to sound.
- Earbuds into the case: both disconnect with reason 0x15 (remote device terminated). Out again: connected within 1 s, sound about 8 s later. The user confirmed sound came back.
- Closing a session with earbuds that already left took 20 s (four 5 s GATT/HCI timeouts); `unicast.close_session` now skips earbuds whose connection is gone (0.2 s).
- If an earbud drops while a GATT request to it is pending, Bumble cancels that request's future: the CancelledError is not an `Exception`, escaped every handler and ended the service thread (the tray icon stayed blue). Now handled as an ordinary problem (`unicast.cancelled_inside`), and the tray restarts the service thread if it ever ends unexpectedly.
- One earbud put away first, the other later: the service reconnected the remaining one, waited 8 s for the other, saw it leave too and went back to waiting. Both out again: streaming. No crash.
- The default-output switch works (IPolicyConfig through pycaw, no admin): with Realtek Digital Output as the stand-in device only the communications role had to move; it moved back at the end of each stream and on Quit.

## Switching the card's driver from the tray (2026-11-30 23:20–23:30, session 0c84cf41, `reports/card-mode.log`)

- SetupAPI lists five compatible drivers for the card without admin rights: Intel ibtusb 22.160.0.3 (oem102), 22.190.0.2 (oem158), 24.70.0.4 (oem197, "Best Ranked", rank 00FF0000), the Intel extension ibttileliteext (oem155) and Zadig's libwdi WinUSB package (oem175, rank 00FF0001). So any fresh install of the device picks Intel's driver; WinUSB only stays because it is the configured driver.
- One-time setup (one UAC prompt, accepted by the user) registered two on-demand scheduled tasks under `\AZ100\` that run `az100.card_mode switch le|windows` with highest privileges; switching afterwards needs no prompt.
- **Windows -> LE Audio works without a reboot:** DiInstallDevice of the libwdi package, card back on WinUSB in 4 s; the tray then restarted the card into its bootloader (Intel reset command) and loaded our firmware; both earbuds streaming 15 s after the click.
- **LE Audio -> Windows with DiInstallDevice of Intel's package (on the running device) left Windows wanting a reboot** (`DEVPKEY_Device_IsRebootRequired` true, no Bluetooth child devices, the Bluetooth stack did not start), although our transport was closed. `pnputil /restart-device` is "not supported on this OS product" (Windows 11 Home) and refused a device pending reboot; removing the device (CM_Query_And_Remove_SubTree, no veto) and scanning left it at CM_PROB_WILL_BE_REMOVED until a reboot. The Windows direction now uninstalls the device entry (DiUninstallDevice, packages stay) and scans for hardware, as `ROLLBACK.md` does by hand, so Windows installs its best-ranked driver (Intel) like for a newly plugged adapter. Not tested yet (needs the reboot first).

## Card mode switch works both ways without a reboot (2026-11-30 23:28–23:37, session 0c84cf41, `reports/card-mode.log`, `reports/az100-tray.log`)

- After one reboot (to clear the pending state from the first attempt), the user switched from the tray twice each way; the user confirmed both directions work and the Bose plays in Windows mode.
- **Windows -> LE Audio:** DiInstallDevice of the libwdi package, mode reported 1.7 s after the click; restart into the bootloader and our firmware 4.4 s; both earbuds connected 0.5 s later; streaming 13 s after the click (most of it the 7.6 s stream setup).
- **LE Audio -> Windows:** DiUninstallDevice of the device entry plus `pnputil /scan-devices`: Windows installed its best-ranked driver (Intel 24.70.0.4) by itself, no reboot, 6.7 s after the click; Windows then reconnected the Bose.
- The tray polled the card's driver every 10 s with PowerShell (`driver_check`); under pythonw every call opened a console window, which the user saw flashing. Now `card_mode.card_service()` reads the driver service through SetupAPI (2 ms, no process) and the remaining PowerShell calls use CREATE_NO_WINDOW.
- Running the elevated switch task from a Claude session is refused by the Claude Code permission classifier: driver changes stay with the user (tray menu or `az100-card-mode`).

## "Huge reverb" on the AZ100: Windows sound effects on the captured output (2026-11-30 23:40–23:55, session 0c84cf41)

- The user heard heavy reverb through our LE Audio stream, but not over AAC from Windows or LE Audio from the phone.
- Not the earbuds being out of step: the new in-step check (LE Read ISO TX Sync on both CIS, frame time = time stamp - sequence number x 7.5 ms) measured an offset of 0 us and made no correction during the reverb. (Bumble c58b8f6 parses this command's Time_Offset as 4 bytes, the spec and the AX211 send 3; `unicast.py` registers a fixed class.) The check stays in `play.SyncWatch` as a safeguard: earlier tray sessions had 30 s periods where the left CIS needed the grace rule on most frames (`late sends [2491, 7]`), which would be the sign of a one-frame offset; no offset has been measured so far.
- The source: Realtek's effect plug-ins (APOs: SFX `RtkMicUUn64.dll` CRtkAPOSFX, MFX CRtkAPOMFX, EFX CRtkAPOEFX; Realtek Audio Universal Service) on "Realtek Digital Output", with audio enhancements on. WASAPI loopback records after them. Measured by playing one 5 ms click into the output and recording its loopback: tail -24 dB at 20 ms, -32 dB at 200 ms, -35 dB at 400 ms, -48 dB at 800 ms (a room reverb). With *Audio enhancements: Off* (set by the user; `{1da5d803-d492-4edd-8c23-e0c0ffee7f0e},5 = 1` in the output's FxProperties): -192 dB right after the click, i.e. digitally dry.
- `audio_output.effects_warning()` reads that registry flag and the APO lists (no admin); the tray status and `az100-play` now warn when the captured output has effects on.

## Earbud buttons, pairing from the tray, other headphones (2026-12-01 00:10–00:40, session 0c84cf41)

- **Earbud buttons work on the AZ100** (user confirmed; log: `earbud button: PAUSE -> done`, `PLAY`, `NEXT_TRACK`). The earbuds found our new Generic Media Control Service and its CCID without re-pairing; Bumble's Device already serves the Generic Attribute service with Service Changed and Database Hash. Commands go to the current Windows media session through WinRT (`winrt-Windows.Media.Control` 3.2.1); its playback status (4 playing, 5 paused) drives our Media State. Bumble's own GMCS is a test stub (empty values, the control point only acknowledges).
- **Pairing from the tray works on the card** (user confirmed): `Technics EAH-AZ100`, both earbuds (`AA:AA:AA:AA:AA:02/P`, `AA:AA:AA:AA:AA:01/P`) and the SIRK in 18 s; the new entry replaced the migrated stage 2 set; streaming 9 s after the window closed.
- pystray accepts menu actions with at most two parameters; a lambda with a default argument crashed the tray at start (no console, so it looked like "the exe does not start"). A test now runs the tray's `main()` up to the event loop and evaluates every menu item.
- Stereo headsets that are one device (PACS locations left+right): `unicast.plan_streams` gives one ASE with both channels per SDU when the sink supports 2 channels, else one ASE per side (two CIS to the same device), else a mono mix. Tested against Bumble's virtual PACS/ASCS (SDUs of 2 x 117 bytes; two CIS on one connection), not on real hardware. The AZ100 path is unchanged (each earbud reports one location).
- Audio modes: the AZ100's PACS allows 48 kHz LC3 at 75–155 octets with 7.5 or 10 ms frames, i.e. at most 124 kbps per channel in every mode, so "quality" can only mean fewer dropouts (more retransmissions, deeper queue), not a higher bitrate.

## Packaging the tray app for other people (2026-12-01, session jovial-feynman-ceec89, task 13)

- **python.org's embeddable Python 3.13.14** (`python-3.13.14-embed-amd64.zip`, SHA-256 `90b4e5b9...ad907`): python.exe, pythonw.exe, python313.dll and the stdlib .pyd files carry a valid Authenticode signature of the Python Software Foundation. With its `python313._pth`, `sys.flags` show isolated=1, ignore_environment=1, safe_path=True, dont_write_bytecode=1 (PYTHONPATH is ignored, measured), **but `site.ENABLE_USER_SITE` is still True**: with `import site` in the `._pth`, `%APPDATA%\Python\Python313\site-packages` would be added if it existed. So the build lists `Lib` and `Lib\site-packages` in the `._pth` and leaves `import site` out.
- **tkinter in the embeddable Python:** python.org's `amd64/tcltk.msi` for the same version (signed by the PSF) extracts with `msiexec /a ... /qn TARGETDIR=...` without admin rights (exit 0). Copying `DLLs\*` (_tkinter.pyd, tcl86t.dll, tk86t.dll, zlib1.dll) next to python.exe, `Lib\tkinter` and `tcl\` under the runtime is enough: `_tkinter` finds `tcl\tcl8.6` under `sys.prefix` by itself; Tk 8.6.15 opens windows.
- **Build result** (`scripts/build_app.ps1` on this PC): app folder 85 MB (runtime + packages, no numpy), installer `LE-Audio-for-Windows-0.1.0-setup.exe` 24.4 MB (Inno Setup 7.1.1, lzma2). Every installed distribution matched `packaging/constraints.txt`. lc3py's wheel (`py3-none-win_amd64`, MinGW-built liblc3) installs into the bundle like any wheel.
- **Inno Setup 7.1.1** (`innosetup-7.1.1-x64.exe` from github.com/jrsoftware/issrc, linked from jrsoftware.org): SHA-256 equals the digest GitHub lists for the asset; signed by "Pyrsys B.V.". `/VERYSILENT /CURRENTUSER /PORTABLE=1 /DIR=...` installs the compiler without admin rights, registry entries or uninstaller.
- **The built app starts and stops:** its tray ran from `build\app\LE Audio for Windows\python\pythonw.exe` beside the user's own (checkout) tray, with its own instance names, an empty data folder and Bluetooth off (the card was not opened). Setup check: card `le` (WinUSB), firmware missing, no "LE Audio" output, no headphones, so the setup guide opened. The quit event (`--quit`, used by the installer and uninstaller) stopped it in under a second ("quit requested by another process", "stopped"). `python.exe -m leaudio.driver_check` from the build reported the card on WinUSB.
- **Firmware without git:** with the pinned linux-firmware commit (3c804b1), `fetch_firmware` needs only HTTPS. Run by the built Python (Windows certificate store), it downloaded Intel's licence and `ibt-1040-0041`; the .sfi is byte-identical to the tested one (SHA-256 `38fd572c...a059`).
- **What Zadig left on this PC:** the WinUSB package `oem175.inf` (provider libwdi, class USBDevice) in the driver store, and a self-signed certificate `CN=USB\VID_8087&PID_0033 (libwdi autogenerated)` in both LocalMachine\Root and LocalMachine\TrustedPublisher. Uninstalling our app leaves them (Card mode needs the package); `docs/INSTALL.md` says how to remove them.
- Not tested yet: running the installer and uninstaller themselves (they need admin rights, the user's step), and the setup guide's buttons by hand.

## Code review fixes (2026-12-01, code-review session, task 15)

- **Bumble's connect waits without limit for bonded headphones with an IRK** (Bumble c58b8f6, `device.py` `connect_le` and `find_peer_by_identity_address`, "TODO: timeout"): when the keystore holds the peer's IRK, `connect()` first scans until an advertisement resolves to the address; the `timeout` argument covers only the LE Create Connection after it. One of the two AZ100 bonds in `state/keys.json` has an IRK (key names checked, no values). `link.connect_bounded` now gives the scan up after the timeout, and only while Bumble is still scanning (`device.is_scanning` and not `is_le_connecting`).
- **Bumble's encryption errors** (`device.py` `encrypt`): a refused key arrives as `hci.HCI_Error` (for example PIN or key missing, 0x06); a link that drops while encrypting cancels the wait (`cancel_on_disconnection`), which reaches the caller as a `CancelledError` that is not ours. Both used to end the card session (firmware reload); now `LostBond` and `PeerLeft` (`link.py`).
- **Bumble answers an ATT Write Request only after the write callback returns** (`gatt_server.on_att_write_request` awaits `write_value`, `att.py`), and sends no response if the callback raises something other than `ATT_Error`. Our media control point callback therefore returns at once (`controls.py`).
- **Folders under a drive root inherit "Authenticated Users: Modify"** (`icacls C:\` on this PC: `NT AUTHORITY\Authenticated Users:(OI)(CI)(IO)(M)`), so an app installed to e.g. `C:\LE Audio` can be changed by every user. `C:\Program Files` grants Users only read/execute; owner TrustedInstaller. `acl.install_protected` on this PC's Program Files: most apps pass in 0.0–1.5 s (dotnet, about 5 s, is the largest); some do not (a file owned by the user, Everyone with write rights, a junction), so the check does find real cases.
- **Windows stamps file times with a coarse clock**: a result file written right after `time.time()` could look older than that time, so `card_mode.request` missed an immediate error and waited 45 s; it now allows one second of slack.
- `gc.freeze()` moves every tracked object, unreachable cycles included, into a generation that is never collected; Bumble's `Connection` and its `gatt_client.Client` reference each other. Running it once per stream in the long-lived tray kept each session's leftovers; now `gc.collect()` comes first and `end_realtime_hints()` unfreezes after the stream.
- **Every two-earbud stream ended with a CancelledError** (seen in `reports/leaudio-tray.log`, 2026-12-01): `play.stream_live` cancelled its in-step check task (`SyncWatch.run`) and then awaited it, catching only `Exception`. So `_stream` never returned normally, the service counted each end as a failure ("Stream failed, trying again: CancelledError()" at 16:22 and 16:25), the count never went back to 0, and the third end (16:57:59) restarted the card with a firmware reload. Now the background tasks are gathered with `return_exceptions=True`.
- **An earbud put back into its case drops its CIS first, its ACL link later**: Bumble logged "no ISO link for connection handle 2305" every ~30 ms for about 1.4 s (each send after the 30 ms stall timeout) before the ACL disconnections (reason 0x15, power off) ended the stream, and closing the session then waited 5 s for the controller to refuse disconnecting the CIS that was already gone (Bumble drops it from `device.cis_links` and emits `disconnection` on the `CisLink`). Now the stream ends with the first CIS gone and `close_session` skips gone CISes.
- The changed `packaging/installer.iss` compiles with Inno Setup 7.1.1 against the task 13 build (output thrown away); install and uninstall themselves are still not run (admin, the user's step).

## Windows Bluetooth after a switch from LE Audio mode (2026-12-01 21:30, session 0c84cf41, Windows event logs and device properties)

- The user saw device scanning in Windows' Bluetooth settings not working "for a long time" after switching to Windows Bluetooth (tray, 20:42:40, the new switch with an admin prompt).
- Intel's driver does replace our firmware: after the switch Windows reports HCI/LMP 5.4, subversion 0x3118 and firmware revision `...1d1a` (week 29 of 2026), i.e. Intel's Windows firmware, not linux-firmware's 0x314b (week 39). So the firmware left by our app is not the cause.
- The card itself was back quickly: device entry removed 20:42:43, scan done 20:42:50, Bluetooth radio OK with only the usual BTHUSB event 18.
- **But every paired device is installed from scratch:** all their device entries (Bose and AZ100 classic, AZ100 LE, AVRCP transports) have first-install time 20:42 today. `DiUninstallDevice` on the card removes its whole device subtree, so the Windows Device Setup Manager sets them up as new devices, with Windows Update driver searches: 44.7 s (20:42:50 to 20:43:35) this time, 21 s on 2026-11-30 23:37 (`Microsoft-Windows-DeviceSetupManager/Admin`, events 112 and 41). Likely the delay the user saw; not yet confirmed by timing the settings page against the log.
- A switch that keeps the device entries (change the driver on the existing device instead of uninstalling it) would avoid the reinstall; `DiInstallDevice` of Intel's package on the running device needed a reboot on 2026-11-30 (above), so that needs an experiment.
- (22:28-22:31, user's test of the new switch, `reports/card-mode.log`, tray log) **Windows direction with disable, install, enable: 3 s**, and the paired Bose reconnected at once. **Back to LE Audio, the old way (DiInstallDevice on the running card) failed:** Windows had to stop its Bluetooth stack, and the removal was vetoed by the Bose's audio endpoint in use (`SWD\MMDEVAPI\{0.0.0.00000000}.{...}`, "Headphones / Bose QC Headphones"). WinUSB was then set but Intel's stack kept running (device node flags `DN_STARTED | DN_NEED_RESTART`), so the tray got `LIBUSB_ERROR_ACCESS` every 15 s and the Windows Bluetooth icon stayed. `current_mode()` already said "le", so choosing LE Audio again did nothing. On 2026-11-30 the same switch worked, probably because no Bluetooth audio was playing then.
- (22:48, user's test, `reports/card-mode.log`) **The half-done switch finished from the tray, without a reboot:** with the Bose disconnected, disable → install WinUSB (no reboot needed) → enable took 0.9 s; `restart_pending()` false afterwards; the earbuds streamed 14 s after the click. **Windows direction kept the device entries:** after the 22:28 switch every paired device (Bose and AZ100, classic and LE) still has first-install time 20:42, i.e. none was set up again.

## Installer test on the user's PC (2026-12-01 23:09-23:20, session 0c84cf41)

- **First install failed at "Saving uninstall information"**: "Cannot call UninstallSilent function during Setup". Inno Setup evaluates the `Check` functions of `[UninstallRun]` entries while installing. Setup did not roll back: files, uninstall entry and Start menu entry were there, only the uninstaller lacked the clean-up. Fixed by running `leaudio.uninstall` from `CurUninstallStepChanged(usUninstall)`.
- With the fixed build: the setup guide downloaded Intel's firmware (linux-firmware 3c804b1) into `%LOCALAPPDATA%\LE Audio for Windows\firmware`, the user picked Realtek Digital Output, pairing worked on the second try (the first timed out on one earbud), streaming at 48_5 / RTN 2 like the source copy.
- **Then the app crashed**: Windows Application log, 23:18:12, `pythonw.exe` faulting module `tcl86t.dll`, exception `0x80000003`, the second the stream started. Each window (setup guide, pairing) had its own `tk.Tk` in its own thread; the stream start's `gc.collect()` (service thread) freed the pairing window that had just closed. Reproduced outside the app: a `tk.Tk` made and closed in a thread, then `gc.collect()` in the main thread prints `Tcl_AsyncDelete: async handler deleted by the wrong thread` and the process exits with code 3. The log had no trace of it (a native abort); the tray now enables `faulthandler` into `leaudio-crash.log`.
- (23:25-23:38) **With both fixes the installer test passed** (user: "All worked"): update over the existing install (the running tray quit by itself, settings and pairing kept), setup guide *Check again*, pairing window, stream restarts, card modes (first switch one admin prompt and prompt-free afterwards), uninstall from Settings > Apps. The uninstall clean-up (`%TEMP%\leaudio-uninstall.log`) quit the tray, switched the card to Windows Bluetooth with disable/install/enable in 2 s, removed the tasks and deleted the data folder; Program Files folder, uninstall entry, all-users Start menu entry and tasks were gone, and the source copy's own Start menu, Startup and desktop shortcuts were untouched.

## The card did not come back from a restart into its bootloader (2026-12-02 18:32, session 0c84cf41, tray log, Device Manager)

- After every switch from Windows Bluetooth to LE Audio, `link.card()` restarted the card into its bootloader (Intel reset command) to replace Intel's firmware with linux-firmware's. In the tray logs that ran 6 times; **the 6th time the card did not come back**: `TransportInitError('device not found')`, then the card's entry was not present and Windows showed `USB\VID_0000&PID_0002\<the card's port>` "Unknown USB Device (Device Descriptor Request Failed)", Code 43. The user recovered it (Device Manager / restart); afterwards the card was on WinUSB with status OK again. Nothing on the card was changed (firmware in RAM).
- The switch itself (disable, install WinUSB, enable) had worked; the failure was the restart about 1.5 s after it. Unrelated to headphones being connected.
- Bumble's Intel driver uses an already running firmware as is (`drivers/intel.py`: "firmware already loaded", then only the DDC is applied), and the Windows driver's firmware has the same LE features, commands, codecs and buffers (stage 1 above). Streaming on it was not measured yet.
- (19:03-19:10, user's listening test) **First stream on Intel's firmware** after a switch back from Windows Bluetooth (the "loading firmware" step took 0.1 s instead of about 2 s, so the running firmware was kept). The user heard, after a while, one earbud sound "a little different" from the other. The host side showed nothing: L-R offset 0 us (worst 0, realigned 0) throughout, unacked left 9 / right 6 after about 2.5 min, late sends 0-10 per 30 s, the same as on linux-firmware earlier the same day (L-R 0 us; unacked 22 / 18). In an A/B test right after (restart, same song on linux-firmware, then switch away and back for Intel's firmware) the user heard no difference on either. Unexplained, not reproduced; if it comes back, note the time and compare the 30 s statistics lines. The earbuds' own timing (CIS sync delay from the link layer) is not visible to the host.

## Installer built by GitHub Actions; hash-pinned wheels (2026-12-02, session optimistic-aryabhata-56efed, task 16)

- **The 26 bundled PyPI wheels, downloaded for `win_amd64`/`cp313`, match the SHA-256 digests PyPI's JSON API lists** for those files, and each wheel's `RECORD` matches the files installed in the tested v0.1.0 bundle (`build\app` from 2026-12-01). So the hashes in `packaging/constraints.txt` (from `scripts/pin_hashes.py`) are the wheels the user tested. Several projects ship many Windows files per release (cffi 100, websockets 154, pillow 83); the pins name the one the build takes, e.g. `cryptography-50.0.2-cp311-abi3-win_amd64.whl`, `psutil-7.2.2-cp37-abi3-win_amd64.whl`.
- **colorama was pinned but never bundled:** click 8.5.1 has no dependencies at all, and in `.venv` colorama is required only by pytest. The v0.1.0 bundle has 29 distributions: 26 from PyPI plus Bumble, lc3py and le-audio-for-windows. Dropped from the pins; the build now also fails on a pin that is not installed.
- **pip (26.3) and hashes:** with `--require-hashes`, `pip download` fails on a changed hash ("THESE PACKAGES DO NOT MATCH THE HASHES", tried with one digit changed). Hashes in a file passed as `--constraint` switch on hash checking for *every* requirement: the install then failed on our own Bumble wheel ("Hashes are required in --require-hashes mode"). So the build downloads with hashes and installs offline (`--no-index --find-links`), which needs no hashes for our wheels.
- **GitHub dispatches only workflows it knows:** `gh workflow run release.yml --ref <branch>` answered "HTTP 404: workflow release.yml not found on the default branch" while the file existed only on the branch. After the workflow had run once from that branch (its `pull_request` trigger), the same command worked.
- **First CI build** (dispatch run 46919213742, commit e4a62cf, `windows-latest`): whole run 3 min 15 s. Of that, `setup.ps1` 76 s, tests 32 s (174 passed, 2 skipped), `build_app.ps1` 61 s (Inno Setup compile 20 s). The runner already has MinGW-w64 gcc 15.2.0 on PATH, so the choco step does nothing there. App folder 85 MB, installer `LE-Audio-for-Windows-0.1.0-setup.exe` 24.5 MB (25,726,115 bytes), smoke test passed with Python 3.13.14 and Tk 8.6. `leaudio-app.json` recorded `commit: e4a62cf` (no `+changes`, so the CI checkout counts as clean), Bumble c58b8f6 and liblc3 f9c127f. The downloaded artifact passed `sha256sum --check --strict SHA256SUMS.txt`, and `Get-FileHash` gave the same hash. The `pull_request` run of the same change recorded the PR's merge commit, as designed.

## Intel AX210 and BE200: what the code needs (2026-12-02, session peaceful-sinoussi-a8029b, task 17; no card used)

- **Bumble c58b8f6** (`bumble/drivers/intel.py`): `INTEL_USB_PRODUCTS` = 8087:0032 (AX210), 8087:0033 (AX211), 8087:0036 (BE200). `load_firmware` accepts hardware variants 0x17, 0x19, 0x1C and both secure boot engines (RSA, ECDSA), and computes the file name `ibt-<CNVI>-<CNVR>` from the card. Nothing in it depends on the USB ID.
- **Linux** (torvalds master, `drivers/bluetooth/btusb_main.c` and `btintel.c`, read 2026-12-02): all three IDs are `BTUSB_INTEL_COMBINED`, and every such device gets `btusb_recv_bulk_intel`, which treats bulk-endpoint data as events while the card is in its bootloader. That is what our bootloader workaround (`intel_card.bootloader_bulk_events`) does; it has no model check, so it applies to all three. Tested on the AX211 only.
- Linux `btintel.c` names the variants 0x17 TyP, 0x19 Slr-F, 0x1C Gale Peak (GaP). It uses the plain `ibt-<cnvi>-<cnvr>.sfi` name below variant 0x1e; only Blazar (0x1e and up) loads `-iml` images and firmware-id names, which `fetch_firmware` skips and Bumble does not know.
- Linux, variants 0x18 and 0x1C only (so the BE200, not the AX211): `classify_pkt_type` re-labels received bulk packets with a connection handle >= 0x900 as ISO data ("controllers with LE audio"). It runs on the receive path (`hci_recv_frame` in `net/bluetooth/hci_core.c`). Playback sends ISO and receives none, so it should not matter now; for a microphone path on a BE200, Bumble's USB splitter would read such packets as ACL.
- **Not checked on a card:** which variant and firmware each new card reports. Expected from Linux and linux-firmware: AX210 variant 0x17, `ibt-0041-0041`; BE200 variant 0x1C, `ibt-0291-0291`. The tray log now shows it at every card start: `Intel card: mode ..., platform 0x37, variant 0x.., firmware ibt-...., secure boot ...` (`intel_card.summary`).
- **Firmware download covers them:** `fetch_firmware` takes every `ibt-XXXX-YYYY.sfi/.ddc` in WHENCE at the pinned commit 3c804b1 (plus copies for links). This PC's `firmware/MANIFEST.json`: 21 pairs, among them `ibt-0041-0041`, `ibt-0291-0291`, `ibt-0093-0291` and `ibt-0190-0291`. So whatever name Bumble computes, the file is there if linux-firmware has it at that commit; nothing to change in `fetch_firmware.py`.
- Before task 17 the AX211's PID was fixed in `paths.CARD_PID`/`CARD_TRANSPORT`, `card_mode.CARD_PREFIX`, `driver_check`'s PowerShell filter, the `--transport` defaults of `leaudio-card-info`, `-earbuds-info`, `-tone`, `-play`, and the setup guide's texts. Now all come from `cards.py` and the present device.
- **Read-only check on this PC after the change** (SetupAPI and Get-PnpDevice, the card was not opened): `Intel AX211 (USB 8087:0033)` on WinUSB, mode `le`, no restart pending, transport `usb:8087:0033`, setup guide step 1 text unchanged. 218 tests pass, 45 of them new (card selection with fake SetupAPI and PnP answers: each card, none, two, unknown PIDs and interfaces).
