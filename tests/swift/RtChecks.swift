// Swift-side unit tests for compiler/newr_rt.swift (M9a).
//
// Mirrors tests/kt/RtChecks.kt case for case (same rule, both
// targets) - the same checks, adapted to Swift types (Int64
// instead of Long, `eq` on boxed values goes through
// NewrRt.eq) - plus the Swift-only sections at the end (json,
// ui, Dict.fromBase). Run with
// `swiftc -parse-as-library newr_rt.swift RtChecks.swift -o
// rtchecks && ./rtchecks` from a temp dir holding copies of
// both files, or via `python -m unittest
// tests.test_newr_rt_swift`.
//
// Every failure prints the assertion and exits non-zero. Keep
// the battery aligned with the Kotlin file: when a rule is
// added here, add it there too (or record why not).

import Foundation

struct CheckFailure: Error, CustomStringConvertible {
    let message: String
    init(_ message: String) { self.message = message }
    var description: String { message }
}

var passed = 0

func check(_ name: String, _ fn: () throws -> Void) throws {
    try fn()
    passed += 1
    print("ok \(name)")
}

// Deep comparison via the runtime's own eq (structural, NaN
// never equal, -0.0 == 0.0).
func eq(_ got: Any?, _ want: Any?, _ what: String) throws {
    if !NewrRt.eq(got, want) {
        throw CheckFailure("\(what): expected <\(NewrRt.toStr(want))>, " +
            "got <\(NewrRt.toStr(got))>")
    }
}

func ok(_ cond: Bool, _ what: String) throws {
    if !cond {
        throw CheckFailure("expected true: \(what)")
    }
}

/// Expect a throw whose NewrError code equals `code` (nil allowed).
func throwsCode(_ fn: () throws -> Void,
                _ code: String?) throws -> NewrRt.NewrError {
    do {
        try fn()
    } catch let e as NewrRt.NewrError {
        try eq(e.code, code, "error code")
        return e
    } catch {
        throw CheckFailure("expected NewrError code \(code ?? "nil"), " +
            "got \(error)")
    }
    throw CheckFailure("expected code \(code ?? "nil"), nothing thrown")
}

/// Expect a throw of the named checked-int error class, code null.
func throwsNamed(_ fn: () throws -> Void,
                 _ name: String) throws -> NewrRt.NewrError {
    do {
        try fn()
    } catch let e as NewrRt.NewrError {
        try eq(String(describing: type(of: e)), name, "error class")
        try eq(e.code, nil, "error code (must be null)")
        return e
    } catch {
        throw CheckFailure("expected \(name), got \(error)")
    }
    throw CheckFailure("expected \(name), nothing thrown")
}

struct TestError: LocalizedError {
    var errorDescription: String? { "nope" }
}

struct Todo: Equatable, Hashable, CustomStringConvertible {
    let id: Int64
    let title: String
    let done: Bool
    var description: String {
        "Todo(id: \(NewrRt.toStr(id)), title: \(NewrRt.toStr(title)), " +
        "done: \(NewrRt.toStr(done)))"
    }
}

struct Point: Equatable, Hashable, CustomStringConvertible {
    let x: Int64
    let y: Int64
    var description: String {
        "Point(x: \(NewrRt.toStr(x)), y: \(NewrRt.toStr(y)))"
    }
}

/// A db row with a nullable field (NULL maps to none there).
struct NoteRow: Equatable, Hashable, CustomStringConvertible {
    let id: Int64
    let note: String?
    var description: String {
        "NoteRow(id: \(NewrRt.toStr(id)), note: \(NewrRt.toStr(note)))"
    }
}

/// The http request/response structs (SPEC 12.6 field shapes),
/// for the M9b live-server test. Plain structs, like the ones
/// the emitter generates: no Equatable/Hashable (their dict
/// fields are classes, not values).
struct HttpRequest: CustomStringConvertible {
    let method: String
    let path: String
    let headers: NewrRt.Dict<String>
    let body: String
    let query: NewrRt.Dict<String>
    var description: String {
        "HttpRequest(\(method) \(path))"
    }
}

struct HttpResponse: CustomStringConvertible {
    let status: Int64
    let headers: NewrRt.Dict<String>
    let body: String
    var description: String {
        "HttpResponse(\(status))"
    }
}

@main
struct RtChecks {
    static func main() {
        do {
            try runChecks()
            print("\nRtChecks.swift: \(passed) checks passed")
        } catch {
            print("FAIL: \(error)")
            exit(1)
        }
    }

    static func runChecks() throws {
        // ------------------------------------------------ constants
        try check("int64 bounds") {
            try eq(NewrRt.checkInt(Int64.min), Int64.min, "checkInt min")
            try eq(NewrRt.checkInt(Int64.max), Int64.max, "checkInt max")
            try eq(NewrRt.add(Int64.max, 0), Int64.max, "add max,0")
        }

        // ------------------------------------------------ checked arithmetic
        try check("add/sub/mul ok") {
            try eq(NewrRt.add(2, 3), Int64(5), "add")
            try eq(NewrRt.sub(10, 4), Int64(6), "sub")
            try eq(NewrRt.mul(3, 4), Int64(12), "mul")
        }
        try check("add overflow") {
            _ = try throwsNamed({ _ = try NewrRt.add(Int64.max, 1) },
                                "NewrOverflowError")
        }
        try check("sub underflow") {
            _ = try throwsNamed({ _ = try NewrRt.sub(Int64.min, 1) },
                                "NewrOverflowError")
        }
        try check("mul overflow") {
            _ = try throwsNamed({ _ = try NewrRt.mul(Int64.max, 2) },
                                "NewrOverflowError")
        }
        try check("neg") {
            try eq(NewrRt.neg(5), Int64(-5), "neg 5")
            try eq(NewrRt.neg(-5), Int64(5), "neg -5")
            _ = try throwsNamed({ _ = try NewrRt.neg(Int64.min) },
                                "NewrOverflowError")
        }
        try check("checkInt") {
            try eq(NewrRt.checkInt(0), Int64(0), "checkInt 0")
            let big = NewrRt._BigInt(decimalString: "9223372036854775808")
            _ = try throwsNamed({ _ = try NewrRt.checkInt(big) },
                                "NewrOverflowError")
        }
        try check("overflow error carries message") {
            let e = try throwsNamed(
                { _ = try NewrRt.add(Int64.max, 1) },
                "NewrOverflowError")
            try ok(e.message_.contains("9223372036854775808"),
                   "message mentions value")
            try eq(NewrRt.asError(e), e, "asError passes NewrError through")
        }

        // ------------------------------------------------ tdiv/tmod
        try check("truncating division") {
            try eq(NewrRt.tdiv(7, 2), Int64(3), "7/2")
            try eq(NewrRt.tdiv(-7, 2), Int64(-3), "-7/2")
            try eq(NewrRt.tdiv(7, -2), Int64(-3), "7/-2")
            try eq(NewrRt.tdiv(-7, -2), Int64(3), "-7/-2")
        }
        try check("dividend-sign modulo") {
            try eq(NewrRt.tmod(7, 3), Int64(1), "7%3")
            try eq(NewrRt.tmod(-7, 3), Int64(-1), "-7%3")
            try eq(NewrRt.tmod(7, -3), Int64(1), "7%-3")
            try eq(NewrRt.tmod(-7, -3), Int64(-1), "-7%-3")
        }
        try check("division by zero") {
            _ = try throwsNamed({ _ = try NewrRt.tdiv(1, 0) },
                                "NewrDivisionByZeroError")
            _ = try throwsNamed({ _ = try NewrRt.tmod(1, 0) },
                                "NewrDivisionByZeroError")
        }
        try check("min div minus one") {
            _ = try throwsNamed(
                { _ = try NewrRt.tdiv(Int64.min, -1) },
                "NewrOverflowError")
            try eq(NewrRt.tmod(Int64.min, -1), Int64(0), "MIN%-1")
        }
        try check("div/mod invariant") {
            let cases: [(Int64, Int64)] = [
                (7, 3), (-7, 3), (7, -3), (-7, -3), (100, 7), (-100, 7),
            ]
            for (a, b) in cases {
                try eq(NewrRt.tdiv(a, b) * b + NewrRt.tmod(a, b), a,
                       "invariant \(a)/\(b)")
            }
        }

        // ------------------------------------------------ pow
        try check("powInt ok") {
            try eq(NewrRt.powInt(2, 10), Int64(1024), "2^10")
            try eq(NewrRt.powInt(2, 0), Int64(1), "2^0")
            try eq(NewrRt.powInt(0, 0), Int64(1), "0^0")
            try eq(NewrRt.powInt(0, 5), Int64(0), "0^5")
            try eq(NewrRt.powInt(-2, 3), Int64(-8), "(-2)^3")
            try eq(NewrRt.powInt(-2, 2), Int64(4), "(-2)^2")
        }
        try check("powInt overflow") {
            _ = try throwsNamed({ _ = try NewrRt.powInt(2, 63) },
                                "NewrOverflowError")
        }
        try check("powInt negative exponent") {
            _ = try throwsCode({ _ = try NewrRt.powInt(2, -1) }, nil)
        }
        try check("powInt huge exponent does not hang") {
            let t0 = Date()
            _ = try throwsNamed(
                { _ = try NewrRt.powInt(10, 1_000_000_000) },
                "NewrOverflowError")
            try ok(Date().timeIntervalSince(t0) < 5,
                   "powInt(10, 1e9) took too long")
        }
        try check("powFloat plain") {
            try eq(NewrRt.powFloat(2.0, 3.0), 8.0, "2.0^3")
            try eq(NewrRt.powFloat(9.0, 0.5), 3.0, "9.0^0.5")
        }
        try check("powFloat negative base fractional exponent is NaN") {
            try ok(NewrRt.powFloat(-8.0, 1.0 / 3.0).isNaN,
                   "(-8)^(1/3) is NaN")
        }
        try check("powFloat overflow is infinity") {
            try eq(NewrRt.powFloat(1e308, 2.0), Double.infinity, "1e308^2")
            try eq(NewrRt.powFloat(-1e308, 3.0), -Double.infinity,
                   "(-1e308)^3")
        }
        try check("powFloat zero base negative exponent throws") {
            _ = try throwsCode({ _ = try NewrRt.powFloat(0.0, -1.0) },
                               "ZeroDivisionError")
        }
        try check("fmod dividend sign") {
            try eq(NewrRt.fmod(-7.0, 2.0), -1.0, "fmod(-7,2)")
            try eq(NewrRt.fmod(7.0, -2.0), 1.0, "fmod(7,-2)")
        }
        try check("fmod by zero") {
            _ = try throwsNamed({ _ = try NewrRt.fmod(1.0, 0.0) },
                                "NewrDivisionByZeroError")
        }
        try check("fdiv") {
            try eq(NewrRt.fdiv(7.0, 2.0), 3.5, "7.0/2.0")
            try eq(NewrRt.fdiv(-7.0, 2.0), -3.5, "-7.0/2.0")
            try eq(NewrRt.fdiv(1.0, 3.0), 1.0 / 3.0, "1.0/3.0")
        }
        try check("fdiv by zero") {
            _ = try throwsCode({ _ = try NewrRt.fdiv(1.0, 0.0) },
                               "ZeroDivisionError")
            _ = try throwsCode({ _ = try NewrRt.fdiv(0.0, 0.0) },
                               "ZeroDivisionError")
            _ = try throwsCode({ _ = try NewrRt.fdiv(1.0, -0.0) },
                               "ZeroDivisionError")
        }

        // ------------------------------------------------ round (exact value)
        try check("round ties go away from zero") {
            try eq(NewrRt.roundHalfAway(2.5), Int64(3), "round 2.5")
            try eq(NewrRt.roundHalfAway(-2.5), Int64(-3), "round -2.5")
            try eq(NewrRt.roundHalfAway(3.5), Int64(4), "round 3.5")
            try eq(NewrRt.roundHalfAway(-3.5), Int64(-4), "round -3.5")
        }
        try check("round plain values") {
            try eq(NewrRt.roundHalfAway(2.4), Int64(2), "round 2.4")
            try eq(NewrRt.roundHalfAway(2.6), Int64(3), "round 2.6")
            try eq(NewrRt.roundHalfAway(0.5), Int64(1), "round 0.5")
        }
        try check("round rounds the exact float value") {
            try eq(NewrRt.roundHalfAway(2.675, 2), 2.67, "round 2.675,2")
            try eq(NewrRt.roundHalfAway(1.005, 2), 1.0, "round 1.005,2")
            try eq(NewrRt.roundHalfAway(0.125, 2), 0.13, "round 0.125,2")
            try eq(NewrRt.roundHalfAway(9223372036854774784.0),
                   Int64(9223372036854774784),
                   "round huge integral float")
        }
        try check("round ndigits returns float") {
            try eq(NewrRt.roundHalfAway(123.456, 1), 123.5,
                   "round 123.456,1")
            try eq(NewrRt.roundHalfAway(999.999, 2), 1000.0,
                   "round 999.999,2")
        }
        try check("round negative ndigits") {
            try eq(NewrRt.roundHalfAway(Int64(5), -1), 10.0, "round 5,-1")
            try eq(NewrRt.roundHalfAway(Int64(15), -1), 20.0,
                   "round 15,-1")
            try eq(NewrRt.roundHalfAway(Int64(1250), -2), 1300.0,
                   "round 1250,-2")
        }
        try check("round overflow") {
            _ = try throwsNamed({ _ = try NewrRt.roundHalfAway(1e30) },
                                "NewrOverflowError")
        }
        try check("round non-finite") {
            _ = try throwsCode(
                { _ = try NewrRt.roundHalfAway(Double.infinity) },
                "OverflowError")
            try eq(NewrRt.roundHalfAway(Double.infinity, 2),
                   Double.infinity, "round inf,2")
            try ok(NewrRt.roundHalfAway(Double.nan, 2).isNaN,
                   "round nan,2")
        }
        try check("round negative zero") {
            let r = NewrRt.roundHalfAway(-0.001, 2)
            try ok(r == 0.0 && r.sign == .minus,
                   "round -0.001,2 is -0.0")
        }

        // ------------------------------------------------ float rendering (J4)
        try check("floatStr matches Python repr") {
            let cases: [(Double, String)] = [
                (0.0, "0.0"), (-0.0, "-0.0"), (1.0, "1.0"),
                (-1.5, "-1.5"), (1e15, "1000000000000000.0"),
                (1e16, "1e+16"), (1e20, "1e+20"), (1e21, "1e+21"),
                (0.0001, "0.0001"), (0.00001, "1e-05"),
                (1.23456789e-10, "1.23456789e-10"),
                (123456.789, "123456.789"), (2.675, "2.675"),
                (0.1, "0.1"), (0.30000000000000004,
                               "0.30000000000000004"),
                (1e-7, "1e-07"),
                (Double.leastNonzeroMagnitude, "5e-324"),
                (1.7976931348623157e308, "1.7976931348623157e+308"),
                (3.141592653589793, "3.141592653589793"),
                (100.0, "100.0"), (2.5, "2.5"), (-2.5e-5, "-2.5e-05"),
                (123456789.12345679, "123456789.12345679"),
                (9.223372036854776e18, "9.223372036854776e+18"),
                (1234560000.0, "1234560000.0"),
            ]
            for (v, want) in cases {
                try eq(NewrRt.floatStr(v), want, "floatStr(\(v))")
            }
            try eq(NewrRt.floatStr(Double.nan), "nan", "floatStr nan")
            try eq(NewrRt.floatStr(Double.infinity), "inf",
                   "floatStr inf")
            try eq(NewrRt.floatStr(-Double.infinity), "-inf",
                   "floatStr -inf")
        }

        // ------------------------------------------------ conversions
        try check("toInt from str") {
            try eq(NewrRt.toInt("42"), Int64(42), "toInt 42")
            try eq(NewrRt.toInt("  -42 "), Int64(-42), "toInt -42")
            try eq(NewrRt.toInt("+7"), Int64(7), "toInt +7")
            _ = try throwsCode({ _ = try NewrRt.toInt("3.5") },
                               "ValueError")
            _ = try throwsCode({ _ = try NewrRt.toInt("abc") },
                               "ValueError")
        }
        try check("toInt range checked") {
            _ = try throwsNamed(
                { _ = try NewrRt.toInt("99999999999999999999") },
                "NewrOverflowError")
        }
        try check("toInt from float truncates") {
            try eq(NewrRt.toInt(3.7), Int64(3), "toInt 3.7")
            try eq(NewrRt.toInt(-3.7), Int64(-3), "toInt -3.7")
            _ = try throwsCode(
                { _ = try NewrRt.toInt(Double.infinity) },
                "OverflowError")
        }
        try check("toInt from bool") {
            try eq(NewrRt.toInt(true), Int64(1), "toInt true")
            try eq(NewrRt.toInt(false), Int64(0), "toInt false")
        }
        try check("toFloat") {
            try eq(NewrRt.toFloat(Int64(2)), 2.0, "toFloat 2")
            try eq(NewrRt.toFloat("inf"), Double.infinity, "toFloat inf")
            try eq(NewrRt.toFloat("-inf"), -Double.infinity,
                   "toFloat -inf")
            try ok(NewrRt.toFloat("nan").isNaN, "toFloat nan")
            try eq(NewrRt.toFloat("1_000"), 1000.0, "toFloat 1_000")
            _ = try throwsCode({ _ = try NewrRt.toFloat("abc") },
                               "ValueError")
            let huge = NewrRt._BigInt(
                decimalString: "1" + String(repeating: "0", count: 400))
            _ = try throwsCode({ _ = try NewrRt.toFloat(huge) },
                               "OverflowError")
        }
        try check("toBool parses") {
            try eq(NewrRt.toBool("true"), true, "toBool true")
            try eq(NewrRt.toBool("false"), false, "toBool false")
            _ = try throwsCode({ _ = try NewrRt.toBool("yes") },
                               "ValueError")
            try eq(NewrRt.toBool(Int64(0)), false, "toBool 0")
            try eq(NewrRt.toBool(Int64(1)), true, "toBool 1")
            try eq(NewrRt.toBool(0.0), false, "toBool 0.0")
        }

        // ------------------------------------------------ toStr
        try check("toStr scalars") {
            try eq(NewrRt.toStr(nil), "none", "toStr null")
            try eq(NewrRt.toStr(true), "true", "toStr true")
            try eq(NewrRt.toStr(false), "false", "toStr false")
            try eq(NewrRt.toStr(Int64(42)), "42", "toStr 42")
            try eq(NewrRt.toStr(1.5), "1.5", "toStr 1.5")
            try eq(NewrRt.toStr(1.0), "1.0", "toStr 1.0")
            try eq(NewrRt.toStr("a"), "a", "toStr a")
        }
        try check("toStr collections") {
            try eq(NewrRt.toStr([Int64(1), Int64(2), Int64(3)]),
                   "[1, 2, 3]", "toStr list")
            try eq(NewrRt.toStr([true, false]), "[true, false]",
                   "toStr bools")
            let d: NewrRt.Dict<Int64> = NewrRt.dictOf("k", 1, "j", 2)
            try eq(NewrRt.toStr(d), "{k: 1, j: 2}", "toStr dict")
            try eq(NewrRt.toStr(Set(["a"])), "{a}", "toStr set")
            try eq(NewrRt.toStr([Any?]()), "[]", "toStr empty list")
        }
        try check("toStr error and result") {
            try eq(NewrRt.toStr(NewrRt.NewrError("boom")), "boom",
                   "toStr error")
            try eq(NewrRt.toStr(NewrRt.ok(Int64(3))), "ok(3)", "toStr ok")
            let errVal: NewrRt.Result<Int64, NewrRt.NewrError> =
                NewrRt.err(NewrRt.NewrError("bad"))
            try eq(NewrRt.toStr(errVal),
                "err(bad)", "toStr err")
        }
        try check("toStr struct-like values") {
            try eq(NewrRt.toStr(Point(x: 1, y: 2)),
                   "Point(x: 1, y: 2)", "toStr struct-like")
        }

        // ------------------------------------------------ Result
        try check("Result ok/err") {
            let r: NewrRt.Result<Int64, NewrRt.NewrError> =
                NewrRt.ok(Int64(7))
            try eq(r.isOk(), true, "ok isOk")
            try eq(r.isErr(), false, "ok isErr")
            try eq(r.unwrap(), Int64(7), "ok unwrap")
            try eq(r.unwrapOr(Int64(0)), Int64(7), "ok unwrapOr")
            let e: NewrRt.Result<Int64, NewrRt.NewrError> =
                NewrRt.err(NewrRt.NewrError("bad"))
            try eq(e.isErr(), true, "err isErr")
            try eq(e.unwrapOr(Int64(9)), Int64(9), "err unwrapOr")
            _ = try throwsCode({ _ = try e.unwrap() }, nil)
        }
        try check("tryResult") {
            let r1: NewrRt.Result<Int64, NewrRt.NewrError> =
                NewrRt.tryResult { Int64(6) }
            try eq(r1.isOk(), true, "try ok")
            try eq(r1.unwrap(), Int64(6), "try unwrap")
            let r2: NewrRt.Result<Int64, NewrRt.NewrError> =
                NewrRt.tryResult {
                    throw NewrRt.NewrError("x")
                }
            try eq(r2.isErr(), true, "try err")
            try eq(NewrRt.toStr(r2), "err(x)", "try err renders")
        }

        // ------------------------------------------------ equality
        try check("eq primitives and collections") {
            try eq(NewrRt.eq(Int64(1), Int64(1)), true, "eq 1,1")
            try eq(NewrRt.eq(Int64(1), Int64(2)), false, "eq 1,2")
            // Swift unifies Int and Int64 (both 64-bit here) - the
            // Kotlin twin reports Long vs Int as unequal, but the
            // Swift runtime's _asInt64 converts, so this is true.
            try eq(NewrRt.eq(Int64(1), 1), true, "eq Int64,Int")
            try eq(NewrRt.eq("a", "a"), true, "eq str")
            try eq(NewrRt.eq(nil, nil), true, "eq null,null")
            try eq(NewrRt.eq(nil, Int64(0)), false, "eq null,0")
            try eq(NewrRt.eq([Int64(1), Int64(2)],
                             [Int64(1), Int64(2)]), true, "eq lists")
            try eq(NewrRt.eq([Int64(1)], [Int64(1), Int64(2)]),
                   false, "eq lists len")
            let m1: NewrRt.Dict<Int64> = NewrRt.dictOf("a", 1)
            let m2: NewrRt.Dict<Int64> = NewrRt.dictOf("a", 1)
            let m3: NewrRt.Dict<Int64> = NewrRt.dictOf("a", 2)
            try eq(NewrRt.eq(m1, m2), true, "eq dicts")
            try eq(NewrRt.eq(m1, m3), false, "eq dicts differ")
            try eq(NewrRt.eq(Set([Int64(1), Int64(2)]),
                             Set([Int64(2), Int64(1)])), true, "eq sets")
            try eq(NewrRt.eq(NewrRt.ok(Int64(1)), NewrRt.ok(Int64(1))),
                   true, "eq ok")
            let errVal: NewrRt.Result<Int64, NewrRt.NewrError> =
                NewrRt.err(NewrRt.NewrError("x"))
            try eq(NewrRt.eq(NewrRt.ok(Int64(1)),
                             errVal),
                   false, "eq ok vs err")
            try eq(NewrRt.eq(Double.nan, Double.nan), false, "eq NaN")
        }

        // ------------------------------------------------ ?. / ?? / accessors
        try check("optChain and coalesce") {
            try eq(NewrRt.optChain(nil as Int64?,
                                   { (v: Int64) in v + 1 }),
                   nil, "optChain null")
            try eq(NewrRt.optChain(Int64(5), { (v: Int64) in v + 1 }),
                   Int64(6), "optChain 5")
            try eq(NewrRt.coalesce(Int64(0), { Int64(5) }),
                   Int64(0), "coalesce 0")
            try eq(NewrRt.coalesce(nil as Int64?, { Int64(5) }),
                   Int64(5), "coalesce null")
            try eq(NewrRt.coalesce("", { "d" }), "", "coalesce empty str")
        }
        try check("listIndex") {
            try eq(NewrRt.listIndex([Int64(1), Int64(2)], 1),
                   Int64(2), "listIndex 1")
            _ = try throwsCode(
                { _ = try NewrRt.listIndex([Int64(1)], -1) },
                "IndexError")
            _ = try throwsCode(
                { _ = try NewrRt.listIndex([Int64(1)], 1) },
                "IndexError")
        }
        try check("listGet") {
            try eq(NewrRt.listGet([Int64(1), Int64(2)], 0, Int64(9)),
                   Int64(1), "listGet 0")
            try eq(NewrRt.listGet([Int64(1), Int64(2)], 5, Int64(9)),
                   Int64(9), "listGet 5")
            try eq(NewrRt.listGet([Int64(1), Int64(2)], -1, Int64(9)),
                   Int64(9), "listGet -1")
        }
        try check("listContains structural") {
            try eq(NewrRt.listContains([Int64(1), Int64(2)], Int64(2)),
                   true, "contains 2")
            try eq(NewrRt.listContains([Int64(1), Int64(2)], Int64(9)),
                   false, "contains 9")
            try eq(NewrRt.listContains(
                [[Int64(1)]], [Int64(1)]),
                true, "contains nested")
        }
        try check("setRemove") {
            var s: Set<Int64> = [1, 2]
            try NewrRt.setRemove(&s, Int64(1))
            try eq(s.contains(Int64(1)), false, "setRemove removed")
            _ = try throwsCode(
                { try NewrRt.setRemove(&s, Int64(99)) },
                "KeyError")
        }
        try check("unwrapOpt") {
            try eq(NewrRt.unwrapOpt(Int64(5)), Int64(5), "unwrapOpt 5")
            _ = try throwsCode(
                { _ = try NewrRt.unwrapOpt(nil as Int64?) }, nil)
        }
        try check("range") {
            try eq(NewrRt.range(3),
                   [Int64(0), Int64(1), Int64(2)], "range 3")
            try eq(NewrRt.range(1, 4),
                   [Int64(1), Int64(2), Int64(3)], "range 1,4")
            try eq(NewrRt.range(0, 10, 3),
                   [Int64(0), Int64(3), Int64(6), Int64(9)],
                   "range 0,10,3")
            try eq(NewrRt.range(5, 0, -2),
                   [Int64(5), Int64(3), Int64(1)], "range 5,0,-2")
            _ = try throwsCode(
                { _ = try NewrRt.range(0, 5, 0) },
                "ValueError")
        }

        // ------------------------------------------------ file ops
        try check("file read/write/append") {
            let dir = FileManager.default.temporaryDirectory
                .appendingPathComponent(
                    "newr-rt-\(UUID().uuidString)")
            try FileManager.default.createDirectory(
                at: dir, withIntermediateDirectories: true)
            let p = dir.appendingPathComponent("t.txt").path
            _ = try NewrRt.fileWrite(p, "hello")
            try eq(NewrRt.fileExists(p), true, "file exists")
            try eq(NewrRt.fileRead(p), "hello", "file read")
            _ = try NewrRt.fileAppend(p, " world")
            try eq(NewrRt.fileRead(p), "hello world", "file append")
            try eq(NewrRt.fileExists(
                dir.appendingPathComponent("nope").path),
                false, "file missing")
        }
        try check("file read missing raises") {
            do {
                _ = try NewrRt.fileRead("/definitely/not/here/xyz.txt")
                throw CheckFailure("expected a throw")
            } catch let e as NewrRt.NewrError {
                // Host-specific code (Kotlin: NoSuchFileException;
                // Python: FileNotFoundError; Swift: CocoaError).
                try eq(e.code, "CocoaError", "missing file code")
            }
        }

        // ------------------------------------------------ time
        try check("timeFormat UTC") {
            try eq(NewrRt.timeFormat(1700000000, "%Y-%m-%d"),
                   "2023-11-14", "fmt date")
            try eq(NewrRt.timeFormat(0, "%H:%M:%S"), "00:00:00",
                   "fmt time")
            try eq(NewrRt.timeFormat(1700000000, "%d/%m/%Y"),
                   "14/11/2023", "fmt dmy")
            _ = try throwsCode(
                { _ = try NewrRt.timeFormat(0, "%c") }, nil)
        }

        // ------------------------------------------------ random
        try check("randomInt in range") {
            for _ in 0..<50 {
                let r = try NewrRt.randomInt(1, 10)
                try ok(r >= 1 && r <= 10,
                       "randomInt out of range: \(r)")
            }
            try eq(NewrRt.randomInt(5, 5), Int64(5), "randomInt 5,5")
            let big = try NewrRt.randomInt(0, Int64.max)
            try ok(big >= 0, "randomInt wide range")
        }
        try check("randomChoice") {
            let xs: [Int64] = [1, 2, 3]
            try ok(xs.contains(NewrRt.randomChoice(xs)),
                   "randomChoice in list")
            _ = try throwsCode(
                { _ = try NewrRt.randomChoice([Int64]()) },
                "IndexError")
        }
        try check("randomShuffle") {
            var xs: [Int64] = [1, 2, 3, 4, 5]
            _ = NewrRt.randomShuffle(&xs)
            try eq(xs.sorted(),
                   [Int64(1), Int64(2), Int64(3), Int64(4), Int64(5)],
                   "shuffle keeps elements")
        }

        // ------------------------------------------------ asError
        try check("asError") {
            let n = NewrRt.NewrError("x", code: "E1")
            try eq(NewrRt.asError(n), n, "asError passthrough")
            try eq(NewrRt.asError("boom").message_, "boom",
                   "asError string")
            let wrapped = NewrRt.asError(TestError())
            try eq(wrapped.message_, "nope", "asError message")
            try eq(wrapped.code, "TestError", "asError code")
            try eq(NewrRt.asError(Int64(42)).message_, "42",
                   "asError int")
        }

        // ------------------------------------------------ strings
        try check("chars code points") {
            try eq(NewrRt.chars("a\u{1F600}b"),
                   ["a", "\u{1F600}", "b"], "chars astral")
            try eq(NewrRt.chars(""), [String](), "chars empty")
            try eq(NewrRt.chars("abc"), ["a", "b", "c"], "chars ascii")
        }
        try check("splitStr literal separator") {
            try eq(NewrRt.splitStr("a,b,c", ","), ["a", "b", "c"],
                   "split basic")
            try eq(NewrRt.splitStr("a,,b", ","), ["a", "", "b"],
                   "split empty middle")
            try eq(NewrRt.splitStr("a,", ","), ["a", ""],
                   "split trailing empty kept")
            try eq(NewrRt.splitStr("a.b", "."), ["a", "b"],
                   "split literal dot, not regex")
            try eq(NewrRt.splitStr("abc", ","), ["abc"], "split no match")
        }
        try check("strIndex code points") {
            try eq(NewrRt.strIndex("hello", 1), "e", "strIndex 1")
            try eq(NewrRt.strIndex("hello", -1), "o", "strIndex -1")
            try eq(NewrRt.strIndex("a\u{1F600}b", 1), "\u{1F600}",
                   "strIndex astral")
            _ = try throwsCode(
                { _ = try NewrRt.strIndex("ab", 2) },
                "IndexError")
            _ = try throwsCode(
                { _ = try NewrRt.strIndex("ab", -3) },
                "IndexError")
        }
        try check("absLong") {
            try eq(NewrRt.absLong(5), Int64(5), "abs 5")
            try eq(NewrRt.absLong(-5), Int64(5), "abs -5")
            try eq(NewrRt.absLong(0), Int64(0), "abs 0")
            _ = try throwsCode(
                { _ = try NewrRt.absLong(Int64.min) }, nil)
        }
        try check("lenOf") {
            try eq(NewrRt.lenOf("a\u{1F600}b"), Int64(3),
                   "len str code points")
            try eq(NewrRt.lenOf([Int64(1), Int64(2)]), Int64(2),
                   "len list")
            let d: NewrRt.Dict<Int64> = NewrRt.dictOf("a", 1)
            try eq(NewrRt.lenOf(d), Int64(1), "len dict")
            try eq(NewrRt.lenOf(Set([Int64(1), Int64(2), Int64(3)])),
                   Int64(3), "len set")
        }
        try check("strCmp") {
            try ok(NewrRt.strCmp("\u{1F600}", "\u{FFFD}") > 0,
                   "strCmp astral gt")
            try ok(NewrRt.strCmp("\u{FFFD}", "\u{1F600}") < 0,
                   "strCmp astral lt")
            try eq(NewrRt.strCmp("a", "a"), 0, "strCmp equal")
            try ok(NewrRt.strCmp("ab", "a") > 0, "strCmp prefix longer")
            try ok(NewrRt.strCmp("a", "ab") < 0, "strCmp prefix shorter")
            try eq(NewrRt.strCmp("", ""), 0, "strCmp empty")
        }
        try check("dictOf") {
            let d: NewrRt.Dict<Int64> = NewrRt.dictOf("a", 1, "b", 2)
            try eq(d.get("a"), Int64(1), "dictOf a")
            try eq(d.count, 2, "dictOf size")
            try eq(d.keys, ["a", "b"], "dictOf insertion order")
            let withNull: NewrRt.Dict<Int64?> =
                NewrRt.dictOf("a", nil)
            try ok(withNull.contains("a"),
                   "dictOf null value kept the key")
            try eq(withNull.get("a") as Any?, nil,
                   "dictOf null value is nil")
        }
        try check("envGet") {
            try eq(NewrRt.envGet("NEWR_RT_CHECK_ABSENT_XYZ"), nil,
                   "envGet absent")
            try eq(NewrRt.envGet("NEWR_RT_CHECK_ABSENT_XYZ", "dflt"),
                   "dflt", "envGet default")
            try ok(NewrRt.envGet("PATH") != nil, "envGet PATH present")
        }
        try check("envArgs") {
            // env.args is sys.argv 1:1: the first element is the
            // program itself, so the list is never empty.
            let args = NewrRt.envArgs()
            try ok(args.count >= 1, "envArgs has argv[0]")
            try ok(args[0].hasSuffix("rtchecks"),
                   "envArgs[0] is the binary")
        }
        try check("hashOf") {
            try eq(NewrRt.hashOf(0.0), NewrRt.hashOf(-0.0),
                   "hashOf -0.0 == 0.0")
            try eq(NewrRt.hashOf(nil), 0, "hashOf null")
            try eq(NewrRt.hashOf("x"), NewrRt.hashOf("x"),
                   "hashOf string stable")
            try eq(NewrRt.hashOf([Int64(1), "a"]),
                   NewrRt.hashOf([Int64(1), "a"]),
                   "hashOf list by elements")
        }
        try check("structHash") {
            try eq(NewrRt.structHash(Int64(1), "a"),
                   NewrRt.structHash(Int64(1), "a"),
                   "structHash stable")
            try eq(NewrRt.structHash(-0.0), NewrRt.structHash(0.0),
                   "structHash -0.0 == 0.0")
        }
        try check("struct is Hashable in a set") {
            var s: Set<Point> = [Point(x: 1, y: 2)]
            try ok(s.contains(Point(x: 1, y: 2)),
                   "set contains equal struct")
            s.insert(Point(x: 1, y: 2))
            try eq(Int64(s.count), Int64(1), "set dedups equal struct")
            s.insert(Point(x: 3, y: 4))
            try eq(Int64(s.count), Int64(2), "set holds two structs")
        }

        // ------------------------------------------------ json (Swift-only)
        try check("json encode struct") {
            let shape: [Any?] = ["struct",
                { (vals: [Any?]) -> Any? in
                    Todo(id: vals[0] as! Int64,
                         title: vals[1] as! String,
                         done: vals[2] as! Bool)
                },
                [["id", "int"], ["title", "str"], ["done", "bool"]]]
            let t = Todo(id: 1, title: "a", done: false)
            try eq(NewrRt.jsonEncode(t, shape),
                   "{\"id\":1,\"title\":\"a\",\"done\":false}",
                   "json encode struct")
        }
        try check("json decode struct") {
            let shape: [Any?] = ["struct",
                { (vals: [Any?]) -> Any? in
                    Todo(id: vals[0] as! Int64,
                         title: vals[1] as! String,
                         done: vals[2] as! Bool)
                },
                [["id", "int"], ["title", "str"], ["done", "bool"]]]
            let v = try NewrRt.jsonDecode(
                "{\"id\": 3, \"title\": \"baca\", \"done\": true}",
                shape)
            try eq(v, Todo(id: 3, title: "baca", done: true),
                   "json decode struct")
        }
        try check("json decode list of structs") {
            let shape: [Any?] = ["list", ["struct",
                { (vals: [Any?]) -> Any? in
                    Todo(id: vals[0] as! Int64,
                         title: vals[1] as! String,
                         done: vals[2] as! Bool)
                },
                [["id", "int"], ["title", "str"], ["done", "bool"]]]]
            let v = try NewrRt.jsonDecode(
                "[{\"id\": 1, \"title\": \"a\", \"done\": false}]", shape)
            try eq(v, [Todo(id: 1, title: "a", done: false)],
                   "json decode list of structs")
        }
        try check("json decode dict") {
            let d = try NewrRt.jsonDecodeDict(
                "{\"a\": 1, \"b\": 2}", ["dict", "int"]) {
                    (base: NewrRt._DictBase) throws
                        -> NewrRt.Dict<Int64> in
                    try NewrRt.Dict<Int64>(fromBase: base)
                }
            try eq(d.get("a"), Int64(1), "json dict a")
            try eq(d.get("b"), Int64(2), "json dict b")
            try eq(d.keys, ["a", "b"], "json dict order")
        }
        try check("json decode dict of structs") {
            let shape: [Any?] = ["dict", ["struct",
                { (vals: [Any?]) -> Any? in
                    Todo(id: vals[0] as! Int64,
                         title: vals[1] as! String,
                         done: vals[2] as! Bool)
                },
                [["id", "int"], ["title", "str"], ["done", "bool"]]]]
            let d = try NewrRt.jsonDecodeDict(
                "{\"x\": {\"id\": 3, \"title\": \"baca\", \"done\": false}}",
                shape) { (base: NewrRt._DictBase) throws
                    -> NewrRt.Dict<Todo> in
                    try NewrRt.Dict<Todo>(fromBase: base)
                }
            try eq(d.get("x"), Todo(id: 3, title: "baca", done: false),
                   "json dict of structs")
        }
        try check("json decode nullable dict") {
            let d = try NewrRt.jsonDecodeDictOpt(
                "null", ["?", ["dict", "int"]]) {
                    (base: NewrRt._DictBase) throws
                        -> NewrRt.Dict<Int64> in
                    try NewrRt.Dict<Int64>(fromBase: base)
                }
            try eq(d, nil, "json null into nullable dict is nil")
            let d2 = try NewrRt.jsonDecodeDictOpt(
                "{\"a\": 1}", ["?", ["dict", "int"]]) {
                    (base: NewrRt._DictBase) throws
                        -> NewrRt.Dict<Int64> in
                    try NewrRt.Dict<Int64>(fromBase: base)
                }
            try eq(d2!.get("a"), Int64(1), "json object into nullable dict")
        }
        try check("json big int exact") {
            let v = try NewrRt.jsonDecode(
                "9007199254740993", "int")
            // _BigInt is Equatable but not Hashable, so the
            // runtime's eq cannot compare it - compare the exact
            // decimal rendering instead.
            try eq(NewrRt.toStr(v), "9007199254740993",
                   "json big int exact")
            _ = try throwsNamed(
                { _ = try NewrRt.jsonDecode(
                    "9223372036854775808", "int") },
                "NewrOverflowError")
        }
        try check("json decode errors") {
            _ = try throwsCode(
                { _ = try NewrRt.jsonDecode("1.5", "int") }, nil)
            _ = try throwsCode(
                { _ = try NewrRt.jsonDecode("xxx", "int") }, nil)
            _ = try throwsCode(
                { _ = try NewrRt.jsonDecode("", "int") }, nil)
            _ = try throwsCode(
                { _ = try NewrRt.jsonDecode("1 2", "int") }, nil)
            // Duplicate keys: the last value wins.
            let v = try NewrRt.jsonDecode(
                "{\"a\": 1, \"a\": 2}", ["dict", "int"])
            let d = v as! NewrRt._DictBase
            try eq(d._get("a") as Any?, Int64(2),
                   "json duplicate key last wins")
        }
        try check("json decode dict mismatch is a clean error") {
            _ = try throwsCode(
                {
                    _ = try NewrRt.jsonDecodeDict(
                        "{\"a\": \"not an int\"}", ["dict", "int"]) {
                            (base: NewrRt._DictBase) throws
                                -> NewrRt.Dict<Int64> in
                            try NewrRt.Dict<Int64>(fromBase: base)
                        }
                }, nil)
        }

        // ------------------------------------------------ ui (Swift-only)
        try check("ui render tree") {
            let tree = NewrRt.uiColumn([
                NewrRt.uiText("hi <there>"),
                NewrRt.uiButton("Go", {}),
                NewrRt.uiInput("name", "x", { _ in }),
                NewrRt.uiRow([NewrRt.uiText("a"), NewrRt.uiText("b")]),
            ])
            try eq(NewrRt.uiRender(tree),
                   "<div data-layout=\"column\">" +
                   "<p>hi &lt;there&gt;</p>" +
                   "<button data-action=\"0\">Go</button>" +
                   "<input placeholder=\"name\" value=\"x\" " +
                   "data-input=\"0\">" +
                   "<div data-layout=\"row\"><p>a</p><p>b</p></div>" +
                   "</div>",
                   "ui render tree")
        }
        try check("ui render escapes and counts separately") {
            let tree = NewrRt.uiList([
                NewrRt.uiButton("a & b", {}),
                NewrRt.uiButton("c", {}),
                NewrRt.uiInput("p\"q", "v", { _ in }),
                NewrRt.uiInput("r", "s", { _ in }),
            ])
            try eq(NewrRt.uiRender(tree),
                   "<ul>" +
                   "<li><button data-action=\"0\">a &amp; b</button></li>" +
                   "<li><button data-action=\"1\">c</button></li>" +
                   "<li><input placeholder=\"p&quot;q\" value=\"v\" " +
                   "data-input=\"0\"></li>" +
                   "<li><input placeholder=\"r\" value=\"s\" " +
                   "data-input=\"1\"></li>" +
                   "</ul>",
                   "ui render list")
        }
        try check("ui image and unknown kind") {
            try eq(NewrRt.uiRender(
                NewrRt.uiImage("https://example.com/x.png")),
                "<img src=\"https://example.com/x.png\" alt=\"\">",
                "ui render image")
            _ = try throwsCode(
                { _ = try NewrRt.uiRender(
                    NewrRt.Widget(kind: "bogus")) },
                nil)
        }

        // ------------------------------------------------ Dict (Swift-only)
        try check("Dict insertion order and defaults") {
            let d: NewrRt.Dict<Int64> = NewrRt.dictOf("b", 2, "a", 1)
            try eq(d.keys, ["b", "a"], "dict keys in insertion order")
            try eq(d.get("a"), Int64(1), "dict get")
            try eq(d.get("missing"), nil, "dict get missing is nil")
            try eq(d.get("missing", default: Int64(9)), Int64(9),
                   "dict get default")
            try eq(d.contains("b"), true, "dict contains")
            try eq(d.contains("z"), false, "dict not contains")
            d.set("a", Int64(5))
            try eq(d.keys, ["b", "a"],
                   "dict set keeps first-insertion position")
            try eq(d.get("a"), Int64(5), "dict set updates value")
            _ = try throwsCode(
                { _ = try NewrRt.dictIndex(d, "missing") },
                "KeyError")
        }

#if canImport(SQLite3) || canImport(CSQLite)
        // ------------------------------------------------ db (M9b)
        try check("db open/exec/query/last_id") {
            let h = try NewrRt.dbOpen(":memory:")
            _ = try NewrRt.dbExec(h, "CREATE TABLE todos (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, done INTEGER NOT NULL, score REAL NOT NULL)", [])
            let n = try NewrRt.dbExec(h, "INSERT INTO todos (title, done, score) VALUES (?, ?, ?)", ["beli susu", false, 1.5])
            try eq(n, Int64(1), "db exec rows affected")
            try eq(NewrRt.dbLastId(h), Int64(1), "db last_id")
            let rows = try NewrRt.dbQuery(h, "SELECT id, title, done FROM todos", [], ["id", "title", "done"], ["int", "str", "bool"])
            try eq(rows.count, 1, "db query row count")
            let todo = Todo(id: rows[0][0] as! Int64, title: rows[0][1] as! String, done: rows[0][2] as! Bool)
            try eq(todo, Todo(id: 1, title: "beli susu", done: false), "db query row values")
            let scored = try NewrRt.dbQuery(h, "SELECT score FROM todos", [], ["score"], ["float"])
            try eq(scored[0][0] as! Double, 1.5, "db query float")
            try NewrRt.dbClose(h)
        }
        try check("db bind int literal and variable") {
            let h = try NewrRt.dbOpen(":memory:")
            _ = try NewrRt.dbExec(h, "CREATE TABLE t (a INTEGER, b INTEGER)", [])
            let seven: Int64 = 7
            _ = try NewrRt.dbExec(h, "INSERT INTO t (a, b) VALUES (?, ?)", [1, seven])
            let rows = try NewrRt.dbQuery(h, "SELECT a, b FROM t", [], ["a", "b"], ["int", "int"])
            try eq(rows[0][0] as! Int64, Int64(1), "db int literal binds as int")
            try eq(rows[0][1] as! Int64, Int64(7), "db int64 variable binds as int")
            try NewrRt.dbClose(h)
        }
        try check("db transactions commit and rollback") {
            let h = try NewrRt.dbOpen(":memory:")
            _ = try NewrRt.dbExec(h, "CREATE TABLE t (v TEXT)", [])
            try NewrRt.dbBegin(h)
            _ = try NewrRt.dbExec(h, "INSERT INTO t (v) VALUES (?)", ["kept"])
            try NewrRt.dbCommit(h)
            try NewrRt.dbBegin(h)
            _ = try NewrRt.dbExec(h, "INSERT INTO t (v) VALUES (?)", ["gone"])
            try NewrRt.dbRollback(h)
            let rows = try NewrRt.dbQuery(h, "SELECT v FROM t", [], ["v"], ["str"])
            try eq(rows.count, 1, "db rollback drops the row")
            try eq(rows[0][0] as! String, "kept", "db commit keeps the row")
            try NewrRt.dbClose(h)
        }
        try check("db nullable field and missing column") {
            let h = try NewrRt.dbOpen(":memory:")
            _ = try NewrRt.dbExec(h, "CREATE TABLE notes (id INTEGER, note TEXT)", [])
            _ = try NewrRt.dbExec(h, "INSERT INTO notes (id) VALUES (?)", [1])
            let rows = try NewrRt.dbQuery(h, "SELECT id, note FROM notes", [], ["id", "note"], ["int", "str?"])
            let note = NoteRow(id: rows[0][0] as! Int64, note: rows[0][1] as! String?)
            try eq(note, NoteRow(id: 1, note: nil), "db NULL into nullable field")
            _ = try throwsCode(
                { _ = try NewrRt.dbQuery(h, "SELECT id FROM notes", [], ["id", "note"], ["int", "str?"]) },
                nil)
            _ = try throwsCode(
                { _ = try NewrRt.dbQuery(h, "SELECT id, note FROM notes", [], ["id", "note"], ["int", "str"]) },
                nil)
            try NewrRt.dbClose(h)
        }
        try check("db errors: bad sql, unknown handle, double begin") {
            let h = try NewrRt.dbOpen(":memory:")
            _ = try throwsCode(
                { _ = try NewrRt.dbExec(h, "NOT SQL AT ALL", []) },
                nil)
            try NewrRt.dbBegin(h)
            _ = try throwsCode({ try NewrRt.dbBegin(h) }, nil)
            try NewrRt.dbRollback(h)
            try NewrRt.dbClose(h)
            _ = try throwsCode(
                { _ = try NewrRt.dbExec(h, "SELECT 1", []) },
                nil)
            _ = try throwsCode({ try NewrRt.dbClose(h) }, nil)
            _ = try throwsCode(
                { _ = try NewrRt.dbExec(9999, "SELECT 1", []) },
                nil)
        }
        try check("db file-backed open creates and persists") {
            let dir = FileManager.default.temporaryDirectory
            let path = dir.appendingPathComponent(
                "rtchecks-m9b-\(Int64.random(in: 0...Int64.max)).db").path
            let h = try NewrRt.dbOpen(path)
            _ = try NewrRt.dbExec(h, "CREATE TABLE t (v TEXT)", [])
            _ = try NewrRt.dbExec(h, "INSERT INTO t (v) VALUES (?)", ["saved"])
            try NewrRt.dbClose(h)
            try ok(FileManager.default.fileExists(atPath: path),
                   "db file created on open")
            let h2 = try NewrRt.dbOpen(path)
            let rows = try NewrRt.dbQuery(h2, "SELECT v FROM t", [], ["v"], ["str"])
            try eq(rows[0][0] as! String, "saved", "db file persists across open")
            try NewrRt.dbClose(h2)
            try? FileManager.default.removeItem(atPath: path)
        }
#endif

        // ------------------------------------------------ http (M9b)
        try check("http query decode and parse") {
            try eq(NewrRt._queryDecode("a+b"), "a b", "query + is a space")
            try eq(NewrRt._queryDecode("c%20d"), "c d", "query %20 decodes")
            try eq(NewrRt._queryDecode("100%25"), "100%", "query %25 decodes")
            try eq(NewrRt._queryDecode("bad%2"), "bad%2", "query bad % stays literal")
            try eq(NewrRt._queryDecode("bad%zz"), "bad%zz", "query bad hex stays literal")
            try eq(NewrRt._queryDecode("%C3%A9"), "\u{00E9}", "query UTF-8 % decodes")
            let q = NewrRt._parseQuery("id=7&name=a+b&name=c%20d&flag")
            try eq(q.get("id"), "7", "query id")
            try eq(q.get("name"), "c d", "query last value wins")
            try eq(q.get("flag"), "", "query bare key is empty")
            try eq(NewrRt._parseQuery("").count, 0, "query empty")
        }
        try check("http route validation") {
            _ = try throwsCode(
                { try NewrRt.httpRoute("fetch", "/x", { (_: HttpRequest) throws -> HttpResponse in HttpResponse(status: 200, headers: NewrRt.Dict<String>(), body: "") }, ["struct", { (_: [Any?]) -> Any? in nil }, []]) },
                nil)
            _ = try throwsCode(
                { try NewrRt.httpRoute("GET", "no-slash", { (_: HttpRequest) throws -> HttpResponse in HttpResponse(status: 200, headers: NewrRt.Dict<String>(), body: "") }, ["struct", { (_: [Any?]) -> Any? in nil }, []]) },
                nil)
        }
        try check("http fetch validation") {
            let shape: Any? = ["struct", { (vals: [Any?]) -> Any? in HttpResponse(status: vals[0] as! Int64, headers: vals[1] as! NewrRt.Dict<String>, body: vals[2] as! String) }, [["status", "int"], ["headers", ["dict", "str"]], ["body", "str"]]]
            _ = try throwsCode(
                { _ = try NewrRt.httpGet("ftp://127.0.0.1/x", 10, nil, shape) },
                nil)
            _ = try throwsCode(
                { _ = try NewrRt.httpGet("http://example.com/", 10, nil, shape) },
                nil)
            _ = try throwsCode(
                { _ = try NewrRt.httpGet("https://127.0.0.1/", 10, nil, shape) },
                nil)
            _ = try throwsCode(
                { _ = try NewrRt.httpGet("http://127.0.0.1:9/x", 0, nil, shape) },
                nil)
            _ = try throwsCode(
                { _ = try NewrRt.httpGet("http://user:pass@127.0.0.1/", 10, nil, shape) },
                nil)
            _ = try throwsCode(
                { _ = try NewrRt.httpRequest("FETCH", "http://127.0.0.1/", "", 10, nil, shape) },
                nil)
        }
        try check("http live server and fetch") {
            let reqShape: Any? = ["struct", { (vals: [Any?]) -> Any? in HttpRequest(method: vals[0] as! String, path: vals[1] as! String, headers: vals[2] as! NewrRt.Dict<String>, body: vals[3] as! String, query: vals[4] as! NewrRt.Dict<String>) }, [["method", "str"], ["path", "str"], ["headers", ["dict", "str"]], ["body", "str"], ["query", ["dict", "str"]]]]
            let respShape: Any? = ["struct", { (vals: [Any?]) -> Any? in HttpResponse(status: vals[0] as! Int64, headers: vals[1] as! NewrRt.Dict<String>, body: vals[2] as! String) }, [["status", "int"], ["headers", ["dict", "str"]], ["body", "str"]]]
            let ping = { (_: HttpRequest) throws -> HttpResponse in
                HttpResponse(status: 200, headers: NewrRt.Dict<String>(), body: "pong")
            }
            let echoQuery = { (req: HttpRequest) throws -> HttpResponse in
                HttpResponse(status: 200, headers: NewrRt.Dict<String>(), body: try NewrRt.jsonEncode(req.query, ["dict", "str"]))
            }
            let echoBody = { (req: HttpRequest) throws -> HttpResponse in
                HttpResponse(status: 201, headers: NewrRt.Dict<String>(), body: req.body)
            }
            try NewrRt.httpRoute("GET", "/ping", ping, reqShape)
            try NewrRt.httpRoute("GET", "/echo", echoQuery, reqShape)
            try NewrRt.httpRoute("POST", "/echo", echoBody, reqShape)
            // A free port: try 18099 upward until a server thread
            // answers /ping with exactly "pong" (a foreign
            // listener on the port cannot fake that body).
            var port = 0
            for candidate in 18099...18109 {
                Thread.detachNewThread {
                    try? NewrRt.httpServe(Int64(candidate))
                }
                var up = false
                for _ in 0..<20 {
                    Thread.sleep(forTimeInterval: 0.1)
                    // httpGet returns Any? and try? adds a second
                    // optional: unwrap both levels before casting.
                    if let anyResp = try? NewrRt.httpGet(
                        "http://127.0.0.1:\(candidate)/ping",
                        2, nil, respShape),
                       let resp = anyResp as? HttpResponse,
                       resp.status == 200, resp.body == "pong" {
                        up = true
                        break
                    }
                }
                if up {
                    port = candidate
                    break
                }
            }
            try ok(port != 0, "http test server came up")
            let base = "http://127.0.0.1:\(port)"
            let echoed = try NewrRt.httpGet(base + "/echo?id=7&name=a+b&name=c%20d", 10, nil, respShape) as! HttpResponse
            try eq(echoed.status, Int64(200), "http echo status")
            let q = try NewrRt.jsonDecodeDict(echoed.body, ["dict", "str"], { (base: NewrRt._DictBase) throws -> NewrRt.Dict<String> in try NewrRt.Dict<String>(fromBase: base) })
            try eq(q.get("id"), "7", "http echo query id")
            try eq(q.get("name"), "c d", "http echo query name last wins")
            let posted = try NewrRt.httpPost(base + "/echo", "{\"a\":1}", 10, nil, respShape) as! HttpResponse
            try eq(posted.status, Int64(201), "http post status")
            try eq(posted.body, "{\"a\":1}", "http post echoes the body")
            let missing = try NewrRt.httpGet(base + "/nope", 10, nil, respShape) as! HttpResponse
            try eq(missing.status, Int64(404), "http missing route is 404")
            try eq(missing.body, "", "http missing route has an empty body")
            let putMissing = try NewrRt.httpRequest("PUT", base + "/ping", "", 10, nil, respShape) as! HttpResponse
            try eq(putMissing.status, Int64(404), "http method mismatch is 404, not 405")
        }
    }
}
