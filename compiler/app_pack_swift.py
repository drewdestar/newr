"""App packaging for `newr build --app --target swift` (SPEC.md section
22.2).

The Swift artifact is a single native binary, built with the same
command the conformance runner uses (`conformance/run.py`):

    swiftc -parse-as-library <all .swift files> -o <name>

(`-parse-as-library` is required, not optional: a plain
`swiftc hello.swift` treats the single file as top-level code,
so the emitter's `@main` struct is rejected with "'main'
attribute cannot be used in a module that contains top-level
code" - CI run 46574810825 failed on exactly this, one test,
in every ubuntu/macos job. With the flag the module is a
library and `@main` is the entry point.)

and the artifact is `<name>` in `dist/<name>-swift/`, runnable
directly. A `db.*` program links the system SQLite library
(`-lsqlite3`) and needs the shipped CSQLite module map
(`compiler/swift/CSQLite/`, staged next to the sources with
`-I` at the staging dir): on macOS the runtime uses the
system `SQLite3` module instead, and on Windows Swift there
is no system SQLite, so a db program cannot be packaged there
(the runtime's db section is compiled out and swiftc fails on
the missing member - the conformance runner skips `mod_db` on
Windows for the same reason).

The package step stages the emitted files into a scratch dir
under `SCRATCH_ROOT` (`~/workspace/.newr-app-scratch`, never
`/tmp`), runs the build with `TMPDIR` pointed at that staging
dir, and removes the staging dir after a successful package,
keeping it on failure for diagnosis, mirroring the py packager
in `compiler/app_pack.py`.

`TOOLCHAIN` is the toolchain that ran, detected live at import
time from `swiftc --version`. When swiftc is missing the value
is "unknown" and `package_swift` raises `AppPackError` before
any receipt is built, so "unknown" never reaches a receipt.
Swift 6.2 is installed on this VM at `~/swift` (1 Dec 2026),
so `newr build --app --target swift` works here; on a machine
without a toolchain it fails cleanly with the install
instructions below.

A packager failure raises `AppPackError` naming the failing
command; the CLI turns it into an exit-4 build error, never a
traceback. The build subprocess runs with no timeout: a swiftc
build takes tens of seconds on a loaded VM, and a timeout short
enough to catch a hang would also kill a legitimate slow build.
The caller (CLI, test, packaging suite) owns the timeout.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from . import toolfind
from .app_pack import AppPackError, SCRATCH_ROOT, _uses_db

#: The command the swift packager runs (used in failure
#: diagnostics so the user can reproduce the step by hand).
#: `-parse-as-library`: without it a plain `swiftc` treats the
#: files as top-level code and rejects the emitter's `@main`
#: struct (CI run 46574810825).
COMPILE_COMMAND = "swiftc -parse-as-library <all .swift files> -o <name>"

#: How much of a failed build's stderr to keep in the diagnostic:
#: enough to name the real error, short enough to stay readable.
_STDERR_TAIL_CHARS = 2000


def _find_tool(name: str) -> str | None:
    """The path of the swiftc binary: the `SWIFT_HOME`
    directory first, then `~/swift/usr/bin` (the swift.org
    tarball layout), then PATH. None when swiftc is nowhere
    to be found."""
    swift_home = os.environ.get("SWIFT_HOME")
    if swift_home:
        found = toolfind.which(name, path=swift_home)
        if found is not None:
            return found
    found = toolfind.which(
        name, path=str(Path.home() / "swift" / "usr" / "bin"))
    if found is not None:
        return found
    return toolfind.which(name)


#: The resolved swiftc path, found live at import time (None when
#: swiftc is missing; `package_swift` raises before building then).
SWIFTC = _find_tool("swiftc")


def _detect_version(binary: str | None) -> str | None:
    """The version number of the swiftc binary (`6.2` style),
    detected live from `swiftc --version`, or None when the binary
    is missing or the check fails. The full output looks like
    `Swift version 6.2 (swift-6.2-RELEASE)` on stdout; only the
    number is kept."""
    if binary is None:
        return None
    try:
        run = subprocess.run([binary, "--version"],
                             capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if run.returncode != 0:
        return None
    text = (run.stdout + run.stderr).strip()
    match = re.search(r"Swift version (\d+\.\d+(?:\.\d+)?)", text)
    if match is not None:
        return match.group(1)
    return text.splitlines()[0] if text else None


#: The toolchain that ran, detected live at import time from
#: `swiftc --version`. When swiftc is missing the value is
#: "unknown" and `package_swift` raises `AppPackError` before any
#: receipt is built, so "unknown" never reaches a receipt.
_TOOLCHAIN_VERSION = _detect_version(SWIFTC)
TOOLCHAIN = {"swift": _TOOLCHAIN_VERSION
             if _TOOLCHAIN_VERSION is not None else "unknown"}


def _require_swiftc() -> str:
    """The live swiftc path, or raise `AppPackError` naming what
    to install when swiftc is missing."""
    swiftc = _find_tool("swiftc")
    if swiftc is None:
        raise AppPackError(
            f"{COMPILE_COMMAND} failed: no Swift toolchain found "
            f"(checked SWIFT_HOME, ~/swift/usr/bin, and PATH); "
            f"install Swift 6.2+ from swift.org (Linux tarball) "
            f"or Xcode Command Line Tools (macOS) and retry "
            f"`newr build --app --target swift`")
    return swiftc


def _stderr_tail(proc: subprocess.CompletedProcess) -> str:
    """The tail of a failed build's stderr, for the diagnostic."""
    err = (proc.stderr or "").strip()
    if len(err) > _STDERR_TAIL_CHARS:
        err = "...\n" + err[-_STDERR_TAIL_CHARS:]
    return err


def _build_env(staging: Path) -> dict:
    """The environment for a build subprocess: TMPDIR under
    `~/workspace` (the staging dir itself, removed after a
    successful package) instead of the 512 MB /tmp tmpfs."""
    env = dict(os.environ)
    env["TMPDIR"] = str(staging)
    return env


def package_swift(*, app_name: str, emitted_dir: Path,
                  emitted_files: list[str], main_file: str,
                  dist_dir: Path) -> Path:
    """Build the Swift app artifact for target swift.

    Compiles every emitted `.swift` file with `swiftc -o <name>`
    and returns the single binary `dist_dir/<name>`. A `db.*`
    program adds `-I` (the staging dir, which holds the staged
    `CSQLite/` module map) and `-lsqlite3` (the system SQLite
    link).
    """
    if not app_name or "/" in app_name or app_name in (".", ".."):
        raise AppPackError(
            f"cannot package target swift: the app name "
            f"{app_name!r} is not a plain file name")
    if Path(main_file).name != main_file:
        raise AppPackError(
            f"{COMPILE_COMMAND} failed: the emitted main file "
            f"{main_file!r} is not a bare file name, so it cannot "
            f"be staged for the swift build; rebuild the program")
    if main_file not in emitted_files:
        raise AppPackError(
            f"{COMPILE_COMMAND} failed: the emitted main file "
            f"{main_file!r} is not listed in the emitted files, "
            f"so the swift binary cannot be staged")
    swift_files = sorted(
        name for name in emitted_files if name.endswith(".swift"))
    if not swift_files:
        raise AppPackError(
            f"{COMPILE_COMMAND} failed: no .swift files among "
            f"the emitted files, so there is nothing to compile")
    # Input validation (main file, emitted files on disk) runs
    # before the swiftc requirement, so a missing file is
    # reported by name even on a machine without swiftc (CI).
    SCRATCH_ROOT.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(
        prefix=f"{app_name}-swift-", dir=str(SCRATCH_ROOT)))
    try:
        for name in emitted_files:
            if Path(name).name != name:
                raise AppPackError(
                    f"{COMPILE_COMMAND} failed: emitted file "
                    f"{name!r} is not a bare file name, so it "
                    f"cannot be staged for the swift build; "
                    f"staging kept at {staging} for diagnosis")
            source = emitted_dir / name
            if not source.is_file():
                raise AppPackError(
                    f"{COMPILE_COMMAND} failed: emitted file "
                    f"{source} is missing, so the swift binary "
                    f"cannot be built; staging kept at {staging} "
                    f"for diagnosis")
            try:
                shutil.copyfile(source, staging / name)
            except OSError as exc:
                raise AppPackError(
                    f"{COMPILE_COMMAND} failed: cannot stage "
                    f"{source}: {exc}; staging kept at {staging} "
                    f"for diagnosis") from exc
        uses_db = _uses_db(emitted_dir, emitted_files)
        if uses_db:
            # A `db.*` program needs the CSQLite module map next
            # to the sources (M9b): the runtime imports CSQLite
            # on Linux, and swiftc finds the module through
            # `-I <staging>` below. A missing module map is a
            # build error, not a silent non-db build.
            _stage_csqlite(staging)
        artifact = _build_plain_binary(
            app_name=app_name, staging=staging,
            swift_files=swift_files,
            uses_db=uses_db,
            dist_dir=dist_dir)
    except BaseException:
        # Any failure above keeps the staging dir for diagnosis.
        raise
    else:
        shutil.rmtree(staging, ignore_errors=True)
        return artifact


def _stage_csqlite(staging: Path) -> None:
    """Copy the shipped CSQLite module map (`compiler/swift/
    CSQLite/`) into the staging dir, so `swiftc -I <staging>`
    finds it. Read via the package directory (the zipapp build
    stages the whole compiler package, so the file rides
    along). Raises AppPackError when the module map is missing.
    """
    src = Path(__file__).parent / "swift" / "CSQLite"
    if not (src / "module.modulemap").is_file():
        raise AppPackError(
            f"{COMPILE_COMMAND} failed: the CSQLite module map "
            f"is missing at {src}; a db program cannot be built "
            "without it")
    try:
        shutil.copytree(src, staging / "CSQLite")
    except OSError as exc:
        raise AppPackError(
            f"{COMPILE_COMMAND} failed: cannot stage the CSQLite "
            f"module map: {exc}; staging kept at {staging} for "
            "diagnosis") from exc


def _build_plain_binary(*, app_name: str, staging: Path,
                        swift_files: list[str], uses_db: bool,
                        dist_dir: Path) -> Path:
    """Compile the staged `.swift` files with swiftc in the
    staging dir, then install the binary into `dist_dir`.
    Returns the installed binary path."""
    swiftc = _require_swiftc()
    built = staging / app_name
    argv = [swiftc, "-parse-as-library", *swift_files,
            "-o", str(built)]
    if uses_db:
        # `-I <staging>`: the staged CSQLite module map (M9b);
        # `-lsqlite3`: the system SQLite link.
        argv.extend(["-I", str(staging), "-lsqlite3"])
    env = _build_env(staging)
    try:
        proc = subprocess.run(argv, capture_output=True, text=True,
                              cwd=staging, env=env)
    except OSError as exc:
        raise AppPackError(
            f"{COMPILE_COMMAND} failed: cannot run swiftc "
            f"({argv[0]}): {exc}; staging kept at {staging} "
            f"for diagnosis") from exc
    if proc.returncode != 0:
        detail = _stderr_tail(proc) or proc.stdout.strip()
        raise AppPackError(
            f"{COMPILE_COMMAND} failed (swiftc exit "
            f"{proc.returncode}): {detail}; staging kept at "
            f"{staging} for diagnosis")
    if not built.is_file():
        raise AppPackError(
            f"{COMPILE_COMMAND} failed: swiftc exited 0 but no "
            f"binary appeared at {built}; staging kept at "
            f"{staging} for diagnosis")
    dist_dir.mkdir(parents=True, exist_ok=True)
    dest = dist_dir / app_name
    try:
        shutil.copyfile(built, dest)
        os.chmod(dest, 0o755)
    except OSError as exc:
        raise AppPackError(
            f"cannot install the swift binary into {dest}: "
            f"{exc}; staging kept at {staging} for diagnosis"
            ) from exc
    return dest
