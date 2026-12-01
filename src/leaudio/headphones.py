"""Saved LE Audio headphones (state/headphones.json, not in git).

One entry per product: a single headset, or a set of earbuds (members that
share a CSIS set identity key, SIRK). The tray connects whichever saved
headphones show up first. `state/earbuds.json` (the stage 2 format) is still
written for the newest entry, because the command-line tools read it, and an
existing one is taken over as the first entry.
"""

from __future__ import annotations

import dataclasses
import json
from datetime import datetime
from pathlib import Path
from typing import Any

FILE_NAME = "headphones.json"
LEGACY_NAME = "earbuds.json"


@dataclasses.dataclass
class Headphones:
    name: str
    members: list[str]  # identity addresses as stored in the bond keystore ("AA:BB:../P")
    sirk: str | None = None  # hex, for sets
    added_at: str = ""

    @property
    def kind(self) -> str:
        return "earbuds" if len(self.members) > 1 else "headset"


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def load(state_dir: Path) -> list[Headphones]:
    path = state_dir / FILE_NAME
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            known = {f.name for f in dataclasses.fields(Headphones)}
            return [Headphones(**{k: v for k, v in item.items() if k in known})
                    for item in data.get("headphones", []) if item.get("members")]
        except (OSError, ValueError, TypeError):
            return []
    legacy = state_dir / LEGACY_NAME
    if legacy.is_file():  # paired with leaudio-earbuds-info before the tray could pair
        try:
            data = json.loads(legacy.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        if data.get("members"):
            return [Headphones("Earbuds", list(data["members"]), data.get("sirk"),
                               data.get("updated_at", ""))]
    return []


def save(state_dir: Path, items: list[Headphones]) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    data = {"headphones": [dataclasses.asdict(h) for h in items]}
    (state_dir / FILE_NAME).write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    if items:  # the command-line tools use the newest
        newest = items[-1]
        legacy = {"sirk": newest.sirk, "members": newest.members, "updated_at": newest.added_at or _now()}
        (state_dir / LEGACY_NAME).write_text(json.dumps(legacy, indent=2) + "\n", encoding="utf-8")


def add(state_dir: Path, new: Headphones) -> list[Headphones]:
    """Save `new`, replacing any entry that shares a member with it."""
    new.added_at = new.added_at or _now()
    items = [h for h in load(state_dir) if not set(h.members) & set(new.members)]
    items.append(new)
    save(state_dir, items)
    return items


def remove(state_dir: Path, name: str) -> Headphones | None:
    items = load(state_dir)
    gone = next((h for h in items if h.name == name), None)
    if gone is not None:
        save(state_dir, [h for h in items if h is not gone])
        if not [h for h in items if h is not gone]:
            (state_dir / LEGACY_NAME).unlink(missing_ok=True)
    return gone


def describe(items: list[Headphones]) -> list[dict[str, Any]]:
    return [{"name": h.name, "kind": h.kind, "members": len(h.members)} for h in items]
