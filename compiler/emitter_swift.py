"""The Swift emitter (Swift as the 8th target, SPEC.md §18).

``newr build --target swift`` lowers a *checked* program (the front
end has already run: parse -> resolve -> check) to readable Swift -
one `.newr` file -> one `.swift` file, structure preserved, user names
verbatim, helpers only in `newr_rt.swift` (copied next to the output
when used).

Readability is a requirement, not a nicety: the output is code a
human would write - the Swift goldens (`goldens/swift/`) are the style
oracle, and the emitter reproduces them byte-for-byte.

The emitter NEVER runs on an unchecked program: the CLI checks first
and exits 4 on errors. If it meets a node without a type (which only
happens on an unchecked program), it raises `EmitterError` - a clean
refusal, never a TypeError traceback.

Module system (the Swift twin of Kotlin's N1): the entry file is
`<stem>.swift`, and its entry point is an `@main` struct whose
`static func main()` runs the top-level statements. Swift only
allows bare top-level code in a file named `main.swift`, and a
stem-named file is what the golden scheme and the CLI need - so
the entry point is explicit instead of top-level code. The
entry file's declarations (structs, enums, functions, top-level
lets) live at file scope. Each imported `.newr` file becomes its
own `<Stem>.swift`, wrapped in an `enum <Stem>` namespace (Swift
enums with no cases cannot be instantiated - the standard
namespace idiom); imported names are qualified `<Stem>.name`. A
program with no main file stem gets `Module`. Plain programs
compile flat with `swiftc -parse-as-library *.swift` (no
Package.swift needed; the flag is required because a plain
`swiftc` treats the files as top-level code and rejects the
`@main` entry point - CI run 46574810825); a
bot program also gets a `Package.swift` (SwiftDisc is a package
dependency - see the bot section).

Swift facts the emitter relies on (all verified against the Swift
language, not by analogy with another target):
- `Int` is 64-bit on 64-bit platforms, but newr `int` is spelled
  `Int64` everywhere: the i64 rule (SPEC §7.5) must survive on
  32-bit platforms too, and `Int64` says so in the code.
- Swift arithmetic traps on overflow by default - the emitter never
  uses bare `+`/`-`/`*` on `Int64`: checked arithmetic goes through
  `NewrRt.add/sub/mul/neg/powInt` (which throw `NewrError` on
  overflow, the newr runtime error), exactly like the Kotlin twin.
- Every newr function can throw (any function may call a throwing
  builtin, or another function that does), so every generated
  function is `throws` and every call to one is `try`. A
  non-throwing Swift function is a subtype of a throwing one, so
  marking everything `throws` is always safe - it is noisy, but it
  is idiomatic Swift for throwing code, and it is the only honest
  mapping (Swift has no unchecked exceptions).
- `try`/`catch` lowers to Swift `do`/`catch`; `finally` becomes a
  `defer` at the top of the `do` block (it runs at scope exit,
  which is exactly `finally` semantics for the shapes newr emits).
- `dict[str, T]` is insertion-ordered in newr (SPEC §7.6); Swift's
  `Dictionary` is unordered, so a dict is `NewrRt.Dict<T>` - an
  ordered dictionary the runtime provides (array of pairs plus a
  lookup index). Every dict operation goes through that type.
- Structs are Swift `struct`s (value types with memberwise init -
  the exact newr semantics, SPEC §7.8); enums are Swift `enum`s
  with associated values (fieldless enums are plain Swift enums).
- Closures capture by value (SPEC §7.2): free variables are
  snapshotted into hoisted `let` locals and the closure takes an
  explicit capture list (`[x = x]`), so the closure holds the
  value at creation, never a later reassignment.
- String interpolation renders through `NewrRt.toStr` for bools,
  floats, collections and structs (Python-repr semantics, the
  Kotlin twin's P8); ints and strs concatenate bare.

Discord: see the bot section at the end of this file. The Swift
Discord library is SwiftDisc 2.5.0 (SPEC §18, target #8 - the user
ordered Swift on 30 Nov 2026, which superseded the old "re-check
~May 2027" trigger). Re-checked live 30 Nov 2026:
M1tsumi/SwiftDisc, 45 stars, one maintainer, MIT, Swift 6.2, not
archived, version frozen at 2.5.0, **no commit since the 2.5.0
release on 2026-06-30** (HEAD `d858271`). The bot emitter is NOT
built yet - bot programs fail cleanly with E4001 - and this is
the mapping the follow-up must implement (all verified against
the SwiftDisc README and source at main @ d858271, not guessed):
- `DiscordClient(token:)` is a single actor owning gateway, REST,
  dispatcher and cache; `try await client.loginAndConnect(intents:)`
  with intents `[.guilds, .guildMessages, .messageContent]`.
  Sharded variant `loginAndConnectSharded` exists.
- Commands: `SlashCommandRouter`, `register("ping") { ctx in ... }`,
  `registerPath("admin ban")`, middleware via `use(_:)`,
  `await client.useSlashCommands(slash)`; a handler answers with
  `try await ctx.client.createInteractionResponse(interactionId:
  token: content:)` (type 4) or the embeds overload. `Context`
  typed accessors: `.string/.bool/.int/.double/.user/.member/
  .channel/.role/.attachment(_ name:) -> T?`.
- Events: callback closures (`await client.setOnReady`,
  `setOnMessage`, `setOnInteractionCreate`; 66 `on*` properties
  assignable directly) or the unified `AsyncStream`
  (`for await event in await client.events`, `DiscordEvent` enum
  with a `.raw` fallback).
- Replies: `try await message.reply(client: client, content:)`.
  Edit: `editOriginalInteractionResponse(applicationId:
  interactionToken: content: embeds: components:)`. Followup:
  `createFollowupMessage(... ephemeral: Bool = false)` - the ONLY
  public reply path with an `ephemeral` parameter.
- Components: `ViewManager` (persistent views, `custom_id`
  matching), `createComponentCollector(customId: timeout: max:)`
  and `createMessageCollector(...)` (timeouts are optional in
  SwiftDisc, so the generator must always pass one - SPEC §13.9
  requires a timeout on every collector); `ButtonBuilder`,
  `SelectMenuBuilder` (string/channel/user/role/mentionable),
  `TextInputBuilder`. No per-component closure handlers: dispatch
  on `interaction.data?.custom_id` in `onInteractionCreate`.
- Embeds: `EmbedBuilder` (title, description, url, color, footer,
  author, fields + inline, thumbnail, image, timestamp) - covers
  all of SPEC §13.7.
- Models are typed `Codable` structs; IDs are `Snowflake<T>`
  (`UserID`, `ChannelID`, ...); the REST client returns concrete
  types and throws `DiscordError`. Raw escape hatch:
  `rawGET/rawPOST/rawPATCH/rawPUT/rawDELETE`.
- Transports: URLSession by default; `SwiftDiscAHCTransport`
  (AsyncHTTPClient) for proxy support on Linux.
- Gaps the bot emitter must work around: option `min:`/`max:`
  and `default:` are NOT in the command model (validate in the
  handler; bind as `T?` and fall back with `??`); ephemeral
  first reply has no public API (raw callback POST with
  `flags: 64`, or defer-then-ephemeral-followup); no
  `ModalBuilder` (show with `createInteractionModal(
  interactionId: token: title: customId: components:)`,
  hand-assembled `[MessageComponent]`, walk them for values);
  no `only:` gating (compare `interaction.user` /
  `interaction.member` manually); no `task every` scheduler
  (write a `Task { while true { try await Task.sleep(...) } }`
  loop with a drift guard); no store/economy (SQLite is entirely
  the emitter's job).
- The hard part is async/actor shape: newr handlers look
  synchronous, SwiftDisc is `async`/`await` throughout and the
  client is an actor, so handler bodies become `async` closures
  and `bot` state (stores, `only:` gates) needs actor isolation.
  Do NOT build this without a Swift toolchain to verify it
  against - the bot programs (hello_bot, shop, showcase) are the
  conformance check for it, and they cannot run until
  `newr_rt.swift` + `swiftc` + SwiftDisc all exist.

Encoding: every `open()` / `read_text()` in this file passes
`encoding="utf-8"` (CI enforces it).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from . import ast_nodes as A
from .ast_nodes import Type, fn_of
from .emitter import EmitterError, EmitResult
from .errors import Span
from .modules import BUILTINS, METHODS, MODULES

_BUILTIN_NAMES = frozenset(BUILTINS)

# Names the emitter itself defines in an emitted file. A user name
# colliding with one of these is mangled with a trailing underscore
# (D20, mirrored from the Python/JS/Kotlin emitters). The `NewrRt`
# runtime helpers are called qualified (`NewrRt.add`), so user names
# that match a helper are harmless - but the class name `NewrRt`
# itself, the `main` entry, and the Swift type names the emitter
# writes (`String`, `Int64`, ...) must not be shadowed by a user
# struct/enum/fn name in the same file.
_RT_HELPERS = frozenset({
    "add", "sub", "mul", "neg", "powInt", "powFloat", "tdiv", "tmod",
    "fmod", "fdiv", "roundHalfAway", "toInt", "toFloat", "toBool",
    "toStr", "floatStr", "checkInt", "asError", "optChain", "coalesce",
    "listGet", "listIndex", "listContains", "setRemove", "unwrapOpt",
    "tryResult", "timeFormat", "fileRead", "fileWrite", "fileAppend",
    "fileExists", "randomInt", "randomChoice", "randomShuffle",
    "eq", "range", "print", "input", "ok", "err", "chars", "splitStr",
    "strIndex", "strCmp", "absLong", "lenOf", "dictOf", "envGet", "envArgs",
    "hashOf", "structHash", "jsonEncode", "jsonDecode",
    "jsonDecodeDict", "jsonDecodeDictOpt", "httpRoute",
    "httpServe", "httpGet", "httpPost", "httpRequest", "httpFetch",
    "uiText", "uiButton", "uiInput", "uiList", "uiImage", "uiRow",
    "uiColumn", "uiRender", "uiShow", "uiRun",
})
_RT_CLASSES = frozenset({
    "NewrError", "NewrOverflowError", "NewrDivisionByZeroError",
    "Result", "Widget", "Dict",
})
_SWIFT_TYPES = frozenset({
    # Swift type names the emitter writes (a user struct/enum/fn
    # with one of these names would be shadowed in the same file).
    "String", "Int64", "Int", "Double", "Bool", "Void", "Any", "Never",
    "Array", "Dictionary", "Set", "Optional", "Character", "Substring",
    "Float", "Int32", "Int16", "Int8", "UInt64", "UInt", "Error",
    "Sequence", "Collection", "Comparable", "Equatable", "Hashable",
    "Codable", "Foundation", "Date",
})
_EMITTER_RESERVED = frozenset({
    "main", "args", "NewrRt", "Bot", "Store",
    "store", "economy", "commands", "modalHandlers", "bot",
    # Bot-internal names: handler parameters, the COMMANDS/STRINGS
    # tables, the scheduler, the component maps, and the startup
    # locals. A user name that collides is mangled (D20), so a
    # top-level let can never be shadowed by a handler parameter.
    "event", "interaction", "member", "message", "readyClient",
    "COMMANDS", "STRINGS", "_DEFAULT_LOCALE", "_t", "_channelText",
    "_newrScheduler", "_newrToken", "_newrBuilder",
    "_newrSystemChannel", "_newrAuthorId",
    "_componentAuthors", "buttonHandlers", "selectHandlers",
    # Swift closure / stdlib names the emitter writes.
    "it", "println", "print", "self", "Self", "super",
}) | _RT_CLASSES | _SWIFT_TYPES

# Swift keywords (hard + contextual + the ones the emitter writes in
# positions where they would collide). A newr name equal to one of
# these gets a trailing underscore (D20, Swift twin).
_SWIFT_KEYWORDS = frozenset({
    "associatedtype", "class", "deinit", "enum", "extension",
    "fileprivate", "func", "import", "init", "inout", "internal",
    "let", "open", "operator", "private", "precedencegroup",
    "protocol", "public", "rethrows", "static", "struct",
    "subscript", "typealias", "var",
    "break", "case", "catch", "continue", "default", "defer", "do",
    "else", "fallthrough", "for", "guard", "if", "in", "repeat",
    "return", "throw", "switch", "where", "while",
    "as", "Any", "false", "is", "nil", "self", "Self", "super",
    "throws", "true", "try",
    "actor", "async", "await", "some", "nonisolated", "isolated",
    "convenience", "dynamic", "didSet", "final", "get", "indirect",
    "lazy", "leave", "mutating", "none", "nonmutating", "optional",
    "override", "postfix", "prefix", "required", "set", "Type",
    "unowned", "weak", "willSet",
})


def _swift_str(value: str) -> str:
    """Render a newr string value as a Swift string literal.

    Always double quotes. Non-ASCII printable characters are
    emitted literally (UTF-8 source); control characters use their
    escapes. `\\u{XXXX}` covers the rest. Swift differences from
    Kotlin: `\\(` starts an interpolation, so a literal backslash
    is escaped (`\\\\`) and can never form `\\(`; `$` is inert in
    Swift strings and needs no escape.
    """
    out = []
    for ch in value:
        o = ord(ch)
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\t":
            out.append("\\t")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\0":
            out.append("\\0")
        elif o < 0x20 or o == 0x7F:
            out.append(f"\\u{{{o:x}}}")
        else:
            out.append(ch)
    return '"' + "".join(out) + '"'


def _swift_float(value: float) -> str:
    """Render a float literal. Python repr is also a valid Swift
    double literal ("1e+16", "5e-324", "1.5"). The non-finite
    spellings are not literals in Swift, so they become the
    Double constants (an out-of-range literal parses to inf in
    Python and would otherwise emit `inf`, a compile error)."""
    if value != value:  # NaN
        return "Double.nan"
    if value == float("inf"):
        return "Double.infinity"
    if value == float("-inf"):
        return "-Double.infinity"
    return repr(value)


# Swift precedence (higher binds tighter), loosest -> tightest.
# The emitter's precedence-climbing printer uses this table; newr's
# own table (SPEC §9.2) maps onto it, with the traps documented
# where they bite - notably unary `-`: `-x ** y` parses as
# `-(x ** y)` in newr, and Swift has no `**`, so the power helper
# call binds as a primary; and `!a == b` is `(!a) == b` in Swift,
# not `!(a == b)` as newr's `not` reads it. `??` and `in` never
# appear as bare Swift operators here: both lower to `NewrRt`
# helper calls (primary), so Swift's `??` precedence (looser than
# `||`) can never mis-parse a newr `??` (tighter than `or`).
_PREC = {
    "ternary": 0,
    "or": 1,
    "and": 2,
    "not": 3,
    "cmp": 4,      # == != < <= > >= in
    "add": 9,      # + -
    "mul": 10,     # * / %
    "unary": 11,   # -x !x
    "pow": 12,     # ** (emitted as a helper call - primary)
    "primary": 13,  # calls, indexing, member access, atoms
}

_BINOP_PREC = {
    "||": 1, "&&": 2,
    "==": 4, "!=": 4, "<": 4, "<=": 4, ">": 4, ">=": 4, "in": 4,
    "+": 9, "-": 9, "*": 10, "/": 10, "%": 10, "**": 12,
}


def _is_int(t: Type | None) -> bool:
    return t is not None and t.name == "int" and not t.nullable


def _is_float(t: Type | None) -> bool:
    return t is not None and t.name == "float" and not t.nullable


def _is_str(t: Type | None) -> bool:
    return t is not None and t.name == "str" and not t.nullable


def _is_bool(t: Type | None) -> bool:
    return t is not None and t.name == "bool" and not t.nullable


def _is_none(t: Type | None) -> bool:
    return t is not None and t.name == "none" and not t.nullable


def _is_error(t: Type | None) -> bool:
    return t is not None and t.name == "error" and not t.nullable


def _is_result(t: Type | None) -> bool:
    return t is not None and t.name == "Result"


def _is_nullable(t: Type | None) -> bool:
    return t is not None and t.nullable


def _is_list(t: Type | None) -> bool:
    return t is not None and t.name == "list"


def _is_dict(t: Type | None) -> bool:
    return t is not None and t.name == "dict"


def _is_set(t: Type | None) -> bool:
    return t is not None and t.name == "set"


def _is_fn(t: Type | None) -> bool:
    return t is not None and t.name == "fn"


def _is_struct_or_enum(t: Type | None) -> bool:
    if t is None or t.name in (
            "int", "float", "str", "bool", "list", "dict", "set",
            "Result", "fn", "error", "none", "duration"):
        return False
    return True


def _needs_eq(t: Type | None) -> bool:
    """True when `==` on a value of this type needs structural
    equality (`NewrRt.eq`) instead of Swift `==`: Results and
    `NewrRt.Dict` values (the runtime types have no synthesized
    `==`), and the `object` union type. Swift `==` is structural
    for lists, sets, structs and enums (all `Equatable` when their
    fields are), so those use bare `==` - unlike the Kotlin twin,
    which needs `eq` for them too."""
    if t is None:
        return False
    if t.name in ("Result", "dict", "object"):
        return True
    return False


# ---------------------------------------------------------------- scopes


@dataclass
class _Binding:
    """One visible name: its Swift rendering and its newr type.

    `swift` is the Swift name (possibly renamed); `interp` is the
    form used inside an interpolation (for handler bindings: the
    mention / name form); `value` is the form used as a value. For
    ordinary variables all three are the Swift name. `kind` is one
    of "param" / "local" / "global-let" / "fn" / "struct" / "enum" /
    "module" / "store" / "handler" / "builtin" / "named-module" /
    "file-module". `module` is the real module name for a module
    binding (the `swift` name is the alias when the import is
    aliased).
    """

    swift: str
    type: Type | None = None
    kind: str = "local"
    interp: str | None = None
    module: str | None = None

    @property
    def value(self) -> str:
        return self.swift

    def interp_form(self) -> str:
        return self.interp if self.interp is not None else self.swift


# ---------------------------------------------------------------- emitter


class _SwiftEmitter:
    """State for one emitted file set (main file + its imports)."""

    def __init__(self, program: A.Program, *, main_path: str,
                 sources: dict[str, str], line_comments: bool = False,
                 output_stem: str | None = None):
        self.program = program
        self.main_path = main_path
        self.sources = sources
        self.line_comments = line_comments
        # The file stem of the main output file. The CLI passes the
        # `-o` stem; when it is None the stem falls back to the
        # main source stem at the use sites (never to "Main" here:
        # "Main" is the default @main struct / module *type* name,
        # and defaulting the file stem to it would rename every
        # output file to Main.swift).
        self.output_stem = output_stem
        # Imports collected while emitting (per output file - reset
        # for each module file).
        self.uses_discord: bool = False
        self.discord_names: set[str] = set()
        self.uses_sqlite: bool = False
        # Set when generated code needs `import Foundation` for
        # something other than the runtime (a top-level `return`
        # lowers to `exit(0)`).
        self._uses_foundation: bool = False
        self.rt_helpers: set[str] = set()
        # Module-level declarations of the file being emitted.
        self.fns: dict[str, A.FnDecl] = {}
        self.structs: dict[str, A.StructDecl] = {}
        self.enums: dict[str, A.EnumDecl] = {}
        self.stores: dict[str, A.StoreDecl] = {}
        self.module_lets: dict[str, Type | None] = {}
        self.imported_modules: dict[str, str] = {}  # bound name -> stem
        # Scope stack: list of dicts (newr name -> _Binding). The
        # bottom scope is the module scope of the file being emitted.
        self._scopes: list[dict[str, _Binding]] = []
        # Swift names already taken at module level (for collision
        # aware allocation in _bind_module_level).
        self._module_used: set[str] = set()
        # Swift names already used in the current Swift function scope
        # (for rename allocation in _bind_fresh). Reset per function.
        self._fn_used: set[str] = set()
        # Hoists for the statement being emitted: each is a list of
        # lines (base indent 0) to emit before the statement -
        # hoisted lambda consts and lambda snapshot locals.
        self._hoists: list[list[str]] | None = None
        # True while emitting the DIRECT top-level statement list of
        # a file (the @main struct's main() / a module's _newrInit). A
        # `let` there assigns the module-level variable instead of
        # declaring a local - a local would shadow the module
        # variable and top-level functions would read the
        # still-default value (conformance toplevel_order). Nested
        # blocks reset it (their `let` is a genuine local, even when
        # it shadows a module name).
        self._in_top_level = False
        self._hoist_counter = 0
        self._lambda_counter = 0
        self._match_counter = 0
        # Current function context (for `?` and contracts): a stack
        # of dicts {return_type, ensures, in_handler}.
        self._fn_ctx: list[dict] = []
        # Warnings for the caller (stderr): e.g. input() in a bot.
        self.warnings: list[str] = []
        # Whether the `_channelText` helper is needed (set when a
        # `{channel}` interpolation is emitted).
        self._used_channel_text = False
        # Whether the program being emitted has a bot block.
        self._is_bot = program.bot is not None
        # Whether a `log <expr>` statement was emitted.
        self._used_log = False
        # --- bot-emitter state (filled by the bot section) ---
        self._handler_ctx_stack: list[dict] = []
        self._pending_components: list[dict] = []
        self._component_counter = 0
        self._last_answer: tuple[int, str] | None = None
        self._temp_counter = 0
        self._extra_imports: set[str] = set()
        self._bot_command_methods: list[list[str]] = []
        self._bot_command_methods_by_name: dict[str, str] = {}
        self._bot_command_data: list[list[str]] = []
        self._bot_command_method_names: set[str] = set()
        self._bot_components: list[list[str]] = []
        self._bot_component_registrations: list[str] = []
        self._bot_component_kinds: set[str] = set()
        self._bot_component_names: set[str] = set()
        self._bot_event_methods: list[list[str]] = []
        self._bot_task_methods: list[list[str]] = []
        self._task_fn_names: dict[int, str] = {}
        self._task_fn_name_counts: dict[str, int] = {}
        self._uses_scheduler = False
        self._uses_author_map = False
        self._table_rows: dict[str, A.StructDecl] = {}
        # Whether the file being emitted is the entry file (set by
        # _emit_file_set before _emit_one).
        self._is_main_file = True

    # ------------------------------------------------------------ errors

    def _fail(self, msg: str, span=None):
        raise EmitterError(msg, span=span)

    def _type_of(self, expr: A.Expr) -> Type:
        """The checker's type for an expression, or a clean refusal.

        A `None` type only happens on an unchecked program (the CLI
        never emits one) or a checker gap. The message names the
        failure and does NOT send the user back to `newr check`:
        check passes on the programs that reach this path, so that
        advice would be a circle. The span is the expression itself.
        """
        t = getattr(expr, "expr_type", None)
        if t is None:
            self._fail(
                "an expression has no type: the emitter cannot handle "
                "it here",
                span=expr.span)
        return t

    def _type_or_none(self, expr: A.Expr) -> Type | None:
        return getattr(expr, "expr_type", None)

    # ------------------------------------------------------------ scopes

    def _push_scope(self):
        self._scopes.append({})

    def _pop_scope(self):
        self._scopes.pop()

    def _lookup(self, name: str) -> _Binding | None:
        for scope in reversed(self._scopes):
            if name in scope:
                return scope[name]
        return None

    def _mangle(self, name: str) -> str:
        """The Swift name for a newr name, before collision checks:
        Swift keywords and emitter-reserved names get a trailing
        underscore (D20, Swift twin)."""
        if name in _SWIFT_KEYWORDS or name in _EMITTER_RESERVED:
            return name + "_"
        return name

    def _bind(self, name: str, type: Type | None = None,
              kind: str = "local", interp: str | None = None) -> _Binding:
        """Bind `name` in the current scope.

        Swift has real block scope (`let x` in an `if` block does
        not clobber the outer name), so - unlike the Python emitter
        - shadowing an enclosing name needs NO renaming: the inner
        binding is a different variable, exactly as newr reads it.
        Only keyword / emitter-reserved mangling applies (D20).
        """
        swift = self._mangle(name)
        binding = _Binding(swift=swift, type=type, kind=kind,
                           interp=interp)
        self._scopes[-1][name] = binding
        return binding

    def _bind_fresh(self, name: str, type: Type | None = None,
                    kind: str = "local") -> _Binding:
        """Bind `name` in the current scope WITHOUT renaming against
        enclosing scopes - for function/lambda parameters, where
        shadowing an enclosing name is the correct semantics. Only
        the current function's used-name set is consulted, so two
        parameters mangling to the same Swift name still get distinct
        names (duplicate parameters are a compile error)."""
        base = self._mangle(name)
        swift = base
        n = 1
        while swift in self._fn_used:
            swift = f"{base}_{n}"
            n += 1
        self._fn_used.add(swift)
        binding = _Binding(swift=swift, type=type, kind=kind)
        self._scopes[-1][name] = binding
        return binding

    def _bind_module_level(self, name: str, type: Type | None = None,
                           kind: str = "local") -> _Binding:
        """Bind a name in the module scope. Keyword/reserved mangling
        applies (D20), and the allocation is collision-aware: if the
        mangled name is already taken at module level (e.g. a user
        fn `add` mangled to `add_` colliding with a user fn `add_`),
        a numeric suffix is appended. The checker forbids duplicate
        newr names, so a collision here only ever comes from
        mangling."""
        swift = self._mangle(name)
        if swift in self._module_used:
            n = 1
            while f"{swift}_{n}" in self._module_used:
                n += 1
            swift = f"{swift}_{n}"
        self._module_used.add(swift)
        binding = _Binding(swift=swift, type=type, kind=kind)
        self._scopes[0][name] = binding
        return binding

    # ------------------------------------------------------------ imports

    def _need_rt(self, helper: str):
        self.rt_helpers.add(helper)

    def _need_discord(self, name: str):
        self.uses_discord = True
        self.discord_names.add(name)

    def _need_sqlite(self):
        self.uses_sqlite = True

    def _render_imports(self) -> list[str]:
        """The import block: Swift needs `import Foundation` whenever
        the runtime is used (the runtime itself uses Foundation for
        file I/O, dates and JSON) and for `print` to stderr paths;
        a bot program also imports SwiftDisc (registered by the bot
        section through `_extra_imports`). The runtime lives in the
        same module, so it needs no import line of its own."""
        lines: list[str] = []
        seen: set[str] = set()
        for name in sorted(self._extra_imports):
            if name in seen:
                continue
            seen.add(name)
            lines.append(f"import {name}")
        if self.rt_helpers or self.uses_sqlite or self._uses_foundation:
            lines.append("import Foundation")
        return lines

    # ------------------------------------------------------------ hoists

    def _new_hoist_name(self) -> str:
        self._hoist_counter += 1
        return f"_newr_h{self._hoist_counter - 1}"

    def _new_temp_name(self) -> str:
        self._temp_counter += 1
        return f"_newr_t{self._temp_counter - 1}"

    def _new_lambda_name(self) -> str:
        self._lambda_counter += 1
        return f"_newr_fn_{self._lambda_counter - 1}"

    def _new_match_name(self) -> str:
        self._match_counter += 1
        return f"_newr_m{self._match_counter - 1}"

    def _new_component_name(self) -> str:
        self._component_counter += 1
        return f"_newr_c{self._component_counter - 1}"

    # ------------------------------------------------------------ text

    def _line_comment(self, span: Span | None) -> str | None:
        """`// newr:<file>:<line>` for a span (only with --line-comments)."""
        if not self.line_comments or span is None:
            return None
        source = self.sources.get(span.file, "")
        try:
            line, _col = span.line_col(source)[:2]
        except Exception:
            return None
        return f"// newr:{span.file}:{line}"

    # ------------------------------------------------------------ types

    def _swift_type(self, t: Type | None) -> str:
        """The Swift type for a newr type in a declaration position
        (a local, parameter, field or return type). `int` is always
        `Int64` (the i64 rule survives on 32-bit platforms); a
        nullable newr type is the base type with `?` appended. A
        `none` value is `Void?` (only `nil` inhabits it); a `none`
        return is handled by _emit_fn (no return type at all). A
        `dict` is `NewrRt.Dict<V>` - Swift's `Dictionary` is
        unordered and newr dicts iterate in insertion order
        (SPEC §7.6). A function type is always throwing: every newr
        function can throw, so `(A, B) throws -> R`."""
        if t is None:
            self._fail("an expression has no type: the emitter cannot "
                       "handle it here")
        if t.name == "int":
            base = "Int64"
        elif t.name == "float":
            base = "Double"
        elif t.name == "bool":
            base = "Bool"
        elif t.name == "str":
            base = "String"
        elif t.name == "none":
            return "Void?"
        elif t.name == "object":
            # The union type of conflicting enum variant fields.
            return "Any?"
        elif t.name == "__unknown__":
            # The checker leaves `__unknown__` params on a bare
            # builtin used as a value (`let f = len`); it is not a
            # real type. In a declaration position it must become
            # the generic Any?, matching the generic fallback in
            # _emit_builtin_value (type_model.newr, kt 74/75,
            # 7 Nov). Mirrors the Kotlin twin's fix.
            return "Any?"
        elif t.name == "error":
            base = "NewrRt.NewrError"
        elif t.name == "list":
            base = f"[{self._swift_boxed_type(t.params[0])}]"
        elif t.name == "dict":
            base = ("NewrRt.Dict<"
                    f"{self._swift_boxed_type(t.params[1])}>")
        elif t.name == "set":
            base = f"Set<{self._swift_boxed_type(t.params[0])}>"
        elif t.name == "Result":
            base = ("NewrRt.Result<"
                    f"{self._swift_boxed_type(t.params[0])}, "
                    f"{self._swift_boxed_type(t.params[1])}>")
        elif t.name == "fn":
            base = self._swift_fn_type(t)
        elif t.name == "duration":
            base = "Int64"
        elif t.name in ("user", "member", "guild", "channel", "role",
                        "interaction", "embed", "message"):
            base = self._swift_entity_type(t.name)
        elif t.name == "Widget":
            # The ui module's opaque value type (SPEC.md section
            # 12.8): the runtime Widget type, the Swift twin of the
            # Kotlin twin's NewrRt.Widget.
            base = "NewrRt.Widget"
        else:
            # A struct or enum: the (possibly module-qualified) type.
            base = self._struct_swift_name(t.name)
        if t.nullable:
            # A function type needs parentheses before `?`.
            if t.name == "fn":
                return f"({base})?"
            return f"{base}?"
        return base

    def _swift_boxed_type(self, t: Type | None) -> str:
        """The type-argument form: the same as _swift_type (Swift
        has no primitive/box split); `none` is `Void?` here too."""
        if t is None:
            self._fail("an expression has no type: the emitter cannot "
                       "handle it here")
        return self._swift_type(t)

    def _swift_fn_type(self, t: Type) -> str:
        """`fn(A, B) -> R` -> `(A, B) throws -> R` (a Swift function
        type - always throwing: every newr function can throw, and
        a non-throwing Swift function is a subtype of a throwing
        one, so this is always safe)."""
        params = t.params[:-1]
        ret = t.params[-1]
        args = ", ".join(self._swift_boxed_type(p) for p in params)
        ret_s = self._swift_boxed_type(ret)
        return f"({args}) throws -> {ret_s}"

    def _swift_entity_type(self, name: str) -> str:
        """A Discord entity type (SPEC §7.1) -> its SwiftDisc type.
        Only reachable in bot files. The mapping lives in the bot
        section; until it lands, this is a clean refusal naming the
        gap (the bot emitter is being built against SwiftDisc now)."""
        self._fail(
            f"Discord entity type `{name}` needs the Swift bot "
            "emitter (SwiftDisc mapping - in progress)")

    def _struct_swift_name(self, name: str) -> str:
        """The Swift type name for a struct/enum type: bare in its
        own file, `Module.Name` when imported (the binding records
        the module). An imported struct/enum reached only through
        its TYPE (a `let c = helper.Shade.Red` has type `Shade`
        with no module on the Type - the Type class has no module
        field) is found by searching the imported file modules for
        the declaration and qualifying with the module's namespace
        name - the capitalized file STEM, not the import alias
        (the Kotlin twin's K1 rule; conformance import_enum)."""
        binding = self._lookup(name)
        if binding is not None and binding.kind in ("struct", "enum"):
            if binding.module:
                return f"{binding.module}.{binding.swift}"
            return binding.swift
        for bound, sub in self.program.modules.items():
            for decl in list(sub.structs) + list(sub.enums):
                if decl.name == name:
                    stem = self.imported_modules.get(bound, bound)
                    return (f"{_swift_module_name(stem)}."
                            f"{self._mangle(name)}")
        return self._mangle(name)

    # ------------------------------------------------------------ expressions

    def emit_expr(self, node: A.Expr, min_prec: int = 0,
                  fn_target: Type | None = None) -> str:
        """Emit an expression, parenthesised when its precedence is
        below `min_prec`. `fn_target` is the expected fn type when
        the expression is a lambda - the context's target type, so
        the lambda needs no cast."""
        text, prec = self._emit_expr(node, fn_target)
        if prec < min_prec:
            return f"({text})"
        return text

    def _emit_expr(self, node: A.Expr,
                   fn_target: Type | None = None) -> tuple[str, int]:
        if isinstance(node, A.Lit):
            return self._emit_lit(node)
        if isinstance(node, A.Name):
            return self._emit_name(node, fn_target)
        if isinstance(node, A.Interp):
            return self._emit_interp(node)
        if isinstance(node, A.ListLit):
            if not node.elements:
                elem = self._type_of(node).params[0]
                return (f"([{self._swift_boxed_type(elem)}]())",
                        _PREC["primary"])
            elem = self._type_of(node).params[0]
            parts = ", ".join(
                self.emit_expr(i, 0,
                               fn_target=elem if _is_fn(elem) else None)
                for i in node.elements)
            return f"[{parts}]", _PREC["primary"]
        if isinstance(node, A.DictLit):
            if not node.pairs:
                val = self._type_of(node).params[1]
                return (f"NewrRt.Dict<{self._swift_boxed_type(val)}>()",
                        _PREC["primary"])
            val = self._type_of(node).params[1]
            parts = []
            for k, v in node.pairs:
                parts.append(
                    f"{self.emit_expr(k, 0)}, "
                    f"{self.emit_expr(v, 0, fn_target=val if _is_fn(val) else None)}")
            # NewrRt.dictOf (not a Dictionary literal - newr dicts
            # are insertion-ordered and the runtime Dict preserves
            # it), with the pairs as alternating key/value
            # arguments. The `as` cast pins the value type V: V
            # appears only in dictOf's return type, and Swift
            # cannot explicitly specialize a static method
            # (`dictOf<Int64>(...)` is ignored with a warning).
            return (f"(NewrRt.dictOf({', '.join(parts)}) as "
                    f"NewrRt.Dict<{self._swift_boxed_type(val)}>)",
                    _PREC["primary"])
        if isinstance(node, A.BinOp):
            return self._emit_binop(node)
        if isinstance(node, A.UnaryOp):
            return self._emit_unary(node)
        if isinstance(node, A.Lambda):
            return self._emit_lambda(node, fn_target)
        if isinstance(node, A.Ternary):
            cond = self.emit_expr(node.cond, _PREC["or"])
            t = self._type_of(node)
            tgt = t if _is_fn(t) else None
            then = self.emit_expr(node.then_expr, 0, fn_target=tgt)
            els = self.emit_expr(node.else_expr, 0, fn_target=tgt)
            return f"{cond} ? {then} : {els}", _PREC["ternary"]
        if isinstance(node, A.Propagate):
            # `?` is statement-level (D7): the parser only creates it
            # as the outermost postfix of a statement RHS, so it is
            # handled by the statement emitter, never here.
            self._fail("`?` may only appear at the end of a statement "
                       "right-hand side (the emitter found it nested "
                       "inside an expression)")
        if isinstance(node, A.TryExpr):
            self._need_rt("tryResult")
            inner_t = self._type_of(node).params[0]
            inner = self.emit_expr(
                node.expr, 0,
                fn_target=inner_t if _is_fn(inner_t) else None)
            # The closure body needs ONE `try`: when the inner
            # expression already carries one (a leading `try`, or
            # a parenthesised `(try ...)` inside a binary
            # expression), adding another gives `try try ...`
            # and a "no calls to throwing functions occur within
            # 'try' expression" warning.
            if inner.startswith("try ") or "(try " in inner:
                return f"NewrRt.tryResult({{ {inner} }})", _PREC["primary"]
            return f"NewrRt.tryResult({{ try {inner} }})", _PREC["primary"]
        if isinstance(node, A.TCall):
            return self._emit_t_call(node)
        if isinstance(node, A.EmbedExpr):
            return self._emit_embed(node)
        if isinstance(node, (A.Member, A.Index, A.Call)):
            # Any optional link anywhere in the chain routes the
            # WHOLE chain through _emit_chain (D9) - including
            # trailing non-optional links (`a?.b.c`), which must
            # short-circuit too.
            if self._chain_has_optional(node):
                return self._emit_chain(node)
            if isinstance(node, A.Member):
                return self._emit_member(node, fn_target)
            if isinstance(node, A.Index):
                return self._emit_index(node)
            return self._emit_call(node)
        self._fail(f"internal error: cannot emit {type(node).__name__}")

    def _emit_lit(self, node: A.Lit) -> tuple[str, int]:
        value = node.value
        if value is True:
            return "true", _PREC["primary"]
        if value is False:
            return "false", _PREC["primary"]
        if value is None:
            return "nil", _PREC["primary"]
        if isinstance(value, int):
            # Int64.min has no positive literal in Swift
            # (`9223372036854775808` is a compile error); the
            # unary-minus path special-cases it, and a bare literal
            # that large is rejected by the checker first.
            if value > 9223372036854775807:
                self._fail(
                    "integer literal out of int64 range",
                    span=node.span)
            return f"{value}", _PREC["primary"]
        if isinstance(value, float):
            return _swift_float(value), _PREC["primary"]
        if isinstance(value, str):
            return _swift_str(value), _PREC["primary"]
        self._fail(f"internal error: cannot emit literal {value!r}")

    def _emit_name(self, node: A.Name,
                   fn_target: Type | None = None) -> tuple[str, int]:
        binding = self._lookup(node.name)
        if binding is not None:
            if binding.kind == "store":
                self._fail(f"a store (`{node.name}`) cannot be used "
                           "as a value", span=node.span)
            if binding.kind in ("module", "file-module"):
                self._fail(
                    f"module `{node.name}` has no value member "
                    f"`{node.name}`", span=node.span)
            if binding.kind in ("struct", "enum"):
                self._fail(
                    f"`{node.name}` is not a value - use a variant "
                    "or construct it", span=node.span)
            # A user fn as a value is the function itself (first-
            # class functions, SPEC §9.5); a local/param/handler
            # binding is its Swift name. A module-level fn used as a
            # value is a plain reference (`foo`) in the main file -
            # Swift top-level functions are first-class values.
            return binding.value, _PREC["primary"]
        if node.name in _BUILTIN_NAMES:
            return self._emit_builtin_value(node.name, fn_target)
        if node.name in ("math", "time", "random", "file", "env"):
            self._fail(
                f"module `{node.name}` has no value member `{node.name}`",
                span=node.span)
        if node.name == "discord":
            self._fail("module `discord` has no value member `discord`",
                       span=node.span)
        self._fail(f"cannot emit undefined name `{node.name}`",
                   span=node.span)

    def _emit_builtin_value(self, name: str,
                            fn_target: Type | None = None) -> tuple[str, int]:
        # First-class builtin values: `len`/`min`/`max` as a value
        # are small closures. Swift closures carry EXPLICIT
        # parameter types (from fn_target when the context provides
        # one, else the generic fallback), so they type-check
        # wherever they land. Overloaded runtime helpers
        # (round/range/ok/err) are wrapped in a closure too: the
        # call inside resolves the overload by argument type.
        def _param(i: int, fallback: str) -> str:
            if _is_fn(fn_target) and i < len(fn_target.params) - 1:
                p = fn_target.params[i]
                if p.name == "__unknown__":
                    # A bare builtin's type carries `__unknown__`
                    # params (the checker never resolves them
                    # without a call); fall back to the generic
                    # form instead of emitting `__unknown__`
                    # (type_model.newr, kt 74/75, 7 Nov).
                    return fallback
                return self._swift_boxed_type(p)
            return fallback

        if name == "len":
            self._need_rt("lenOf")
            pt = _param(0, "Any?")
            return (f"{{ (x: {pt}) throws -> Int64 in "
                    f"try NewrRt.lenOf(x) }}",
                    _PREC["primary"])
        if name == "min":
            # The parameter type comes from the context when known;
            # a bare `min` as a value has no known type, so the
            # closure takes Any? (the type a `let` declares for it)
            # and casts inside - otherwise the closure's concrete
            # parameter type cannot be assigned to the let's Any?
            # parameter type (Swift function types are invariant
            # in their parameters).
            pt = _param(0, "Any?")
            if pt == "String":
                self._need_rt("strCmp")
                body = "(NewrRt.strCmp(a, b) < 0 ? a : b)"
            elif pt == "Any?":
                body = ("((a as! Int64) < (b as! Int64) ? a : b)")
            else:
                body = "(a < b ? a : b)"
            return (f"{{ (a: {pt}, b: {pt}) throws -> {pt} in {body} }}",
                    _PREC["primary"])
        if name == "max":
            pt = _param(0, "Any?")
            if pt == "String":
                self._need_rt("strCmp")
                body = "(NewrRt.strCmp(a, b) < 0 ? b : a)"
            elif pt == "Any?":
                body = ("((a as! Int64) < (b as! Int64) ? b : a)")
            else:
                body = "(a < b ? b : a)"
            return (f"{{ (a: {pt}, b: {pt}) throws -> {pt} in {body} }}",
                    _PREC["primary"])
        if name == "abs":
            # int -> absLong, float -> abs; the context type
            # decides (the fallback is the int form). A bare `abs`
            # as a value takes Any? and casts inside (see `min`).
            if fn_target is not None and _is_fn(fn_target) and \
                    _is_float(fn_target.params[0]):
                return ("{ (x: Double) throws -> Double in Swift.abs(x) }",
                        _PREC["primary"])
            pt = _param(0, "Any?")
            self._need_rt("absLong")
            arg = "x" if pt == "Int64" else "x as! Int64"
            return (f"{{ (x: {pt}) throws -> Int64 in "
                    f"try NewrRt.absLong({arg}) }}",
                    _PREC["primary"])
        if name == "round":
            self._need_rt("roundHalfAway")
            pt = _param(0, "Any?")
            arg = "x" if pt == "Double" else "x as! Double"
            return (f"{{ (x: {pt}) throws -> Int64 in "
                    f"try NewrRt.roundHalfAway({arg}) }}",
                    _PREC["primary"])
        if name == "range":
            self._need_rt("range")
            pt = _param(0, "Any?")
            arg = "x" if pt == "Int64" else "x as! Int64"
            return (f"{{ (x: {pt}) throws -> [Int64] in "
                    f"try NewrRt.range({arg}) }}",
                    _PREC["primary"])
        if name == "set":
            return ("{ (xs: [Any?]) throws -> Set<AnyHashable> in "
                    "Set(xs.map { $0 as! AnyHashable }) }",
                    _PREC["primary"])
        if name == "ok":
            self._need_rt("ok")
            return ("{ (x: Any?) throws -> NewrRt.Result<Any?, "
                    "NewrRt.NewrError> in NewrRt.ok(x) }",
                    _PREC["primary"])
        if name == "err":
            self._need_rt("err")
            return ("{ (x: NewrRt.NewrError) throws -> "
                    "NewrRt.Result<Any?, NewrRt.NewrError> in "
                    "NewrRt.err(x) }",
                    _PREC["primary"])
        self._fail(f"builtin `{name}` is not a value")

    # ------------------------------------------------------------ interpolation

    def _emit_interp(self, node: A.Interp) -> tuple[str, int]:
        """A newr interpolation becomes Swift string concatenation
        (`"a" + x + "b"`): literal parts are string literals, each
        expression part renders through `_emit_interp_part`. Swift
        has no `String + Int64` overload, so every non-string part
        goes through `NewrRt.toStr` (unlike the Kotlin twin, where
        ints concatenate bare)."""
        parts: list[str] = []
        for part in node.parts:
            if part.text is not None:
                parts.append(_swift_str(part.text))
            else:
                parts.append(self._emit_interp_part(part.expr))
        if not parts:
            return '""', _PREC["primary"]
        # A `+` chain starting with a non-string operand would be
        # ARITHMETIC (`{x}{y}` -> `x + y`), not concatenation - so
        # an interpolation whose first part is an expression starts
        # with `"" + `. Every part here is a String already (str
        # parts are literals, the rest went through toStr), so the
        # chain is String + String throughout.
        if node.parts[0].text is None:
            parts.insert(0, '""')
        return " + ".join(parts), _PREC["add"]

    def _emit_interp_part(self, expr: A.Expr) -> str:
        """One `+ ...` field. Strs are bare; everything else goes
        through `NewrRt.toStr` (Python-repr semantics, P8):
        bools and floats render through it, ints too (Swift has no
        `String + Int64`), and so do lists, dicts, sets, Results,
        structs and enums. Handler bindings use their interp form
        (the mention / name form)."""
        if isinstance(expr, A.Name):
            binding = self._lookup(expr.name)
            if binding is not None and binding.interp is not None:
                form = binding.interp_form()
                if "_channelText" in form:
                    # The channel's mention form needs the helper.
                    self._used_channel_text = True
                return form
        t = self._type_of(expr)
        if _is_str(t) and not t.nullable:
            return self.emit_expr(expr, 0)
        self._need_rt("toStr")
        return f"NewrRt.toStr({self.emit_expr(expr, 0)})"

    # ------------------------------------------------------------ operators

    def _paren_leading_try(self, text: str) -> str:
        """Parenthesise an expression whose text starts with `try `.

        Swift forbids `try` to the right of a non-assignment
        operator (`a != try b()` is an error), so a throwing call
        used as the right operand of a binary operator must be
        wrapped: `(try b())`. A `try` at the START of an operand
        is fine (it marks the whole operator expression), so the
        left operand is left alone.
        """
        if text.startswith("try "):
            return f"({text})"
        return text

    def _text_may_throw(self, text: str) -> bool:
        """Whether emitted text contains a throwing call: a leading
        `try `, or a parenthesised `(try ...)` (the shape
        `_paren_leading_try` produces). Used by the `and`/`or`
        lowering, where the whole `&&`/`||` must be marked. A
        string literal containing `(try ` would false-positive
        (a spurious `try`, i.e. a warning, not an error); no
        conformance program does that.
        """
        return text.startswith("try ") or "(try " in text

    def _emit_binop(self, node: A.BinOp) -> tuple[str, int]:
        op = node.op
        if op == "??":
            left = self.emit_expr(node.left, 0)
            right = self.emit_expr(node.right, 0)
            self._need_rt("coalesce")
            return (f"try NewrRt.coalesce({left}, {{ {right} }})",
                    _PREC["primary"])
        if op in ("and", "or"):
            lt = self._type_of(node.left)
            if op == "or" and lt.nullable:
                # `T? or T` (SPEC §7.2): the default when the value
                # is absent. Swift `||` would also take the default
                # for a present-but-falsy value (0, ""), so it is
                # not the same - use coalesce.
                self._need_rt("coalesce")
                left = self.emit_expr(node.left, 0)
                right = self.emit_expr(node.right, 0)
                return (f"try NewrRt.coalesce({left}, {{ {right} }})",
                        _PREC["primary"])
            prec = _BINOP_PREC["&&" if op == "and" else "||"]
            left = self.emit_expr(node.left, prec)
            right = self.emit_expr(node.right, prec + 1)
            if self._text_may_throw(left) or self._text_may_throw(right):
                # `&&`/`||` are rethrows operators: the whole
                # expression must be marked with `try`, and a `try`
                # after `&&`/`||` is not allowed - so the `try`
                # goes at the front, and a leading `try` on an
                # operand is stripped (the front `try` covers it;
                # leaving it would put `try` after the operator).
                if left.startswith("try "):
                    left = left[4:]
                if right.startswith("try "):
                    right = right[4:]
                return (f"try {left} "
                        f"{'&&' if op == 'and' else '||'} {right}", prec)
            return f"{left} {'&&' if op == 'and' else '||'} {right}", prec
        if op == "in":
            rt = self._type_of(node.right)
            left = self.emit_expr(node.left, _BINOP_PREC["<"])
            if rt.name == "str":
                right = self.emit_expr(node.right, _BINOP_PREC["<"] + 1)
                return f"{right}.contains({left})", _PREC["primary"]
            if rt.name == "list":
                self._need_rt("listContains")
                right = self.emit_expr(node.right, _BINOP_PREC["<"] + 1)
                return (f"NewrRt.listContains({right}, {left})",
                        _PREC["primary"])
            if rt.name == "set":
                right = self.emit_expr(node.right, _BINOP_PREC["<"] + 1)
                return f"{right}.contains({left})", _PREC["primary"]
            if rt.name == "dict":
                right = self.emit_expr(node.right, _BINOP_PREC["<"] + 1)
                return f"{right}.contains({left})", _PREC["primary"]
            self._fail(
                f"cannot emit `in` for a {rt.name} (the checker should "
                "have rejected this)")
        if op in ("==", "!=", "<", "<=", ">", ">="):
            prec = _BINOP_PREC["==" if op == "==" else
                               "!=" if op == "!=" else op]
            lt = self._type_of(node.left)
            rt = self._type_of(node.right)
            left = self.emit_expr(node.left, prec)
            right = self.emit_expr(node.right, prec + 1)
            if op in ("==", "!="):
                if _needs_eq(lt) or _needs_eq(rt) or \
                        lt.name in self.structs or lt.name in self.enums or \
                        rt.name in self.structs or rt.name in self.enums:
                    # Structural equality (K6, Swift twin): `eq` is
                    # deep for Results and Dicts, and treats `nil`
                    # as equal only to `nil` - exactly newr's `==`
                    # for nullable values too. Swift `==` is
                    # structural for lists/sets/structs/enums, so
                    # those do NOT need `eq` (unlike the Kotlin
                    # twin) - but Result and Dict do.
                    if _needs_eq(lt) or _needs_eq(rt):
                        self._need_rt("eq")
                        expr = f"NewrRt.eq({left}, {right})"
                        if op == "!=":
                            expr = f"!{expr}"
                        return expr, _PREC["primary"]
                    # Struct/enum `==` is synthesized by Swift
                    # (Equatable) - bare `==` is correct.
                    jsop = "==" if op == "==" else "!="
                    return (f"{left} {jsop} "
                            f"{self._paren_leading_try(right)}", prec)
                # `==` on optionals: Swift allows `Optional == T`
                # and `Optional == Optional` directly, and `==` on
                # Strings is value equality - bare `==` is correct
                # for primitives, strings, errors and functions.
                jsop = "==" if op == "==" else "!="
                return (f"{left} {jsop} "
                        f"{self._paren_leading_try(right)}", prec)
            # Ordering: strings compare by Unicode code point
            # (NewrRt.strCmp); Swift's String comparison is by
            # extended grapheme cluster and orders differently for
            # some astral characters (the Kotlin twin's L10, same
            # trap here). Numbers compare bare.
            if _is_str(lt) or _is_str(rt):
                self._need_rt("strCmp")
                cmp = {"<": "< 0", "<=": "<= 0", ">": "> 0",
                       ">=": ">= 0"}[op]
                return f"(NewrRt.strCmp({left}, {right}) {cmp})", prec
            jsop = {"<": "<", "<=": "<=", ">": ">", ">=": ">="}[op]
            return (f"{left} {jsop} "
                    f"{self._paren_leading_try(right)}", prec)
        # Arithmetic: the result type decides checked vs bare.
        result = self._type_of(node)
        prec = _BINOP_PREC[op]
        if op == "**":
            left = self.emit_expr(node.left, prec + 1)
            right = self.emit_expr(node.right, prec)
        else:
            left = self.emit_expr(node.left, prec)
            right = self.emit_expr(node.right, prec + 1)
        if _is_int(result):
            helper = {"+": "add", "-": "sub", "*": "mul", "/": "tdiv",
                      "%": "tmod", "**": "powInt"}[op]
            self._need_rt(helper)
            return f"try NewrRt.{helper}({left}, {right})", _PREC["primary"]
        if op == "%" and _is_float(result):
            self._need_rt("fmod")
            return f"try NewrRt.fmod({left}, {right})", _PREC["primary"]
        if op == "/" and _is_float(result):
            # P6: float /0 is an error (Swift `/` would give
            # Infinity).
            self._need_rt("fdiv")
            return f"try NewrRt.fdiv({left}, {right})", _PREC["primary"]
        if op == "**" and _is_float(result):
            self._need_rt("powFloat")
            return f"try NewrRt.powFloat({left}, {right})", _PREC["primary"]
        if op == "*" and _is_str(result):
            # `str * int` / `int * str`: repetition. Swift's
            # `String(repeating:count:)` is the stdlib spelling
            # (the Kotlin twin has a latent gap here - its
            # fallthrough emits invalid Java for this case; the
            # conformance corpus never exercises it).
            lt = self._type_of(node.left)
            if _is_str(lt):
                return (f"String(repeating: {left}, "
                        f"count: Int({right}))", prec)
            return (f"String(repeating: {right}, "
                    f"count: Int({left}))", prec)
        return (f"{left} {op} "
                f"{self._paren_leading_try(right)}", prec)

    def _emit_unary(self, node: A.UnaryOp) -> tuple[str, int]:
        if node.op == "not":
            # Swift `!` binds tighter than newr's `not` (which is
            # looser than `==`): `!a == b` is `(!a) == b` in Swift.
            # Parenthesise any operand that is not a primary, so
            # `not a == b` reads `!(a == b)` as newr reads it.
            # A throwing operand is parenthesised too: `!try f()`
            # is a syntax error (`try` may not follow `!`).
            text, prec = self._emit_expr(node.operand)
            if text.startswith("try "):
                return f"!({text})", _PREC["primary"]
            if prec < _PREC["primary"]:
                return f"!({text})", _PREC["primary"]
            return f"!{text}", _PREC["unary"]
        # `-`: the operand binds at `**` level (the newr trap:
        # `-a + b` is `-(a + b)`).
        # D19: the int64 minimum is written `-9223372036854775808`
        # in newr. Its positive magnitude is out of int64 range, so
        # the checker leaves the literal's own type unset - the
        # plain `neg(...)` form would also be wrong (it would check
        # the out-of-range literal first). Emit the minimum directly.
        if isinstance(node.operand, A.Lit) and \
                node.operand.value == 9223372036854775808:
            return "Int64.min", _PREC["unary"]
        t = self._type_of(node.operand)
        if _is_int(t):
            self._need_rt("neg")
            return f"try NewrRt.neg({self.emit_expr(node.operand, 0)})", \
                _PREC["primary"]
        operand = self.emit_expr(node.operand, _PREC["pow"])
        # Swift traps: `--x` is not an operator in Swift, but a
        # `**` operand or a unary operand still needs parens
        # (`-(powInt(a, 2))`, `-(-x)`). A throwing operand is
        # parenthesised too: `-try f()` is a syntax error.
        if (isinstance(node.operand, A.BinOp) and node.operand.op == "**") \
                or isinstance(node.operand, A.UnaryOp) \
                or operand.startswith("try "):
            return f"-({operand})", _PREC["primary"]
        return f"-{operand}", _PREC["unary"]

    # ------------------------------------------------------------ calls

    def _emit_call(self, node: A.Call) -> tuple[str, int]:
        func = node.func
        if isinstance(func, A.Name):
            return self._emit_name_call(func.name, node)
        if isinstance(func, A.Member):
            obj = func.obj
            if isinstance(obj, A.Name):
                binding = self._lookup(obj.name)
                if binding is not None and binding.kind in (
                        "module", "file-module"):
                    return self._emit_module_call(node, binding)
                if binding is None and (obj.name in MODULES
                                       or obj.name in ("db", "http", "json",
                                                      "ui")):
                    # A named module used without an import
                    # (N-09/N-10): the name is both the real module
                    # and the reference.
                    fake = _Binding(swift=obj.name, kind="module",
                                    module=obj.name)
                    return self._emit_module_call(node, fake)
                if binding is not None and binding.kind == "store":
                    return self._emit_store_call(node, binding)
                if obj.name == "log" and func.name in ("info", "warn",
                                                       "error"):
                    return self._emit_log_call(func.name, node)
                if binding is not None and binding.kind == "enum":
                    return self._emit_enum_call(obj.name, func.name, node)
            # §20: qualified imported fielded-variant construction,
            # `m_helper.Shape.Circle(radius: 1.5)` - the declaration
            # comes from the imported module, for field reordering.
            imported = self._imported_enum(func)
            if imported is not None:
                ref, enum_name, variant, decl = imported
                return self._emit_enum_call(enum_name, variant, node,
                                            decl=decl, ref=ref)
            return self._emit_method_call(node, func)
        # A call on an arbitrary expression (a lambda, a call result):
        # the callee's fn type is always throwing, so the call takes
        # `try`.
        ftype = self._type_of(func)
        f = self.emit_expr(func, _PREC["primary"],
                           fn_target=ftype if _is_fn(ftype) else None)
        args = [self.emit_expr(a, 0) for a in node.args]
        return f"try {f}({', '.join(args)})", _PREC["primary"]

    def _emit_name_call(self, name: str,
                        node: A.Call) -> tuple[str, int]:
        if node.kwargs and name not in self.structs:
            self._fail(f"`{name}` takes no named arguments")
        if name == "print":
            return self._emit_print(node)
        if name == "input":
            if self._is_bot:
                self.warnings.append(
                    "input() in a bot program blocks on stdin - bots "
                    "have no stdin (D21)")
            self._need_rt("input")
            args = [self.emit_expr(a, 0) for a in node.args]
            return f"try NewrRt.input({', '.join(args)})", _PREC["primary"]
        if name == "len":
            return self._emit_builtin_call(node, None)
        if name in ("str", "int", "float", "bool"):
            return self._emit_conversion(node)
        if name in ("min", "max"):
            return self._emit_builtin_call(node, None)
        if name == "abs":
            return self._emit_builtin_call(node, None)
        if name == "round":
            self._need_rt("roundHalfAway")
            args = [self.emit_expr(a, 0) for a in node.args]
            return f"try NewrRt.roundHalfAway({', '.join(args)})", \
                _PREC["primary"]
        if name == "range":
            self._need_rt("range")
            args = [self.emit_expr(a, 0) for a in node.args]
            return f"try NewrRt.range({', '.join(args)})", _PREC["primary"]
        if name == "set":
            arg = self.emit_expr(node.args[0], 0)
            return f"Set({arg})", _PREC["primary"]
        if name == "ok":
            self._need_rt("ok")
            # No explicit specialization: Swift cannot explicitly
            # specialize a static method (`NewrRt.ok<Int64>(...)`
            # is ignored with a warning), and T is inferred from
            # the value argument - or from the context for ok(nil).
            return (f"NewrRt.ok({self.emit_expr(node.args[0], 0)})",
                    _PREC["primary"])
        if name == "err":
            self._need_rt("err")
            # T appears only in err's return type, so it cannot
            # be inferred from the argument - and Swift cannot
            # explicitly specialize a static method. The `as`
            # cast pins T to the call's static type.
            cast = self._swift_boxed_type(self._type_of(node))
            return (f"(NewrRt.err({self.emit_expr(node.args[0], 0)}) "
                    f"as {cast})",
                    _PREC["primary"])
        binding = self._lookup(name)
        if binding is not None and binding.kind == "struct":
            # Struct construction: Swift has no kwargs, so keyword
            # arguments are reordered into declared field order
            # (the checker already validated names and types).
            # Swift structs get a memberwise initializer for free -
            # but the parameter labels are the field names, so the
            # call uses `field: value` labels (clearer than
            # positional, and identical to the newr source).
            decl = self.structs.get(name)
            if decl is None:
                self._fail(f"internal error: unknown struct `{name}`")
            order = [f.name for f in decl.fields]
            values: dict[str, str] = {}
            for a, f in zip(node.args, order):
                values[f] = self.emit_expr(a, 0)
            for kname, value, _span in node.kwargs:
                values[kname] = self.emit_expr(value, 0)
            parts = [f"{self._mangle(f)}: {values[f]}"
                     for f in order if f in values]
            if len(parts) != len(order):
                self._fail(
                    f"internal error: missing field in `{name}` "
                    "construction")
            return (f"{binding.swift}({', '.join(parts)})",
                    _PREC["primary"])
        if binding is not None:
            if binding.kind != "fn" and _is_fn(binding.type):
                # A fn VALUE (a local, parameter or top-level let
                # holding a lambda or another fn): invoke it. Every
                # newr fn type is throwing, so the call takes `try`
                # (conformance fn_as_value, fn_lambda_block,
                # fn_lambda_capture, method_as_value).
                args = [self.emit_expr(a, 0) for a in node.args]
                return (f"try {binding.swift}({', '.join(args)})",
                        _PREC["primary"])
            args = [self.emit_expr(a, 0) for a in node.args]
            kwargs = self._emit_kwargs(node, binding)
            # A declared fn is a throwing Swift function.
            return (f"try {binding.swift}({', '.join(args + kwargs)})",
                    _PREC["primary"])
        self._fail(f"unknown function `{name}`")

    def _emit_kwargs(self, node: A.Call, binding: _Binding) -> list[str]:
        """Keyword arguments for a user-fn call: Swift has no kwargs
        in the newr sense, so they are reordered into position (the
        checker already validated names and types)."""
        if not node.kwargs:
            return []
        fn = self.fns_by_swift.get(binding.swift)
        if fn is None:
            self._fail(
                "internal error: cannot find fn "
                f"`{binding.swift}` for keyword arguments")
        order = [p.name for p in fn.params]
        values: list[str] = [""] * len(order)
        for kname, value, _span in node.kwargs:
            idx = order.index(kname)
            values[idx] = self.emit_expr(value, 0)
        if any(v == "" for v in values):
            self._fail(
                "internal error: missing keyword argument in call")
        return values

    def _emit_print(self, node: A.Call) -> tuple[str, int]:
        """`print` renders every argument with `toStr` (P8) - the
        runtime `print` helper does that mapping internally, so the
        emitted call is bare. A `?` argument propagates first (the
        temp + early return are hoisted before the statement, D7).
        When every argument is already a Swift string (or there are
        no arguments), `print` prints them exactly as the runtime
        helper would (space-separated, no formatting), so no runtime
        import is needed for a plain `print "..."`. Multiple string
        arguments are joined with `" "`."""
        parts = []
        all_str = True
        for arg in node.args:
            if isinstance(arg, A.Propagate):
                parts.append(self._propagate_unwrapped(arg))
                all_str = False
                continue
            # An untyped argument (a checker gap: a call to a bare
            # `abs` as a value has no type, because its return is
            # int-or-float) is treated as not-a-string, so the print
            # goes through the runtime helper, which renders any
            # value via toStr.
            t = self._type_or_none(arg)
            if t is None or not _is_str(t):
                all_str = False
            parts.append(self.emit_expr(arg, 0))
        if all_str:
            if not parts:
                return "print()", _PREC["primary"]
            joined = ' + " " + '.join(parts)
            return (f"print({joined})",
                    _PREC["primary"])
        self._need_rt("print")
        return f"NewrRt.print({', '.join(parts)})", _PREC["primary"]

    def _emit_builtin_call(self, node: A.Call,
                           binding: _Binding | None) -> tuple[str, int]:
        name = node.func.name if isinstance(node.func, A.Name) else None
        args = node.args
        if name == "len":
            t = self._type_of(args[0])
            arg = self.emit_expr(args[0], 0)
            # `len` returns an int (Int64). A str's length is its
            # code-point count (P5), not its UTF-16 length.
            if t.name == "str":
                self._need_rt("chars")
                return f"Int64(NewrRt.chars({arg}).count)", \
                    _PREC["primary"]
            if t.name in ("list", "dict", "set"):
                return f"Int64({arg}.count)", _PREC["primary"]
            return f"Int64({arg}.count)", _PREC["primary"]
        if name == "min":
            a = self.emit_expr(args[0], 0)
            b = self.emit_expr(args[1], 0)
            t = self._type_of(args[0])
            if _is_str(t):
                self._need_rt("strCmp")
                return (f"(NewrRt.strCmp({a}, {b}) < 0 ? {a} : {b})",
                        _PREC["primary"])
            return f"({a} < {b} ? {a} : {b})", _PREC["primary"]
        if name == "max":
            a = self.emit_expr(args[0], 0)
            b = self.emit_expr(args[1], 0)
            t = self._type_of(args[0])
            if _is_str(t):
                self._need_rt("strCmp")
                return (f"(NewrRt.strCmp({a}, {b}) < 0 ? {b} : {a})",
                        _PREC["primary"])
            return f"({a} < {b} ? {b} : {a})", _PREC["primary"]
        if name == "abs":
            t = self._type_of(args[0])
            arg = self.emit_expr(args[0], 0)
            if _is_int(t):
                self._need_rt("absLong")
                return f"try NewrRt.absLong({arg})", _PREC["primary"]
            return f"Swift.abs({arg})", _PREC["primary"]
        self._fail(f"internal error: cannot emit builtin `{name}`")

    def _emit_conversion(self, node: A.Call) -> tuple[str, int]:
        name = node.func.name  # str | int | float | bool
        arg = node.args[0]
        t = self._type_of(arg)
        text = self.emit_expr(arg, 0)
        if name == "str":
            # A nullable str's runtime value is nil when absent -
            # bare rendering would print "nil", not newr's "none"
            # (P8), so nullable values go through toStr.
            if _is_str(t) and not t.nullable:
                return text, _PREC["primary"]
            self._need_rt("toStr")
            return f"NewrRt.toStr({text})", _PREC["primary"]
        if name == "int":
            if _is_int(t):
                return text, _PREC["primary"]
            # float (truncation), str (parsing), bool (0/1) - all
            # through toInt, which returns an Int64 in every case.
            self._need_rt("toInt")
            return f"try NewrRt.toInt({text})", _PREC["primary"]
        if name == "float":
            if _is_float(t):
                return text, _PREC["primary"]
            if _is_str(t):
                self._need_rt("toFloat")
                return f"try NewrRt.toFloat({text})", _PREC["primary"]
            if _is_int(t):
                return f"Double({text})", _PREC["primary"]
            return f"({text} ? 1.0 : 0.0)", _PREC["primary"]  # bool
        # bool
        if _is_bool(t):
            return text, _PREC["primary"]
        if _is_str(t):
            self._need_rt("toBool")
            return f"try NewrRt.toBool({text})", _PREC["primary"]
        if _is_int(t):
            return f"({text} != 0)", _PREC["primary"]
        return f"({text} != 0.0)", _PREC["primary"]  # float

    def _emit_enum_call(self, enum_name: str, variant: str,
                        node: A.Call, decl=None,
                        ref: str | None = None) -> tuple[str, int]:
        """`Shape.Circle(radius: 1.5)` -> the variant construction;
        a bare variant is the enum case itself (`Color.red`). Swift
        enums take labeled associated values, so keyword arguments
        are reordered into declared field order (the checker already
        validated them). `decl` / `ref` serve the §20 qualified
        imported form (`m_helper.Shape.Circle(...)`): the
        declaration comes from the imported module and the type
        lives under the module reference; the local form takes both
        from this file."""
        prefix = (f"{ref}." if ref else "") + self._mangle(enum_name)
        decl = decl if decl is not None else self.enums.get(enum_name)
        if decl is not None:
            fields = []
            for var in decl.variants:
                if var.name == variant:
                    fields = [f.name for f in var.fields]
                    break
            if not fields:
                # A bare variant (no fields): the enum case.
                return f"{prefix}.{self._mangle(variant)}", \
                    _PREC["primary"]
            values: dict[str, str] = {}
            for a, f in zip(node.args, fields):
                values[f] = self.emit_expr(a, 0)
            for kname, value, _span in node.kwargs:
                values[kname] = self.emit_expr(value, 0)
            parts = [f"{self._mangle(f)}: {values[f]}"
                     for f in fields if f in values]
            return (f"{prefix}.{self._mangle(variant)}"
                    f"({', '.join(parts)})", _PREC["primary"])
        args = [self.emit_expr(a, 0) for a in node.args]
        return (f"{prefix}.{self._mangle(variant)}"
                f"({', '.join(args)})", _PREC["primary"])

    def _emit_log_call(self, level: str, node: A.Call) -> tuple[str, int]:
        """`log.info/warn/error(msg)` (P10, the Swift twin of the
        Kotlin twin): info -> stdout, warn/error -> stderr, no
        timestamp."""
        msg = self.emit_expr(node.args[0], 0)
        if level == "info":
            return f"print({msg})", _PREC["primary"]
        self._need_rt("printErr")
        return f"NewrRt.printErr({msg})", _PREC["primary"]

    def _file_module_class(self, binding: _Binding) -> str:
        """The Swift namespace name for a file-module import: the
        file STEM capitalized (`_swift_module_name`), not the
        import alias and not the bare stem (K1 - one namespace
        enum per file, named after the stem). For
        `import "h_fn.newr" as h` the namespace is `H_fn`, so every
        reference to the module must use that name; using the alias
        emits `h.…` against a namespace named `H_fn` and does not
        compile, and using the bare stem emits `h_fn.…` against
        the same namespace and does not compile either."""
        if binding.kind == "file-module":
            stem = self.imported_modules.get(binding.swift, binding.swift)
            return _swift_module_name(stem)
        return binding.swift

    def _imported_enum(self, node: A.Member):
        """A qualified imported enum member, `module.Enum.Variant`.

        Returns (ref, enum_name, variant, decl) when the chain is
        exactly that shape, the inner name is an enum declared in
        the imported module, else None. The decl check matters: a
        struct-typed top-level let accessed the same way
        (`m_helper.SomeLet.field`) is NOT an enum member and must
        fall through to the ordinary typed-member path. The decl is
        returned too, so a fielded-variant call can reorder its
        keyword arguments into declared field order (Swift enums
        take labeled associated values)."""
        obj = node.obj
        if not isinstance(obj, A.Member) or not isinstance(obj.obj, A.Name):
            return None
        binding = self._lookup(obj.obj.name)
        if binding is None or binding.kind != "file-module":
            return None
        sub = self.program.modules.get(binding.swift)
        if sub is None:
            return None
        decl = next((e for e in sub.enums if e.name == obj.name), None)
        if decl is None:
            return None
        return (self._file_module_class(binding), obj.name, node.name,
                decl)

    def _enum_field_access(self, expr_text: str, enum_name: str,
                           field_name: str, field_type: Type | None) -> str:
        """`expr.field` for an enum field. Swift enums with
        associated values have no stored properties on the enum
        itself, so the field is read by switching on the value:
        the variant that declares the field yields it, every
        other variant yields the field type's default (the
        Kotlin twin's union-field default, spelled as a switch).
        When variants disagree on the field's type the union
        field is Any?, so the switch result is cast to the
        field's declared type. When no default exists (a
        struct/enum/fn field) the other variants trap instead -
        the checker guarantees the variant declares the field on
        every path that reaches the access, so the trap is
        unreachable in a checked program."""
        decl = self._find_enum_decl(enum_name)
        if decl is not None and field_type is not None:
            union = self._enum_union_fields(decl)
            utype = union.get(field_name)
            # The switch expression: one case per variant that
            # declares the field (all associated values bound, `_`
            # for the rest - a partial pattern does not compile),
            # a default for the rest.
            cases = []
            for var in decl.variants:
                if not any(f.name == field_name for f in var.fields):
                    continue
                pats = []
                for f in var.fields:
                    if f.name == field_name:
                        pats.append(f"let {self._mangle(f.name)}")
                    else:
                        pats.append("_")
                cases.append(
                    f"case .{self._mangle(var.name)}"
                    f"({', '.join(pats)}): "
                    f"return {self._mangle(field_name)}")
            if utype is not None and utype.name == "object":
                default = "nil"
                body = "; ".join(cases + [f"default: return {default}"])
                return (f"(({{ () -> Any? in switch {expr_text} {{ "
                        f"{body} }} }}()) as! "
                        f"{self._swift_boxed_type(field_type)})")
            if not field_type.nullable:
                default = self._swift_default(field_type)
                if default is None:
                    default = (f'fatalError("enum field '
                              f"`{field_name}` of `{enum_name}` "
                              "accessed on a variant that does not "
                              'declare it")')
                body = "; ".join(cases + [f"default: return {default}"])
                return (f"({{ () -> "
                        f"{self._swift_boxed_type(field_type)} in "
                        f"switch {expr_text} {{ {body} }} }}())")
        return f"{expr_text}.{self._mangle(field_name)}"

    # ------------------------------------------------------------ members

    def _emit_member(self, node: A.Member,
                     fn_target: Type | None = None) -> tuple[str, int]:
        obj = node.obj
        if isinstance(obj, A.Name):
            binding = self._lookup(obj.name)
            if binding is not None:
                if binding.kind in ("module", "file-module"):
                    return self._emit_module_member(node, binding)
                if binding.kind == "enum":
                    return self._emit_enum_variant(node, binding)
                if binding.kind == "struct":
                    self._fail(
                        f"struct `{obj.name}` is not a value - construct it",
                        span=node.span)
                if binding.kind == "store":
                    self._fail(
                        f"store `{obj.name}` is not a value - use its "
                        "economy functions", span=node.span)
                if binding.kind == "fn":
                    self._fail(
                        f"function `{obj.name}` is not a value - call it",
                        span=node.span)
            if obj.name in MODULES or obj.name in ("db", "http", "json",
                                                  "ui"):
                # A named module used without an import: the name is
                # both the real module and the reference.
                fake = _Binding(swift=obj.name, kind="module",
                                module=obj.name)
                return self._emit_module_member(node, fake)
        # §20: qualified imported enum member, `m_helper.Shade.Red`.
        imported = self._imported_enum(node)
        if imported is not None:
            ref, enum_name, variant, _decl = imported
            return (f"{ref}.{self._mangle(enum_name)}."
                    f"{self._mangle(variant)}", _PREC["primary"])
        obj_type = self._type_of(obj)
        t = self._type_of(node)
        # The newr `error` type has exactly two fields (checker
        # ERROR_FIELDS): message (str) and code (str?). The Swift
        # NewrError keeps both as stored properties, so both read
        # directly.
        if obj_type.name == "error":
            obj_text = self.emit_expr(obj, _PREC["primary"])
            return f"{obj_text}.{self._mangle(node.name)}", \
                _PREC["primary"]
        # §16 (hole 2): a method used as a value is a closure, not
        # a stored property - an Int64 has no `is_some`, an Array
        # has no `len`. A real struct field stays a plain property.
        if t.name == "fn" and not self._is_plain_field(obj_type,
                                                       node.name):
            sig = self._method_value_sig(obj_type, node.name)
            if sig is not None:
                return self._emit_method_value(node, obj_type, sig,
                                               fn_target)
        obj_text = self.emit_expr(obj, _PREC["primary"])
        # An enum field whose variants disagree on the type reads
        # through the union field - the switch lowering casts to
        # the declared type.
        if self._find_enum_decl(obj_type.name) is not None:
            return (self._enum_field_access(obj_text, obj_type.name,
                                           node.name, t),
                    _PREC["primary"])
        return f"{obj_text}.{self._mangle(node.name)}", _PREC["primary"]

    def _emit_math_member(self, node: A.Member) -> tuple[str, int]:
        if node.name in ("pi", "e"):
            # Swift has no `Double.e`; the literal is the
            # correctly-rounded double for e. The `as Double`
            # matters: a bare `2.718281828459045` in a comparison
            # against another literal is ambiguous (Foundation's
            # NSNumber/Decimal `<` compete with Double's), while
            # `Double.pi` is already typed.
            return ("Double.pi" if node.name == "pi"
                    else "(2.718281828459045 as Double)",
                    _PREC["primary"])
        self._fail(f"math has no member `{node.name}`")

    def _emit_enum_variant(self, node: A.Member,
                           binding: _Binding) -> tuple[str, int]:
        prefix = ((binding.module + ".") if binding.module else "") + \
            binding.swift
        return f"{prefix}.{self._mangle(node.name)}", _PREC["primary"]

    def _method_receiver_mapping(self, recv_type: Type) -> dict:
        """Type-argument mapping for a method table lookup, mirroring
        the checker's `_receiver_mapping`."""
        if recv_type.name == "list" and recv_type.params:
            return {"T": recv_type.params[0]}
        if recv_type.name == "set" and recv_type.params:
            return {"T": recv_type.params[0]}
        if recv_type.name == "dict" and len(recv_type.params) == 2:
            return {"K": recv_type.params[0], "V": recv_type.params[1]}
        if recv_type.name == "Result" and len(recv_type.params) == 2:
            return {"T": recv_type.params[0], "E": recv_type.params[1]}
        return {}

    def _subst_method_spec(self, spec, mapping: dict):
        """Substitute a METHODS-table spec (a Type, or a "T"/"K"/"V"
        string) with the receiver's type arguments. Returns None
        for the unrepresentable specs ("any", "lenable", "...")."""
        if isinstance(spec, str):
            if spec in mapping:
                return mapping[spec]
            return None
        if isinstance(spec, Type):
            if spec.name in mapping and not spec.params:
                return mapping[spec.name]
            params = tuple(self._subst_method_spec(p, mapping)
                           for p in spec.params)
            if any(p is None for p in params):
                return None
            return Type(spec.name, params, nullable=spec.nullable)
        return None

    def _method_value_sig(self, recv_type: Type, name: str):
        """`(params, ret)` for a method of `recv_type`, or None.

        Mirrors the checker's METHODS tables with the receiver's
        type arguments substituted. A nullable method's "T" is the
        receiver's inner type; a method found only in the nullable
        table on a NON-nullable receiver is a rebased `?.` method
        inside an `optChain` closure (D38) - the receiver is proven
        non-none there, so "T" is the receiver itself."""
        table = None
        mapping: dict = {}
        if recv_type.nullable and name in METHODS.get("nullable", {}):
            table = METHODS["nullable"]
            mapping = {"T": Type(recv_type.name,
                                 params=recv_type.params,
                                 nullable=False)}
        elif recv_type.name in METHODS \
                and name in METHODS[recv_type.name]:
            table = METHODS[recv_type.name]
            mapping = self._method_receiver_mapping(recv_type)
        elif name in METHODS.get("nullable", {}):
            table = METHODS["nullable"]
            mapping = {"T": recv_type}
        if table is None:
            return None
        sig = table[name]
        params = [self._subst_method_spec(p, mapping)
                  for p in sig.get("params", [])]
        ret = self._subst_method_spec(sig.get("return"), mapping)
        return params, ret

    def _is_plain_field(self, recv_type: Type, name: str) -> bool:
        """True when `name` is a real field of `recv_type` (a struct
        field) - a plain property access, never a method value.
        Provider/entity types have no tables here, so they report
        False and the method-signature lookup decides."""
        decl = self.structs.get(recv_type.name)
        if decl is not None:
            return any(f.name == name for f in decl.fields)
        return False

    def _emit_method_value(self, node: A.Member, obj_type: Type,
                           sig, fn_target: Type | None = None) -> tuple[str, int]:
        """A method used as a value (§16, hole 2): a closure taking
        the method's parameters, capturing the receiver by value
        (D10). The receiver is snapshotted into a hoisted `let`
        local (so the receiver expression is evaluated once, when
        the closure is created, never again at call time), and the
        closure body is the ordinary method call on the snapshot.
        Swift closures carry explicit parameter types, so no cast
        is needed; a body that needs hoists becomes a hoisted
        closure `let` (whose `return` behaves like the Kotlin
        block-body lambda's)."""
        params, ret = sig
        obj_text = self.emit_expr(node.obj, 0)
        snap_name = self._new_temp_name()
        snap_type = self._swift_type(obj_type)
        self._hoists_add([f"let {snap_name}: {snap_type} = {obj_text}"])
        self._push_scope()
        arg_bindings = []
        arg_nodes = []
        for i, ptype in enumerate(params):
            b = self._bind_fresh(f"_a{i}", type=ptype, kind="param")
            arg_bindings.append(b)
            arg_nodes.append(A.Name(span=node.span, name=f"_a{i}",
                                    expr_type=ptype))
        recv_binding = _Binding(swift=snap_name, type=obj_type,
                                kind="param")
        self._scopes[-1]["_r"] = recv_binding
        recv_name = A.Name(span=node.span, name="_r",
                           expr_type=obj_type)
        member = A.Member(span=node.span, obj=recv_name,
                          name=node.name, optional=False,
                          expr_type=self._type_of(node))
        call = A.Call(span=node.span, func=member, args=arg_nodes,
                      kwargs=[], expr_type=ret)
        body, hoists = self._emit_expr_with_hoists(call)
        self._pop_scope()
        arg_text = ", ".join(
            f"{b.swift}: {self._swift_type(pt)}"
            for b, pt in zip(arg_bindings, params))
        ret_text = self._swift_type(ret) if ret is not None else "Void?"
        if hoists:
            # A hoisted block-body closure: the hoisted let's
            # initializer is the closure, and the hoists run inside
            # the closure body at call time.
            name = self._new_lambda_name()
            lines = [f"let {name}: ({', '.join(self._swift_type(p) for p in params)}) throws -> {ret_text} = "
                     f"{{ ({arg_text}) throws -> {ret_text} in"]
            for h in hoists:
                lines.append("  " + h)
            lines.append(f"  return {body}")
            lines.append("}")
            self._hoists_add(lines)
            return name, _PREC["primary"]
        return (f"{{ ({arg_text}) throws -> {ret_text} in {body} }}",
                _PREC["primary"])

    def _hoists_add(self, lines: list[str]):
        if self._hoists is not None:
            self._hoists.append(lines)

    def _emit_expr_with_hoists(self, expr: A.Expr) -> tuple[str, list[str]]:
        """Emit an expression, collecting any hoists it produces
        (hoisted closure lets) and returning them separately."""
        saved = self._hoists
        self._hoists = []
        text, _prec = self._emit_expr(expr)
        hoists = self._hoists
        self._hoists = saved
        flat: list[str] = []
        for lines in hoists:
            flat.extend(lines)
        return text, flat

    # ------------------------------------------------------------ method calls

    def _emit_method_call(self, node: A.Call, func: A.Member) -> tuple[str, int]:
        """Method calls, mirroring the Kotlin emitter's tables
        exactly (SPEC §12 + METHODS in compiler/modules.py). Only
        the methods the checker allows are reachable here."""
        obj = func.obj
        obj_type = self._type_of(obj)
        if node.kwargs:
            self._fail(f"method `.{func.name}` takes no named arguments")
        args = [self.emit_expr(a, 0) for a in node.args]
        obj_text = self.emit_expr(obj, _PREC["primary"])
        name = func.name
        if obj_type.nullable:
            # Nullable methods only (is_some / is_none / unwrap). A
            # `?.` call on a nullable was handled by the chain
            # collector, so func.optional is False here.
            if name == "is_some":
                return f"({obj_text} != nil)", _PREC["primary"]
            if name == "is_none":
                return f"({obj_text} == nil)", _PREC["primary"]
            if name == "unwrap":
                self._need_rt("unwrapOpt")
                return f"try NewrRt.unwrapOpt({obj_text})", \
                    _PREC["primary"]
            self._fail(f"`{obj_type}` has no method `{name}`")
        tname = obj_type.name
        if tname == "str":
            if name == "upper":
                return f"{obj_text}.uppercased()", _PREC["primary"]
            if name == "lower":
                return f"{obj_text}.lowercased()", _PREC["primary"]
            if name == "strip":
                # Python's str.strip() removes Unicode whitespace;
                # Swift's trimmingCharacters(in: .whitespaces)
                # does the same (unlike Java's trim(), which only
                # removes <= U+0020).
                return (f"{obj_text}.trimmingCharacters(in: "
                        f".whitespaces)", _PREC["primary"])
            if name == "split":
                self._need_rt("splitStr")
                return f"NewrRt.splitStr({obj_text}, {args[0]})", \
                    _PREC["primary"]
            if name == "join":
                # newr `"sep".join(parts)` - Swift joins the LIST
                # with the separator.
                return f"{args[0]}.joined(separator: {obj_text})", \
                    _PREC["primary"]
            if name == "contains":
                return f"{obj_text}.contains({args[0]})", _PREC["primary"]
            if name == "starts_with":
                return f"{obj_text}.hasPrefix({args[0]})", _PREC["primary"]
            if name == "ends_with":
                return f"{obj_text}.hasSuffix({args[0]})", _PREC["primary"]
            if name == "chars":
                # SPEC pin P5: code points, not UTF-16 code units.
                self._need_rt("chars")
                return f"NewrRt.chars({obj_text})", _PREC["primary"]
        elif tname == "list":
            if name == "append":
                return f"{obj_text}.append({args[0]})", _PREC["primary"]
            if name == "contains":
                self._need_rt("listContains")
                return f"NewrRt.listContains({obj_text}, {args[0]})", \
                    _PREC["primary"]
            if name == "get":
                # listGet is generic over the element type, so no
                # cast is needed (unlike the Kotlin twin, whose
                # runtime is untyped for lists). The checker
                # guarantees two arguments (index, default); a
                # one-argument `list.get` is rejected there.
                self._need_rt("listGet")
                return (f"NewrRt.listGet({obj_text}, {args[0]}, "
                        f"{args[1]})", _PREC["primary"])
            if name == "len":
                return f"Int64({obj_text}.count)", _PREC["primary"]
        elif tname == "dict":
            if name == "keys":
                return f"{obj_text}.keys", _PREC["primary"]
            if name == "get":
                if len(args) == 2:
                    return (f"{obj_text}.get({args[0]}, default: "
                            f"{args[1]})", _PREC["primary"])
                return f"{obj_text}.get({args[0]})", _PREC["primary"]
            if name == "contains":
                return f"{obj_text}.contains({args[0]})", _PREC["primary"]
        elif tname == "set":
            if name == "add":
                return f"{obj_text}.insert({args[0]})", _PREC["primary"]
            if name == "remove":
                # setRemove takes the set `inout` (Swift sets are
                # value types, unlike the Kotlin twin's mutable
                # sets) and throws KeyError for a missing element.
                self._need_rt("setRemove")
                return f"try NewrRt.setRemove(&{obj_text}, {args[0]})", \
                    _PREC["primary"]
            if name == "contains":
                return f"{obj_text}.contains({args[0]})", _PREC["primary"]
        elif tname == "Result":
            if name in ("is_ok", "is_err"):
                method = "isOk" if name == "is_ok" else "isErr"
                return f"{obj_text}.{method}()", _PREC["primary"]
            if name == "unwrap":
                return f"try {obj_text}.unwrap()", _PREC["primary"]
            if name == "unwrap_or":
                return f"{obj_text}.unwrapOr({args[0]})", _PREC["primary"]
        # Rebased `?.` chains (D38): inside an `optChain` closure
        # the receiver is the STRIPPED inner type, so a nullable
        # method (`is_some` / `is_none` / `unwrap`) reaches here on
        # a non-nullable, non-Result receiver. The value is proven
        # non-none inside the closure, so the answer is constant
        # (true / false / the value itself). The checker rejects
        # these calls on a plain value, so they can only come from
        # a rebased chain.
        if name == "is_some":
            return "true", _PREC["primary"]
        if name == "is_none":
            return "false", _PREC["primary"]
        if name == "unwrap":
            return obj_text, _PREC["primary"]
        self._fail(
            f"`{obj_type}` has no method `{name}` (the checker should "
            "have rejected this)")

    # ------------------------------------------------------------ index

    def _emit_index(self, node: A.Index) -> tuple[str, int]:
        obj_type = self._type_of(node.obj)
        obj_text = self.emit_expr(node.obj, _PREC["primary"])
        idx = self.emit_expr(node.index, 0)
        if obj_type.name == "dict":
            # dictIndex is generic over the value type and throws
            # on a missing key (Swift subscripts cannot throw, so
            # the lookup goes through the helper).
            self._need_rt("dictIndex")
            return f"try NewrRt.dictIndex({obj_text}, {idx})", \
                _PREC["primary"]
        if obj_type.name == "list":
            self._need_rt("listIndex")
            # Indexing is the checked form: a negative or out-of
            # range index raises IndexError (rt listIndex), exactly
            # like newr's `xs[i]`. (`list.get` is the defaulting
            # form - see _emit_method_call.) listIndex is generic
            # over the element type, so no cast is needed (unlike
            # the Kotlin twin, whose runtime is untyped for lists).
            return f"try NewrRt.listIndex({obj_text}, {idx})", \
                _PREC["primary"]
        if obj_type.name == "str":
            # newr indexes a string by code point (P5); a Swift
            # string index is a UTF-16 code unit offset.
            self._need_rt("strIndex")
            return f"try NewrRt.strIndex({obj_text}, {idx})", \
                _PREC["primary"]
        self._fail(f"cannot index a {obj_type.name}")

    # ------------------------------------------------------------ chains

    def _link_is_optional(self, link) -> bool:
        if isinstance(link, A.Member):
            return link.optional
        if isinstance(link, A.Call) and isinstance(link.func, A.Member):
            return link.func.optional
        return False  # Index: `?[]` is not in v1 (SPEC §9.2)

    def _link_receiver(self, link):
        if isinstance(link, (A.Member, A.Index)):
            return link.obj
        return link.func.obj  # a Call whose func is a Member

    def _chain_has_optional(self, node) -> bool:
        cur = node
        while isinstance(cur, (A.Member, A.Index)) or (
                isinstance(cur, A.Call)
                and isinstance(cur.func, A.Member)):
            if self._link_is_optional(cur):
                return True
            cur = self._link_receiver(cur)
        return False

    def _emit_chain(self, node: A.Expr) -> tuple[str, int]:
        """`?.` lowering (D9, corrected - the Swift twin of the
        Kotlin twin's `_emit_chain`): one `optChain` call per
        optional link, nested; non-optional links after an
        optional one fold into the nearest closure body.
        `a?.b.c` is one call; `a?.b?.c` is two. The closure body
        is the original sub-chain rebased onto the closure
        parameter, so method dispatch, indexing and conversions
        inside it are exactly the normal ones. Swift has native
        optional chaining, but the optChain form is kept so the
        rebased dispatch (§16, hole 1) and the method-value
        lowering stay exactly the Kotlin ones - a direct `?.`
        spelling would re-derive them."""
        links: list = []
        cur = node
        while isinstance(cur, (A.Member, A.Index)) or (
                isinstance(cur, A.Call)
                and isinstance(cur.func, A.Member)):
            links.append(cur)
            cur = self._link_receiver(cur)
        base = cur
        links.reverse()  # base outward
        first_opt = next(i for i, link in enumerate(links)
                         if self._link_is_optional(link))
        if first_opt == 0:
            cur_text = self.emit_expr(base, _PREC["primary"])
        else:
            # Leading non-optional links: emit the node for the last
            # of them normally (its receiver is the base / the
            # previous link's node).
            cur_text = self.emit_expr(links[first_opt - 1],
                                      _PREC["primary"])
        i = first_opt
        while i < len(links):
            inner_recv = self._link_receiver(links[i])
            recv_type = self._type_of(inner_recv)
            # Inside the closure the receiver is proven non-none
            # (optChain only calls it then), so the parameter and
            # the rebased base carry the STRIPPED (inner) type -
            # otherwise a method call on it would dispatch as if the
            # value were still nullable.
            inner_type = Type(recv_type.name, params=recv_type.params,
                              nullable=False)
            # §16 (hole 1): a segment must also end before any link
            # whose receiver can be `none` INSIDE the closure - a
            # nullable field (`o?.inner.name`) or a nullable method
            # result (`r?.unwrap().upper()` on `Result[str?, _]?`).
            # The checker's `expr_type` conflates the `?.`
            # short-circuit with a field's own nullability, so the
            # in-closure types are walked link by link instead.
            # `in_lambda` maps each link in this segment to its
            # in-closure result type, so `_rebase` types the clones
            # exactly: a Member link's nullability inside the
            # closure is its FIELD's nullability, not the checker's
            # chain type - without this, a method after a nullable
            # field dispatches against `T?` and fails with E4001.
            in_lambda: dict[int, Type | None] = {}
            cur_type = self._in_lambda_link_type(links[i], inner_type)
            in_lambda[id(links[i])] = cur_type
            j = i + 1
            while j < len(links):
                if self._link_is_optional(links[j]):
                    break
                if cur_type is None or cur_type.nullable:
                    break
                cur_type = self._in_lambda_link_type(links[j], cur_type)
                in_lambda[id(links[j])] = cur_type
                j += 1
            seg_end = links[j - 1]
            self._push_scope()
            binding = self._bind_fresh("_v", type=inner_type,
                                       kind="param")
            # The rebased base is a Name for the NEWR name `_v` -
            # the lookup returns the binding's Swift name (which may
            # be `_v_1` in a nested chain).
            new_base = A.Name(span=links[i].span, name="_v",
                              expr_type=inner_type)
            body_node = self._rebase(seg_end, inner_recv, new_base,
                                     in_lambda)
            self._need_rt("optChain")
            body_type = in_lambda.get(id(seg_end)) or self._type_of(node)
            body = self._callable_body(body_node, binding.swift,
                                       inner_type, body_type)
            self._pop_scope()
            cur_text = f"try NewrRt.optChain({cur_text}, {body})"
            i = j
        return cur_text, _PREC["primary"]

    def _callable_body(self, expr: A.Expr, param_swift: str,
                       param_type: Type, body_type: Type) -> str:
        """Emit `expr` as a closure body `{ (v: T) throws -> R in
        ... }` (explicit parameter and return types, so the
        closure needs no inference from the call site). If the
        body needs hoists (a nested block-body lambda), the
        closure becomes a hoisted `let` and its name is returned
        instead, so the hoisted statements run at call time,
        inside the function, not at the enclosing statement."""
        saved = self._hoists
        self._hoists = []
        body = self.emit_expr(expr, 0)
        hoists = self._hoists
        self._hoists = saved
        param_text = self._swift_type(param_type)
        ret_text = self._swift_type(body_type)
        if not hoists:
            return (f"{{ ({param_swift}: {param_text}) throws -> "
                    f"{ret_text} in {body} }}")
        name = self._new_lambda_name()
        lines = [f"let {name}: ({param_text}) throws -> {ret_text} = "
                 f"{{ ({param_swift}: {param_text}) throws -> "
                 f"{ret_text} in"]
        for h in hoists:
            lines.extend("  " + line for line in h)
        lines.append(f"  return {body}")
        lines.append("}")
        self._hoists.append(lines)
        return name

    def _rebase(self, node, old_base, new_base, in_lambda_types=None):
        """Clone a Member/Index/Call chain, replacing the subtree
        `old_base` (by identity) with `new_base`, and clearing the
        `optional` flags (the optionality is handled by the
        `optChain` wrapper, not inside the closure body). Types are
        copied onto the clones - the checker already typed the
        original nodes - except when `in_lambda_types` maps a link
        to its in-closure type (§16, hole 1): the checker's chain
        type conflates the `?.` short-circuit with a field's own
        nullability, and inside the closure only the latter
        survives, so the map's type is the exact one for dispatch."""
        if node is old_base:
            return new_base
        if isinstance(node, A.Member):
            expr_type = node.expr_type
            if in_lambda_types is not None \
                    and in_lambda_types.get(id(node)) is not None:
                expr_type = in_lambda_types[id(node)]
            return A.Member(
                span=node.span,
                obj=self._rebase(node.obj, old_base, new_base,
                                 in_lambda_types),
                name=node.name, optional=False,
                expr_type=expr_type)
        if isinstance(node, A.Index):
            expr_type = node.expr_type
            if in_lambda_types is not None \
                    and in_lambda_types.get(id(node)) is not None:
                expr_type = in_lambda_types[id(node)]
            return A.Index(
                span=node.span,
                obj=self._rebase(node.obj, old_base, new_base,
                                 in_lambda_types),
                index=node.index, expr_type=expr_type)
        if isinstance(node, A.Call) and isinstance(node.func, A.Member):
            func = A.Member(
                span=node.func.span,
                obj=self._rebase(node.func.obj, old_base, new_base,
                                 in_lambda_types),
                name=node.func.name, optional=False,
                expr_type=node.func.expr_type)
            # D38: the result of an OPTIONAL call link (`s?.unwrap()`)
            # is nullable only because the `?.` short-circuits -
            # inside the closure the receiver is proven non-none, so
            # the result is the plain (stripped) type. Without this,
            # a later link (`.upper()` in `s?.unwrap().upper()`)
            # dispatches against the nullable type and fails with
            # E4001. Only Call links are stripped: a Member link
            # (`a?.b`) may be nullable because the FIELD itself is
            # nullable, which survives inside the closure. When the
            # caller supplies the exact in-closure type (§16), that
            # wins over this heuristic - it is exact where D38
            # over-strips (a method whose own return type is
            # nullable, e.g. `unwrap()` on `Result[str?, _]`).
            expr_type = node.expr_type
            if in_lambda_types is not None \
                    and in_lambda_types.get(id(node)) is not None:
                expr_type = in_lambda_types[id(node)]
            elif node.func.optional and expr_type is not None \
                    and expr_type.nullable:
                expr_type = Type(expr_type.name,
                                 params=expr_type.params, nullable=False)
            return A.Call(span=node.span, func=func, args=node.args,
                          kwargs=node.kwargs, expr_type=expr_type)
        return node

    def _in_lambda_link_type(self, link, recv_type: Type):
        """In-closure result type of a chain link (§16, hole 1).

        Inside an `optChain` closure the receiver is proven
        non-none, so this is the link's result type with the `?.`
        short-circuit removed - but a nullable FIELD type or a
        nullable method return survives. Returns None when the type
        cannot be determined (provider/entity types); the caller
        treats None as nullable and splits the segment, which is
        always safe."""
        if isinstance(link, A.Member):
            decl = self.structs.get(recv_type.name)
            if decl is not None:
                for f in decl.fields:
                    if f.name == link.name:
                        return f.type
                return None  # not a field; structs have no methods
            sig = self._method_value_sig(recv_type, link.name)
            if sig is not None:
                params, ret = sig
                return fn_of(params, ret)
            # A field on a provider/entity type (e.g. a Discord
            # member's `name`): the type is unknown - treat as
            # nullable (split the segment).
            return None
        if isinstance(link, A.Index):
            if recv_type.name == "list" and recv_type.params:
                return recv_type.params[0]
            if recv_type.name == "dict" and len(recv_type.params) == 2:
                return recv_type.params[1]
            if recv_type.name == "str":
                return Type("str")
            return None
        if isinstance(link, A.Call) and isinstance(link.func, A.Member):
            sig = self._method_value_sig(recv_type, link.func.name)
            if sig is None:
                return None
            _params, ret = sig
            return ret
        return None

    # ------------------------------------------------------------ lambdas

    def _emit_lambda(self, node: A.Lambda,
                     fn_target: Type | None = None) -> tuple[str, int]:
        """Closures capture by value (D10, J8): free variables are
        snapshotted into hoisted `let` locals before the enclosing
        statement - a Swift closure may capture a `var` by
        reference, and a snapshot local, never reassigned, is
        exactly the captured value. A block body cannot be an
        inline closure body with statements, so it is hoisted to a
        `let` holding a closure (whose bare `return` returns from
        the closure itself, exactly like the Kotlin block-body
        lambda). An inline closure carries explicit parameter
        types, so it needs no cast whatever the context."""
        free = self._lambda_free_vars(node)
        self._push_scope()
        saved_used = self._fn_used
        self._fn_used = set()
        param_bindings = [self._bind_fresh(p.name, type=p.type,
                                           kind="param")
                          for p in node.params]
        # Snapshot locals: one per free variable, hoisted before the
        # enclosing statement (so the closure captures the value at
        # creation, not a later reassignment).
        used_names = {b.swift for b in param_bindings}
        for name, b in free:
            snap = self._new_temp_name()
            snap_type = self._swift_type(b.type)
            self._hoists_add([f"let {snap}: {snap_type} = {b.value}"])
            self._scopes[-1][name] = _Binding(swift=snap, type=b.type,
                                              kind="param")
        # Parameter types: the declared type, or the context fn
        # type's parameter when the checker left it untyped.
        param_types: list[Type | None] = []
        for i, p in enumerate(node.params):
            pt = p.type
            if pt is None and _is_fn(fn_target) and \
                    i < len(fn_target.params) - 1:
                pt = fn_target.params[i]
            param_types.append(pt)
        params_text = ", ".join(
            f"{b.swift}: {self._swift_type(pt)}"
            for b, pt in zip(param_bindings, param_types))
        fn_type = self._type_of(node)
        ret_type = fn_type.params[-1] if _is_fn(fn_type) else None
        ret_text = self._swift_type(ret_type) \
            if ret_type is not None else "Void?"
        # A `none`-returning lambda has Swift type `Void?`: a
        # block-bodied closure declared `-> Void?` needs an
        # explicit `return nil` at the end (the Kotlin twin's M9
        # L3 - the shop frontend's `buy`/`checkout` lambdas
        # failed kotlinc with "missing return" exactly here). A
        # `Void` closure needs none.
        returns_none = ret_type is not None and _is_none(ret_type)
        if node.expr_body is not None:
            body, hoists = self._emit_expr_with_hoists(node.expr_body)
            self._fn_used = saved_used
            self._pop_scope()
            if not hoists:
                return (f"{{ ({params_text}) throws -> {ret_text} in "
                        f"{body} }}", _PREC["primary"])
            # The body needed hoists (a nested block-body lambda):
            # the hoisted let's initializer IS the closure, so the
            # snapshot locals are in scope inside the closure body
            # at call time.
            name = self._new_lambda_name()
            param_types_text = ", ".join(
                self._swift_type(pt) for pt in param_types)
            lines = [f"let {name}: ({param_types_text}) throws -> "
                     f"{ret_text} = {{ ({params_text}) throws -> "
                     f"{ret_text} in"]
            for h in hoists:
                lines.append("  " + h)
            lines.append(f"  return {body}")
            lines.append("}")
            self._hoists_add(lines)
            return name, _PREC["primary"]
        # Block body: hoist a `let` holding the closure.
        name = self._new_lambda_name()
        self._fn_ctx.append({"return_type": node.return_type,
                             "ensures": [], "in_handler": False,
                             "in_lambda": True})
        body_lines = self._emit_block(node.body or [], 1)
        self._fn_ctx.pop()
        self._fn_used = saved_used
        self._pop_scope()
        if returns_none:
            # A none lambda's block must end in `return nil`
            # (see above) - unless the body already ends in a
            # return.
            last = next((ln for ln in reversed(body_lines)
                         if ln.strip()), "")
            if not last.strip().startswith("return"):
                body_lines.append("  return nil")
        param_types_text = ", ".join(
            self._swift_type(pt) for pt in param_types)
        lines = [f"let {name}: ({param_types_text}) throws -> "
                 f"{ret_text} = {{ ({params_text}) throws -> "
                 f"{ret_text} in"]
        lines.extend(body_lines)
        lines.append("}")
        self._hoists_add(lines)
        return name, _PREC["primary"]

    def _lambda_free_vars(self, node: A.Lambda) -> list[tuple[str, _Binding]]:
        """Names the lambda reads from enclosing function scopes
        (D10). The walker collects every referenced name not bound
        inside the lambda; the filter keeps only those that resolve
        to a function-local binding in the current scope stack
        (module-level names are globals, read at call time; builtins
        need no capture)."""
        bound = {p.name for p in node.params}
        refs: set[str] = set()
        if node.expr_body is not None:
            self._collect_refs(node.expr_body, bound, refs)
        elif node.body is not None:
            for st in node.body:
                self._collect_stmt_refs(st, bound, refs)
        free: list[tuple[str, _Binding]] = []
        for name in sorted(refs):
            b = self._lookup(name)
            # "global-let" is included: a top-level `let` is mutable,
            # so a lambda reading it at call time would see a LATER
            # value - capture by value (D10) requires a snapshot.
            # (A top-level `const` is registered the same way; it
            # never changes, so snapshotting it is harmless.) Module
            # functions / structs / enums / modules / stores are
            # fixed, so they need no capture; builtins need none.
            if b is not None and b.kind in ("local", "param", "handler",
                                            "global-let"):
                free.append((name, b))
        return free

    def _collect_refs(self, expr, bound: set, refs: set):
        if expr is None:
            return
        if isinstance(expr, A.Name):
            if expr.name not in bound:
                refs.add(expr.name)
            return
        if isinstance(expr, A.Lit):
            return
        if isinstance(expr, A.BinOp):
            self._collect_refs(expr.left, bound, refs)
            self._collect_refs(expr.right, bound, refs)
            return
        if isinstance(expr, A.UnaryOp):
            self._collect_refs(expr.operand, bound, refs)
            return
        if isinstance(expr, A.Ternary):
            self._collect_refs(expr.cond, bound, refs)
            self._collect_refs(expr.then_expr, bound, refs)
            self._collect_refs(expr.else_expr, bound, refs)
            return
        if isinstance(expr, A.Lambda):
            inner = set(bound) | {p.name for p in expr.params}
            if expr.expr_body is not None:
                self._collect_refs(expr.expr_body, inner, refs)
            elif expr.body is not None:
                for st in expr.body:
                    self._collect_stmt_refs(st, inner, refs)
            return
        if isinstance(expr, A.TryExpr):
            self._collect_refs(expr.expr, bound, refs)
            return
        if isinstance(expr, A.Propagate):
            self._collect_refs(expr.expr, bound, refs)
            return
        if isinstance(expr, A.Call):
            self._collect_refs(expr.func, bound, refs)
            for a in expr.args:
                self._collect_refs(a, bound, refs)
            for _n, v, _s in expr.kwargs:
                self._collect_refs(v, bound, refs)
            return
        if isinstance(expr, A.TCall):
            for _n, v, _s in expr.args:
                self._collect_refs(v, bound, refs)
            return
        if isinstance(expr, A.Member):
            self._collect_refs(expr.obj, bound, refs)
            return
        if isinstance(expr, A.Index):
            self._collect_refs(expr.obj, bound, refs)
            self._collect_refs(expr.index, bound, refs)
            return
        if isinstance(expr, A.Interp):
            for part in expr.parts:
                if part.expr is not None:
                    self._collect_refs(part.expr, bound, refs)
            return
        if isinstance(expr, A.ListLit):
            for e in expr.elements:
                self._collect_refs(e, bound, refs)
            return
        if isinstance(expr, A.DictLit):
            for k, v in expr.pairs:
                self._collect_refs(k, bound, refs)
                self._collect_refs(v, bound, refs)
            return
        if isinstance(expr, A.EmbedExpr):
            for f in expr.fields:
                self._collect_refs(f.value, bound, refs)
            return

    def _collect_stmt_refs(self, stmt, bound: set, refs: set):
        if isinstance(stmt, (A.Let, A.Const)):
            self._collect_refs(stmt.value, bound, refs)
            bound.add(stmt.name)
            return
        if isinstance(stmt, A.Assign):
            if stmt.name not in bound:
                refs.add(stmt.name)
            self._collect_refs(stmt.value, bound, refs)
            return
        if isinstance(stmt, A.If):
            self._collect_refs(stmt.cond, bound, refs)
            for st in stmt.then_body:
                self._collect_stmt_refs(st, set(bound), refs)
            for cond, body in stmt.elifs:
                self._collect_refs(cond, bound, refs)
                for st in body:
                    self._collect_stmt_refs(st, set(bound), refs)
            if stmt.else_body is not None:
                for st in stmt.else_body:
                    self._collect_stmt_refs(st, set(bound), refs)
            return
        if isinstance(stmt, A.For):
            self._collect_refs(stmt.iterable, bound, refs)
            inner = set(bound) | {stmt.var}
            for st in stmt.body:
                self._collect_stmt_refs(st, inner, refs)
            return
        if isinstance(stmt, A.While):
            self._collect_refs(stmt.cond, bound, refs)
            for st in stmt.body:
                self._collect_stmt_refs(st, set(bound), refs)
            return
        if isinstance(stmt, A.Match):
            self._collect_refs(stmt.scrutinee, bound, refs)
            for arm in stmt.arms:
                inner = set(bound) | self._pattern_names(arm.pattern)
                if arm.guard is not None:
                    self._collect_refs(arm.guard, inner, refs)
                for st in arm.body:
                    self._collect_stmt_refs(st, inner, refs)
            return
        if isinstance(stmt, (A.Require, A.Ensure)):
            self._collect_refs(stmt.cond, bound, refs)
            return
        if isinstance(stmt, A.Try):
            for st in stmt.body:
                self._collect_stmt_refs(st, set(bound), refs)
            for cname, _span, cbody in stmt.catches:
                inner = set(bound) | {cname}
                for st in cbody:
                    self._collect_stmt_refs(st, inner, refs)
            if stmt.finally_body is not None:
                for st in stmt.finally_body:
                    self._collect_stmt_refs(st, set(bound), refs)
            return
        if isinstance(stmt, (A.Throw, A.Return, A.ExprStmt, A.Reply,
                             A.Edit, A.Followup, A.Log)):
            self._collect_refs(stmt.value, bound, refs)
            return
        if isinstance(stmt, A.Send):
            self._collect_refs(stmt.value, bound, refs)
            self._collect_refs(stmt.channel, bound, refs)
            return
        # Button / Select / Modal / Defer / Break / Continue / Pass:
        # no references a lambda can capture (component bodies are
        # separate scopes the checker keeps out of lambdas).
        return

    def _pattern_names(self, pattern) -> set:
        if pattern is None:
            return set()
        if isinstance(pattern, A.NamePattern):
            return {pattern.name}
        if isinstance(pattern, A.EnumPattern):
            names = set()
            for _f, sub, _s in pattern.bindings:
                names |= self._pattern_names(sub)
            return names
        if isinstance(pattern, A.StructPattern):
            names = set()
            for _f, sub, _s in pattern.fields:
                names |= self._pattern_names(sub)
            return names
        if isinstance(pattern, A.ListPattern):
            names = set()
            for sub in pattern.elements:
                names |= self._pattern_names(sub)
            return names
        if isinstance(pattern, A.OrPattern):
            names = set()
            for sub in pattern.patterns:
                names |= self._pattern_names(sub)
            return names
        return set()

    # ------------------------------------------------------------ statements

    def _emit_block(self, stmts: list, indent: int,
                    new_scope: bool = True,
                    top_level: bool = False) -> list[str]:
        """Emit a list of statements at `indent`. Returns lines with
        the indent prefix applied. Each statement gets its own hoist
        list (temps and hoisted defs go before it, at its indent).

        A component attaches only to an answer in the SAME block
        (D40): the last answer is tracked per block (saved/restored
        around nested blocks), and a Button/Select statement rewrites
        that answer's line to carry the components.

        `top_level` marks the direct top-level statement list of a
        file (main() / the module static block) - see
        `_in_top_level`; nested blocks always pass False."""
        if new_scope:
            self._push_scope()
        saved_answer = self._last_answer
        self._last_answer = None
        saved_top = self._in_top_level
        self._in_top_level = top_level
        lines: list[str] = []
        try:
            for st in stmts:
                before = len(lines)
                lines.extend(self._emit_stmt_with_hoists(st, indent))
                if isinstance(st, (A.Reply, A.Followup, A.Edit)):
                    kind = ("reply" if isinstance(st, A.Reply)
                            else "followup" if isinstance(st, A.Followup)
                            else "edit")
                    self._last_answer = (len(lines) - 1, kind)
                elif isinstance(st, (A.ButtonDecl, A.SelectDecl)):
                    # The component's instantiation lines must come
                    # BEFORE the answer they attach to - the answer
                    # references the components variable, so defining
                    # it after the answer would be a compile error.
                    if self._last_answer is not None:
                        idx, kind = self._last_answer
                        added = lines[before:]
                        del lines[before:]
                        lines[idx:idx] = added
                        self._last_answer = (idx + len(added), kind)
                    self._attach_components(lines)
        finally:
            if new_scope:
                self._pop_scope()
            self._last_answer = saved_answer
            self._in_top_level = saved_top
        return lines

    def _emit_stmt_with_hoists(self, stmt, indent: int) -> list[str]:
        saved = self._hoists
        self._hoists = []
        lines = self._emit_stmt(stmt, indent)
        hoists = self._hoists
        self._hoists = saved
        prefix = "  " * indent
        out: list[str] = []
        for h in hoists:
            out.extend(prefix + line for line in h)
        out.extend(lines)
        return out

    def _emit_stmt(self, stmt, indent: int) -> list[str]:
        p = "  " * indent
        if isinstance(stmt, (A.Let, A.Const)):
            binding = self._lookup(stmt.name)
            is_top = (self._in_top_level and not self._fn_ctx
                      and binding is not None
                      and binding.kind == "global-let")
            if isinstance(stmt.value, A.Propagate):
                value = self._propagate_unwrapped(stmt.value)
            else:
                tgt = binding.type if binding is not None and \
                    _is_fn(binding.type) else None
                value = self.emit_expr(stmt.value, 0, fn_target=tgt)
            if is_top:
                # A top-level `let`/`const` is a global of the file
                # (so top-level functions can read it), declared as
                # an implicitly-unwrapped optional and assigned
                # here, in file order, inside the main do-block (or
                # the module's `_newrInit`) - a global initializer
                # at declaration time would run lazily on first
                # access and break file order for side-effecting
                # initializers (K2). Emitting a local declaration
                # here would shadow the global and top-level
                # functions would read the still-nil global.
                return [f"{p}{binding.swift} = {value}"]
            t = stmt.type_ann
            if t is None:
                t = self._type_of(stmt.value)
            binding = self._bind(stmt.name, type=t, kind="local")
            keyword = "let " if isinstance(stmt, A.Const) else "var "
            return [f"{p}{keyword}{binding.swift}: "
                    f"{self._swift_type(t)} = {value}"]
        if isinstance(stmt, A.Assign):
            return self._emit_assign(stmt, indent)
        if isinstance(stmt, A.If):
            return self._emit_if(stmt, indent)
        if isinstance(stmt, A.For):
            return self._emit_for(stmt, indent)
        if isinstance(stmt, A.While):
            cond = self.emit_expr(stmt.cond, 0)
            lines = [f"{p}while {cond} {{"]
            lines.extend(self._emit_block(stmt.body, indent + 1))
            lines.append(f"{p}}}")
            return lines
        if isinstance(stmt, A.Match):
            return self._emit_match(stmt, indent)
        if isinstance(stmt, (A.Require, A.Ensure)):
            self._fail("`requires` / `ensures` may only appear at the "
                       "start of a function body (the function emitter "
                       "handles them there)")
        if isinstance(stmt, A.Try):
            return self._emit_try(stmt, indent)
        if isinstance(stmt, A.Throw):
            return self._emit_throw(stmt, indent)
        if isinstance(stmt, A.Return):
            return self._emit_return(stmt, indent)
        if isinstance(stmt, A.Break):
            return [f"{p}break"]
        if isinstance(stmt, A.Continue):
            return [f"{p}continue"]
        if isinstance(stmt, A.Pass):
            return []
        if isinstance(stmt, A.Reply):
            return self._emit_reply(stmt, indent)
        if isinstance(stmt, A.Defer):
            return self._emit_defer(stmt, indent)
        if isinstance(stmt, A.Edit):
            return self._emit_edit(stmt, indent)
        if isinstance(stmt, A.Followup):
            return self._emit_followup(stmt, indent)
        if isinstance(stmt, A.Send):
            return self._emit_send(stmt, indent)
        if isinstance(stmt, A.Log):
            return self._emit_log_stmt(stmt, indent)
        if isinstance(stmt, A.ExprStmt):
            if isinstance(stmt.value, A.Propagate):
                self._propagate_unwrapped(stmt.value)
                return []
            text = self.emit_expr(stmt.value, 0)
            return [f"{p}{text}"] if text else []
        if isinstance(stmt, A.ButtonDecl):
            return self._emit_button(stmt, indent)
        if isinstance(stmt, A.SelectDecl):
            return self._emit_select(stmt, indent)
        if isinstance(stmt, A.ModalDecl):
            return self._emit_modal(stmt, indent)
        self._fail(f"cannot emit statement {type(stmt).__name__}")

    def _emit_assign(self, stmt: A.Assign, indent: int) -> list[str]:
        p = "  " * indent
        binding = self._lookup(stmt.name)
        if binding is None:
            self._fail(f"assignment to unknown name `{stmt.name}`")
        if stmt.op == "=" and isinstance(stmt.value, A.Name) and \
                stmt.value.name == stmt.name:
            # Swift 6 rejects `x = x` ("assigning a variable to
            # itself") as an error, so a self-assignment emits
            # nothing: it is a no-op in newr too (conformance
            # arith_int.newr).
            return []
        if isinstance(stmt.value, A.Propagate):
            value = self._propagate_unwrapped(stmt.value)
        else:
            tgt = binding.type if _is_fn(binding.type) else None
            value = self.emit_expr(stmt.value, 0, fn_target=tgt)
        if stmt.op == "=":
            return [f"{p}{binding.swift} = {value}"]
        t = binding.type
        if _is_int(t):
            # Checked arithmetic (the bare operators would trap
            # instead of throwing a catchable error); `%` needs
            # the helper too, so a zero divisor throws instead of
            # trapping.
            helper = {"+=": "add", "-=": "sub", "*=": "mul",
                      "/=": "tdiv", "%=": "tmod"}[stmt.op]
            self._need_rt(helper)
            return [f"{p}{binding.swift} = try NewrRt.{helper}"
                    f"({binding.swift}, {value})"]
        if _is_float(t) and stmt.op == "%=":
            # Swift has no `%` for Double; the runtime fmod is the
            # truncating remainder, matching Kotlin's `%` on Double.
            self._need_rt("fmod")
            return [f"{p}{binding.swift} = try NewrRt.fmod"
                    f"({binding.swift}, {value})"]
        # float / str: bare augmented assignment (no overflow check
        # applies; `+=` on a str is concatenation).
        return [f"{p}{binding.swift} {stmt.op} {value}"]

    def _emit_if(self, stmt: A.If, indent: int) -> list[str]:
        p = "  " * indent
        lines = [f"{p}if {self.emit_expr(stmt.cond, 0)} {{"]
        lines.extend(self._emit_block(stmt.then_body, indent + 1))
        for cond, body in stmt.elifs:
            lines.append(f"{p}}} else if {self.emit_expr(cond, 0)} {{")
            lines.extend(self._emit_block(body, indent + 1))
        if stmt.else_body is not None:
            lines.append(f"{p}}} else {{")
            lines.extend(self._emit_block(stmt.else_body, indent + 1))
        lines.append(f"{p}}}")
        return lines

    def _emit_for(self, stmt: A.For, indent: int) -> list[str]:
        p = "  " * indent
        it_type = self._type_of(stmt.iterable)
        if it_type.name == "list" and it_type.params:
            elem = it_type.params[0]
        elif it_type.name == "set" and it_type.params:
            elem = it_type.params[0]
        elif it_type.name == "dict":
            elem = Type("str")
        elif it_type.name == "str":
            elem = Type("str")
        else:
            self._fail(f"cannot iterate over a `{it_type}` value")
        # The iterable is emitted BEFORE the loop variable is bound
        # (it cannot see the loop variable - `for x in x` reads the
        # enclosing `x`).
        iterable = self.emit_expr(stmt.iterable, 0)
        if isinstance(stmt.iterable, A.ListLit) and \
                it_type.name == "list" and it_type.params and \
                _is_int(elem) and not elem.nullable:
            # A list literal has no contextual type in a for header,
            # so `[1, 2, 3]` infers `[Int]` and the loop variable
            # becomes `Int` while newr says `Int64` (conformance
            # control_for.newr). The `as [Int64]` cast pins the
            # element type; a variable or call iterable already
            # carries its type and needs no cast.
            iterable = (f"({iterable} as "
                        f"[{self._swift_boxed_type(elem)}])")
        self._push_scope()
        binding = self._bind(stmt.var, type=elem, kind="local")
        if it_type.name == "dict":
            # A dict iterates its keys (insertion order, like
            # Python's `for k in d`).
            header = (f"for {binding.swift} in "
                      f"{iterable}.keys {{")
        elif it_type.name == "str":
            # A string iterates code points (P5), not UTF-16 code
            # units.
            self._need_rt("chars")
            header = (f"for {binding.swift} in "
                      f"NewrRt.chars({iterable}) {{")
        else:
            header = (f"for {binding.swift} in "
                      f"{iterable} {{")
        lines = [f"{p}{header}"]
        lines.extend(self._emit_block(stmt.body, indent + 1,
                                      new_scope=False))
        lines.append(f"{p}}}")
        self._pop_scope()
        return lines

    def _emit_try(self, stmt: A.Try, indent: int) -> list[str]:
        p = "  " * indent
        if stmt.finally_body is None:
            lines = [f"{p}do {{"]
            lines.extend(self._emit_block(stmt.body, indent + 1))
            if stmt.catches:
                if len(stmt.catches) > 1:
                    self._fail("`try` with more than one `catch` is not "
                               "supported in v1 (the first would catch "
                               "everything)")
                cname, _span, cbody = stmt.catches[0]
                lines.append(f"{p}}} catch {{")
                self._push_scope()
                binding = self._bind(cname, type=Type("error"),
                                     kind="local")
                self._need_rt("asError")
                lines.append(f"{p}  let {binding.swift}: "
                             f"NewrRt.NewrError = NewrRt.asError(error)")
                lines.extend(self._emit_block(cbody, indent + 1,
                                              new_scope=False))
                self._pop_scope()
            lines.append(f"{p}}}")
            return lines
        # With a `finally`, Swift's `defer` cannot be used plainly:
        # a defer block cannot throw, and it runs BEFORE the catch
        # (Java/Kotlin order is catch, then finally). The lowering
        # is an outer do whose defer runs the finally body (its own
        # errors caught and stored), an inner do/catch for the
        # body, and a rethrow of the stored error afterwards - so
        # the finally runs after the catch on the error path, after
        # the body on the success path, and a finally that throws
        # replaces the pending error, exactly like Java/Kotlin.
        # (A `return` / `break` / `continue` inside a finally body
        # cannot be lowered this way - Swift forbids control
        # transfer out of a defer block; no conformance program
        # does it, and the emitter reports it plainly in the
        # build report.)
        err_var = self._new_temp_name()
        lines = [f"{p}var {err_var}: (any Error)? = nil"]
        lines.append(f"{p}do {{")
        lines.append(f"{p}  defer {{")
        lines.append(f"{p}    do {{")
        lines.extend(self._emit_block(stmt.finally_body, indent + 3))
        lines.append(f"{p}    }} catch {{")
        lines.append(f"{p}      {err_var} = error")
        lines.append(f"{p}    }}")
        lines.append(f"{p}  }}")
        lines.append(f"{p}  do {{")
        lines.extend(self._emit_block(stmt.body, indent + 2))
        if stmt.catches:
            if len(stmt.catches) > 1:
                self._fail("`try` with more than one `catch` is not "
                           "supported in v1 (the first would catch "
                           "everything)")
            cname, _span, cbody = stmt.catches[0]
            lines.append(f"{p}  }} catch {{")
            self._push_scope()
            binding = self._bind(cname, type=Type("error"), kind="local")
            self._need_rt("asError")
            lines.append(f"{p}    let {binding.swift}: "
                         f"NewrRt.NewrError = NewrRt.asError(error)")
            lines.extend(self._emit_block(cbody, indent + 2,
                                          new_scope=False))
            self._pop_scope()
        lines.append(f"{p}  }}")
        lines.append(f"{p}}} catch {{")
        lines.append(f"{p}  if {err_var} == nil {{ {err_var} = error }}")
        lines.append(f"{p}}}")
        lines.append(f"{p}if let {err_var} {{ throw {err_var} }}")
        return lines

    def _emit_throw(self, stmt: A.Throw, indent: int) -> list[str]:
        p = "  " * indent
        t = self._type_of(stmt.value)
        text = self.emit_expr(stmt.value, 0)
        if t.name == "error":
            return [f"{p}throw {text}"]
        if _is_str(t):
            self._need_rt("NewrError")
            return [f"{p}throw NewrRt.NewrError({text})"]
        self._fail(f"`throw` needs a `str` or an `error`, not `{t}`")

    def _emit_return(self, stmt: A.Return, indent: int) -> list[str]:
        p = "  " * indent
        ctx = self._fn_ctx[-1] if self._fn_ctx else None
        if ctx is None:
            # A bare top-level `return` exits the program (D11).
            if stmt.value is None:
                self._uses_foundation = True
                return [f"{p}exit(0)"]
            self._fail("a top-level `return` with a value is not "
                       "supported - a top-level `return` exits the "
                       "program")
        ensures = ctx["ensures"]
        ret_type = ctx["return_type"]
        is_void = ret_type is None or _is_none(ret_type)
        if stmt.value is None:
            if not ensures:
                if ctx.get("in_lambda") and is_void:
                    # A bare `return` in a none lambda: the
                    # lambda's Swift type is `Void?`, and a bare
                    # return is "missing return value" there (see
                    # _emit_lambda, M9 L3).
                    return [f"{p}return nil"]
                return [f"{p}return"]
            if is_void:
                lines = [f"{p}_newrResult = nil"]
            else:
                default = self._swift_default(ret_type)
                if default is None:
                    self._fail(
                        "`ensures` on a function returning "
                        f"`{ret_type}` is not supported in the Swift "
                        "emitter (no default value for the result)")
                lines = [f"{p}_newrResult = {default}"]
            lines.extend(self._ensures_check_lines(ensures, indent))
            if ctx.get("in_lambda") and is_void:
                lines.append(f"{p}return nil")
            elif is_void:
                lines.append(f"{p}return")
            else:
                lines.append(f"{p}return _newrResult")
            return lines
        if isinstance(stmt.value, A.Propagate):
            # A propagated error returns early; the `ensures` apply
            # only to normal (Ok) returns, not to propagated errors.
            unwrapped = self._propagate_unwrapped(stmt.value)
            return [f"{p}return {unwrapped}"]
        value = self.emit_expr(stmt.value, 0)
        if not ensures:
            return [f"{p}return {value}"]
        lines = [f"{p}_newrResult = {value}"]
        lines.extend(self._ensures_check_lines(ensures, indent))
        lines.append(f"{p}return _newrResult")
        return lines

    def _ensures_check_lines(self, ensures: list, indent: int) -> list[str]:
        """`if !(<cond>) { throw NewrRt.NewrError("ensures failed:
        <cond>") }` for each `ensures` clause (D5: explicit `throw`,
        never `assert`). `result` in the condition reads
        `_newrResult` (bound in the function scope when the function
        has `ensures`)."""
        p = "  " * indent
        lines: list[str] = []
        for clause in ensures:
            cond = self.emit_expr(clause.cond, 0)
            msg = cond.replace("_newrResult", "result")
            self._need_rt("NewrError")
            lines.append(f"{p}if !({cond}) {{")
            lines.append(
                f"{p}  throw NewrRt.NewrError("
                f"{_swift_str('ensures failed: ' + msg)})")
            lines.append(f"{p}}}")
        return lines

    # ------------------------------------------------------------ log statement

    def _emit_log_stmt(self, stmt: A.Log, indent: int) -> list[str]:
        """`log <expr>` is info level (P10, the Kotlin twin's
        `System.out.println`): info -> stdout."""
        p = "  " * indent
        if isinstance(stmt.value, A.Propagate):
            value = self._propagate_unwrapped(stmt.value)
        else:
            value = self.emit_expr(stmt.value, 0)
        return [f"{p}print({value})"]

    # ------------------------------------------------------------ match (D12)

    def _find_struct_decl(self, name: str):
        decl = self.structs.get(name)
        if decl is not None:
            return decl
        for sub in self.program.modules.values():
            for s in sub.structs:
                if s.name == name:
                    return s
        return None

    def _find_enum_decl(self, name: str):
        decl = self.enums.get(name)
        if decl is not None:
            return decl
        for sub in self.program.modules.values():
            for e in sub.enums:
                if e.name == name:
                    return e
        return None

    def _emit_match(self, stmt: A.Match, indent: int) -> list[str]:
        p = "  " * indent
        temp = self._new_match_name()
        scrut = self.emit_expr(stmt.scrutinee, 0)
        scrut_type = self._type_of(stmt.scrutinee)
        lines = [f"{p}let {temp}: {self._swift_type(scrut_type)} = "
                 f"{scrut}"]
        arms = []
        for arm in stmt.arms:
            cond, bindings = self._pattern_condition(arm.pattern, temp,
                                                     scrut_type)
            if arm.guard is not None:
                # The guard may reference the pattern's bindings
                # (e.g. `x if x > 100:`) - bind each name to its
                # pattern expression text while emitting it.
                self._push_scope()
                for name, expr_text, typ in bindings:
                    self._scopes[-1][name] = _Binding(
                        swift=expr_text, type=typ, kind="local")
                guard = self.emit_expr(arm.guard, 0)
                self._pop_scope()
                cond = f"{cond} && {guard}" if cond else guard
            arms.append((cond, bindings, arm))
        # The last unconditional arm becomes `else`; otherwise the
        # final `else` throws (defense - the checker proves
        # exhaustiveness, so it is unreachable in a checked program).
        last_uncond = (arms and arms[-1][0] is None)
        for i, (cond, bindings, arm) in enumerate(arms):
            if last_uncond and i == len(arms) - 1:
                lines.append(f"{p}}} else {{")
            elif i == 0:
                lines.append(f"{p}if {cond} {{")
            else:
                lines.append(f"{p}}} else if {cond} {{")
            self._push_scope()
            for name, expr_text, typ in bindings:
                b = self._bind(name, type=typ, kind="local")
                # The binding's type is known from the pattern in
                # almost every case; when it is not (an imported
                # enum's field the emitter could not resolve), the
                # `let` infers it from the field access.
                if typ is not None:
                    lines.append(f"{p}  let {b.swift}: "
                                 f"{self._swift_type(typ)} = {expr_text}")
                else:
                    lines.append(f"{p}  let {b.swift} = {expr_text}")
            lines.extend(self._emit_block(arm.body, indent + 1,
                                          new_scope=False))
            self._pop_scope()
        if arms:
            lines.append(f"{p}}}")
        if not last_uncond:
            lines.append(f"{p}else {{")
            self._need_rt("NewrError")
            lines.append(
                f"{p}  throw NewrRt.NewrError(\"non-exhaustive match\")")
            lines.append(f"{p}}}")
        return lines

    def _pattern_condition(self, pattern, expr_text: str,
                           typ: Type | None):
        """Compile a pattern against the Swift expression `expr_text`
        (usually the match temp) and the newr type `typ` of the value
        being matched. Returns (condition_text_or_None, bindings)
        where bindings is a list of (newr name, Swift expression text,
        type). A `None` condition means the arm always matches
        (wildcard / name binding)."""
        if isinstance(pattern, A.WildcardPattern):
            return None, []
        if isinstance(pattern, A.NamePattern):
            return None, [(pattern.name, expr_text, typ)]
        if isinstance(pattern, A.LitPattern):
            v = pattern.value
            if v is None:
                return f"{expr_text} == nil", []
            if isinstance(v, bool):
                return (f"({expr_text} == "
                        f"{'true' if v else 'false'})", [])
            if isinstance(v, int):
                return f"({expr_text} == {v})", []
            if isinstance(v, float):
                return (f"({expr_text} == {_swift_float(v)})", [])
            return f"({expr_text} == {_swift_str(v)})", []
        if isinstance(pattern, A.EnumPattern):
            # A plain enum matches by equality with the variant
            # case; a fielded enum matches by a switch-expression
            # boolean (Swift has no `is` for enum cases with
            # associated values, and the arm structure is an
            # if/else-if chain of boolean conditions, so the case
            # test lowers to a switch that yields true for the
            # variant and false otherwise). A nil scrutinee matches
            # no variant - the `none` pattern handles it.
            enum_swift = self._struct_swift_name(pattern.enum_name)
            variant_swift = (f"{enum_swift}."
                             f"{self._mangle(pattern.variant)}")
            enum_decl = self._find_enum_decl(pattern.enum_name)
            if enum_decl is not None and self._enum_is_plain(enum_decl):
                cond = f"({expr_text} == {variant_swift})"
            else:
                fields = []
                if enum_decl is not None:
                    for var in enum_decl.variants:
                        if var.name == pattern.variant:
                            fields = var.fields
                            break
                if fields:
                    pats = ", ".join("_" for _ in fields)
                    cond = (f"({{ () -> Bool in switch {expr_text} {{ "
                            f"case .{self._mangle(pattern.variant)}"
                            f"({pats}): return true; "
                            f"default: return false }} }}())")
                else:
                    # A bare variant takes no parens: `case .Dot:`
                    # (`case .Dot():` does not compile).
                    cond = (f"({{ () -> Bool in switch {expr_text} {{ "
                            f"case .{self._mangle(pattern.variant)}"
                            f": return true; "
                            f"default: return false }} }}())")
            bindings: list = []
            enum = self._find_enum_decl(pattern.enum_name)
            fields = {}
            if enum is not None:
                for var in enum.variants:
                    if var.name == pattern.variant:
                        fields = {f.name: f.type for f in var.fields}
            for fname, sub, _span in pattern.bindings:
                sub_cond, sub_bind = self._pattern_condition(
                    sub, self._enum_field_access(
                        expr_text, pattern.enum_name, fname,
                        fields.get(fname)),
                    fields.get(fname))
                if sub_cond:
                    cond += f" && {sub_cond}"
                bindings.extend(sub_bind)
            return cond, bindings
        if isinstance(pattern, A.StructPattern):
            struct_swift = self._struct_swift_name(pattern.struct_name)
            cond = f"({expr_text} is {struct_swift})"
            bindings = []
            struct = self._find_struct_decl(pattern.struct_name)
            fields = {}
            if struct is not None:
                fields = {f.name: f.type for f in struct.fields}
            for fname, sub, _span in pattern.fields:
                sub_cond, sub_bind = self._pattern_condition(
                    sub, f"{expr_text}.{self._mangle(fname)}",
                    fields.get(fname))
                if sub_cond:
                    cond += f" && {sub_cond}"
                bindings.extend(sub_bind)
            return cond, bindings
        if isinstance(pattern, A.ListPattern):
            cond = f"({expr_text}.count == {len(pattern.elements)})"
            bindings = []
            elem = typ.params[0] if typ is not None and typ.params else None
            for i, sub in enumerate(pattern.elements):
                sub_cond, sub_bind = self._pattern_condition(
                    sub, f"{expr_text}[{i}]", elem)
                if sub_cond:
                    cond += f" && {sub_cond}"
                bindings.extend(sub_bind)
            return cond, bindings
        if isinstance(pattern, A.OrPattern):
            conds = []
            all_bindings: list = []
            for sub in pattern.patterns:
                sub_cond, sub_bind = self._pattern_condition(sub, expr_text,
                                                             typ)
                conds.append(sub_cond if sub_cond else "true")
                all_bindings.append(sub_bind)
            cond = "(" + " || ".join(conds) + ")"
            # A name bound by several branches is the value from the
            # branch that matched (a nested ternary over the branch
            # conditions); the checker requires every branch to bind
            # the same names.
            merged: dict[str, tuple[str, object]] = {}
            for sub_cond, sub_bind in zip(conds, all_bindings):
                for name, expr, typ in sub_bind:
                    if name not in merged:
                        merged[name] = (expr, typ)
                        merged[name + "\x00conds"] = [(sub_cond, expr)]
                    else:
                        merged[name + "\x00conds"].append((sub_cond, expr))
            bindings = []
            for name, (expr, typ) in list(merged.items()):
                if "\x00" in name:
                    continue
                branches = merged[name + "\x00conds"]
                if len(branches) == 1:
                    bindings.append((name, expr, typ))
                else:
                    text = branches[-1][1]
                    for bcond, bexpr in reversed(branches[:-1]):
                        text = f"({bcond} ? {bexpr} : {text})"
                    bindings.append((name, text, typ))
            return cond, bindings
        self._fail(f"cannot emit pattern {type(pattern).__name__}")

    # ------------------------------------------------------------ propagate (D7)

    def _propagate_unwrapped(self, prop: A.Propagate) -> str:
        """D7: `?` at the end of a statement RHS. Emits the temp
        assignment + the early return as hoisted lines before the
        statement, and returns the text of the unwrapped value.

        A `Result` operand returns the `Err` itself from a
        Result-returning function; a nullable operand returns `nil`
        from a nullable-returning function. The mismatched kinds
        (D30) and a nullable `Result` (G-M2-6) are clean
        `EmitterError`s - the checker should have rejected them, and
        there is no defined early-return value to invent."""
        operand = prop.expr
        t = self._type_of(operand)
        ctx = self._fn_ctx[-1] if self._fn_ctx else None
        if ctx is None:
            self._fail("`?` outside a function (the checker should "
                       "have rejected it)")
        ret = ctx["return_type"]
        temp = self._new_temp_name()
        text = self.emit_expr(operand, 0)
        temp_type = self._swift_type(t)
        if ctx.get("in_handler"):
            # A handler returns nothing, so `?` just exits the
            # handler (a bare `return`) - there is no value to
            # propagate. (A handler that may exit early without
            # answering is the discord checker's E2010, not the
            # emitter's problem.)
            if t.name == "Result" and t.params and not t.nullable:
                self._hoists_add([
                    f"let {temp}: {temp_type} = {text}",
                    f"if {temp}.isErr() {{",
                    "  return",
                    "}",
                ])
                # The unwrapped value lives in `._value` (the
                # Kotlin twin's spelling; there is no `.okValue`
                # field on either runtime's Result).
                return f"{temp}._value"
            if t.nullable and t.name != "Result":
                self._hoists_add([
                    f"let {temp}: {temp_type} = {text}",
                    f"if {temp} == nil {{",
                    "  return",
                    "}",
                ])
                # Swift does not narrow a `let` optional after an
                # `if == nil { return }` check (Kotlin's smart
                # cast does), so the use site force-unwraps.
                return f"{temp}!"
            if t.name == "Result" and t.nullable:
                self._fail("`?` on a nullable `Result` has no defined "
                           "meaning (G-M2-6) - unwrap it first, then "
                           "propagate the `Result`")
            self._fail("`?` needs a `Result[T, E]` or a `T?` value")
        if t.name == "Result" and t.params:
            if t.nullable:
                self._fail("`?` on a nullable `Result` has no defined "
                           "meaning (G-M2-6) - unwrap it first, then "
                           "propagate the `Result`")
            if ret is None or ret.name != "Result":
                self._fail("`?` on a `Result` value inside a function "
                           "that does not return a `Result` (D30 - the "
                           "checker should have rejected this)")
            self._hoists_add([
                f"let {temp}: {temp_type} = {text}",
                f"if {temp}.isErr() {{",
                f"  return {temp}",
                "}",
            ])
            return f"{temp}._value"
        if t.nullable:
            if ret is None or not ret.nullable:
                self._fail("`?` on a nullable value inside a function "
                           "that does not return a nullable (D30 - the "
                           "checker should have rejected this)")
            self._hoists_add([
                f"let {temp}: {temp_type} = {text}",
                f"if {temp} == nil {{",
                "  return nil",
                "}",
            ])
            # Swift does not narrow a `let` optional after an
            # `if == nil { return }` check (Kotlin's smart cast
            # does), so the use site force-unwraps.
            return f"{temp}!"
        self._fail("`?` needs a `Result[T, E]` or a `T?` value")

    # ------------------------------------------------------------ module calls

    def _emit_module_call(self, node: A.Call,
                          binding: _Binding) -> tuple[str, int]:
        if binding.kind == "file-module":
            # A function in an imported .newr file: a plain call on
            # the imported module's namespace enum (K1: one `.swift`
            # per imported `.newr`, named by its file stem). Struct
            # construction through a file module uses the memberwise
            # initializer with field labels (Swift has no
            # positional struct construction).
            ref = self._file_module_class(binding)
            name = node.func.name
            sub = self.program.modules.get(binding.swift)
            if sub is not None:
                for s in sub.structs:
                    if s.name == name:
                        order = [f.name for f in s.fields]
                        values: dict[str, str] = {}
                        for a, f in zip(node.args, order):
                            values[f] = self.emit_expr(a, 0)
                        for kname, value, _span in node.kwargs:
                            values[kname] = self.emit_expr(value, 0)
                        parts = [f"{self._mangle(f)}: {values[f]}"
                                 for f in order if f in values]
                        return (f"{ref}.{self._mangle(name)}"
                                f"({', '.join(parts)})", _PREC["primary"])
            args = [self.emit_expr(a, 0) for a in node.args]
            kwargs = self._emit_module_kwargs(node, sub)
            # Every newr function can throw, and a file module's
            # functions are `static func ... throws` - so the call
            # takes `try`, exactly like a local user-fn call. (The
            # struct-construction path above takes none: the
            # memberwise initializer does not throw.)
            return (f"try {ref}.{self._mangle(name)}"
                    f"({', '.join(args + kwargs)})", _PREC["primary"])
        real = binding.module or binding.swift
        if real == "file":
            name = node.func.name
            if name in ("read", "write", "append"):
                # File I/O throws (a missing file, a failed write).
                self._need_rt(f"file{name.capitalize()}")
                args = [self.emit_expr(a, 0) for a in node.args]
                return (f"try NewrRt.file{name.capitalize()}"
                        f"({', '.join(args)})", _PREC["primary"])
            if name == "exists":
                self._need_rt("fileExists")
                return (f"NewrRt.fileExists"
                        f"({self.emit_expr(node.args[0], 0)})",
                        _PREC["primary"])
            self._fail(f"module `file` has no function `{name}`")
        if real == "db":
            args = [self.emit_expr(a, 0) for a in node.args]
            return self._emit_db_call(node, args)
        if real == "http":
            args = [self.emit_expr(a, 0) for a in node.args]
            return self._emit_http_call(node, args)
        if real == "json":
            args = [self.emit_expr(a, 0) for a in node.args]
            return self._emit_json_call(node, args)
        if real == "ui":
            args = [self.emit_expr(a, 0) for a in node.args]
            return self._emit_ui_call(node, args)
        args = [self.emit_expr(a, 0) for a in node.args]
        return self._emit_module_call_text(real, binding.swift,
                                           node.func.name, args)

    def _emit_module_kwargs(self, node: A.Call,
                            sub: A.Program | None) -> list[str]:
        """Keyword arguments for a file-module fn call, reordered
        into position using the module's fn declaration."""
        if not node.kwargs or sub is None:
            return []
        fn = next((f for f in sub.functions
                   if f.name == node.func.name), None)
        if fn is None:
            self._fail(
                "internal error: cannot find fn "
                f"`{node.func.name}` for keyword arguments")
        order = [p.name for p in fn.params]
        values: list[str] = [""] * len(order)
        for kname, value, _span in node.kwargs:
            idx = order.index(kname)
            values[idx] = self.emit_expr(value, 0)
        if any(v == "" for v in values):
            self._fail(
                "internal error: missing keyword argument in call")
        return values

    def _emit_module_call_text(self, real: str, ref: str, name: str,
                               args: list[str]) -> tuple[str, int]:
        """The Swift call text for a named-module function. `real` is
        the module name (for dispatch); `ref` is the Swift reference
        (the alias, when the import is aliased)."""
        if real == "math":
            if name == "sqrt":
                # Parenthesised: `-4.0.squareRoot()` parses as
                # `-(4.0.squareRoot())`, not `(-4.0).squareRoot()`.
                return f"({args[0]}).squareRoot()", _PREC["primary"]
            if name == "floor":
                self._need_rt("toInt")
                return (f"try NewrRt.toInt(({args[0]}).rounded(.down))",
                        _PREC["primary"])
            if name == "ceil":
                self._need_rt("toInt")
                return (f"try NewrRt.toInt(({args[0]}).rounded(.up))",
                        _PREC["primary"])
        if real == "time":
            if name == "now":
                # Seconds since the epoch, as an Int64. No runtime
                # helper needed - Foundation's Date gives it
                # directly (the Kotlin twin goes through checkInt
                # because System.currentTimeMillis is a Long).
                self._uses_foundation = True
                return ("Int64(Date().timeIntervalSince1970)",
                        _PREC["primary"])
            if name == "format":
                self._need_rt("timeFormat")
                return (f"try NewrRt.timeFormat({args[0]}, {args[1]})",
                        _PREC["primary"])
        if real == "random":
            if name == "int":
                self._need_rt("randomInt")
                return (f"try NewrRt.randomInt({args[0]}, {args[1]})",
                        _PREC["primary"])
            if name == "choice":
                self._need_rt("randomChoice")
                return (f"try NewrRt.randomChoice({args[0]})",
                        _PREC["primary"])
            if name == "shuffle":
                # randomShuffle takes the list `inout` (Swift
                # arrays are value types, unlike the Kotlin
                # twin's mutable lists). It never throws (a
                # shuffle cannot fail), so no `try` here.
                self._need_rt("randomShuffle")
                return (f"NewrRt.randomShuffle(&{args[0]})",
                        _PREC["primary"])
        if real == "env":
            if name == "get":
                self._need_rt("envGet")
                if len(args) == 2:
                    return (f"NewrRt.envGet({args[0]}, {args[1]})",
                            _PREC["primary"])
                return f"NewrRt.envGet({args[0]})", _PREC["primary"]
        self._fail(f"module `{real}` has no function `{name}`")

    def _emit_db_call(self, node: A.Call,
                      args: list[str]) -> tuple[str, int]:
        """`db.*` calls (SPEC.md section 12.5): runtime helpers in
        NewrRt.swift over SQLite, the Swift twin of the Kotlin
        ones in NewrRt.kt. Handles are Int64s, fd-style. The
        checker (db_check) has already validated the call, so the
        arity here is trusted. Every db call can fail (SQL errors,
        a closed handle), so every one takes `try`. `db.query`
        maps each returned `[Any?]` row to the row struct with
        `as!` casts (a nullable field stays optional, so a NULL
        survives the cast)."""
        name = node.func.name
        self._need_sqlite()
        if name == "open":
            self._need_rt("dbOpen")
            return f"try NewrRt.dbOpen({args[0]})", _PREC["primary"]
        if name == "exec":
            self._need_rt("dbExec")
            rest = ", ".join(args[2:])
            return (f"try NewrRt.dbExec({args[0]}, {args[1]}, "
                    f"[{rest}])", _PREC["primary"])
        if name == "query":
            self._need_rt("dbQuery")
            swift_struct, decl = self._db_row_struct(node)
            names = [_swift_str(f.name) for f in decl.fields]
            types = [_swift_str(self._db_field_type(f.type))
                     for f in decl.fields]
            casts = ", ".join(
                f"{self._mangle(f.name)}: row[{i}] as! "
                f"{self._swift_boxed_type(f.type)}"
                for i, f in enumerate(decl.fields))
            names_lit = "[" + ", ".join(names) + "]"
            types_lit = "[" + ", ".join(types) + "]"
            rest = ", ".join(args[2:])
            return (f"try NewrRt.dbQuery({args[0]}, {args[1]}, "
                    f"[{rest}], {names_lit}, {types_lit})"
                    f".map {{ row in {swift_struct}({casts}) }}",
                    _PREC["primary"])
        if name == "begin":
            self._need_rt("dbBegin")
            return f"try NewrRt.dbBegin({args[0]})", _PREC["primary"]
        if name == "commit":
            self._need_rt("dbCommit")
            return f"try NewrRt.dbCommit({args[0]})", _PREC["primary"]
        if name == "rollback":
            self._need_rt("dbRollback")
            return f"try NewrRt.dbRollback({args[0]})", _PREC["primary"]
        if name == "last_id":
            self._need_rt("dbLastId")
            return f"try NewrRt.dbLastId({args[0]})", _PREC["primary"]
        if name == "close":
            self._need_rt("dbClose")
            return f"try NewrRt.dbClose({args[0]})", _PREC["primary"]
        self._fail(f"module `db` has no function `{name}`")

    def _db_row_struct(self, node: A.Call) -> tuple[str, A.StructDecl]:
        """The (Swift constructor, decl) of the row struct for a
        `db.query` call. The row type comes from `node.expr_type`,
        set by db_check to `list[Row]`. A struct from an imported
        file module resolves to its qualified type name."""
        t = self._type_of(node)
        if t.name != "list" or not t.params:
            self._fail("internal: db.query without a list[Row] type")
        row_name = t.params[0].name
        decl = self.structs.get(row_name)
        if decl is not None:
            return self._struct_swift_name(row_name), decl
        for bound, sub in self.program.modules.items():
            for s in sub.structs:
                if s.name == row_name:
                    return self._struct_swift_name(row_name), s
        self._fail(f"db.query: row struct `{row_name}` not found")

    @staticmethod
    def _db_field_type(t: Type) -> str:
        """The runtime type string for a row field: the base name,
        with `?` when nullable. Row fields are only int/float/str/
        bool (db_check enforces it), so no deeper shape is needed."""
        return t.name + ("?" if t.nullable else "")

    # ------------------------------------------------------------ http/json
    # shapes

    def _struct_decl(self, name: str) -> A.StructDecl:
        """The StructDecl for a struct type name (full name, then
        the short name after a dot, then imported file modules),
        mirroring the Kotlin emitter's `_struct_decl`."""
        short = name.rsplit(".", 1)[-1] if "." in name else name
        decl = self.structs.get(name) or self.structs.get(short)
        if decl is not None:
            return decl
        for sub in self.program.modules.values():
            for s in sub.structs:
                if s.name == short:
                    return s
        self._fail(f"struct `{name}` not found")

    def _shape_literal(self, t: Type) -> str:
        """Swift source for the shape descriptor of a static type
        (SPEC.md sections 12.6, 12.7), the Swift twin of the
        Kotlin emitter's `_shape_literal`: a scalar is `"int"` /
        `"float"` / `"str"` / `"bool"` / `"none"`, a nullable is
        `["?", inner]`, a list is `["list", elem]`, a dict is
        `["dict", value]`, a struct is `["struct", factory,
        [["field", shape], ...]]` in declaration order, where
        `factory` is a closure building the struct from its field
        values in order (`{ (vals: [Any?]) -> Any? in Todo(title:
        vals[0] as! String, ...) }`). The factory returns `Any?`,
        not the struct type: Swift function types are reified, so
        a `([Any?]) -> Todo` closure cannot be cast to
        `([Any?]) -> Any?` at runtime (verified by probe - the
        cast returns nil), while the `Any?` form casts cleanly.
        The runtime walks the shape for json.encode/decode and
        for building the http request/response structs."""
        if t.nullable:
            inner = Type(t.name, t.params)
            return f"[\"?\", {self._shape_literal(inner)}]"
        if t.name in ("int", "float", "str", "bool", "none"):
            return _swift_str(t.name)
        if t.name == "list":
            if len(t.params) != 1:
                self._fail(f"internal: list type without one element "
                           f"type: `{t}`")
            return f"[\"list\", {self._shape_literal(t.params[0])}]"
        if t.name == "dict":
            if len(t.params) != 2:
                self._fail(f"internal: dict type without two params: "
                           f"`{t}`")
            return f"[\"dict\", {self._shape_literal(t.params[1])}]"
        if t.name in ("fn", "Result", "set", "error", "duration"):
            self._fail(f"internal: type `{t}` has no JSON shape")
        decl = self._struct_decl(t.name)
        swift_name = self._struct_swift_name(t.name)
        fields = ", ".join(
            f"[{_swift_str(f.name)}, {self._shape_literal(f.type)}]"
            for f in decl.fields)
        casts = ", ".join(
            f"{self._mangle(f.name)}: vals[{i}] as! "
            f"{self._swift_boxed_type(f.type)}"
            for i, f in enumerate(decl.fields))
        factory = (f"{{ (vals: [Any?]) -> Any? in "
                   f"{swift_name}({casts}) }}")
        return (f"[\"struct\", {factory}, "
                f"[{fields}]]")

    def _http_handler_request_type(self, handler_arg: A.Expr) -> Type:
        """The request struct type of a route handler: the parameter
        type of an inline lambda, or the first parameter of the fn
        type of a let-bound lambda variable (the checker tracks
        let-bound lambdas the same way, in http_check._lambdas).
        A named function is not a handler in M8b."""
        if isinstance(handler_arg, A.Lambda):
            if len(handler_arg.params) != 1:
                self._fail("a route handler takes exactly one "
                           "parameter (the request)",
                           span=handler_arg.span)
            return handler_arg.params[0].type
        if isinstance(handler_arg, A.Name):
            binding = self._lookup(handler_arg.name)
            if binding is not None and binding.type is not None:
                t = binding.type
                if t.name == "fn" and t.params:
                    return t.params[0]
            self._fail(f"route handler `{handler_arg.name}` is not a "
                       "lambda", span=handler_arg.span)
        self._fail("a route handler must be a lambda",
                   span=handler_arg.span)

    def _emit_http_call(self, node: A.Call,
                        args: list[str]) -> tuple[str, int]:
        """`http.*` calls (SPEC.md section 12.6): runtime helpers in
        NewrRt.swift. The checker (http_check) has already validated
        the call, so the arity here is trusted. Every http call can
        fail (network errors, a bad status), so every one takes
        `try`. Fetch calls carry the response struct shape from
        `node.expr_type`, set by http_check; route calls carry the
        request struct shape from the handler lambda's parameter
        type. Fetch returns `Any?` from the runtime and is cast to
        the response struct type here."""
        name = node.func.name
        if name == "route":
            req_type = self._http_handler_request_type(node.args[2])
            shape = self._shape_literal(req_type)
            self._need_rt("httpRoute")
            return (f"try NewrRt.httpRoute({args[0]}, {args[1]}, "
                    f"{args[2]}, {shape})", _PREC["primary"])
        if name == "serve":
            self._need_rt("httpServe")
            return (f"try NewrRt.httpServe({', '.join(args)})",
                    _PREC["primary"])
        if name in ("get", "post", "request"):
            t = self._type_of(node)
            shape = self._shape_literal(t)
            cast = self._swift_boxed_type(t)
            if name == "get":
                self._need_rt("httpGet")
                timeout = args[1] if len(args) > 1 else "10"
                headers = args[2] if len(args) > 2 else "nil"
                return (f"(try NewrRt.httpGet({args[0]}, {timeout}, "
                        f"{headers}, {shape}) as! {cast})",
                        _PREC["primary"])
            if name == "post":
                self._need_rt("httpPost")
                timeout = args[2] if len(args) > 2 else "10"
                headers = args[3] if len(args) > 3 else "nil"
                return (f"(try NewrRt.httpPost({args[0]}, {args[1]}, "
                        f"{timeout}, {headers}, {shape}) as! {cast})",
                        _PREC["primary"])
            self._need_rt("httpRequest")
            timeout = args[3] if len(args) > 3 else "10"
            headers = args[4] if len(args) > 4 else "nil"
            return (f"(try NewrRt.httpRequest({args[0]}, {args[1]}, "
                    f"{args[2]}, {timeout}, {headers}, {shape}) "
                    f"as! {cast})", _PREC["primary"])
        self._fail(f"module `http` has no function `{name}`")

    def _emit_json_call(self, node: A.Call,
                        args: list[str]) -> tuple[str, int]:
        """`json.*` calls (SPEC.md section 12.7): runtime helpers in
        NewrRt.swift. `json.encode` takes its shape from the
        argument's static type; `json.decode` takes its shape from
        `node.expr_type`, the expected type set by json_check, and
        the result is cast to that type here. Both can fail (a bad
        value, a parse error), so both take `try`."""
        name = node.func.name
        if name == "encode":
            shape = self._shape_literal(self._type_of(node.args[0]))
            self._need_rt("jsonEncode")
            return (f"try NewrRt.jsonEncode({args[0]}, {shape})",
                    _PREC["primary"])
        if name == "decode":
            t = self._type_of(node)
            shape = self._shape_literal(t)
            cast = self._swift_boxed_type(t)
            if t.name == "dict" and len(t.params) == 2:
                # A dict-typed decode goes through jsonDecodeDict
                # (jsonDecodeDictOpt for a nullable dict): the
                # runtime cannot name `V` itself, so the emitted
                # builder closure converts the decoded `_DictBase`
                # into the typed `Dict<V>` (see newr_rt.swift).
                # The builder names the non-nullable dict type -
                # the nullable case wraps it in Optional on return.
                dict_type = ("NewrRt.Dict<"
                             f"{self._swift_boxed_type(t.params[1])}>")
                builder = (f"{{ (base: NewrRt._DictBase) throws -> "
                           f"{dict_type} in try {dict_type}"
                           f"(fromBase: base) }}")
                if t.nullable:
                    self._need_rt("jsonDecodeDictOpt")
                    return (f"try NewrRt.jsonDecodeDictOpt({args[0]}, "
                            f"{shape}, {builder})", _PREC["primary"])
                self._need_rt("jsonDecodeDict")
                return (f"try NewrRt.jsonDecodeDict({args[0]}, "
                        f"{shape}, {builder})", _PREC["primary"])
            self._need_rt("jsonDecode")
            return (f"(try NewrRt.jsonDecode({args[0]}, {shape}) "
                    f"as! {cast})", _PREC["primary"])
        self._fail(f"module `json` has no function `{name}`")

    def _emit_ui_call(self, node: A.Call,
                      args: list[str]) -> tuple[str, int]:
        """`ui.*` calls (SPEC.md section 12.8): runtime helpers in
        NewrRt.swift. The checker (ui_check) has already validated
        the call, so the arity here is trusted. Constructors build
        a `NewrRt.Widget`; `render` is the pure HTML core; `show`
        and `run` open a window on the JVM targets - on Swift
        there is no native window in a plain `swiftc` build, so
        the runtime defines them to print the rendered HTML (a
        documented divergence; see the runtime contract in the
        module docstring)."""
        name = node.func.name
        if name in ("text", "button", "input", "list", "image", "row",
                    "column"):
            self._need_rt(f"ui{name.capitalize()}")
            return (f"NewrRt.ui{name.capitalize()}({', '.join(args)})",
                    _PREC["primary"])
        if name in ("render", "show", "run"):
            # uiRender/uiShow/uiRun throw (an unknown widget kind,
            # or a throwing view closure), so the call takes `try`.
            self._need_rt(f"ui{name.capitalize()}")
            return (f"try NewrRt.ui{name.capitalize()}"
                    f"({', '.join(args)})",
                    _PREC["primary"])
        self._fail(f"module `ui` has no function `{name}`")

    def _emit_module_member(self, node: A.Member,
                            binding: _Binding) -> tuple[str, int]:
        """A named-module member used as a value: a constant, or a
        function (which becomes a closure, D29). `binding.module` is
        the real module name (for dispatch); `binding.swift` is the
        Swift reference (the alias, when the import is aliased) -
        except for a file module, whose namespace name is the file
        stem (`_file_module_class`)."""
        real = binding.module or binding.swift
        ref = self._file_module_class(binding)
        t = self._type_of(node)
        if t.name == "fn":
            if binding.kind == "file-module":
                # A function in an imported .newr file, used as a
                # value: a reference to the namespace enum's static
                # function (`ShopItems.priceOf` - a function value,
                # no cast: the expected fn type comes from the
                # context).
                return (f"{ref}.{self._mangle(node.name)}",
                        _PREC["primary"])
            # A module function as a first-class value: wrap the
            # call in a closure with explicit parameter types (the
            # call text comes from _emit_module_call_text, so the
            # closure body is exactly the call).
            if real == "file" and node.name in ("read", "write", "append"):
                self._fail(f"`file.{node.name}` cannot be used as a "
                           "value (it needs a statement - the "
                           "Kotlin twin refuses it too)")
            params = t.params[:-1]  # the last param is the return type
            names = [f"_a{i}" for i in range(len(params))]
            call, _prec = self._emit_module_call_text(
                real, ref, node.name, names)
            typed = ", ".join(
                f"{n}: {self._swift_boxed_type(pt)}"
                for n, pt in zip(names, params))
            ret_text = self._swift_type(t.params[-1])
            if names:
                return (f"{{ ({typed}) throws -> {ret_text} in "
                        f"{call} }}", _PREC["primary"])
            return (f"{{ () throws -> {ret_text} in {call} }}",
                    _PREC["primary"])
        if real == "env" and node.name == "args":
            # `env.args` reads CommandLine.arguments directly - no
            # setup is needed (the Kotlin twin patches a
            # setMainArgs call into main() because its runtime
            # needs it; the Swift runtime reads the process
            # arguments itself).
            self._need_rt("envArgs")
            return "NewrRt.envArgs()", _PREC["primary"]
        if real == "math" and node.name in ("pi", "e"):
            # Swift has no `Double.e`; the literal is the
            # correctly-rounded double for e. The `as Double`
            # matters: a bare `2.718281828459045` in a comparison
            # against another literal is ambiguous (Foundation's
            # NSNumber/Decimal `<` compete with Double's), while
            # `Double.pi` is already typed.
            return ("Double.pi" if node.name == "pi"
                    else "(2.718281828459045 as Double)",
                    _PREC["primary"])
        if binding.kind == "file-module":
            # An imported `pub const` / `pub let` used as a value
            # (M9 L6): a qualified read of the defining module
            # namespace's property. A non-pub const never reaches
            # here (the checker rejects it with E3005), but the
            # `pub` check keeps the emitter honest if it ever does.
            sub = self.program.modules.get(binding.swift)
            if sub is not None:
                decl = next((s for s in sub.stmts
                             if isinstance(s, (A.Let, A.Const))
                             and s.name == node.name and s.pub), None)
                if decl is not None:
                    return (f"{ref}.{self._mangle(node.name)}",
                            _PREC["primary"])
        self._fail(f"module `{real}` has no value member `{node.name}`")

    # ------------------------------------------------------------ store calls

    def _store_key_expr(self, arg) -> str:
        """The key expression for a store call: an entity (user /
        member) contributes its id string (the key column is a
        str); a str is used as-is."""
        t = self._type_of(arg)
        text = self.emit_expr(arg, 0)
        if t.name in ("user", "member"):
            return f"String({text}.id)"
        if t.name == "str":
            return text
        return f"NewrRt.toStr({text})"

    def _emit_store_call(self, node: A.Call,
                         binding: _Binding) -> tuple[str, int]:
        """`economy.balance(user)` etc. -> `bot.<store>_<op>(...)`
        (D17/P11, the Swift twin of the Kotlin one). Every mutation
        takes its idempotency `key:`; the checker enforces that it
        is present. The bot instance only exists inside a handler,
        so a store call at the top level, inside a (sync)
        top-level fn, or inside a lambda is a clean E4001 instead
        of uncompilable code. (The bot section defines the `bot`
        instance; until it lands, a bot program fails at
        _emit_bot_file before any store call is reached.)"""
        store_name = (node.func.obj.name
                      if isinstance(node.func, A.Member)
                      and isinstance(node.func.obj, A.Name)
                      else binding.swift)
        method = node.func.name
        ctx = self._fn_ctx[-1] if self._fn_ctx else None
        if ctx is None or not ctx.get("in_handler"):
            self._fail(
                f"a store call (`{store_name}.{method}`) is only "
                "possible inside a command, event, or task handler - "
                "top-level functions and statements run outside the "
                "bot's handler context",
                span=node.span)
        key_arg = {name: value for name, value, _span in node.kwargs}.get("key")
        key = (self.emit_expr(key_arg, 0) if key_arg is not None else None)
        if method == "balance":
            return (f"bot.{store_name}_balance("
                    f"{self._store_key_expr(node.args[0])})",
                    _PREC["primary"])
        if method == "credit":
            return (f"bot.{store_name}_credit("
                    f"{self._store_key_expr(node.args[0])}, "
                    f"{self.emit_expr(node.args[1], 0)}, {key})",
                    _PREC["primary"])
        if method == "debit":
            return (f"bot.{store_name}_debit("
                    f"{self._store_key_expr(node.args[0])}, "
                    f"{self.emit_expr(node.args[1], 0)}, {key})",
                    _PREC["primary"])
        if method == "transfer":
            return (f"bot.{store_name}_transfer("
                    f"{self._store_key_expr(node.args[0])}, "
                    f"{self._store_key_expr(node.args[1])}, "
                    f"{self.emit_expr(node.args[2], 0)}, {key})",
                    _PREC["primary"])
        if method == "get":
            table = node.args[0]
            if not isinstance(table, A.Lit) or not isinstance(table.value, str):
                self._fail("`get`'s table must be a string literal "
                           "naming a declared table")
            binding = self._lookup(table.value)
            if binding is None or binding.kind != "struct":
                self._fail(f"unknown table `{table.value}`")
            return (f"(bot.{store_name}_get("
                    f"{self.emit_expr(table, 0)}, "
                    f"{self.emit_expr(node.args[1], 0)}) "
                    f"as! {binding.swift})",
                    _PREC["primary"])
        if method == "set":
            table = node.args[0]
            if not isinstance(table, A.Lit) or not isinstance(table.value, str):
                self._fail("`set`'s table must be a string literal "
                           "naming a declared table")
            return (f"bot.{store_name}_set({self.emit_expr(table, 0)}, "
                    f"{self.emit_expr(node.args[1], 0)})",
                    _PREC["primary"])
        if method == "delete":
            table = node.args[0]
            if not isinstance(table, A.Lit) or not isinstance(table.value, str):
                self._fail("`delete`'s table must be a string literal "
                           "naming a declared table")
            return (f"bot.{store_name}_delete({self.emit_expr(table, 0)}, "
                    f"{self.emit_expr(node.args[1], 0)})",
                    _PREC["primary"])
        self._fail(f"store `{store_name}` has no operation `{method}`")

    # ------------------------------------------------------------ t() and embeds

    def _strings_index(self) -> tuple[dict[str, dict[str, A.StringsEntry]], str]:
        """All strings blocks (main program + imported modules):
        locale -> key -> entry; and the default locale (the first
        declared, D16)."""
        index: dict[str, dict[str, A.StringsEntry]] = {}
        order: list[str] = []
        programs = [self.program] + list(self.program.modules.values())
        for prog in programs:
            for decl in prog.strings:
                if decl.locale not in index:
                    index[decl.locale] = {}
                    order.append(decl.locale)
                for entry in decl.entries:
                    index[decl.locale][entry.key] = entry
        return index, (order[0] if order else "en")

    def _emit_t_call(self, node: A.TCall) -> tuple[str, int]:
        """`t("key", name: expr, ...)` -> `_t("key", <locale>, {...})`
        (D16, the Swift twin of the Kotlin one). Template
        placeholders that are handler bindings (user, guild, ...)
        are auto-passed in their interpolation form; the rest must
        be explicit arguments (the checker enforces it - E2009).
        The kwargs dict is built with `dictOf` (a Swift dictionary
        literal would reject duplicate keys silently, and the
        runtime's dictOf keeps insertion order). (The bot section
        defines `_t`; until it lands, a bot program fails at
        _emit_bot_file before any t() call is reached.)"""
        index, _default = self._strings_index()
        entry = None
        for locale_entries in index.values():
            if node.key in locale_entries:
                entry = locale_entries[node.key]
                break
        if entry is None:
            self._fail(f"unknown strings key `{node.key}` (the checker "
                       "should have rejected it)")
        locale = (self._handler_ctx_stack[-1]["locale"]
                  if self._handler_ctx_stack else None) or "_DEFAULT_LOCALE"
        explicit = {name: value for name, value, _span in node.args}
        kwargs: list[str] = []
        for name, value in explicit.items():
            kwargs.append(f"{_swift_str(name)}, {self.emit_expr(value, 0)}")
        for placeholder in entry.placeholders:
            if placeholder in explicit:
                continue
            binding = self._lookup(placeholder)
            if binding is not None and binding.kind == "handler":
                kwargs.append(f"{_swift_str(placeholder)}, "
                              f"{binding.interp_form()}")
                continue
            self._fail(f"`t(\"{node.key}\")` needs an argument for "
                       f"placeholder `{placeholder}` (the checker "
                       "should have rejected it)")
        self._need_rt("dictOf")
        args = ", ".join([_swift_str(node.key), locale,
                          "(NewrRt.dictOf("
                          + ", ".join(kwargs)
                          + ") as NewrRt.Dict<Any?>)"])
        return f"_t({args})", _PREC["primary"]

    def _emit_embed(self, node: A.EmbedExpr) -> tuple[str, int]:
        # An embed as a value (SPEC §13.7: an `embed:` block is an
        # expression, e.g. `let card: embed = embed: ...`): build it
        # on hoisted lines before the enclosing statement and use
        # the fresh variable name (a fixed `embed` name would be a
        # redeclaration if two embeds appear in one block).
        # (The bot section defines the embed builder; until it
        # lands, a bot program fails at _emit_bot_file first.)
        lines, name = self._emit_embed_lines(node, 0)
        self._hoists.append(lines)
        return name, _PREC["primary"]

    def _emit_embed_lines(self, node: A.EmbedExpr, indent: int) -> tuple[list[str], str]:
        """Build an embed on the lines before the send call.
        Returns the lines and the embed variable's name (a fresh
        temp per embed). The bot section fills in the SwiftDisc
        builder calls; this stub keeps the shape so the core
        emitter's structure is complete."""
        self._fail(
            "embed expressions need the Swift bot emitter "
            "(SwiftDisc mapping - in progress)")

    # ------------------------------------------------------------ functions

    def _emit_fn(self, decl: A.FnDecl, indent: int = 0) -> list[str]:
        p = "  " * indent
        binding = self._lookup(decl.name)
        swift_name = binding.swift if binding is not None \
            else self._mangle(decl.name)
        self._push_scope()
        saved_used = self._fn_used
        self._fn_used = set()
        params = [self._bind_fresh(prm.name, type=prm.type, kind="param")
                  for prm in decl.params]
        # Parameters take `_` (no external label): newr calls are
        # positional, so `add(2, 2)` must compile against
        # `func add(_ a: Int64, _ b: Int64)` - without the `_`,
        # Swift requires `add(a: 2, b: 2)` at every call site.
        sig = ", ".join(f"_ {b.swift}: {self._swift_type(b.type)}"
                        for b in params)
        requires: list = []
        ensures: list = []
        i = 0
        body = decl.body
        while i < len(body) and isinstance(body[i], (A.Require, A.Ensure)):
            if isinstance(body[i], A.Require):
                requires.append(body[i])
            else:
                ensures.append(body[i])
            i += 1
        rest = body[i:]
        ret = decl.return_type
        is_void = ret is None or _is_none(ret)
        # Every newr function can throw, so every Swift function
        # is `throws` (a non-throwing Swift function is a subtype
        # of a throwing one, so this is always safe). A `none`
        # return has no return type at all (Void).
        ret_text = f" -> {self._swift_type(ret)}" if not is_void else ""
        if ensures:
            # `result` in an `ensures` clause reads `_newrResult`.
            self._scopes[-1]["result"] = _Binding(swift="_newrResult",
                                                  type=ret,
                                                  kind="local")
            self._fn_used.add("_newrResult")
        self._fn_ctx.append({"return_type": ret,
                             "ensures": ensures, "in_handler": False})
        if requires or ensures:
            # The contract checks below throw NewrError.
            self._need_rt("NewrError")
        # A file module's functions live in its namespace enum, so
        # they are `static` (a plain `func` there is an instance
        # method, and `Helpers.triple(7)` does not compile); the
        # entry file's functions are free functions.
        static = "" if self._is_main_file else "static "
        lines = [f"{p}{static}func {swift_name}({sig}) throws{ret_text} {{"]
        bp = "  " * (indent + 1)
        body_lines: list[str] = []
        if ensures:
            # `_newrResult` is declared ONCE, at the top of the
            # function - every `return` assigns it (a `let` per
            # return would be a redeclaration). A void function
            # still gets one (of type Void?) so its `ensures`
            # clauses can read `result`. Non-void results start at
            # their type's default (Swift has no uninitialised
            # locals); the implicit-return path below assigns it
            # the same default before checking.
            if is_void:
                body_lines.append(f"{bp}var _newrResult: Void? = nil")
            else:
                default = self._swift_default(ret)
                if default is None:
                    self._fail(
                        f"`ensures` on a function returning `{ret}` "
                        "is not supported in the Swift emitter (no "
                        "default value for the result)")
                body_lines.append(
                    f"{bp}var _newrResult: {self._swift_type(ret)} = "
                    f"{default}")
        for req in requires:
            cond = self.emit_expr(req.cond, 0)
            body_lines.append(f"{bp}if !({cond}) {{")
            body_lines.append(
                f"{bp}  throw NewrRt.NewrError("
                f"{_swift_str('requires failed: ' + cond)})")
            body_lines.append(f"{bp}}}")
        body_lines.extend(self._emit_block(rest, indent + 1,
                                           new_scope=False))
        if ensures and not (rest and isinstance(rest[-1], A.Return)):
            # The implicit return (falling off the end) is also a
            # return - check the `ensures` against the default
            # result.
            if ret is None or _is_none(ret):
                body_lines.append(f"{bp}_newrResult = nil")
            else:
                default = self._swift_default(ret)
                if default is None:
                    self._fail(
                        f"`ensures` on a function returning `{ret}` "
                        "is not supported in the Swift emitter (no "
                        "default value for the result)")
                body_lines.append(
                    f"{bp}_newrResult = {default}")
            body_lines.extend(self._ensures_check_lines(ensures, indent + 1))
            if ret is None or _is_none(ret):
                body_lines.append(f"{bp}return")
            else:
                body_lines.append(f"{bp}return _newrResult")
        lines.extend(body_lines)
        lines.append(f"{p}}}")
        self._fn_ctx.pop()
        self._fn_used = saved_used
        self._pop_scope()
        return lines

    # ------------------------------------------------------------ types / decls

    def _swift_default(self, t: Type) -> str | None:
        """The default value for a value of type `t`, or None when
        the type has no literal default (a struct, enum, fn, error
        or Result - only a reference default exists, which Swift
        cannot spell for a non-nullable type). Callers that need a
        value for such a type fail cleanly instead. List/dict/set
        defaults are written with the type known from context (an
        explicit annotation or a closure return type), so the
        literal infers."""
        if t is None or t.nullable or t.name in ("none", "object"):
            return "nil"
        if _is_int(t) or t.name == "duration":
            return "0"
        if _is_float(t):
            return "0.0"
        if _is_bool(t):
            return "false"
        if _is_str(t):
            return '""'
        if t.name == "list":
            return "[]"
        if t.name == "dict":
            return (f"NewrRt.Dict<{self._swift_boxed_type(t.params[1])}>()")
        if t.name == "set":
            return f"Set<{self._swift_boxed_type(t.params[0])}>()"
        return None

    def _enum_union_fields(self, decl: A.EnumDecl) -> dict[str, Type]:
        """The union of all variants' fields: name -> type. When
        two variants share a field name with DIFFERENT types, the
        union type is Object (name "object" - the emitter casts on
        access; the field's declared type still wins in the
        variant's factory method and in match bindings)."""
        union: dict[str, Type | None] = {}
        for var in decl.variants:
            for f in var.fields:
                if f.name in union:
                    if union[f.name] is not None and union[f.name] != f.type:
                        union[f.name] = None  # conflicting types
                else:
                    union[f.name] = f.type
        return {name: (t if t is not None else Type("object"))
                for name, t in union.items()}

    def _emit_struct(self, decl: A.StructDecl, indent: int = 0) -> list[str]:
        """A struct is a Swift `struct` (N6, the Swift twin of
        Kotlin's `data class`): value semantics, a memberwise
        initializer for free, and structural equality - but Swift
        only synthesizes `==` when every field is Equatable, so a
        manual `==` is emitted (fields that are not Equatable -
        Result, dict, object, fn - compare through `NewrRt.eq`).
        The `description` renders the newr form (`Point(x: 1, y:
        2)`, field values through `NewrRt.toStr`). Fields are
        `let` - newr structs are immutable. An empty struct gets
        a trivial `==` and `description`. Every struct is also
        `Hashable` (a struct must be usable in a `set`, e.g.
        `Set<Point>` in type_model.newr): the `hash(into:)` is
        manual, through `NewrRt.structHash` - Swift only
        synthesizes it when every field is Hashable, and a field
        may be a Result, dict or fn, which are not."""
        p = "  " * indent
        binding = self._lookup(decl.name)
        swift_name = binding.swift if binding is not None \
            else self._mangle(decl.name)
        self._need_rt("toStr")
        self._need_rt("structHash")
        if not decl.fields:
            return [
                f"{p}struct {swift_name}: Equatable, Hashable, "
                f"CustomStringConvertible {{",
                f"{p}  static func == (lhs: {swift_name}, "
                f"rhs: {swift_name}) -> Bool {{ true }}",
                f"{p}  func hash(into hasher: inout Hasher) {{",
                f"{p}    hasher.combine(NewrRt.structHash())",
                f"{p}  }}",
                f"{p}  var description: String {{ \"{swift_name}()\" }}",
                f"{p}}}",
            ]
        params = "\n".join(
            f"{p}  let {self._mangle(f.name)}: {self._swift_type(f.type)}"
            for f in decl.fields)
        parts = ", ".join(
            f"{f.name}: \\(NewrRt.toStr({self._mangle(f.name)}))"
            for f in decl.fields)
        eq_parts = []
        for f in decl.fields:
            lhs = f"lhs.{self._mangle(f.name)}"
            rhs = f"rhs.{self._mangle(f.name)}"
            if _needs_eq(f.type):
                self._need_rt("eq")
                eq_parts.append(f"NewrRt.eq({lhs}, {rhs})")
            else:
                eq_parts.append(f"{lhs} == {rhs}")
        hash_fields = ", ".join(self._mangle(f.name)
                                for f in decl.fields)
        lines = [
            f"{p}struct {swift_name}: Equatable, Hashable, "
            f"CustomStringConvertible {{",
            params,
            f"{p}  static func == (lhs: {swift_name}, "
            f"rhs: {swift_name}) -> Bool {{",
            f"{p}    return {' && '.join(eq_parts)}",
            f"{p}  }}",
            f"{p}  func hash(into hasher: inout Hasher) {{",
            f"{p}    hasher.combine(NewrRt.structHash({hash_fields}))",
            f"{p}  }}",
            f"{p}  var description: String {{",
            f"{p}    return \"{swift_name}({parts})\"",
            f"{p}  }}",
            f"{p}}}",
        ]
        return lines

    def _enum_is_plain(self, decl: A.EnumDecl) -> bool:
        """True when every variant is fieldless: the enum becomes
        a plain Swift `enum` instead of one with associated
        values."""
        return all(not v.fields for v in decl.variants)

    def _emit_enum(self, decl: A.EnumDecl, indent: int = 0) -> list[str]:
        """A newr enum is a Swift `enum`: fieldless variants are
        plain cases, fielded variants carry their fields as
        associated values (N6, the Swift twin of Kotlin's sealed
        class). Plain enums get synthesized `==`; fielded enums
        get a manual `==` (Swift only synthesizes it when every
        associated value is Equatable, and a field may be a
        Result, dict, object or fn - those compare through
        `NewrRt.eq`). The `description` renders the newr form
        (`Shape.Circle(radius: 1.5)` / `Color.Red` for a bare
        variant). Every enum is also `Hashable` (an enum value
        must be usable in a `set`): plain enums synthesize the
        hash, fielded enums get a manual `hash(into:)` - the
        variant name plus `NewrRt.hashOf` per field, consistent
        with the manual `==` - because Swift only synthesizes it
        when every associated value is Hashable."""
        p = "  " * indent
        binding = self._lookup(decl.name)
        swift_name = binding.swift if binding is not None \
            else self._mangle(decl.name)
        self._need_rt("toStr")
        if self._enum_is_plain(decl):
            cases = ", ".join(self._mangle(v.name)
                              for v in decl.variants)
            desc_cases = "; ".join(
                f"case .{self._mangle(v.name)}: return "
                f"\"{swift_name}.{v.name}\""
                for v in decl.variants)
            return [
                f"{p}enum {swift_name}: Equatable, Hashable, "
                f"CustomStringConvertible {{",
                f"{p}  case {cases}",
                f"{p}  var description: String {{",
                f"{p}    switch self {{ {desc_cases} }}",
                f"{p}  }}",
                f"{p}}}",
            ]
        lines = [f"{p}enum {swift_name}: Equatable, Hashable, "
                 f"CustomStringConvertible {{"]
        for variant in decl.variants:
            vname = self._mangle(variant.name)
            if not variant.fields:
                lines.append(f"{p}  case {vname}")
            else:
                params = ", ".join(
                    f"{self._mangle(f.name)}: {self._swift_type(f.type)}"
                    for f in variant.fields)
                lines.append(f"{p}  case {vname}({params})")
        # Manual ==: one case per variant pair, fields compared
        # with == or NewrRt.eq; different variants are unequal.
        lines.append(f"{p}  static func == (lhs: {swift_name}, "
                     f"rhs: {swift_name}) -> Bool {{")
        lines.append(f"{p}    switch (lhs, rhs) {{")
        for variant in decl.variants:
            vname = self._mangle(variant.name)
            if not variant.fields:
                lines.append(f"{p}    case (.{vname}, .{vname}): "
                             f"return true")
                continue
            lhs_pats = ", ".join(
                f"let a{i}" for i in range(len(variant.fields)))
            rhs_pats = ", ".join(
                f"let b{i}" for i in range(len(variant.fields)))
            cmps = []
            for i, f in enumerate(variant.fields):
                if _needs_eq(f.type):
                    self._need_rt("eq")
                    cmps.append(f"NewrRt.eq(a{i}, b{i})")
                else:
                    cmps.append(f"a{i} == b{i}")
            lines.append(f"{p}    case (.{vname}({lhs_pats}), "
                         f".{vname}({rhs_pats})): "
                         f"return {' && '.join(cmps)}")
        lines.append(f"{p}    default: return false")
        lines.append(f"{p}    }}")
        lines.append(f"{p}  }}")
        # Manual hash(into:): the variant name plus hashOf per
        # field - consistent with the manual == above.
        self._need_rt("hashOf")
        lines.append(f"{p}  func hash(into hasher: inout Hasher) {{")
        lines.append(f"{p}    switch self {{")
        for variant in decl.variants:
            vname = self._mangle(variant.name)
            if not variant.fields:
                lines.append(f"{p}    case .{vname}: "
                             f"hasher.combine(\"{variant.name}\")")
                continue
            pats = ", ".join(
                f"let h{i}" for i in range(len(variant.fields)))
            lines.append(f"{p}    case .{vname}({pats}): "
                         f"hasher.combine(\"{variant.name}\")")
            for i in range(len(variant.fields)):
                lines.append(f"{p}      hasher.combine("
                             f"NewrRt.hashOf(h{i}))")
        lines.append(f"{p}    }}")
        lines.append(f"{p}  }}")
        # description: the newr form per variant.
        lines.append(f"{p}  var description: String {{")
        lines.append(f"{p}    switch self {{")
        for variant in decl.variants:
            vname = self._mangle(variant.name)
            if not variant.fields:
                lines.append(f"{p}    case .{vname}: return "
                             f"\"{swift_name}.{variant.name}\"")
                continue
            pats = ", ".join(
                f"let {self._mangle(f.name)}" for f in variant.fields)
            parts = ", ".join(
                f"{f.name}: \\(NewrRt.toStr({self._mangle(f.name)}))"
                for f in variant.fields)
            lines.append(f"{p}    case .{vname}({pats}): return "
                         f"\"{swift_name}.{variant.name}({parts})\"")
        lines.append(f"{p}    }}")
        lines.append(f"{p}  }}")
        lines.append(f"{p}}}")
        return lines

    # ------------------------------------------------------------ file assembly

    def _header(self, main_path: str, description: str | None = None) -> list[str]:
        # The header is emitted output pinned by the golden files
        # (forward slashes), so the path is normalized here: on
        # Windows str(Path) uses backslashes and every golden
        # would go stale on that OS.
        main_path = main_path.replace("\\", "/")
        lines = [
            f"// Generated by newr from {main_path} - do not edit by hand.",
            f"// Edit the .newr file and rebuild with: newr build {main_path}",
        ]
        if description:
            lines.append(f"// {description}")
        return lines

    def _register_module_scope(self, program: A.Program):
        """Register every module-level name of a program in the module
        scope (the bottom of the scope stack), in a deterministic order:
        imports, structs, enums, functions, top-level lets/consts (in
        file order), stores. The registration happens before any
        emission, so a function body may reference a later `let` (the
        checker's deferred-execution exemption) and the top-level
        statements see every name."""
        self._push_scope()
        for imp in program.imports:
            bound = imp.bound_name
            if imp.module is not None:
                self._bind_module_level(bound, kind="module")
                self._scopes[0][bound].module = imp.module
            elif imp.path is not None:
                self._bind_module_level(bound, kind="file-module")
                stem = Path(imp.resolved_path or imp.path).stem
                self.imported_modules[bound] = stem
        for decl in program.structs:
            self._bind_module_level(decl.name, kind="struct")
        for decl in program.enums:
            self._bind_module_level(decl.name, kind="enum")
        for decl in program.functions:
            ret = decl.return_type if decl.return_type is not None else Type("none")
            params = tuple(p.type for p in decl.params) + (ret,)
            self._bind_module_level(
                decl.name, type=Type("fn", params=params), kind="fn")
        for st in program.stmts:
            if isinstance(st, (A.Let, A.Const)):
                t = st.type_ann
                if t is None:
                    t = self._type_or_none(st.value)
                self._bind_module_level(st.name, type=t, kind="global-let")
        for decl in program.stores:
            self._bind_module_level(decl.name, kind="store")
        # The swift-name -> fn-decl map (for keyword-argument reordering
        # in _emit_kwargs).
        self.fns_by_swift = {}
        for decl in program.functions:
            b = self._lookup(decl.name)
            if b is not None:
                self.fns_by_swift[b.swift] = decl
        # The top level's used-name set starts with every module-level
        # Swift name, so a `let` in a top-level block cannot reuse one
        # (at module level Swift has no block scope for the top level -
        # the name would clobber the module binding).
        self._fn_used = set(self._module_used)

    def _swift_global_decl(self, t: Type) -> str:
        """The Swift type of a top-level `let`/`const` global: a
        non-nullable type becomes an implicitly-unwrapped optional
        (defaulting to nil - the assignment in main() / `_newrInit`
        fills it in file order). A nullable type is already an
        Optional and defaults to nil on its own, so it takes no
        `!` (appending one would make a double Optional). A
        function type needs parentheses before the `!`."""
        base = self._swift_type(t)
        if t.nullable:
            return base
        if t.name == "fn":
            return f"({base})!"
        return f"{base}!"

    def _emit_general_file(self, program: A.Program, main_path: str):
        """A general (non-bot) program: header, imports, then the
        declarations - top-level lets/consts as globals (the entry
        file) or static properties of the namespace enum (a file
        module), structs, enums, top-level functions, then the
        top-level STATEMENTS in file order (SPEC §8): the entry
        file runs them in the `@main` struct's `static func main()`
        inside a do/catch (an uncaught error prints and exits 1);
        a file module runs them in `static func _newrInit()`,
        called by its importers before their own statements, with
        a once-guard (Swift has no object-initializer that runs
        exactly once). The entry file calls each imported module's
        `_newrInit()` first, in import order, so side-effecting
        initializers run in order (K2).
        Definitions are hoisted - a function body reads module
        globals at call time, so emitting the `function` before the
        statements is safe - but the statements themselves (lets,
        assignments, prints, ...) must run in the order written.
        (M2 evaluation #1.)"""
        self.program = program
        self.fns = {f.name: f for f in program.functions}
        self.structs = {s.name: s for s in program.structs}
        self.enums = {e.name: e for e in program.enums}
        self.stores = {s.name: s for s in program.stores}
        self._register_module_scope(program)
        self._fn_ctx = []
        self._hoists = []
        is_main = self._is_main_file
        # The top-level do/catch always calls `exit(1)`, so
        # Foundation is always needed (set before _render_imports
        # runs below).
        self._uses_foundation = True
        # Globals for the top-level lets/consts (no initializers -
        # main() / `_newrInit` assigns them in file order).
        globals_lines: list[str] = []
        for st in program.stmts:
            if isinstance(st, (A.Let, A.Const)):
                b = self._lookup(st.name)
                t = st.type_ann or self._type_or_none(st.value) or \
                    Type("error")
                name = b.swift if b is not None else self._mangle(st.name)
                type_text = self._swift_global_decl(t)
                globals_lines.append(f"var {name}: {type_text} = nil")
        body: list[str] = []
        for decl in program.structs:
            if body or globals_lines:
                body.append("")
            body.extend(self._emit_struct(decl, 0))
        for decl in program.enums:
            if body or globals_lines:
                body.append("")
            body.extend(self._emit_enum(decl, 0))
        for decl in program.functions:
            if body or globals_lines:
                body.append("")
            body.extend(self._emit_fn(decl, 0))
        # Top-level statements: the entry file runs them in the
        # `@main` struct's `static func main()` (Swift only allows
        # bare top-level code in a file named main.swift, and a
        # stem-named file is what the golden scheme and the CLI
        # need - so the entry point is an explicit @main struct
        # instead); a file module runs them in `_newrInit()`.
        # Uncaught errors print and exit 1.
        stmt_lines = self._emit_block(program.stmts, 0, top_level=True)
        if is_main:
            init_calls = []
            for imp in program.imports:
                if imp.path is None:
                    continue
                stem = self.imported_modules.get(imp.bound_name)
                if stem is not None:
                    init_calls.append(
                        f"{_swift_module_name(stem)}._newrInit()")
            struct_name = _swift_module_name(
                self.output_stem or Path(main_path).stem)
            if struct_name in self._module_used:
                struct_name += "_"
            lines = self._header(main_path)
            imports = self._render_imports()
            if imports:
                lines.append("")
                lines.extend(imports)
            if globals_lines:
                lines.append("")
                lines.extend(globals_lines)
            if body:
                lines.append("")
                lines.extend(body)
            lines.append("")
            lines.append("@main")
            lines.append(f"struct {struct_name} {{")
            lines.append("  static func main() {")
            lines.append("    do {")
            for call in init_calls:
                lines.append(f"      {call}")
            lines.extend("      " + ln for ln in stmt_lines)
            lines.append("    } catch {")
            lines.append('      print("Uncaught error: \\(error)")')
            lines.append("      exit(1)")
            lines.append("    }")
            lines.append("  }")
            lines.append("}")
            text = "\n".join(lines) + "\n"
            return text, bool(self.rt_helpers)
        # A file module: everything lives in the namespace enum
        # named by the file stem (K1).
        stem = _swift_module_name(
            self.output_stem or Path(main_path).stem)
        lines = self._header(main_path)
        imports = self._render_imports()
        if imports:
            lines.append("")
            lines.extend(imports)
        lines.append("")
        lines.append(f"enum {stem} {{")
        lines.append("  private static var _newrInitialized = false")
        for gl in globals_lines:
            lines.append(f"  static {gl}")
        for ln in body:
            lines.append(("  " + ln) if ln else "")
        lines.append("")
        lines.append("  static func _newrInit() {")
        lines.append("    guard !_newrInitialized else { return }")
        lines.append("    _newrInitialized = true")
        for imp in program.imports:
            if imp.path is None:
                continue
            sub_stem = self.imported_modules.get(imp.bound_name)
            if sub_stem is not None:
                lines.append(
                    f"    {_swift_module_name(sub_stem)}._newrInit()")
        lines.append("    do {")
        lines.extend("      " + ln for ln in stmt_lines)
        lines.append("    } catch {")
        lines.append('      print("Uncaught error: \\(error)")')
        lines.append("      exit(1)")
        lines.append("    }")
        lines.append("  }")
        lines.append("}")
        text = "\n".join(lines) + "\n"
        return text, bool(self.rt_helpers)

    def _emit_file_set(self, program: A.Program, main_path: str,
                       is_main: bool = True):
        """Emit one program and every file module it imports (recursively).
        Returns (files, uses_rt). `is_main` marks the top file - the
        main file is `<stem>.swift` (the entry point is an `@main`
        struct, so the file is stem-named like every other target);
        a file module gets `<stem>.swift` too, named by its own
        stem."""
        files: dict[str, str] = {}
        self._is_main_file = is_main
        text, uses_rt = self._emit_one(program, main_path, is_main=is_main)
        stem = _swift_file_stem(
            self.output_stem or Path(main_path).stem)
        files[stem + ".swift"] = text
        for imp in program.imports:
            if imp.path is None:
                continue
            bound = imp.bound_name
            sub = program.modules.get(bound)
            if sub is None:
                continue  # the resolver would have errored; unreachable
            sub_path = imp.resolved_path or imp.path
            # The header names the file as the user would see it:
            # relative to the working directory when it is under it
            # (D2 - so building `examples/shop.newr` and building
            # `examples/shop_items.newr` directly give the same
            # shop_items.swift header).
            import os
            try:
                sub_path = os.path.relpath(sub_path)
            except ValueError:
                # Windows: relpath raises when the paths are on
                # different drives (C: vs D:); the absolute path
                # still names the file correctly.
                pass
            sub_em = _SwiftEmitter(sub, main_path=sub_path,
                                   sources=self.sources,
                                   line_comments=self.line_comments,
                                   output_stem=Path(sub_path).stem)
            sub_files, sub_rt = sub_em._emit_file_set(sub, sub_path,
                                                      is_main=False)
            files.update(sub_files)
            uses_rt = uses_rt or sub_rt
        return files, uses_rt

    def _emit_one(self, program: A.Program, main_path: str,
                  is_main: bool = True):
        """Emit a single program's file. Returns (text, uses_rt)."""
        self.program = program
        if program.bot is not None:
            return self._emit_bot_file(program, main_path)
        return self._emit_general_file(program, main_path)

    # ------------------------------------------------------------ bot emitter
    # The Swift bot emitter (SwiftDisc) is being built against the
    # SwiftDisc API research (see the module docstring). Until it
    # lands, a bot program fails here with a clean refusal naming
    # the gap - the core emitter above is complete and the
    # conformance corpus has no bot programs.

    def _emit_bot_file(self, program: A.Program, main_path: str):
        self._fail(
            "Swift bot programs need the Swift bot emitter "
            "(SwiftDisc mapping - in progress; the core emitter "
            "is complete, bot programs are not yet supported)")

    def _emit_reply(self, stmt, indent: int) -> list[str]:
        self._fail("`reply` needs the Swift bot emitter "
                   "(SwiftDisc mapping - in progress)")

    def _emit_defer(self, stmt, indent: int) -> list[str]:
        self._fail("`defer` needs the Swift bot emitter "
                   "(SwiftDisc mapping - in progress)")

    def _emit_edit(self, stmt, indent: int) -> list[str]:
        self._fail("`edit` needs the Swift bot emitter "
                   "(SwiftDisc mapping - in progress)")

    def _emit_followup(self, stmt, indent: int) -> list[str]:
        self._fail("`followup` needs the Swift bot emitter "
                   "(SwiftDisc mapping - in progress)")

    def _emit_send(self, stmt, indent: int) -> list[str]:
        self._fail("`send` needs the Swift bot emitter "
                   "(SwiftDisc mapping - in progress)")

    def _emit_button(self, stmt, indent: int) -> list[str]:
        self._fail("`button` needs the Swift bot emitter "
                   "(SwiftDisc mapping - in progress)")

    def _emit_select(self, stmt, indent: int) -> list[str]:
        self._fail("`select` needs the Swift bot emitter "
                   "(SwiftDisc mapping - in progress)")

    def _emit_modal(self, stmt, indent: int) -> list[str]:
        self._fail("`modal` needs the Swift bot emitter "
                   "(SwiftDisc mapping - in progress)")

    def _attach_components(self, lines: list[str]):
        self._fail("components need the Swift bot emitter "
                   "(SwiftDisc mapping - in progress)")


def _swift_file_stem(stem: str) -> str:
    """A file stem as a Swift file name (lowercase as in the source):
    only letters, digits and `_`, starting with a letter or `_`,
    and never a Swift keyword. `shop-items` -> `shop_items`,
    `123abc` -> `_123abc`, `Type` -> `Type_`."""
    cleaned = "".join(c if (c.isalnum() or c == "_") else "_"
                      for c in stem)
    if not cleaned:
        cleaned = "Module"
    if cleaned[0].isdigit():
        cleaned = "_" + cleaned
    if cleaned in _SWIFT_KEYWORDS:
        cleaned += "_"
    return cleaned


def _swift_module_name(stem: str) -> str:
    """A file stem as a Swift type name (a namespace enum, or the
    `@main` struct): the file stem with its first letter
    capitalized, the Kotlin facade convention (`shop_items` ->
    `Shop_items`, `hello` -> `Hello`)."""
    cleaned = _swift_file_stem(stem)
    return cleaned[:1].upper() + cleaned[1:]


def emit_program_swift(program: A.Program, *, main_path: str,
                       sources: dict[str, str],
                       line_comments: bool = False,
                       output_stem: str | None = None) -> EmitResult:
    """Emit a CHECKED program to Swift - one `.swift` per `.newr` file.

    `main_path` is the input file as passed (D2: the header names
    it); `sources` maps file paths to their text (for diagnostics
    and `--line-comments`). `output_stem` is the `-o` stem (the
    main file is `<stem>.swift`, the entry point an `@main` struct
    - Swift only allows bare top-level code in a file named
    main.swift, so the entry point is explicit instead; a file
    module is named by its own stem). The result's `files` maps an
    output basename (`<stem>.swift`) to its text; `main_file` is
    the main output's basename; `uses_rt` says whether any file
    needs `NewrRt` (the caller copies `compiler/newr_rt.swift`
    next to the output when it is true, D4's Swift twin).

    `env.args` needs no setup on Swift: the runtime reads
    `CommandLine.arguments` itself, so there is no setMainArgs
    patch (the Kotlin twin needs one because its runtime stores
    the args)."""
    em = _SwiftEmitter(program, main_path=main_path, sources=sources,
                       line_comments=line_comments,
                       output_stem=output_stem)
    files, uses_rt = em._emit_file_set(program, main_path)
    main_file = _swift_file_stem(
        output_stem or Path(main_path).stem) + ".swift"
    return EmitResult(files=files, main_file=main_file,
                      uses_rt=uses_rt)


emit_program = emit_program_swift
