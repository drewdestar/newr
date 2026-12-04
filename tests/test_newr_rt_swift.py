"""Tests for the Swift runtime (compiler/newr_rt.swift, M9a).

Mirrors tests/test_newr_rt_kt.py: compile the runtime together
with the driver in tests/swift/RtChecks.swift and run it.
Skips when no swiftc is available (~/swift/usr/bin, then PATH,
the same lookup conformance/run.py uses).

A `db.*` program needs the CSQLite include path and the sqlite3
link (M9b): `-I compiler/swift` and `-lsqlite3` on Linux/macOS.
On Windows Swift there is no system SQLite, so the link flag is
left off there and the db checks compile out via `#if
canImport` in the driver.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RT_SWIFT_SRC = ROOT / "compiler" / "newr_rt.swift"
RT_CHECKS_SRC = ROOT / "tests" / "swift" / "RtChecks.swift"
SWIFT_INCLUDE_DIR = ROOT / "compiler" / "swift"


def _find_swiftc():
    """Find swiftc: ~/swift/usr/bin, then PATH."""
    p = Path.home() / "swift" / "usr" / "bin" / "swiftc"
    if p.exists():
        return str(p)
    return shutil.which("swiftc")


SWIFTC = _find_swiftc()


class TestNewrRtSwift(unittest.TestCase):
    @unittest.skipUnless(SWIFTC, "no swiftc available")
    def test_rt_checks(self):
        with tempfile.TemporaryDirectory() as d:
            shutil.copy(RT_SWIFT_SRC, Path(d) / "newr_rt.swift")
            shutil.copy(RT_CHECKS_SRC, Path(d) / RT_CHECKS_SRC.name)
            argv = [SWIFTC, "-parse-as-library", "newr_rt.swift",
                    "RtChecks.swift",
                    "-I", str(SWIFT_INCLUDE_DIR)]
            if sys.platform != "win32":
                argv.append("-lsqlite3")
            argv += ["-o", "rtchecks"]
            r = subprocess.run(argv, capture_output=True, text=True,
                               cwd=d)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            r = subprocess.run(["./rtchecks"],
                               capture_output=True, text=True, cwd=d)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("checks passed", r.stdout)
            self.assertNotIn("FAIL", r.stdout)


if __name__ == "__main__":
    unittest.main()
