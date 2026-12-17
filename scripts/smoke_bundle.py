#!/usr/bin/env python3
"""Run the bundle scripts/build.py produced, and fail unless it starts cleanly.

A PyInstaller exit status of 0 says the bundle was written, not that it runs: a module
reached only at run time, or a Qt plugin the spec filtered out, shows up only when the
binary is started. This starts it with ``--smoke-test`` under Qt's offscreen platform, so
no display is needed, and prints the report the binary wrote.

Called from Python rather than from the shell: a windowed Windows executable is a GUI
program, which PowerShell starts without waiting for, so a shell step would pass whatever
the binary did. ``subprocess`` waits on every platform.
"""

import os
import subprocess  # nosec B404
import sys
import tempfile

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
DIST_DIR = os.path.join(PROJECT_ROOT, "dist")
TIMEOUT_SECONDS = 120


def bundle_executable(platform: str = sys.platform, dist: str = DIST_DIR) -> str:
    """Where scripts/build.py leaves the executable on this platform."""
    if platform == "darwin":
        return os.path.join(dist, "PreflopAdvisor.app", "Contents", "MacOS", "PreflopAdvisor")
    name = "PreflopAdvisor.exe" if platform == "win32" else "PreflopAdvisor"
    return os.path.join(dist, "PreflopAdvisor", name)


def main() -> int:
    executable = bundle_executable()
    if not os.path.isfile(executable):
        print(f"No bundle at {executable}: run scripts/build.py first.", file=sys.stderr)
        return 1

    with tempfile.TemporaryDirectory() as scratch:
        report = os.path.join(scratch, "smoke-report.txt")
        environment = {**os.environ, "QT_QPA_PLATFORM": "offscreen"}
        print(f"Starting {executable} --smoke-test")
        try:
            # The command is the executable scripts/build.py wrote under dist/ and a temporary
            # file: no part of it comes from outside the checkout.
            # nosemgrep
            completed = subprocess.run(  # nosec B603
                [executable, "--smoke-test", report],
                env=environment,
                timeout=TIMEOUT_SECONDS,
                check=False,
            )
        except subprocess.TimeoutExpired:
            print(f"The bundle did not exit within {TIMEOUT_SECONDS}s.", file=sys.stderr)
            return 1

        if not os.path.isfile(report):
            print(f"The bundle exited with {completed.returncode} and wrote no report.", file=sys.stderr)
            return completed.returncode or 1
        with open(report, encoding="utf-8") as handle:
            outcome = handle.read()

    print(outcome, end="")
    if completed.returncode != 0:
        print(f"The bundle exited with {completed.returncode}.", file=sys.stderr)
        return completed.returncode
    print("The bundle starts cleanly.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
