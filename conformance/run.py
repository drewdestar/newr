#!/usr/bin/env python3
"""Conformance harness + golden regenerator (M2).

Usage:
  python3 conformance/run.py                 run the conformance corpus
  python3 conformance/run.py --target js     run it for the JS target
  python3 conformance/run.py --bless         regenerate goldens/py/*.py
  python3 conformance/run.py --bless --target js
                                             regenerate goldens/js/*.js
  python3 conformance/run.py --bless --only <name>
                                             regenerate one golden

Golden policy (BUILD_REPORT.md D3): goldens are compare-only by
default - `tests/test_goldens.py` builds each golden's source to a
temp dir and diffs it against the golden file. Regeneration needs
an explicit `--bless`; never hand-edit a golden. Every golden diff
is reviewed line-by-line.

The header names the input file as passed (D2), so --bless always
builds from the repo-relative `examples/<name>.newr` path - that
keeps the golden header deterministic.
"""

import argparse
import contextlib
import difflib
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LAUNCHER = ROOT / "newr"
GOLDEN_DIR = ROOT / "goldens" / "py"
GOLDEN_DIR_JS = ROOT / "goldens" / "js"
GOLDEN_DIR_JAVA = ROOT / "goldens" / "java"
GOLDEN_DIR_CS = ROOT / "goldens" / "cs"
GOLDEN_DIR_RS = ROOT / "goldens" / "rs"
GOLDEN_DIR_KT = ROOT / "goldens" / "kt"
GOLDEN_DIR_DART = ROOT / "goldens" / "dart"
GOLDEN_DIR_SWIFT = ROOT / "goldens" / "swift"

# Tool lookup: this runner is a standalone script, so it cannot
# import `compiler/toolfind.py`; the spelling rule below is a copy
# of `on_disk_spelling` there. On Windows, `shutil.which` builds
# candidates from PATHEXT, whose entries are uppercase, and the
# filesystem is case-insensitive, so `which("dart")` returns
# `...\\dart.EXE` even though the file on disk is `dart.exe`.
# That spelling works when executed directly, but tools that
# derive a path from it break: Dart's build-hook runner appends
# `.exe` itself and looks for `dart.EXE.exe`, which does not exist
# (CI run 46053910369, dart-win). Every tool below is spelled as
# it is on disk.
def _on_disk_spelling(path: str) -> str:
    directory, name = os.path.split(path)
    if not name:
        return path
    try:
        entries = os.listdir(directory or ".")
    except OSError:
        return path
    if name in entries:
        return path
    lowered = name.lower()
    for entry in entries:
        if entry.lower() == lowered:
            return os.path.join(directory, entry) if directory \
                else entry
    return path


def _which(name: str, path: str | None = None) -> str | None:
    found = shutil.which(name, path=path)
    if found is None:
        return None
    return _on_disk_spelling(found)


# Toolchains (M4): the JDK lives in ~/jdk-21 on the build VM (or
# JAVA_HOME / the PATH, e.g. CI's setup-java); dotnet lives in
# ~/.dotnet (or DOTNET_ROOT / the PATH, e.g. CI's setup-dotnet).
_JAVA_HOME = Path(os.environ["JAVA_HOME"]) \
    if os.environ.get("JAVA_HOME") else (Path.home() / "jdk-21")
_JAVA_BIN = _JAVA_HOME / "bin"
JAVA = _which("java", path=str(_JAVA_BIN)) or _which("java")
JAVAC = _which("javac", path=str(_JAVA_BIN)) or _which("javac")
_DOTNET_ROOT = Path(os.environ["DOTNET_ROOT"]) \
    if os.environ.get("DOTNET_ROOT") else (Path.home() / ".dotnet")
DOTNET = _which("dotnet", path=str(_DOTNET_ROOT)) \
    or _which("dotnet")

# Toolchains (M5): rustc/cargo live in ~/.cargo/bin (rustup) or the
# PATH (CI's rust toolchain); kotlinc in ~/kotlin/kotlinc/bin or
# the PATH; dart in ~/dart-sdk/dart-sdk/bin or the PATH.
_CARGO_HOME = Path(os.environ["CARGO_HOME"]) \
    if os.environ.get("CARGO_HOME") else (Path.home() / ".cargo")
CARGO = _which("cargo", path=str(_CARGO_HOME / "bin")) \
    or _which("cargo")
RUSTC = _which("rustc", path=str(_CARGO_HOME / "bin")) \
    or _which("rustc")
_KOTLIN_HOME = Path(os.environ["KOTLIN_HOME"]) \
    if os.environ.get("KOTLIN_HOME") else (Path.home() / "kotlin")
KOTLINC = _which("kotlinc", path=str(_KOTLIN_HOME / "kotlinc"
                                     / "bin")) \
    or _which("kotlinc")
_DART_HOME = Path(os.environ["DART_HOME"]) \
    if os.environ.get("DART_HOME") else (Path.home() / "dart-sdk")
DART = _which("dart", path=str(_DART_HOME / "dart-sdk" / "bin")) \
    or _which("dart")

# Toolchain (Swift): swiftc lives in /usr/bin on macOS (Xcode
# Command Line Tools) or in the Swift.org toolchain's usr/bin on
# Linux; otherwise the PATH. Swift 6.2 is installed on this VM
# at ~/swift (1 Dec 2026). The Swift runtime core landed in M9a
# (Dec 2026) and the db/http runtime in M9b, so Swift programs
# execute - except mod_db on Windows, where Swift has no system
# SQLite (see the skip in run_conformance).
SWIFTC = _which("swiftc")


def _swift_emit_only() -> str | None:
    """Why Swift execution is unavailable, or None when it can run.
    The runtime file is missing (the Swift runtime is pending) or
    swiftc is missing (no Swift toolchain on this machine). In
    emit-only mode the runner still builds every program - an
    emitter regression fails the run - but it does not compile or
    execute anything. (Since M9a the runtime file exists, so this
    only fires when swiftc is missing.)"""
    if not (ROOT / "compiler" / "newr_rt.swift").exists():
        return "no Swift runtime (compiler/newr_rt.swift missing)"
    if SWIFTC is None:
        return "no swiftc found (PATH)"
    return None


def _swift_compile_args(files: dict[str, str]) -> list[str]:
    """Extra swiftc flags for a Swift program: `-I` for the
    shipped CSQLite module map (the directory holding the
    `CSQLite/` directory - harmless when the program does not
    use `db.*`, since the runtime only imports CSQLite when
    the db section is compiled), plus `-lsqlite3` when the
    program uses `db.*` (detected the same way app_pack.py
    does: a `NewrRt.dbOpen(` call in the emitted files). The
    link flag is Linux/macOS only: Windows Swift has no system
    SQLite to link (the db section is compiled out there and
    `mod_db` skips on Windows instead)."""
    args = ["-I", str(ROOT / "compiler" / "swift")]
    uses_db = any("NewrRt.dbOpen(" in text for text in files.values())
    if uses_db and sys.platform != "win32":
        args.append("-lsqlite3")
    return args

# JDBC driver jars (M8a): a `db.*` program needs sqlite-jdbc on the
# runtime classpath (compiling needs only java.sql, which is in the
# JDK). The jars live in ~/jars on the build VM; otherwise they are
# downloaded from Maven Central into that cache (once) and reused.
# Pins verified live (M8a): sqlite-jdbc 3.54.1.0, slf4j-api 2.0.19
# (the version the repo's bot pom and the emitter tests use).
_JDBC_DIR = Path.home() / "jars"
_JDBC_JARS = {
    "sqlite-jdbc": ("sqlite-jdbc-3.54.1.0.jar",
                    "https://repo1.maven.org/maven2/org/xerial/"
                    "sqlite-jdbc/3.54.1.0/sqlite-jdbc-3.54.1.0.jar"),
    "slf4j-api": ("slf4j-api-2.0.19.jar",
                  "https://repo1.maven.org/maven2/org/slf4j/"
                  "slf4j-api/2.0.19/slf4j-api-2.0.19.jar"),
}


def _jdbc_classpath() -> list[str] | None:
    """The sqlite-jdbc + slf4j jars for a db program's runtime
    classpath, downloading them into ~/jars when absent. Returns
    None when they cannot be obtained (the caller skips the db
    program then, instead of failing the whole corpus)."""
    paths = []
    for _name, (fname, url) in _JDBC_JARS.items():
        dest = _JDBC_DIR / fname
        if not dest.exists():
            try:
                import urllib.request
                _JDBC_DIR.mkdir(parents=True, exist_ok=True)
                urllib.request.urlretrieve(url, dest)
            except Exception as exc:  # noqa: BLE001 - network is best-effort
                print(f"WARN: could not download {url}: {exc}")
                return None
        paths.append(str(dest))
    return paths

# name -> (source file, output files the build produces)
GOLDENS = {
    "hello": ("examples/hello.newr", ["hello.py"]),
    "hello_bot": ("examples/hello_bot.newr", ["hello_bot.py"]),
    "showcase": ("examples/showcase.newr", ["showcase.py"]),
    "shop": ("examples/shop.newr", ["shop.py", "shop_items.py"]),
    "shop_items": ("examples/shop_items.newr", ["shop_items.py"]),
    "todo": ("examples/todo.newr", ["todo.py"]),
    "hello_api_client": ("examples/hello_api_client.newr",
                         ["hello_api_client.py"]),
}

# The JS twin of GOLDENS (M3): the same sources, `.js` outputs.
# Bot programs also produce their standalone `<stem>_deploy.js`
# registration script, which is a golden too.
GOLDENS_JS = {
    "hello": ("examples/hello.newr", ["hello.js"]),
    "hello_bot": ("examples/hello_bot.newr",
                  ["hello_bot.js", "hello_bot_deploy.js"]),
    "showcase": ("examples/showcase.newr", ["showcase.js"]),
    "shop": ("examples/shop.newr",
             ["shop.js", "shop_items.js", "shop_deploy.js"]),
    "shop_items": ("examples/shop_items.newr", ["shop_items.js"]),
    "todo": ("examples/todo.newr", ["todo.js"]),
    "hello_api_client": ("examples/hello_api_client.newr",
                         ["hello_api_client.js"]),
}

# The Java twin of GOLDENS (M4): the same sources, `.java` outputs.
# The runtime is copied as NewrRt.java (K1) and is not a golden.
GOLDENS_JAVA = {
    "hello": ("examples/hello.newr", ["hello.java"]),
    "hello_bot": ("examples/hello_bot.newr",
                  ["hello_bot.java", "hello_bot_deploy.java"]),
    "showcase": ("examples/showcase.newr", ["showcase.java"]),
    "shop": ("examples/shop.newr",
             ["shop.java", "shop_items.java", "shop_deploy.java"]),
    "shop_items": ("examples/shop_items.newr", ["shop_items.java"]),
    "todo": ("examples/todo.newr", ["todo.java"]),
    "hello_api_client": ("examples/hello_api_client.newr",
                         ["hello_api_client.java"]),
}

# The C# twin of GOLDENS (M4): the same sources, `.cs` outputs.
GOLDENS_CS = {
    "hello": ("examples/hello.newr", ["hello.cs"]),
    "hello_bot": ("examples/hello_bot.newr",
                  ["hello_bot.cs", "hello_bot_deploy.cs"]),
    "showcase": ("examples/showcase.newr", ["showcase.cs"]),
    "shop": ("examples/shop.newr",
             ["shop.cs", "shop_items.cs", "shop_deploy.cs"]),
    "shop_items": ("examples/shop_items.newr", ["shop_items.cs"]),
    "todo": ("examples/todo.newr", ["todo.cs"]),
    "hello_api_client": ("examples/hello_api_client.newr",
                         ["hello_api_client.cs"]),
}

# The Rust twin of GOLDENS (M5): the same sources, `.rs` outputs.
# Bot programs also produce their standalone `<stem>_deploy.rs`
# registration script. The Cargo.toml is build scaffolding, not a
# golden (bless() ignores it; the conformance runner needs it in
# the temp dir to `cargo run` a bot program).
GOLDENS_RS = {
    "hello": ("examples/hello.newr", ["hello.rs"]),
    "hello_bot": ("examples/hello_bot.newr",
                  ["hello_bot.rs", "hello_bot_deploy.rs"]),
    "showcase": ("examples/showcase.newr", ["showcase.rs"]),
    "shop": ("examples/shop.newr",
             ["shop.rs", "shop_deploy.rs"]),
    "shop_items": ("examples/shop_items.newr", ["shop_items.rs"]),
    "todo": ("examples/todo.newr", ["todo.rs"]),
    "hello_api_client": ("examples/hello_api_client.newr",
                         ["hello_api_client.rs"]),
}

# The Kotlin twin of GOLDENS (M5): the same sources, `.kt` outputs.
# Bot programs also produce their standalone `<stem>_deploy.kt`
# registration script.
GOLDENS_KT = {
    "hello": ("examples/hello.newr", ["hello.kt"]),
    "hello_bot": ("examples/hello_bot.newr",
                  ["hello_bot.kt", "hello_bot_deploy.kt"]),
    "showcase": ("examples/showcase.newr", ["showcase.kt"]),
    "shop": ("examples/shop.newr",
             ["shop.kt", "shop_deploy.kt"]),
    "shop_items": ("examples/shop_items.newr", ["shop_items.kt"]),
    "todo": ("examples/todo.newr", ["todo.kt"]),
    "hello_api_client": ("examples/hello_api_client.newr",
                         ["hello_api_client.kt"]),
}

# The Dart twin of GOLDENS (M5): the same sources, `.dart` outputs.
# Bot programs also produce their standalone `<stem>_deploy.dart`
# registration script. The pubspec.yaml is build scaffolding, not a
# golden (bless() ignores it; the conformance runner needs it in
# the temp dir to `dart pub get` a bot program).
GOLDENS_DART = {
    "hello": ("examples/hello.newr", ["hello.dart"]),
    "hello_bot": ("examples/hello_bot.newr",
                  ["hello_bot.dart", "hello_bot_deploy.dart"]),
    "showcase": ("examples/showcase.newr", ["showcase.dart"]),
    "shop": ("examples/shop.newr",
             ["shop.dart", "shop_items.dart", "shop_deploy.dart"]),
    "shop_items": ("examples/shop_items.newr", ["shop_items.dart"]),
    "todo": ("examples/todo.newr", ["todo.dart"]),
    "hello_api_client": ("examples/hello_api_client.newr",
                         ["hello_api_client.dart"]),
}

# The Swift twin of GOLDENS: the same sources, `.swift` outputs.
# Bot programs (hello_bot, shop, showcase) are NOT goldens for
# Swift - the Swift bot emitter is pending (SwiftDisc), so they
# fail cleanly at _emit_bot_file. The main file is `<stem>.swift`
# (the entry point is an `@main` struct), so every golden has a
# distinct name and none collide.
GOLDENS_SWIFT = {
    "hello": ("examples/hello.newr", ["hello.swift"]),
    "shop_items": ("examples/shop_items.newr", ["shop_items.swift"]),
    "todo": ("examples/todo.newr", ["todo.swift"]),
    "hello_api_client": ("examples/hello_api_client.newr",
                         ["hello_api_client.swift"]),
}

_SUFFIX = {"py": ".py", "js": ".js", "java": ".java", "cs": ".cs",
           "rs": ".rs", "kt": ".kt", "dart": ".dart", "swift": ".swift"}
_RT_SRC = {"py": "newr_rt.py", "js": "newr_rt.js",
           "java": "newr_rt.java", "cs": "newr_rt.cs",
           "rs": "newr_rt.rs", "kt": "newr_rt.kt",
           "dart": "newr_rt.dart", "swift": "newr_rt.swift"}
# The runtime's file name next to the output (Java renames on copy,
# K1; the others keep their name).
_RT_COPY = {"py": "newr_rt.py", "js": "newr_rt.js",
            "java": "NewrRt.java", "cs": "newr_rt.cs",
            "rs": "newr_rt.rs", "kt": "newr_rt.kt",
            "dart": "newr_rt.dart", "swift": "newr_rt.swift"}
_GOLDENS_BY_TARGET = {"py": GOLDENS, "js": GOLDENS_JS,
                      "java": GOLDENS_JAVA, "cs": GOLDENS_CS,
                      "rs": GOLDENS_RS, "kt": GOLDENS_KT,
                      "dart": GOLDENS_DART, "swift": GOLDENS_SWIFT}
_GOLDEN_DIR_BY_TARGET = {"py": GOLDEN_DIR, "js": GOLDEN_DIR_JS,
                         "java": GOLDEN_DIR_JAVA, "cs": GOLDEN_DIR_CS,
                         "rs": GOLDEN_DIR_RS, "kt": GOLDEN_DIR_KT,
                         "dart": GOLDEN_DIR_DART,
                         "swift": GOLDEN_DIR_SWIFT}


#: Cleanup retry window for _tempdir: 10 tries, 1s apart (10s
#: total). A lingering build-server lock releases in a couple of
#: seconds; a stuck one still fails loudly after the window.
_TEMPDIR_TRIES = 10
_TEMPDIR_DELAY = 1.0


@contextlib.contextmanager
def _tempdir(prefix=None, dir=None):
    """tempfile.TemporaryDirectory whose cleanup retries on
    PermissionError: on Windows a just-exited `dotnet run` (or the
    VBCSCompiler/MSBuild server it spawns, or an AV scan) can still
    hold a build output open for a moment, and rmtree then fails
    with WinError 32 (main run 46258457997, cs emitter windows:
    all 50 programs before set_ops passed, then the per-program
    temp dir cleanup died on the lock). POSIX lets you delete an
    open file, so this only ever fires on Windows. After 10 tries
    the error is raised again, so a genuinely stuck lock still
    fails loudly instead of being silently ignored; before raising,
    _report_locked names the entries that would not die and the
    dotnet-family processes still alive. `prefix`/`dir` are
    forwarded to TemporaryDirectory (the app-pack tests place
    their temp dirs under ~/workspace, never /tmp). Yields the
    directory path, like TemporaryDirectory."""
    d = tempfile.TemporaryDirectory(prefix=prefix, dir=dir)
    try:
        yield d.name
    finally:
        for attempt in range(_TEMPDIR_TRIES):
            try:
                d.cleanup()
                break
            except PermissionError:
                if attempt == _TEMPDIR_TRIES - 1:
                    _report_locked(d.name)
                    raise
                time.sleep(_TEMPDIR_DELAY)


def _report_locked(root: str) -> None:
    """Best-effort diagnosis for a tempdir cleanup that will not
    die: list what is left in the directory, try deleting each
    remaining file and directory and list the ones that refuse,
    so the CI log names the locked entry instead of only the
    directory. A locked FILE means a process still holds it open
    (e.g. a running app and its dll); a locked DIRECTORY with no
    locked file inside means a process has the directory as its
    working directory (e.g. a lingering build server). Then dump
    the dotnet-family processes still alive with their command
    lines, so the next failure names the locker instead of
    guessing at it (cs-win run 46307804540: mod_time's temp dir
    refused rmdir after 10 retries with no locked file inside,
    and the shutdown fixup did not fix it). Never raises; the
    directory is temp garbage, so an entry deleted here is no
    loss."""
    try:
        remaining = [os.path.join(dp, n)
                     for dp, dns, fns in os.walk(root)
                     for n in dns + fns]
        print(f"tempdir cleanup failed: {len(remaining)} entr(ies) "
              f"left under {root}:")
        for p in remaining[:20]:
            print(f"  remaining: {p}")
    except OSError:
        pass
    locked: list[str] = []
    try:
        for dirpath, dirnames, filenames in os.walk(root, topdown=False):
            for name in filenames:
                p = os.path.join(dirpath, name)
                try:
                    os.remove(p)
                except OSError:
                    locked.append(p)
            for name in dirnames:
                p = os.path.join(dirpath, name)
                try:
                    os.rmdir(p)
                except OSError:
                    locked.append(p + "/")
    except OSError:
        pass
    if locked:
        print(f"tempdir cleanup failed: {len(locked)} locked "
              f"entr(ies) under {root}:")
        for p in locked[:20]:
            print(f"  locked: {p}")
    else:
        print("tempdir cleanup failed: no locked file inside; "
              "the directory itself is held (a process cwd).")
    _dump_dotnet_processes()


def _dump_dotnet_processes() -> None:
    """Best-effort dump of the processes that could hold the
    temp dir: the dotnet family (dotnet, VBCSCompiler, MSBuild)
    with their full command lines, plus any process still alive
    whose parent is this harness (an orphaned program or pair
    server). Format-List, not Format-Table: the table truncated
    the command line and hid CreationDate (run 46354584554 named
    a suspect `dotnet exec ... avalonia.buildservices ...` but
    not when it started or who spawned it). ParentProcessId +
    CreationDate pin the locker to the build that spawned it.
    Never raises; a missing tool just prints that the dump is
    unavailable."""
    try:
        if os.name == "nt":
            ps = ("Get-CimInstance Win32_Process | Where-Object "
                  "{ $_.Name -match '^(dotnet|VBCSCompiler|MSBuild)"
                  "\\.exe$' -or $_.ParentProcessId -eq "
                  f"{os.getpid()} }} | Select-Object ProcessId, "
                  "ParentProcessId, Name, CommandLine, "
                  "CreationDate, ExecutablePath | Format-List | "
                  "Out-String -Width 1000")
            r = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps],
                capture_output=True, text=True, timeout=20)
            out = (r.stdout or "").strip()
            print("processes that could hold the temp dir:\n"
                  + (out if out else "  (none)"))
        else:
            r = subprocess.run(["ps", "-eo", "pid,ppid,etime,args"],
                               capture_output=True, text=True,
                               timeout=20)
            me = str(os.getpid())
            lines = []
            for ln in (r.stdout or "").splitlines():
                parts = ln.split()
                if len(parts) < 2:
                    continue
                if (any(k in ln.lower() for k in
                        ("dotnet", "vbcscompiler", "msbuild"))
                        or parts[1] == me):
                    lines.append(ln)
            print("processes that could hold the temp dir:")
            for ln in lines[:20]:
                print("  " + ln.strip())
            if not lines:
                print("  (none)")
    except Exception as exc:  # noqa: BLE001 - diagnostic only
        print(f"dotnet process dump unavailable: {exc}")


#: PowerShell that kills the Avalonia build-services Collector:
#: `dotnet exec ... Avalonia.BuildServices.Collector.dll` is
#: spawned by MSBuild when a project references Avalonia (every
#: `ui.*` program gets the Avalonia PackageReferences), and it
#: stays alive after the build with the project directory as its
#: working directory, so the per-program temp dir cannot be
#: deleted on Windows (WinError 32, no locked file inside).
#: `dotnet build-server shutdown` does not kill it: it is not a
#: build server. Killing it after the build is safe: the build
#: already finished, and the next ui build respawns it. The
#: command prints the number of processes killed.
_AVALONIA_COLLECTOR_PS = (
    "$procs = Get-CimInstance Win32_Process | Where-Object "
    "{ $_.CommandLine -match 'Avalonia\\.BuildServices\\.Collector' }; "
    "$procs | ForEach-Object { Stop-Process -Id $_.ProcessId -Force "
    "-ErrorAction SilentlyContinue }; @($procs).Count")


def _kill_avalonia_collector() -> int:
    """Kill the Avalonia BuildServices Collector, if one is alive.

    The locker behind the cs-win tempdir failure (run 46362642880,
    job 141661051020): the first `ui.*` program after mod_time
    (mod_ui_button) pulls Avalonia at build time, MSBuild spawns
    the Collector at 06:16:03 UTC, the conformance run crashes at
    06:16:20 UTC deleting that program's temp dir, and the dump
    shows the Collector as the only dotnet-family process still
    alive (parent MSBuild node already dead). Windows-only: POSIX
    lets you delete a directory that is a process cwd, so this
    never fires there. Best-effort, never raises; returns how
    many Collector processes were killed (0 when none was alive).
    """
    if os.name != "nt":
        return 0
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             _AVALONIA_COLLECTOR_PS],
            capture_output=True, text=True, timeout=30)
        try:
            killed = int((r.stdout or "").strip())
        except ValueError:
            killed = 0
        if killed:
            print(f"killed {killed} Avalonia BuildServices "
                  f"Collector process(es)")
        return killed
    except Exception as exc:  # noqa: BLE001 - best-effort cleanup
        print(f"Avalonia Collector kill failed: {exc}")
        return 0


def _build_to_temp(source: Path, target: str = "py") -> dict[str, str]:
    """Build a source into a temp dir; return {basename: text}.

    The source is passed repo-relative (e.g. `examples/shop.newr`)
    so the emitted header names it that way (D2) - the golden
    header is deterministic.
    """
    suffix = _SUFFIX[target]
    with _tempdir() as d:
        out = Path(d) / (source.stem + suffix)
        r = subprocess.run(
            [sys.executable, str(LAUNCHER), "build", "--target", target,
             str(source), "-o", str(out)],
            capture_output=True, text=True, cwd=ROOT)
        if r.returncode != 0:
            raise RuntimeError(
                f"build failed for {source}: {r.stdout}{r.stderr}")
        files = {}
        for p in Path(d).rglob(f"*{suffix}"):
            if p.name in ("newr_rt.py", "newr_rt.js", "newr_rt.java",
                          "NewrRt.java", "newr_rt.cs", "newr_rt.rs",
                          "newr_rt.kt", "newr_rt.dart", "newr_rt.swift"):
                continue
            files[p.name] = p.read_text(encoding="utf-8")
        if target == "cs":
            # The .csproj is build scaffolding, not a golden - but
            # the conformance runner needs it in the temp dir to
            # `dotnet run` the program (the glob above only matches
            # *.cs). bless() ignores it: GOLDENS_CS lists only .cs.
            for p in Path(d).rglob("*.csproj"):
                files[p.name] = p.read_text(encoding="utf-8")
        if target == "rs":
            # The Cargo.toml is build scaffolding, not a golden —
            # the conformance runner needs it in the temp dir to
            # `cargo run` a bot program (plain programs compile
            # with plain rustc and need no Cargo.toml).
            for p in Path(d).rglob("Cargo.toml"):
                files[p.name] = p.read_text(encoding="utf-8")
        if target == "dart":
            # The pubspec.yaml is build scaffolding, not a golden —
            # the conformance runner needs it in the temp dir to
            # `dart pub get` a bot program (plain programs run with
            # plain `dart` and need no pubspec).
            for p in Path(d).rglob("pubspec.yaml"):
                files[p.name] = p.read_text(encoding="utf-8")
        return files


def bless(only: str | None = None, target: str = "py") -> int:
    goldens = _GOLDENS_BY_TARGET[target]
    golden_dir = _GOLDEN_DIR_BY_TARGET[target]
    names = [only] if only else sorted(goldens)
    for name in names:
        if name not in goldens:
            print(f"unknown golden `{name}` (known: "
                  + ", ".join(sorted(goldens)) + ")", file=sys.stderr)
            return 1
        source, outputs = goldens[name]
        files = _build_to_temp(Path(source), target=target)
        golden_dir.mkdir(parents=True, exist_ok=True)
        for out in outputs:
            if out not in files:
                print(f"build of {source} did not produce {out}",
                      file=sys.stderr)
                return 1
            dest = golden_dir / out
            dest.write_text(files[out], encoding="utf-8")
            print(f"blessed {dest.relative_to(ROOT)} from {source}")
    return 0


#: How long the pair harness waits for the server's `listening`
#: line. SPEC.md SS12.8 gives a single program 60s to run; a
#: server that binds and prints must fit in the same budget. The
#: old 10s was too tight: on macOS runners the pair server never
#: printed in time on any of the seven targets (run 46225791795,
#: 14 macOS jobs, all `exit None`), while the same servers print
#: in under a second on Linux.
_LISTEN_TIMEOUT = 60.0


def _wait_listening(proc: subprocess.Popen,
                    timeout: float = _LISTEN_TIMEOUT) -> str | None:
    """Read the server's stdout until its `listening on
    127.0.0.1:PORT` line (the first line it prints), and return
    the port. None when the line never arrives: the server exited
    early, or the wait timed out. Both pipes are drained: the
    server's stderr is read on its own thread, so a server that
    writes a lot to stderr cannot fill the pipe buffer and stall
    before it prints (that deadlock looks exactly like a server
    that never starts). On failure the diagnostics are printed
    here (lines seen, stderr tail, whether the process is still
    alive) so the next CI failure names its cause instead of
    just saying the line never arrived."""
    lines: queue.Queue[str | None] = queue.Queue()
    stderr_chunks: list[str] = []

    def _read_stdout() -> None:
        try:
            for line in proc.stdout:  # type: ignore[union-attr]
                lines.put(line)
        except Exception:  # noqa: BLE001 - reader thread, just end
            pass
        lines.put(None)  # EOF: the server exited

    def _read_stderr() -> None:
        try:
            while True:
                chunk = proc.stderr.read(4096)  # type: ignore[union-attr]
                if not chunk:
                    break
                stderr_chunks.append(chunk)
        except Exception:  # noqa: BLE001 - reader thread, just end
            pass

    threading.Thread(target=_read_stdout, daemon=True).start()
    threading.Thread(target=_read_stderr, daemon=True).start()
    seen: list[str] = []
    deadline = time.monotonic() + timeout
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            line = lines.get(timeout=remaining)
        except queue.Empty:
            break
        if line is None:
            break
        seen.append(line)
        m = re.match(r"listening on 127\.0\.0\.1:(\d+)\s*$",
                     line.strip())
        if m:
            return m.group(1)
    alive = proc.poll() is None
    err_tail = "".join(stderr_chunks)[-500:]
    print(f"listening wait failed after {timeout:.0f}s "
          f"(server {'still running' if alive else 'exited'}"
          + (f" exit {proc.poll()}" if not alive else "")
          + f", {len(seen)} stdout line(s) seen"
          + (f": {seen[:3]!r}" if seen else "")
          + (f", stderr tail: {err_tail!r}" if err_tail else
             ", stderr empty") + ")")
    return None


def _pair_cmds(target: str, server_dir: Path,
               client_dir: Path) -> tuple[list[str], list[str],
                                         dict | None] | None:
    """(server argv, client argv without the port, extra env) for
    the http pair test, after any per-target compile step. Returns
    None (after printing SKIP) when the target toolchain is
    missing, matching the single-process loop. Raises
    RuntimeError on a compile failure."""
    suffix = _SUFFIX[target]
    server_main = str(server_dir / (_PAIR_SERVER + suffix))
    client_main = str(client_dir / (_PAIR_CLIENT + suffix))
    if target == "py":
        return ([sys.executable, server_main],
                [sys.executable, client_main], None)
    if target == "js":
        return (["node", server_main], ["node", client_main], None)
    if target == "java":
        if JAVAC is None or JAVA is None:
            print("SKIP java: no JDK found "
                  "(JAVA_HOME / ~/jdk-21 / PATH)")
            return None
        for d in (server_dir, client_dir):
            c = subprocess.run(
                [JAVAC, *[str(p) for p in d.glob("*.java")]],
                capture_output=True, text=True, cwd=d)
            if c.returncode != 0:
                raise RuntimeError(f"javac exit {c.returncode}\n"
                                   f"{c.stderr}")
        return ([JAVA, _PAIR_SERVER], [JAVA, _PAIR_CLIENT], None)
    if target == "rs":
        if RUSTC is None:
            print("SKIP rs: no rustc found "
                  "(CARGO_HOME / ~/.cargo/bin / PATH)")
            return None
        if (server_dir / "Cargo.toml").exists():
            # An http/json program: the crate needs cargo
            # (tiny_http, ureq, serde_json). Build FIRST and run
            # the binary directly: `cargo run` would compile
            # inside the server start, and the 60s listening
            # wait would expire while cargo is still building
            # (ring takes minutes on a cold cache). The [[bin]]
            # name is the program stem.
            if CARGO is None:
                print("SKIP rs: no cargo found "
                      "(CARGO_HOME / ~/.cargo/bin / PATH)")
                return None
            for d in (server_dir, client_dir):
                c = subprocess.run(
                    [CARGO, "build", "--quiet"],
                    capture_output=True, text=True, cwd=d)
                if c.returncode != 0:
                    raise RuntimeError(f"cargo build exit "
                                       f"{c.returncode}\n{c.stderr}")
            return ([str(_cargo_target_dir(server_dir) / "debug"
                         / _PAIR_SERVER)],
                    [str(_cargo_target_dir(client_dir) / "debug"
                         / _PAIR_CLIENT)], None)
        # Plain program: rustc compiles the bin directly.
        for d, stem in ((server_dir, _PAIR_SERVER),
                        (client_dir, _PAIR_CLIENT)):
            c = subprocess.run(
                [RUSTC, str(d / (stem + suffix)), "-o",
                 str(d / stem)],
                capture_output=True, text=True, cwd=d)
            if c.returncode != 0:
                raise RuntimeError(f"rustc exit {c.returncode}\n"
                                   f"{c.stderr}")
        return ([str(server_dir / _PAIR_SERVER)],
                [str(client_dir / _PAIR_CLIENT)], None)
    if target == "kt":
        if KOTLINC is None or JAVA is None:
            print("SKIP kt: no kotlinc/java found "
                  "(KOTLIN_HOME / ~/kotlin / PATH)")
            return None
        for d in (server_dir, client_dir):
            c = subprocess.run(
                [KOTLINC, *[str(p) for p in d.glob("*.kt")],
                 "-include-runtime", "-d", str(d / "app.jar")],
                capture_output=True, text=True, cwd=d)
            if c.returncode != 0:
                raise RuntimeError(f"kotlinc exit {c.returncode}\n"
                                   f"{c.stderr}")
        return ([JAVA, "-jar", str(server_dir / "app.jar")],
                [JAVA, "-jar", str(client_dir / "app.jar")], None)
    if target == "dart":
        if DART is None:
            print("SKIP dart: no dart found "
                  "(DART_HOME / ~/dart-sdk / PATH)")
            return None
        return ([DART, server_main], [DART, client_main], None)
    if target == "swift":
        if SWIFTC is None:
            print("SKIP swift: no swiftc found (PATH)")
            return None
        # Plain program: swiftc compiles the bin directly.
        # `-parse-as-library`: without it a plain `swiftc`
        # treats the files as top-level code and rejects the
        # emitter's `@main` struct (CI run 46574810825). The
        # db flags come from the files on disk (the pair halves
        # never use `db.*`, so this is the plain `-I` only).
        for d, stem in ((server_dir, _PAIR_SERVER),
                        (client_dir, _PAIR_CLIENT)):
            pair_files = {p.name: p.read_text(encoding="utf-8")
                          for p in d.glob("*.swift")}
            c = subprocess.run(
                [SWIFTC, "-parse-as-library",
                 *[str(p) for p in d.glob("*.swift")],
                 *_swift_compile_args(pair_files), "-o",
                 str(d / stem)],
                capture_output=True, text=True, cwd=d)
            if c.returncode != 0:
                raise RuntimeError(f"swiftc exit {c.returncode}\n"
                                   f"{c.stderr}")
        return ([str(server_dir / _PAIR_SERVER)],
                [str(client_dir / _PAIR_CLIENT)], None)
    # cs
    if DOTNET is None:
        print("SKIP cs: no dotnet found "
              "(DOTNET_ROOT / ~/.dotnet / PATH)")
        return None
    env = dict(os.environ)
    env["DOTNET_CLI_TELEMETRY_OPTOUT"] = "1"
    return ([DOTNET, "run", "--project",
             str(server_dir / (_PAIR_SERVER + ".csproj"))],
            [DOTNET, "run", "--project",
             str(client_dir / (_PAIR_CLIENT + ".csproj")), "--"], env)


def _cargo_target_dir(program_dir: Path) -> Path:
    """Where `cargo build` puts the binary for a program in
    `program_dir`. Cargo honors CARGO_TARGET_DIR when it is set (CI
    shares one target dir across steps so dependencies are compiled
    once); otherwise the binary lands in the program directory's own
    `target/`. The harness must look in the same place cargo wrote.
    """
    shared = os.environ.get("CARGO_TARGET_DIR")
    if shared:
        return Path(shared)
    return program_dir / "target"


def _run_http_pair(target: str) -> int:
    """The http pair test (M8b): mod_http_server binds an
    ephemeral port and blocks forever, so the single-process loop
    cannot run it. Start the server, wait up to 60s for its
    `listening on 127.0.0.1:PORT` line, run mod_http_client with
    the port as argv[1], expect exit 0 with PASS as its last
    line, then kill the server. The server's exit code is never
    checked (it is killed, not exited). Returns 0 on PASS, 1 on
    failure (the FAIL line is printed here)."""
    try:
        server_files = _build_to_temp(
            ROOT / "conformance" / "ok" / (_PAIR_SERVER + ".newr"),
            target=target)
        client_files = _build_to_temp(
            ROOT / "conformance" / "ok" / (_PAIR_CLIENT + ".newr"),
            target=target)
    except RuntimeError as exc:
        print(f"FAIL {_PAIR_CLIENT}.newr (pair): {exc}")
        return 1
    if target == "swift":
        reason = _swift_emit_only()
        if reason is not None:
            # Emission succeeded for both halves; execution is
            # unavailable, so the pair counts as emit-only.
            print(f"ok {_PAIR_SERVER}.newr (pair, emit only - {reason})")
            print(f"ok {_PAIR_CLIENT}.newr (pair, emit only - {reason})")
            return 0
    rt_src = _RT_SRC[target]
    rt_copy = _RT_COPY[target]
    rt_text = (ROOT / "compiler" / rt_src).read_text(encoding="utf-8")
    with _tempdir() as sd, \
            _tempdir() as cd:
        server_dir, client_dir = Path(sd), Path(cd)
        for name, text in server_files.items():
            (server_dir / name).write_text(text, encoding="utf-8")
        (server_dir / rt_copy).write_text(rt_text, encoding="utf-8")
        for name, text in client_files.items():
            (client_dir / name).write_text(text, encoding="utf-8")
        (client_dir / rt_copy).write_text(rt_text, encoding="utf-8")
        try:
            cmds = _pair_cmds(target, server_dir, client_dir)
        except RuntimeError as exc:
            print(f"FAIL {_PAIR_CLIENT}.newr (pair): {exc}")
            return 1
        if cmds is None:
            return 0  # toolchain SKIP, printed by _pair_cmds
        server_cmd, client_cmd, env = cmds
        proc = subprocess.Popen(
            server_cmd, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, cwd=server_dir,
            env=env)
        try:
            port = _wait_listening(proc)
            if port is None:
                # _wait_listening already printed the diagnostics
                # (lines seen, stderr tail, alive or exited).
                print(f"FAIL {_PAIR_CLIENT}.newr (pair): server "
                      f"never printed its listening line "
                      f"(exit {proc.poll()})")
                return 1
            try:
                r = subprocess.run(
                    [*client_cmd, port], capture_output=True,
                    text=True, cwd=client_dir, env=env, timeout=60)
            except subprocess.TimeoutExpired:
                print(f"FAIL {_PAIR_CLIENT}.newr (pair): client "
                      "timed out after 60s")
                return 1
            last = (r.stdout.strip().splitlines()[-1]
                    if r.stdout.strip() else "")
            if r.returncode != 0:
                print(f"FAIL {_PAIR_CLIENT}.newr (pair): client "
                      f"exit {r.returncode}\n{r.stderr}")
                return 1
            if last != "PASS":
                print(f"FAIL {_PAIR_CLIENT}.newr (pair): client "
                      f"last line {last!r} != 'PASS' "
                      f"(stdout {r.stdout!r})")
                return 1
            print(f"ok {_PAIR_SERVER}.newr (pair)")
            print(f"ok {_PAIR_CLIENT}.newr (pair, port {port})")
            return 0
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            if proc.stdout:
                proc.stdout.close()
            if proc.stderr:
                proc.stderr.close()


# The http pair programs (M8b): the server binds an ephemeral
# port and blocks forever, so the single-process loop cannot run
# it; the client takes the port as argv[1]. Handled together by
# _run_http_pair.
_PAIR_SERVER = "mod_http_server"
_PAIR_CLIENT = "mod_http_client"


#: The single-process timeout (SPEC.md SS12.8): a program that
#: opens a GUI event loop, or otherwise never exits, fails its
#: conformance run instead of hanging the suite. Compile steps
#: (javac, rustc, kotlinc, `dart pub get`, `dotnet restore`) have
#: no timeout: they are setup, not the program under test.
_RUN_TIMEOUT = 60


def _run(cmd, **kwargs):
    """Run a program with the 60 second timeout. A timeout returns
    a CompletedProcess with returncode 124 and the timeout noted
    on stderr, so the caller reports FAIL instead of the suite
    hanging."""
    try:
        return subprocess.run(cmd, timeout=_RUN_TIMEOUT, **kwargs)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(cmd, 124, "",
                                           "timed out after 60s")


def run_conformance(target: str = "py", only: str | None = None) -> int:
    """Build + run every ok program; each must exit 0 and print
    `PASS` as its last line (the program self-verifies - the
    honest equivalent of Gleam's model, since v1 has no in-language
    test framework). A program may print other lines before its
    verdict. With `only`, run just that one program (M9: for
    re-checking a single failure without re-running the corpus)."""
    ok_dir = ROOT / "conformance" / "ok"
    failures = 0
    suffix = _SUFFIX[target]
    rt_src = _RT_SRC[target]
    rt_copy = _RT_COPY[target]
    for path in sorted(ok_dir.glob("*.newr")):
        if only is not None and path.stem != only:
            continue
        if path.stem == _PAIR_SERVER:
            # Runs only as half of the pair test (it blocks
            # forever); skip it in the single-process loop.
            continue
        if path.stem == _PAIR_CLIENT:
            failures += _run_http_pair(target)
            continue
        files = _build_to_temp(Path(str(path.relative_to(ROOT))),
                               target=target)
        main = path.stem + suffix
        if target == "swift":
            reason = _swift_emit_only()
            if reason is not None:
                # Emission succeeded (the build above would have
                # raised on an emitter failure); execution is
                # unavailable, so the program counts as emit-only.
                print(f"ok {path.name} (emit only - {reason})")
                continue
            if path.stem == "mod_db" and sys.platform == "win32":
                # Windows Swift has no system SQLite (no
                # SQLite3/CSQLite module, nothing to link), so
                # the db section of the runtime is compiled out
                # there and the program cannot compile - an
                # explicit skip, not a failure. Linux and macOS
                # execute it (M9b).
                print(f"SKIP {path.name}: no SQLite module on "
                      "Windows Swift")
                continue
        with _tempdir() as d:
            for name, text in files.items():
                (Path(d) / name).write_text(text, encoding="utf-8")
            rt = ROOT / "compiler" / rt_src
            (Path(d) / rt_copy).write_text(
                rt.read_text(encoding="utf-8"), encoding="utf-8")
            if target == "js":
                cmd = ["node", str(Path(d) / main)]
                r = _run(cmd, capture_output=True, text=True,
                         cwd=d)
            elif target == "py":
                cmd = [sys.executable, str(Path(d) / main)]
                r = _run(cmd, capture_output=True, text=True,
                         cwd=d)
            elif target == "java":
                if JAVAC is None or JAVA is None:
                    print("SKIP java: no JDK found "
                          "(JAVA_HOME / ~/jdk-21 / PATH)")
                    return 0
                java_files = [str(p) for p in Path(d).glob("*.java")]
                c = subprocess.run([JAVAC, *java_files],
                                   capture_output=True, text=True, cwd=d)
                if c.returncode != 0:
                    print(f"FAIL {path.name}: javac exit "
                          f"{c.returncode}\n{c.stderr}")
                    failures += 1
                    continue
                if any("NewrRt.dbOpen(" in t for t in files.values()):
                    # A `db.*` program: the driver jar is needed at
                    # run time (compile needs only java.sql).
                    jars = _jdbc_classpath()
                    if jars is None:
                        print(f"SKIP {path.name}: sqlite-jdbc jars "
                              "unavailable")
                        continue
                    cp = os.pathsep.join([str(d), *jars])
                    r = _run([JAVA, "-cp", cp, path.stem],
                             capture_output=True, text=True,
                             cwd=d)
                else:
                    r = _run([JAVA, path.stem],
                             capture_output=True, text=True,
                             cwd=d)
            elif target == "rs":
                if RUSTC is None:
                    print("SKIP rs: no rustc found "
                          "(CARGO_HOME / ~/.cargo/bin / PATH)")
                    return 0
                if "Cargo.toml" in files:
                    # A bot program (or a store program): the crate
                    # needs cargo (serenity/poise, rusqlite).
                    # Build FIRST and run the binary directly (M9):
                    # `cargo run` would compile inside the 60s run
                    # timeout, and a cold dep compile (rusqlite
                    # bundled, serde_json, ring) takes minutes on a
                    # loaded VM, so the program never got to run.
                    # Same pattern as the http pair path below, which
                    # already builds first for exactly this reason.
                    if CARGO is None:
                        print("SKIP rs: no cargo found "
                              "(CARGO_HOME / ~/.cargo/bin / PATH)")
                        return 0
                    c = subprocess.run(
                        [CARGO, "build", "--quiet"],
                        capture_output=True, text=True, cwd=d)
                    if c.returncode != 0:
                        print(f"FAIL {path.name}: cargo build exit "
                              f"{c.returncode}\n{c.stderr}")
                        failures += 1
                        continue
                    r = _run(
                        [str(_cargo_target_dir(Path(d)) / "debug"
                             / path.stem)],
                        capture_output=True, text=True, cwd=d)
                else:
                    # Plain program: rustc compiles the bin
                    # directly; `mod newr_rt;` resolves from the
                    # same directory.
                    c = subprocess.run(
                        [RUSTC, str(Path(d) / main), "-o",
                         str(Path(d) / path.stem)],
                        capture_output=True, text=True, cwd=d)
                    if c.returncode != 0:
                        print(f"FAIL {path.name}: rustc exit "
                              f"{c.returncode}\n{c.stderr}")
                        failures += 1
                        continue
                    r = _run([str(Path(d) / path.stem)],
                             capture_output=True, text=True,
                             cwd=d)
            elif target == "kt":
                if KOTLINC is None or JAVA is None:
                    print("SKIP kt: no kotlinc/java found "
                          "(KOTLIN_HOME / ~/kotlin / PATH)")
                    return 0
                kt_files = [str(p) for p in Path(d).glob("*.kt")]
                c = subprocess.run(
                    [KOTLINC, *kt_files, "-include-runtime",
                     "-d", str(Path(d) / "app.jar")],
                    capture_output=True, text=True, cwd=d)
                if c.returncode != 0:
                    print(f"FAIL {path.name}: kotlinc exit "
                          f"{c.returncode}\n{c.stderr}")
                    failures += 1
                    continue
                if any("NewrRt.dbOpen(" in t for t in files.values()):
                    # A `db.*` program: the driver jar is needed at
                    # run time. `java -jar` ignores -cp, so run the
                    # main class directly on the classpath (the
                    # facade class is <Stem>Kt, first letter upper).
                    jars = _jdbc_classpath()
                    if jars is None:
                        print(f"SKIP {path.name}: sqlite-jdbc jars "
                              "unavailable")
                        continue
                    cp = os.pathsep.join(
                        [str(Path(d) / "app.jar"), *jars])
                    main_class = (path.stem[:1].upper()
                                  + path.stem[1:] + "Kt")
                    r = _run([JAVA, "-cp", cp, main_class],
                             capture_output=True, text=True,
                             cwd=d)
                else:
                    r = _run([JAVA, "-jar",
                              str(Path(d) / "app.jar")],
                             capture_output=True, text=True,
                             cwd=d)
            elif target == "dart":
                if DART is None:
                    print("SKIP dart: no dart found "
                          "(DART_HOME / ~/dart-sdk / PATH)")
                    return 0
                if "pubspec.yaml" in files:
                    # A bot program (nyxx): resolve packages first.
                    g = subprocess.run(
                        [DART, "pub", "get"],
                        capture_output=True, text=True, cwd=d)
                    if g.returncode != 0:
                        print(f"FAIL {path.name}: dart pub get exit "
                              f"{g.returncode}\n{g.stderr}")
                        failures += 1
                        continue
                    r = _run([DART, "run", str(Path(d) / main)],
                             capture_output=True, text=True,
                             cwd=d)
                else:
                    r = _run([DART, str(Path(d) / main)],
                             capture_output=True, text=True,
                             cwd=d)
            elif target == "swift":
                # Plain program: swiftc compiles the bin directly;
                # `newr_rt.swift` resolves from the same directory.
                # `-parse-as-library`: without it a plain `swiftc`
                # treats the files as top-level code and rejects
                # the emitter's `@main` struct (CI run 46574810825).
                # A `db.*` program also needs the CSQLite include
                # path and the sqlite3 link (M9b).
                swift_files = [str(p) for p in Path(d).glob("*.swift")]
                c = subprocess.run(
                    [SWIFTC, "-parse-as-library", *swift_files,
                     *_swift_compile_args(files),
                     "-o", str(Path(d) / path.stem)],
                    capture_output=True, text=True, cwd=d)
                if c.returncode != 0:
                    print(f"FAIL {path.name}: swiftc exit "
                          f"{c.returncode}\n{c.stderr}")
                    failures += 1
                    continue
                r = _run([str(Path(d) / path.stem)],
                         capture_output=True, text=True,
                         cwd=d)
            else:  # cs
                if DOTNET is None:
                    print("SKIP cs: no dotnet found "
                          "(DOTNET_ROOT / ~/.dotnet / PATH)")
                    return 0
                env = dict(os.environ)
                env["DOTNET_CLI_TELEMETRY_OPTOUT"] = "1"
                # Build FIRST and run the dll directly (M9, same
                # pattern as the rs branch): `dotnet run` wraps
                # the app in a CLI process, so a timeout kill (or
                # any CLI kill) orphans the app host, which keeps
                # the built dll locked and the per-program temp
                # dir undeletable on Windows (WinError 32, cs
                # emitter windows: set_ops on main run 46258457997
                # and on both PR #8 runs, 50 programs ok first).
                # Running `dotnet <dll>` makes the app host the
                # direct child, so a kill is clean; the build is
                # setup, not the program under test, so it has no
                # timeout. The dll lands at
                # bin/Debug/net8.0/<stem>.dll (AssemblyName is the
                # stem, TargetFramework net8.0).
                # The build runs with cwd=ROOT (paths are absolute,
                # outputs land next to the csproj) and with node
                # reuse + shared compilation off: a lingering
                # MSBuild/VBCSCompiler server keeps the temp dir
                # as its working directory, and on Windows that
                # makes the dir itself undeletable (WinError 32
                # naming the dir, no locked file inside). Hermetic
                # builds cost a little speed and remove the lock.
                env["MSBUILDDISABLENODEREUSE"] = "1"
                b = subprocess.run(
                    [DOTNET, "build", "--nologo", "-v", "q",
                     "-p:UseSharedCompilation=false",
                     str(Path(d) / (path.stem + ".csproj"))],
                    capture_output=True, text=True, cwd=ROOT, env=env)
                # Kill the Avalonia Collector the build may have
                # spawned (a `ui.*` program pulls Avalonia, and
                # MSBuild starts the Collector, which stays alive
                # holding the project dir and makes this temp dir
                # undeletable on Windows). It runs before the
                # returncode check so a failed build is cleaned
                # up too; the run below is `dotnet <dll>`, no
                # MSBuild, so nothing respawns it before cleanup.
                _kill_avalonia_collector()
                if b.returncode != 0:
                    print(f"FAIL {path.name}: dotnet build exit "
                          f"{b.returncode}\n{b.stdout}{b.stderr}")
                    failures += 1
                    continue
                dll = (Path(d) / "bin" / "Debug" / "net8.0"
                       / (path.stem + ".dll"))
                if not dll.is_file():
                    print(f"FAIL {path.name}: dotnet build exit 0 "
                          f"but no dll appeared at {dll}")
                    failures += 1
                    continue
                r = _run([DOTNET, str(dll)],
                         capture_output=True, text=True, cwd=d, env=env)
                # Shut the build servers down before the temp dir
                # is cleaned up: a lingering MSBuild/VBCSCompiler
                # server keeps the temp dir as its working
                # directory, and on Windows that makes the dir
                # itself undeletable (WinError 32 naming the dir,
                # no locked file inside; _report_locked found
                # nothing). The hermetic flags above reduce server
                # reuse but the servers still linger after the
                # last build (orphaned MSBuild/VBCSCompiler/dotnet
                # processes are alive at job cleanup in every
                # failing run). Best-effort: a shutdown failure
                # must not fail the program, the retry in _tempdir
                # is the backstop. A non-zero shutdown is printed:
                # a silent failure here used to hide that the
                # servers were never shut down at all (cs-win run
                # 46307804540 failed the same way with the fixup
                # in place, so the shutdown result must be visible).
                try:
                    s = subprocess.run(
                        [DOTNET, "build-server", "shutdown"],
                        capture_output=True, text=True, cwd=ROOT,
                        env=env, timeout=30)
                    if s.returncode != 0:
                        print(f"dotnet build-server shutdown exit "
                              f"{s.returncode}: "
                              f"{(s.stdout + s.stderr).strip()[:500]}")
                except Exception as exc:
                    print(f"dotnet build-server shutdown failed: {exc}")
        last = r.stdout.strip().splitlines()[-1] if r.stdout.strip() else ""
        if r.returncode != 0:
            print(f"FAIL {path.name}: exit {r.returncode}\n{r.stderr}")
            failures += 1
        elif last != "PASS":
            print(f"FAIL {path.name}: last line {last!r} != 'PASS' "
                  f"(stdout {r.stdout!r})")
            failures += 1
        else:
            print(f"ok {path.name}")
    return 1 if failures else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bless", action="store_true",
                        help="regenerate goldens for the target")
    parser.add_argument("--target", default="py",
                        choices=("py", "js", "java", "cs", "rs", "kt",
                                 "dart", "swift"),
                        help="target to build/run (default py)")
    parser.add_argument("--only", metavar="NAME",
                        help="with --bless, regenerate one golden; "
                             "without it, run just that one program")
    args = parser.parse_args(argv)
    if args.bless:
        return bless(args.only, target=args.target)
    return run_conformance(target=args.target, only=args.only)


if __name__ == "__main__":
    raise SystemExit(main())
