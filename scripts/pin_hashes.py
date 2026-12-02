"""Writes the SHA-256 of each pinned wheel into packaging/constraints.txt.

For each `name==version` line, downloads from PyPI the wheel that
scripts/build_app.ps1 installs (Windows x64, CPython at the minor version of
$PythonVersion in scripts/pins.ps1, wheels only) and records its hash under
the line. The build then downloads with `pip download --require-hashes`, so
any other file fails the build. Run it after changing a version there:

    .venv\\Scripts\\python scripts\\pin_hashes.py

It only hashes the downloaded files; nothing from them is run.
"""

from __future__ import annotations

import hashlib
import pathlib
import re
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
CONSTRAINTS = ROOT / "packaging" / "constraints.txt"
PINS = ROOT / "scripts" / "pins.ps1"
PIN = re.compile(r"^([A-Za-z0-9_.\-]+)==(\S+)")


def normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def python_minor() -> str:
    match = re.search(r"^\$PythonVersion = '(\d+)\.(\d+)\.\d+'", PINS.read_text(encoding="utf-8"), re.M)
    if not match:
        sys.exit(f"$PythonVersion not found in {PINS}")
    return f"{match[1]}.{match[2]}"


def main() -> None:
    lines = CONSTRAINTS.read_text(encoding="utf-8").splitlines()
    header = []
    for line in lines:
        if PIN.match(line):
            break
        header.append(line)
    pins = [(m[1], m[2]) for m in map(PIN.match, lines) if m]
    minor = python_minor()
    abi = "cp" + minor.replace(".", "")
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(
            [sys.executable, "-m", "pip", "download", "--quiet", "--disable-pip-version-check",
             "--no-deps", "--only-binary=:all:", "--platform", "win_amd64",
             "--python-version", minor, "--implementation", "cp", "--abi", abi,
             "--dest", tmp, *(f"{name}=={version}" for name, version in pins)],
            check=True,
        )
        wheels = {}
        for wheel in pathlib.Path(tmp).glob("*.whl"):
            name, version = wheel.name.split("-")[:2]
            wheels[(normalize(name), version)] = hashlib.sha256(wheel.read_bytes()).hexdigest()
    out = header[:]
    for name, version in pins:
        digest = wheels.get((normalize(name), version))
        if digest is None:
            sys.exit(f"no wheel downloaded for {name}=={version}")
        out += [f"{name}=={version} \\", f"    --hash=sha256:{digest}"]
    CONSTRAINTS.write_text("\n".join(out) + "\n", encoding="utf-8", newline="\n")
    print(f"{len(pins)} hashes written to {CONSTRAINTS.relative_to(ROOT)} (win_amd64, {abi})")


if __name__ == "__main__":
    main()
