"""Prints one version's section of CHANGELOG.md: the notes of its GitHub release.

    python scripts/release_notes.py 0.1.0 > notes.md

The section is everything under `## [<version>]` up to the next `## ` heading,
without link definitions such as `[0.1.0]: https://...`. Fails if there is
no such section or it is empty. Used by .github/workflows/release.yml.
"""

from __future__ import annotations

import pathlib
import re
import sys

CHANGELOG = pathlib.Path(__file__).resolve().parents[1] / "CHANGELOG.md"
LINK_DEFINITION = re.compile(r"^\[[^\]]+\]:\s+\S")


def section(text: str, version: str) -> str:
    heading = re.compile(rf"^## \[{re.escape(version)}\](\s|$)")
    lines = text.splitlines()
    start = next((i for i, line in enumerate(lines) if heading.match(line)), None)
    if start is None:
        raise LookupError(f"CHANGELOG.md has no '## [{version}]' section")
    body = []
    for line in lines[start + 1:]:
        if line.startswith("## "):
            break
        if not LINK_DEFINITION.match(line):
            body.append(line)
    notes = "\n".join(body).strip()
    if not notes:
        raise LookupError(f"CHANGELOG.md's '## [{version}]' section is empty")
    return notes + "\n"


def main() -> None:
    if len(sys.argv) not in (2, 3):
        sys.exit("usage: release_notes.py VERSION [CHANGELOG.md]")
    path = pathlib.Path(sys.argv[2]) if len(sys.argv) == 3 else CHANGELOG
    try:
        notes = section(path.read_text(encoding="utf-8"), sys.argv[1])
    except LookupError as error:
        sys.exit(f"error: {error}")
    sys.stdout.buffer.write(notes.encode("utf-8"))


if __name__ == "__main__":
    main()
