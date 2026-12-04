// The newr Swift runtime (M9a).
//
// This file is the runtime half of every emitted Swift program that
// needs it: checked 64-bit integer arithmetic (Int64 + reporting
// overflow), truncating division, half-away rounding on the EXACT
// float value, the newr conversion/rendering rules, `Result`, and
// the `?.` / `??` helpers. It is stdlib + Foundation only and
// dependency-free.
//
// It lives in the compiler package as `compiler/newr_rt.swift` and
// `newr build --target swift` copies it - byte-identical - next to
// an emitted `.swift` file when (and only when) that program uses a
// helper from it. Do not edit a copied file by hand: edit this file
// in the newr repo and rebuild.
//
// Semantics are pinned in BUILD_REPORT.md §22 (N1–Nn, mirroring
// the M2 pins P1–P12, the M3 pins J1–J13, the M4 pins K1–K13 and
// the M5 pins in the Kotlin twin `compiler/newr_rt.kt`, which this
// file mirrors function for function). Every rule here is
// unit-tested in tests/swift/RtChecks.swift (run by
// tests/test_newr_rt_swift.py).
//
// The runtime is a single caseless `enum NewrRt`, so an emitted
// file runs with plain
// `swiftc -parse-as-library *.swift -o <stem>` and no build file.
// Emitted code calls helpers as `NewrRt.add(a, b)`; error classes
// are `NewrRt.NewrError` and friends.
//
// What is NOT here yet: the bot emitter (bot programs fail
// cleanly with E4001).
//
// `db.*` (M9b) is SQLite over the C API: on Apple platforms
// `import SQLite3` (the system SDK); on Linux `import CSQLite`
// (the module map in `compiler/swift/CSQLite/`, which needs
// `-I compiler/swift` and `-lsqlite3` at compile time - the
// conformance runner, `newr build --app --target swift` and
// the CI examples step all pass both when the program uses
// `db.*`). On Windows Swift there is no system SQLite, so the
// db section is compiled out there (`#if canImport`) and
// `mod_db` skips on Windows.
//
// `http.*` (M9b) is raw sockets, stdlib C calls only: Glibc on
// Linux, Darwin on macOS, WinSDK on Windows. No URLSession, no
// TLS: an `https://` fetch throws a clean error (the allowlist
// is loopback-only by default, and the conformance corpus only
// ever fetches `http://127.0.0.1`).
//
// Swift notes (all verified against the Swift language, not by
// analogy with another target):
// - `NewrError.message_` (with the trailing underscore) is the
//   newr-visible `message` field: the emitter mangles the name
//   `message` to `message_` (it collides with an emitter-reserved
//   name), so the stored property must be spelled that way. It is
//   a plain `String`, never nil: the Kotlin twin's message is
//   nullable and its emitter coalesces it to `""` at the read
//   site, while the Swift emitter reads it bare (`e.message_`).
//   A host error with no message therefore reads as `""` here.
// - `optChain` has a second overload taking `T??`: a nested `?.`
//   chain returns `R?` where `R` is itself optional, so the outer
//   call receives a doubly-optional value, which Swift does not
//   flatten to `T?` on its own.
// - `set.remove` and `random.shuffle` mutate in place, and Swift
//   `Set` / `Array` are value types: the emitter passes them
//   `inout` (`&s`, `&xs`) and the runtime takes them `inout`.
// - The JSON struct factory closure returns `Any?`, not the
//   concrete struct: Swift function types are reified, so a
//   `([Any?]) -> Todo` closure cannot be cast to
//   `([Any?]) -> Any?` at runtime - the emitter declares the
//   factory with the `Any?` return type (see `_shape_literal`).

import Foundation

#if canImport(Glibc)
import Glibc
#endif
#if canImport(Darwin)
import Darwin
#endif
#if canImport(WinSDK)
import WinSDK
#endif

// SQLite (M9b, `db.*`): the system module on Apple platforms,
// the shipped CSQLite module map on Linux, neither on Windows
// Swift (no system SQLite there - the db section below is
// compiled out and `mod_db` skips on Windows).
#if canImport(SQLite3)
import SQLite3
#elseif canImport(CSQLite)
import CSQLite
#endif

/// The newr Swift runtime: every helper the Swift emitter calls.
enum NewrRt {

    // ------------------------------------------------------------ bignum
    //
    // A minimal signed big integer, only what the exact-decimal
    // machinery needs: build from a 64-bit value or a decimal
    // string, shift left, multiply by a small int, add one, add
    // and subtract, compare against the int64 bounds, render as a
    // decimal string, and approximate as a Double. Limbs are
    // UInt32, little-endian, with no trailing zero limbs (the
    // empty array is zero). Swift has no BigInteger in the stdlib;
    // the Kotlin twin uses java.math.BigInteger for the same jobs.

    struct _BigInt: Equatable {
        /// True when the value is negative (never true for zero).
        var neg: Bool = false
        /// Magnitude limbs, little-endian, no trailing zeros.
        var mag: [UInt32] = []

        static let zero = _BigInt()

        var isZero: Bool { mag.isEmpty }

        init() {}

        init(_ value: Int64) {
            if value == 0 { return }
            neg = value < 0
            // Int64.min has no positive twin: take the magnitude
            // from the bit pattern instead of negating.
            var m = value == Int64.min
                ? UInt64(1) << 63
                : UInt64(value < 0 ? -value : value)
            while m > 0 {
                mag.append(UInt32(m & 0xFFFF_FFFF))
                m >>= 32
            }
        }

        init(_ value: UInt64) {
            var m = value
            while m > 0 {
                mag.append(UInt32(m & 0xFFFF_FFFF))
                m >>= 32
            }
        }

        /// Parse a decimal string (optional leading `-`/`+`,
        /// digits only - the caller validates the shape). Never
        /// fails on well-formed input.
        init(decimalString s: String) {
            var text = s
            if text.hasPrefix("-") {
                neg = true
                text.removeFirst()
            } else if text.hasPrefix("+") {
                text.removeFirst()
            }
            for ch in text {
                guard let d = ch.wholeNumberValue else { continue }
                mulSmall(10)
                addSmall(UInt32(d))
            }
            normalize()
        }

        mutating func normalize() {
            while let last = mag.last, last == 0 { mag.removeLast() }
            if mag.isEmpty { neg = false }
        }

        /// Multiply the magnitude by a small int (in place).
        mutating func mulSmall(_ n: UInt32) {
            if isZero || n == 1 { return }
            if n == 0 { mag = []; neg = false; return }
            var carry: UInt64 = 0
            for i in mag.indices {
                let p = UInt64(mag[i]) * UInt64(n) + carry
                mag[i] = UInt32(p & 0xFFFF_FFFF)
                carry = p >> 32
            }
            while carry > 0 {
                mag.append(UInt32(carry & 0xFFFF_FFFF))
                carry >>= 32
            }
        }

        /// Add a small int to the magnitude (in place).
        mutating func addSmall(_ n: UInt32) {
            var carry = UInt64(n)
            var i = 0
            while carry > 0 {
                if i >= mag.count { mag.append(0) }
                let s = UInt64(mag[i]) + carry
                mag[i] = UInt32(s & 0xFFFF_FFFF)
                carry = s >> 32
                i += 1
            }
        }

        /// Shift the magnitude left by `bits` (in place).
        mutating func shiftLeft(_ bits: Int) {
            if isZero || bits == 0 { return }
            let limbs = bits / 32
            let rem = bits % 32
            if rem != 0 {
                var carry: UInt32 = 0
                for i in mag.indices {
                    let v = (mag[i] << rem) | carry
                    carry = mag[i] >> (32 - rem)
                    mag[i] = v
                }
                if carry != 0 { mag.append(carry) }
            }
            if limbs > 0 {
                mag.insert(contentsOf: [UInt32](repeating: 0, count: limbs),
                           at: 0)
            }
        }

        /// The magnitude, as a decimal string (no sign).
        func magnitudeString() -> String {
            if isZero { return "0" }
            // Repeated divmod by 1e9, nine digits at a time.
            var limbs = mag
            var chunks: [UInt32] = []
            while !limbs.isEmpty {
                var rem: UInt64 = 0
                for i in limbs.indices.reversed() {
                    let cur = (rem << 32) | UInt64(limbs[i])
                    limbs[i] = UInt32(cur / 1_000_000_000)
                    rem = cur % 1_000_000_000
                }
                while let last = limbs.last, last == 0 { limbs.removeLast() }
                chunks.append(UInt32(rem))
            }
            var out = String(chunks.removeLast())
            while let c = chunks.popLast() {
                out += String(format: "%09u", c)
            }
            return out
        }

        func toString() -> String {
            neg ? "-" + magnitudeString() : magnitudeString()
        }

        /// Compare magnitudes: -1 / 0 / 1.
        func compareMagnitude(_ other: _BigInt) -> Int {
            if mag.count != other.mag.count {
                return mag.count < other.mag.count ? -1 : 1
            }
            for i in mag.indices.reversed() {
                if mag[i] != other.mag[i] {
                    return mag[i] < other.mag[i] ? -1 : 1
                }
            }
            return 0
        }

        /// Compare signed values: -1 / 0 / 1.
        func compare(_ other: _BigInt) -> Int {
            if neg != other.neg { return neg ? -1 : 1 }
            let c = compareMagnitude(other)
            return neg ? -c : c
        }

        static func == (lhs: _BigInt, rhs: _BigInt) -> Bool {
            lhs.neg == rhs.neg && lhs.mag == rhs.mag
        }

        /// Signed addition (both operands may be negative).
        func adding(_ other: _BigInt) -> _BigInt {
            if neg == other.neg {
                var out = _BigInt()
                out.neg = neg
                out.mag = _addMagnitudes(mag, other.mag)
                out.normalize()
                return out
            }
            let c = compareMagnitude(other)
            if c == 0 { return .zero }
            var out = _BigInt()
            if c > 0 {
                out.neg = neg
                out.mag = _subMagnitudes(mag, other.mag)
            } else {
                out.neg = other.neg
                out.mag = _subMagnitudes(other.mag, mag)
            }
            out.normalize()
            return out
        }

        func negated() -> _BigInt {
            var out = self
            if !isZero { out.neg = !neg }
            return out
        }

        /// The value as a Double, rounded to nearest (ties to
        /// even, like the JVM's BigInteger.doubleValue). May be
        /// infinite for magnitudes above Double.greatestFiniteMagnitude.
        func toDouble() -> Double {
            if isZero { return 0 }
            let totalBits = mag.count * 32 - mag.last!.leadingZeroBitCount
            if totalBits <= 53 {
                // Exact: the whole magnitude fits in a UInt64.
                var v: UInt64 = 0
                for i in mag.indices.reversed() {
                    v = (v << 32) | UInt64(mag[i])
                }
                return (neg ? -1 : 1) * Double(v)
            }
            // Top 53 bits, with the guard bit and the sticky bit
            // below them for round-to-nearest-even.
            let shift = totalBits - 53
            let (shifted, guardBit, sticky) = shiftedRight(shift)
            var top: UInt64 = 0
            for i in shifted.mag.indices.reversed() {
                top = (top << 32) | UInt64(shifted.mag[i])
            }
            var exp = shift
            if guardBit && (sticky || (top & 1) == 1) {
                top += 1
                if top >= (1 << 53) {
                    top >>= 1
                    exp += 1
                }
            }
            return (neg ? -1 : 1) * Double(top) * NewrRt._pow2(exp)
        }

        /// Shift the magnitude right by `bits`, returning the
        /// shifted value plus the guard bit (the highest dropped
        /// bit) and the sticky bit (whether any lower dropped bit
        /// is set). Used by toDouble's rounding.
        func shiftedRight(_ bits: Int) -> (_BigInt, Bool, Bool) {
            if bits <= 0 { return (self, false, false) }
            let limbShift = bits / 32
            let bitShift = bits % 32
            // Guard: bit (bits - 1) of the original magnitude.
            var guardBit = false
            var sticky = false
            if bitShift > 0 {
                if limbShift < mag.count {
                    guardBit = ((mag[limbShift] >> (bitShift - 1)) & 1) == 1
                    let lowMask: UInt32 = bitShift > 1
                        ? (1 << (bitShift - 1)) - 1 : 0
                    sticky = (mag[limbShift] & lowMask) != 0
                }
            } else if limbShift > 0 && limbShift - 1 < mag.count {
                guardBit = ((mag[limbShift - 1] >> 31) & 1) == 1
                sticky = (mag[limbShift - 1] & 0x7FFF_FFFF) != 0
            }
            if !sticky {
                for i in 0..<min(limbShift, mag.count) {
                    if mag[i] != 0 { sticky = true; break }
                }
            }
            var out = _BigInt()
            out.neg = neg
            if limbShift < mag.count {
                var limbs: [UInt32] = []
                if bitShift == 0 {
                    limbs = Array(mag[limbShift...])
                } else {
                    var carry: UInt32 = 0
                    for i in (limbShift..<mag.count).reversed() {
                        let v = (mag[i] >> bitShift) | carry
                        carry = mag[i] << (32 - bitShift)
                        limbs.insert(v, at: 0)
                    }
                }
                out.mag = limbs
            }
            out.normalize()
            return (out, guardBit, sticky)
        }
    }

    /// Add two little-endian limb arrays (a >= b is not required).
    static func _addMagnitudes(_ a: [UInt32], _ b: [UInt32]) -> [UInt32] {
        var out: [UInt32] = []
        out.reserveCapacity(max(a.count, b.count) + 1)
        var carry: UInt64 = 0
        for i in 0..<max(a.count, b.count) {
            let x = i < a.count ? UInt64(a[i]) : 0
            let y = i < b.count ? UInt64(b[i]) : 0
            let s = x + y + carry
            out.append(UInt32(s & 0xFFFF_FFFF))
            carry = s >> 32
        }
        if carry > 0 { out.append(UInt32(carry)) }
        return out
    }

    /// Subtract limb arrays (requires a >= b as magnitudes).
    static func _subMagnitudes(_ a: [UInt32], _ b: [UInt32]) -> [UInt32] {
        var out: [UInt32] = []
        out.reserveCapacity(a.count)
        var borrow: Int64 = 0
        for i in a.indices {
            let x = Int64(a[i])
            let y = i < b.count ? Int64(b[i]) : 0
            var d = x - y - borrow
            if d < 0 {
                d += 1 << 32
                borrow = 1
            } else {
                borrow = 0
            }
            out.append(UInt32(d))
        }
        while let last = out.last, last == 0 { out.removeLast() }
        return out
    }

    /// 2**e as a Double (e in [-1075, 1024]; Double handles the
    /// range directly, including subnormals at the low end).
    static func _pow2(_ e: Int) -> Double {
        if e >= 0 {
            var r = 1.0
            var n = e
            var b = 2.0
            while n > 0 {
                if n & 1 == 1 { r *= b }
                b *= b
                n >>= 1
            }
            return r
        }
        return 1.0 / _pow2(-e)
    }

    /// Exact decimal expansion of a finite double: value =
    /// sign * digits / 10**scale, digits a non-negative _BigInt.
    /// Mirrors the Kotlin twin's exactDecimal (same bit
    /// decomposition) and the JS twin's _exactDecimal.
    struct _ExactDecimal {
        var sign: Int64
        var digits: _BigInt
        var scale: Int
    }

    static func _exactDecimal(_ x: Double) -> _ExactDecimal {
        let bits = x.bitPattern
        let sign: Int64 = (bits >> 63) == 1 ? -1 : 1
        let expBits = Int((bits >> 52) & 0x7FF)
        let frac = bits & ((1 << 52) - 1)
        let m: UInt64
        let e: Int
        if expBits == 0 {
            // Subnormal (or zero): no implicit leading 1.
            m = frac
            e = -1074
        } else {
            m = frac | (1 << 52)
            e = expBits - 1075
        }
        if m == 0 {
            return _ExactDecimal(sign: sign, digits: .zero, scale: 0)
        }
        if e >= 0 {
            var digits = _BigInt(m)
            digits.shiftLeft(e)
            return _ExactDecimal(sign: sign, digits: digits, scale: 0)
        }
        // m / 2**(-e) == m * 5**(-e) / 10**(-e).
        var digits = _BigInt(m)
        for _ in 0..<(-e) { digits.mulSmall(5) }
        return _ExactDecimal(sign: sign, digits: digits, scale: -e)
    }

    /// Render a digit string + decimal exponent as a plain
    /// decimal literal (no exponent) for parsing/comparison.
    static func _decimalString(digits: String, e10: Int) -> String {
        let point = e10 + 1
        if point <= 0 {
            return "0." + String(repeating: "0", count: -point) + digits
        }
        if point >= digits.count {
            return digits + String(repeating: "0",
                                   count: point - digits.count)
        }
        let i = digits.index(digits.startIndex, offsetBy: point)
        return String(digits[..<i]) + "." + String(digits[i...])
    }

    /// Round the exact decimal (digits / 10**scale, digits a
    /// non-negative decimal string) to `n` places after the
    /// point, half away from zero. Returns (roundedDigits, places)
    /// with value = rounded / 10**places. String surgery, not
    /// big division: the dropped tail decides the rounding, and
    /// exactly half rounds UP (away from zero), matching the
    /// Kotlin twin's `2r >= div` rule.
    static func _roundDecimal(digits: String, scale: Int,
                              n: Int) -> (String, Int) {
        if scale <= n {
            // Already exact at n places.
            return (digits, scale)
        }
        let drop = scale - n
        // The kept head (may be empty) and the dropped tail,
        // left-padded with zeros to `drop` digits when the digit
        // string is shorter than the drop.
        let padded = drop > digits.count
            ? String(repeating: "0", count: drop - digits.count) + digits
            : digits
        let kept = String(padded.dropLast(drop))
        let tail = String(padded.suffix(drop))
        var roundUp = false
        if let first = tail.first {
            if first > "5" {
                roundUp = true
            } else if first == "5" {
                // Exactly half, or more than half: both round up
                // (half away from zero - the Kotlin twin's
                // `2r >= div` rule).
                roundUp = true
            }
        }
        if !roundUp { return (kept.isEmpty ? "0" : kept, n) }
        // kept + 1 as a decimal string (may carry to a new digit).
        var bumped = _BigInt(decimalString: kept.isEmpty ? "0" : kept)
        bumped = bumped.adding(_BigInt(Int64(1)))
        return (bumped.magnitudeString(), n)
    }

    /// Render a rounded decimal (digits * 10**(-places)) as a
    /// decimal string. `places` may be negative (round(x, -1)
    /// rounds to tens): then the value is digits * 10**(-places).
    static func _decimalStringFromRounded(digits: String,
                                          places: Int) -> String {
        if places == 0 { return digits }
        if places < 0 {
            return digits + String(repeating: "0", count: -places)
        }
        if digits.count > places {
            let i = digits.index(digits.endIndex, offsetBy: -places)
            return String(digits[..<i]) + "." + String(digits[i...])
        }
        return "0." + String(repeating: "0",
                              count: places - digits.count) + digits
    }

    // ------------------------------------------------------------ errors

    /// Base of every newr `error` value. Carries the error
    /// payload. `code` is nil unless set (a caught host error
    /// keeps its own code via asError). `message_` is the
    /// newr-visible `message` field (see the header note: the
    /// emitter mangles `message` to `message_`, and reads it bare,
    /// so it is a plain String, never nil).
    class NewrError: Error, CustomStringConvertible, Equatable, Hashable {
        let message_: String
        let code: String?
        let payload: Any?

        init(_ message: String, code: String? = nil, payload: Any? = nil) {
            self.message_ = message
            self.code = code
            self.payload = payload
        }

        var description: String { message_ }

        // Errors compare by identity (the Kotlin twin's `a === b`
        // rule in eq); the hash agrees with that.
        static func == (lhs: NewrError, rhs: NewrError) -> Bool {
            lhs === rhs
        }

        func hash(into hasher: inout Hasher) {
            hasher.combine(ObjectIdentifier(self))
        }
    }

    /// Checked-int overflow. The Python target's NewrOverflowError
    /// is a NewrError subclass constructed WITHOUT a code, so a newr
    /// `catch e:` sees e.code == none (the class is told by `name`,
    /// not by `code`). The builtin OverflowError (round(inf),
    /// int(inf), float(huge int)) is a different site: it throws
    /// codedError("OverflowError", ...) instead.
    class NewrOverflowError: NewrError {}

    /// Division or modulo by zero. Same code rule as above: the
    /// Python twin is constructed without a code, so e.code is none
    /// in a `catch`. The builtin sites - `0.0 ** -1`, where Python
    /// raises ZeroDivisionError itself, and float `/` by zero, where
    /// Python's native `/` raises it - throw
    /// codedError("ZeroDivisionError", ...) in powFloat and fdiv
    /// instead.
    class NewrDivisionByZeroError: NewrError {}

    /// An error with a host-style code (IndexError, KeyError,
    /// ValueError): the Python target raises the builtin of that
    /// name, so a newr `catch e:` sees the same code on both targets.
    static func codedError(_ code: String, _ message: String) -> NewrError {
        NewrError(message, code: code)
    }

    /// Coerce whatever a `catch` caught into a newr `error` value.
    /// A `NewrError` passes through unchanged; a plain Swift Error
    /// keeps its message and gains its type name as the code; a
    /// string becomes an error with that message. This is what makes
    /// `.message` / `.code` total inside every `catch` body
    /// (SPEC §10).
    static func asError(_ e: Any?) -> NewrError {
        if let err = e as? NewrError { return err }
        if let s = e as? String { return NewrError(s) }
        if let err = e as? Error {
            let message = err.localizedDescription
            let code = String(describing: type(of: err))
            return NewrError(message.isEmpty ? "" : message, code: code)
        }
        if let v = e { return NewrError(toStr(v)) }
        return NewrError("null")
    }

    /// Return `v` if it fits in signed 64-bit, else raise.
    static func checkInt(_ v: Int64) -> Int64 { v }

    /// Return `v` if it fits in signed 64-bit, else raise.
    static func checkInt(_ v: _BigInt) throws -> Int64 {
        let lo = _BigInt(Int64.min)
        let hi = _BigInt(Int64.max)
        if v.compare(lo) < 0 || v.compare(hi) > 0 {
            throw NewrOverflowError(
                "integer overflow: \(v.toString()) is outside int64 range")
        }
        // Accumulate as UInt64 so Int64.min (magnitude 2**63)
        // never passes through a negating Int64 operation (which
        // would trap on -Int64.min).
        var u: UInt64 = 0
        for i in v.mag.indices.reversed() {
            u = (u << 32) | UInt64(v.mag[i])
        }
        if v.neg {
            if u == (1 << 63) { return Int64.min }
            return -Int64(u)
        }
        return Int64(u)
    }

    // ------------------------------------------------------------ checked int arithmetic

    static func add(_ a: Int64, _ b: Int64) throws -> Int64 {
        let (r, overflow) = a.addingReportingOverflow(b)
        if overflow {
            let sum = _BigInt(a).adding(_BigInt(b))
            throw NewrOverflowError(
                "integer overflow: \(sum.toString()) is outside int64 range")
        }
        return r
    }

    static func sub(_ a: Int64, _ b: Int64) throws -> Int64 {
        let (r, overflow) = a.subtractingReportingOverflow(b)
        if overflow {
            let diff = _BigInt(a).adding(_BigInt(b).negated())
            throw NewrOverflowError(
                "integer overflow: \(diff.toString()) is outside int64 range")
        }
        return r
    }

    static func mul(_ a: Int64, _ b: Int64) throws -> Int64 {
        let (r, overflow) = a.multipliedReportingOverflow(by: b)
        if overflow {
            // The exact product, for the message (computed with
            // magnitudes; rare path, never hot).
            let mag = _mulMagnitudes(_BigInt(a), _BigInt(b))
            throw NewrOverflowError(
                "integer overflow: \(mag.toString()) is outside int64 range")
        }
        return r
    }

    /// Magnitude product of two _BigInts, as a signed _BigInt
    /// (used only for overflow messages).
    static func _mulMagnitudes(_ a: _BigInt, _ b: _BigInt) -> _BigInt {
        if a.isZero || b.isZero { return .zero }
        var out = _BigInt()
        out.neg = a.neg != b.neg
        var limbs = [UInt32](repeating: 0, count: a.mag.count + b.mag.count)
        for i in a.mag.indices {
            var carry: UInt64 = 0
            for j in b.mag.indices {
                let p = UInt64(a.mag[i]) * UInt64(b.mag[j])
                    + UInt64(limbs[i + j]) + carry
                limbs[i + j] = UInt32(p & 0xFFFF_FFFF)
                carry = p >> 32
            }
            var k = i + b.mag.count
            while carry > 0 {
                let s = UInt64(limbs[k]) + carry
                limbs[k] = UInt32(s & 0xFFFF_FFFF)
                carry = s >> 32
                k += 1
            }
        }
        out.mag = limbs
        out.normalize()
        return out
    }

    static func neg(_ a: Int64) throws -> Int64 {
        if a == Int64.min {
            throw NewrOverflowError(
                "integer overflow: 9223372036854775808 is outside int64 range")
        }
        return -a
    }

    static func powInt(_ a: Int64, _ b: Int64) throws -> Int64 {
        // newr `**` on ints: checked, bounded before computing.
        // A negative exponent is an error (an int result cannot
        // represent it). The exponent is bounded by repeated
        // squaring with a check at every multiply - `10 ** 10**9`
        // raises instead of allocating by computing blindly.
        if b < 0 {
            throw NewrError("negative exponent for int pow")
        }
        if a == 0 { return b == 0 ? 1 : 0 }
        if a == 1 { return 1 }
        if a == -1 { return b % 2 == 1 ? -1 : 1 }
        var result: Int64 = 1
        var base = a
        var exp = b
        while exp > 0 {
            if exp % 2 == 1 {
                result = try mul(result, base)
            }
            exp /= 2
            if exp > 0 {
                base = try mul(base, base)
            }
        }
        return result
    }

    static func tdiv(_ a: Int64, _ b: Int64) throws -> Int64 {
        // newr `/` on ints: truncating division (toward zero).
        // Swift `/` on Int64 already truncates - the check is the
        // two error cases (and Swift traps on the MIN / -1 case,
        // so it is checked first).
        if b == 0 {
            throw NewrDivisionByZeroError("integer division by zero")
        }
        if a == Int64.min && b == -1 {
            throw NewrOverflowError("integer overflow: INT64_MIN / -1")
        }
        return a / b
    }

    static func tmod(_ a: Int64, _ b: Int64) throws -> Int64 {
        // newr `%` on ints: remainder with the dividend's sign.
        // Swift `%` already takes the dividend's sign.
        if b == 0 {
            throw NewrDivisionByZeroError("integer modulo by zero")
        }
        if a == Int64.min && b == -1 {
            return 0 // mathematically 0; no overflow (unlike division)
        }
        return a % b
    }

    static func powFloat(_ a: Double, _ b: Double) throws -> Double {
        // newr `**` on floats: IEEE semantics. Foundation's pow
        // already returns NaN for a negative base with a fractional
        // exponent (Python returns a complex there - newr has no
        // complex type, so the answer is NaN) and Infinity on
        // overflow. The one case it gets wrong is a zero base
        // with a negative exponent: pow gives Infinity, Python
        // raises ZeroDivisionError.
        if a == 0 && b < 0 {
            // Python raises the builtin ZeroDivisionError here (not
            // the NewrError subclass), so a `catch e:` sees code
            // "ZeroDivisionError" - codedError, not the class.
            throw codedError("ZeroDivisionError",
                             "0.0 cannot be raised to a negative power")
        }
        return pow(a, b)
    }

    static func fmod(_ a: Double, _ b: Double) throws -> Double {
        // newr `%` on floats: C `fmod` semantics (dividend's
        // sign). Division by zero raises like the int case
        // (Foundation would give NaN).
        if b == 0 {
            throw NewrDivisionByZeroError("float modulo by zero")
        }
        return a.truncatingRemainder(dividingBy: b)
    }

    static func fdiv(_ a: Double, _ b: Double) throws -> Double {
        // newr `/` on floats: IEEE division, except division by
        // zero raises like Python (Foundation would give Infinity
        // for a non-zero dividend and NaN for 0/0). `b == 0`
        // covers -0 as well. Python's native `/` raises the
        // BUILTIN ZeroDivisionError, so this throws the coded
        // error, not the codeless class - a `catch e:` sees
        // e.code == "ZeroDivisionError" on both targets.
        if b == 0 {
            throw codedError("ZeroDivisionError", "float division by zero")
        }
        return a / b
    }

    // ------------------------------------------------------------ rounding (P2 / J3)

    /// Round the exact decimal (digits / 10**scale) to `n` places,
    /// half away from zero, as a double. `n` below -308 rounds every
    /// finite double to (signed) zero - 10**309 already exceeds the
    /// largest finite double, so no huge power is ever built.
    static func _roundExactToDouble(sign: Int64, digits: _BigInt,
                                    scale: Int, n: Int64) -> Double {
        if n < -308 {
            return sign < 0 ? -0.0 : 0.0
        }
        let rd = _roundDecimal(digits: digits.magnitudeString(),
                               scale: scale, n: Int(n))
        if rd.0 == "0" {
            // Preserve a negative zero: round(-0.001, 2) is -0.0.
            return sign < 0 ? -0.0 : 0.0
        }
        let text = _decimalStringFromRounded(digits: rd.0, places: rd.1)
        return Double((sign < 0 ? "-" : "") + text) ?? 0
    }

    /// newr `round()`: half-away-from-zero (schoolbook), on the
    /// EXACT value of the float - not its shortest repr.
    /// `round(2.675, 2)` is 2.67, because the float 2.675 is stored
    /// slightly below 2.675. `round(x)` returns an `int` (int64
    /// range-checked); `round(x, n)` returns a `float`. Non-finite
    /// input: `round(inf)` raises (Python's behaviour);
    /// `round(inf, n)` returns `inf`, `round(nan, n)` returns `nan`.
    /// An int input rounds its exact value too (unlike the JS
    /// runtime, which returns an int input unchanged when ndigits
    /// is given - `round(5, -1)` is 10 in Python, 5 in JS).
    static func roundHalfAway(_ x: Double) throws -> Int64 {
        if !x.isFinite {
            // Python raises the builtin OverflowError here.
            throw codedError("OverflowError",
                             "cannot round infinite or NaN value")
        }
        let d = _exactDecimal(x)
        let rd = _roundDecimal(digits: d.digits.magnitudeString(),
                               scale: d.scale, n: 0)
        var mag = _BigInt(decimalString: rd.0)
        if d.sign < 0 { mag = mag.negated() }
        return try checkInt(mag)
    }

    static func roundHalfAway(_ x: Double, _ n: Int64) -> Double {
        if !x.isFinite { return x }
        let d = _exactDecimal(x)
        return _roundExactToDouble(sign: d.sign, digits: d.digits,
                                   scale: d.scale, n: n)
    }

    static func roundHalfAway(_ x: Int64) -> Int64 { x }

    static func roundHalfAway(_ x: Int64, _ n: Int64) -> Double {
        let mag = _BigInt(x)
        // The magnitude of Int64.min is 2**63, which _BigInt
        // holds exactly; the sign is carried separately.
        var digits = _BigInt()
        digits.mag = mag.mag
        return _roundExactToDouble(sign: x < 0 ? -1 : 1, digits: digits,
                                   scale: 0, n: n)
    }

    static func roundHalfAway(_ x: Bool) -> Int64 { x ? 1 : 0 }

    static func roundHalfAway(_ x: Bool, _ n: Int64) -> Double {
        roundHalfAway(Int64(x ? 1 : 0), n)
    }

    // ------------------------------------------------------------ conversions

    /// JSON-style quoting for error messages (mirrors the Kotlin
    /// twin's jsonString and JS JSON.stringify on a string).
    static func _jsonString(_ x: String) -> String {
        var out = "\""
        for scalar in x.unicodeScalars {
            switch scalar {
            case "\"": out += "\\\""
            case "\\": out += "\\\\"
            case "\n": out += "\\n"
            case "\r": out += "\\r"
            case "\t": out += "\\t"
            default:
                if scalar.value < 0x20 {
                    out += String(format: "\\u%04x", scalar.value)
                } else {
                    out += String(scalar)
                }
            }
        }
        return out + "\""
    }

    /// Whether `t` (already trimmed) is a plain integer literal:
    /// `^[+-]?\d+$`.
    static func _isIntString(_ t: String) -> Bool {
        var s = t
        if s.hasPrefix("+") || s.hasPrefix("-") { s.removeFirst() }
        return !s.isEmpty && s.allSatisfy { $0.isNumber && $0.isASCII }
    }

    /// Whether `t` (already trimmed, underscores removed) is a
    /// float literal: `^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$`.
    static func _isFloatString(_ t: String) -> Bool {
        var s = t
        if s.hasPrefix("+") || s.hasPrefix("-") { s.removeFirst() }
        var mantissa = ""
        var i = s.startIndex
        while i < s.endIndex && s[i].isNumber && s[i].isASCII {
            mantissa.append(s[i])
            i = s.index(after: i)
        }
        var hasDot = false
        var fracDigits = 0
        if i < s.endIndex && s[i] == "." {
            hasDot = true
            i = s.index(after: i)
            while i < s.endIndex && s[i].isNumber && s[i].isASCII {
                fracDigits += 1
                i = s.index(after: i)
            }
        }
        if mantissa.isEmpty && !(hasDot && fracDigits > 0) { return false }
        if i < s.endIndex && (s[i] == "e" || s[i] == "E") {
            i = s.index(after: i)
            if i < s.endIndex && (s[i] == "+" || s[i] == "-") {
                i = s.index(after: i)
            }
            var expDigits = 0
            while i < s.endIndex && s[i].isNumber && s[i].isASCII {
                expDigits += 1
                i = s.index(after: i)
            }
            if expDigits == 0 { return false }
        }
        return i == s.endIndex
    }

    /// Largest magnitude whose double conversion is finite in the
    /// Python sense: float(2**1024 - 2**971) is finite, one more is
    /// inf (mirrors the Kotlin twin's MAX_FLOAT_BIGINT).
    static func _maxFloatBigInt() -> _BigInt {
        var hi = _BigInt(Int64(1))
        hi.shiftLeft(1024)
        var lo = _BigInt(Int64(1))
        lo.shiftLeft(971)
        return hi.adding(lo.negated())
    }

    /// newr `int(x)`: from str (parses; throws on invalid) or
    /// float (truncates toward zero). The result is int64
    /// range-checked. `int("3.5")` raises ValueError.
    static func toInt(_ x: Any?) throws -> Int64 {
        if let b = x as? Bool { return b ? 1 : 0 }
        if let v = x as? _BigInt { return try checkInt(v) }
        if let v = x as? Int64 { return v }
        if let v = x as? Int { return Int64(v) }
        if let d = x as? Double {
            if !d.isFinite {
                // Python raises the builtin OverflowError here.
                throw codedError("OverflowError",
                                 "cannot convert infinite or NaN to int")
            }
            if d >= 9223372036854775808.0 || d <= -9223372036854775808.0 {
                throw NewrOverflowError(
                    "integer overflow: \(floatStr(d)) is outside int64 range")
            }
            return Int64(d)
        }
        if let s = x as? String {
            let t = s.trimmingCharacters(in: .whitespaces)
            if _isIntString(t) {
                return try checkInt(_BigInt(decimalString: t))
            }
            throw codedError("ValueError",
                             "invalid literal for int(): " + _jsonString(s))
        }
        throw NewrError("cannot convert \(_typeName(x)) to int")
    }

    /// newr `float(x)`: from str or int. `float("inf")` /
    /// `float("nan")` are accepted (Python behaviour); a huge int
    /// raises OverflowError.
    static func toFloat(_ x: Any?) throws -> Double {
        if let b = x as? Bool { return b ? 1.0 : 0.0 }
        if let v = x as? _BigInt {
            let limit = _maxFloatBigInt()
            if v.compare(limit) > 0 || v.compare(limit.negated()) < 0 {
                // Python raises the builtin OverflowError here.
                throw codedError("OverflowError",
                                 "int too large to convert to float")
            }
            return v.toDouble()
        }
        if let v = x as? Int64 { return Double(v) }
        if let v = x as? Int { return Double(v) }
        if let d = x as? Double { return d }
        if let s = x as? String {
            let t = s.trimmingCharacters(in: .whitespaces)
                .replacingOccurrences(of: "_", with: "")
            let low = t.lowercased()
            if low == "inf" || low == "+inf"
                || low == "infinity" || low == "+infinity" {
                return Double.infinity
            }
            if low == "-inf" || low == "-infinity" {
                return -Double.infinity
            }
            if low == "nan" || low == "+nan" || low == "-nan" {
                return Double.nan
            }
            if _isFloatString(t) {
                // Double's parser is correctly rounded; the regex
                // above already rejected hex and other shapes it
                // would otherwise accept.
                if let d = Double(t) { return d }
            }
            throw codedError("ValueError",
                             "could not convert string to float: "
                             + _jsonString(s))
        }
        throw NewrError("cannot convert \(_typeName(x)) to float")
    }

    /// newr `bool(x)`: from str (`"true"`/`"false"`, exact
    /// lowercase) or int (0 -> false). P7: parsing, not truthiness.
    static func toBool(_ x: Any?) throws -> Bool {
        if let b = x as? Bool { return b }
        if let s = x as? String {
            if s == "true" { return true }
            if s == "false" { return false }
            throw codedError("ValueError",
                             "invalid bool: " + _jsonString(s)
                             + " (expected \"true\" or \"false\")")
        }
        if let v = x as? _BigInt { return !v.isZero }
        if let v = x as? Double { return v != 0 }
        if let v = x as? Int64 { return v != 0 }
        if let v = x as? Int { return v != 0 }
        throw NewrError("cannot convert \(_typeName(x)) to bool")
    }

    static func _typeName(_ x: Any?) -> String {
        if x == nil { return "none" }
        if x is String { return "str" }
        if x is Bool { return "bool" }
        if x is Double { return "float" }
        if x is Int64 || x is Int || x is _BigInt { return "int" }
        if x is [Any?] { return "list" }
        if x is _DictBase { return "dict" }
        if let m = Mirror(reflecting: x!).displayStyle, m == .set {
            return "set"
        }
        return String(describing: type(of: x!))
    }

    /// Float rendering with PYTHON repr semantics (J4): shortest
    /// round-trip digits, scientific notation iff the decimal
    /// exponent is < -4 or >= 16, ".0" for integral floats. The
    /// digits are derived here from the EXACT decimal expansion:
    /// the shortest prefix that parses back to the same double
    /// (round to nearest, ties to even - David Gay's dtoa mode 0,
    /// the rule behind Python's repr).
    static func floatStr(_ x: Double) -> String {
        if x.isNaN { return "nan" }
        if x == Double.infinity { return "inf" }
        if x == -Double.infinity { return "-inf" }
        if x == 0 {
            return x.bitPattern >> 63 == 1 ? "-0.0" : "0.0"
        }
        let neg = x < 0
        let ax = neg ? -x : x
        // Exact decimal digits of ax (finite expansion - every
        // binary fraction has one) plus the decimal exponent of
        // the leading digit.
        let exact = _exactDecimal(ax)
        var digits = exact.digits.magnitudeString()
        let scale = exact.scale
        let point = digits.count - scale // value = digits with . after `point`
        let e10 = point - 1
        // Strip trailing zeros (they carry no information).
        while digits.count > 1 && digits.hasSuffix("0") {
            digits.removeLast()
        }
        // Shortest prefix that round-trips.
        var best: String? = nil
        var bestE10 = e10
        for k in 1...digits.count {
            let prefix = String(digits.prefix(k))
            var rounded = prefix
            var re10 = e10
            if k < digits.count {
                let rest = String(digits.dropFirst(k))
                let first = rest.first!
                var roundUp: Bool
                if first > "5" {
                    roundUp = true
                } else if first < "5" {
                    roundUp = false
                } else if rest.dropFirst().contains(where: { $0 != "0" }) {
                    roundUp = true // more than half
                } else {
                    // Exactly half: ties to even.
                    roundUp = (Int(String(prefix.last!))! % 2) == 1
                }
                if roundUp {
                    var bumped = _BigInt(decimalString: prefix)
                    bumped = bumped.adding(_BigInt(Int64(1)))
                    rounded = bumped.magnitudeString()
                    if rounded.count > prefix.count {
                        re10 = e10 + 1 // 999 -> 1000
                    }
                }
            }
            // Does this candidate parse back to ax?
            let cand = _decimalString(digits: rounded, e10: re10)
            if Double(cand) == ax {
                best = rounded
                bestE10 = re10
                break
            }
        }
        var bestStr = best ?? digits
        // Strip trailing zeros from the rounded digits (rounding up
        // can produce one, e.g. "10" for 1e-7); the exponent refers
        // to the leading digit and is unaffected.
        while bestStr.count > 1 && bestStr.hasSuffix("0") {
            bestStr.removeLast()
        }
        let sign = neg ? "-" : ""
        if bestE10 < -4 || bestE10 >= 16 {
            // Scientific: d[.ddd]e±XX with at least two exponent digits.
            let mant = bestStr.count > 1
                ? String(bestStr.first!) + "." + String(bestStr.dropFirst())
                : bestStr
            let esign = bestE10 < 0 ? "-" : "+"
            let eabs = abs(bestE10)
            let e2 = eabs < 10 ? "0\(eabs)" : "\(eabs)"
            return sign + mant + "e" + esign + e2
        }
        // Fixed: decimal point after bestE10+1 digits.
        let point2 = bestE10 + 1
        let out: String
        if point2 <= 0 {
            out = "0." + String(repeating: "0", count: -point2) + bestStr
        } else if point2 >= bestStr.count {
            out = bestStr + String(repeating: "0",
                                   count: point2 - bestStr.count) + ".0"
        } else {
            let i = bestStr.index(bestStr.startIndex, offsetBy: point2)
            out = String(bestStr[..<i]) + "." + String(bestStr[i...])
        }
        return sign + out
    }

    /// newr `str(x)`: the display rendering (P8). `true`/`false`/
    /// `none` are lowercase; floats use Python repr (floatStr);
    /// collections render with elements rendered recursively and
    /// strings bare (`[1, true, a]`); an `error` renders as its
    /// message; a struct/enum value renders via its `description`
    /// (emitted by the compiler for every struct/enum type).
    /// Unwrap a nested Optional chain: a `Dict<T?>.get` (or an
    /// `?.` chain into a nullable field) returns `T??`, whose
    /// value is `.some(nil)` when the inner value is absent -
    /// and that IS none in newr, not a distinct value. The
    /// polymorphic helpers (toStr, eq, hashOf, the json shape
    /// walk) normalize through here so `.some(nil)` compares,
    /// renders, hashes and encodes exactly like nil. A plain
    /// value passes through unchanged.
    static func _unwrapOptional(_ x: Any?) -> Any? {
        guard let v = x else { return nil }
        let mirror = Mirror(reflecting: v)
        if mirror.displayStyle == .optional {
            if mirror.children.isEmpty { return nil }
            return _unwrapOptional(mirror.children.first!.value)
        }
        return v
    }

    static func toStr(_ x: Any?) -> String {
        let x = _unwrapOptional(x)
        if x == nil { return "none" }
        if let b = x as? Bool { return b ? "true" : "false" }
        if let s = x as? String { return s }
        if let v = x as? _BigInt { return v.toString() }
        if let v = x as? Int64 { return String(v) }
        if let v = x as? Int { return String(v) }
        if let d = x as? Double { return floatStr(d) }
        if let e = x as? NewrError { return e.message_ }
        if let r = x as? _ResultBase {
            if r._isOk { return "ok(" + toStr(r._valueAny) + ")" }
            return "err(" + toStr(r._errorAny) + ")"
        }
        if let d = x as? _DictBase {
            var out = "{"
            var first = true
            for (k, v) in d._pairs {
                if !first { out += ", " }
                first = false
                out += toStr(k) + ": " + toStr(v)
            }
            return out + "}"
        }
        if let lst = x as? [Any?] {
            return "[" + lst.map { toStr($0) }.joined(separator: ", ") + "]"
        }
        if let m = Mirror(reflecting: x!).displayStyle, m == .set {
            // A set: Mirror children are the elements in
            // iteration order (a single-element set is the only
            // shape the conformance corpus renders).
            let elems = Mirror(reflecting: x!).children.map { toStr($0.value) }
            return "{" + elems.joined(separator: ", ") + "}"
        }
        if let c = x as? CustomStringConvertible { return c.description }
        return String(describing: x!)
    }

    // ------------------------------------------------------------ Result

    /// Non-generic core of `Result`: the kind flag and the two
    /// payload slots as `Any?`, so `eq` / `hashOf` / `toStr` can
    /// read a `Result<T, E>` of any `T` / `E` (Swift generics are
    /// invariant - `Result<Int64, NewrError>` is not a
    /// `Result<Any?, Any?>`). The absent side holds nil at
    /// runtime (the Kotlin twin's `nullValue()`).
    class _ResultBase {
        let _isOk: Bool
        let _valueAny: Any?
        let _errorAny: Any?
        init(_isOk: Bool, _valueAny: Any?, _errorAny: Any?) {
            self._isOk = _isOk
            self._valueAny = _valueAny
            self._errorAny = _errorAny
        }
    }

    /// newr `Result[T, E]` (SPEC §10): the value form of errors.
    /// The absent side holds nil at runtime (the Kotlin twin's
    /// `nullValue()` - erased there, explicit here): reading
    /// `_value` on an err result, or `_error` on an ok result,
    /// traps, exactly as a wrong-side read would in the Kotlin
    /// twin - emitted code never does it (it reads through
    /// isOk/isErr/unwrap/unwrapOr).
    class Result<T, E>: _ResultBase {
        override init(_isOk: Bool, _valueAny: Any?, _errorAny: Any?) {
            super.init(_isOk: _isOk, _valueAny: _valueAny,
                       _errorAny: _errorAny)
        }

        /// The typed value slot (only meaningful when isOk).
        var _value: T { _valueAny as! T }
        /// The typed error slot (only meaningful when isErr).
        var _error: E { _errorAny as! E }

        func isOk() -> Bool { _isOk }
        func isErr() -> Bool { !_isOk }

        func unwrap() throws -> T {
            if _isOk { return _value }
            let e = _errorAny
            if let err = e as? Error { throw err }
            throw NewrError(toStr(e))
        }

        func unwrapOr(_ dflt: T) -> T {
            _isOk ? _value : dflt
        }
    }

    static func ok<T>(_ value: T) -> Result<T, NewrError> {
        Result(_isOk: true, _valueAny: value, _errorAny: nil)
    }

    static func err<T>(_ error: NewrError) -> Result<T, NewrError> {
        Result(_isOk: false, _valueAny: nil, _errorAny: error)
    }

    /// newr `try <expr>`: Ok-wrap the value, catch a thrown error
    /// into `err(...)`. The caught error is coerced with `asError`
    /// so `.message` / `.code` are always available.
    static func tryResult<T>(_ f: () throws -> T) -> Result<T, NewrError> {
        do {
            return ok(try f())
        } catch {
            return err(asError(error))
        }
    }

    // ------------------------------------------------------------ hash

    /// A hash consistent with `eq`: -0.0 and 0.0 hash alike (eq
    /// says they are equal), and collections hash by their elements
    /// (a List's hash would use Double.hashValue for a -0.0
    /// element, which disagrees with eq). NaN needs no agreement:
    /// eq says NaN != NaN, so unequal values may share a hash.
    static func hashOf(_ x: Any?) -> Int {
        let x = _unwrapOptional(x)
        if x == nil { return 0 }
        if let d = x as? Double {
            return (d == 0 ? 0.0 : d).hashValue // normalizes -0.0 to 0.0
        }
        if let lst = x as? [Any?] {
            var h = 1
            for e in lst { h = 31 &* h &+ hashOf(e) }
            return h
        }
        if let d = x as? _DictBase {
            var h = 0
            for (k, v) in d._pairs { h += hashOf(k) ^ hashOf(v) }
            return h
        }
        if let m = Mirror(reflecting: x!).displayStyle, m == .set {
            var h = 0
            for child in Mirror(reflecting: x!).children {
                h += hashOf(child.value)
            }
            return h
        }
        if let r = x as? _ResultBase {
            return r._isOk ? hashOf(r._valueAny) : hashOf(r._errorAny)
        }
        if let e = x as? NewrError {
            return ObjectIdentifier(e).hashValue
        }
        if let h = x as? AnyHashable { return h.hashValue }
        if let o = x as? AnyObject {
            return ObjectIdentifier(o).hashValue
        }
        return 0
    }

    /// Hash of a struct/enum's fields, consistent with `eq`.
    static func structHash(_ fields: Any?...) -> Int {
        var h = 1
        for f in fields { h = 31 &* h &+ hashOf(f) }
        return h
    }

    // ------------------------------------------------------------ env

    /// `env.get(name)` / `env.get(name, default)`: nil when the
    /// variable is absent and no default is given.
    static func envGet(_ name: String) -> String? {
        ProcessInfo.processInfo.environment[name]
    }

    static func envGet(_ name: String, _ dflt: String) -> String {
        ProcessInfo.processInfo.environment[name] ?? dflt
    }

    /// `env.args`: the command-line arguments, sys.argv 1:1 -
    /// argv[0] is the program (the emitted main file reads
    /// CommandLine.arguments directly; the Kotlin twin patches a
    /// setMainArgs call into main() because its runtime needs it).
    static func envArgs() -> [String] {
        CommandLine.arguments
    }

    // ------------------------------------------------------------ equality (J6)

    /// newr `==`: structural equality (§7.7). Primitives compare
    /// by value; lists compare element-wise, dicts by key
    /// (order-insensitive), sets unordered, structs/enums by
    /// constructor + fields (their generated `==`), Results by
    /// kind + payload. Functions and errors compare by identity.
    /// NaN is never equal to NaN (not even inside a collection).
    static func eq(_ a: Any?, _ b: Any?) -> Bool {
        // Nested optionals are unwrapped first (.some(nil) is
        // none - see _unwrapOptional).
        let a = _unwrapOptional(a)
        let b = _unwrapOptional(b)
        if a == nil && b == nil { return true }
        if a == nil || b == nil { return false }
        // Doubles first: a boxed Double must not reach the
        // identity check below (NSNumber bridging could claim two
        // NaN boxes are the same object).
        if a is Double || b is Double {
            guard let da = a as? Double, let db = b as? Double else {
                return false
            }
            // -0.0 == 0.0 is true, NaN == NaN is false (exactly
            // the JS `===` semantics for numbers).
            return da == db
        }
        // Same reference - but only for genuine class instances
        // (NewrError, Dict, Result, Widget, closures). Value
        // types bridged to objects (NSNumber, NSString, NSArray)
        // can also land here, and for those identity implies
        // equality anyway, so returning true is safe.
        if let ao = a as? AnyObject, let bo = b as? AnyObject,
           ao === bo {
            return true
        }
        if a is Int64 || b is Int64 || a is Int || b is Int {
            guard let ia = _asInt64(a), let ib = _asInt64(b) else {
                return false
            }
            return ia == ib
        }
        if a is Bool || b is Bool {
            guard let ba = a as? Bool, let bb = b as? Bool else {
                return false
            }
            return ba == bb
        }
        if a is String || b is String {
            guard let sa = a as? String, let sb = b as? String else {
                return false
            }
            return sa == sb
        }
        if let la = a as? [Any?], let lb = b as? [Any?] {
            if la.count != lb.count { return false }
            for i in la.indices {
                if !eq(la[i], lb[i]) { return false }
            }
            return true
        }
        if (a as? [Any?]) != nil || (b as? [Any?]) != nil { return false }
        if let da = a as? _DictBase, let db = b as? _DictBase {
            if da._pairs.count != db._pairs.count { return false }
            for (k, v) in da._pairs {
                guard let bv = db._get(k), eq(v, bv) else { return false }
            }
            return true
        }
        if (a as? _DictBase) != nil || (b as? _DictBase) != nil {
            return false
        }
        if Mirror(reflecting: a!).displayStyle == .set
            || Mirror(reflecting: b!).displayStyle == .set {
            guard Mirror(reflecting: a!).displayStyle == .set,
                  Mirror(reflecting: b!).displayStyle == .set else {
                return false
            }
            let ea = Mirror(reflecting: a!).children.map { $0.value }
            let eb = Mirror(reflecting: b!).children.map { $0.value }
            if ea.count != eb.count { return false }
            outer: for x in ea {
                for y in eb {
                    if eq(x, y) { continue outer }
                }
                return false
            }
            return true
        }
        if let ra = a as? _ResultBase, let rb = b as? _ResultBase {
            if ra._isOk != rb._isOk { return false }
            return ra._isOk
                ? eq(ra._valueAny, rb._valueAny)
                : eq(ra._errorAny, rb._errorAny)
        }
        if (a as? _ResultBase) != nil || (b as? _ResultBase) != nil {
            return false
        }
        if a is NewrError || b is NewrError {
            return false // errors compare by identity (handled above)
        }
        // Structs and enums: Hashable, so AnyHashable equality is
        // their generated `==`.
        if let ha = a as? AnyHashable, let hb = b as? AnyHashable {
            return ha == hb
        }
        return false
    }

    /// An Int64 or Int value as Int64, else nil.
    static func _asInt64(_ x: Any?) -> Int64? {
        if let v = x as? Int64 { return v }
        if let v = x as? Int { return Int64(v) }
        return nil
    }

    // ------------------------------------------------------------ ?. / ?? / accessors

    /// newr `?.`: `nil` when `v` is `nil`, else `f(v)`. The test
    /// is `== nil`, never truthiness - `0`, `""` and `[]` are
    /// values, not absences. A whole `?.` chain collapses into one
    /// call with the full postfix path inside `f`, so the base
    /// expression is evaluated exactly once.
    static func optChain<T, R>(_ v: T?, _ f: (T) throws -> R) throws -> R? {
        guard let v = v else { return nil }
        return try f(v)
    }

    /// A nested chain: the inner optChain returns `R?` where `R`
    /// is itself optional, so the outer call receives a
    /// doubly-optional value, which Swift does not flatten to `T?`
    /// on its own. This overload takes `T??` and unwraps both
    /// layers before calling `f` (a chain with three optional
    /// links reaches this overload at every level above the first).
    static func optChain<T, R>(_ v: T??, _ f: (T) throws -> R) throws -> R? {
        guard let inner = v, let val = inner else { return nil }
        return try f(val)
    }

    /// newr `??`: `v` when it is not `nil`, else `defaultFn()`.
    /// The default is a thunk so it is evaluated lazily.
    static func coalesce<T>(_ v: T?, _ dflt: () throws -> T) throws -> T {
        if let v = v { return v }
        return try dflt()
    }

    /// newr `list[i]`: SPEC §9.2 - out-of-range indexing is a
    /// runtime error. Valid indices are `0 <= i < len(lst)`; a
    /// negative index is out of range (never a wrap).
    static func listIndex<T>(_ lst: [T], _ i: Int64) throws -> T {
        if i < 0 || i >= Int64(lst.count) {
            throw codedError("IndexError", "list index out of range")
        }
        return lst[Int(i)]
    }

    /// newr `list.get(i, default)`: P9 - a negative index is
    /// out-of-range (no wrap-around); anything outside
    /// `0 <= i < len(lst)` returns `default`.
    static func listGet<T>(_ lst: [T], _ i: Int64, _ dflt: T) -> T {
        if i >= 0 && i < Int64(lst.count) { return lst[Int(i)] }
        return dflt
    }

    /// newr `x in [..]`: structural equality (a list of structs
    /// contains an equal-but-different instance).
    static func listContains<T>(_ lst: [T], _ x: T) -> Bool {
        for e in lst {
            if eq(e, x) { return true }
        }
        return false
    }

    /// newr `set.remove(x)`: removing a missing element is an
    /// error (Python's `set.remove` raises KeyError; the JVM's
    /// `Set.remove` silently returns false). The set is `inout`:
    /// Swift `Set` is a value type, so a by-value parameter could
    /// not mutate the caller's set (the emitter passes `&s`).
    static func setRemove<T>(_ s: inout Set<T>, _ x: T) throws {
        if !s.contains(x) {
            throw codedError("KeyError", toStr(x))
        }
        s.remove(x)
    }

    /// newr `T?.unwrap()`: the value, or a thrown error on `nil`.
    static func unwrapOpt<T>(_ v: T?) throws -> T {
        if let v = v { return v }
        throw NewrError("unwrap of none")
    }

    /// newr `range(...)`: like Python's range, materialised as a
    /// list of longs. range(stop) / range(start, stop) /
    /// range(start, stop, step); a zero step is a ValueError.
    static func range(_ stop: Int64) throws -> [Int64] {
        try range(0, stop, 1)
    }

    static func range(_ start: Int64, _ stop: Int64) throws -> [Int64] {
        try range(start, stop, 1)
    }

    static func range(_ start: Int64, _ stop: Int64,
                      _ step: Int64) throws -> [Int64] {
        if step == 0 {
            throw codedError("ValueError", "range() arg 3 must not be zero")
        }
        var out: [Int64] = []
        if step > 0 {
            var i = start
            while i < stop {
                out.append(i)
                // i += step cannot overflow past `stop` here: the
                // loop exits as soon as i >= stop, and step > 0, so
                // i stays below stop + step; stop <= Int64.max and
                // the last append is below stop, so the addition
                // that would overflow is never reached... except
                // when stop == Int64.max and step carries i past it:
                // use wrapping add and break on overflow.
                let (next, overflow) = i.addingReportingOverflow(step)
                if overflow { break }
                i = next
            }
        } else {
            var i = start
            while i > stop {
                out.append(i)
                let (next, overflow) = i.addingReportingOverflow(step)
                if overflow { break }
                i = next
            }
        }
        return out
    }

    /// `len(x)` for any lenable value (str: code points, P5).
    static func lenOf(_ x: Any?) throws -> Int64 {
        if let s = x as? String { return Int64(chars(s).count) }
        if let lst = x as? [Any?] { return Int64(lst.count) }
        if let d = x as? _DictBase { return Int64(d._pairs.count) }
        // Mirror the UNWRAPPED value: `x as Any` keeps the
        // Optional wrapper, whose displayStyle is .optional, not
        // .set (the other Mirror uses above unwrap with `x!`).
        if let v = x, Mirror(reflecting: v).displayStyle == .set {
            return Int64(Mirror(reflecting: v).children.count)
        }
        throw NewrError("len() of unsupported value: \(toStr(x))",
                        code: "TypeError")
    }

    /// Non-generic core of `Dict`: insertion-ordered pairs plus a
    /// lookup index, so `eq` / `hashOf` / `toStr` / `lenOf` can
    /// read a `Dict<V>` of any `V` (Swift generics are invariant).
    /// A repeated key keeps its FIRST position (like the Kotlin
    /// twin's LinkedHashMap).
    class _DictBase {
        var _pairs: [(String, Any?)] = []
        var _index: [String: Int] = [:]

        var count: Int { _pairs.count }
        var keys: [String] { _pairs.map { $0.0 } }

        func _get(_ key: String) -> Any?? {
            guard let i = _index[key] else { return nil }
            return _pairs[i].1
        }

        func _contains(_ key: String) -> Bool { _index[key] != nil }

        func _set(_ key: String, _ value: Any?) {
            if let i = _index[key] {
                _pairs[i].1 = value
            } else {
                _index[key] = _pairs.count
                _pairs.append((key, value))
            }
        }
    }

    /// newr `dict[str, T]`: insertion-ordered (SPEC §7.6).
    /// Swift's `Dictionary` is unordered, so a dict is this
    /// ordered dictionary (array of pairs plus a lookup index).
    /// A class, not a struct: newr dicts are mutable through
    /// aliases, and a value type would copy on assignment.
    final class Dict<V>: _DictBase {
        override init() { super.init() }

        /// `d.get(key)`: nil when the key is absent.
        func get(_ key: String) -> V? {
            guard let i = _index[key] else { return nil }
            return _pairs[i].1 as? V
        }

        /// `d.get(key, default)`: the default when absent.
        func get(_ key: String, default dflt: V) -> V {
            get(key) ?? dflt
        }

        /// `d.contains(key)`.
        func contains(_ key: String) -> Bool { _contains(key) }

        /// Set a key (keeps the first-insertion position).
        func set(_ key: String, _ value: V) { _set(key, value) }

        /// Build a typed dict from a decoded `_DictBase` (json
        /// decode of a dict-typed value): each value must be a
        /// `V`; a mismatch throws a clean error instead of
        /// trapping on a bad cast. A nil value only survives
        /// decoding for a nullable value shape, so it is valid
        /// exactly when `V` is Optional, and is stored as nil.
        init(fromBase base: _DictBase) throws {
            super.init()
            for (k, v) in base._pairs {
                if let item = v as? V {
                    _set(k, item)
                } else if v == nil {
                    _set(k, nil)
                } else {
                    throw NewrRt.NewrError(
                        "json: expected dict value of type "
                        + String(describing: V.self) + ", got "
                        + NewrRt._jsonKindName(v))
                }
            }
        }
    }

    /// `{"k": v, ...}` - alternating key/value pairs into an
    /// insertion-ordered Dict. Integer literals arrive as `Int`
    /// (the emitter writes plain `1`, not `1 as Int64`), so a
    /// value is converted to `V` when `V` is Int64 or Double and
    /// the value is a plain Int.
    static func dictOf<V>(_ kvs: Any?...) -> Dict<V> {
        let out = Dict<V>()
        var i = 0
        while i + 1 < kvs.count {
            let key = kvs[i] as! String
            out.set(key, _convertDictValue(kvs[i + 1], as: V.self))
            i += 2
        }
        return out
    }

    /// Convert a dictOf value to the dict's value type `V`.
    /// Literals in a `dictOf` call are untyped (`Int` for ints),
    /// so Int -> Int64 / Int -> Double / Int64 -> Double
    /// conversions are applied; anything else casts directly.
    static func _convertDictValue<V>(_ x: Any?, as: V.Type) -> V {
        if V.self == Int64.self {
            if let v = x as? Int { return Int64(v) as! V }
            if let v = x as? Int64 { return v as! V }
        }
        if V.self == Double.self {
            if let v = x as? Int { return Double(v) as! V }
            if let v = x as? Int64 { return Double(v) as! V }
            if let v = x as? Double { return v as! V }
        }
        if V.self == Int.self {
            if let v = x as? Int64 { return Int(v) as! V }
        }
        return x as! V
    }

    /// newr `d[k]`: the value, or a thrown error on a missing key
    /// (Swift subscripts cannot throw, so the lookup goes through
    /// this helper).
    static func dictIndex<V>(_ d: Dict<V>, _ key: String) throws -> V {
        guard let v = d.get(key) else {
            throw codedError("KeyError", _jsonString(key))
        }
        return v
    }

    // ------------------------------------------------------------ strings

    /// Code-point list of a string (SPEC pin P5: `str.chars()`).
    static func chars(_ s: String) -> [String] {
        s.unicodeScalars.map { String($0) }
    }

    /// newr string ordering: lexicographic by Unicode code point
    /// (SPEC 7.6). Swift's String comparison is by grapheme
    /// clusters, which orders differently for astral characters;
    /// compare code point by code point; a strict prefix is smaller.
    static func strCmp(_ a: String, _ b: String) -> Int {
        let ac = Array(a.unicodeScalars)
        let bc = Array(b.unicodeScalars)
        let n = min(ac.count, bc.count)
        for i in 0..<n {
            if ac[i].value != bc[i].value {
                return ac[i].value < bc[i].value ? -1 : 1
            }
        }
        if ac.count == bc.count { return 0 }
        return ac.count < bc.count ? -1 : 1
    }

    /// `s.split(sep)` with a LITERAL separator and Python's
    /// trailing-empty-strings behaviour. An empty separator
    /// splits into code points with a trailing empty string (the
    /// JVM twin's `split("", -1)` behaviour).
    static func splitStr(_ s: String, _ sep: String) -> [String] {
        if sep.isEmpty {
            var out = chars(s)
            out.append("")
            return out
        }
        // components(separatedBy:) is literal and keeps trailing
        // empties; "" splits to [""] on both sides.
        return s.components(separatedBy: sep)
    }

    /// `s[i]` by code point (P5). Negative indices wrap like
    /// Python; out of range raises IndexError.
    static func strIndex(_ s: String, _ idx: Int64) throws -> String {
        let cps = chars(s)
        let i = idx < 0 ? Int64(cps.count) + idx : idx
        if i < 0 || i >= Int64(cps.count) {
            throw NewrError("string index out of range: \(idx)",
                            code: "IndexError")
        }
        return cps[Int(i)]
    }

    /// `abs(x)` for int64: `abs(Int64.min)` has no int64 answer
    /// (Python: abs(-2**63) = 2**63, out of int64 range), so the
    /// minimum is an overflow error.
    static func absLong(_ x: Int64) throws -> Int64 {
        if x == Int64.min {
            throw NewrOverflowError(
                "integer overflow: 9223372036854775808 is outside int64 range")
        }
        return x < 0 ? -x : x
    }

    // ------------------------------------------------------------ print / input

    /// newr `print`: every argument rendered with `toStr`, joined
    /// with a single space (Python's print).
    static func print(_ args: Any?...) {
        Swift.print(args.map { toStr($0) }.joined(separator: " "))
    }

    /// `log.warn` / `log.error` (P10): the message on stderr, no
    /// timestamp. (`log.info` lowers to a plain Swift `print` in
    /// the emitter.)
    static func printErr(_ msg: Any?) {
        let text = toStr(msg) + "\n"
        if let data = text.data(using: .utf8) {
            FileHandle.standardError.write(data)
        }
    }

    /// newr `input(prompt = "")`: read one line from stdin, like
    /// Python's input(). The prompt (if any) is written with no
    /// newline first. At EOF, returns "" (mirrors the JS runtime).
    static func input(_ prompt: String = "") -> String {
        if !prompt.isEmpty {
            Swift.print(prompt, terminator: "")
            fflush(stdout)
        }
        return readLine(strippingNewline: true) ?? ""
    }

    // ------------------------------------------------------------ random

    /// newr `random.int(lo, hi)`: inclusive on both ends
    /// (Python's randint). Exact for any int64 range: rejection
    /// sampling over the full 64-bit space (Swift's
    /// `UInt64.random(in:)` already covers a 64-bit range).
    static func randomInt(_ lo: Int64, _ hi: Int64) throws -> Int64 {
        if hi < lo {
            throw codedError("ValueError", "empty range for random.int()")
        }
        var rng = SystemRandomNumberGenerator()
        if lo == Int64.min && hi == Int64.max {
            // The full range: every bit pattern is in range.
            return Int64(bitPattern: UInt64.random(in: UInt64.min...UInt64.max,
                                                    using: &rng))
        }
        // span = hi - lo + 1 fits in UInt64 (the full-range case
        // above is the only overflow).
        let span = UInt64(bitPattern: hi &- lo) &+ 1
        if span == 1 { return lo }
        let r = UInt64.random(in: 0..<span, using: &rng)
        return lo &+ Int64(bitPattern: r)
    }

    static func randomChoice<T>(_ xs: [T]) throws -> T {
        if xs.isEmpty {
            throw codedError("IndexError",
                             "Cannot choose from an empty sequence")
        }
        var rng = SystemRandomNumberGenerator()
        return xs[Int.random(in: 0..<xs.count, using: &rng)]
    }

    /// Returns nil (the newr value `none`) so the call stays
    /// usable in expression position, like the JS runtime. The
    /// list is `inout`: Swift `Array` is a value type, so a
    /// by-value parameter could not mutate the caller's list
    /// (the emitter passes `&xs`).
    static func randomShuffle<T>(_ xs: inout [T]) -> Any? {
        var rng = SystemRandomNumberGenerator()
        xs.shuffle(using: &rng)
        return nil
    }

    // ------------------------------------------------------------ time (P4)

    static let _timeFormats: Set<String> = [
        "%Y-%m-%d", "%H:%M", "%Y-%m-%d %H:%M", "%d/%m/%Y", "%H:%M:%S",
    ]

    /// newr `time.format(ts, fmt)`: UTC, never local time (P4) -
    /// the same program prints the same output on every machine.
    /// The format must be one of the spec's fixed set (§12.2).
    static func timeFormat(_ ts: Int64, _ fmt: String) throws -> String {
        if !_timeFormats.contains(fmt) {
            throw NewrError("unsupported time format: " + _jsonString(fmt))
        }
        var cal = Calendar(identifier: .gregorian)
        cal.timeZone = TimeZone(secondsFromGMT: 0)!
        let d = Date(timeIntervalSince1970: TimeInterval(ts))
        let y = cal.component(.year, from: d)
        let mo = cal.component(.month, from: d)
        let day = cal.component(.day, from: d)
        let h = cal.component(.hour, from: d)
        let mi = cal.component(.minute, from: d)
        let s = cal.component(.second, from: d)
        func p2(_ v: Int) -> String { v < 10 ? "0\(v)" : "\(v)" }
        func p4(_ v: Int) -> String {
            // Java's %04d: the sign counts in the width, so -1 is
            // "-001" (magnitude padded to 3, not 4).
            let width = v < 0 ? 3 : 4
            let m = v < 0 ? -v : v
            let digits = "\(m)"
            let padded = digits.count >= width ? digits
                : String(repeating: "0", count: width - digits.count) + digits
            return (v < 0 ? "-" : "") + padded
        }
        switch fmt {
        case "%Y-%m-%d": return "\(p4(y))-\(p2(mo))-\(p2(day))"
        case "%H:%M": return "\(p2(h)):\(p2(mi))"
        case "%Y-%m-%d %H:%M":
            return "\(p4(y))-\(p2(mo))-\(p2(day)) \(p2(h)):\(p2(mi))"
        case "%d/%m/%Y": return "\(p2(day))/\(p2(mo))/\(p4(y))"
        case "%H:%M:%S": return "\(p2(h)):\(p2(mi)):\(p2(s))"
        default: throw NewrError("unsupported time format: " + _jsonString(fmt))
        }
    }

    // ------------------------------------------------------------ file I/O

    /// newr `file.read(path)`: the whole file as UTF-8 text. A
    /// missing file throws a NewrError whose code is the host
    /// error's type name (the Python target reports
    /// "FileNotFoundError" there, the JS target "ENOENT"; the code
    /// for host IO errors is host-specific, BUILD_REPORT §22).
    static func fileRead(_ path: String) throws -> String {
        do {
            return try String(contentsOfFile: path, encoding: .utf8)
        } catch {
            throw asError(error)
        }
    }

    /// newr `file.write(path, content)`: overwrite (create if
    /// needed). Returns nil (the newr value `none`).
    static func fileWrite(_ path: String, _ content: String) throws -> Any? {
        do {
            try content.write(toFile: path, atomically: false,
                              encoding: .utf8)
        } catch {
            throw asError(error)
        }
        return nil
    }

    /// newr `file.append(path, content)`: append (create if
    /// needed). Returns nil (the newr value `none`).
    static func fileAppend(_ path: String, _ content: String) throws -> Any? {
        do {
            if FileManager.default.fileExists(atPath: path) {
                let handle = try FileHandle(forWritingTo: URL(fileURLWithPath: path))
                defer { try? handle.close() }
                try handle.seekToEnd()
                if let data = content.data(using: .utf8) {
                    try handle.write(contentsOf: data)
                }
            } else {
                try content.write(toFile: path, atomically: false,
                                  encoding: .utf8)
            }
        } catch {
            throw asError(error)
        }
        return nil
    }

    /// newr `file.exists(path)`.
    static func fileExists(_ path: String) -> Bool {
        FileManager.default.fileExists(atPath: path)
    }

    // ------------------------------------------------------------ db (SPEC §12.5, M9b)
    //
    // The SQLite helpers over the C API, the Swift twin of the
    // Kotlin ones in NewrRt.kt (M8a). Handles are Int64s,
    // fd-style: ids from 1, a registry maps each id to its
    // sqlite3 handle. `?` binding is mandatory: values are never
    // interpolated into the SQL text. The connection stays in
    // autocommit, so `db.begin` runs an explicit BEGIN IMMEDIATE
    // and a bare `db.exec` commits at once, mirroring the Python
    // target.
    //
    // Compiled only when a SQLite module is importable
    // (`SQLite3` on Apple platforms, `CSQLite` on Linux): on
    // Windows Swift neither exists, so this whole section is
    // compiled out and a program that uses `db.*` fails at
    // compile time on the missing member there (the conformance
    // runner skips `mod_db` on Windows).
#if canImport(SQLite3) || canImport(CSQLite)
    private static var _dbConnections: [Int64: OpaquePointer] = [:]
    private static var _dbNextId: Int64 = 1

    /// `SQLITE_TRANSIENT` as a value: the macro is a
    /// function-pointer cast, which Swift does not import, so
    /// the bit pattern is spelled out (the standard workaround).
    private static let _sqliteTransient =
        unsafeBitCast(-1, to: sqlite3_destructor_type.self)

    /// The sqlite3 error text for a handle, or a fallback when
    /// there is none.
    private static func _dbError(_ db: OpaquePointer?) -> String {
        if let p = sqlite3_errmsg(db) {
            return String(cString: p)
        }
        return "unknown SQLite error"
    }

    /// newr `db.open(path)`: open (create if needed) and return
    /// a handle.
    static func dbOpen(_ path: String) throws -> Int64 {
        var db: OpaquePointer?
        let rc = sqlite3_open(path, &db)
        guard rc == SQLITE_OK, let handle = db else {
            let message = _dbError(db)
            if let h = db { sqlite3_close(h) }
            throw NewrError("db: " + message)
        }
        for pragma in ["PRAGMA foreign_keys = ON",
                       "PRAGMA busy_timeout = 5000"] {
            if sqlite3_exec(handle, pragma, nil, nil, nil) != SQLITE_OK {
                let message = _dbError(handle)
                sqlite3_close(handle)
                throw NewrError("db: " + message)
            }
        }
        let id = _dbNextId
        _dbNextId += 1
        _dbConnections[id] = handle
        return id
    }

    private static func _dbConn(_ handle: Int64) throws -> OpaquePointer {
        guard let db = _dbConnections[handle] else {
            throw NewrError("db: unknown or closed handle \(handle)")
        }
        return db
    }

    private static func _dbBind(_ stmt: OpaquePointer?,
                                _ index: Int32, _ value: Any?) throws {
        // Bind by newr value type: Int64/Int as INTEGER, Double
        // as REAL, String as TEXT, Bool as 0/1 (SQLite has no
        // boolean column type). Integer literals arrive as Int
        // in the emitted `[Any?]` array, Int64 variables as
        // Int64; both bind the same way. A value of any other
        // type is a caller bug (the checker only allows
        // int/float/str/bool binds, and never a nullable one,
        // so null is unreachable here).
        switch value {
        case nil:
            throw NewrError("db: cannot bind a null value")
        case let v as Int64:
            guard sqlite3_bind_int64(stmt, index, v) == SQLITE_OK else {
                throw NewrError("db: cannot bind an int value")
            }
        case let v as Int:
            guard sqlite3_bind_int64(stmt, index, Int64(v)) == SQLITE_OK
            else {
                throw NewrError("db: cannot bind an int value")
            }
        case let v as Double:
            guard sqlite3_bind_double(stmt, index, v) == SQLITE_OK else {
                throw NewrError("db: cannot bind a float value")
            }
        case let v as String:
            let rc = v.withCString { p in
                sqlite3_bind_text(stmt, index, p, -1, _sqliteTransient)
            }
            guard rc == SQLITE_OK else {
                throw NewrError("db: cannot bind a str value")
            }
        case let v as Bool:
            guard sqlite3_bind_int(stmt, index, v ? 1 : 0) == SQLITE_OK
            else {
                throw NewrError("db: cannot bind a bool value")
            }
        default:
            throw NewrError("db: cannot bind a "
                            + _jsonKindName(value) + " value")
        }
    }

    private static func _dbValue(_ value: Any?,
                                _ typeStr: String) throws -> Any? {
        // Convert one raw SQLite value to the newr value for a
        // `db.query` field type (`int`, `float`, `str`, `bool`,
        // each optionally `?`). Mirrors the Kotlin `_dbValue`
        // (newr_rt.kt): NULL lands only in a nullable field, and
        // a value that cannot convert throws instead of silently
        // producing a wrong value.
        let nullable = typeStr.hasSuffix("?")
        let base = nullable
            ? String(typeStr.dropLast()) : typeStr
        if value == nil {
            if nullable { return nil }
            throw NewrError("db: NULL in non-nullable " + base + " field")
        }
        switch base {
        case "int":
            if value is Bool {
                throw NewrError("db: cannot convert bool to int")
            }
            if let v = value as? Int64 { return checkInt(v) }
            if let v = value as? Int { return checkInt(Int64(v)) }
            if let v = value as? Double {
                // 2**63 is representable as a Double but not as
                // an Int64 (Int64(Double) traps there, while the
                // Kotlin twin's toLong saturates), so the upper
                // bound is exclusive.
                if v != v.rounded(.towardZero)
                    || v < Double(Int64.min)
                    || v >= 9223372036854775808.0 {
                    throw NewrError("db: cannot convert "
                                    + toStr(value) + " to int")
                }
                return checkInt(Int64(v))
            }
            if let v = value as? String,
               let n = Int64(v.trimmingCharacters(
                   in: .whitespaces)) {
                return checkInt(n)
            }
            throw NewrError("db: cannot convert "
                            + toStr(value) + " to int")
        case "float":
            if value is Bool {
                throw NewrError("db: cannot convert bool to float")
            }
            if let v = value as? Double { return v }
            if let v = value as? Int64 { return Double(v) }
            if let v = value as? Int { return Double(v) }
            if let v = value as? String,
               let d = Double(v.trimmingCharacters(
                   in: .whitespaces)) {
                return d
            }
            throw NewrError("db: cannot convert "
                            + toStr(value) + " to float")
        case "str":
            if let v = value as? Bool {
                return v ? "true" : "false"
            }
            if let v = value as? String { return v }
            return toStr(value)
        case "bool":
            if let v = value as? Bool { return v }
            if let v = value as? Int64 {
                if v == 0 { return false }
                if v == 1 { return true }
                throw NewrError("db: cannot convert "
                                + toStr(value) + " to bool")
            }
            if let v = value as? Int {
                if v == 0 { return false }
                if v == 1 { return true }
                throw NewrError("db: cannot convert "
                                + toStr(value) + " to bool")
            }
            if let v = value as? String {
                if v == "0" { return false }
                if v == "1" { return true }
                throw NewrError("db: cannot convert "
                                + toStr(value) + " to bool")
            }
            throw NewrError("db: cannot convert "
                            + toStr(value) + " to bool")
        default:
            throw NewrError("db: unknown field type " + typeStr)
        }
    }

    /// Prepare one statement, or throw with the sqlite3 error.
    private static func _dbPrepare(_ db: OpaquePointer?,
                                   _ sql: String) throws -> OpaquePointer? {
        var stmt: OpaquePointer?
        let rc = sqlite3_prepare_v2(db, sql, -1, &stmt, nil)
        guard rc == SQLITE_OK else {
            throw NewrError("db: " + _dbError(db))
        }
        return stmt
    }

    /// newr `db.exec(handle, sql, args...)`: run one statement,
    /// return the rows affected (0 for DDL). The result is often
    /// ignored (a CREATE TABLE, an UPDATE inside a transaction),
    /// so it is discardable - the emitter writes a bare call.
    @discardableResult
    static func dbExec(_ handle: Int64, _ sql: String,
                       _ args: [Any?]) throws -> Int64 {
        let db = try _dbConn(handle)
        let stmt = try _dbPrepare(db, sql)
        defer { sqlite3_finalize(stmt) }
        for (i, value) in args.enumerated() {
            try _dbBind(stmt, Int32(i + 1), value)
        }
        let rc = sqlite3_step(stmt)
        if rc == SQLITE_ROW {
            // A SELECT via exec: it returns rows, so it is a
            // query, not an exec (the JDBC twin throws here too).
            throw NewrError(
                "db: exec returned rows (use db.query for SELECT)")
        }
        guard rc == SQLITE_DONE else {
            throw NewrError("db: " + _dbError(db))
        }
        return Int64(sqlite3_changes(db))
    }

    /// newr `db.query(handle, sql, args...)`: run a SELECT and
    /// return one list per row, converted values in field order.
    /// A missing column throws; extra columns are ignored.
    static func dbQuery(_ handle: Int64, _ sql: String,
                        _ args: [Any?], _ fieldNames: [String],
                        _ fieldTypes: [String]) throws -> [[Any?]] {
        let db = try _dbConn(handle)
        let stmt = try _dbPrepare(db, sql)
        defer { sqlite3_finalize(stmt) }
        for (i, value) in args.enumerated() {
            try _dbBind(stmt, Int32(i + 1), value)
        }
        var colIndex: [String: Int32] = [:]
        for i in 0..<sqlite3_column_count(stmt) {
            guard let name = sqlite3_column_name(stmt, i) else {
                continue
            }
            let key = String(cString: name)
            if colIndex[key] == nil { colIndex[key] = i }
        }
        for name in fieldNames {
            guard colIndex[name] != nil else {
                throw NewrError("db: column '" + name
                                + "' missing from query result")
            }
        }
        var rows: [[Any?]] = []
        while true {
            let rc = sqlite3_step(stmt)
            if rc == SQLITE_DONE { break }
            guard rc == SQLITE_ROW else {
                throw NewrError("db: " + _dbError(db))
            }
            var row: [Any?] = []
            for (i, name) in fieldNames.enumerated() {
                let ci = colIndex[name]!
                let raw: Any?
                switch sqlite3_column_type(stmt, ci) {
                case SQLITE_INTEGER:
                    raw = sqlite3_column_int64(stmt, ci)
                case SQLITE_FLOAT:
                    raw = sqlite3_column_double(stmt, ci)
                case SQLITE_TEXT:
                    guard let p = sqlite3_column_text(stmt, ci) else {
                        raw = nil
                        break
                    }
                    let n = Int(sqlite3_column_bytes(stmt, ci))
                    raw = String(decoding: UnsafeBufferPointer(
                        start: p, count: n), as: UTF8.self)
                case SQLITE_NULL:
                    raw = nil
                default:
                    throw NewrError("db: cannot convert blob to "
                                    + fieldTypes[i])
                }
                row.append(try _dbValue(raw, fieldTypes[i]))
            }
            rows.append(row)
        }
        return rows
    }

    /// newr `db.begin(handle)`: BEGIN IMMEDIATE.
    static func dbBegin(_ handle: Int64) throws {
        let db = try _dbConn(handle)
        guard sqlite3_exec(db, "BEGIN IMMEDIATE",
                           nil, nil, nil) == SQLITE_OK else {
            throw NewrError("db: " + _dbError(db))
        }
    }

    /// newr `db.commit(handle)`: COMMIT.
    static func dbCommit(_ handle: Int64) throws {
        let db = try _dbConn(handle)
        guard sqlite3_exec(db, "COMMIT",
                           nil, nil, nil) == SQLITE_OK else {
            throw NewrError("db: " + _dbError(db))
        }
    }

    /// newr `db.rollback(handle)`: ROLLBACK.
    static func dbRollback(_ handle: Int64) throws {
        let db = try _dbConn(handle)
        guard sqlite3_exec(db, "ROLLBACK",
                           nil, nil, nil) == SQLITE_OK else {
            throw NewrError("db: " + _dbError(db))
        }
    }

    /// newr `db.last_id(handle)`: the last INSERT rowid.
    static func dbLastId(_ handle: Int64) throws -> Int64 {
        let db = try _dbConn(handle)
        return sqlite3_last_insert_rowid(db)
    }

    /// newr `db.close(handle)`: close and drop the handle. A
    /// second close (or any use after close) raises NewrError.
    static func dbClose(_ handle: Int64) throws {
        guard let db = _dbConnections.removeValue(forKey: handle) else {
            throw NewrError("db: unknown or closed handle \(handle)")
        }
        guard sqlite3_close(db) == SQLITE_OK else {
            throw NewrError("db: " + _dbError(db))
        }
    }
#endif

    // ------------------------------------------------------------ json (SPEC §12.7)
    //
    // A hand-rolled parser (mirrors the Kotlin twin's _jsonParse
    // family: same errors, same duplicate-key rule - last value
    // wins, first position kept) and a compact writer. Parsed
    // JSON objects are `_DictBase` values (insertion-ordered);
    // typed `Dict<V>` values are built from them by the shape
    // walk below, or by the emitted builder closure for a
    // top-level dict decode (see jsonDecodeDict).

    final class _JsonState {
        let scalars: [UnicodeScalar]
        var pos: Int = 0
        init(_ text: String) { scalars = Array(text.unicodeScalars) }
    }

    static func _jsonSkipWs(_ st: _JsonState) {
        while st.pos < st.scalars.count {
            let c = st.scalars[st.pos]
            if c == " " || c == "\t" || c == "\n" || c == "\r" {
                st.pos += 1
            } else {
                break
            }
        }
    }

    static func _jsonParseHex4(_ st: _JsonState) throws -> Int {
        if st.pos + 4 > st.scalars.count {
            throw NewrError("json: invalid JSON: bad unicode escape")
        }
        var v = 0
        for _ in 0..<4 {
            let c = st.scalars[st.pos]
            st.pos += 1
            guard let d = Int(String(c), radix: 16) else {
                throw NewrError("json: invalid JSON: bad unicode escape")
            }
            v = v * 16 + d
        }
        return v
    }

    static func _jsonParseString(_ st: _JsonState) throws -> String {
        // st.scalars[st.pos] is the opening quote.
        st.pos += 1
        var out = ""
        while true {
            if st.pos >= st.scalars.count {
                throw NewrError("json: invalid JSON: unterminated string")
            }
            let c = st.scalars[st.pos]
            st.pos += 1
            switch c {
            case "\"": return out
            case "\\":
                if st.pos >= st.scalars.count {
                    throw NewrError("json: invalid JSON: unterminated escape")
                }
                let e = st.scalars[st.pos]
                st.pos += 1
                switch e {
                case "\"": out += "\""
                case "\\": out += "\\"
                case "/": out += "/"
                case "b": out += "\u{08}"
                case "f": out += "\u{0C}"
                case "n": out += "\n"
                case "r": out += "\r"
                case "t": out += "\t"
                case "u":
                    let cp = try _jsonParseHex4(st)
                    if (0xD800...0xDBFF).contains(cp) {
                        // A high surrogate followed by a low
                        // surrogate combines into one code point.
                        // A lone surrogate has no Swift scalar:
                        // it becomes U+FFFD (the JVM twin keeps
                        // the surrogate char; Swift strings cannot
                        // hold one).
                        if st.pos + 1 < st.scalars.count
                            && st.scalars[st.pos] == "\\"
                            && st.scalars[st.pos + 1] == "u" {
                            let save = st.pos
                            st.pos += 2
                            let lo = try _jsonParseHex4(st)
                            if (0xDC00...0xDFFF).contains(lo) {
                                let combined = 0x10000
                                    + ((cp - 0xD800) << 10) + (lo - 0xDC00)
                                out += String(UnicodeScalar(combined)!)
                            } else {
                                st.pos = save
                                out += "\u{FFFD}"
                            }
                        } else {
                            out += "\u{FFFD}"
                        }
                    } else if let scalar = UnicodeScalar(cp) {
                        out += String(scalar)
                    } else {
                        out += "\u{FFFD}"
                    }
                default:
                    throw NewrError(
                        "json: invalid JSON: bad escape \\" + String(e))
                }
            default:
                if c.value < 0x20 {
                    throw NewrError(
                        "json: invalid JSON: control character in string")
                }
                out += String(c)
            }
        }
    }

    static func _jsonParseNumber(_ st: _JsonState) throws -> Any? {
        let start = st.pos
        if st.pos < st.scalars.count && st.scalars[st.pos] == "-" {
            st.pos += 1
        }
        if st.pos >= st.scalars.count {
            throw NewrError("json: invalid JSON: bad number")
        }
        if st.scalars[st.pos] == "0" {
            st.pos += 1
        } else if ("1"..."9").contains(st.scalars[st.pos]) {
            while st.pos < st.scalars.count
                && ("0"..."9").contains(st.scalars[st.pos]) {
                st.pos += 1
            }
        } else {
            throw NewrError("json: invalid JSON: bad number")
        }
        var isFloat = false
        if st.pos < st.scalars.count && st.scalars[st.pos] == "." {
            isFloat = true
            st.pos += 1
            if st.pos >= st.scalars.count
                || !("0"..."9").contains(st.scalars[st.pos]) {
                throw NewrError("json: invalid JSON: bad number")
            }
            while st.pos < st.scalars.count
                && ("0"..."9").contains(st.scalars[st.pos]) {
                st.pos += 1
            }
        }
        if st.pos < st.scalars.count
            && (st.scalars[st.pos] == "e" || st.scalars[st.pos] == "E") {
            isFloat = true
            st.pos += 1
            if st.pos < st.scalars.count
                && (st.scalars[st.pos] == "+" || st.scalars[st.pos] == "-") {
                st.pos += 1
            }
            if st.pos >= st.scalars.count
                || !("0"..."9").contains(st.scalars[st.pos]) {
                throw NewrError("json: invalid JSON: bad number")
            }
            while st.pos < st.scalars.count
                && ("0"..."9").contains(st.scalars[st.pos]) {
                st.pos += 1
            }
        }
        let raw = String(st.scalars[start..<st.pos].map { Character($0) })
        if !isFloat {
            // In-range integers are Int64; out-of-range ones are
            // kept as _BigInt so a later shape can still report
            // the overflow (or convert to float).
            if let v = Int64(raw) { return v }
            return _BigInt(decimalString: raw)
        }
        guard let d = Double(raw) else {
            throw NewrError("json: invalid JSON: bad number")
        }
        return d
    }

    static func _jsonParseLiteral(_ st: _JsonState, _ word: String,
                                  _ value: Any?) throws -> Any? {
        let w = Array(word.unicodeScalars)
        if st.pos + w.count > st.scalars.count
            || Array(st.scalars[st.pos..<(st.pos + w.count)]) != w {
            throw NewrError("json: invalid JSON: bad literal")
        }
        st.pos += w.count
        return value
    }

    static func _jsonParseObject(_ st: _JsonState) throws -> _DictBase {
        st.pos += 1 // '{'
        let out = _DictBase()
        _jsonSkipWs(st)
        if st.pos < st.scalars.count && st.scalars[st.pos] == "}" {
            st.pos += 1
            return out
        }
        while true {
            _jsonSkipWs(st)
            if st.pos >= st.scalars.count || st.scalars[st.pos] != "\"" {
                throw NewrError(
                    "json: invalid JSON: object key must be a string")
            }
            let key = try _jsonParseString(st)
            _jsonSkipWs(st)
            if st.pos >= st.scalars.count || st.scalars[st.pos] != ":" {
                throw NewrError("json: invalid JSON: expected ':' in object")
            }
            st.pos += 1
            _jsonSkipWs(st)
            out._set(key, try _jsonParseValue(st))
            _jsonSkipWs(st)
            if st.pos >= st.scalars.count {
                throw NewrError("json: invalid JSON: unterminated object")
            }
            let c = st.scalars[st.pos]
            st.pos += 1
            if c == "}" { return out }
            if c != "," {
                throw NewrError("json: invalid JSON: expected ',' in object")
            }
        }
    }

    static func _jsonParseArray(_ st: _JsonState) throws -> [Any?] {
        st.pos += 1 // '['
        var out: [Any?] = []
        _jsonSkipWs(st)
        if st.pos < st.scalars.count && st.scalars[st.pos] == "]" {
            st.pos += 1
            return out
        }
        while true {
            _jsonSkipWs(st)
            out.append(try _jsonParseValue(st))
            _jsonSkipWs(st)
            if st.pos >= st.scalars.count {
                throw NewrError("json: invalid JSON: unterminated array")
            }
            let c = st.scalars[st.pos]
            st.pos += 1
            if c == "]" { return out }
            if c != "," {
                throw NewrError("json: invalid JSON: expected ',' in array")
            }
        }
    }

    static func _jsonParseValue(_ st: _JsonState) throws -> Any? {
        if st.pos >= st.scalars.count {
            throw NewrError("json: invalid JSON: unexpected end of input")
        }
        let c = st.scalars[st.pos]
        switch c {
        case "{": return try _jsonParseObject(st)
        case "[": return try _jsonParseArray(st)
        case "\"": return try _jsonParseString(st)
        case "t": return try _jsonParseLiteral(st, "true", true)
        case "f": return try _jsonParseLiteral(st, "false", false)
        case "n": return try _jsonParseLiteral(st, "null", nil)
        case "-", "0", "1", "2", "3", "4", "5", "6", "7", "8", "9":
            return try _jsonParseNumber(st)
        default:
            throw NewrError(
                "json: invalid JSON: unexpected character "
                + _jsonString(String(c)))
        }
    }

    static func _jsonParse(_ text: String) throws -> Any? {
        let st = _JsonState(text)
        _jsonSkipWs(st)
        let v = try _jsonParseValue(st)
        _jsonSkipWs(st)
        if st.pos != st.scalars.count {
            throw NewrError("json: trailing data after JSON value")
        }
        return v
    }

    static func _jsonWriteString(_ out: inout String, _ s: String) {
        out += "\""
        for scalar in s.unicodeScalars {
            switch scalar {
            case "\"": out += "\\\""
            case "\\": out += "\\\\"
            case "\n": out += "\\n"
            case "\r": out += "\\r"
            case "\t": out += "\\t"
            case "\u{08}": out += "\\b"
            case "\u{0C}": out += "\\f"
            default:
                if scalar.value < 0x20 {
                    out += String(format: "\\u%04x", scalar.value)
                } else {
                    out += String(scalar)
                }
            }
        }
        out += "\""
    }

    static func _jsonWrite(_ out: inout String, _ v: Any?) throws {
        switch v {
        case nil: out += "null"
        case let b as Bool: out += b ? "true" : "false"
        case let n as Int64: out += String(n)
        case let n as Int: out += String(n)
        case let n as _BigInt: out += n.toString()
        case let d as Double:
            if !d.isFinite {
                throw NewrError("json: cannot encode a non-finite float")
            }
            out += floatStr(d)
        case let s as String: _jsonWriteString(&out, s)
        case let lst as [Any?]:
            out += "["
            for (i, e) in lst.enumerated() {
                if i > 0 { out += "," }
                try _jsonWrite(&out, e)
            }
            out += "]"
        case let d as _DictBase:
            out += "{"
            var first = true
            for (k, item) in d._pairs {
                if !first { out += "," }
                first = false
                _jsonWriteString(&out, k)
                out += ":"
                try _jsonWrite(&out, item)
            }
            out += "}"
        default:
            throw NewrError("json: cannot encode " + _typeName(v))
        }
    }

    /// One struct field, by its newr name. A field whose name is a
    /// Swift keyword is emitted with a trailing underscore, so fall
    /// back to that spelling when the plain name is missing (the
    /// Kotlin twin reads a field/getter the same way). Mirror
    /// reads the stored properties of the emitted struct value.
    static func _structField(_ value: Any?, _ name: String) throws -> Any? {
        guard let v = value else {
            throw NewrError("json: expected a struct, got none")
        }
        let mirror = Mirror(reflecting: v)
        for label in [name, name + "_"] {
            if let child = mirror.children.first(where: { $0.label == label }) {
                return child.value
            }
        }
        throw NewrError("json: struct has no field " + _jsonString(name))
    }

    static func _jsonKindName(_ value: Any?) -> String {
        if value == nil { return "null" }
        if value is Bool { return "bool" }
        if value is Int64 || value is Int || value is _BigInt { return "int" }
        if value is Double { return "float" }
        if value is String { return "str" }
        if value is [Any?] { return "list" }
        if value is _DictBase { return "object" }
        return _typeName(value)
    }

    static func _jsonEncodeValue(_ value: Any?, _ shape: Any?) throws -> Any? {
        let value = _unwrapOptional(value)
        if let s = shape as? String {
            switch s {
            case "int":
                if value is Bool {
                    throw NewrError("json: expected int, got bool")
                }
                if let v = value as? Int64 { return checkInt(v) }
                if let v = value as? Int { return Int64(v) }
                if let v = value as? _BigInt { return try checkInt(v) }
                throw NewrError("json: expected int, got "
                                + _jsonKindName(value))
            case "float":
                if value is Bool {
                    throw NewrError("json: expected float, got bool")
                }
                if let v = value as? Double { return v }
                if let v = value as? Int64 { return Double(v) }
                if let v = value as? Int { return Double(v) }
                if let v = value as? _BigInt { return try toFloat(v) }
                throw NewrError("json: expected float, got "
                                + _jsonKindName(value))
            case "str":
                guard let v = value as? String else {
                    throw NewrError("json: expected str, got "
                                    + _jsonKindName(value))
                }
                return v
            case "bool":
                guard let v = value as? Bool else {
                    throw NewrError("json: expected bool, got "
                                    + _jsonKindName(value))
                }
                return v
            case "none":
                if value != nil { throw NewrError("json: expected null") }
                return nil
            default:
                throw NewrError("json: unknown shape " + toStr(shape))
            }
        }
        guard let arr = shape as? [Any?],
              let kind = arr.first as? String else {
            throw NewrError("json: unknown shape " + toStr(shape))
        }
        switch kind {
        case "?":
            if value == nil { return nil }
            return try _jsonEncodeValue(value, arr[1])
        case "list":
            guard let lst = value as? [Any?] else {
                throw NewrError("json: expected list, got "
                                + _jsonKindName(value))
            }
            return try lst.map { try _jsonEncodeValue($0, arr[1]) }
        case "dict":
            guard let d = value as? _DictBase else {
                throw NewrError("json: expected dict, got "
                                + _jsonKindName(value))
            }
            let out = _DictBase()
            for (k, item) in d._pairs {
                out._set(k, try _jsonEncodeValue(item, arr[1]))
            }
            return out
        case "struct":
            guard let fields = arr[2] as? [Any?] else {
                throw NewrError("json: unknown shape " + toStr(shape))
            }
            let out = _DictBase()
            for f in fields {
                guard let fe = f as? [Any?],
                      let fname = fe.first as? String else {
                    throw NewrError("json: unknown shape " + toStr(shape))
                }
                out._set(fname, try _jsonEncodeValue(
                    _structField(value, fname), fe[1]))
            }
            return out
        default:
            throw NewrError("json: unknown shape " + toStr(shape))
        }
    }

    static func _jsonDecodeValue(_ value: Any?, _ shape: Any?) throws -> Any? {
        let value = _unwrapOptional(value)
        if let s = shape as? String {
            switch s {
            case "int":
                if let v = value as? Int64 { return checkInt(v) }
                if let v = value as? _BigInt { return try checkInt(v) }
                throw NewrError("json: expected int, got "
                                + _jsonKindName(value))
            case "float":
                if value is Bool {
                    throw NewrError("json: expected float, got bool")
                }
                if let v = value as? Int64 { return Double(v) }
                if let v = value as? Int { return Double(v) }
                if let v = value as? Double { return v }
                if let v = value as? _BigInt {
                    let d = v.toDouble()
                    if !d.isFinite {
                        throw NewrError(
                            "json: integer too large for float")
                    }
                    return d
                }
                throw NewrError("json: expected float, got "
                                + _jsonKindName(value))
            case "str":
                guard let v = value as? String else {
                    throw NewrError("json: expected str, got "
                                    + _jsonKindName(value))
                }
                return v
            case "bool":
                guard let v = value as? Bool else {
                    throw NewrError("json: expected bool, got "
                                    + _jsonKindName(value))
                }
                return v
            case "none":
                if value != nil { throw NewrError("json: expected null") }
                return nil
            default:
                throw NewrError("json: unknown shape " + toStr(shape))
            }
        }
        guard let arr = shape as? [Any?],
              let kind = arr.first as? String else {
            throw NewrError("json: unknown shape " + toStr(shape))
        }
        switch kind {
        case "?":
            if value == nil { return nil }
            return try _jsonDecodeValue(value, arr[1])
        case "list":
            guard let lst = value as? [Any?] else {
                throw NewrError("json: expected list, got "
                                + _jsonKindName(value))
            }
            var out: [Any?] = []
            for e in lst {
                out.append(try _typedDictValue(
                    _jsonDecodeValue(e, arr[1]), arr[1]))
            }
            return out
        case "dict":
            guard let obj = value as? _DictBase else {
                throw NewrError("json: expected dict, got "
                                + _jsonKindName(value))
            }
            let out = _DictBase()
            for (k, item) in obj._pairs {
                out._set(k, try _typedDictValue(
                    _jsonDecodeValue(item, arr[1]), arr[1]))
            }
            return out
        case "struct":
            guard let obj = value as? _DictBase else {
                throw NewrError("json: expected object, got "
                                + _jsonKindName(value))
            }
            guard let factory = arr[1] as? ([Any?]) -> Any?,
                  let fields = arr[2] as? [Any?] else {
                throw NewrError("json: unknown shape " + toStr(shape))
            }
            var args: [Any?] = []
            for f in fields {
                guard let fe = f as? [Any?],
                      let fname = fe.first as? String else {
                    throw NewrError("json: unknown shape " + toStr(shape))
                }
                guard let raw = obj._get(fname) else {
                    throw NewrError(
                        "json: missing field " + _jsonString(fname))
                }
                args.append(try _typedDictValue(
                    _jsonDecodeValue(raw, fe[1]), fe[1]))
            }
            return factory(args)
        default:
            throw NewrError("json: unknown shape " + toStr(shape))
        }
    }

    /// After decoding a value whose shape is a dict shape, type
    /// the resulting `_DictBase` into a typed `Dict<V>` when the
    /// value shape allows it (scalar / list-of-scalar / nullable
    /// value shapes). Struct-valued and dict-valued dicts cannot
    /// be typed here - their `V` is only known to the emitted
    /// code, which converts them through its builder closure
    /// (jsonDecodeDict) - so they stay a `_DictBase` and the
    /// caller's conversion reports the gap cleanly instead of
    /// trapping on a bad cast.
    static func _typedDictValue(_ value: Any?, _ shape: Any?) throws -> Any? {
        var inner = shape
        while let arr = inner as? [Any?],
              arr.first as? String == "?" {
            inner = arr[1]
        }
        guard let arr = inner as? [Any?],
              arr.first as? String == "dict",
              let base = value as? _DictBase else {
            return value
        }
        return try _typedDict(from: base, valueShape: arr[1])
    }

    /// Build a typed `Dict<V>` from a decoded `_DictBase` for a
    /// value shape the runtime can name: scalars, nullables of
    /// scalars, and lists of scalars. Struct-valued and
    /// dict-valued dicts throw a clean error (their `V` is only
    /// known to the emitted code - see jsonDecodeDict).
    static func _typedDict(from base: _DictBase,
                           valueShape: Any?) throws -> Any? {
        if let s = valueShape as? String {
            switch s {
            case "int":
                let d = Dict<Int64>()
                for (k, v) in base._pairs { d.set(k, v as! Int64) }
                return d
            case "float":
                let d = Dict<Double>()
                for (k, v) in base._pairs { d.set(k, v as! Double) }
                return d
            case "str":
                let d = Dict<String>()
                for (k, v) in base._pairs { d.set(k, v as! String) }
                return d
            case "bool":
                let d = Dict<Bool>()
                for (k, v) in base._pairs { d.set(k, v as! Bool) }
                return d
            case "none":
                let d = Dict<Any?>()
                for (k, _) in base._pairs { d.set(k, nil) }
                return d
            default:
                throw NewrError("json: unknown shape " + toStr(valueShape))
            }
        }
        guard let arr = valueShape as? [Any?],
              let kind = arr.first as? String else {
            throw NewrError("json: unknown shape " + toStr(valueShape))
        }
        switch kind {
        case "?":
            // Dict<T?> for a scalar T: the decoded values are T
            // or nil already.
            if arr[1] as? String == "int" {
                let d = Dict<Int64?>()
                for (k, v) in base._pairs { d.set(k, v as! Int64?) }
                return d
            }
            if arr[1] as? String == "float" {
                let d = Dict<Double?>()
                for (k, v) in base._pairs { d.set(k, v as! Double?) }
                return d
            }
            if arr[1] as? String == "str" {
                let d = Dict<String?>()
                for (k, v) in base._pairs { d.set(k, v as! String?) }
                return d
            }
            if arr[1] as? String == "bool" {
                let d = Dict<Bool?>()
                for (k, v) in base._pairs { d.set(k, v as! Bool?) }
                return d
            }
            throw NewrError(
                "json: dict of this nullable type is not supported "
                + "on Swift yet (M9b)")
        case "list":
            if arr[1] as? String == "int" {
                let d = Dict<[Int64]>()
                for (k, v) in base._pairs { d.set(k, v as! [Int64]) }
                return d
            }
            if arr[1] as? String == "float" {
                let d = Dict<[Double]>()
                for (k, v) in base._pairs { d.set(k, v as! [Double]) }
                return d
            }
            if arr[1] as? String == "str" {
                let d = Dict<[String]>()
                for (k, v) in base._pairs { d.set(k, v as! [String]) }
                return d
            }
            if arr[1] as? String == "bool" {
                let d = Dict<[Bool]>()
                for (k, v) in base._pairs { d.set(k, v as! [Bool]) }
                return d
            }
            throw NewrError(
                "json: dict of this list type is not supported "
                + "on Swift yet (M9b)")
        default:
            throw NewrError(
                "json: dict of structs or dicts is not supported "
                + "on Swift yet (M9b)")
        }
    }

    /// newr `json.encode(value)`: JSON text, compact, in struct
    /// declaration order. Floats use the shortest round-trip
    /// decimal, with ".0" for integral floats (floatStr, the Python
    /// repr rule); ints are exact decimal, including int64.
    /// Non-ASCII text is written as UTF-8, not \u escapes.
    static func jsonEncode(_ value: Any?, _ shape: Any?) throws -> String {
        var out = ""
        try _jsonWrite(&out, _jsonEncodeValue(value, shape))
        return out
    }

    /// newr `json.decode(text)`: the typed value for `text` under
    /// `shape`. An empty string throws, trailing data after the
    /// JSON value throws, duplicate keys keep the last value, a
    /// JSON fraction into an int field throws, an integer into a
    /// float field is fine, null only into a nullable shape, and an
    /// integer outside int64 throws when consumed.
    ///
    /// Dict-typed decodes go through `jsonDecodeDict` instead
    /// (the emitter calls it when the expected type is a dict):
    /// a plain `jsonDecode` of a dict shape returns the decoded
    /// `_DictBase`, which the builder converts to the typed dict.
    static func jsonDecode(_ text: String, _ shape: Any?) throws -> Any? {
        try _jsonDecodeValue(_jsonParse(text), shape)
    }

    /// newr `json.decode(text)` where the expected type is a dict:
    /// the builder closure (emitted with the static type, e.g.
    /// `{ (base) throws -> Dict<Todo> in Dict<Todo>(fromBase: base) }`)
    /// converts the decoded `_DictBase` into the typed dict. The
    /// runtime cannot name `V` itself - Swift generics are
    /// reified, unlike the Kotlin twin's erased maps.
    static func jsonDecodeDict<V>(_ text: String, _ shape: Any?,
                                  _ build: (_DictBase) throws -> Dict<V>) throws -> Dict<V> {
        guard let base = try _jsonDecodeValue(_jsonParse(text), shape)
                as? _DictBase else {
            throw NewrError("json: expected object")
        }
        return try build(base)
    }

    /// The nullable-dict twin of `jsonDecodeDict`: a JSON null
    /// decodes to nil (the shape is `["?", ["dict", ...]]`), a
    /// JSON object decodes through the builder as above.
    static func jsonDecodeDictOpt<V>(_ text: String, _ shape: Any?,
                                     _ build: (_DictBase) throws -> Dict<V>) throws -> Dict<V>? {
        let parsed = try _jsonParse(text)
        if parsed == nil { return nil }
        guard let base = try _jsonDecodeValue(parsed, shape)
                as? _DictBase else {
            throw NewrError("json: expected object")
        }
        return try build(base)
    }

    // ------------------------------------------------------------ http (SPEC §12.6, M9b)
    //
    // Sync HTTP server plus fetch client over raw sockets, the
    // Swift twin of the Kotlin ones in NewrRt.kt (M8b). Routes
    // live in a registry, exact-match only; a request with no
    // route, or a method mismatch, gets 404 with an empty body
    // (not 405). The server reads the whole request body before
    // calling the handler; bodies are text (UTF-8). Fetch is
    // allowlisted to localhost / 127.0.0.1 (the manifest
    // allowlist is a static checker concern, as on the other
    // targets).
    //
    // Sockets are stdlib C calls only: Glibc on Linux, Darwin
    // on macOS, WinSDK on Windows. No URLSession, no TLS: an
    // `https://` fetch throws a clean error (the allowlist is
    // loopback-only by default, and the conformance corpus only
    // ever fetches `http://127.0.0.1`).
    private static let _httpMethods: Set<String> = [
        "GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS",
    ]

    private static let _httpAllowlist: Set<String> = [
        "localhost", "127.0.0.1",
    ]

    private struct _HttpRouteEntry {
        let method: String
        let path: String
        let handler: (Any?) throws -> Any?
        let reqShape: Any?
    }

    private static var _httpRoutes: [_HttpRouteEntry] = []

    /// newr `http.route(method, path, handler)`: register one
    /// exact-match route. A computed method that is not one of
    /// the uppercase methods, or a computed path without a
    /// leading slash, throws here (literal ones are E2012 from
    /// the checker). The handler is a lambda taking the request
    /// struct; the generic parameters let a let-bound or inline
    /// lambda pass without a cast at the call site.
    static func httpRoute<Req, Resp>(_ method: String, _ path: String,
                                     _ handler: @escaping (Req) throws -> Resp,
                                     _ reqShape: Any?) throws {
        guard _httpMethods.contains(method) else {
            throw NewrError("http: invalid method " + _jsonString(method))
        }
        guard path.hasPrefix("/") else {
            throw NewrError(
                "http: route path must start with '/', got "
                + _jsonString(path))
        }
        let erased: (Any?) throws -> Any? = { req in
            try handler(req as! Req) as Any?
        }
        _httpRoutes.append(_HttpRouteEntry(
            method: method, path: path, handler: erased,
            reqShape: reqShape))
    }

    /// "+" decodes as a space, %XX decodes as the byte (UTF-8);
    /// a bad % sequence stays literal, like the Python target.
    /// Operates on UTF-8 bytes: the input is a query string, so
    /// non-ASCII bytes pass through unchanged. Internal (not
    /// private): the RtChecks battery tests it directly.
    static func _queryDecode(_ s: String) -> String {
        let bytes = [UInt8](s.utf8)
        var out: [UInt8] = []
        out.reserveCapacity(bytes.count)
        var i = 0
        while i < bytes.count {
            let c = bytes[i]
            if c == 43 {  // "+"
                out.append(32)
                i += 1
            } else if c == 37, i + 2 < bytes.count,  // "%"
                      let hi = _hexVal(bytes[i + 1]),
                      let lo = _hexVal(bytes[i + 2]) {
                out.append(UInt8(hi * 16 + lo))
                i += 3
            } else {
                out.append(c)
                i += 1
            }
        }
        return String(decoding: out, as: UTF8.self)
    }

    static func _hexVal(_ b: UInt8) -> Int? {
        switch b {
        case 48...57: return Int(b - 48)  // "0"-"9"
        case 65...70: return Int(b - 65) + 10  // "A"-"F"
        case 97...102: return Int(b - 97) + 10  // "a"-"f"
        default: return nil
        }
    }

    /// Split a raw query string into a dict (last value wins
    /// for a repeated key). Internal: tested directly by
    /// RtChecks, and used by the server dispatch.
    static func _parseQuery(_ raw: String) -> Dict<String> {
        let out = Dict<String>()
        guard !raw.isEmpty else { return out }
        for pair in raw.split(separator: "&", omittingEmptySubsequences: false) {
            if let eq = pair.firstIndex(of: "=") {
                out.set(_queryDecode(String(pair[pair.startIndex..<eq])),
                        _queryDecode(String(pair[pair.index(after: eq)...])))
            } else {
                out.set(_queryDecode(String(pair)), "")
            }
        }
        return out
    }

    // -- sockets --------------------------------------------------
    // One thin platform layer: the fd type, the invalid value,
    // startup (Windows only), close, timeouts, and send/recv.
    // Everything else in this section uses these helpers, so the
    // POSIX / WinSDK differences live in one place.
#if os(Windows)
    private typealias _SockFD = UIntPtr
    private static let _sockInvalid: _SockFD = INVALID_SOCKET

    /// WSAStartup once, lazily: the process uses sockets for
    /// its whole life, so no WSACleanup is ever needed.
    private static let _winsockReady: Bool = {
        var data = WSADATA()
        return WSAStartup(0x0202, &data) == 0
    }()
#else
    private typealias _SockFD = CInt
    private static let _sockInvalid: _SockFD = -1
#endif

    private static func _sockStartup() {
#if os(Windows)
        _ = _winsockReady
#endif
    }

    private static func _sockErrorText() -> String {
#if os(Windows)
        return "error \(WSAGetLastError())"
#else
        if let p = strerror(errno) {
            return String(cString: p)
        }
        return "error \(errno)"
#endif
    }

    private static func _sockCreate() throws -> _SockFD {
        _sockStartup()
#if canImport(Glibc)
        let fd = socket(AF_INET, Int32(SOCK_STREAM.rawValue), 0)
#elseif canImport(Darwin)
        let fd = socket(AF_INET, SOCK_STREAM, 0)
#else
        let fd = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP)
#endif
        guard fd != _sockInvalid else {
            throw NewrError("http: cannot create a socket: "
                            + _sockErrorText())
        }
#if !os(Windows)
        var one: Int32 = 1
        setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &one,
                   socklen_t(MemoryLayout<Int32>.size))
#endif
#if canImport(Darwin)
        // macOS has no MSG_NOSIGNAL: silence SIGPIPE per socket.
        var nosig: Int32 = 1
        setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &nosig,
                   socklen_t(MemoryLayout<Int32>.size))
#endif
        return fd
    }

    /// SO_RCVTIMEO / SO_SNDTIMEO: the whole-request timeout for
    /// a fetch socket, 60s for a server-side connection.
    private static func _sockSetTimeouts(_ fd: _SockFD,
                                         _ seconds: Int64) {
#if os(Windows)
        var ms = UInt32(max(seconds, 0) * 1000)
        withUnsafePointer(to: &ms) { p in
            p.withMemoryRebound(to: CChar.self, capacity: 1) { c in
                setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, c, 4)
                setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, c, 4)
            }
        }
#else
        var tv = timeval()
        tv.tv_sec = Int(seconds)
        tv.tv_usec = 0
        setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv,
                   socklen_t(MemoryLayout<timeval>.size))
        setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv,
                   socklen_t(MemoryLayout<timeval>.size))
#endif
    }

    private static func _sockClose(_ fd: _SockFD) {
#if os(Windows)
        closesocket(fd)
#else
        close(fd)
#endif
    }

    /// Send every byte, or throw. Linux uses MSG_NOSIGNAL so a
    /// client that went away fails the send instead of killing
    /// the process with SIGPIPE (macOS sets SO_NOSIGPIPE at
    /// creation; Windows has no SIGPIPE).
    private static func _sockSendAll(_ fd: _SockFD,
                                     _ bytes: [UInt8]) throws {
        var sent = 0
        while sent < bytes.count {
            let n: Int = bytes.withUnsafeBytes { raw in
                let base = raw.baseAddress!.advanced(by: sent)
#if os(Windows)
                return Int(send(fd, base.assumingMemoryBound(
                    to: CChar.self), Int32(bytes.count - sent), 0))
#elseif canImport(Darwin)
                return send(fd, base, bytes.count - sent, 0)
#else
                return send(fd, base, bytes.count - sent,
                            Int32(MSG_NOSIGNAL))
#endif
            }
            if n <= 0 {
                throw NewrError("http: failed to send: "
                                + _sockErrorText())
            }
            sent += n
        }
    }

    /// One recv into a scratch buffer: bytes read, 0 on an
    /// orderly close, -1 on error. The count is captured before
    /// the closure: `buf` is borrowed exclusively inside it, so
    /// `buf.count` there is a conflicting access.
    private static func _sockRecvInto(_ fd: _SockFD,
                                      _ buf: inout [UInt8]) -> Int {
        let count = buf.count
        return buf.withUnsafeMutableBytes { raw in
            guard let base = raw.baseAddress else { return 0 }
#if os(Windows)
            return Int(recv(fd, base.assumingMemoryBound(
                to: CChar.self), Int32(count), 0))
#else
            return recv(fd, base, count, 0)
#endif
        }
    }

    /// A buffered socket reader: lines, exact counts, chunked
    /// bodies, read-until-close. The server and the fetch client
    /// both read through it.
    private final class _SockReader {
        let fd: _SockFD
        var pending: [UInt8] = []

        init(fd: _SockFD) { self.fd = fd }

        /// Fill the buffer: true when bytes arrived. (The
        /// recv helper lives on NewrRt: a nested type does not
        /// see the enclosing type's members unqualified.)
        func fill() -> Bool {
            var buf = [UInt8](repeating: 0, count: 4096)
            let n = NewrRt._sockRecvInto(fd, &buf)
            guard n > 0 else { return false }
            pending.append(contentsOf: buf[0..<n])
            return true
        }

        /// One "\n"-terminated line (including the newline), or
        /// nil on EOF/error before any byte of the line. A
        /// partial line at EOF is returned once, and removed.
        func readLine() -> [UInt8]? {
            while true {
                if let nl = pending.firstIndex(of: 10) {
                    let line = Array(pending[0...nl])
                    pending.removeFirst(nl + 1)
                    return line
                }
                if !fill() {
                    let rest = pending
                    pending.removeAll()
                    return rest.isEmpty ? nil : rest
                }
            }
        }

        /// Exactly `n` bytes, or nil on EOF/error first.
        func readExact(_ n: Int) -> [UInt8]? {
            while pending.count < n {
                if !fill() { return nil }
            }
            let out = Array(pending[0..<n])
            pending.removeFirst(n)
            return out
        }

        /// Everything until the peer closes, or nil when nothing
        /// arrived at all.
        func readAll() -> [UInt8]? {
            var out: [UInt8] = []
            out.append(contentsOf: pending)
            pending.removeAll()
            var buf = [UInt8](repeating: 0, count: 4096)
            while true {
                let n = NewrRt._sockRecvInto(fd, &buf)
                if n <= 0 { break }
                out.append(contentsOf: buf[0..<n])
            }
            return out.isEmpty ? nil : out
        }

        /// A chunked body (RFC 9112 section 7.1): hex size
        /// lines, chunk data, a zero-size chunk, then trailers
        /// up to the empty line. Nil on EOF/error or a malformed
        /// chunk.
        func readChunked() -> [UInt8]? {
            var out: [UInt8] = []
            while true {
                guard let sizeLine = readLine() else { return nil }
                let text = String(decoding: sizeLine, as: UTF8.self)
                    .trimmingCharacters(in: .whitespacesAndNewlines)
                    .split(separator: ";").first.map(String.init) ?? ""
                guard let size = Int(text, radix: 16) else {
                    return nil
                }
                if size == 0 {
                    // Trailers up to the empty line.
                    while let trailer = readLine() {
                        if trailer.count <= 2 { break }
                    }
                    return out
                }
                guard let chunk = readExact(size) else { return nil }
                out.append(contentsOf: chunk)
                guard readLine() != nil else { return nil }
            }
        }
    }

    /// A sockaddr_in for a dotted-quad host ("localhost" maps to
    /// 127.0.0.1, "0.0.0.0" to INADDR_ANY); anything else that is
    /// not a dotted quad throws.
    private static func _sockAddr(_ host: String,
                                  _ port: Int) throws -> sockaddr_in {
        var addr = sockaddr_in()
#if os(Windows)
        addr.sin_family = ADDRESS_FAMILY(AF_INET)
#else
        addr.sin_family = sa_family_t(AF_INET)
#endif
        addr.sin_port = htons(UInt16(port))
        let ip: UInt32
        if host == "localhost" || host == "127.0.0.1" {
            ip = inet_addr("127.0.0.1")
        } else if host == "0.0.0.0" {
            ip = 0
        } else {
            ip = inet_addr(host)
            if ip == INADDR_NONE {
                throw NewrError("http: cannot resolve host "
                                + _jsonString(host))
            }
        }
#if os(Windows)
        addr.sin_addr.S_addr = ip
#else
        addr.sin_addr.s_addr = ip
#endif
        return addr
    }

    private static func _sockBind(_ fd: _SockFD,
                                  _ addr: inout sockaddr_in) throws {
        let rc = withUnsafePointer(to: &addr) { p in
            p.withMemoryRebound(to: sockaddr.self, capacity: 1) { sa in
#if os(Windows)
                bind(fd, sa, Int32(MemoryLayout<sockaddr_in>.size))
#else
                bind(fd, sa, socklen_t(MemoryLayout<sockaddr_in>.size))
#endif
            }
        }
        guard rc == 0 else {
            throw NewrError("http: cannot bind: " + _sockErrorText())
        }
    }

    private static func _sockConnect(_ fd: _SockFD,
                                     _ addr: inout sockaddr_in) throws {
        let rc = withUnsafePointer(to: &addr) { p in
            p.withMemoryRebound(to: sockaddr.self, capacity: 1) { sa in
#if os(Windows)
                connect(fd, sa, Int32(MemoryLayout<sockaddr_in>.size))
#else
                connect(fd, sa, socklen_t(MemoryLayout<sockaddr_in>.size))
#endif
            }
        }
        guard rc == 0 else {
            throw NewrError("http: cannot connect: " + _sockErrorText())
        }
    }

    /// The port a bound socket actually listens on (the real
    /// port when 0 was requested).
    private static func _sockLocalPort(_ fd: _SockFD) -> Int {
        var addr = sockaddr_in()
#if os(Windows)
        var len = Int32(MemoryLayout<sockaddr_in>.size)
#else
        var len = socklen_t(MemoryLayout<sockaddr_in>.size)
#endif
        let rc = withUnsafeMutablePointer(to: &addr) { p in
            p.withMemoryRebound(to: sockaddr.self, capacity: 1) { sa in
                getsockname(fd, sa, &len)
            }
        }
        guard rc == 0 else { return 0 }
        return Int(ntohs(addr.sin_port))
    }

    /// The reason phrase for a status code (the client ignores
    /// it, but the wire format needs one).
    private static func _httpReason(_ status: Int) -> String {
        switch status {
        case 200: return "OK"
        case 201: return "Created"
        case 204: return "No Content"
        case 301: return "Moved Permanently"
        case 302: return "Found"
        case 400: return "Bad Request"
        case 401: return "Unauthorized"
        case 403: return "Forbidden"
        case 404: return "Not Found"
        case 405: return "Method Not Allowed"
        case 500: return "Internal Server Error"
        default: return ""
        }
    }

    /// Send one response: status line, the handler's headers
    /// (a program-supplied Content-Length is ignored - the
    /// server always sets its own), Content-Length, then the
    /// body. A HEAD request gets headers only, with the body's
    /// length.
    private static func _httpSendResponse(_ fd: _SockFD,
                                          _ method: String,
                                          _ status: Int,
                                          _ headers: [(String, String)],
                                          _ body: [UInt8]) throws {
        var text = "HTTP/1.1 \(status) \(_httpReason(status))\r\n"
        for (k, v) in headers {
            if k.lowercased() == "content-length" { continue }
            text += "\(k): \(v)\r\n"
        }
        text += "Content-Length: \(body.count)\r\n"
        text += "Connection: close\r\n\r\n"
        var bytes = [UInt8](text.utf8)
        if method != "HEAD" {
            bytes.append(contentsOf: body)
        }
        try _sockSendAll(fd, bytes)
    }

    /// One accepted connection: read the request, dispatch it,
    /// send the response. A malformed request or a handler
    /// failure gets a 500 with an empty body (a malformed
    /// request line closes the connection with no response).
    private static func _httpHandleConnection(_ fd: _SockFD) {
        let reader = _SockReader(fd: fd)
        guard let first = reader.readLine() else { return }
        let requestLine = String(decoding: first, as: UTF8.self)
            .trimmingCharacters(in: .whitespacesAndNewlines)
        let parts = requestLine.split(separator: " ",
                                      omittingEmptySubsequences: true)
        guard parts.count >= 2 else { return }
        let method = String(parts[0])
        let target = String(parts[1])
        var headers: [(String, String)] = []
        while let line = reader.readLine() {
            let text = String(decoding: line, as: UTF8.self)
                .trimmingCharacters(in: .whitespacesAndNewlines)
            if text.isEmpty { break }
            guard let colon = text.firstIndex(of: ":") else { continue }
            let name = String(text[text.startIndex..<colon])
                .trimmingCharacters(in: .whitespaces)
            let value = String(text[text.index(after: colon)...])
                .trimmingCharacters(in: .whitespaces)
            if !headers.contains(where: { $0.0 == name }) {
                headers.append((name, value))
            }
        }
        var body: [UInt8] = []
        // Lowercased lookup, first value wins (a loop, not
        // Dictionary(uniqueKeysWithValues:): a client may send
        // the same header under two casings, and that traps).
        var lower: [String: String] = [:]
        for (k, v) in headers {
            if lower[k.lowercased()] == nil {
                lower[k.lowercased()] = v
            }
        }
        if lower["transfer-encoding"]?.lowercased().contains("chunked")
            == true {
            guard let chunked = reader.readChunked() else { return }
            body = chunked
        } else if let lenText = lower["content-length"],
                  let len = Int(lenText), len > 0 {
            guard let exact = reader.readExact(len) else { return }
            body = exact
        }
        let (status, respHeaders, respBody) =
            _httpDispatch(method: method, target: target,
                          headers: headers, body: body)
        try? _httpSendResponse(fd, method, status,
                               respHeaders, respBody)
    }

    /// Route one request: the (status, headers, body) to send.
    /// A request with no route, or a method mismatch, gets 404
    /// with an empty body. A body that is not valid UTF-8, a
    /// handler throw, or a bad response gets 500 empty.
    private static func _httpDispatch(method: String, target: String,
                                      headers: [(String, String)],
                                      body: [UInt8])
        -> (Int, [(String, String)], [UInt8]) {
        let path: String
        let queryText: String
        if let q = target.firstIndex(of: "?") {
            path = String(target[target.startIndex..<q])
            queryText = String(target[target.index(after: q)...])
        } else {
            path = target
            queryText = ""
        }
        var found: _HttpRouteEntry?
        for route in _httpRoutes {
            if route.method == method && route.path == path {
                found = route
                break
            }
        }
        guard let route = found else {
            return (404, [], [])
        }
        guard let bodyText = String(bytes: body, encoding: .utf8) else {
            return (500, [], [])
        }
        let headerDict = Dict<String>()
        for (k, v) in headers { headerDict.set(k, v) }
        let query = _parseQuery(queryText)
        let values = _DictBase()
        values._set("method", method)
        values._set("path", path)
        values._set("headers", headerDict)
        values._set("body", bodyText)
        values._set("query", query)
        do {
            let req = try _jsonDecodeValue(values, route.reqShape)
            let resp = try route.handler(req)
            let statusRaw = try _structField(resp, "status")
            guard let status = statusRaw as? Int64,
                  status >= 100, status <= 599 else {
                throw NewrError(
                    "http: response status must be 100 to 599, got "
                    + toStr(statusRaw))
            }
            guard let respHeadersRaw =
                    try _structField(resp, "headers"),
                  let respHeaders = respHeadersRaw as? _DictBase else {
                throw NewrError("http: response headers must be a dict")
            }
            guard let respBodyRaw = try _structField(resp, "body"),
                  let respBody = respBodyRaw as? String else {
                throw NewrError("http: response body must be a str")
            }
            var outHeaders: [(String, String)] = []
            for (k, v) in respHeaders._pairs {
                guard let s = v as? String else {
                    throw NewrError(
                        "http: response headers must be dict[str, str]")
                }
                outHeaders.append((k, s))
            }
            return (Int(status), outHeaders, [UInt8](respBody.utf8))
        } catch {
            return (500, [], [])
        }
    }

    /// newr `http.serve(port)` / `http.serve(port, host)`: serve
    /// the registered routes forever, until the process is
    /// killed. Prints `listening on <host>:<port>` (the real port
    /// when 0) as its first line, then blocks.
    static func httpServe(_ port: Int64,
                          _ host: String = "127.0.0.1") throws {
        guard port >= 0 && port <= 65535 else {
            throw NewrError(
                "http: port must be 0 to 65535, got \(port)")
        }
        let fd = try _sockCreate()
        var addr = try _sockAddr(host, Int(port))
        try _sockBind(fd, &addr)
        guard listen(fd, 128) == 0 else {
            _sockClose(fd)
            throw NewrError("http: cannot listen: " + _sockErrorText())
        }
        let realPort = _sockLocalPort(fd)
        Swift.print("listening on \(host):\(realPort)")
        fflush(stdout)
        while true {
            let cfd = accept(fd, nil, nil)
            if cfd == _sockInvalid { continue }
            _sockSetTimeouts(cfd, 60)
            _httpHandleConnection(cfd)
            _sockClose(cfd)
        }
    }

    /// The fetch primitive behind `http.get` / `http.post` /
    /// `http.request`: one request, whole-request timeout in
    /// seconds (default 10, connect plus body). POST/request set
    /// `Content-Type: application/json` unless the program sets
    /// one; GET sets none. A 4xx/5xx status is a response, not a
    /// throw: the caller reads `resp.status`. Anything else that
    /// fails (an unreachable host, a timeout, a bad URL, a host
    /// outside the allowlist) throws.
    private static func _httpFetch(_ method: String, _ url: String,
                                   _ body: String?, _ timeout: Int64,
                                   _ headers: Dict<String>?,
                                   _ shape: Any?) throws -> Any? {
        guard _httpMethods.contains(method) else {
            throw NewrError("http: invalid method " + _jsonString(method))
        }
        guard timeout > 0 else {
            throw NewrError(
                "http: timeout must be a positive number of seconds, "
                + "got \(timeout)")
        }
        guard let schemeEnd = url.range(of: "://") else {
            throw NewrError(
                "http: fetch URL must start with http:// or https://, "
                + "got " + _jsonString(url))
        }
        let scheme = url[url.startIndex..<schemeEnd.lowerBound]
            .lowercased()
        guard scheme == "http" || scheme == "https" else {
            throw NewrError(
                "http: fetch URL must start with http:// or https://, "
                + "got " + _jsonString(url))
        }
        let rest = String(url[schemeEnd.upperBound...])
        let authorityEnd = rest.firstIndex(of: "/") ?? rest.endIndex
        let authority = String(rest[rest.startIndex..<authorityEnd])
        let pathAndQuery = authorityEnd < rest.endIndex
            ? String(rest[authorityEnd...]) : "/"
        guard !authority.isEmpty else {
            throw NewrError("http: fetch URL has no host: "
                            + _jsonString(url))
        }
        guard !authority.contains("@") else {
            throw NewrError(
                "http: a URL must not carry userinfo; read the token "
                + "from env and pass it as a header")
        }
        var host = authority
        var port = scheme == "https" ? 443 : 80
        if let colon = authority.lastIndex(of: ":") {
            let after = authority[authority.index(after: colon)...]
            if let p = Int(after), p >= 0 && p <= 65535 {
                host = String(authority[authority.startIndex..<colon])
                port = p
            } else {
                throw NewrError(
                    "http: fetch URL must start with http:// or "
                    + "https://, got " + _jsonString(url))
            }
        }
        guard !host.isEmpty else {
            throw NewrError("http: fetch URL has no host: "
                            + _jsonString(url))
        }
        let lowerHost = host.lowercased()
        guard _httpAllowlist.contains(lowerHost) else {
            throw NewrError(
                "http: fetch host " + _jsonString(lowerHost)
                + " is not on the allowlist (localhost, 127.0.0.1)")
        }
        guard scheme == "http" else {
            throw NewrError("http: https fetch is not supported "
                            + "on Swift yet (no TLS in the socket client)")
        }
        var text = "\(method) \(pathAndQuery) HTTP/1.1\r\n"
        text += "Host: \(host)"
        if port != 80 { text += ":\(port)" }
        text += "\r\n"
        var hasContentType = false
        if let headers = headers {
            for (k, v) in headers._pairs {
                // _pairs stores values as Any?; a Dict<String>
                // only ever holds Strings (a non-String here
                // would be a runtime bug, so it is skipped, not
                // rendered as "Optional(...)").
                guard let value = v as? String else { continue }
                if k.lowercased() == "content-type" {
                    hasContentType = true
                }
                text += "\(k): \(value)\r\n"
            }
        }
        if let body = body {
            if !hasContentType {
                text += "Content-Type: application/json\r\n"
            }
            text += "Content-Length: \(body.utf8.count)\r\n"
        }
        text += "Connection: close\r\n\r\n"
        if let body = body { text += body }
        let requestBytes = [UInt8](text.utf8)
        let status: Int
        let respHeaders: Dict<String>
        let respBody: String
        do {
            let fd = try _sockCreate()
            defer { _sockClose(fd) }
            _sockSetTimeouts(fd, timeout)
            var addr = try _sockAddr(host, port)
            try _sockConnect(fd, &addr)
            try _sockSendAll(fd, requestBytes)
            let reader = _SockReader(fd: fd)
            guard let statusLine = reader.readLine() else {
                throw NewrError("http: fetch \(method) \(url) failed: "
                                + "connection closed")
            }
            let statusParts = String(decoding: statusLine, as: UTF8.self)
                .trimmingCharacters(in: .whitespacesAndNewlines)
                .split(separator: " ", omittingEmptySubsequences: true)
            guard statusParts.count >= 2,
                  let code = Int(statusParts[1]) else {
                throw NewrError("http: fetch \(method) \(url) failed: "
                                + "bad response")
            }
            status = code
            respHeaders = Dict<String>()
            while let line = reader.readLine() {
                let header = String(decoding: line, as: UTF8.self)
                    .trimmingCharacters(in: .whitespacesAndNewlines)
                if header.isEmpty { break }
                guard let colon = header.firstIndex(of: ":") else {
                    continue
                }
                let name = String(header[header.startIndex..<colon])
                    .trimmingCharacters(in: .whitespaces)
                let value = String(header[header.index(after: colon)...])
                    .trimmingCharacters(in: .whitespaces)
                if respHeaders.get(name) == nil {
                    respHeaders.set(name, value)
                }
            }
            var rawBody: [UInt8] = []
            var lower: [String: String] = [:]
            for (k, v) in respHeaders._pairs {
                guard let value = v as? String else { continue }
                if lower[k.lowercased()] == nil {
                    lower[k.lowercased()] = value
                }
            }
            if lower["transfer-encoding"]?.lowercased()
                .contains("chunked") == true {
                guard let chunked = reader.readChunked() else {
                    throw NewrError("http: fetch \(method) \(url) "
                                    + "failed: bad chunked body")
                }
                rawBody = chunked
            } else if let lenText = lower["content-length"],
                      let len = Int(lenText) {
                if len > 0 {
                    guard let exact = reader.readExact(len) else {
                        throw NewrError("http: fetch \(method) \(url) "
                                        + "failed: connection closed")
                    }
                    rawBody = exact
                }
            } else if let rest = reader.readAll() {
                rawBody = rest
            }
            guard let decoded = String(bytes: rawBody, encoding: .utf8)
            else {
                throw NewrError("http: response body is not valid UTF-8")
            }
            respBody = decoded
        } catch let e as NewrError {
            // My own fetch errors pass through; a socket error
            // (already "http: ...") is wrapped once, without
            // doubling the prefix.
            if e.message_.hasPrefix("http: fetch ") { throw e }
            let inner = e.message_.hasPrefix("http: ")
                ? String(e.message_.dropFirst(6)) : e.message_
            throw NewrError("http: fetch \(method) \(url) failed: "
                            + inner)
        } catch {
            throw NewrError("http: fetch \(method) \(url) failed: "
                            + asError(error).message_)
        }
        let values = _DictBase()
        values._set("status", Int64(status))
        values._set("headers", respHeaders)
        values._set("body", respBody)
        return try _jsonDecodeValue(values, shape)
    }

    /// newr `http.get(url[, timeout[, headers]])`: GET, no body,
    /// no Content-Type unless the program sets one.
    static func httpGet(_ url: String, _ timeout: Int64 = 10,
                        _ headers: Dict<String>? = nil,
                        _ shape: Any?) throws -> Any? {
        try _httpFetch("GET", url, nil, timeout, headers, shape)
    }

    /// newr `http.post(url, body[, timeout[, headers]])`.
    static func httpPost(_ url: String, _ body: String,
                         _ timeout: Int64 = 10,
                         _ headers: Dict<String>? = nil,
                         _ shape: Any?) throws -> Any? {
        try _httpFetch("POST", url, body, timeout, headers, shape)
    }

    /// newr `http.request(method, url, body[, timeout[,
    /// headers]])`: the generic fetch primitive.
    static func httpRequest(_ method: String, _ url: String,
                            _ body: String, _ timeout: Int64 = 10,
                            _ headers: Dict<String>? = nil,
                            _ shape: Any?) throws -> Any? {
        try _httpFetch(method, url, body, timeout, headers, shape)
    }

    // ------------------------------------------------------------ ui (SPEC §12.8)
    //
    // The widget tree and the deterministic HTML render core,
    // mirroring the Kotlin twin (uiRender: no outer wrapper, no
    // insignificant whitespace, UTF-8; button and input indices
    // are separate pre-order counters). The render HTML is
    // identical across targets; only show/run diverge: the JVM
    // targets open a native window, while Swift has no native
    // window in a plain `swiftc` build, so uiShow/uiRun print the
    // rendered HTML (a documented divergence, see the emitter
    // docstring). Handlers are stored but never invoked by the
    // render path - there is no interaction in a printed page.

    final class Widget {
        let kind: String
        let text: String
        let label: String
        // Handlers return Void? (not Void): a newr `fn() -> none`
        // is a Swift `() throws -> Void?` function (the emitter's
        // `none` -> `Void?` rule), so a lambda written for a button
        // or input must fit this type exactly. This is the Swift
        // twin of the Kotlin runtime's `(() -> Unit?)?`.
        let tapHandler: (() throws -> Void?)?
        let changeHandler: ((String) throws -> Void?)?
        let placeholder: String
        let value: String
        let url: String
        let children: [Widget]
        init(kind: String, text: String = "", label: String = "",
             tapHandler: (() throws -> Void?)? = nil,
             changeHandler: ((String) throws -> Void?)? = nil,
             placeholder: String = "", value: String = "",
             url: String = "", children: [Widget] = []) {
            self.kind = kind
            self.text = text
            self.label = label
            self.tapHandler = tapHandler
            self.changeHandler = changeHandler
            self.placeholder = placeholder
            self.value = value
            self.url = url
            self.children = children
        }
    }

    static func uiText(_ text: String) -> Widget {
        Widget(kind: "text", text: text)
    }

    static func uiButton(_ label: String,
                         _ handler: @escaping () throws -> Void?) -> Widget {
        Widget(kind: "button", label: label, tapHandler: handler)
    }

    static func uiInput(_ placeholder: String, _ value: String,
                        _ handler: @escaping (String) throws -> Void?) -> Widget {
        Widget(kind: "input", changeHandler: handler,
               placeholder: placeholder, value: value)
    }

    static func uiList(_ children: [Widget]) -> Widget {
        Widget(kind: "list", children: children)
    }

    static func uiImage(_ url: String) -> Widget {
        Widget(kind: "image", url: url)
    }

    static func uiRow(_ children: [Widget]) -> Widget {
        Widget(kind: "row", children: children)
    }

    static func uiColumn(_ children: [Widget]) -> Widget {
        Widget(kind: "column", children: children)
    }

    /// The SPEC.md SS12.8 escape: & then < > ", in that order,
    /// in text and attributes alike.
    static func _uiEscape(_ s: String) -> String {
        var out = ""
        out.reserveCapacity(s.count)
        for scalar in s.unicodeScalars {
            switch scalar {
            case "&": out += "&amp;"
            case "<": out += "&lt;"
            case ">": out += "&gt;"
            case "\"": out += "&quot;"
            default: out += String(scalar)
            }
        }
        return out
    }

    /// Separate pre-order counters for buttons and inputs (the
    /// render walks the tree depth-first, in child order).
    final class _UiCounters {
        var button = 0
        var input = 0
    }

    static func _uiRenderWidget(_ w: Widget,
                                _ counters: _UiCounters) throws -> String {
        switch w.kind {
        case "text":
            return "<p>" + _uiEscape(w.text) + "</p>"
        case "button":
            let n = counters.button
            counters.button += 1
            return "<button data-action=\"" + String(n) + "\">"
                + _uiEscape(w.label) + "</button>"
        case "input":
            let n = counters.input
            counters.input += 1
            return "<input placeholder=\"" + _uiEscape(w.placeholder)
                + "\" value=\"" + _uiEscape(w.value)
                + "\" data-input=\"" + String(n) + "\">"
        case "list":
            var out = "<ul>"
            for c in w.children {
                out += "<li>"
                out += try _uiRenderWidget(c, counters)
                out += "</li>"
            }
            out += "</ul>"
            return out
        case "image":
            return "<img src=\"" + _uiEscape(w.url) + "\" alt=\"\">"
        case "row":
            var out = "<div data-layout=\"row\">"
            for c in w.children {
                out += try _uiRenderWidget(c, counters)
            }
            out += "</div>"
            return out
        case "column":
            var out = "<div data-layout=\"column\">"
            for c in w.children {
                out += try _uiRenderWidget(c, counters)
            }
            out += "</div>"
            return out
        default:
            throw NewrError("ui: unknown widget kind " + w.kind)
        }
    }

    /// newr `ui.render(w)`: the widget tree as deterministic HTML.
    static func uiRender(_ widget: Widget) throws -> String {
        try _uiRenderWidget(widget, _UiCounters())
    }

    /// newr `ui.show(w)`: on Swift, prints the rendered HTML
    /// (no native window in a plain `swiftc` build).
    static func uiShow(_ widget: Widget) throws {
        Swift.print(try uiRender(widget))
    }

    /// newr `ui.run(view)`: the Elm-style loop. On Swift, renders
    /// the view once and prints the HTML; there is no window to
    /// re-render after a handler, so handlers never fire here.
    static func uiRun(_ view: @escaping () throws -> Widget) throws {
        Swift.print(try uiRender(view()))
    }
}
