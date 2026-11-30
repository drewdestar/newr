"""Conformance corpus tests (SPEC.md §17.3, M-14).

The corpus in ``conformance/`` is seeded in M1: a small set of programs
with expected verdicts. ``ok/`` programs must check clean (exit 0, no
warnings); ``err/`` programs must fail with exit 4 and the code named
in their ``# expect: <CODE>`` header line.

This is the seed, not the full corpus: it becomes "the single definition
of correct behavior" as it grows, once the emitters land in M2 and the
same programs are run through every target (Gleam model, see
conformance/README.md).
"""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from conformance.run import (_kill_avalonia_collector, _tempdir,
                             _wait_listening)


def _fake_server(code: str) -> subprocess.Popen:
    """A throwaway server process for _wait_listening tests: the
    code runs under this Python and must print
    `listening on 127.0.0.1:<port>` when it is ready."""
    tmp = tempfile.NamedTemporaryFile("w", suffix=".py",
                                      delete=False, encoding="utf-8")
    tmp.write(code)
    tmp.close()
    return subprocess.Popen([sys.executable, tmp.name],
                            stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True)


class TestWaitListening(unittest.TestCase):
    def test_immediate_server_returns_port(self):
        proc = _fake_server(
            "print('listening on 127.0.0.1:45678', flush=True)\n"
            "import time; time.sleep(30)\n")
        try:
            self.assertEqual(_wait_listening(proc), "45678")
        finally:
            proc.terminate()
            proc.wait(timeout=5)
            Path(proc.args[1]).unlink(missing_ok=True)

    def test_slow_server_prints_after_11s(self):
        # The old 10s wait failed a server that needs 11s to
        # print (the macOS CI pair failure: the server was still
        # alive, the line just had not arrived yet). The 60s
        # wait must accept it.
        proc = _fake_server(
            "import time; time.sleep(11)\n"
            "print('listening on 127.0.0.1:45679', flush=True)\n"
            "time.sleep(30)\n")
        try:
            self.assertEqual(_wait_listening(proc), "45679")
        finally:
            proc.terminate()
            proc.wait(timeout=5)
            Path(proc.args[1]).unlink(missing_ok=True)

    def test_chatty_stderr_server_does_not_deadlock(self):
        # A server that writes more than the 64K stderr pipe
        # buffer before printing must not stall the wait: the
        # harness drains stderr on its own thread.
        proc = _fake_server(
            "import sys\n"
            "sys.stderr.write('x' * 200000)\n"
            "sys.stderr.flush()\n"
            "print('listening on 127.0.0.1:45680', flush=True)\n"
            "import time; time.sleep(30)\n")
        try:
            self.assertEqual(_wait_listening(proc), "45680")
        finally:
            proc.terminate()
            proc.wait(timeout=5)
            Path(proc.args[1]).unlink(missing_ok=True)

    def test_silent_server_returns_none(self):
        proc = _fake_server("import sys; sys.exit(0)\n")
        self.assertIsNone(_wait_listening(proc, timeout=5))
        proc.wait(timeout=5)
        Path(proc.args[1]).unlink(missing_ok=True)


class TestTempdir(unittest.TestCase):
    def test_retries_cleanup_on_permission_error(self):
        # Windows race (main run 46258457997, cs emitter): a
        # just-exited `dotnet run` can still hold a build output
        # open, so the first cleanup(s) raise PermissionError.
        # _tempdir must retry and succeed instead of failing the run.
        calls = []

        class FlakyDir:
            name = "/tmp/fake-tempdir"

            def cleanup(self):
                calls.append(1)
                if len(calls) <= 2:
                    raise PermissionError("locked")

        with mock.patch("tempfile.TemporaryDirectory",
                        return_value=FlakyDir()), \
                mock.patch("conformance.run._TEMPDIR_DELAY", 0):
            with _tempdir() as d:
                self.assertEqual(d, "/tmp/fake-tempdir")
        self.assertEqual(len(calls), 3)

    def test_gives_up_after_retries(self):
        # A genuinely stuck lock still fails loudly, not silently.
        class StuckDir:
            name = "/tmp/fake-tempdir"

            def cleanup(self):
                raise PermissionError("locked")

        with mock.patch("tempfile.TemporaryDirectory",
                        return_value=StuckDir()), \
                mock.patch("conformance.run._TEMPDIR_TRIES", 3), \
                mock.patch("conformance.run._TEMPDIR_DELAY", 0):
            with self.assertRaises(PermissionError):
                with _tempdir():
                    pass

    def test_forwards_prefix_and_dir(self):
        # The app-pack hello test places its temp dir under
        # ~/workspace (never /tmp); _tempdir must forward the
        # placement args to TemporaryDirectory.
        seen = {}

        class FakeDir:
            name = "/tmp/fake-tempdir"

            def __init__(self, prefix=None, dir=None):
                seen["prefix"] = prefix
                seen["dir"] = dir

            def cleanup(self):
                pass

        with mock.patch("tempfile.TemporaryDirectory", FakeDir):
            with _tempdir(prefix="test-build-app-",
                          dir="/tmp/x") as d:
                self.assertEqual(d, "/tmp/fake-tempdir")
        self.assertEqual(seen, {"prefix": "test-build-app-",
                                "dir": "/tmp/x"})


class TestKillAvaloniaCollector(unittest.TestCase):
    def test_noop_off_windows(self):
        # The Collector only exists on Windows; off Windows the
        # helper must not shell out at all. Patch os.name so the
        # test means the same on every runner: without the patch
        # it passes on POSIX and runs for real (and fails) on the
        # Windows runners, where os.name is "nt".
        with mock.patch.object(os, "name", "posix"), \
                mock.patch("subprocess.run") as run:
            self.assertEqual(_kill_avalonia_collector(), 0)
        run.assert_not_called()

    def test_windows_kill_targets_the_collector(self):
        # On Windows the helper asks powershell for the Collector
        # by its full dll name and stops what it finds; the count
        # it prints back is the return value.
        result = mock.Mock(stdout="2\n", stderr="", returncode=0)
        with mock.patch.object(os, "name", "nt"), \
                mock.patch("subprocess.run",
                           return_value=result) as run:
            self.assertEqual(_kill_avalonia_collector(), 2)
        cmd = run.call_args.args[0]
        self.assertEqual(cmd[0], "powershell")
        joined = " ".join(cmd)
        # The name is regex-escaped in the -match pattern.
        self.assertIn("Avalonia\\.BuildServices\\.Collector", joined)
        self.assertIn("Stop-Process", joined)

    def test_windows_kill_failure_is_best_effort(self):
        # A powershell failure must not fail the run.
        with mock.patch.object(os, "name", "nt"), \
                mock.patch("subprocess.run",
                           side_effect=OSError("no powershell")):
            self.assertEqual(_kill_avalonia_collector(), 0)


if __name__ == "__main__":
    unittest.main()

ROOT = Path(__file__).resolve().parent.parent
LAUNCHER = ROOT / "newr"


def _check(path: Path) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(LAUNCHER), "check",
                           str(path)],
                          capture_output=True, text=True)


def _expected_code(path: Path) -> str:
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("# expect:"):
            return line.split(":", 1)[1].strip()
    raise AssertionError(f"{path} has no `# expect: <CODE>` header")


class TestConformanceOk(unittest.TestCase):
    def test_ok_programs_check_clean(self):
        ok_dir = ROOT / "conformance" / "ok"
        files = sorted(ok_dir.glob("*.newr"))
        self.assertTrue(files, "conformance/ok/ is empty")
        for path in files:
            with self.subTest(program=path.name):
                r = _check(path)
                self.assertEqual(r.returncode, 0,
                                 f"{path.name}: {r.stdout}{r.stderr}")
                self.assertIn(": ok", r.stdout)


class TestConformanceErr(unittest.TestCase):
    def test_err_programs_fail_with_expected_code(self):
        err_dir = ROOT / "conformance" / "err"
        files = sorted(err_dir.glob("*.newr"))
        self.assertTrue(files, "conformance/err/ is empty")
        for path in files:
            with self.subTest(program=path.name):
                code = _expected_code(path)
                r = _check(path)
                self.assertEqual(r.returncode, 4,
                                 f"{path.name}: {r.stdout}{r.stderr}")
                self.assertIn(code, r.stdout,
                              f"{path.name}: expected {code} in output")


class TestConformanceRun(unittest.TestCase):
    def test_ok_programs_build_run_and_print_pass(self):
        # M2: the harness (conformance/run.py) builds every ok
        # program, runs the emitted Python, and requires exit 0
        # with PASS as the last stdout line (each program
        # self-verifies). This is the full corpus, not just the
        # check verdicts.
        r = subprocess.run([sys.executable, str(ROOT / "conformance"
                                                / "run.py")],
                           capture_output=True, text=True, cwd=ROOT)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("ok ", r.stdout)

    def test_ok_programs_build_run_and_print_pass_js(self):
        # M3: the same corpus on the JavaScript target - built with
        # `--target js`, run under Node, same PASS contract.
        r = subprocess.run([sys.executable, str(ROOT / "conformance"
                                                / "run.py"),
                            "--target", "js"],
                           capture_output=True, text=True, cwd=ROOT)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("ok ", r.stdout)


if __name__ == "__main__":
    unittest.main()
