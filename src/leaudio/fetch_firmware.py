"""Download Intel Bluetooth firmware (ibt-XXXX-YYYY.sfi/.ddc) from linux-firmware.

Why not `bumble-intel-fw-download`: several names on Bumble's list (for example
ibt-0040-1050) are not files in the linux-firmware repository. They are links
declared in the WHENCE file and only created when firmware is installed on
Linux, so a plain download returns 404. Here we parse WHENCE, download the real
files and copy them to the link names.

Everything comes from one pinned linux-firmware commit. firmware/MANIFEST.json
records the commit, the source path and the SHA-256 of every file.
"""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path

from leaudio.paths import FIRMWARE_DIR

LINUX_FIRMWARE_GIT = (
    "https://git.kernel.org/pub/scm/linux/kernel/git/firmware/linux-firmware.git"
)
LICENCE_SOURCE = "LICENSES/LICENCE.ibt_firmware"
LICENCE_FILE = "LICENCE.ibt_firmware"
USER_AGENT = "le-audio-for-windows-fw-fetch"

# TLV-mode names (AX210, AX211, BE200...): ibt-<CNVI>-<CNVR>.sfi/.ddc.
# Variants with suffixes (-iml, -pci, -usb) are skipped: Bumble's Intel driver
# does not use them.
_TLV_NAME = re.compile(r"^intel/(ibt-[0-9a-f]{4}-[0-9a-f]{4}\.(?:sfi|ddc))$")


@dataclasses.dataclass(frozen=True)
class WhenceEntries:
    files: list[str]  # file names inside intel/, e.g. "ibt-0040-0041.sfi"
    links: dict[str, str]  # link name -> target file name (both inside intel/)


def _strip(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] == '"':
        value = value[1:-1]
    return value


def parse_whence(text: str) -> WhenceEntries:
    """Extract the ibt-XXXX-YYYY files and links under intel/ from WHENCE."""
    files: list[str] = []
    links: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if line.startswith("File:"):
            path = _strip(line[len("File:") :])
            if match := _TLV_NAME.match(path):
                files.append(match.group(1))
        elif line.startswith("Link:"):
            body = line[len("Link:") :]
            if "->" not in body:
                continue
            link_path, target = (_strip(part) for part in body.split("->", 1))
            match = _TLV_NAME.match(link_path)
            if not match:
                continue
            # The link target is relative to the link's directory (intel/).
            target_name = target.removeprefix("intel/").removeprefix("./")
            if "/" in target_name:
                continue
            links[match.group(1)] = target_name
    return WhenceEntries(files=files, links=links)


def resolve_wanted(
    entries: WhenceEntries, only: Iterable[str] | None
) -> tuple[list[str], dict[str, str]]:
    """Return (files to download, links to recreate) for the selected names.

    `only` holds base names such as ["ibt-0040-0041"]. None selects everything.
    """
    if only is None:
        files = list(entries.files)
        links = {
            name: target
            for name, target in entries.links.items()
            if target in entries.files
        }
        return files, links

    wanted = {f"{base}.{ext}" for base in only for ext in ("sfi", "ddc")}
    files: list[str] = []
    links: dict[str, str] = {}
    for name in sorted(wanted):
        if name in entries.files:
            if name not in files:
                files.append(name)
        elif name in entries.links and entries.links[name] in entries.files:
            links[name] = entries.links[name]
            if entries.links[name] not in files:
                files.append(entries.links[name])
    return files, links


def resolve_commit(ref: str) -> str:
    """Turn a linux-firmware branch, tag or HEAD into a full commit hash."""
    if re.fullmatch(r"[0-9a-f]{40}", ref):
        return ref
    result = subprocess.run(
        ["git", "ls-remote", LINUX_FIRMWARE_GIT, ref],
        capture_output=True,
        text=True,
        check=True,
    )
    for line in result.stdout.splitlines():
        sha, _, name = line.partition("\t")
        if name in (ref, f"refs/heads/{ref}", f"refs/tags/{ref}"):
            return sha
    raise SystemExit(f"'{ref}' not found in linux-firmware.")


def download(path: str, commit: str) -> bytes:
    url = f"{LINUX_FIRMWARE_GIT}/plain/{path}?id={commit}"
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=60) as response:
        return response.read()


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def fetch(out_dir: Path, ref: str, only: list[str] | None, force: bool) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    commit = resolve_commit(ref)
    print(f"linux-firmware commit: {commit}", flush=True)

    entries = parse_whence(download("WHENCE", commit).decode("utf-8", "replace"))
    files, links = resolve_wanted(entries, only)
    if not files:
        raise SystemExit("No matching files in WHENCE.")

    manifest_path = out_dir / "MANIFEST.json"
    old_manifest: dict = {}
    if manifest_path.is_file():
        old_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    same_commit = old_manifest.get("linux_firmware_commit") == commit
    old_files: dict = old_manifest.get("files", {}) if same_commit else {}

    manifest_files: dict[str, dict] = dict(old_files)
    failures = 0
    sources = [(LICENCE_FILE, LICENCE_SOURCE)] + [(n, f"intel/{n}") for n in files]
    for name, source in sources:
        target = out_dir / name
        if (
            not force
            and target.is_file()
            and name in old_files
            and _sha256(target.read_bytes()) == old_files[name]["sha256"]
        ):
            print(f"  {name}: already present", flush=True)
            continue
        try:
            data = download(source, commit)
        except urllib.error.HTTPError as error:
            print(f"  {name}: HTTP {error.code} for {source}", file=sys.stderr)
            failures += 1
            continue
        target.write_bytes(data)
        manifest_files[name] = {
            "source": source,
            "size": len(data),
            "sha256": _sha256(data),
        }
        print(f"  {name}: {len(data)} bytes", flush=True)

    # Windows without developer mode does not allow symlinks, so copy instead.
    for name, target_name in sorted(links.items()):
        src = out_dir / target_name
        if not src.is_file():
            print(f"  {name}: link target {target_name} missing", file=sys.stderr)
            failures += 1
            continue
        shutil.copyfile(src, out_dir / name)
        manifest_files[name] = {
            "source": f"intel/{name} (WHENCE link -> {target_name})",
            "size": src.stat().st_size,
            "sha256": _sha256(src.read_bytes()),
        }
        print(f"  {name}: copy of {target_name}", flush=True)

    manifest = {
        "linux_firmware_git": LINUX_FIRMWARE_GIT,
        "linux_firmware_commit": commit,
        "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "files": dict(sorted(manifest_files.items())),
    }
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {manifest_path}")
    if failures:
        raise SystemExit(f"{failures} file(s) failed, see messages above.")
    return manifest


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--out-dir", type=Path, default=FIRMWARE_DIR, help="default: firmware/"
    )
    parser.add_argument(
        "--ref",
        default="HEAD",
        help="linux-firmware branch, tag or commit (default: HEAD)",
    )
    parser.add_argument(
        "--only",
        action="append",
        metavar="ibt-XXXX-YYYY",
        help="only fetch this image set (repeatable)",
    )
    parser.add_argument("--force", action="store_true", help="download again")
    args = parser.parse_args(argv)
    fetch(args.out_dir, args.ref, args.only, args.force)


if __name__ == "__main__":
    main()
