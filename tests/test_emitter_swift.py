"""Tests for the Swift emitter (compiler/emitter_swift.py, SPEC §18
target #8).

The Swift runtime core landed in M9a (`compiler/newr_rt.swift`),
so tests both pin emit decisions AND run the emitted program
(`run_swift_src`: compile with `swiftc -parse-as-library *.swift
-o <stem>`, run the binary; the flag is required because a plain
`swiftc` treats the files as top-level code and rejects `@main` -
CI run 46574810825), guarded by `skipUnless(SWIFTC and
RT_SWIFT_SRC.exists(), ...)` and mirroring tests/test_emitter_kt.py.
`swiftc` 6.2 is installed on this VM at `~/swift` since 1 Dec 2026.
Every test pins a decision from the emitter's docstring or a SPEC
rule the emitter must preserve - including the Swift-specific traps
(Int64 everywhere, checked arithmetic via NewrRt helpers, `@main`
struct entry point because only `main.swift` may hold top-level code,
nullable globals are `T?` not `T?!`, `??`/`or` lowers to a throwing
`NewrRt.coalesce`, closures capture by value via snapshot locals,
structs are Swift structs with per-line `let` fields, structs and
enums are Hashable so they work in sets).
"""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from compiler.checker import check_program
from compiler.discord_check import check_discord, discord_providers
from compiler.resolver import resolve_source

ROOT = Path(__file__).resolve().parent.parent
RT_SWIFT_SRC = ROOT / "compiler" / "newr_rt.swift"


def _find_swiftc():
    """Find swiftc: ~/swift/usr/bin, then PATH (the same lookup
    conformance/run.py uses)."""
    p = Path.home() / "swift" / "usr" / "bin" / "swiftc"
    if p.exists():
        return str(p)
    return shutil.which("swiftc")


SWIFTC = _find_swiftc()


try:
    from compiler.emitter_swift import EmitterError, emit_program \
        as emit_swift
    HAS_SWIFT_EMITTER = True
except ImportError:
    HAS_SWIFT_EMITTER = False


def full_program(src, filename="<test>.newr"):
    """Resolve + check a source string; assert it is clean."""
    resolved = resolve_source(src, filename)
    diags = list(resolved.diagnostics)
    diags += check_program(
        resolved.program,
        providers=discord_providers(resolved.program)).diagnostics
    diags += check_discord(resolved.program)
    errs = [d for d in diags if d.is_error()]
    assert not errs, [f"{d.code}: {d.message}" for d in errs]
    return resolved.program


def emit_swift_src(src, filename="<test>.newr", stem="Main"):
    """Emit a checked program to Swift; returns the EmitResult."""
    program = full_program(src, filename)
    return emit_swift(program, main_path=filename,
                      sources={filename: src}, output_stem=stem)


def emit_swift_main_text(src, filename="<test>.newr", stem="Main"):
    """The emitted text of the main output file."""
    result = emit_swift_src(src, filename, stem)
    return result.files[result.main_file]


def run_swift_src(src, filename="<test>.newr", stem="Main",
                  argv=None, env=None, files=None):
    """Emit to a temp dir, copy newr_rt.swift if needed, compile
    with swiftc and run the binary.

    Returns (stdout, stderr, returncode). `files` maps extra
    .newr filenames to sources (for file imports).
    """
    result = emit_swift_src(src, filename, stem)
    with tempfile.TemporaryDirectory() as d:
        for name, text in result.files.items():
            (Path(d) / name).write_text(text, encoding="utf-8")
        if result.uses_rt:
            (Path(d) / "newr_rt.swift").write_text(
                RT_SWIFT_SRC.read_text(encoding="utf-8"),
                encoding="utf-8")
        swift_files = [str(p) for p in Path(d).glob("*.swift")]
        proc = subprocess.run(
            [SWIFTC, "-parse-as-library", *swift_files, "-o",
             str(Path(d) / "app")],
            capture_output=True, text=True, cwd=d, env=env)
        if proc.returncode != 0:
            return "", proc.stdout + proc.stderr, proc.returncode
        proc = subprocess.run(
            [str(Path(d) / "app"), *(argv or [])],
            capture_output=True, text=True, cwd=d, env=env)
        return proc.stdout, proc.stderr, proc.returncode


def run_swift_ok(src, filename="<test>.newr", stem="Main",
                 argv=None, env=None):
    stdout, stderr, code = run_swift_src(src, filename, stem, argv, env)
    assert code == 0, f"exit {code}\nstdout: {stdout}\nstderr: {stderr}"
    return stdout


@unittest.skipUnless(HAS_SWIFT_EMITTER,
                     "compiler/emitter_swift.py is missing")
class TestHelloAndHeader(unittest.TestCase):
    def test_hello_emits_main_struct(self):
        text = emit_swift_main_text('print "Hello, world!"\n',
                                    "examples/hello.newr", "Hello")
        self.assertIn("@main\nstruct Hello {", text)
        self.assertIn('print("Hello, world!")', text)
        self.assertIn("static func main() {", text)

    def test_header_names_the_source_file(self):
        text = emit_swift_main_text('print "x"\n',
                                    "examples/hello.newr", "Hello")
        self.assertTrue(
            text.startswith(
                "// Generated by newr from examples/hello.newr"),
            text[:120])

    def test_no_rt_when_unused(self):
        result = emit_swift_src('print "Hello, world!"\n',
                                "examples/hello.newr", "Hello")
        self.assertFalse(result.uses_rt)

    def test_main_file_is_stem_named(self):
        result = emit_swift_src('print "x"\n', "main.newr", "Main")
        self.assertEqual(result.main_file, "Main.swift")
        result = emit_swift_src('print "x"\n', "main.newr", None)
        self.assertEqual(result.main_file, "main.swift")

    def test_no_o_keeps_source_stem(self):
        # The -o stem is None here: the file keeps the source
        # stem ("main"), it must NOT become "Main.swift" (the
        # @main struct name is "Main" - the file stem is not).
        result = emit_swift_src('print "x"\n', "main.newr", None)
        self.assertIn("main.swift", result.files)
        self.assertNotIn("Main.swift", result.files)
        self.assertIn("@main\nstruct Main {",
                      result.files["main.swift"])


@unittest.skipUnless(HAS_SWIFT_EMITTER,
                     "compiler/emitter_swift.py is missing")
class TestTypesAndArithmetic(unittest.TestCase):
    def test_int_is_int64_and_arithmetic_is_checked(self):
        text = emit_swift_main_text(
            "let a = 2 + 3\nprint a\n", "<test>.newr", "Main")
        self.assertIn("var a: Int64! = nil", text)
        self.assertIn("try NewrRt.add(2, 3)", text)
        self.assertNotIn("2 + 3", text)

    def test_nullable_global_is_single_optional(self):
        text = emit_swift_main_text(
            "struct Outer:\n  x: int\n\n"
            "let o: Outer? = none\nprint o\n",
            "<test>.newr", "Main")
        self.assertIn("var o: Outer? = nil", text)
        self.assertNotIn("Outer?!", text)

    def test_coalesce_is_throwing(self):
        text = emit_swift_main_text(
            'let s: str? = none\nprint s ?? "dflt"\n',
            "<test>.newr", "Main")
        self.assertIn('try NewrRt.coalesce(s, { "dflt" })', text)

    def test_struct_fields_are_per_line_lets(self):
        text = emit_swift_main_text(
            "struct Point:\n  x: int\n  y: int\n",
            "<test>.newr", "Main")
        self.assertIn("struct Point: Equatable, Hashable, "
                      "CustomStringConvertible {", text)
        self.assertIn("  let x: Int64\n  let y: Int64", text)
        # Never `let x: Int64, let y: Int64` on one line: that is
        # not valid Swift.
        self.assertNotIn("let x: Int64, let y: Int64", text)
        # Hashable via a manual hash(into:) (a field may be a
        # Result, dict or fn, which Swift cannot hash itself).
        self.assertIn("func hash(into hasher: inout Hasher) {", text)
        self.assertIn("hasher.combine(NewrRt.structHash(x, y))", text)

    def test_enum_with_associated_values(self):
        text = emit_swift_main_text(
            "enum Shape:\n  Circle(radius: float)\n  Square(side: float)\n",
            "<test>.newr", "Main")
        self.assertIn("enum Shape: Equatable, Hashable, "
                      "CustomStringConvertible {", text)
        self.assertIn("case Circle(radius: Double)", text)
        self.assertIn("case Square(side: Double)", text)
        self.assertIn("static func == (lhs: Shape, rhs: Shape)",
                      text)
        # A fielded enum gets a manual hash(into:) (an associated
        # value may be a Result, dict or fn, which Swift cannot
        # hash itself); a plain enum synthesizes it.
        self.assertIn("func hash(into hasher: inout Hasher) {", text)
        self.assertIn('hasher.combine("Circle")', text)
        self.assertIn("hasher.combine(NewrRt.hashOf(h0))", text)

    def test_user_fn_params_take_no_label(self):
        # Newr calls are positional (`add(2, 2)`), so a user fn
        # must declare its parameters with `_`: without it Swift
        # requires `add(a: 2, b: 2)` at every call site (the
        # conformance program test_syntax.newr failed exactly
        # here). The run assertion proves the call compiles too.
        text = emit_swift_main_text(
            "fn add(a: int, b: int) -> int:\n  return a + b\n",
            "<test>.newr", "Main")
        self.assertIn("func add(_ a: Int64, _ b: Int64) throws -> Int64 {",
                      text)

    def test_lambda_capture_snapshots_by_value(self):
        text = emit_swift_main_text(
            "let a = 1\nlet f = fn() -> int: a\n",
            "<test>.newr", "Main")
        self.assertIn("let _newr_t0: Int64 = a", text)
        self.assertNotIn("= a;", text)

    def test_match_lowers_to_if_chain(self):
        text = emit_swift_main_text(
            'let x = 2\nlet word = ""\nmatch x:\n'
            '  1:\n    word = "one"\n'
            '  2:\n    word = "two"\n'
            '  _:\n    word = "other"\n',
            "<test>.newr", "Main")
        self.assertIn("if (_newr_m0 == 1) {", text)
        self.assertIn("} else if (_newr_m0 == 2) {", text)

    def test_try_finally_lowers_to_defer(self):
        text = emit_swift_main_text(
            'try:\n  print "a"\ncatch e:\n  print "caught"\n'
            'finally:\n  print "b"\n',
            "<test>.newr", "Main")
        self.assertIn("defer {", text)
        self.assertIn('print("b")', text)


@unittest.skipUnless(HAS_SWIFT_EMITTER,
                     "compiler/emitter_swift.py is missing")
class TestBotRefusal(unittest.TestCase):
    def test_bot_program_fails_cleanly(self):
        src = ('bot "t":\n  description: "test bot"\n\n'
               'command ping:\n  description: "Answer with pong"\n'
               '  reply: "Pong!"\n')
        with self.assertRaises(EmitterError) as ctx:
            emit_swift_src(src, "hello_bot.newr", "Hello_bot")
        self.assertIn("Swift bot emitter", str(ctx.exception))


@unittest.skipUnless(SWIFTC and RT_SWIFT_SRC.exists(),
                     "no swiftc or Swift runtime available")
@unittest.skipUnless(HAS_SWIFT_EMITTER,
                     "compiler/emitter_swift.py is missing")
class TestRuns(unittest.TestCase):
    """Run assertions for the M9a emitter fixes: the call sites
    that need `try` (range, random, time.format, set.remove, the
    len/abs/round fn-value closures), the `inout` sites (set.remove,
    random.shuffle), struct/enum Hashable (sets of structs/enums),
    the json shape factory returning `Any?`, and the dict decode
    builder. Each run compiles the emitted program with swiftc."""

    def test_user_fn_call_runs(self):
        src = ("fn add(a: int, b: int) -> int:\n  return a + b\n"
               "print add(2, 2)\n")
        out = run_swift_ok(src)
        self.assertEqual(out, "4\n")

    def test_throwing_call_as_binop_operand_runs(self):
        # Swift forbids `try` to the right of a non-assignment
        # operator (`a != try b()`), so a throwing call on the
        # right of `!=` is parenthesised: `(try b())`.
        src = ("if -7 / 2 != -3:\n  print \"neq\"\n"
               "else:\n  print \"eq\"\n")
        out = run_swift_ok(src)
        self.assertEqual(out, "eq\n")

    def test_and_with_throwing_operand_runs(self):
        # `&&`/`||` are rethrows operators: the whole expression
        # must be marked with `try`, and a `try` after `&&`
        # is not allowed - so the `try` goes at the front.
        # Short-circuiting still applies (the division never
        # runs on the `false and ...` branch).
        src = ("let x = false and 1 / 0 == 0\nprint x\n"
               "let y = true or 1 / 0 == 0\nprint y\n")
        out = run_swift_ok(src)
        self.assertEqual(out, "false\ntrue\n")

    def test_for_over_int_list_literal_runs(self):
        # A list literal has no contextual type in a for header,
        # so `[1, 2, 3, 4]` would infer `[Int]` while newr says
        # `Int64`; the `as [Int64]` cast pins the element type.
        src = ("let total = 0\nfor x in [1, 2, 3, 4]:\n"
               "  total = total + x\nprint total\n")
        out = run_swift_ok(src)
        self.assertEqual(out, "10\n")

    def test_math_e_comparison_runs(self):
        # A bare `2.718281828459045` in a comparison against
        # another literal is ambiguous (Foundation's NSNumber /
        # Decimal `<` compete with Double's); `math.e` is emitted
        # as `(2.718281828459045 as Double)`.
        src = ("if math.e < 2.71:\n  print \"low\"\n"
               "else:\n  print \"high\"\n")
        out = run_swift_ok(src)
        self.assertEqual(out, "high\n")

    def test_math_ceil_negative_runs(self):
        # `-2.1.rounded(.up)` parses as `-(2.1.rounded(.up))`
        # (-3.0), not `(-2.1).rounded(.up)` (-2.0): the argument
        # is parenthesised.
        src = ("print math.ceil(-2.1)\nprint math.ceil(-0.5)\n"
               "print math.floor(-2.1)\n")
        out = run_swift_ok(src)
        self.assertEqual(out, "-2\n0\n-3\n")

    def test_self_assignment_runs(self):
        # Swift 6 rejects `x = x` as an error, so a
        # self-assignment emits nothing (it is a no-op).
        src = ("let passed = true\nif 5 == 5:\n  passed = passed\n"
               "else:\n  passed = false\nprint passed\n")
        out = run_swift_ok(src)
        self.assertEqual(out, "true\n")

    def test_try_expr_runs(self):
        # `try <expr>` wraps in a Result without a double `try`
        # (`try try ...` warns).
        src = ("let r = try 6 / 2\nprint r.unwrap()\n")
        out = run_swift_ok(src)
        self.assertEqual(out, "3\n")

    def test_nullable_propagate_runs(self):
        # `?` on a nullable: the hoisted temp is Optional, and
        # Swift does not narrow a `let` optional after an
        # `if == nil { return }` check, so the use site
        # force-unwraps.
        src = ("fn first(xs: list[int]) -> int?:\n"
               "  if xs.len() == 0:\n    return none\n"
               "  return xs[0]\n"
               "fn second(xs: list[int]) -> int?:\n"
               "  let f = first(xs)?\n"
               "  return f + 1\n"
               "print second([10, 20]) ?? -1\n")
        out = run_swift_ok(src)
        self.assertEqual(out, "11\n")

    def test_result_propagate_runs(self):
        # `?` on a Result: the unwrapped value lives in `._value`
        # (there is no `.okValue` field on either runtime).
        src = ("fn div(a: int, b: int) -> Result[int, error]:\n"
               "  return try a / b\n"
               "fn half(a: int) -> Result[int, error]:\n"
               "  let h = div(a, 2)?\n"
               "  return ok(h)\n"
               "print half(10).unwrap()\n")
        out = run_swift_ok(src)
        self.assertEqual(out, "5\n")

    def test_match_bare_variant_runs(self):
        # A bare enum variant in a match condition takes no
        # parens: `case .Dot:` (`case .Dot():` does not compile).
        src = ("enum Shape:\n  Dot\n  Square(side: float)\n"
               "fn area(s: Shape) -> float:\n"
               "  match s:\n"
               "    Shape.Square(side: x):\n"
               "      return x * x\n"
               "    Shape.Dot:\n"
               "      return 0.0\n"
               "print area(Shape.Dot)\n")
        out = run_swift_ok(src)
        self.assertEqual(out, "0.0\n")

    def test_range_runs(self):
        out = run_swift_ok("for i in range(3):\n  print i\n")
        self.assertEqual(out, "0\n1\n2\n")

    def test_random_int_and_choice_run(self):
        out = run_swift_ok("let r = random.int(5, 5)\nprint r\n"
                           "let c = random.choice([7])\nprint c\n")
        self.assertEqual(out, "5\n7\n")

    def test_random_shuffle_mutates_in_place(self):
        out = run_swift_ok("let xs = [1, 2, 3]\n"
                           "random.shuffle(xs)\n"
                           "print xs.len()\n"
                           "print xs.contains(1) and xs.contains(2) "
                           "and xs.contains(3)\n")
        self.assertEqual(out, "3\ntrue\n")

    def test_set_remove_mutates_in_place(self):
        out = run_swift_ok("let s = set([1, 2, 3])\n"
                           "s.remove(2)\n"
                           "print len(s)\n"
                           "print s.contains(2)\n")
        self.assertEqual(out, "2\nfalse\n")

    def test_time_format_runs(self):
        out = run_swift_ok('print time.format(0, "%Y-%m-%d")\n')
        self.assertEqual(out, "1970-01-01\n")

    def test_struct_in_set_dedups(self):
        src = ("struct Point:\n  x: int\n  y: int\n"
               "let s = set([Point(x: 1, y: 2), Point(x: 1, y: 2)])\n"
               "print len(s)\n")
        out = run_swift_ok(src)
        self.assertEqual(out, "1\n")

    def test_enum_in_set_dedups(self):
        src = ("enum Color:\n  Red\n  Green\n"
               "let s = set([Color.Red, Color.Red, Color.Green])\n"
               "print len(s)\n")
        out = run_swift_ok(src)
        self.assertEqual(out, "2\n")

    def test_builtin_values_run(self):
        # `len`, `abs`, `round` and `range` as first-class values:
        # their closures call the throwing runtime helpers, so the
        # emitted closure bodies need `try`. A bare builtin as a
        # value has no known parameter type, so the closure takes
        # Any? (the type a `let` declares for it) and casts inside.
        src = ("let f = len\nprint f(\"hello\")\n"
               "let g = abs\nprint g(-5)\n"
               "let h = round\nprint h(2.5)\n"
               "let r = range\nprint r(3)\n")
        out = run_swift_ok(src)
        self.assertEqual(out, "5\n5\n3\n[0, 1, 2]\n")

    def test_json_decode_dict_runs(self):
        # `{` and `}` are literal braces in a newr string, so they
        # are doubled (`{{` / `}}`); `\"` is an escaped quote.
        src = ('let d: dict[str, int] = '
               'json.decode("{{\\"a\\": 1, \\"b\\": 2}}")\n'
               'print d["a"]\nprint len(d)\n')
        out = run_swift_ok(src)
        self.assertEqual(out, "1\n2\n")

    def test_json_decode_struct_runs(self):
        # `t` is a builtin name in newr (the `t()` translator), so
        # the decoded value is named `todo` here.
        src = ("struct Todo:\n  id: int\n  title: str\n  done: bool\n"
               "let todo: Todo = json.decode(\"{{\\\"id\\\": 3, "
               "\\\"title\\\": \\\"baca\\\", \\\"done\\\": false}}\")\n"
               "print todo.title\n")
        out = run_swift_ok(src)
        self.assertEqual(out, "baca\n")

    def test_json_decode_list_of_structs_runs(self):
        src = ("struct Todo:\n  id: int\n  title: str\n  done: bool\n"
               "let ts: list[Todo] = json.decode(\n"
               "  \"[{{\\\"id\\\": 1, \\\"title\\\": \\\"a\\\", "
               "\\\"done\\\": false}}]\")\n"
               "print ts[0].title\n")
        out = run_swift_ok(src)
        self.assertEqual(out, "a\n")

    def test_ui_render_runs(self):
        src = ('let w = ui.column([ui.text("a & b"), '
               'ui.row([ui.text("x")])])\n'
               "print ui.render(w)\n")
        out = run_swift_ok(src)
        self.assertEqual(
            out,
            "<div data-layout=\"column\"><p>a &amp; b</p>"
            "<div data-layout=\"row\"><p>x</p></div></div>\n")

    def test_ui_button_and_input_handlers_run(self):
        # A button/input handler is a `fn() -> none` lambda, which
        # the emitter types `() throws -> Void?`; the runtime
        # Widget stores handlers as `() throws -> Void?` (the
        # Kotlin twin's `(() -> Unit?)?`). Before that fix the
        # runtime took `() throws -> Void` and the emitted program
        # did not compile (examples/hello_ui.newr).
        src = ('let w = ui.column([ui.button("Tap me", '
               'fn() -> none: print("tapped")), '
               'ui.input("Type here", "", '
               'fn(s: str) -> none: print(s))])\n'
               "print ui.render(w)\n")
        out = run_swift_ok(src)
        self.assertEqual(
            out,
            "<div data-layout=\"column\">"
            "<button data-action=\"0\">Tap me</button>"
            "<input placeholder=\"Type here\" value=\"\" "
            "data-input=\"0\"></div>\n")


if __name__ == "__main__":
    unittest.main()
