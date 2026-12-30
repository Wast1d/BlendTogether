# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline release discovery and archive verification tests."""

import hashlib
from io import BytesIO
from pathlib import Path
import tempfile
import tarfile
import unittest
from unittest.mock import patch

from scripts import fetch_blender as releases


class DiscoveryTests(unittest.TestCase):
    def test_numeric_patches_future_series_and_prereleases(self):
        names = ["4.1", "4.2", "5.10", "5.10", "6.0", "6.1", "7.0-beta"]
        pages = {"": "".join(f'<a href="Blender{s}/">' for s in names)}
        for name in ("4.2", "5.10", "6.0", "6.1"):
            pages[f"Blender{name}/"] = f'<a href="blender-{name}.0-alpha-linux-x64.tar.xz">'
            if name != "6.1":
                for number in (2, 13, 9):
                    pages[f"Blender{name}/"] += (
                        f'<a href="blender-{name}.{number}-linux-x64.tar.xz">'
                    )
        with patch.object(releases, "BASELINE", {"4.2"}):
            with patch.object(releases, "fetch", side_effect=pages.__getitem__):
                self.assertEqual(releases.versions(), ["4.2.13", "5.10.13", "6.0.13"])

    def test_missing_baseline_rejected(self):
        with patch.object(releases, "fetch", return_value=""):
            with self.assertRaises(RuntimeError):
                releases.versions()

    def test_checksum_before_extraction(self):
        payload = b"fixture"
        archive = BytesIO()
        with tarfile.open(fileobj=archive, mode="w:xz") as tar:
            info = tarfile.TarInfo("blender-4.2.0-linux-x64/blender")
            info.size = len(payload)
            tar.addfile(info, BytesIO(payload))
        digest = hashlib.sha256(archive.getvalue()).hexdigest()

        def mock_fetch(path, destination=None):
            if destination is None:
                self.assertEqual(path, "Blender4.2/blender-4.2.0.sha256")
                return digest + "  blender-4.2.0-linux-x64.tar.xz\n"
            self.assertEqual(path, "Blender4.2/blender-4.2.0-linux-x64.tar.xz")
            destination.write_bytes(archive.getvalue())

        with tempfile.TemporaryDirectory() as work:
            folder = Path(work) / "build"
            with patch.object(releases, "fetch", side_effect=mock_fetch):
                releases.install("4.2.0", folder)
                self.assertEqual((folder / "blender").read_bytes(), payload)
                digest = "0" * 64
                with self.assertRaisesRegex(RuntimeError, "SHA-256 mismatch"):
                    releases.install("4.2.0", Path(work) / "invalid")
                self.assertFalse((Path(work) / "invalid").exists())
