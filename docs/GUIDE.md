# newr usage guide

newr is a general-purpose programming language. You write one readable
source file, and the compiler produces readable code in seven target
languages. This guide shows how to install it, write it, build it, and
run it. It matches newr 0.2.0.

Contents:

1. [Install and requirements](#1-install-and-requirements)
2. [Quickstart](#2-quickstart)
3. [The language in brief](#3-the-language-in-brief)
4. [Compiling to each target](#4-compiling-to-each-target)
5. [A complete small project](#5-a-complete-small-project)
6. [Common errors and how to fix them](#6-common-errors-and-how-to-fix-them)
7. [Where to go next](#7-where-to-go-next)

## 1. Install and requirements

Requirements: Python 3.10 or newer, and nothing else. The compiler is
pure standard library Python.

### From a checkout

This is the way to use v0.2.0 today:

```sh
git clone https://github.com/drewdestar/newr.git
cd newr
./newr version
```

```
newr 0.2.0
```

Check that the checkout works:

```sh
./newr check examples/hello.newr
```

```
examples/hello.newr: ok
```

### From PyPI

The README documents `pip install newr-lang` (or `pipx install
newr-lang` for an isolated install). That package is not published yet:
checked 1 Dec 2026, pip reports no matching distribution. Use a
checkout until it is published.

### As a single file

From a checkout, build a zipapp and run that instead:

```sh
python3 -m zipapp . -o newr.pyz
python3 newr.pyz check examples/hello.newr
python3 newr.pyz version
```

## 2. Quickstart

Scaffold a project, build it, run it:

```sh
newr init hello-py
cd hello-py
newr build main.newr
python3 main.py
```

```
created hello-py/main.newr
created hello-py/newr.json
created hello-py/locales/.gitkeep
created hello-py/.env.example
created hello-py/.gitignore
next: newr build hello-py/main.newr
main.newr: ok, wrote main.py
Hello, world!
```

`newr init` creates `main.newr`, `newr.json`, `locales/`,
`.env.example`, and `.gitignore`. It refuses when `newr.json` or
`main.newr` already exists, so it never overwrites existing work. The
scaffolded `main.newr` is one line:

```newr
print "Hello, world!"
```

The scaffolded `newr.json` is the project manifest:

```json
{
  "name": "hello-py",
  "version": "0.2.0",
  "target": "py",
  "default_locale": "en"
}
```

The manifest target is the default build target. `newr init --target
js` scaffolds a project whose default target is JavaScript instead,
so `newr build main.newr` in that project writes `main.js`, which runs
with `node main.js`.

## 3. The language in brief

### 3.1 Files, indentation, comments

A newr program lives in a `.newr` file. The file is UTF-8 text. A
block opens with a line ending in `:` and its body is indented 2
spaces per level. Tabs are banned. An odd indent, or a dedent to a
level that is not on the indent stack, is an error. One statement per
line, no semicolons. `#` starts a comment to the end of the line.
There is no block comment in v1.

A `///` line at the start of a logical line is a doc comment. It
documents the declaration directly below it:

```newr
/// Doubles a number.
fn double(x: int) -> int:
  return x * 2
```

Doc comments change no checking and no emitted code. `newr docs`
renders them into Markdown. See [docs/guide.md](guide.md).

Strings use double quotes only. Interpolation puts any expression
inside `{...}`:

```newr
let name = "World"
print "Hello, {name}!"
```

`{{` and `}}` escape to literal braces. A string may not span lines,
use `\n` instead.

Top-level statements execute in file order. There is no special
`main()` function: top-level executable statements are the main
program.

### 3.2 Variables and types

`let` declares a mutable binding. `const` declares an immutable one.
The type is inferred from the initializer, or written explicitly:

```newr
let name: str = "newr"
let year: int = 2026
let pi_approx: float = 3.14
let ready: bool = true
const limit: int = 100
```

The types are `int` (64-bit signed), `float` (IEEE-754 binary64),
`str`, `bool`, `list[T]`, `dict[str, T]`, `set[T]`, `T?` (a value of
type `T`, or `none`), `Result[T, E]`, function types `fn(T1, ...) ->
R`, `error`, user structs, and user enums. There is no `any`.

There is no implicit numeric coercion. `1 + 2.5` is a type error.
Convert explicitly:

```newr
let total: float = float(1) + 2.5
```

`/` on two `int` values truncates toward zero. Division by zero is a
runtime error. `int` does not convert to `float` implicitly anywhere,
including in a `let` annotation: `let x: float = 5` is an error, write
`float(5)` or `5.0`.

### 3.3 Functions

```newr
fn price_of(item: str) -> int:
  if item == "brick":
    return 118
  return 0
```

The return type may be omitted, and then the function returns `none`.
Every path through a function with a non-`none` return type must end
in a `return` of that type. Functions are first-class values. A
lambda is `fn(params) -> type:` plus an indented block, or a single
expression body:

```newr
let triple: fn(int) -> int = fn(x: int) -> int: x * 3
print "Triple of 4: {triple(4)}"
```

Closures capture by value, a snapshot at creation.

### 3.4 Control flow

`if`, `elif`, `else`, `for`, `while`, `break`, `continue`, `pass`:

```newr
let nums: list[int] = [1, 2, 3, 4, 5]
let total: int = 0
let i: int = 0
while i < len(nums):
  total += nums[i]
  i += 1

for x in nums:
  print x
```

`for` iterates a `list[T]`, a `set[T]`, the keys of a `dict[str, T]`,
or `range(...)`. Conditions must be `bool`.

`match` is a statement. Arms are `pattern [if guard]:` plus a body.
A `match` on an enum is exhaustiveness checked: every variant must be
covered, or a `_` arm must be present.

```newr
enum Shape:
  Circle(radius: float)
  Rect(width: float, height: float)

let shape: Shape = Shape.Circle(radius: 2.0)

match shape:
  Shape.Circle(radius: r):
    print "A circle of radius {r}"
  Shape.Rect(width: w, height: h):
    print "A rectangle {w} by {h}"
```

The ternary is C-style, `cond ? a : b`:

```newr
let total: int = 42
let label: str = total > 10 ? "big" : "small"
```

The pipeline `|>` passes the left value as the first argument:
`a |> f(b)` is `f(a, b)`. Note that `newr fmt` rewrites a pipeline
into the plain call form, so `nums |> double_all` becomes
`double_all(nums)` after formatting. Both forms check and build.

`?.` short-circuits on `none` only. `??` supplies a default for a
nullable value:

```newr
struct User:
  name: str

let nick: str? = none
let fallback: str = nick ?? "no nickname"
let u: User? = none
let n: str = u?.name ?? "no user"
print fallback
print n
```

### 3.5 Collections

```newr
let nums: list[int] = [1, 2, 3, 4, 5]
let scores: dict[str, int] = {"ana": 10, "bo": 20}
let seen: set[int] = set([1, 2, 2, 3])
```

All elements of a list literal must have one type. An empty
collection with no expected type is an error, annotate it:
`let out: list[int] = []`. Indexing is `list[int]` and `dict[str]`.
String indexing is an error, use `.chars()`. `x in list`, `x in dict`
(a key), `x in set`, and `x in str` (a substring) all return `bool`.

Useful methods:

| Type | Methods |
| --- | --- |
| `str` | `upper()`, `lower()`, `strip()`, `split(sep)`, `join(list)`, `contains(s)`, `starts_with(s)`, `ends_with(s)`, `chars()` |
| `list[T]` | `append(x)`, `contains(x)`, `len()`, `get(i, default)` |
| `dict[str, T]` | `keys()`, `get(k, default)`, `contains(k)` |
| `set[T]` | `add(x)`, `remove(x)`, `contains(x)` |
| `T?` | `is_some()`, `is_none()`, `unwrap()` |
| `Result[T, E]` | `is_ok()`, `is_err()`, `unwrap()`, `unwrap_or(default)` |

Core builtins, available without an import: `print`, `input`, `len`,
`str`, `int`, `float`, `bool`, `min`, `max`, `abs`, `round`, `range`,
`ok`, `err`, `log`. Core modules, available by name with no import
line: `math`, `time`, `random`, `file`, `env`. Domain modules: `db`
(SQLite), `http` (server plus fetch), `json`, `ui`. The full list is
in [docs/api.md](api.md), generated from the compiler by `newr docs`.

### 3.6 Structs and enums

```newr
struct Point:
  x: int
  y: int

let p: Point = Point(x: 3, y: 4)
print "Point: ({p.x}, {p.y})"
```

Construction uses named arguments, all fields required. Structs are
value types. Assigning to a field is an error, construct a new value
instead. There are no methods on structs in v1.

```newr
enum Shape:
  Circle(radius: float)
  Rect(width: float, height: float)

let shape: Shape = Shape.Circle(radius: 2.0)
```

Enum variants are bare, like `Color.Red`, or carry named associated
values, like `Shape.Circle(radius: 1.5)`.

### 3.7 Errors

`try`, `catch`, `finally`, and `throw` are the primary error model.
At least one of `catch` or `finally` is required. `throw` takes a
`str` or an `error`. An `error` value has `.message` and `.code`.

```newr
try:
  let content: str = file.read("notes.txt")
  print "Read {len(content)} chars"
catch err:
  print "Could not read file: {err.message}"
```

Builtins that fail throw: `file.read` of a missing file, `file.write`
to an unwritable path, out-of-range indexing, `unwrap()` on `none`,
division by zero.

The value form is `Result[T, error]`. `try <expr>` Ok-wraps the value
and catches a thrown error into `err(e)`:

```newr
let r: Result[str, error] = try file.read("notes.txt")
print "Read ok: {r.is_ok()}"
print "Text: {r.unwrap_or("missing")}"
```

`?` propagates at the statement level only. `expr?` where `expr` is
`Result[T, E]` or `T?` returns early from the enclosing function on
`Err` or `none`, and unwraps to `T` otherwise. A nested `?`, for
example `f(g()?)`, is an error.

### 3.8 Contracts

`requires` and `ensures` are the first statements of a function body.
`result` is bound in `ensures`. Violations throw. Contracts are always
evaluated in v1.

```newr
fn withdraw(balance: int, amount: int) -> int:
  requires amount > 0
  requires amount <= balance
  ensures result >= 0
  return balance - amount
```

### 3.9 Modules and imports

`import "path.newr"` loads a file module, resolved relative to the
importing file, and binds it under its file stem. Names are accessed
qualified. Declarations are private by default. `pub` exports them.

`greetings.newr`:

```newr
pub fn hello(name: str) -> str:
  return "Hello, {name}!"
```

`main.newr`:

```
import "greetings.newr"

print greetings.hello("world")
```

```
Hello, world!
```

`import "path.newr" as <name>` sets an explicit alias. `import
<name>` loads a named module: a stdlib module such as `math`, or a
domain module such as `discord`. Named modules work with no import
line too, `math.sqrt(2)` needs no import. There are no import cycles
and no wildcards. Bot, command, event, and task declarations must live
in the main file, the file passed to `newr build`.

### 3.10 Putting it together

This file uses the pieces above in one program. Create
`tour-input.txt` next to it with the content `hello newr`, then build
and run it.

`tour.newr`:

```newr
/// tour.newr, a tour of the newr language in one file.
/// Build it with: newr build tour.newr
/// Then run it with: python3 tour.py

struct Point:
  x: int
  y: int

enum Shape:
  Circle(radius: float)
  Rect(width: float, height: float)

fn area(s: Shape) -> float:
  match s:
    Shape.Circle(radius: r):
      return math.pi * r * r
    Shape.Rect(width: w, height: h):
      return w * h

fn double_all(xs: list[int]) -> list[int]:
  let out: list[int] = []
  for x in xs:
    out.append(x * 2)
  return out

fn greet(who: str) -> str:
  return "Hello, {who}!"

fn withdraw(balance: int, amount: int) -> int:
  requires amount > 0
  requires amount <= balance
  ensures result >= 0
  return balance - amount

let name: str = "newr"
let year: int = 2026
let pi_approx: float = 3.14
let ready: bool = true
print greet(name)
print "Year {year}, pi about {pi_approx}, ready {ready}"

const limit: int = 100
print "Limit: {limit}"

let nums: list[int] = [1, 2, 3, 4, 5]
let doubled: list[int] = double_all(nums)
print "Doubled count: {len(doubled)}, first: {doubled[0]}, last: {doubled[4]}"

let total: int = 0
let i: int = 0
while i < len(nums):
  total += nums[i]
  i += 1
print "Total: {total}"

let label: str = total > 10 ? "big" : "small"
print "Total is {label}"

let scores: dict[str, int] = {"ana": 10, "bo": 20}
let ana_score: int = scores["ana"]
print "Ana: {ana_score}"
print "Has bo: {scores.contains("bo")}"

let seen: set[int] = set([1, 2, 2, 3])
print "Seen has 2: {seen.contains(2)}"

let nick: str? = none
print "Nick set: {nick.is_some()}"
let fallback: str = nick ?? "no nickname"
print "Nick: {fallback}"

let p: Point = Point(x: 3, y: 4)
print "Point: ({p.x}, {p.y})"
let shape: Shape = Shape.Circle(radius: 2.0)
print "Area: {area(shape)}"

let shout: str = "hello".upper()
print shout
let parts: list[str] = "a,b,c".split(",")
print "Parts: {len(parts)}"

let triple: fn(int) -> int = fn(x: int) -> int: x * 3
print "Triple of 4: {triple(4)}"

print "Withdraw: {withdraw(50, 20)}"

try:
  let content: str = file.read("tour-input.txt")
  print "Read {len(content)} chars"
catch err:
  print "Could not read file: {err.message}"
```

Run it:

```sh
newr check tour.newr
newr build tour.newr
python3 tour.py
```

Output, identical from the Python and JavaScript builds:

```
Hello, newr!
Year 2026, pi about 3.14, ready true
Limit: 100
Doubled count: 5, first: 2, last: 10
Total: 15
Total is big
Ana: 10
Has bo: true
Seen has 2: true
Nick set: false
Nick: no nickname
Point: (3, 4)
Area: 12.566370614359172
HELLO
Parts: 3
Triple of 4: 12
Withdraw: 30
Read 11 chars
```

## 4. Compiling to each target

```sh
newr build <file.newr>                              # default target: py
newr build --target js <file.newr>                  # pick a target
newr build --target py -o <out.py> <file.newr>      # write to a file of your choice
newr build --check <file.newr>                      # same checks as newr check, writes nothing
newr check <file.newr>                              # parse, resolve, check; writes nothing
```

Without `--target`, the target comes from `newr.json`, searched
upward from the program's directory. Without a manifest, the default
is `py`. Without `-o`, the output is written next to the input file.
A build that needs a runtime helper copies it next to the output:
`newr_rt.py`, `newr_rt.js`, `NewrRt.java`, `newr_rt.cs`,
`newr_rt.rs`, `newr_rt.kt`, `newr_rt.dart`. Generated files carry a
header comment saying they are generated and must be rebuilt from the
`.newr` file. Never edit them by hand.

| Target | Emitted files | Run it with | Toolchain needed | Verified here |
| --- | --- | --- | --- | --- |
| Python (`py`) | `<stem>.py` | `python3 <stem>.py` | Python 3.10 or newer | Emitted and run |
| JavaScript (`js`) | `<stem>.js` | `node <stem>.js` | Node 24 LTS | Emitted and run |
| Java (`java`) | `<stem>.java` | `javac *.java && java <Stem>` | JDK | Emitted only |
| C# (`cs`) | `<stem>.cs`, `<stem>.csproj` | `dotnet run --project <stem>.csproj` | .NET 8 SDK | Emitted only |
| Rust (`rs`) | `<stem>.rs` | `rustc -O <stem>.rs` | Rust toolchain | Emitted only |
| Kotlin (`kt`) | `<stem>.kt` | `kotlinc *.kt -include-runtime -d <stem>.jar && java -jar <stem>.jar` | Kotlin plus JDK | Emitted only |
| Dart (`dart`) | `<stem>.dart` | `dart <stem>.dart` | Dart SDK | Emitted only |

"Emitted only" means the compiler was run on a Linux machine that
had no JDK, .NET SDK, Rust toolchain, Kotlin compiler, or Dart SDK
installed, so the run step could not be tried there. The emit step was
verified for every target. Bot programs get extra files: a deploy
program (`<stem>_deploy.js`, `<stem>_deploy.java`, and so on) and, for
Rust, a `Cargo.toml`, so a bot builds with `cargo run`. A plain Rust
program has no `Cargo.toml` and builds with bare `rustc`.

An eighth target, Swift, is in development and is not part of v0.2.0.

### The project manifest

`newr.json` is the app declaration. `name` and `version` are
required. The optional keys are `target`, `default_locale`, `db_path`,
`http_allowlist`, `description`, `icon`, and `id`. Secrets never go
in it. A Discord token stays in `.env`.

### Packaging an app

`newr build --target py --app main.newr` emits, then packages the
program into `dist/<name>-py/<name>.pyz` next to a
`BUILD-RECEIPT.json` that records the name, version, target, file
hashes, and toolchain. The `.pyz` runs with plain Python:

```sh
newr build --target py --app main.newr
python3 dist/stats-demo-py/stats-demo.pyz
```

`--app` needs an explicit `--target` or a manifest target, and cannot
be combined with `--check` or `--fast`. In v0.2.0 only the Python
packager is implemented. Other targets fail with a build error saying
so.

### The rest of the toolchain

```sh
newr test <file.newr>          # run fn test_*() functions and test blocks
newr fmt <file.newr>           # rewrite in canonical form
newr fmt --check <file.newr>   # report files that need formatting, for CI
newr fix <file.newr>           # apply safe fixes for errors that have one
newr docs                      # generate docs/api.md and docs/examples.md
newr explain <code>            # explain a diagnostic code, for example E2001
newr help <command>            # help for one command
newr version                   # print the version
```

`newr test` runs through one target's emitter in a temporary
directory. A test is a `fn test_*()` function or a `test "name":`
block:

```newr
fn add(a: int, b: int) -> int:
  return a + b

fn test_add():
  if add(2, 3) != 5:
    throw "add(2, 3) should be 5"

test "add handles zero":
  if add(0, 0) != 0:
    throw "add(0, 0) should be 0"
```

```
test_demo.newr:test_add ... ok
test_demo.newr:add handles zero ... ok
test_demo.newr: 2 passed, 0 failed, 0 not run (2 tests)
```

Exit codes: 0 success, 1 usage error, 2 environment error, 4 build
or check error. Warnings never fail a build.

## 5. A complete small project

`stats` is a file statistics CLI. It reads a file and reports lines,
words, and characters. It uses `env.args`, an enum, `match`, file
I/O, and `try`/`catch`, so it touches most of section 3 in one
program.

`stats.newr`:

```newr
/// stats.newr, a small complete project: a file statistics CLI.
/// Usage: stats <file> [lines|words|chars|all]
/// Any mode word other than lines, words, or chars means all.
/// Build it with: newr build stats.newr
/// Then run it with: python3 stats.py sample.txt all

enum Mode:
  Lines
  Words
  Chars
  All

fn mode_of(word: str) -> Mode:
  if word == "lines":
    return Mode.Lines
  if word == "words":
    return Mode.Words
  if word == "chars":
    return Mode.Chars
  return Mode.All

fn count_lines(text: str) -> int:
  if len(text) == 0:
    return 0
  let parts: list[str] = text.split("\n")
  let n: int = len(parts)
  if parts[n - 1] == "":
    return n - 1
  return n

fn count_words(text: str) -> int:
  let total: int = 0
  let lines: list[str] = text.split("\n")
  for line in lines:
    let parts: list[str] = line.split(" ")
    for part in parts:
      if len(part) > 0:
        total += 1
  return total

fn run(args: list[str]):
  if len(args) < 2:
    print "Usage: stats <file> [lines|words|chars|all]"
    return
  let path: str = args[1]
  let mode_word: str = len(args) > 2 ? args[2] : "all"
  let mode: Mode = mode_of(mode_word)
  try:
    let content: str = file.read(path)
    match mode:
      Mode.Lines:
        print "Lines: {count_lines(content)}"
      Mode.Words:
        print "Words: {count_words(content)}"
      Mode.Chars:
        print "Chars: {len(content)}"
      Mode.All:
        print "Lines: {count_lines(content)}"
        print "Words: {count_words(content)}"
        print "Chars: {len(content)}"
  catch err:
    print "Could not read {path}: {err.message}"

run(env.args)
```

`sample.txt` (no trailing newline):

```
alpha beta gamma
delta epsilon

zeta
```

Build and run it:

```sh
newr check stats.newr
newr build --target py stats.newr
python3 stats.py sample.txt all
python3 stats.py sample.txt lines
python3 stats.py sample.txt words
python3 stats.py sample.txt chars
python3 stats.py nope.txt all
```

```
Lines: 4
Words: 6
Chars: 36
Lines: 4
Words: 6
Chars: 36
Could not read nope.txt: [Errno 2] No such file or directory: 'nope.txt'
```

The first three lines are the `all` output. The next three are the
single-mode outputs. The last line is the missing-file case: the
`catch` reports it and the program exits normally. `env.args` holds
the command-line arguments, including the program name at index 0, so
the file is `args[1]` and the mode is `args[2]`. The JavaScript build
prints the same output.

## 6. Common errors and how to fix them

Diagnostics use the rustc form: a code, a span, and a hint. `newr
--explain <code>` prints the long form of any code. The full list is
in [docs/error-index.md](error-index.md).

| Code | What it means | Fix |
| --- | --- | --- |
| `E_TAB_INDENT` | Tab indentation | Use 2 spaces per level, never tabs |
| `E_BAD_INDENT` | Wrong indentation | Indent exactly 2 spaces per level, and dedent only to a level that exists |
| `E2001` | Mismatched types | Convert explicitly, for example `float(5)`, or fix the annotation |
| `E2002` | Type annotation needed | Annotate an empty collection, for example `let out: list[int] = []` |
| `E2003` | Heterogeneous list or dict | Make every element one type |
| `E2004` | Non-`bool` condition | The `if` or `while` condition must be `bool` |
| `E2006` | Non-exhaustive match | Cover every enum variant, or add a `_` arm |
| `E3001` | Undefined name | Check the spelling, or import the module that defines it |
| `E3005` | Name not exported | Add `pub` to the declaration in its own module |
| `E3008` | Unknown module or missing file | Check the import path, relative to the importing file |

Examples, each verified against the compiler:

Tab indentation:

```
let x = 1
	print x
```

```
error[E_TAB_INDENT]: tab indentation is not allowed; use spaces
```

Three spaces instead of two:

```
let x = 1
   print x
```

```
error[E_BAD_INDENT]: expected 2 spaces of indentation, got 3
```

Adding an `int` and a `float`:

```
let x: int = 1 + 2.5
```

```
error[E2001]: mismatched types
```

Fix it with an explicit conversion: `let x: float = float(1) + 2.5`.

An empty list with no annotation:

```
let xs = []
```

```
error[E2002]: type annotation needed for an empty list
```

Fix it: `let xs: list[int] = []`.

Mixed element types:

```
let xs = [1, "two"]
```

```
error[E2003]: all elements of a list must have the same type
```

A non-`bool` condition:

```
if 1:
  print "x"
```

```
error[E2004]: `if` condition must be `bool`
```

A `match` that misses a variant:

```
enum Color:
  Red
  Green
  Blue

let c: Color = Color.Red
match c:
  Color.Red:
    print "red"
  Color.Green:
    print "green"
```

```
error[E2006]: match on `Color` is not exhaustive: missing variant(s) `Blue`
```

Fix it by adding the `Blue` arm, or a `_` arm.

An undefined name:

```
print nosuchname
```

```
error[E3001]: undefined name `nosuchname`
```

Using a name another module did not export:

```
import "mod/helper.newr"

print helper.secret()
```

```
error[E3005]: `secret` is not exported by module `helper`
```

Fix it by adding `pub` to the declaration: `pub fn secret() -> int:`
in `helper.newr`.

Warnings start with `W`, for example `W1001` for an unused variable.
Warnings print but never fail the build.

Two mistakes that are not compiler errors:

- `newr: command not found` means the compiler is not installed or
  not on your `PATH`. From a checkout, run `./newr` in the repo
  directory.
- A missing toolchain for a target, for example `javac: command not
  found` when running Java output, means you need that target's
  toolchain installed. The compiler only emits the code, it does not
  install toolchains.

## 7. Where to go next

- [SPEC.md](../SPEC.md): the full language specification.
- [README.md](../README.md): the project overview, targets, and
  status.
- [docs/api.md](api.md): the standard library reference, generated
  from the compiler by `newr docs`.
- [docs/examples.md](examples.md): one section per program in
  `examples/`, generated by `newr docs`.
- [docs/error-index.md](error-index.md): every diagnostic code.
- [docs/guide.md](guide.md): doc comments and `newr docs`.
- `examples/`: `hello.newr`, `todo.newr` (SQLite), `showcase.newr`
  (a Discord bot), and `shop.newr` (a shop bot with economy and
  buttons).
- [docs/run-anywhere.md](run-anywhere.md): the design for running newr
  on any device, feasibility only.

Every command and program in this guide was run against newr 0.2.0 on
Linux (Python 3.12.3, Node v24.22.1). The Java, C#, Rust, Kotlin, and
Dart targets were verified to emit code. They were not run on that
machine because their toolchains were not installed there.
