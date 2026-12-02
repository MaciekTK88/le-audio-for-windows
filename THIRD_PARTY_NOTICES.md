# Third-party software

LE Audio for Windows itself is licensed under the Apache License 2.0
([LICENSE](LICENSE)). It is built on the software below. When you run it from
source, `scripts/setup.ps1` installs these packages into `.venv`. The Windows
installer (`scripts/build_app.ps1`) bundles the same packages (except numpy and colorama;
exact versions in `packaging/constraints.txt`), plus Python itself. Each package's own license file is installed next to it (in its
`*.dist-info` folder).

## Downloaded by you, not included

| What | Where from | License | How it is used |
|---|---|---|---|
| Intel Bluetooth firmware (`ibt-*.sfi`, `ibt-*.ddc`) | [linux-firmware](https://git.kernel.org/pub/scm/linux/kernel/git/firmware/linux-firmware.git) | Intel's firmware license (`LICENCE.ibt_firmware`, downloaded with it) | `leaudio-fetch-firmware` downloads it to your PC. It is loaded into the card's RAM at every start; nothing is written to the card. |
| VB-CABLE | [VB-Audio Software](https://vb-audio.com/Cable/) | VB-Audio's license (donationware) | Optional: a virtual sound output for the headphones. |
| Zadig | [zadig.akeo.ie](https://zadig.akeo.ie/) | GPL-3.0 | You run it once to put the Bluetooth card on Microsoft's WinUSB driver. |

## Python packages

Versions as installed on 2026-12-01. Bumble and liblc3 are built from pinned
commits (see `scripts/setup.ps1`).

| Package | Version | License | Source |
|---|---|---|---|
| bumble | 0.0.238.dev17 | Apache-2.0 | https://github.com/google/bumble |
| lc3py (liblc3) | 1.1.3 | Apache-2.0 | https://github.com/google/liblc3 |
| cffi | 2.1.1 | MIT-0 | https://github.com/python-cffi/cffi |
| click | 8.5.1 | BSD-3-Clause | https://github.com/pallets/click |
| colorama (only for the tests; not in the installer) | 0.4.6 | BSD-3-Clause | https://github.com/tartley/colorama |
| comtypes | 1.5.0 | MIT | https://github.com/enthought/comtypes |
| cryptography | 50.0.2 | Apache-2.0 OR BSD-3-Clause | https://github.com/pyca/cryptography |
| importlib_resources | 7.1.0 | Apache-2.0 | https://github.com/python/importlib_resources |
| libusb-package | 1.0.26.4 | Apache-2.0 (contains libusb, LGPL-2.1-or-later) | https://github.com/pyocd/libusb-package |
| libusb1 (python-libusb1) | 3.4.0 | LGPL-2.1-or-later | https://github.com/vpelletier/python-libusb1 |
| numpy (only `leaudio-latency`; not in the installer) | 2.5.5 | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 | https://github.com/numpy/numpy |
| Pillow | 13.0.0 | MIT-CMU | https://github.com/python-pillow/Pillow |
| platformdirs | 4.14.9 | MIT | https://github.com/tox-dev/platformdirs |
| prompt_toolkit | 3.0.53 | BSD-3-Clause | https://github.com/prompt-toolkit/python-prompt-toolkit |
| psutil | 7.2.2 | BSD-3-Clause | https://github.com/giampaolo/psutil |
| PyAudioWPatch (contains PortAudio, MIT) | 0.2.12.9 | Apache-2.0 | https://github.com/s0d3s/PyAudioWPatch |
| pycaw | 20260927 | MIT | https://github.com/AndreMiras/pycaw |
| pycparser | 3.12 | BSD-3-Clause | https://github.com/eliben/pycparser |
| pyee | 16.1.0 | MIT | https://github.com/jfhbrook/pyee |
| pyserial | 3.5 | BSD-3-Clause | https://github.com/pyserial/pyserial |
| pyserial-asyncio | 0.6 | BSD-3-Clause | https://github.com/pyserial/pyserial-asyncio |
| pystray | 0.19.5 | LGPL-3.0 | https://github.com/moses-palmer/pystray |
| pyusb | 1.3.1 | BSD-3-Clause | https://github.com/pyusb/pyusb |
| six | 1.17.0 | MIT | https://github.com/benjaminp/six |
| typing_extensions | 4.16.0 | PSF-2.0 | https://github.com/python/typing_extensions |
| wcwidth | 0.9.5 | MIT | https://github.com/jquast/wcwidth |
| websockets | 17.4 | BSD-3-Clause | https://github.com/python-websockets/websockets |
| winrt-runtime, winrt-Windows.Foundation, winrt-Windows.Media.Control | 3.2.1 | MIT | https://github.com/pywinrt/pywinrt |

### LGPL components

pystray (LGPL-3.0), python-libusb1 (LGPL-2.1-or-later) and the libusb DLL in
libusb-package (LGPL-2.1-or-later, https://github.com/libusb/libusb) are used
unmodified. They stay separate files that you can replace with your own
build. Their source code is at the links above.

## Bundled only by the Windows installer

| What | License | Source |
|---|---|---|
| Python (embeddable package) | PSF-2.0 | https://www.python.org/ |
| Tcl/Tk (for the setup and pairing windows) | Tcl/Tk license (BSD-style) | https://www.tcl-lang.org/ |

## Trademarks

Bluetooth® is a registered trademark of Bluetooth SIG, Inc. Intel is a
trademark of Intel Corporation. Technics is a trademark of Panasonic Holdings
Corporation. Other names are trademarks of their owners. This project is not
affiliated with or endorsed by any of them.
