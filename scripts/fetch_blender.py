# SPDX-License-Identifier: GPL-3.0-or-later
"""Discover stable Blender releases and install a verified Linux x64 build."""

import argparse
import hashlib
from http.client import HTTPException
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
from urllib.request import urlopen


ROOT = "https://download.blender.org/release/"
BASELINE = {"4.2", "4.3", "4.4", "4.5", "5.0", "5.1", "5.2", "5.3"}
NUMBER = r"(?:0|[1-9][0-9]*)"


def fetch(path, destination=None):
    """Retry transient network failures, never resuming a partial archive."""
    for attempt in range(3):
        try:
            with urlopen(ROOT + path, timeout=90) as response:
                if destination is None:
                    return response.read().decode("utf-8")
                with destination.open("wb") as file:
                    shutil.copyfileobj(response, file, 1024 * 1024)
                return
        except (OSError, HTTPException):
            if attempt == 2:
                raise
            time.sleep(2**attempt)


def versions():
    """One numerical maximum per series. Do not silently drop baseline jobs."""
    found = re.findall(rf'href="Blender({NUMBER}\.{NUMBER})/"', fetch(""))
    series = {s for s in found if tuple(map(int, s.split("."))) >= (4, 2)}
    if missing := BASELINE - series:
        raise RuntimeError(f"Missing official Blender directories: {sorted(missing)}")
    result = []
    for name in sorted(series, key=lambda s: tuple(map(int, s.split(".")))):
        listing = fetch(f"Blender{name}/")
        patches = re.findall(
            rf'href="blender-{re.escape(name)}\.({NUMBER})-linux-x64\.tar\.xz"',
            listing,
        )
        if patches:
            result.append(f"{name}.{max(map(int, patches))}")
        elif name in BASELINE or re.search(
            rf'href="blender-{re.escape(name)}\.{NUMBER}\.sha256"', listing
        ):
            raise RuntimeError(f"No stable Linux x64 archive for Blender {name}")
        # A future directory may contain only pre-release builds.
    return result


def install(version, destination):
    if not re.fullmatch(rf"{NUMBER}\.{NUMBER}\.{NUMBER}", version):
        raise ValueError("Expected major.minor.patch")
    directory = "Blender" + version.rsplit(".", 1)[0] + "/"
    filename = f"blender-{version}-linux-x64.tar.xz"
    checksums = fetch(f"{directory}blender-{version}.sha256")
    hashes = [
        match[1].lower()
        for line in checksums.splitlines()
        if (match := re.fullmatch(rf"([0-9a-fA-F]{{64}})\s+\*?{re.escape(filename)}", line))
    ]
    if len(hashes) != 1:
        raise RuntimeError(f"Expected exactly one SHA-256 for {filename}")

    with tempfile.TemporaryDirectory() as work:
        archive = Path(work) / filename
        fetch(directory + filename, archive)
        with archive.open("rb") as file:
            if hashlib.file_digest(file, "sha256").hexdigest() != hashes[0]:
                raise RuntimeError(f"SHA-256 mismatch for {filename}")
        destination.mkdir(parents=True, exist_ok=False)
        subprocess.run(
            ["tar", "-xJf", archive, "--strip-components=1", "-C", destination],
            check=True,
        )
        if not (destination / "blender").is_file():
            raise RuntimeError(f"No blender executable in {filename}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--matrix", action="store_true", help="Print versions as a JSON list")
    action.add_argument("--install", nargs=2, metavar=("VERSION", "DESTINATION"))
    args = parser.parse_args()
    if args.matrix:
        print(json.dumps(versions()))
    else:
        version, directory = args.install
        install(version, Path(directory))


if __name__ == "__main__":
    main()
