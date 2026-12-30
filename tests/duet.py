# SPDX-License-Identifier: GPL-3.0-or-later
"""Run two factory Blender processes and a supervised relay over loopback."""

import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import time

if __name__ == "__main__":
    blender = sys.argv[1] if len(sys.argv) > 1 else "blender"
    scenario = sys.argv[2] if len(sys.argv) > 2 else "blender_peer.py"
    with tempfile.TemporaryDirectory() as folder:
        with socket.socket() as test:
            test.bind(("127.0.0.1", 0))
            port = test.getsockname()[1]
        env = dict(os.environ, BT_TEST_TOKEN=secrets.token_urlsafe(24))
        processes = []
        try:
            for role in ("host", "guest"):
                processes.append(subprocess.Popen(
                    [blender, "-b", "--factory-startup", "--online-mode", "--python-exit-code", "1",
                     "--python", str(Path(__file__).with_name(scenario)),
                     "--", role, folder, str(port)], env=env))
            end = time.monotonic() + 70
            while any(p.poll() is None for p in processes):
                if any(p.poll() not in (0, None) for p in processes) or time.monotonic() > end:
                    raise SystemExit("Two-process test failed")
                time.sleep(0.1)
            assert all(p.returncode == 0 for p in processes)
            assert (Path(folder) / "guest-ok").exists()
            assert (Path(folder) / "host-ok").exists()
            print("Two-process collaboration passed")
        finally:
            for process in processes:
                if process.poll() is None:
                    process.terminate()
                    process.wait(timeout=10)
