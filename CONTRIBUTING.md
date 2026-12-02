# Contributing

Thanks for helping! The most useful contributions right now:

- **Compatibility reports** for your headphones and Bluetooth card (there is
  an issue form for it), including "works fine".
- **Testing the Intel AX210 and BE200.** The app accepts them (USB IDs
  `8087:0032` and `8087:0036`, list in `src/leaudio/cards.py`), but nobody
  has tried them yet. If you have one, a compatibility report helps a lot,
  whether it works or not.
- Bug reports with the relevant part of the tray log.

## Development setup

You need Windows 11, [Python 3.11+](https://www.python.org/), Git and
MinGW-w64 `gcc` (it builds liblc3). Then:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
.venv\Scripts\python -m pytest -q
```

`setup.ps1` clones Bumble and liblc3 at the pinned commits into
`third_party/` and installs everything into `.venv` (no admin rights, does not
touch the card). The tests need no card: anything that would touch hardware
is replaced or skipped. They also run on GitHub Actions for every push and
pull request.

To try changes on real hardware, see [docs/STAGE1_GUIDE.md](docs/STAGE1_GUIDE.md)
(the one-time Zadig step) and [docs/USAGE.md](docs/USAGE.md). Only one program
can use the card at a time: quit the tray app before running the
command-line tools (`leaudio-play`, `leaudio-tone`, ...).

## Where things are

- `src/leaudio/`: the app. `service.py` and `tray.py` are the tray app,
  `unicast.py` / `play.py` the LE Audio stream, `card_mode.py` the driver
  switch, `pairing.py` pairing.
- `docs/FINDINGS.md`: measured facts and what was learned from the hardware,
  with dates and sources. `docs/DECISIONS.md`: why things are built the way
  they are. Read these before changing timing, pacing or the driver switch;
  most numbers there were measured on the card.
- `scripts/build_app.ps1` and `packaging/`: the Windows installer
  ([docs/INSTALL.md](docs/INSTALL.md)).

## Pull requests

- One topic per pull request, with tests for new logic.
- Say how you tested it, and on which hardware if you used any.
- English everywhere: code, comments, docs, commit messages.
- **No personal data in the repository:** no Bluetooth addresses (use
  placeholders like `AA:AA:AA:AA:AA:01`), pairing keys, serial numbers or
  home-folder paths, also not in test data or logs you paste into docs.
- Large changes (a new transport, another codec, a rewrite of a module):
  open an issue first so we can agree on the approach.

Much of this project was written with [Claude Code](https://claude.com/claude-code);
[CLAUDE.md](CLAUDE.md) holds the rules those sessions follow. AI-assisted
contributions are welcome under the same rules as any other.

By contributing you agree that your contribution is licensed under the
project's [Apache License 2.0](LICENSE).
