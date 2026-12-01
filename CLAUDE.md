# LE Audio for Windows

(Until 2026-12-01 called "AZ100 LE Audio": package `az100`, commands `az100-*`; older entries in `docs/` use those names.)

Goal: send audio from Windows to LE Audio headphones (developed and tested with the Technics EAH-AZ100 earbuds) over Bluetooth LE Audio (LC3), with the lowest possible latency (for gaming). Windows does not offer LE Audio on this PC, so we take over the Bluetooth card (WinUSB) and run LE Audio in our own software.

Language: English everywhere (code, comments, docs, messages to the user).

## Shared memory: rules for every session

Several sessions work on this project. The only shared memory is the set of files in `docs/`, kept in the repository. One session's Claude Code memory is not visible to the others (especially in separate worktrees).

When you start, read:
1. [docs/STATUS.md](docs/STATUS.md): where we are and what is next.
2. [docs/TASKS.md](docs/TASKS.md): who does what. Before starting a task, put yourself down as its owner.
3. [docs/FINDINGS.md](docs/FINDINGS.md): facts established so far. Do not re-check them without a reason.
4. [docs/DECISIONS.md](docs/DECISIONS.md): decisions taken and why. If you find a better solution, you may change a decision: append a new dated entry that says which decision it replaces and why, and mark the old one as replaced (do not delete it).

While working and when you finish:
- Append each new fact (a measurement, a test result, something from library code) to `FINDINGS.md`, with a date and a source.
- Append each new decision to `DECISIONS.md`.
- Update `STATUS.md` and your entry in `TASKS.md`.
- In `docs/`, only append or edit your own sections. Do not rewrite whole files, because other sessions may be editing them at the same time.

## There is only one card

The Bluetooth card is a single device. Only one session may use it at a time. Before any access to the card (WinUSB, Bumble, radio tests), check and take the `Bluetooth card` lock in `docs/TASKS.md`. Release it when you are done. Code, docs and anything that does not touch the card can be done in parallel.

The user's tray app (`leaudio-tray`, `docs/USAGE.md`) holds the card while it runs. Before taking the lock, ask the user to quit it from the tray.

## The repository is public

The repository is on GitHub (`MaciekTK88/le-audio-for-windows`, public once the user says so). Everything in git is public:
- No personal data in tracked files: no Bluetooth addresses (write placeholders like `AA:AA:AA:AA:AA:01`), keys, SIRKs, serial numbers, user names or home-folder paths. They belong in `state/` and `reports/` (not in git).
- The history was restarted on 2026-12-01. The old history (with personal data) is only in the local branch `private-history`. Never push it, and never merge a branch that is based on it (`git merge --allow-unrelated-histories` would publish it). Bring such work over commit by commit: `git cherry-pick -n <commit>`, then `git commit -C <commit> --reset-author` (the author becomes the noreply address). A local pre-push hook refuses both.
- Commits use the GitHub noreply address (set in this repository's git config).

## Safety

- The user makes driver changes (Zadig, Device Manager) and anything that needs administrator rights. You prepare the instructions and say exactly what to select.
- In Zadig, the selected device must be **USB ID 8087 0033** ("Intel(R) Wireless Bluetooth(R)"). Picking the wrong one can disable, for example, the keyboard.
- Nothing is written permanently to the card. Firmware is loaded into its RAM only.
- Switching the card mode (`leaudio-card-mode le|windows`, tray *Card mode*) is a driver change: only the user starts it. The card may be in Windows Bluetooth mode when you start; ask the user before switching it.
- How to restore the normal state: [docs/ROLLBACK.md](docs/ROLLBACK.md).

## Repository layout

- `docs/`: shared memory (see above). `docs/STAGE1_GUIDE.md` is the user's guide for switching the card to WinUSB.
- `src/leaudio/`: Python package (control code on top of Bumble). Command-line tools: `leaudio-check-driver`, `leaudio-fetch-firmware`, `leaudio-card-info`, `leaudio-earbuds-info`, `leaudio-tone`, `leaudio-play`, `leaudio-latency`; the tray app `leaudio-tray` (`service.py`, `tray.py`) for everyday use; `leaudio-card-mode` (`card_mode.py`) switches the card between LE Audio and Windows Bluetooth. Open the card through `intel_card.make_driver` (firmware load with the Bumble bootloader workaround).
- `scripts/setup.ps1`: creates `.venv`, clones Bumble into `third_party/bumble` at the pinned commit and installs everything.
- `scripts/build_app.ps1` + `packaging/`: the installer for other people (`docs/INSTALL.md`); pins for both scripts in `scripts/pins.ps1`. Output in `build/` (not in git). The packaged app keeps its data in `%LOCALAPPDATA%\LE Audio for Windows` (`leaudio.paths`).
- `tests/`: tests that run without the card (`.venv\Scripts\python -m pytest`).
- `third_party/`: local copies of libraries (Bumble, liblc3), not in git.
- `firmware/`: Intel firmware files from linux-firmware (`leaudio-fetch-firmware`), not in git.
- `reports/`: reports read from the card (they contain the card's address), not in git.
- Control code is in Python (Bumble). The audio path moves to Rust or C if Python turns out too slow (see `DECISIONS.md`).
