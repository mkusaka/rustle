# SIMD on the staged x86-64 host

Rustle stages a patched Cranelift backend. A stdarch declaration with an
`llvm.x86.*` link name identifies an intrinsic in rustc's input. Cranelift
can implement it with scalar operations or lower it to a native instruction
assembled by GNU as. Neither path needs LLVM to generate the target code.
These changes do not extend Rattle's verification guarantees.

## Inventory and limits

Run the [inventory](../tools/inventory-x86.py) with the pinned nightly's
`rust-src` and `rustc-dev` components installed.

```sh
python3 tools/inventory-x86.py --names
```

The scan merges identical names from x86 and x86_64 and includes unstable
APIs. It compares explicit stdarch link names with literal names in the
staged x86 dispatcher. A match means the backend recognizes the name.
It says nothing about the compiler accepting every signature or immediate,
instruction availability, numerical accuracy or execution on the current
machine. The inventory also checks all 75 fixed-size `simd_*` declarations in
`core::intrinsics::simd` against the generic dispatcher. The pinned backend
names all 75. This count excludes Arm SVE scalable vectors and the generic
`llvm.prefetch.p0` performance hint. Rustle also accepts the original
four-argument `llvm.prefetch` spelling used by the prefetch crate.
Declare either spelling with `extern "llvm-intrinsic"` on the pinned nightly.
On x86-64, constant data-cache hints
use PREFETCHNTA, PREFETCHT2, PREFETCHT1 or PREFETCHT0 according to locality.
Write intent uses the same instructions on the baseline CPU. A crate-wide
`-Ctarget-feature=+prfchw` selects PREFETCHW for all four write localities.
A local `#[target_feature(enable = "prfchw")]` applies to write hints lowered
inside that function, including `core::intrinsics::prefetch_write_data`.
A separately compiled stdarch wrapper uses its own target features. The backend
may ignore instruction-cache and dynamic hints. These instructions, PAUSE
and VZEROUPPER use out-of-line assembly helpers, so measure their cost
on the intended CPU.

The pinned 2026-11-13 nightly has 1,121 distinct x86 declarations.
All 1,121 have named dispatch entries. The [object checks](../tools/test-movrs.py)
inspect instruction bytes at optimization levels 0 and 3. They cover
PAUSE, VZEROUPPER, data prefetch, both AMX interfaces, MOVRS, state operations,
Key Locker, SHA-512, SM3 and SM4. They do not execute those instructions.
By-value AMX builds a fresh tile configuration for each operation and
releases it afterward. Do not rely on named tile state surviving these calls.

Calls with unsupported intrinsic names produce a compiler diagnostic.
The inventory excludes direct uses of the unstable `extern "llvm-intrinsic"`
interface outside stdarch. The staged compiler also accepts
`llvm.x86.sse.movmsk.ps`, `llvm.x86.sse2.movmsk.pd`,
`llvm.x86.sse2.pmovmskb.128`, SSE3 `hadd` and `hsub` for packed
single and double precision (`ps` and `pd`), and SSE2 shifts
with matching operand and result types. The direct SSE2 forms include
`pslli` and `psrli` for 16-, 32- and 64-bit lanes and `psrai` for 16-
and 32-bit lanes. Each accepts a runtime 32-bit count. Counts at or above
the lane width clear logical results and sign-fill arithmetic results.
Both horizontal operations require SSE3 in the caller. Enable it locally
with `#[target_feature(enable = "sse3")]` behind a runtime feature check,
or use `-Ctarget-feature=+sse3` for a deployment that guarantees SSE3.
Without either feature setting the compiler rejects the call.

Legacy packed integer operations include signed and unsigned saturating
addition and subtraction on byte and word lanes (SSE2 and AVX2). Minima
and maxima support byte, word and dword lanes. For 128-bit vectors,
unsigned bytes and signed words use SSE2, and the other combinations use
SSE4.1. The [packed arithmetic fixture](../tools/test-x86-packed.rs)
checks these operations against scalar Rust at both vector widths.

Widening multiplies read the even 32-bit lanes of both inputs and write
the full 64-bit products. SSE2 `pmulu.dq` and AVX2 `pmulu.dq` interpret
the inputs as unsigned. SSE4.1 `pmuldq` and AVX2 `pmul.dq` use signed
inputs. The 128-bit forms return two lanes and the 256-bit forms four.

The AVX2 scalar-count shifts use `llvm.x86.avx2.pslli.{w,d,q}`,
`psrli.{w,d,q}` and `psrai.{w,d}` with 256-bit data. Like the SSE2 forms
they accept a dynamic 32-bit count. Counts at least as large as a lane's
width produce zero for logical shifts and sign-fill arithmetic right
shifts. The [shift fixture](../tools/test-x86-shift.rs) covers both vector
widths, including counts of 256, 257 and negative bit patterns.

For 128-bit floating comparisons, predicates 0 through 7 use the baseline
SSE or SSE2 instructions. Predicates 8 through 31 require AVX on the
enclosing function, even when the intrinsic name starts with `sse` or
`sse2`. The 256-bit comparisons always require AVX. Comparison predicates
and dot-product controls take a constant 8-bit integer.

Legacy scalar arithmetic accepts `add`, `sub`, `mul`, `div` and `sqrt`
under `llvm.x86.sse.*.ss` and `llvm.x86.sse2.*.sd`. Only lane zero
changes. The square root declarations take one vector, including
`llvm.x86.sse2.sqrt.sd`. Packed square roots use `sse.sqrt.ps`,
`sse2.sqrt.pd` or the AVX `sqrt.ps.256` and `sqrt.pd.256` forms.
The [arithmetic fixture](../tools/test-x86-arithmetic.rs) checks
signed zero, infinities, invalid square roots and unchanged upper
lanes containing signaling NaNs.

Scalar conversions include `llvm.x86.sse.cvtsi2ss`, `cvtsi642ss` and
the SSE2 `cvtsi2sd`, `cvtsi642sd`, `cvtss2sd`, `cvtsd2ss` names.
They replace only the low destination lane. Converting a signaling NaN
quiets it, while upper lanes copied from the destination retain their
original bits. SSE4.1 scalar and packed ROUND and AVX packed VROUND
require matching vector shapes, the target feature and a constant
32-bit control operand.

Direct packed conversions cover SSE2 `cvtdq2ps`, `cvtdq2pd`, `cvtps2pd`,
`cvtpd2ps` and AVX `cvtdq2.ps.256`, `cvtdq2.pd.256`, `cvt.ps2.pd.256`,
`cvt.pd2.ps.256` under the corresponding `llvm.x86` prefixes. The SSE2
widening instructions consume the low pair and `cvtpd2ps` clears the high
pair. AVX widening reads an XMM and produces a YMM, while narrowing reads
a YMM and produces an XMM. The verifier checks both register widths in
GNU disassembly and compares runtime results bitwise against fixed values
and the public stdarch wrappers on capable hosts.

The FMA3 names `llvm.x86.fma.vfmaddsub.ps` and `llvm.x86.fma.vfmaddsub.pd`
use 128-bit vectors. Append `.256` for 256-bit vectors. Both widths require
the `fma` target feature. Each lane multiplies the first two inputs and
subtracts the third on even lanes or adds it on odd lanes. A single
rounding step preserves the residual when the product nearly cancels
the third input.

The 256-bit sign masks `llvm.x86.avx.movmsk.ps.256` and
`llvm.x86.avx.movmsk.pd.256` require AVX. The byte mask
`llvm.x86.avx2.pmovmskb` requires AVX2. Each returns a 32-bit integer
with bit zero taken from the sign bit of lane zero. All 32 bits are
significant for the byte mask.

For scalar integers and fixed-size integer vectors, Rustle also lowers
`llvm.ctlz`, `llvm.cttz`, `llvm.sadd.sat`, `llvm.ssub.sat`, `llvm.uadd.sat`
and `llvm.usub.sat` directly in Cranelift. The suffix describes the type,
for example `i64` or `v16i8`. The zero counts take a second, constant
`bool` argument. Pass `false` to count zero inputs as the lane width.
Pass `true` only if every input lane is nonzero. The saturation opcode
selects signed or unsigned arithmetic independently of Rust lane signedness.

The same type suffixes work for `llvm.ctpop`, `llvm.bitreverse`,
`llvm.bswap`, `llvm.abs`, `llvm.smin`, `llvm.smax`, `llvm.umin` and
`llvm.umax`. Byte swapping requires a lane width divisible by 16.
Absolute value takes a constant second argument. With `false`, the signed
minimum keeps its bit pattern. Pass `true` only when no input lane is
the signed minimum.

Fixed-point multiplication and division accept scalar and fixed-width
SIMD operands with 8, 16, 32, 64 or 128-bit integer lanes. For example,
`llvm.smul.fix.sat.v4i32` multiplies four signed lanes with saturation.
Use `smul`, `umul`, `sdiv` or `udiv` with `.fix` or `.fix.sat`. The third
argument is a constant 32-bit integer giving the fractional bit count.
It must be nonnegative and at most the lane width, excluding the sign bit.
Rustle rounds products down and quotients toward zero. Avoid zero divisors
and out-of-range results for unsaturated operations. The [fixed-point
tests](../tools/test-direct-fixed.rs) include signed limits and wide
intermediates. LLVM controls cover the 8 through 64-bit scalars and
four-lane vectors. The 128-bit checks run separately on Cranelift.

Funnel shifts `llvm.fshl` and `llvm.fshr` take three operands of the same
shape. In each lane, the first input provides the high bits and the second
provides the low bits. Counts wrap modulo the lane width. At zero or a
multiple of the width, the left shift returns the first input and the
right shift returns the second.

Direct scalar and fixed-size vector calls also support `llvm.fabs` and
`llvm.copysign` without altering NaN payload bits. `llvm.canonicalize`
quiets signaling NaNs while preserving their sign and payload. All other
values retain their bit patterns, including subnormals. The floating-point
`llvm.minimum` and `llvm.maximum` operations propagate NaNs. With one NaN,
Rustle chooses the numeric operand for `llvm.minnum`, `llvm.maxnum`,
`llvm.minimumnum` and `llvm.maximumnum`. All three pairs order negative
zero below positive zero. The [float regression](../tools/test-direct-floats.rs)
checks both operand orders at 16, 32, 64 and 128 bits.

The same widths support `llvm.floor`, `llvm.ceil`, `llvm.trunc`,
`llvm.round` (ties away from zero), `llvm.roundeven`, `llvm.rint` and
`llvm.nearbyint`. The last two use the system math library and follow
the default rounding mode. Tests include positive and negative subnormals,
halfway values, signed zeros, infinities and NaNs.

The direct trigonometric, hyperbolic, exponential, logarithm and power
operations use GNU libm. Rustle saves and restores errno around these
calls. Half-precision inputs use binary32 for the library call and round
back to binary16. Binary128 uses the matching GNU f128 symbols. The
`llvm.convert.to.fp16` and `llvm.convert.from.fp16` scalar operations
exchange raw 16-bit encodings with f32, f64 and f128.

The element-wise unordered atomic forms of memcpy, memmove and memset
use Cranelift atomic accesses for 1, 2, 4 and 8 byte elements. Use a
constant element size, aligned regions and a byte count divisible by the
element size. The [memory tests](../tools/test-volatile.rs) cover both
overlap directions and zero lengths.

Direct `llvm.sqrt` and `llvm.fma` also support all four scalar and vector
widths. The fused operation uses a single rounding at the destination
precision. Rustle also selects a fused operation for `llvm.fmuladd`.
Tests cover cancellation, a result just below a rounding
midpoint and a finite result whose standalone product would overflow.

Direct `llvm.fptosi.sat` and `llvm.fptoui.sat` convert scalar floats or
fixed vectors to integers from 8 through 128 bits. The result type comes
first in the suffix, as in `llvm.fptosi.sat.v4i32.v4f32`. Both vectors
must have the same lane count. The opcode selects the signed or unsigned
range. These casts truncate toward zero, clamp overflows and map NaN to
zero. Rustle also clamps ordinary Rust casts to 128-bit integers before
calling GNU conversion helpers that can wrap out-of-range inputs.

Direct `llvm.frexp` splits a float into a signed fraction and an i32
exponent. Finite nonzero fractions have absolute value in [0.5, 1).
Rustle normalizes subnormals using integer operations and preserves
signed zeros. The [frexp tests](../tools/test-direct-frexp.rs) reconstruct
all 63,488 finite binary16 values and check scalar and two-lane results
for binary16, binary32, binary64 and binary128. The LLVM control covers
all scalar widths and the binary32 vector. Other vector widths introduce
padding fields in the stock compiler's return type.

Scalar `llvm.is.fpclass` accepts a constant 10-bit class mask for f16, f32,
f64 and f128. The backend classifies raw bits so signaling NaNs, signed
zeros and subnormals keep their original encodings.

The signed and unsigned three-way comparisons `llvm.scmp` and `llvm.ucmp`
produce -1, 0 or 1 per lane. The return and input widths are independent.
For example, `llvm.ucmp.v4i16.v4i32` compares four unsigned 32-bit lanes
and produces four 16-bit results. Both suffixes must describe matching
lane counts. [The comparison tests](../tools/test-direct-cmp.rs) include
opposite-sign inputs and 128-bit scalars.

Scalar `llvm.{s,u}{add,sub,mul}.with.overflow.iN` calls return a Rust
`(integer, bool)` tuple. The first field contains the wrapped value and the
second says whether the signed or unsigned result overflowed. The
[overflow tests](../tools/test-direct-overflow.rs) cover 8 through 128 bits.
Vector overflow masks require a different representation and are unsupported.

Successful assembly of a hardware instruction does not enable that CPU
feature. Use the same feature checks and safety preconditions as with
stdarch. In particular, compile-only coverage of AMX, MOVRS and supervisor
state operations is separate from runtime tests. Do not run privileged
state instructions in user mode.

## Reproducing checks

From the checkout in a rustup shell, point these commands at the staged
compiler and its matching backend library. Use absolute paths because
the checks invoke rustc from a temporary directory.

```sh
host="$PWD/target/host"
lib="$host/lib/rustlib/x86_64-unknown-linux-gnu"
backend=$(realpath "$lib"/codegen-backends/librustc_codegen_cranelift-*.so)
LD_LIBRARY_PATH="$host/lib:$lib/lib" \
    python3 tools/check-intrinsics.py --verify "$host/bin/rustc" "$backend"
```

The check rejects unknown names and several nonconstant immediate operands.
It builds and runs standalone programs for the following cases.

- [Vector arithmetic and memory](../tools/test-simd.rs) checks SSE scalar
  comparisons and all 32 AVX comparison predicates. Packed SSE4.1 and AVX
  ceil and floor tests check that signaling NaNs retain their payloads,
  become quiet and raise invalid without raising inexact. It reads MXCSR to
  distinguish quiet and signaling comparisons on NaNs, tests minimum and
  maximum operations, and checks AVX-512F exception suppression for masked
  single-to-half conversion with rounding controls 8 through 12. The test
  restores the original MXCSR and skips paths unavailable on the host CPU.
- [Direct x86 calls](../tools/test-x86-direct.rs) compare masks, horizontal
  arithmetic and shifts with stdarch and explicit expected values.
  They compare zero counts and saturating arithmetic with Rust scalar
  methods, including all 65,536 byte pairs. Horizontal floating-point
  operations and alternating add/subtract require SSE3 or AVX. Horizontal
  integer add and subtract, including signed saturating 16-bit operations,
  require SSSE3 or AVX2. The 256-bit forms handle each 128-bit half
  independently. The runner checks that malformed declarations and missing
  target features fail compilation without producing an object.
- [Dot products](../tools/test-vnni.rs), [bit operations](../tools/test-x86-bits.rs)
  and [half conversions](../tools/test-neconvert.rs) exercise scalar
  lowerings with independent expected results. The bit tests also check all
  256 input bytes for each carry and borrow flag, unaligned 16- and 32-byte
  reads and masked AVX2 gathers with signed byte offsets.
- [State and instruction checks](../tools/test-x86-hardware.rs) compare
  128-bit lanes across vector widths and exercise cache flush and register
  save/restore. RTM may abort every attempt even when CPUID reports support.
  The test validates a commit or explicit abort when one occurs.
- [Generic SIMD](../tools/test-simd-generic.rs) checks non-power-of-two
  lane counts, masks wider than an integer, packed integer bitwise operations,
  byte splats, comparisons, funnel shifts and lane products. The default
  Cranelift run checks every case against scalar expectations. The pinned
  LLVM compiler can fail to compile or return an incorrect selection for
  the 17-, 65- and 137-lane mask cases. For a comparison with stock rustc,
  pass `--cfg rustle_stock_simd_subset` to both compilers to omit only
  those three cases. The subset retains the 3- and 10-lane masks.
- [Extended lane tests](../tools/test-simd-extended.rs) check the
  absolute value of every binary16 bit pattern, binary128 arithmetic,
  and signed and unsigned 128-bit integer division and remainder.
  The pinned LLVM backend rejects the two unordered binary128 reductions,
  so these tests use explicit expected values.

These are regression tests for particular inputs and target configurations.
A green run does not imply runtime coverage of every recognized name.

### Optional differential test with stock nightly

The [x86 differential runner](../tools/check-x86-differential.py) compiles
one program twice at each optimization level (0 and 3), selecting LLVM
and the staged Rustle backend explicitly. Use the stock compiler and
its matching staged backend. This command is separate from the portable
host checks because the reference build requires LLVM.

```sh
compiler=$(rustup which --toolchain nightly-2026-11-13 rustc)
python3 tools/check-x86-differential.py "$compiler" "$backend" --seed 0x52555354 --samples 4096
```

On a fully capable host the runner exercises 129 direct intrinsic names,
including scalar and packed conversions, ROUND with five controls,
scalar arithmetic, square roots, horizontal arithmetic and alternating
FMA. It also covers reciprocal estimates, dot products, min/max, all
32 predicates for each of six CMP forms and ordered and unordered scalar
comparisons. It adds nine fixed edge cases to the seeded random inputs. Each
backend detects CPU features independently. The tool reports skipped
groups and fails if the backends disagree on available features.
Use `--require-all` on an AVX2 and FMA runner to disallow skips.

Results are compared bitwise. When arithmetic permits a choice of NaN
payload or sign, both outputs must be quiet NaNs derived from a participating
input. These choices are counted separately. Use `--strict-nans` to make
any bit difference fatal. Copied lanes, conversions, square roots and
ROUND always require exact agreement. Failures identify the seed, sample
count, optimization level, intrinsic, immediate if present, zero-based
case and lane, operand bits and both output lanes. Rerun with the same
seed and sample count to reproduce an input. The first random case is 9.

### Upstream portable SIMD tests

The [portable SIMD runner](../tools/test-portable-simd.py) builds the
pinned nightly's `core_simd` crate and runs five upstream test modules
with both stock rustc and the staged compiler. It checks that both runs
pass the same named tests. The modules cover autoderef, masked loads and
stores, swizzles, byte conversions and conversions from slices.

```sh
LD_LIBRARY_PATH="$host/lib:$lib/lib" \
    python3 tools/test-portable-simd.py "$host/bin/rustc" "$backend"
```

This optional comparison needs `rust-src` and the stock nightly. It omits
the property suites that depend on `proptest` and `test_helpers`.

Append `--target aarch64-unknown-linux-gnu` or
`--target riscv64gc-unknown-linux-gnu` to compare the GNU/Linux target
libraries from the same nightly. Install the target with rustup first.
On a different host the runner uses the target GNU cross compiler and
QEMU user mode for both binaries. Set `QEMU_AARCH64_LD_PREFIX` or
`QEMU_RISCV64_LD_PREFIX` to override `/usr/aarch64-linux-gnu` or
`/usr/riscv64-linux-gnu`. Native binaries run directly.

### AArch64 SIMD calls

On the AArch64 targets tested by the [ELF](../tools/test-aarch64-elf-registers.py)
and [Mach-O and COFF](../tools/test-aarch64-coff-macho-registers.py) probes,
the stock compiler passes a one-lane
integer vector of up to 64 bits or a one-lane pointer vector in the low
bits of a SIMD register. It widens each lane
of a two-lane byte or halfword vector to 32 bits, and each lane of a
four-lane byte vector to 16 bits. Rustle uses the same locations for
arguments and results. When the SIMD registers run out, these widened
vectors occupy eight-byte stack slots.

The [variadic probe](../tools/test-aarch64-va-simd.py) covers one-lane
128-bit SIMD arguments. A named `i128` or `u128` vector uses a pair of
general-purpose registers or an aligned stack slot. A named `f128`
vector occupies one SIMD register. Windows ARM64 allows additional
named vectors on the stack after both register banks fill, provided
all named parameters pass directly without split integer pairs.

The [cross-crate check](../tools/test-cross-simd-lanes.py) runs on
AArch64 GNU/Linux by default. To check static musl binaries, install
the pinned `aarch64-unknown-linux-musl` standard library and pass
`--target aarch64-unknown-linux-musl`. The probe uses its bundled
C runtime and checks that the executable has no ELF interpreter.
Pass `--target riscv64gc-unknown-linux-gnu` to check the same calls
under the RV64 calling convention. The runner builds
each caller and library with both backends at optimization levels 0
and 3. It tests direct calls and function pointers for 28 signed and
unsigned vector types and 15 floating-point vector types. For `f16`,
`f32` and `f64` vectors with one through five lanes, it compares the
bits after lane reversal and negation, including signed zero and NaN
payloads. It also checks pointer identity with one and two lanes.
Separate signatures exercise stack arguments on AArch64 after the
eight floating-point registers are occupied.

### Cargo workspace and property tests

Run the upstream portable SIMD workspace, including its test helpers and
locked dependencies. The first invocation can take several minutes per
test binary. Use an explicit test target for a smaller check.

```sh
python3 tools/test-simd-workspace.py --fetch --test layout
python3 tools/test-simd-workspace.py --fetch
```

The default set includes layout, pointers, masked loads and stores, dynamic
swizzles, mask operations and f16 and f32 arithmetic. Each build uses its
own target directory. The driver compares test names and outcomes within
each target and audits the Rustle side for LLVM loads. It leaves test
generation to the upstream harness. Matching outcomes do not establish
exhaustive coverage of floating-point inputs.

### Packed integer and floating-point integration tests

The optional `wide` check runs the unchanged `wide` 1.7.1 integration
target with its published lockfile, including `safe_arch` 1.2.0. It uses
the default target features and checks all 182 test outcomes against a
separate LLVM build. Required cases include shuffle, saturating addition,
widening multiplication, ties-to-even rounding and multiply-add.

```sh
python3 tools/verify-cranelift.py --portable target/portable --package wide --compare --fetch
```

Omit `--fetch` once the checksum-pinned archive and locked dependencies
are cached. This check leaves the default package suite unchanged.

### SIMD wrapper integration tests

On Linux with AVX2 and SSE4.2, compare the 227 integration tests from
`safe_arch` 1.2.0 with the pinned nightly. Both builds enable
`+avx2,+sse4.2`. The check requires named tests for packed conversions,
horizontal addition, rounding, saturating multiply-add and comparison.
It runs the unchanged integration target separately from the crate's
documentation tests.

```sh
python3 tools/verify-cranelift.py --portable target/portable --package safe_arch --compare --fetch
```

### Streaming UTF-8 validation

On a Linux host with AVX2 and SSE4.2, run the 13 integration tests from
`simdutf8` 0.1.5 with its `public_imp` feature enabled. The runner explicitly
enables `+avx2,+sse4.2` for both builds. Without these flags Cargo can omit
the two architecture-specific tests even on a capable CPU. The command uses
the checksum-pinned Cargo cache entry. Add `--fetch` to populate a cold cache.

```sh
python3 tools/verify-cranelift.py --portable target/portable --package simdutf8 --compare
```

The check requires both architecture-specific chunked streaming tests to
run. It compares each test name and outcome against a separate stock
nightly build with the same CPU flags. It audits the Rustle build for LLVM
loads and accepts a fully Cranelift-generated SIMD crate. The default
package suite excludes this hardware-specific check.

### Generated assembly in pulp

The `pulp` 0.22.3 build script generates assembly labels and foreign
Rust declarations with verbatim symbol names. The ELF backend consumes
one leading SOH byte before decoration. The check requires an observed
build script execution and compares all 17 library tests by name and
outcome against the pinned LLVM build.

```sh
python3 tools/verify-cranelift.py --portable target/portable --package pulp --compare --fetch
```
