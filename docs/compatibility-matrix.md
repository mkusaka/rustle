# Rustle compatibility matrix

The portable Cargo product targets x86-64 GNU/Linux and has an
experimental [ARM64 host build](host.md#build-the-cranelift-plugin-on-an-aarch64-host). A standalone object
for a different target does not establish working linkage, unwinding,
runtime libraries, a Cargo sysroot or safe execution there.

| Area | Evidence | Remaining boundary |
| --- | --- | --- |
| Language and MIR | [Upstream UI suites](sysroot.md#comparing-rustc-run-pass-tests) compare selected programs and compiler revisions with stock rustc. | Fixture selection excludes many directives, architectures and dependencies. |
| Standard library | [Library comparisons](sysroot.md#comparing-the-rust-library-suites) cover core, alloc and std, including separate network and internal unit suites. | Ignored and platform-specific tests remain outside each result. |
| Cargo | [Registered toolchain](host.md#select-rustle-with-rustup) smoke tests exercise project creation, offline dependency edits, builds, runs, tests and docs. | Some commands, configuration overrides and third-party subcommands are rejected. |
| Ohm | [Compiler build](ohm-source.md) and [MIR bridge](ohm-compiler.md) are separate tests. | Running Ohm Cargo with Rustle's compiler does not test the Ohm compiler. |
| Code generation | [Backend features](cranelift-cli.md) and [SIMD](simd.md) document native probes and feature guards. | Autodiff supports a subset of MIR. Native LTO does not consume LLVM bitcode. |
| Cross targets | The object survey below uses each built-in triple with one integer identity function. | Header agreement does not check the generated instructions or general calling convention. |
| LLVM independence | The portable audit checks compiler traces, loaded libraries and invoked tools. The control runs separately. | The bootstrap and stock compiler still use LLVM. Loader traces alone cannot rule out statically linked code. |

## AArch64 numeric conversions

[The numeric probe](../tools/test-aarch64-numbers.py) checks conversion
from `f16` to `i128` for all 63,488 finite inputs, five fused rounding
cases and 1,024 rows of SIMD arithmetic and casts. Every finite `f16`
is exactly representable as `f32` and fits within the range of `i32`,
so the fixture can check the sign independently through those types.
On AArch64 GNU/Linux under QEMU the pinned LLVM backend at optimization
level 0 disagreed on 16,384 casts. For example, it converted `-1.0`
to `18446744073709551615`. Rustle at levels 0 and 3 and LLVM at level 3
returned `-1` and passed the full finite-input check. The probe uses
the level 3 control for the differential rows.

The same probe checks scalar and eight-lane SIMD sign operations
against integer bit masks for all 65,536 binary16 encodings. The
pinned LLVM level 3 control changed the quiet bit for all 1,022
signaling NaNs in scalar `copysign`. The level 0 control preserved
those bits. Rustle passes the cast and sign checks at both levels.
The differential rows also exercise 17-lane gathers and mask selection.

At each optimization level, the probe also compares 15 SIMD math
operations with stock Rust, including trigonometric functions, logarithms,
exponentials and rounding. Five-lane vectors cover all 65,536 `f16`
encodings. Three-lane vectors cover 8,193 inputs each for `f32` and
`f64`. The comparison normalizes NaNs and preserves signed zero.

A second pass over the same five-lane `f16` inputs compares addition,
subtraction, multiplication, division, remainder, minimum and maximum
with a permuted input vector. It checks sum, product, minimum and maximum
reductions and saturating casts to signed and unsigned 8-, 16-, 32- and
64-bit integers.

The scalar cast checks decode `f16`, `f32`, `f64` and `f128` bits with
integer arithmetic. The 851,712 input and destination pairs retain the
original 56,760 saturating cast checks. They cover all integer widths,
including signed and unsigned integers from 8 to 128 bits, `isize` and
`usize`. Each pair checks the `as` cast, `to_int_saturating` and
`to_int_checked`. Values in range after truncation also check
`to_int_strict`. Inputs cover all 65,536 binary16 encodings. The wider
formats include both signs of zero, infinity and NaN, as well as each
finite power from 2⁰ through 2¹²⁸ and three neighboring values on each side.

In the reverse direction the probe checks 20,911 integer casts to `f16`,
`f32`, `f64` and `f128` using integer arithmetic for the expected bits.
It tests both signs, ties with even and odd lower endpoints, carries
into the exponent and rounding to infinity. A further 6,912 lane
checks compare three-lane casts from 32- and 64-bit integers to `f16`,
`f32` and `f64` against the same bit-level reference.

An integer ordering key supplies independent expectations for 312,592
floating-point pairs. The probe checks `total_cmp`, `partial_cmp` and
all six comparison operators. It covers all binary16 encodings plus
signed zeros, subnormals, infinities and NaNs at all four widths.

For narrowing to `f16`, the numeric probe checks 63,488 signed rounding
boundaries, including the transition to infinity. It tests each midpoint
and both adjacent values in scalar `f32`, `f64` and `f128`, plus three-lane
`f32` and `f64` vectors. At exact ties it expects the even significand.

The [binary128 probe](../tools/test-aarch64-quad.py) compares 23 operations
on 2,048 input pairs with stock Rust at O0 and O3 on AArch64 GNU/Linux.
Pass `--target aarch64-unknown-linux-musl` to test static musl linking.
The pairs include signed zero, subnormals, a fused cancellation case,
rounding ties, infinities and NaNs. The comparison normalizes NaNs and
compares every other result bit for bit. Separate assertions preserve
the NaN payload for negation, `abs` and `copysign`. The probe checks
69,060 conversions from `f128` to `f32` or `f64`. It tests exact midpoints
and both adjacent `f128` values for five significands at every finite
destination exponent, with both signs and ties rounded to even.
On GNU/Linux the probe also compares 30 math results for 512 pairs
at each optimization level, including logarithms, trigonometric and
hyperbolic functions, gamma and error functions. The comparison uses
the same target math library for both compilers. It does not test the
accuracy of that library. The pinned musl target lacks
`target_has_reliable_f128_math` and skips this part.

Both targets compare 30 binary16 math results for each of 65,536
input pairs, or 1,966,080 results at each optimization level. Each
operand covers every binary16 encoding once. The pairs do not cover
all combinations. The same NaN normalization applies to both widths.

[The bfloat16 probe](../tools/test-aarch64-bfloat.py) checks all 65,536
bit patterns of `core::num::f16b` on AArch64 GNU/Linux. To repeat the
check with a statically linked musl executable, install the corresponding
Rust standard library and pass `--target aarch64-unknown-linux-musl`.
The probe checks the widened `f32` bit pattern and compares each value with
zero. At optimization levels 0 and 3, the stock and Rustle backends
each build callers and libraries in all four combinations. The calls
cover Rust scalar arguments, the ninth C argument on the stack, and
homogeneous triples in floating-point registers. The linked test also
returns records of two to four `f16`, bfloat16, `f32`, `f64`, `f128` or
64- and 128-bit vector fields. Each build checks 2,688 returns across
21 layouts, including 48- and 64-byte results passed in registers.

The [ELF register probe](../tools/test-aarch64-elf-registers.py) runs
object code in Unicorn at O0 and O3 for AArch64 Linux with glibc,
musl or OHOS, Android, FreeBSD, NetBSD, OpenBSD, Fuchsia and
`aarch64-unknown-none`. It also covers KMC SOLID, Switch freestanding,
OpenEmbedded GNU/Linux, HelenOS, illumos, L4Re uClibc, Managarm mlibc,
Redox, Trusty, VxWorks and four QNX triples (`nto-qnx700`, `nto-qnx710`, `nto-qnx710_iosock`
and `qnx`). The probe runs functions extracted from object files.
It does not exercise an OS runtime or verify target system libraries.
It checks the raw bits in the argument and return registers, rotates
a homogeneous triple and reads the ninth argument from the stack.
It also checks the Rust ABI for 15 narrow integer and pointer SIMD types.
On vectors narrower than one D register, the probe sets padding bits
to expose reads that take lane data from the wrong bit positions.
For `aarch64-unknown-none-softfloat` it checks integer-register and
stack bfloat16 calls, including a packed triple. The probe still
requires a diagnostic for C vector arguments without NEON.

The [Mach-O and COFF probe](../tools/test-aarch64-coff-macho-registers.py)
runs the same register checks on ten AArch64 Apple targets, including
iOS, Mac Catalyst and the simulators, and on Windows MSVC, GNU-LLVM
and UWP MSVC. It reads the eleventh argument to check consecutive
stack slots. The bfloat16 stride is two bytes on Apple platforms and
eight bytes on Windows. A one-lane binary16 vector has the same stride.
Two binary16 lanes or a single binary32 lane take eight bytes on both
platforms, just like the narrow integer vectors. The floating-point
vector tests cover both Rust and C calling conventions.

The [three-byte SIMD probe](../tools/test-aarch64-byte-triples.py)
checks signed and unsigned three-lane byte vectors under both Rust and
C calling conventions on AArch64 GNU/Linux, macOS and Windows MSVC.
For `#[repr(simd)]`, the pinned LLVM backend passes and returns three
separate 32-bit integer values. The fourth byte of the in-memory layout
is padding. The probe rotates the lanes, reads a trailing integer and
checks the packed representation separately. Variadic C calls name
the vector and use `va_arg` to read the trailing integer. Prefixes of
zero or four through nine integers place the vector before, across or
after the register boundary. Each target runs 336 LLVM controls and
672 mixed calls at O0 and again at O3. Windows callers still reject
unnamed padded byte triples.

### Binary128 arithmetic on x86-64 MinGW

[The PE64 probe](../tools/test-mingw-f128.py) rebuilds `core` and
`compiler_builtins` with Rustle's unoptimized development profile for
`x86_64-pc-windows-gnu`. It traces seven binary128 helpers in Unicorn.
The 23 cases include narrowing at a tie, a subnormal, signed zero,
cancellation after multiplication and a fused result whose intermediate
product would overflow. The binary128 arguments are indirect and the
caller supplies the return buffer.

Eight additional checked products exercise `__rust_u128_mulo`.
Windows returns the low 128 bits in XMM0. The probe checks the overflow
flag separately and verifies that the adjacent bytes remain unchanged.

Pass the compiler and plugin paths and, if needed, `--ucrt` with the
path to MinGW's `libucrt.a`. The linker uses the import library for
unrelated binary32 and binary64 math references retained in the same
COFF members. The emulator loads no Windows DLLs. This covers the
binary128 helpers and their callers independently of OS startup.


### Windows ARM64 integer helpers and assembly

For Windows ARM64, compiler-generated calls to 128-bit integer helpers
use x0 and x1 for the first input, x2 and x3 for the second input and
x0 and x1 for the result. The
[integer probe](../tools/test-aarch64-windows-i128.py) uses the same
`--target` and `--builtins` arguments as the Windows outlined atomic
probe. It runs signed and unsigned division, remainder and checked
multiplication against that target's own runtime in Unicorn. It also
checks rounding for binary128 casts and saturating conversions back
to integers, including NaNs, infinities and signed zero. At O0 and O3
it checks 124 results and traces all ten Cranelift helper entries.

The [runtime rebuild](../tools/test-aarch64-windows-builtins.py)
takes the compiler and plugin paths and `--target aarch64-pc-windows-msvc`
or `--target aarch64-pc-windows-gnullvm`. It uses Cargo offline with the
pinned library sources to rebuild `core` and `compiler_builtins` and
selects Cranelift for both host build scripts and Windows target code.
The helper crate uses optimization level 3 so its build script enables
the optimized atomic paths. The host tools use the installed host sysroot.
The probe executes integer and outlined atomic callers in Unicorn,
including the atomic LSE and fallback paths.

On Linux hosts, Windows ARM64 MSVC and GNU-LLVM cross builds with the
default linker and aborting panics can assemble text with GNU AArch64
tools. The backend imports the text and symbol definitions into the
main COFF object. It translates aligned, zero-addend `B` and `BL` branches
to Windows branch relocations. The probe executes a Rust function in
the original codegen unit and a second Rust function in another object.
For same-object text and data definitions, it also translates zero-addend
`ADRP`, `ADD` and scaled load/store relocations. The probe checks addresses
and 8- to 128-bit loads and stores at nonzero offsets within a page.
Other relocations, assembly data sections and unsupported symbol
bindings are rejected.
Windows unwind metadata for handwritten assembly and native OS startup
remain outside this check. The
[assembly probe](../tools/test-aarch64-windows-asm.py) tests standalone
objects and archives, local and global symbols, the x18 platform
register, the x19 callee-saved register and the stack pointer.

The importer also recognizes rustc's public naked function declarations
for these targets. It preserves each function's section name, alignment,
external binding and COFF COMDAT duplicate policy. The probe executes two
separate naked functions from each standalone object and archive.
On GNU-LLVM, the runtime rebuild additionally enters `__chkstk` and checks
the exact page accesses for five stack sizes as well as preservation of
the stack pointer, x15 and x18. These checks use mapped memory in Unicorn.

### Binary128 math on AArch64 and RV64 musl

On AArch64 and RV64 Linux musl, C `long double` has the binary128 ABI.
For compiler-generated calls, Rustle uses the musl `l` suffix for
`acos`, `asin`, `atan`, `atan2`, `cos`, `cosh`, `exp`, `exp2`, `exp10`,
`ldexp`, `log`, `log2`, `log10`, `nearbyint`, `pow`, `sin`, `sinh`, `tan`
and `tanh`. Functions supplied by compiler-builtins keep their existing
names.

Run `tools/test-musl-f128.sh "$plugin" aarch64` or substitute `riscv64`.
At O0 and O3, the [probe](../tools/test-musl-f128.rs) compares all 19
scalar intrinsics and both lanes of each Rustle vector intrinsic with
the C functions. It also compares 11 Rust methods with stock Rust,
preserving signed zero and normalizing NaNs. The pinned LLVM backend
can crash compiling two-lane binary128 math at O3, so the stock control
uses scalar intrinsics only.

### Compare libm on four GNU/Linux architectures

The [libm probe](../tools/test-cross-libm.py) checks the checksum of the
published archive and compiles the library and caller directly with each
backend at optimization levels 0 and 3. It enables architecture paths and
unstable float widths. The 163 functions cover 19 for `f16`, 62 each for
`f32` and `f64`, and 20 for `f128`. The comparison preserves signed zero
and normalizes NaN payloads. It checks agreement between the backends,
without establishing the accuracy of libm itself.

The default target is AArch64 GNU/Linux.

```bash
cargo info libm@0.2.16
root=$(rustc +nightly-2026-11-13 --print sysroot)
LD_LIBRARY_PATH="$root/lib" python3 tools/test-cross-libm.py \
  "$root/bin/rustc" target/tools/librustc_codegen_cranelift.so \
  "${CARGO_HOME:-$HOME/.cargo}"/registry/cache/*/libm-0.2.16.crate
```

Select `--arch x86_64`, `--arch riscv64` or `--arch s390x` for the other
architectures. Install the matching standard library and use the GNU
cross GCC and QEMU user emulator when cross-compiling. The RV64 target
uses `riscv64gc-unknown-linux-gnu`. At level 0 all four architectures matched 4,608,000
output bytes each after NaN normalization. AArch64 and RV64 also
matched at level 3. Set `QEMU_LD_PREFIX` or the
architecture-specific override such as `QEMU_S390X_LD_PREFIX` for a
non-default guest root.

## Reproduce the object survey

Use the stock pinned compiler and a matching standalone backend in a rustup
shell. The script explicitly selects LLVM for the control and the supplied
Cranelift library for the candidate. It does not load the Cargo plugin or
exercise Quick. Each subprocess uses a separate temporary directory.

```bash
root=$(rustc +nightly-2026-11-13 --print sysroot)
LD_LIBRARY_PATH="$root/lib" python3 tools/target-matrix.py \
    "$root/bin/rustc" target/tools/librustc_codegen_cranelift.so
```

The JSON object contains a result for each target. To assert a selected
subset, repeat `--target TRIPLE` and pass `--require-match`. The wider
survey is diagnostic. It records failures, timeouts and compiler crashes
separately. A failed control takes precedence in the summary. The `observations`
map preserves each compiler's outcome even when both fail.

For a standalone compiler without the LLVM backend, add `--candidate-only`.
The target query and all compilations then explicitly select the supplied
plugin. A `backend-classified` result means the object passed the header
parser. It carries no claim of agreement with a control. This mode cannot
be used with `--require-match`.

To compare on separate hosts, record a selected set of headers on the
stock host. Transfer the resulting JSON to the candidate host and run the
second command with its matching compiler and plugin.

```bash
python3 tools/target-matrix.py "$stock" --control-only \
    --target x86_64-unknown-linux-gnu --target aarch64-unknown-linux-gnu > control.json
python3 tools/target-matrix.py "$candidate" "$plugin" --baseline control.json
```

The baseline supplies the target list and a digest of the probe source.
Both commands require every selected header to be classified. Replay
selects the plugin even for target discovery and fails on any difference.
Both offline commands check the rustc commit hash reported by the selected
backend's compiler. Missing or mismatched revisions fail before object
generation. Regenerate older reports with `--control-only`. Use a trusted
source for the baseline. Neither the revision nor the fixture digest
authenticates the file or identifies local compiler patches.

The survey on nightly-2026-11-13 after the object fixes produced
119 matching headers, 215 candidate failures and two control failures
(`amdgcn-amd-amdhsa` and `avr-none`) across 336 built-in targets.
No compiler crashed on this fixture. Both the input and the counts are
specific to this probe. It uses `no_core` and aborting panics. No target
standard library or linker is required.

The check looks for the exported name in the bytes and compares selected
ELF class, endianness, OS ABI, ABI version, machine and flags, Mach-O CPU,
subtype, platform and minimum OS version, or COFF machine. For older
Mach-O deployment targets the probe normalizes legacy minimum-version
commands and LC_BUILD_VERSION to the same platform and version. The staged compiler also runs
`tools/test-cross-objects.py` without an LLVM control. It checks explicit
expected headers and rejection of incompatible requests, including
unsupported SIMD register signatures, big-endian AArch64 signatures
and AArch64 ILP32.


The 215 candidate failures break down by first diagnostic as follows.
A target can have further problems behind that diagnostic. Resolving
target features for Cargo's platform queries lets more targets reach ISA
selection. It does not give Cranelift an instruction emitter for those targets.

| Diagnostic group | Targets |
| --- | ---: |
| Cranelift ISA unavailable | 183 |
| Target triple unrecognized | 27 |
| Required sanitizer unsupported | 1 |
| AArch64 ILP32 | 2 |
| SGX hardening unavailable | 1 |
| x86-64 x32 ABI | 1 |

The compiler rejects Fortanix SGX because it cannot provide the required
LVI mitigations. On x86-64 and s390x soft-float targets an integer
identity function can compile, but floating-point and SIMD signatures or
intermediate values can require the wrong registers. Rustle rejects
those cases. For AArch64 and RV64 see the
[scalar soft-float probes](#soft-float-scalar-operations-on-aarch64-and-rv64).
These checks do not inspect instructions inside assembly.

### x86-64 ThreadSanitizer

The `x86_64-unknown-linux-gnutsan` probe uses `--emit=obj -Cpanic=abort`.
The object imports runtime initialization, function entry and exit, and
range callbacks for explicit CLIF loads and stores. Run
`python3 tools/test-asan.py "$root/bin/rustc" "$plugin"` to check the
addresses, sizes, order and effects of a word copy at O0 and O3 using a
C callback recorder. A separate manual comparison linked both compilers'
objects with a C driver and GCC's system libtsan. The system runtime is
external to the standalone backend.

For atomics, build a scratch no_std library with the pinned Cargo,
`-Zbuild-std=core --target x86_64-unknown-linux-gnutsan` and panic=abort.
Run `python3 tools/test-tsan-atomics.py "$root/bin/rustc" "$plugin" "$build"`
where `build` is the target's debug/build directory. The test supplies
core and compiler_builtins metadata to both code generators and links
each object to a C harness with GCC's libtsan. It checks 8/16/32/64/128-bit
loads, stores, exchanges, successful and failed comparisons, bitwise
and arithmetic updates, signed and unsigned min/max at O0 and O3.
Min/max use a compare-exchange loop, including when the value stays
unchanged. The probe also exercises pointer offsets, exchange, both
fence kinds and four pthreads performing 4,096 contended increments
and min/max updates. The 128-bit cases exercise nonzero upper halves and
check the final sum and maximum under contention. The control can link
libatomic for 128-bit compare-exchange. The Rustle object must use TSan
callbacks without unresolved `__atomic_` library calls. This requires a
system runtime exporting the 128-bit callbacks. Ordering
under weak memory models and volatile accesses remain unverified.

The same target and `x86_64-unknown-linux-gnu -Zsanitizer=thread`
also accept rlibs and AOT executables with panic=abort,
`-Zexternal-clangrt` and
`-Zpre-link-arg=-Wl,--push-state,--no-as-needed,-l:libtsan.so,--pop-state`.
The executable test uses GCC with GNU ld.bfd and a no_core entry point.
It checks that libtsan is the first dynamic dependency and that neither
LLVM nor clang_rt appears among the direct dependencies. Set
`RUSTLE_TEST_SYSTEM_TSAN=1` when running test-asan.py to execute both
optimization levels on a host with a compatible shadow address range.

Run `bash tools/test-tsan-std.sh "$root" "$plugin"` on x86-64 GNU/Linux
with the pinned vendored rust-src tree. The probe rebuilds the target
standard library twice in separate directories, selecting LLVM for the
control and the supplied backend for the candidate. It verifies dynamic
runtime ordering and the atomic increment callback, then compares the
result of 4,000 increments across four scoped threads. A clean run tests
a synchronized program and does not prove detection of every data race.
For the Cargo launcher settings see [thread checks](cranelift-cli.md#optional-thread-checks).

The recorder checks Rust loads and stores around inline assembly.
Memory accesses within assembly instructions are invisible to these checks.
Implicit runtime links, unwinding, ignorelists and recovery overrides are outside this subset. Precompiled
code and calls to memory routines depend on the instrumented runtime.
The probe does not establish race detection across an entire program.

### Big-endian AArch64

For LP64 Linux GNU, Linux musl and NetBSD, the staged backend supports
aborting AOT code with the default CPU and features. It retains the
big-endian target for data, relocations and ELF metadata. The processor
fetches A64 instructions in little-endian order (BE8). The scalar ABI
accepts integers and pointers up to 64 bits, plus bfloat16, `f32` and
`f64`. A function can return one such value. Integer and FP arguments use separate
register banks. Once a bank fills, narrow integers, bfloat16 and `f32`
values in that class occupy the low bits of eight-byte stack slots. The remaining
registers in the other bank stay available.

The C ABI also accepts unpacked `#[repr(C)]` structs with contiguous
integer fields, size 1 to 16 bytes and alignment up to 8 bytes, when
rustc classifies them in 64-bit units. The final partial word occupies
the high bits of a register or stack slot. A two-word argument goes
entirely on the stack if only x7 remains. The backend rejects
other aggregate signatures, variadics, assembly, TLS accesses, SIMD
values and wider integers in the lowered IR. Memory-only vector
construction can compile when the backend stores each lane as a scalar.
Dense switches use comparisons to avoid inline jump tables.

Run `python3 tools/test-aarch64-be.py "$root/bin/rustc" "$plugin"`
with Unicorn and GNU ld.bfd. The probe runs mixed LLVM and Rustle caller
and callee pairs in both directions and a Rustle-only pair. It reads
the first two bytes of a static 64-bit integer, stores the prefix in
a 32-bit output slot and updates the original through an external
function with eight register arguments and five stack arguments. The
callee checks sign extension of narrow signed values passed on the stack.
A second call verifies the write. Additional calls check both scalar FP
return widths and exhaust the FP bank before the integer registers.
The probe checks interleaved `f32`, `f64`, `u16` and `f32` stack arguments,
plus struct argument and return order across the x7 boundary. It
includes 3-, 4- and 12-byte structs with partial words.
It runs at O0 and O3, disabling linker relaxation in the optimized run.

[The bfloat16 probe](../tools/test-aarch64-be-bfloat.py) checks all 65,536
encodings, the widening operation used by core, indirect calls and a ninth
argument on the stack. It runs at O0 and O3. This is scalar coverage.

For the BE8 GNU, musl and NetBSD targets, the fixed C ABI also accepts
unpacked `#[repr(C)]` records of one to four fields of the same type (`f16`, `f32`
or `f64`). A record that cannot fit in the remaining SIMD registers goes
entirely on the stack. A final unpaired single occupies the first four
bytes of its word, unlike a standalone scalar spill.

Run `python3 tools/test-aarch64-be-hfa.py RUSTC PLUGIN` for Rustle alone.
Add `--compare` for the stock control and calls in both directions.
The probe tests 120 signatures at O0 and O3 per target, checking field
order, the trailing scalar, signaling NaN bits, signed zero and subnormal
values. The three-target comparison passed 2,880 calls including the
720 stock controls. This does not cover variadic records or the strict
BE8 Hermit and bare-metal soft-float ABIs.

The Linux GNU and musl targets use outlined atomics by default for
1-, 2-, 4- and 8-byte operations. Use `-Ctarget-feature=-outline-atomics`
for freestanding code without those runtime symbols. Both targets also
accept explicit `+outline-atomics`. The backend rejects 128-bit atomics.
Run `python3 tools/test-aarch64-be-outline.py "$root/bin/rustc" "$plugin" "$archive"`
with a big-endian GNU/Linux `libcompiler_builtins-*.rlib` providing the
runtime helpers and `__rust_enable_lse`. The probe exercises 96 symbols
against that same archive under Unicorn on Cortex-A53 and MAX, checks
inline operation with dispatch disabled and rejects 15 unsupported 128-bit
intrinsics. This verifies the helper ABI. It does not build a native BE8
sysroot or test OS startup.

Big-endian Hermit and bare-metal soft-float can carry scalar bfloat16
bits through FP and integer registers respectively. Both support the
binary32 widening result. The bare-metal target still rejects binary32
arguments. Both reject binary64 and aggregate signatures. The probe checks
the bare-metal object for FP register use in addition to executing it.
The targets require strict alignment. Loads and stores through ordinary
pointers use bytes because the lowered IR may have lost the alignment of
packed fields. A wider stack access requires a direct stack slot address
and proof that the access is naturally aligned and in bounds.
The linked probe uses the same register boundary with byte reads and
writes to the high byte of the 64-bit initializer on those two targets.

Run `python3 tools/test-aarch64-soft-count.py "$root/bin/rustc" "$plugin"`
with Unicorn to check population counts at O0 and O3. The test scans
each function for FP and AdvSIMD instructions and checks results with
nonzero upper register bits on narrow inputs.

### AArch64 PAuth test target

`aarch64-unknown-linux-pauthtest` supports direct AOT calls with aborting
panics, the default CPU, target features and relocation model. The backend
signs return addresses with the B key. It rejects function address
materialization, indirect calls and tail transfers. This is partial ABI
coverage and does not support general authenticated function pointers.

Run `python3 tools/test-aarch64-pauth.py "$root/bin/rustc" "$plugin"`
with pyelftools, GNU AArch64 binutils and QEMU. The probe compares the
ELF property note and ARM attributes with LLVM and checks the B-key
unwind marker, direct call relocation and signing instructions.
GNU ld 2.44 fails to merge the property even on stock objects. For the
eight freestanding QEMU executions at O0 and O3 the test removes the note
from copies and verifies the executable sections remain byte-identical.
Those runs do not establish full PAuth linking or runtime support.

### Fuchsia return addresses

`tools/test-aarch64-fuchsia-shadow.py` runs nested calls on AArch64 and
RV64 with Rustle and LLVM objects in each caller and callee position at
O0 and O3. It checks the protected return addresses, nesting depth, result
and restoration of x18 or gp. These tests use freestanding objects and
a Linux exit syscall under QEMU. They do not exercise a Fuchsia runtime.
The supported configuration uses aborting panics and the default shadow
call stack without sanitizer recovery or ignore lists.

For AArch64 Fuchsia, the [register probe](../tools/test-aarch64-elf-registers.py)
also checks bfloat16 and 15 short SIMD types in registers and stack
slots at O0 and O3. The [aggregate probe](../tools/test-aarch64-va-hfa.py)
runs mixed variadic calls with floating-point and vector aggregates.
At callee entry it checks the saved return address or an intact link
register for tail transfers. It also checks restoration of x18 on
return. These checks use Unicorn with an explicitly allocated shadow stack.

### Conditional compilation

The staged probes check the Haswell Mach-O subtype separately from the
generic Darwin x86-64 subtype. They also exercise CPU defaults, explicit
feature overrides and mandatory ABI checks. A matching header alone does
not imply matching `cfg(target_feature)`. In particular, AArch64 only
exposes a subset of the features supported by the stock compiler. The
Windows GNU backend still withholds reliable f128 support.

### Resuming after a breakpoint on GNU/Linux

The [breakpoint probe](../tools/probe-cross-breakpoint.py) installs a
SIGTRAP handler in the test executable. It checks that
`core::arch::breakpoint` and `core::process::resumable_breakpoint` trap
and then return the original 64-bit argument. With
`-Zforce-intrinsic-fallback=yes`, only the first function traps. The
second uses the empty Rust body. The observer advances the saved PC
on AArch64 and RV64. On x86-64 the CPU already reports the next PC.

```sh
python3 tools/probe-cross-breakpoint.py "$root/bin/rustc" "$plugin" \
    x86_64-unknown-linux-gnu aarch64-unknown-linux-gnu riscv64gc-unknown-linux-gnu
```

This test uses only the supplied backend. The pinned stock compiler
reports an internal error in its nullary intrinsic check when compiling
this fixture at level 0 on x86-64.

### Linux panic unwinding on AArch64 and RV64

Run `tools/test-cross-unwind.sh "$plugin" aarch64` or substitute `riscv64`.
Install the corresponding GNU Linux rustup target, cross GCC, glibc and
QEMU user emulator. Both LLVM and the patched Cranelift backend compile
the same fixture at optimization levels 0 and 3 against the distributed
target standard library. The test checks a panic payload and 13 drops
through recursive calls, then a second payload and four more drops when
joining a panicking thread. The same fixture checks cancellation and panic
in a nested future behind a trait object, then verifies that unwinding
out of a scoped thread restores the partially filtered `Vec` after a
panic in `retain_mut`. Pass `musl` as the third argument to run these and
the variadic tests below against a static musl executable. Install the
matching musl target library for this mode.

The same command also checks `extern "C-unwind"` variadic calls across
crates. Each backend takes both the caller and callee roles at levels
0 and 3. The callee reads nine arguments with seven, one or zero free
integer argument registers, then panics. The caller checks the payload
and the order in which both frames run their destructors. The RV64
cases exercise the 80-byte register save adapter and the direct path
that takes all variable arguments from the stack.

### Rustle-only ABI checks on ARM64 and RV64

Run `python3 tools/test-cross-self-abi.py "$root/bin/rustc" "$plugin"`
with Unicorn, pyelftools and GNU RISC-V binutils. The probe compiles
both sides of fixed and variadic C calls with the supplied backend for
AArch64 and RV64GC Linux, using both GNU and musl target triples. It
compares results with fixture values and checks stack discipline. This
probe does not invoke the LLVM backend or LLVM command-line tools.
Mixed-compiler checks below additionally compare ABI choices against
an independent compiler.

### AArch64 C calls

With seven integer argument registers occupied, a two-register C
aggregate or a u128 must spill as a unit. The trailing integer also goes
on the stack. The standalone probes compare both sides of this boundary
with the pinned stock compiler. The probes read ELF, Mach-O and COFF
symbols directly. Each executable range must have a whole number of
AArch64 instructions and no unresolved relocations. The first probe
uses GNU AArch64 objdump on the extracted bytes. The comparison
compiler stays separate from the LLVM-free runtime audit.

```bash
root=$(rustc +nightly-2026-11-13 --print sysroot)
export LD_LIBRARY_PATH="$root/lib"
plugin=target/tools/librustc_codegen_cranelift.so
# In a Python virtual environment with GNU AArch64 binutils on PATH
python3 -m pip install unicorn==2.1.4 pyelftools==0.33
python3 tools/test-aarch64-args.py "$root/bin/rustc" "$plugin"
python3 tools/test-aarch64-interop.py "$root/bin/rustc" "$plugin"
python3 tools/test-aarch64-mixed.py "$root/bin/rustc" "$plugin"
python3 tools/test-aarch64-byte-triples.py "$root/bin/rustc" "$plugin"
python3 tools/test-aarch64-sret.py "$root/bin/rustc" "$plugin"
python3 tools/test-aarch64-hfa-half.py "$root/bin/rustc" "$plugin"
python3 tools/test-aarch64-varargs.py "$root/bin/rustc" "$plugin"
python3 tools/test-aarch64-valist.py "$root/bin/rustc" "$plugin"
python3 tools/test-aarch64-va-wide.py "$root/bin/rustc" "$plugin"
python3 tools/test-aarch64-va-quad.py "$root/bin/rustc" "$plugin"
python3 tools/test-aarch64-va-half.py "$root/bin/rustc" "$plugin"
python3 tools/test-aarch64-va-hfa.py "$root/bin/rustc" "$plugin"
python3 tools/test-aarch64-va-simd.py "$root/bin/rustc" "$plugin"
python3 tools/test-aarch64-va-gnu.py "$root/bin/rustc" "$plugin"
python3 tools/test-aarch64-va-hfa-cross.py "$root/bin/rustc" "$plugin"
python3 tools/test-aarch64-va-forward.py "$root/bin/rustc" "$plugin"
# GNU AArch64 binutils must be on PATH for the linked atomic probe.
rustup target add --toolchain nightly-2026-11-13 aarch64-unknown-linux-gnu
python3 tools/test-aarch64-atomic.py "$root/bin/rustc" "$plugin"
python3 tools/test-aarch64-cas.py "$root/bin/rustc" "$plugin"
python3 tools/test-cross-cargo.py "$root/bin/rustc" "$plugin" aarch64
```

The first probe traces the trailing argument in 27 Linux, Darwin and
Windows disassembly comparisons. The second executes 400 mixed-compiler
Linux ELF calls in both directions at optimization levels 0 and 3.
It covers integer arguments and homogeneous aggregates of two to four
f32 or f64 fields. It checks the last field or trailing argument and the
restored stack pointer. The first two probes omit variadic calls, system libraries, dynamic
linking and native hardware. Windows ARM64 external calls have a separate
COFF object emission check with no execution coverage.

The third probe executes 5,400 mixed integer and floating-point calls
from Linux, Darwin and Windows objects under Unicorn. The comparison
includes small integer records and NaN payload bits. These fixtures use indirect calls between
relocation-free code fragments, so they do not test the platform linker.

The fourth probe checks 1,536 calls with a hidden return pointer in x8.
Each platform contributes 512 calls. They combine ordinary and over-aligned
indirect records with 16-byte arguments and different integer prefixes.

The fixed record probe checks ordinary C calls on AArch64 GNU/Linux,
Darwin and Windows MSVC. It passes two consecutive homogeneous records
of two, three or four fields between a prefix of zero or four to nine
arguments and a final argument. Field types are `f16`, bfloat16, `f128`
and two- or four-lane vectors of `u32`. If a record no longer fits in
the FP registers, the entire record goes on the stack. Each platform
also checks explicitly aligned records with no padding. These include
binary16 and bfloat16 records aligned to 4 or 8 bytes, 64-bit vector
records aligned to 16 or 32 bytes, and binary128 or 128-bit vector
records aligned to 32 or 64 bytes. Packed records use the same member
slots when their alignment drops to one byte. Each platform runs
1,447 LLVM controls and 2,894 mixed calls at each Rustle level,
O0 and O3. For 128-bit fields, the probe uses LLVM O3 at both levels
because LLVM O0 emits external `memcpy` calls for large records.
The emulator runs only relocation-free function bodies.

The varargs and valist probes compare 54 scalar variadic call sites and
1,494 mixed-compiler calls into variadic definitions on Linux, Darwin
and Windows. There are also 747 LLVM-only controls. The fixtures read
i32, u64 and f64 values across register and stack boundaries. The wide
probe adds 396 argument layouts for integer records, indirect records
and 128-bit integers, with 924 mixed-compiler round trips and 462
controls. Reading aggregates directly through va_arg remains untested.

On macOS and the iOS simulator the half- and quad-precision probe checks
named `f16`, bfloat16 and `f128` arguments on either side of the
eight-register limit.
It follows them with two doubles and an intervening integer through
`va_arg`. Darwin widens standalone unnamed `f16` and bfloat16 arguments
to `f64`. The probe checks both the resulting double and the following
integer, including signed zeros, subnormals, infinities and NaNs.
Each target runs 432 mixed calls and 216 LLVM controls. Set
`RUSTLE_CHECK_ALL_HALF_BITS=1` when running the [half probe](../tools/test-aarch64-va-half.py)
to check all 65,536 encodings of each half type on the macOS target.
This optional sweep examines the outgoing argument slots before entry
to the variadic function.

On Windows ARM64 the same probe checks up to eleven named scalar
`f128` arguments. The first eight use q0 through q7. Integers and
doubles use a separate register bank. Once x0 through x7 are occupied,
further named quads can spill to aligned stack slots before the unnamed
arguments. A spill while general-purpose registers remain free can
interrupt the contiguous list read by `va_arg`. Rustle rejects that
case, unnamed quads and variadic calls with half or bfloat16 parameters.
MSVC, GNU-LLVM and UWP MSVC each run 132 LLVM controls and 264 mixed
calls. Unsupported signatures produce a diagnostic and no object file.

The Windows ARM64 variadic SIMD probe checks 64- and 128-bit named
vectors on those three targets. It includes integer lanes of every
width from 8 to 64 bits, plus binary16, binary32 and binary64 lanes.
It also covers twelve narrower integer vector shapes. One, two or
four lanes share a single 64-bit register, with each lane extended
separately. Two binary16 lanes or a single binary32 lane occupy the
low 32 bits of a SIMD register. A one-lane `f128` vector shares the
same eight SIMD registers as scalar quads and short vectors. One-lane
`i128` and `u128` vectors use a pair of general-purpose registers or a
16-byte stack slot. The probe also places nine through eleven named
vectors after eight through ten integers, including an odd number of
stack words before a 16-byte vector. Each target runs 867 LLVM controls
and 1,734 mixed calls at O0 and again at O3. Rustle rejects unnamed
vectors and SIMD spills with general-purpose registers still free.
The [spill probe](../tools/test-aarch64-va-spill.py) places pairs of
`u64`, `f32` or `f64` fields and scalar `u128` parameters on either side
of the ninth named vector. It checks the last record field, the spilled
vector and two unnamed arguments with 192 LLVM controls and 384 mixed
calls per target.

Those Windows targets also accept named homogeneous records of one
to four quads or short vectors. When all integer argument registers
are occupied, a record that would cross v7 spills as a unit. This
keeps the following unnamed values contiguous for `va_arg`. Unpadded
packed and explicitly aligned records use the same stack slots as
their naturally aligned counterparts. The [record probe](../tools/test-aarch64-va-hfa.py)
runs 870 LLVM controls and 1,740 mixed calls per target. It also checks
transparent wrappers around quads and vectors, including single-lane
integer and floating-point vectors. Unnamed quad and vector records
remain unsupported.

The quad-precision probe uses thirteen AArch64 targets. It checks
named f16, f64 and f128 arguments followed by variadic values, including
f128 across the register and stack boundary. Linux GNU, Linux musl,
macOS and the iOS simulator each run 612 mixed calls and 306 LLVM
controls. Darwin aligns each unnamed scalar quad to a 16-byte slot
on the stack, like an unnamed `u128`. Nine further
targets each run 136 mixed calls and 68 controls. The homogeneous
floating-point aggregate probe tests named records of one to four
`f16` or bfloat16 fields before unnamed double and integer arguments
on Linux GNU, Linux musl, FreeBSD, macOS and the iOS simulator. Each
target runs 576 mixed calls and 288 controls. GNU and FreeBSD repeat those counts
for `f32` and `f64` records. All five targets add 288 mixed
calls and 144 controls for named `f128` records. These cases check
16-byte record alignment after an integer spill as well as the
position of subsequent arguments. The same five targets each run
576 mixed calls and 288 controls for named records of 64- or 128-bit
vectors. The scalar prefix tests spilling the vector record as a unit.
The variadic receivers read a double and an integer with `va_arg`.
These probes execute under emulation.

On Darwin, senders also support unnamed 64- and 128-bit short vectors
and records of one to four short vectors or quads. The probe includes
unpadded packed and explicitly aligned records as well as naturally
aligned ones, plus aligned pairs of doubles and groups of four singles.
It also covers one-lane single, double and quad vectors, a transparent
wrapper around the quad vector and two-lane half vectors.
A standalone 128-bit vector takes a 16-byte-aligned stack slot, while
an unnamed homogeneous record starts at the next 8-byte word. An
unnamed record with one to four binary16 members occupies one word,
with only the low bits corresponding to actual fields checked. The
[Darwin vector probe](../tools/test-aarch64-va-vector.py) reads
1,440 incoming stack words per backend on both macOS and the iOS
simulator. It uses a machine-code receiver because the pinned
`va_arg` intrinsic accepts scalar types only.

Run `python3 tools/test-aarch64-darwin-stack.py "$root/bin/rustc" "$plugin"`
to check the same argument slots without a reference backend. This
[standalone probe](../tools/test-aarch64-darwin-stack.py) also checks
both complete half-precision input sets on macOS and 216 stack words
on each of the remaining eight supported Darwin targets. It requires
Unicorn and pyelftools. It reads the generated objects directly.

On the ELF register targets above, except for the standard GNU/Linux
and musl Linux triples covered by the C receiver, the
[record probe](../tools/test-aarch64-va-hfa.py) also passes unnamed
short vectors and records with one to four half,
quad or vector fields. A typed receiver checks the record fields,
then reads the next double and integer using `va_arg`. Each target
runs 376 LLVM controls and 752 mixed calls, including cases where
the record cannot fit in the remaining SIMD registers. On Trusty and
VxWorks, the mixed calls additionally verify the platform register x18
at receiver entry and after return.

The variadic SIMD probe checks named 64- and 128-bit vectors on
GNU/Linux, musl Linux, FreeBSD, macOS and the iOS simulator. It reads
the final vector and two unnamed scalars. With eight and nine named
vectors, it checks signed and unsigned 8-, 16-, 32- and 64-bit lanes
and `f16`, `f32`, `f64` and `f128` lanes. It also checks one, seven and ten
named vectors of `u8`, `u32` and `f32`. A further 126 controls check
one `f32` lane and one or two `f16` lanes, with seven through thirteen
named vectors. For one-lane `i128` and `u128` vectors, the probe checks
both 64-bit halves and the next unnamed word after zero through ten
integer parameters. Each target runs 576 LLVM controls and 1,152 mixed
calls at each of O0 and O3.

The same five targets also check 16-byte-aligned records without
padding. The fields are four `f32` values,
two or four `f64` values, or two or four 64-bit vectors of `u32`.
Explicit alignment does not change the field width. If only v7 remains,
the whole record goes on the stack. Each target runs 416 additional
LLVM controls and 832 mixed calls across ordinary and variadic functions.
For named records aligned to 4, 8, 32 or 64 bytes, each target adds 152
controls and 304 mixed calls. The named record follows either seven
or nine floating-point arguments, so it cannot fit in registers.
Packed named records of two to four binary16, bfloat16, binary128 or
vector members add 150 controls and 300 mixed calls per target.
For packed binary128 and 128-bit vector records, Rustle follows the
pinned Rust compiler. GCC 14.2 expects a different stack offset for
these records after an odd number of eight-byte spills.

The GNU C receiver on GNU/Linux and musl Linux uses `va_arg` to read the
same aligned records, unnamed vectors of the widths and lane types above,
and records of one to four `f16`, `f128` or vector fields. It compares
the raw bytes and the following double and integer. LLVM and Rustle
each compile 628 direct calls per target at O0 and O3, including
explicitly aligned binary16, binary64, binary128 and vector records.
Packed binary16 and 64-bit vector records are also covered. Packed
binary128 and 128-bit vector records remain unsupported as unnamed
arguments because GCC and LLVM disagree on stack alignment.
Seven nested binary16 layouts cover C structs, arrays and transparent
wrappers. The compiler checks that every member is binary16 before
allowing an unnamed argument. Nested bfloat16 records are rejected.
Another 130 calls forward vectors and records through Rust.
The C receiver reads both a clone of the Rust `VaList` and the original
because Rust's `VaArgSafe` excludes these types. Unnamed bfloat16 records
remain unsupported. In a GNU/Linux call with one named integer followed
by a record of two bfloat16 fields, GCC 14.2 packed both fields into
`w1`. The pinned Rust LLVM backend used the low 16 bits of `v0` and
`v1`. A GNU C receiver using `va_arg` consequently read the wrong
record and subsequent scalar values.

Run `tools/test-aarch64-va-gnu.py` with
`--target aarch64-unknown-linux-musl` to link the C receiver against
the Rust sysroot's musl library using GNU ld.bfd. The test confirms
that the resulting executable has no ELF interpreter and runs it
without a guest library path.

Only the C receiver for vector records uses GCC defaults. At
O2, GCC 14.2 returned incorrect fields in eight C-to-C control cases.
They passed at O0 and at O2 with `-fno-strict-aliasing`.

The cross-platform HFA probe checks named and unnamed records of
one to four f32 or f64 fields. It compares every field's NaN payload
and both a floating-point and integer tail with LLVM. Linux GNU and
musl each exercise 1,152 mixed-compiler calls, Darwin exercises 720
and Windows exercises 1,008. Each receiver names the record and reads
scalar tails through va_arg. The test checks 16-byte stack alignment
on entry and stack restoration on return.

On Windows ARM64, a variadic definition saves unused argument registers
immediately below the incoming stack arguments. This lets a callback
advance the same va_list across the register boundary. The forwarding
probe verifies the initial cursor, the value read after the callback,
and restoration of the stack and frame pointers in 400 calls. These
include 100 LLVM controls and 100 Rustle-only calls. No probe exercises
the Windows OS unwinder or links a Windows runtime.

For Windows ARM64, `tools/test-aarch64-unwind.py` reads COFF runtime
function entries at optimization levels 0 and 3. It decodes Rustle's
`.pdata` relocations and `.xdata` unwind operations directly and checks
prologue and epilogue boundaries against the machine instructions. The
21 fixtures include 10 buffers of 512 to 131104 bytes. For these frames
the probe steps through page probes and stack adjustments in Unicorn,
then checks that decoded unwind operations recover the incoming registers
and stack pointer at each instruction boundary. Bodies of 1 MiB or larger
still require multiple records and are omitted.

On 64-bit little-endian AArch64, the Cranelift 0.137 and 0.135 emitters lower
128-bit compare-exchange directly in the function. Baseline ARMv8 uses
LDAXP/STLXP and validates the loaded pair on mismatch. With LSE it uses
CASPAL. The standalone test runs both forms in Unicorn on Linux ELF,
Darwin Mach-O and Windows COFF code. For each compiler and target it
checks the old pair, the final value and the preserved registers on a
match and three mismatches. It does not exercise a Darwin or Windows OS.
The Linux linked test also checks a carry into the upper word.
The Linux execution suite also checks all 16,384
updates from four threads mixing fetch-add and compare-exchange at both
optimization levels. It runs both Rustle's inline operations and the
staged compiler-builtins CAS16 fallback. On a mismatch the fallback uses
STXP to validate the observed pair and retries if another writer intervened.
The patch is confined to the private source copies for the rebuilt sysroot
and portable Cargo build-std. The nightly runtime is unchanged. The test
checks for torn reads and lost updates without proving every ordering
guarantee. The 0.135 port uses the same instruction sequence with a
different register representation. Its isolated emitter and the Ohm
compiler-builtins fallback are tested separately from the complete
Ohm driver build.

### ARM64 and RV64 instrumentation

On AArch64 GNU/Linux, `tools/test-arm-instrumentation.py` checks coverage
counts for a function called 500 times, native trace callbacks for each
entry and return, and two opposing training workloads. It also checks
flat text samples that favor opposite branches. For both profile formats it inspects
the branch instruction and reruns both paths in each profile-guided
executable. It runs natively or with the GNU cross toolchain and QEMU.

The [RV64 profiling probe](../tools/test-riscv64-profile.py) applies
the same coverage, native trace and layout checks to RV64GC GNU/Linux.
It verifies that the cold edge uses `blez` after positive training and
`bgtz` after negative training. Native trace callbacks use
`--cfg=rustle_native_trace`. This test does not require XRay sleds.
The Rustle CLI checks for `(rustle-rv64-cov-v1)`, `(rustle-rv64-pgo-v1)`
or `(rustle-rv64-samples-v1)` for RV64 coverage, training or profile use,
and sample input, respectively.

The separate `tools/test-aarch64-xray.py` probe checks ELF v2 XRay
entry, return and tail sleds in four modes, including a combined run
with GNU mcount. It checks compact and timed traces, GNU build IDs,
register and stack arguments and a large indirect result. Under QEMU the probe supplies a guest task
directory because procfs also lists emulator threads. It also checks
rejection of a second task. Native runs use the real procfs.
`tools/test-aarch64-mcount.py` checks call counts and exclusions with
glibc and GNU gprof at optimization levels 0 and 3.

The ARM64 patchable entry probe (`tools/test-aarch64-patchable-entry.py`)
checks instruction counts, custom sections, per-function overrides,
linker garbage collection and unwind records. A separate panic test
confirms cleanup across the padded function. The function section probe
checks `#[link_section]` with shared code sections, explicitly aligned
functions and patch records. `tools/test-aarch64-stack-sizes.py` compares
linked stack metadata with stack pointer changes in large frames and
tail calls that require extra stack arguments. It checks linker garbage
collection with and without entry padding.

`tools/test-aarch64-stack-protector.py` checks stack guards at normal,
direct tail and indirect tail exits. It links C callers against the Rust
object with glibc in PIE and static builds, and checks the diagnostic on
an unsupported FreeBSD target.

For both AArch64 and RV64GC Linux, `tools/test-cross-musl-models.py`
uses the pinned self-contained musl libraries and explicit
`-Ctarget-feature=+crt-static`. It checks the stack guard and failure
symbols, the relocations for an external data reference in PIC, PIE
and static code, and the advertised code and relocation models. The
static cases cover small and large models on ARM64 and small and
medium on RV64. Each executable runs under QEMU when cross-compiled.
The probe rejects dynamic loaders and shared library dependencies.

`tools/test-aarch64-tail.py` runs 400,000 recursive transfers each for
Rust and C calling conventions. It checks stack argument reordering,
indirect branches, a large return via x8 and a floating-point pair.
The optimized run also enables stack guards.

`tools/test-aarch64-emit-asm.py` reassembles GNU listings and links them
to C callers. It checks code and data mapping around an inline literal
pool, TLS accesses, DWARF and stack-size records.

`tools/test-aarch64-dwarf.py` checks GNU zlib and zstd compression, the
machine type of unpacked debug units, and packed unit indexes. The
fixture executes linked binaries for DWARF 2 through 5, using both
`split` and `single` output. Pass `--musl` to run both AArch64 and RV64GC
with static musl. The combined object test also checks stack-size
records and patchable function entries after assembly round-tripping.

`tools/test-emutls.py` takes the optional target
`aarch64-unknown-linux-gnu` or `riscv64gc-unknown-linux-gnu` to run
libgcc emulated TLS checks natively or under QEMU. It verifies per-thread storage across C, Rust rlibs and
shared libraries, including imported and weak definitions, reassembled
objects and deferred links with `-Zno-link` and `-Zlink-only`.

`tools/test-aarch64-relocation.py` checks GNU model queries and executes
PIC, PIE and static objects before and after GNU assembly round trips.
It places a large-model data section at virtual address `0x140000000`.

`tools/test-available.py` accepts the same two GNU targets. It calls an
optional weak function with and without a provider, across threads,
using both an ordinary pointer cell and all five TLS models. A direct call to the same provider
in the same codegen unit checks that the weak import is classified as a
function. The [RV64 runner](../tools/test-riscv64-emutls.py) runs both probes.

`tools/test-aarch64-instrumentation.py` checks retag observer traces,
OpenMP launches with a C test runtime, and forward and reverse autodiff.
It checks registration and mapping without using a GPU.

`tools/test-aarch64-lto.py` links a Rust archive with LTO disabled,
then with ThinLTO and fat LTO. It checks which symbols remain in the
executable, rejects an archive for the wrong architecture, and runs
a C caller against a merged object containing global assembly.

### ARM64 and RV64 feature queries

On hard-float AArch64 and RV64, `--print=target-features` distinguishes
Rust cfg features from options that also set a Cranelift ISA flag.
Use `--print=cfg` to see which features are enabled. The
[AArch64 probe](../tools/test-aarch64-feature-list.py) checks the 18
features below plus `crt-static`. The
[RV64 probe](../tools/test-riscv64-feature-list.py) compares names against
the pinned compiler's Rust feature list and checks all twelve mapped
settings with explicit toggles. A cfg entry alone does not establish
instruction selection or intrinsic support.

### AArch64 CPU selection

The pinned compiler supplies 87 accepted names including three Apple
aliases. The standalone check compared the mapped cfg features for
each. The table covers neon, aes, sha2, sha3, crc, lse, fp16, dotprod,
rdm, i8mm, fcma, fhm, frintts, jsconv, faminmax, bf16, lut and fp8.
Enabling `+fp8` also enables bf16, faminmax and lut. These checks
cover the listed cfg values but do not establish equivalent CPU
tuning or instruction selection. Run `python3 tools/generate-cpu-presets.py
--check` with the stock pinned toolchain to verify the table. The staged
backend uses the packaged data and never queries the control.

### Local Cargo comparisons

Use a trusted workspace with a lockfile and cached dependencies. The
runner executes its build scripts and tests. Use a shell without custom
compiler, wrapper or backend overrides. The stock and Rustle invocations
use separate temporary output directories.

```bash
python3 tools/compare-local-tests.py . --lib
python3 tools/compare-local-tests.py . --doc --filter example
```

The comparison keeps suite boundaries, duplicate test names and filtered
counts. The summary omits names and paths. Matching failures, empty runs
and incomplete output all return nonzero. Rustle traces must report
Cranelift with LLVM disabled. This check does not audit runtime libraries
or prove that every dependency was compiled without LLVM.

### RV64 CPU selection

On RV64GC Linux with glibc or musl, the [CPU probe](../tools/test-riscv64-cpu.py)
compares all 37 RV64 CPU presets with the pinned compiler for 55 cfg flags.
These include all 51 RISC-V target features declared stable in the pinned
compiler, plus `zfa`, `zfh`, `zfhmin` and `zmmul`. The comparison covers
CPU defaults and selected overrides. It does not establish instruction
support for every feature. The target specification supplies the baseline
features and the CPU presets add optional features.
Ten optional features map to ISA settings (`zba`, `zbb`, `zbc`, `zbkb`, `zbs`, `zcb`, `zfa`,
`zfh`, `zfhmin`, `zicond`). The aggregate `b` flag, register lookup
extension `zbkx`, hints `zihintntl` and `zihintpause`, and cache block
extensions `zicbom`, `zicbop` and `zicboz` have no independent Cranelift
switch. The probe checks instruction encodings for `cbo.clean`,
`prefetch.r` and `cbo.zero` with function-local, CPU and global feature
selection. It does not execute these instructions, since cache block
size and user-mode access depend on the system.
The probe executes cfg-selected code for `sifive-p450`, `sifive-s76`,
`syntacore-scr7` and explicit feature disables. CPU defaults omit vector
extensions. The standalone object test checks
`clz` with `generic-rv64`, `sifive-p550` and explicit overrides.

The [RV64 bit operation probe](../tools/test-riscv64-zb.py) checks
`orc_b`, `clmul`, `clmulh`, `clmulr`, `xperm4` and `xperm8` from
`core::arch::riscv64` over 512 input pairs at
optimization levels 0 and 3. The backend emits a leaf routine for
each requested instruction and limits the ISA directive to the routine.
Callers must ensure the CPU implements the operations they use.
The probe runs with both function-local and global feature selection,
then rejects a mismatched argument and result width. The assembly checks
also cover `clmul` and `clmulh` with only the `zbkc` extension enabled
for these instructions.

The [RV64 scalar stdarch probe](../tools/test-riscv64-scalar.py)
compares 32-bit and 64-bit instruction results from the pinned compiler
and Rustle for 19 wrappers in `core::arch::riscv64`. The probe covers
all four SM4 byte selectors, including calls with different selectors
in a single codegen unit. The backend keeps the selector in the
instruction and rejects missing, nonconstant or out-of-range values.
The test runs under QEMU at optimization levels 0 and 3 with local and
global ISA selection. Pass `--target riscv64gc-unknown-linux-musl` to run
the same comparisons in static musl executables.

The [RV64 vector assembly probe](../tools/test-riscv64-vector-asm.py)
runs integer inputs through a vector register with `v`, `zve64x` and
`zve32x` under QEMU. It checks single- and double-precision additions
with `zve32f`, `zve64f` and `zve64d`, including signed zero and infinity.
It compares function-local `#[target_feature]` and
module-level `-Ctarget-feature` assembly, including a declared vector
register clobber and the sign extension of a 32-bit result. This covers
explicit assembly only. CPU presets still omit vector features and
the test makes no assumption about automatic vectorization or the
vector calling convention.

The [LP64D half probe](../tools/probe-riscv64-half.py) links a
`no_core` provider into a Rust caller compiled with the same backend.
It checks 22 operations on `f16`, including sign changes on signaling
NaNs, signed zero in minimum and maximum, halfway rounding and a fused
multiply-add with a nonzero residual. Both optimization levels 0 and 3
run under QEMU with GNU or static musl libraries.

```sh
for target in riscv64gc-unknown-linux-gnu riscv64gc-unknown-linux-musl; do
    python3 tools/probe-riscv64-half.py "$root/bin/rustc" "$plugin" "$target"
done
```

The [integer powers probe](../tools/probe-cross-powi.py) links a
freestanding `powi` provider to a Rust caller. It checks all four scalar
float widths with signed 32-bit exponents, including negative powers,
the minimum and maximum exponents, odd exponents above 2²⁴ and signed
zero. The same probe accepts ARM64 and RV64 Linux GNU and musl targets
and native x86-64 Linux GNU.

```sh
python3 tools/probe-cross-powi.py "$root/bin/rustc" "$plugin" riscv64gc-unknown-linux-gnu
```

For integer-register LP64, `tools/test-riscv64-lp64.py` runs RV64IM and
RV64IMAC bare-metal objects and RV64IMAC NuttX objects on a QEMU
SiFive E51 CPU model. A ten-argument call returns the final stack argument
in 24 caller/callee, target and optimization combinations. These runs also
pass `f32` and `f64` NaNs and signed zeros through direct and indirect calls,
including arguments on the stack. RV64IM runs disable A and C. Rustle
lowers aligned atomic loads and stores through 64 bits with ordinary
integer transfers and fences. Compare-exchange and read-modify-write
operations still require A. These checks use a
freestanding entry point and the Linux exit syscall. They do not exercise
the NuttX runtime.

### Standalone assembly for ARM64 and RV64

The [bare-metal assembly probe](../tools/probe-bare-asm.py) combines
inline and global assembly with `--emit=obj,asm`. GNU as rebuilds the
assembly listing. GNU ld links both the original and reassembled
objects with section garbage collection. The probe checks RV64 ELF
ABI flags, verifies that the linker kept only the live function
and mutable static from each tested pair, and executes both programs
under QEMU. The ten little-endian target triples cover AArch64 and
AArch64v8-R with both floating-point ABIs, AArch64 NuttX, and RV64GC,
RV64IMAC and RV64IM where available for bare metal and NuttX. No board
startup code or NuttX runtime is involved.

```sh
python3 tools/probe-bare-asm.py "$root/bin/rustc" "$plugin"
```

With the default linker, cross builds select the target's GNU binutils
prefix. Explicit cross GCC paths still determine the assembler path.
Missing assemblers produce a diagnostic naming the unavailable tool.

### Soft-float scalar operations on AArch64 and RV64

On `aarch64-unknown-none-softfloat`, `aarch64v8r-unknown-none-softfloat`
and the three RV64 LP64 targets above, Rustle carries scalar `f16`, `f32`,
`f64` and `f128` in integer registers. It lowers addition, subtraction,
multiplication, division and comparisons to soft-float runtime calls.
Negation, absolute value and copy-sign operate on sign bits and preserve
NaN payloads. Rustle also lowers `floor`, `ceil`, `trunc`, `round` and
`round_ties_even` for all four widths with integer instructions.
The cast probe checks each width against signed and unsigned 8-, 16-,
32-, 64- and 128-bit integers in both directions, conversions among
`f16`, `f32` and `f64`, and an exact `f128` round trip through `f64`.
Rust SIMD arguments and results can travel indirectly through memory.
RV64 C calls can also pass small vectors in integer registers. This
does not enable vector registers or native vector operations on these
soft-float targets. AArch64 C vector arguments still require NEON.

The [indirect SIMD probe](../tools/probe-softfloat-simd.py) passes
vectors of 2, 3, 4, 6, 8, 12, 16, 31, 32 and 64 bytes between separately
compiled Rust crates on the five soft-float targets. QEMU checks every
live byte of the wrapping sums at optimization levels 0 and 3. A separate
negative test uses a custom x86-64 Linux soft-float target and pointer
arguments to verify that the backend rejects vector-valued temporaries
independently of signature checks. To add mixed caller and callee checks
against the pinned LLVM backend, append `--controls`.

```sh
python3 tools/probe-softfloat-simd.py "$root/bin/rustc" "$plugin"
```

The [soft-float variadic probe](../tools/probe-softfloat-variadic.py)
checks calls with 1 to 11 fixed arguments and seven unnamed arguments
per call, including 64-bit floating-point values and aligned 128-bit
integers and floats. A separate assembly caller sets the argument
registers and stack slots. QEMU checks 343 payloads per caller/callee pair
at both optimization levels on each of the five soft-float targets.

```sh
python3 tools/probe-softfloat-variadic.py "$root/bin/rustc" "$plugin"
```

The AArch64 soft-float ABI passes unnamed floating-point values in
general-purpose registers or on the stack. Rustle saves the remaining
general-purpose registers and sets the vector offset to zero. The
pinned LLVM backend's AArch64 soft-float caller also uses general-purpose
registers, but its floating-point `va_arg` reader checks the unused
vector offset and reads the stack prematurely. With `--controls`, the
LLVM AArch64 receiver reads the same payloads as `u64` and `u128`.
Rustle reads floating-point values directly. Add `--stock-floats` to
`--controls` to reproduce the pinned LLVM reader discrepancy.

The [cross-target bfloat16 probe](../tools/probe-cross-bfloat.py)
passes all 65,536 encodings through the Rust ABI, a C callback,
a three-field struct, packing and unpacking functions and a ninth
argument. It checks the two ARM64 soft-float targets, all three RV64
LP64 targets and 15 RV64 LP64D targets at optimization levels 0 and 3.
LP64D requires NaN-boxed values in the floating-point registers and
passes the ninth argument in `a0`. The integer-only ABIs pass that
argument on the stack. The probe checks `target_has_reliable_f16b` in
both platform queries and compiled code. The flag is set for the two
ARM64 targets and remains unset on RV64, matching the pinned compiler.
These freestanding objects run under QEMU with a Linux exit syscall.
They do not test each target's operating system.

```sh
python3 tools/probe-cross-bfloat.py "$root/bin/rustc" "$plugin"
```

Run the [scalar probe](../tools/test-cross-softfloat.py) with GNU target
binutils, QEMU and a matching soft-float archive. For example, after
installing the pinned target libraries for AArch64 and RV64IMAC, run

```sh
for target in aarch64-unknown-none-softfloat riscv64imac-unknown-none-elf; do
    python3 tools/test-cross-softfloat.py "$root/bin/rustc" "$plugin" "$target" \
        "$root/lib/rustlib/$target/lib"/libcompiler_builtins-*.rlib
done
```

The probe also accepts `aarch64v8r-unknown-none-softfloat` with the AArch64
soft-float archive and `riscv64im-unknown-none-elf` with RV64IM LP64
`libgcc.a`. It checks arithmetic, six comparisons including unordered
inputs, 20,861 casts, 3,216 sign operations and 19,705 rounding cases at
each of optimization levels 0 and 3. Set `RUSTLE_SOFTFLOAT_ALL_HALF=1`
to check rounding for every non-NaN `f16` bit pattern. With a matching
`compiler_builtins` archive it also checks square roots, multiply-add,
fused multiply-add, remainders and both forms of minimum and maximum at
each width. It checks `sin`, `cos`, `exp`, `exp2`, `log`, `log2`, `log10`
and `powf` on `f16`, `f32` and `f64`. Half operands widen to `f32` before
the runtime call and the result narrows once.
The standalone `libgcc.a` probe omits these math entry points.
These are user-mode checks with prebuilt runtime helpers. They do not boot
a board or rebuild the standard library.

The [portable SIMD kernel](../tools/softfloat-vectors.rs) in the offline
probe uses saturating integer operations, lane permutation, floating
arithmetic, masks, casts, gather and reductions. Its `f16`, `f32` and
`f64` vectors also exercise sign changes, absolute values, fused and
relaxed multiply-add, square root, remainder and five rounding modes.
These use scalar operations for each lane on soft-float targets.

With a math runtime the scalar probe also checks direct
`extern "llvm-intrinsic"` declarations for both scalars and two-lane
vectors of all four float widths. Rustle lowers the 14 operations
to integer arithmetic or scalar compiler-builtins. These include
square root, fused multiply-add, rounding and minimum and maximum
operations with signed zeros and NaNs.

The optional [offline build probe](../tools/probe-softfloat-build-std.py)
uses Cargo and `rust-src` from the pinned nightly toolchain. It builds
`core`, `compiler_builtins` and a `no_std` static library in a clean
directory, using Rustle for both host build scripts and target crates.
It then runs the program and links the scalar probe against the new
archive. The kernel also checks 8-, 16-, 32- and 64-bit atomic loads
and stores. It checks `core::time::Duration` up to the last nanosecond
of `Duration::MAX`, including checked and saturating arithmetic,
ties-to-even conversion from binary fractions and rejection of
out-of-range floating-point seconds. On RV64IM the probe requires diagnostics for direct
128-bit atomic loads and stores, and for 64-bit atomic addition and
compare-exchange.

The default checks `aarch64-unknown-none-softfloat` and
`riscv64imac-unknown-none-elf`. Pass one or more target triples as final
arguments to select a subset or to include
`aarch64v8r-unknown-none-softfloat`, `riscv64imac-unknown-nuttx-elf`
and `riscv64im-unknown-none-elf`. The NuttX build exercises remainder,
integer powers, square root and multiply-add. A partial link checks for exactly 16
unresolved OS math imports, the single- and double-precision forms of
`sin`, `cos`, `log`, `log2`, `log10`, `exp`, `exp2` and `pow`. Execution
of these functions on NuttX requires its math library and is not covered.

```sh
python3 tools/probe-softfloat-build-std.py "$root/bin/rustc" "$plugin"
```

This requires a host GCC supporting GNU BFD, target GNU binutils and
QEMU user emulation. The pinned Rust source vendor directory supplies
offline dependencies where available. Otherwise these must already be
in Cargo's cache. These tests cover two library crates, without an OS,
board firmware or a target `std` implementation.

### Compiler declarations and gate probes

`tools/compiler-inventory.py` reads the two pinned compiler source trees.
An absent declaration is null. The language inventory counts named
feature gates, including accepted and internal gates. Language constructs
without a gate, removed features, library APIs and Cargo commands are
outside these counts.

| Source inventory | rustc | Ohm | Different or absent |
| --- | ---: | ---: | ---: |
| Language gates | 478 | 471 | 15 |
| Built-in targets | 336 | 332 | 4 |
| Codegen options | 56 | 55 | 1 |
| Unstable options | 241 | 255 | 22 |

Use a shell with the pinned nightly and rustc-dev. Set `OHM_SOURCE` to
the extracted Ohm checkout. For a declaration-only report, omit the
second command's probe, compiler and backend arguments.

```bash
root=$(rustc +nightly-2026-11-13 --print sysroot)
LD_LIBRARY_PATH="$root/lib" python3 tools/compiler-inventory.py \
    --rustc-source "$root/lib/rustlib/rustc-src/rust" --ohm-source "$OHM_SOURCE" \
    --probe rustc --compiler "$root/bin/rustc" --backend target/tools/librustc_codegen_cranelift.so
python3 tools/compiler-inventory.py --ohm-source "$OHM_SOURCE" --probe ohm \
    --mode control --compiler "$(rustup which --toolchain ohm rustc)"
```

With explicit prerequisites for dependent gates, all 478 rustc gates
emitted the identity object with both backends. The stock Ohm control
emitted 471. For the independently built Ohm candidate set
`RUSTLE_OHM_GATES=1` when running `tools/check-ohm-build.sh --driver`.
This selects the candidate without starting the LLVM control. Each run
checks the target and option inventories against the compiler. Enabling
a gate on a minimal program does not exercise its semantics.

### Freestanding CLIF link-time optimization

The [freestanding LTO probe](../tools/probe-bare-lto.py) accepts the
compiler, plugin and a target triple. Use `--all` in place of the
triple for ten AArch64 and RV64 bare-metal and NuttX targets, including
hard-float and soft-float ABIs. It checks that the producer archive
contains native ELF and a
CLIF summary. With LTO disabled the linked executable retains the
integer leaf. Thin and fat LTO must report a CLIF import and eliminate
that leaf while retaining two non-inline functions. Invalid machine
types, incompatible RV64 floating-point or register ABIs and compressed
instructions flagged on RV64IM must fail before linking the final executable.

Pass `--lto` to `tools/probe-softfloat-build-std.py` to exercise the
same link modes against freshly rebuilt core and compiler-builtins,
including an f64 multiply. The standalone probe uses an f64 NaN
payload round trip without core. The assembly caller passes the
payload in the second floating-point argument using the selected ABI,
with a different first argument to check the return register. Both run freestanding code via QEMU
and GNU binutils. They do not exercise NuttX services.

### RV64 link-time optimization and stack protection

`tools/test-riscv64-lto.py` runs the same archive, symbol selection and
merged-object checks as the AArch64 probe. Both fat LTO and ThinLTO
reject a Rust archive containing a soft-float object before importing
its CLIF summary. Cross builds need `riscv64-linux-gnu-ld.bfd` to merge
codegen units and global assembly.

`tools/test-riscv64-stack-protector.py` verifies calls to the guard
helpers on normal exits and direct and indirect C tail transfers.
It executes the guarded functions with glibc under PIE and static
linking at optimization levels 0 and 3.

### Bare-metal and NuttX stack protection

On the ten AArch64 and RV64 GNU binutils targets, freestanding programs
that enable stack protection must supply a global `__stack_chk_guard`
and a non-returning `__stack_chk_fail`. The platform runtime must
initialize the guard before entering protected functions.

The [guard probe](../tools/probe-bare-stack-protector.py) uses a test
runtime with no platform dependencies. It checks ELF imports and
executes two calls under QEMU. The first call returns normally and
the second changes the test guard during a callback. The protected
function must reach the failure handler with `all` and `strong`.
With `none`, both calls return without using the guard.

### RV64 packed scalar and aggregate fields

Without the unaligned-scalar-mem feature, RV64 checks the address before
issuing a wide scalar load or store. Misaligned fields use a byte transfer
through aligned storage. Run `python3 tools/test-riscv64-packed.py RUSTC PLUGIN`
with Unicorn, pyelftools and GNU RISC-V binutils. The probe checks every
access for natural alignment and verifies exact source and destination
byte coverage across all 64 pairs of offsets modulo eight. Ten field types
at O0 and O3 on RV64GC GNU, RV64GC musl, RV64IM and RV64IMAC give 5,120
transfers. These are ordinary packed assignments, separate from volatile
and atomic accesses.

### ARM64 and RV64 masked transfers

The [masked SIMD probe](../tools/test-cross-masked.py) uses Rust's
`simd_masked_load` and `simd_masked_store` with `SimdAlign::Unaligned`.
It checks enabled lanes at every byte offset modulo 16 and places
disabled lanes on an unmapped page. It also checks results when the
transfer overlaps the input mask or vector. The strict-alignment path
checks each active lane separately and leaves disabled lanes untouched.
Run the probe with a compiler, a plugin and optional `--arch arm64` or
`--arch riscv64`. It requires the target's GNU and musl Rust core
libraries, GNU binutils, Unicorn and pyelftools.

### ARM64 and RV64 byte comparisons

The backend uses the same scalar alignment checks for integer loads in
`raw_eq` as for packed fields. In 64-bit AArch64 and RV64 crates marked
`#![compiler_builtins]`, both `compare_bytes` and the fallback for
`raw_eq` use a byte loop. This lets the crate define `memcmp` without
calling itself. Ordinary crates retain the existing libc fallback.

The [comparison probe](../tools/test-cross-byte-compare.py) links
freestanding GNU and musl objects without libc. It disables MIR
optimizations to exercise the intrinsic directly, checks unsigned
ordering and runs comparisons up to the edge of an unmapped page.
Pass `--ordinary` to exercise power-of-two loads outside compiler-builtins.

### Wide integer arithmetic

The [cross-target probe](../tools/probe-cross-integer-fallback.py)
runs the same integer suite on AArch64 or RV64 GNU/Linux. It uses
pyelftools to inspect references inside the unoptimized wrappers so
that unrelated copies of the fallback functions do not affect the result.

```sh
python3 tools/probe-cross-integer-fallback.py "$root/bin/rustc" "$plugin" aarch64
python3 tools/probe-cross-integer-fallback.py "$root/bin/rustc" "$plugin" riscv64
```

For `u128` and `i128`, Rustle lowers minimum and maximum to a comparison
and a select. It computes `carrying_mul_add` with four 64-bit limb
products and preserves the full 256-bit result. The
[integer probe](../tools/test-integer-intrinsics.rs) compares 6,561 inputs
per signedness against a separate calculation with 32-bit limbs.
The [fallback test](../tools/test-intrinsic-fallback.py) checks the
unoptimized x86-64 call sites with and without
`-Zforce-intrinsic-fallback` and runs the optimized programs in both modes.

Checked `i128` and `u128` multiplication uses the same wide product
on little-endian AArch64, RV64 and x86-64 ELF targets with 64-bit pointers.
The [checked multiplication probe](../tools/probe-cross-wide-mul.py)
uses 15 Linux, freestanding and NuttX targets by default.
A product overflows if its upper half differs from the sign extension
or zero extension of the low half. The probe links a `no_core` Rust
object and a freestanding C caller directly with GNU ld, with no Rust
runtime or libc. At each optimization level it checks 3,872 products
against Python integers, including signed minima, narrow carry
boundaries and values on either side of the signed overflow threshold.
QEMU uses the Linux exit syscall for freestanding targets.

```sh
python3 tools/probe-cross-wide-mul.py "$root/bin/rustc" "$plugin"
```

Pass `--divide` to the same command to check 128-bit division and
remainder by constant powers of two. These expressions use shifts and
masks without a division runtime. For signed operands, the quotient
rounds toward zero and the remainder retains the dividend's sign.
The probe checks positive and negative divisors through the signed
minimum, including shifts on both sides of the 64-bit limb boundary.
Variable divisors, divisors other than powers of two, and signed −1
retain the existing runtime calls.

Use `--all-elf` to query target specifications and combine both checks.
The pinned compiler lists 32 AArch64, 18 RV64 and 34 x86-64 targets
matching these conditions. The probe reuses one C driver per ABI and
checks 6,226 results per target at each optimization level. Select
`--level 0` or `--level 3` to run a single level. These checks exercise
scalar code and the C calling convention. They do not boot or link
against the individual target operating systems. For Fuchsia the
driver reserves shadow stack storage in x18 on AArch64 or gp on RV64.
GNU ld 2.44 cannot
merge the PAuth property note. For `aarch64-unknown-linux-pauthtest`
the probe checks that the allocated note exists, then runs a copy
without the note after verifying identical executable sections.
[The PAuth probe](../tools/test-aarch64-pauth.py) compares the original
metadata separately.

Of these 84 targets, 80 use the freestanding driver. Fortanix SGX
and Linux MemorySanitizer require specific unsupported diagnostics.
The AddressSanitizer and ThreadSanitizer targets use the GNU system
runtime before libc. The probe executes the address checks with leak
detection disabled. By default it checks ThreadSanitizer linkage only.
Set `RUSTLE_TEST_SYSTEM_TSAN=1` to execute that binary on a compatible
host. Diagnostic and link-only checks do not count as arithmetic runs.

### RV64 GNU and musl volatile transfers

[The RV64 volatile probe](../tools/test-riscv64-volatile.py) links the
generated objects with GNU ld and observes memory accesses in Unicorn.
At optimization levels 0 and 3 it checks 26 aligned or unaligned value
transfers and 45 bulk operations per target. Each scalar case discards
the first read and repeats the store. The trace must retain all four
accesses, including the expected widths and addresses. The bulk cases
include overlapping moves in both directions, identical addresses,
disjoint copies, fills and zero lengths with four-byte elements.

The private RV64I routines use byte accesses for explicitly unaligned
operations, values larger than 16 bytes and bulk transfers. Aligned scalar transfers through 16 bytes
use instructions up to the smaller of the field alignment and eight
bytes. The routines leave the stack pointer and return address alone.
This checks instruction behavior in ordinary memory. It makes no
guarantee of atomicity or device-specific ordering.

### AArch64 outlined atomic operations

[The outline probe](../tools/test-aarch64-outline.py) checks the defaults
and explicit `-Ctarget-feature=+outline-atomics` on Linux GNU and musl.
It verifies 100 helper names and exercises the linked program on QEMU
Cortex-A53 and MAX. With `-outline-atomics` or LSE enabled it requires
zero calls to those helpers. Separate object checks keep 16-byte
compare-exchange inline for UEFI and for Fuchsia when explicitly disabled.

[The ELF ABI probe](../tools/test-aarch64-outline-elf.py) checks Android,
OE Linux GNU, FreeBSD, OpenBSD and Fuchsia objects. It links their
16-byte compare-exchange and 8-byte fetch-add calls against the same GNU/Linux
Rust runtime and exercises both CPU paths in Unicorn. This verifies
the calling convention and results. It does not test native OS startup,
linking against each platform's sysroot or CPU detection on real devices.
On Fuchsia the probe also verifies the return address on the x18 shadow
stack at helper entry and restoration of x18 on return.

[The rebuilt runtime probe](../tools/test-aarch64-outline-runtime.py)
builds `core` and `compiler_builtins` for Linux GNU by default. Pass
`--target aarch64-unknown-fuchsia` to use Fuchsia's own ELF objects and
initialize its x18 shadow stack. A freestanding harness links the 100
helpers with GNU ld and executes both dispatch paths in QEMU user mode.
This tests Fuchsia code generation without booting Fuchsia. The
[global assembly probe](../tools/test-aarch64-fuchsia-asm.py) tests
the default GNU AArch64 assembler and explicit GCC and ld.bfd paths
for objects and rlibs. These tools assemble and merge object files.
Final Fuchsia applications still need their platform linker and SDK.

[The Windows COFF probe](../tools/test-aarch64-outline-coff.py) checks
GNU-LLVM and MSVC with all five memory orderings. For 16-byte CAS the
expected and replacement words occupy x0 through x3, x4 points at the
object and x0 and x1 carry the old value back. The MSVC sequentially
consistent path also requires a barrier after the call. The probe
uses GNU/Linux Rust helpers in Unicorn by default. To test the actual
Windows helpers, pass `--target aarch64-pc-windows-msvc` or
`--target aarch64-pc-windows-gnullvm` and `--builtins` with the matching
`libcompiler_builtins-*.rlib`. Build this archive with the pinned compiler
using `-Zbuild-std=core,compiler_builtins -Zbuild-std-features=compiler-builtins-mem`
and `--config profile.dev.package.compiler_builtins.opt-level=3`.
The probe loads the referenced COFF sections, checks register use and
results, and traces the LSE instructions only on the enabled path.
Both modes check fence placement on CAS success and failure and on
fetch-add. Native Windows linking and concurrent execution remain
separate checks.

The pinned `compiler-builtins` crate includes its AArch64 dispatch module
when `target_feature="outline-atomics"` is set. Its initial path works on
baseline ARMv8.0. In standard-library builds with Rust builtins and no
global LSE requirement, the `std` initializer can switch to LSE after
detecting CPU support. Freestanding links must supply the helper symbols
or pass `-Ctarget-feature=-outline-atomics`.

### Freestanding split debug information

The [DWARF probe](../tools/probe-bare-dwarf.py) links a freestanding
executable with GNU ld for each of the ten AArch64 and RV64 bare-metal
and NuttX targets. It executes the program under QEMU, checks the
skeleton IDs against the corresponding split units or packed DWP
index, and verifies the architecture and RV64 ABI of unpacked units.
Pass `--full` for every combination of DWARF 2 through 5, packed or
unpacked output, and split or single-object units.

### RV64 GNU/Linux 128-bit atomic intrinsics

On `riscv64gc-unknown-linux-gnu`, Rustle lowers direct 128-bit integer
atomic intrinsics to GNU's `__atomic_compare_exchange_16` runtime ABI.
An object or rlib can leave this symbol unresolved. Pass `-latomic` at
the final link. The runtime may use locks. The lowering uses sequentially
consistent operations for weaker orders as well. It does not change the
target's `target_has_atomic` settings or expose a new standard-library type.

Run `python3 tools/test-riscv64-atomic.py "$root/bin/rustc" "$plugin"`
with GNU cross tools, the target standard library and QEMU, or on a
native RV64 GNU/Linux host. The test inspects an object without an
explicit runtime, then links and runs at optimization levels 0 and 3.
It covers loads, stores, strong and weak compare-exchange, eleven
read-modify-write operations and four threads updating both halves
of the same counter.

### Freestanding sibling tail calls

Ordinary Rust and C functions can use `become` on the ten AArch64
and RV64 bare-metal and NuttX targets when their lowered signatures
and non-variadic calling conventions match. The
[sibling-call probe](../tools/probe-bare-tail.py) executes direct,
indirect and floating-point transfers under QEMU. An assembly callee
checks the incoming stack pointer, return address, eight registers and
two stack arguments on each of 400,000 calls. The optimized variant
also enables stack protection with a test guard and failure handler.

### RV64 calling convention

On RV64GC GNU/Linux, `asm!` operands in `freg` carry `f16` and `f32`
values in the low bits of a 64-bit register with all upper bits set.
The [floating-point assembly probe](../tools/test-riscv64-asm.py)
checks these bits, NaN payloads, `f64` transfers and single- and
double-precision additions. It runs both backends at optimization levels
0 and 3 with generic and explicit register operands. The same runner
executes [assembly unwind checks](../tools/test-asm-unwind.rs) for
returning and non-returning calls, panic payloads and cleanup.
It also executes `clz` in a function with `#[target_feature(enable = "zbb")]`
and in `global_asm!` with either `-Ctarget-feature=+zbb` or
`-Ctarget-cpu=sifive-p550`. GNU as receives the enabled extensions.
A function-specific extension is scoped to its assembly template.

The [RV64 object probe](../tools/test-riscv64-emit-obj.py) links a C
caller to Rust containing `asm!` and `global_asm!`. For `--emit=obj`,
the cross linker combines the extra GNU assembly object with the
compiled code. The test checks this object and `--emit=obj,link` and
reads uncompressed, zlib and zstd DWARF. It also reassembles Rustle
listings from `--emit=asm` and `--emit=asm,obj` with GNU as, then links
and runs the result.

The [RV64 entry probe](../tools/test-riscv64-patchable-entry.py) checks
`-Zpatchable-function-entry`, attribute overrides, linker garbage
collection, shared and custom sections, alignment and panic cleanup.
Patch counts are instructions. With Zca, each NOP is two bytes.
With `-Ctarget-feature=-c,-zca` each NOP is four bytes. When a prefix
and `#[rustc_align]` are both present, Rustle aligns the public function
and the pinned LLVM backend aligns the start of the prefix. Both tables
point to the first patch instruction.

With `-Zemit-stack-sizes`, the [RV64 frame probe](../tools/test-riscv64-stack-sizes.py)
compares linked ELF records with stack pointer changes observed by an
assembly helper. The cases include a large local array and a tail call
that needs additional stack space for its arguments. The test also
checks an unused function after linker garbage collection and repeats
the measurements with patchable entries.

The [bare-metal metadata probe](../tools/probe-bare-metadata.py)
checks `-Zemit-stack-sizes` across ten AArch64 and RV64 bare-metal and
NuttX targets. It compares the linked frame size with a stack pointer
sample under QEMU and checks that linker garbage collection discards
unused records. GNU readelf decodes the corresponding uncompressed,
zlib and zstd DWARF. This covers freestanding ELF code, without an OS
or board runtime.
Add `--patchable` to check default, custom and explicitly disabled
patchable entries. The probe verifies public function alignment,
the number and width of NOPs and the linked patch record address
alongside the stack pointer measurement.

On RV64GC Linux with glibc or musl, ordinary C and Rust functions can transfer control
with `become` when the caller and callee have identical lowered signatures
and the same non-variadic convention. The [RV64 tail-call probe](../tools/test-riscv64-tail.py)
runs 400,000 mutually recursive transfers under each convention at
optimization levels 0 and 3. It also checks function pointers, reordered
stack arguments, floating-point pairs and indirect aggregate returns
against a C caller. Use `tools/test-aarch64-tail.py "$root/bin/rustc" "$plugin" --musl`
for both static musl targets. The optimized musl runs enable stack guards.

The optional emulation probes use the same dependencies as the AArch64
probes above.

```bash
python3 tools/test-riscv64-abi.py "$root/bin/rustc" "$plugin"
python3 tools/test-riscv64-variadic.py "$root/bin/rustc" "$plugin"
python3 tools/test-riscv64-sret.py "$root/bin/rustc" "$plugin"
# Install binutils-riscv64-linux-gnu to link the static library.
python3 tools/test-cross-cargo.py "$root/bin/rustc" "$plugin" riscv64
```

The three Unicorn ABI probes check 16-byte alignment at callee entry and restoration of
the stack and frame pointer registers. They run both directions against
LLVM on GNU, musl and bare-metal RV64GC with the LP64D calling convention.
The probes use pyelftools for symbol ranges and relocation checks,
and GNU ld.bfd to resolve calls from entry stubs. The LLVM backend
supplies the comparison functions.

Fixed calls cover floating-point register exhaustion, mixed integer and
floating-point aggregates in both field orders, and stack alignment.
The suite runs 2,328 mixed-compiler calls and 1,164 LLVM controls.

The variadic probe runs 3,492 mixed-compiler calls and 1,746 LLVM controls.
It checks reads of `u32`, `u64`, `f64` and 16-byte-aligned `u128`. When
integer argument registers remain, an AOT entry stub saves them immediately
before the unnamed stack arguments. The probe links the Rustle receivers
to test those stubs together with their function bodies.

The indirect-return probe adds 786 mixed-compiler calls and 393 controls.
It reserves a0 for a 32-byte record's destination and verifies all four
words plus the adjacent bytes. Both fixed and variadic functions return
the record with a named or unnamed 128-bit input.

The GNU Linux cross-crate probe runs under QEMU with the pinned
`riscv64gc-unknown-linux-gnu` standard library, `riscv64-linux-gnu-gcc`
and the cross libc installed. The cross-ABI CI job picks it up through
`tools/test-riscv64-*.py`.

```bash
python3 tools/test-riscv64-float.py "$root/bin/rustc" "$plugin"
```

The probe checks all four LLVM and Rustle caller/library combinations
at optimization levels 0 and 3, with 256 bit patterns per run. It checks
that the ninth and tenth `f16`, `f32` and `f64` arguments use integer
slots after the eight floating-point argument registers fill. This
covers the Rust ABI and `rust-preserve-none`, which uses the default
calling convention on RV64 in both backends. C ABI
cases cover all three widths with an indirect result. Separate
`f32` and `f64` functions return the eighth or ninth argument unchanged.
This checks the transition from fa7 to a0 with signed zeros, a subnormal,
infinity, and quiet and signaling NaNs. Other cases include a
16-byte-aligned `f128` after nine integer arguments and a variadic callee with named
`f16` and `f128` parameters followed by two unnamed integer arguments.

The [RV64 bfloat16 probe](../tools/test-riscv64-bfloat.py) sends all
65,536 bit patterns through Rust and C calls, a ninth argument, a pair
return, a callback and widening to `f32`. A Rustle caller links against
both LLVM and Rustle libraries at optimization levels 0 and 3. The
callback checks the reverse direction. Both backends leave
`target_has_reliable_f16b` unset. On the pinned LLVM backend, constructing
`f16b` arguments can require `__truncsfbf2`, which is unavailable in the
tested GNU/Linux runtime. Use `--target riscv64gc-unknown-linux-musl`
to exercise the same calls with a static musl executable.

The [aggregate probe](../tools/test-riscv64-aggregate.py) exercises 260
signatures by direct call and through a function pointer. It covers Rust
and C calling conventions with naturally aligned and packed scalar pairs,
ten SIMD shapes, and a trailing 128-bit value. Each callee checks the
argument and the values after it. The caller checks the returned value.
All four backend combinations at levels 0 and 3 give 4,160 calls. These
tests compare the pinned compiler's ABI for SIMD types across Rust crates
without assuming a stable C representation.
Pass `--target riscv64gc-unknown-linux-musl` to `test-riscv64-float.py`
or `test-riscv64-aggregate.py` to repeat the caller and library checks
in static executables with the pinned musl standard library.

The [GNU C variadic probe](../tools/test-riscv64-varargs-ffi.py) and
its [AArch64 entry point](../tools/test-aarch64-varargs-ffi.py) use 81
fixed prefixes to cross both register limits. They check mixed integer
and floating-point pairs in either order, a 16-byte-aligned pair and
homogeneous records of two to four `f32` or `f64` elements. Rust reads
a scalar tail beginning with a 128-bit integer and passes a cloned list
to C. Separate calls pass unnamed records from Rust to C and forward a
C list through a Rust variadic definition back to C. The latter uses C
`va_arg` because Rust's `VaArgSafe` excludes records. The three paths
run with LLVM and Rustle at levels 0 and 3 for 972 checks per target.
Use `--musl` on either script for a freestanding C object linked into
a static Rust executable using the pinned musl standard library.

Three more record layouts contain two to four `f16` fields, as both
named and unnamed arguments. The C side uses `__fp16` on AArch64 and
`_Float16` on RV64. This brings each target to 108 prefixes and 1,296
checks. When the RV64 GCC lacks binary16 support the runner reports
the 27 omitted prefixes and exercises the original 81.

Run `tools/test-cross-ffi.sh "$plugin" riscv64` or substitute `aarch64`
to compare Rust `f128` with GNU C `long double` in variadic calls. The
binary128 probe tests 20 prefixes with and without a named quad. Each
call passes three unnamed quads, interleaved with narrower arguments.
The callee checks all 128 bits, including fraction bits a conversion
through binary64 would lose. Rust reads the original list and passes
a clone to C. On RV64, unnamed quads follow the same 16-byte alignment
rule as `u128` in the register save area and on the stack.

For x86-64 GNU/Linux, run
`python3 tools/test-cross-quad-varargs.py "$root/bin/rustc" "$plugin" x86_64`.
The GNU C side uses `__float128` to match Rust's `f128`, since the system
`long double` type uses the extended x87 format. The same 20 prefixes
run in both directions at levels 0 and 3 against GCC.

The Cargo probe builds core and alloc for GNU Linux, links a static
library with GNU ld and runs 28 sorting cases and four `VaList` cases
under Unicorn.

### Freestanding mcount hooks

On the ten AArch64 and RV64 bare-metal and NuttX targets,
`-Zinstrument-mcount=yes` calls the profiling hook named by the target
specification. The program must provide that hook. It receives the
caller address in x0 on AArch64 or a0 on RV64. The
[profiling probe](../tools/probe-bare-mcount.py) checks exact caller
addresses, integer and floating-point arguments across a collector
that overwrites argument registers, and `#[instrument_fn = "off"]`.
Pass `--controls` to repeat the execution checks with stock rustc.

### s390x and x86-64 ABI checks

Run `python3 tools/test-s390x-direct.py "$root/bin/rustc" "$plugin"`
with readelf and rust-lld installed. It checks PLT relocations for
direct calls to external functions on GNU and musl Linux and links
each object into a shared library with text relocations forbidden.
It also checks integer codegen and the floating-point diagnostic on
bare-metal s390x. These are compile and link checks only.

For execution, run `python3 tools/test-s390x-calls.py "$root/bin/rustc" "$plugin"`
with GNU s390x binutils and qemu-s390x. The Linux test passes seven
integers interleaved with seven doubles across the register and stack
boundary. It also passes four struct layouts before and after register
exhaustion and returns each struct across the compiler boundary.
An assembler entry point checks 28 scalar results per combination.
Both mixed compiler directions and both same-compiler controls pass
at optimization levels 0 and 3. This fixture needs no target sysroot.

Run `python3 tools/test-s390x-vectors.py "$root/bin/rustc" "$plugin"`
with the same binutils and QEMU. The probe uses
`#[target_feature(enable = "vector")]` on Linux. The ELF ABI assigns
vector arguments to v24, v26, v28, v30, v25, v27, v29 and v31, in that
order. The test checks direct and wrapped byte vectors of 1, 2, 4, 8
and 16 bytes across those registers. In fixed C calls the ninth and
later vector arguments occupy stack slots of 8 bytes for short vectors
or 16 bytes for full vectors. The probe checks both sizes, interleaved
integer and floating-point arguments, and an indirect struct result.
Variadic vector arguments are rejected.

Run `bash tools/test-s390x-std.sh "$root/bin/rustc" "$plugin"` with the
pinned `s390x-unknown-linux-gnu` standard library, s390x GNU cross GCC,
GNU ld and qemu-s390x. Set `QEMU_LD_PREFIX` for a non-default guest root.
At O0 and O3 the test compares sorting, thread-local state and thread
results with LLVM under panic abort. Both libtest harnesses also check
unwinding and a destructor count under panic unwind. The contention test
checks signed and unsigned 128-bit operations and 16,384 updates across
four threads. It uses s390x GNU objdump to check for CDSG in the Rustle
binary. Rustle passes both operands to a leaf routine by address and
retries failed read-modify-write operations with the observed pair.
This probe links
prebuilt target libraries and does not establish LLVM independence.

Run `bash tools/test-cross-unwind.sh "$plugin" s390x` with the same
toolchain. This checks the unsigned unwind reason code against a local
personality definition, panic payloads and cleanup across threads. The
assembly probes compare the STFLE facility list with LLVM and exercise
branch labels, narrow integers and floating-point registers at O0 and O3.
The s390x inline assembly wrapper supports scalar GPRs and FPRs on GNU
Linux. Vector registers and unwinding through the template are unsupported.

Run `bash tools/test-cross-ffi.sh "$plugin" s390x` to test GNU C variadic
calls in both directions. The probe copies a `VaList` across languages,
exhausts both register banks and reads a signed integer, a double and a
pointer after named stack arguments. The s390x implementation supports
promoted 32-bit integers, 64-bit integers, pointers and doubles.

Run `python3 tools/test-x64-aggregate.py "$root/bin/rustc" "$plugin"`
with Unicorn and pyelftools to exercise C aggregate calls and returns
on Linux, Darwin and Windows. The x64 probes read ELF, Mach-O and
COFF directly. They apply only the fixture's local adapter calls and
memory routine relocations. An unrecognized relocation inside a probe
fails the test. On Darwin, x86-64 C calls use a local
adapter for stack alignment above 16 bytes. The emulator checks 32-byte
and 64-byte alignment on entry and the XMM count for variadic calls.
Realigned calls that can unwind are rejected.

The x86-64 aggregate probe also checks eleven additional LP64 SysV
targets under emulation. On x86-64 Linux with a C++ compiler, run
`python3 tools/test-local-x64-unwind.py "$root/bin/rustc" "$plugin"`
to throw and catch exceptions through FreeBSD objects with realigned
arguments. Both the register and stack placements of the callee pointer
are checked. This uses the Linux unwinder and does not run FreeBSD.

Run `python3 tools/test-local-x64-wide.py "$root/bin/rustc" "$plugin"`
on Linux x86-64 with AVX2 to check x87 and wide vector arguments and
returns in 12 ELF targets against native C callbacks. AVX-512F hosts
also run the 512-bit cases. The test links complete rlib
archives and standalone objects. It checks the ELF identity and machine
fields of each standalone object against the stock compiler. The object
merge requires GNU ld.bfd with x86-64 ELF support.

On x86-64 GNU/Linux, `tools/test-big-simd.rs` checks the hidden result
pointer when a 4096-byte aligned argument appears before or after three
integer lanes. `tools/test-tail-calls.rs` alternates two functions for
100,001 calls on a small stack, covering both three-register and hidden
pointer returns. The pinned LLVM backend rejects the five-lane tail call
during compilation. That case has a Rustle execution check only.

### Standard library guide examples

With rust-src installed, run the pinned compiler and its matching backend.

```bash
python3 tools/compare-library-guides.py "$root/bin/rustc" "$plugin"
```

The comparison uses the leading block of inner line documentation in
top-level Rust files and direct child module roots under core, alloc and
std. It extracts blocks containing fenced examples, builds them as modules
in an edition 2024 crate and compares every test name and status across
rustdoc suites. It requires an invocation of the selected doctest builder.
The default mode excludes item docs and deeper modules. Examples marked
`no_run` only check compilation. This exercise uses the installed sysroot.

To test four runnable item examples from core, run

```bash
python3 tools/compare-library-guides.py "$root/bin/rustc" "$plugin" --coroutines
```

These examples check `CoroutineState::Yielded` and `Complete`, a pinned
self-reference across suspensions, `iter::from_coroutine` and `iter!`.
The comparison requires all four examples to run successfully.

The pinned nightly comparison produced 135 passes and four ignored cases
in 27 modules. For a separate Ohm control, use the pinned stock Ohm rustc
with `--control-only` and omit the plugin argument. This produced 140 passes
and four ignored cases across 28 modules. The Ohm host build uses
`--expect` with the digest of the sorted control results so that it can
verify the same cases without invoking LLVM on the candidate host.

### Packed and volatile scalar accesses on AArch64

On little-endian AArch64, a potentially unaligned scalar load or store
through the backend's pointer helper checks its runtime address when
strict alignment is enabled. The aligned path keeps the native transfer.
The misaligned path moves bytes through an aligned stack slot.
For aggregate copies of 2 to 32 bytes, the backend checks both
addresses before choosing a transfer width. It reads every chunk
before writing the destination. The probe checks 6-, 12-, 24- and
32-byte records, plus 17- and 31-byte records in strict mode. The
[packed SIMD probe](../tools/test-aarch64-packed-simd.py) checks eight
vector shapes and every offset within a 16-byte range. Explicit
`-Ctarget-feature=+strict-align` and `-Ctarget-feature=-strict-align`
override the target default in command-line order.

NEON structure loads and stores use the same pointer checks for
individual lanes. The [NEON memory probe](../tools/test-aarch64-neon-memory.py)
checks transfers of two, three and four vectors at all 16 address
offsets, including in-place transfers. It covers sequential and
interleaved layouts, replicated loads and single-lane operations.
The [Rust NEON API probe](../tools/test-aarch64-neon-api.py) checks
lane ordering and signaling NaN payloads on GNU/Linux and musl.

On hard-float LP64 targets, private leaf functions keep volatile
floating-point and integer reads and writes observable, including
discarded reads and repeated operations. An explicitly unaligned
volatile operation uses byte transfers in strict mode. The
[access probe](../tools/test-aarch64-strict-scalars.py) checks memory
accesses with Unicorn hooks on freestanding ELF files linked by GNU ld.
Pass the compiler and plugin paths.

The probe sweeps 16 byte offsets for signed and unsigned integers and
floating-point fields from 16 to 128 bits. It also copies a packed
128-bit integer and two adjacent 64-bit fields between independently
offset records. At O0 and O3 it checks six strict targets (Armv8-R
bare metal, Hermit, Hyperlight, NuttX, QTEE and TeeOS), Linux GNU and
Fuchsia, plus both orders of the alignment overrides. It checks data
bits, byte coverage, guard bytes and access widths. Volatile cases
also cover signed and unsigned bytes, valid booleans and Unicode
scalar values, thin pointers, references and function pointers. Slice
pointers are checked separately for preservation of both pointer
and length. The bfloat16 cases include a subnormal, negative zero
and NaN payloads. The
[object probe](../tools/test-aarch64-volatile-platforms.py) resolves
direct local branches and executes the same volatile cases on macOS,
Windows, UEFI and PAuthTest. Loading executable sections directly
avoids requiring a platform linker or GNU linker support for PAuthTest
property notes. This probe does not validate those notes.

On both bare-metal AArch64 soft-float targets, volatile scalars use
integer-only transfers through a temporary. This path also handles
small aggregates of up to 16 bytes on little-endian LP64 targets. The
probes check a three-byte record and a pair of 64-bit integers under
the same discarded, repeated and unaligned operations. The checks
do not cover atomic operations or device-specific behavior.

The [volatile memory probe](../tools/test-aarch64-volatile-memory.py)
checks `volatile_copy_memory`, `volatile_copy_nonoverlapping_memory`
and `volatile_set_memory` on little-endian LP64 AArch64. Integer-only
leaf functions transfer bytes without calling libc or compiler-builtins.
The probe records the exact read and write sequence for two consecutive
operations, including overlapping and identical ranges for moves,
zero-length transfers, and element sizes of 0, 1, 3, 4 and 16 bytes.
It runs at O0 and O3 on GNU/Linux, Fuchsia, Armv8-R, both bare-metal
soft-float targets, macOS and the MSVC and GNU Windows targets.

Indirect volatile aggregate loads and stores larger than 16 bytes
use the overlap-aware byte loop. The probe discards one read before
returning a second result and checks 17-, 24-, 64- and 257-byte
records. It also checks a volatile load followed by a volatile store
at the same address and at partially overlapping addresses in both
directions, including unaligned variants.

### AArch64 copies and fills

The [ordinary memory probe](../tools/test-aarch64-small-memory.py)
links small fixed-width copies, overlapping moves, byte fills and array
repeats without a C runtime. For little-endian LP64 AArch64, a known
byte count up to 32 can use inline transfers. Overlapping moves load
the entire source before writing. Strict alignment checks both addresses.

In a crate marked `#![compiler_builtins]`, dynamic-length transfers and
large indirect aggregate copies use local integer byte loops to avoid
recursive references to `memcpy`, `memmove` or `memset`. The probe
builds a separate fixture with that attribute. It verifies guard bytes,
overlap, zero lengths and unaligned buffers on GNU/Linux, Armv8-R,
bare-metal soft-float, macOS and both Windows targets at O0 and O3.

The [direct declaration probe](../tools/test-aarch64-direct-memory.py)
covers `llvm.memcpy`, `llvm.memmove` and `llvm.memset` with 32- and
64-bit lengths. The Rust backend emits the transfers directly. Inline
copy and fill use a byte loop with no helper call, including when
volatile. Element-wise atomic variants use one atomic transfer per
1-, 2-, 4- or 8-byte element on each side. The probe checks access
widths, overlap, zero lengths, inline call sites and invalid immediate
diagnostics. Both probes take the compiler and plugin paths.

The [pointer API probe](../tools/test-aarch64-memory-api.py) also
runs linked Rust programs on GNU/Linux and musl. It checks exact
floating-point payloads in packed records, including NaN payloads,
and the contents of whole buffers after ordinary copies, overlapping
moves and byte fills. The 11 lengths include 31, 32 and 33 bytes.

The [compiler-builtins probe](../tools/test-aarch64-builtins-memory.py)
imports the memory module and macros from the selected compiler's
`rust-src` component and supplies `core::hint::cold_path`. It links
the seven C memory and string symbols with GNU ld without libc or
startup objects, then runs them in Unicorn. It tests both strict and
unaligned configurations at O0 and O3, including return pointers and
overlap. The check isolates the memory module.

### AArch64 binary128 multiply-add

The Rust `fmuladd::<f128>` intrinsic permits a separately rounded
multiply and add. The hard-float path uses `__multf3` and `__addtf3`
when no Rust fallback body exists. The distinct `fma` intrinsic still
requires one fused rounding. The [binary128 probe](../tools/test-aarch64-quad-muladd.sh)
compares 4,096 triples per build against a C calculation with contraction
disabled, including a cancellation case that distinguishes the two
roundings. Pass compiler and plugin paths to test bare metal, GNU/Linux
and musl Linux at O0 and O3 using AArch64 GCC, libgcc and QEMU.
The freestanding harness uses a Linux exit syscall and links no libc.

### AArch64 binary16 math intrinsics

For Rust `f16` intrinsics without a fallback body, Rustle widens the
inputs exactly to `f32`, calls the corresponding single-precision libm
function, then narrows the result once. This covers `exp`, `exp2`, `log`,
`log2`, `log10`, `sin`, `cos` and `powf`. It requires a target libm.

Run `tools/test-aarch64-half-math.sh "$root/bin/rustc" "$plugin"` with
AArch64 GNU GCC, static glibc, the musl target's self-contained runtime
and QEMU. The [probe](../tools/test-aarch64-half-math.sh) compiles
`no_core` wrappers and compares against C libm on GNU/Linux and musl
Linux at O0 and O3. Each configuration checks 983,040 results covering
every binary16 input for the seven unary operations and eight fixed
exponents for `powf`. NaNs are compared by class.

### AArch64 binary16 conversions

On supported AArch64 hard-float targets, scalar casts between `f16` and
`f32` or `f64` use base ARMv8-A `FCVT` instructions. They need neither
the optional FP16 arithmetic extension nor a runtime conversion helper.
In particular, converting `f64` directly to `f16` rounds only once.

The [native conversion probe](../tools/test-aarch64-fcvt-half.py) checks all
four instructions, rejects unresolved relocations and runs the code in
Unicorn with `-Ctarget-feature=-fp16` at O0 and O3 on bare metal, GNU/Linux,
musl Linux, macOS and Windows MSVC. Pass `--exhaustive` after the compiler
and plugin paths to check all 65,536 half encodings on bare metal at O3
and test both signs at and immediately around each finite rounding
boundary for both source precisions.

The [wide sign probe](../tools/test-aarch64-wide-sign.py) checks
`fabs`, `copysignf16` and `copysignf128` in a `no_core` crate without
fallback functions. The expected results come from integer masks that
preserve every non-sign bit. Pass `--exhaustive` after the compiler and
plugin paths to include all binary16 inputs for both source signs and
absolute value on bare metal at O3. On that configuration the pinned
stock compiler quieted 1,022 signaling NaNs for each sign in `copysignf16`.
The binary128 cases exercise every payload bit on both sides of the
64-bit word boundary.

### AArch64 floating-point rounding

On the supported hard-float targets, Rustle lowers `round` to truncation,
an exact fractional comparison and a signed increment. This avoids a
libm dependency and handles the predecessor of 0.5, which would round
incorrectly if 0.5 were added first. SIMD ties-to-even rounding uses
the nearest-integer instruction. For binary16, binary32 and
binary64, direct `rint` and `nearbyint` intrinsics use local FRINTX and
FRINTI helpers that follow the current rounding mode. Binary16 inputs
widen exactly to binary32. Binary128 still needs runtime functions.

The [rounding probe](../tools/test-aarch64-round.py) runs without a
target sysroot. It checks scalar and SIMD rounding for binary16, binary32
and binary64, and exercises binary16 Rust intrinsics for square root,
absolute value, floor, ceiling, truncation, ties-to-even rounding and
multiply-add. It requires a fused result for `fma` and accepts either
permitted contraction for `fmuladd`. Run it with the compiler and plugin
paths to check 1,408 results per target and optimization level. Adding
`--exhaustive` sweeps all binary16 inputs for the bare-metal O3 build,
with fixed multiplier 1.5 and addend 0.5 for the multiply-add checks.

The [dynamic rounding probe](../tools/test-aarch64-fpcr.py) links
freestanding ELF files for bare metal, GNU/Linux, musl Linux and Fuchsia
at O0 and O3 with GNU `aarch64-linux-gnu-ld`. On Fuchsia the probe checks
restoration of the shadow stack register x18. There are no startup objects,
compiler runtimes or math libraries on the link line. It exercises
scalar and 128-bit SIMD forms for binary16, binary32 and binary64 under
all four FPCR rounding modes. It also checks the invalid and inexact
flags and verifies that a previously set divide-by-zero flag survives.
The probe takes compiler and plugin paths and requires Unicorn and
pyelftools.

### AArch64 hardware random numbers and memory tags

The `rand` and `mte` features select native instructions. The backend
reads the status flag immediately after `RNDR` or `RNDRRS`. It uses
`IRG`, `GMI`, `ADDG`, `SUBP`, `LDG` and `STG` for the memory tagging
intrinsics. `ADDG` requires a constant tag increment from 0 to 15.
Callers need a CPU that implements the requested extension. Access to
allocation tags also requires a suitable tagged mapping.

The [system probe](../tools/test-aarch64-system.py) runs Rust's
`core::arch::aarch64` functions on GNU/Linux and musl under
`qemu-aarch64 -cpu max` with Linux tagged memory enabled. It exercises
all 16 tag values and checks the random status contract. The
[status probe](../tools/test-aarch64-rndr.py) uses Unicorn to inject
success and failure outcomes, including a successful zero, and checks
that the caller receives both fields. Neither probe evaluates entropy.
The [assembly probe](../tools/test-aarch64-system-asm.py) checks the GNU
extension names `rng` and `memtag` in inline and global assembly with
local feature attributes, explicit switches and the Neoverse V2 preset.

### AArch64 barriers and event hints

The backend emits `ISB SY` and preserves the scope of the 12 standard
`DMB` and `DSB` options. The [barrier probe](../tools/test-aarch64-barriers.py)
traces calls through `core::arch::aarch64` in linked GNU/Linux and musl
objects at O0 and O3. It records the encoded instruction before skipping
the barrier or hint, including `WFE` and `WFI` which could block. This
checks instruction selection and return flow, not hardware ordering.
The hint lowering covers `NOP`, `YIELD`, `WFE`, `WFI`, `SEV` and `SEVL`.

### AArch64 scalar SVE counts

Functions with `#[target_feature(enable = "sve")]` can use the four
scalar vector-length queries, their pattern variants, and signed or
unsigned saturating increments and decrements of 32- and 64-bit scalars.
These instructions take the current hardware vector length into account.
The backend keeps `sve` out of its advertised feature set. Scalable
vectors and predicates still need separate register and ABI support.

The [scalar count probe](../tools/test-aarch64-sve-count.py) uses Rust
stdarch calls under `qemu-aarch64 -cpu max`. It sets the vector length to
16, 32, 48, 64, 128 and 256 bytes, exercises all 17 standard patterns,
and checks saturation near each integer limit on GNU/Linux and musl.
It also clears the first-fault register, calls `svsetffr()` and counts
the set bits to verify that the register spans the full vector length.

### AArch64 local SVE predicates

A predicate held in a private stack slot uses up to 32 bytes. Native
predicate loads and stores use the current vector length. The
[local probe](../tools/test-aarch64-sve-predicates.py) checks construction,
signed and unsigned WHILE comparisons, active-lane counts, copies and the
first-fault register. It runs at O0 and O3 on GNU/Linux and musl under
QEMU at six vector lengths from 16 to 256 bytes.

The [stdarch probe](../tools/test-aarch64-sve-api.py) checks calls to
`svptrue`, `svwhilelt` and `svcntp` for 8-, 16-, 32- and 64-bit elements.
It uses O3 so that MIR inlines the public wrappers. Direct scalable
argument and return registers still need separate ABI support.
The [signature probe](../tools/test-aarch64-sve-abi.py) checks that
unsupported signatures give a diagnostic instead of a compiler panic.

The [logic probe](../tools/test-aarch64-sve-logic.py) checks masked
boolean operations, tests for the first, last or any active bit, predicate
iteration and interleaving. It compares active counts at several prefix
lengths against scalar computations.

The [predicate arithmetic probe](../tools/test-aarch64-sve-inc.py)
checks boolean duplication, selection, break propagation and saturating
increments and decrements by the active count. It covers signed and
unsigned 32- and 64-bit scalar results near their limits.

### AArch64 local SVE integer arrays

Single scalable data vectors can use a private 256-byte stack slot.
Predicated loads zero inactive lanes and stores leave inactive memory
untouched. The [array probe](../tools/test-aarch64-sve-array.py) checks
the public stdarch load, store, broadcast, selection, arithmetic,
bitwise and min/max operations against scalar loops for integer elements
of 8, 16, 32 and 64 bits. It runs at O3 with inlined wrappers.

The [in-place probe](../tools/test-aarch64-sve-inplace.py) updates slices
with partial final vectors at O0 and O3. Both tests run at six vector
lengths on GNU/Linux and musl. They do not exercise scalable tuples or
direct scalable-vector arguments and returns.

The [reduction probe](../tools/test-aarch64-sve-reduce.py) checks
signed and unsigned comparisons followed by sums, min/max, bitwise
reductions and active-lane counts. It includes all-inactive masks and
64-bit wrapping sums.

The [floating-point probe](../tools/test-aarch64-sve-float.py) compares
masked f32 and f64 arithmetic, absolute value, negation, square roots,
ordered and unordered comparisons, selection and both min/max variants.
It checks result bits for finite values, infinities and signed zero.
For NaNs it checks classification. Both the reduction and floating-point
probes call inlined stdarch wrappers at O3 with the same six vector
lengths as the integer tests.

The [integer probe](../tools/test-aarch64-sve-integer.py) checks index
generation, saturating add and subtract, high-half multiplication,
absolute differences, absolute values, negation, bit counts, inversion
and bit reversal against scalar Rust at the four integer widths.

The [permutation probe](../tools/test-aarch64-sve-permute.py) checks
interleaving, deinterleaving, transposition, indexed lookup, splicing and
constant extraction on integer arrays. It also tests compaction of 32-
and 64-bit values selected by a comparison. Both tests use the public
stdarch API at O3.

The [reverse probe](../tools/test-aarch64-sve-reverse.py) reverses
predicates and data vectors and checks saturating vector increments and
decrements by a predicate count. The [width probe](../tools/test-aarch64-sve-width.py)
checks the scalar equivalents for all four predicate element widths,
including saturation at the 32-bit and 64-bit integer limits. These
tests also run at O3.

The [multiply-accumulate probe](../tools/test-aarch64-sve-fused.py)
checks four wrapping integer forms and eight fused floating-point forms
for inlined stdarch calls. The f32 and f64 cases include signed zeros,
nonfinite inputs and cancellation where rounding the product before
addition changes the expected result.

The [shift and division probe](../tools/test-aarch64-sve-shift.py)
checks lane-wise logical and arithmetic shifts and bit clearing, including
shift amounts at or above the lane width. It also checks both operand
orders for 32-bit and 64-bit signed and unsigned division, including
zero divisors and the most negative signed value divided by minus one.

### AArch64 absolute min/max and power-of-two scaling

The [NEON probe](../tools/test-aarch64-neon-ext.sh) compares `FAMIN`,
`FAMAX` and `FSCALE` against stock Rust at O0 and O3. Each run checks
7,260 lane results across five vector shapes, including signed zeros,
subnormal inputs, infinities and both NaN classes. `FSCALE` reads a
separate signed exponent per lane. These tests require GNU as and a
QEMU CPU supporting FEAT_FAMINMAX and FEAT_FP8. They ran with GNU
binutils 2.44 and QEMU 11.1.4 using `-cpu max`.

The [bfloat16 probe](../tools/test-aarch64-bf16-cvt.sh) uses
`-Ctarget-feature=+fp8` and exercises BFCVT in inline assembly. It
checks 327,680 binary32 inputs against round-to-nearest, ties-to-even,
and widens the result through Rust's `f32::from(f16b)`. For NaNs the
probe checks the class only.

### AArch64 vector table lookups and polynomial multiplication

Run `python3 tools/test-neon-lut.py "$root/bin/rustc" "$plugin"`
with a CPU model supporting FEAT_LUT. At O0 and O3 the probe checks
45 immediate forms of LUTI2 and LUTI4 over 256 input sets, comparing
both compilers against an integer model. The [PMUL probe](../tools/test-aarch64-pmul.sh)
compares all 65,536 input byte pairs with stock Rust using eight-
and sixteen-lane vectors.

### AArch64 rounding arithmetic

`python3 tools/test-aarch64-rdm.py "$root/bin/rustc" "$plugin"` requires
Unicorn and pyelftools. The test runs the stock and candidate functions
under the emulator's maximum AArch64 CPU model. Each side is checked
against integer arithmetic for 6,144 lane values across SQRDMULH
with rounding, SQRDMLAH and SQRDMLSH. The corpus covers signed 16-bit
and 32-bit lanes in both vector widths, ties and saturation after
accumulation. It checks the returned values only. The expanded CLIF
arithmetic does not update the architectural FPSR saturation flag.

### AArch64 vector shifts and byte fills

`python3 tools/test-neon-shift.py "$root/bin/rustc" "$plugin"` exercises
72 vector intrinsic forms. It compares each backend with a wide integer
model over every signed byte shift count for variable shifts and the
largest legal immediate for SQSHLU. Saturation is checked on the result
lanes only. The FPSR flag is not updated. Scalar intrinsics and narrowing
shifts are separate operations outside this test.

`python3 tools/test-aarch64-fill.py "$root/bin/rustc" "$plugin"` exercises
optimized byte repeats of 1 through 64 bytes on AArch64 Linux with NEON.
The emulator checks all 16 destination offsets with three byte values
and verifies guard bytes on both sides. Both probes require Unicorn and
pyelftools and reject unresolved relocations in the extracted functions.

The NEON shift probe additionally compares 48 vector forms of signed
and unsigned absolute difference, halving sum, rounded halving sum and
halving difference. It checks 3,072 arithmetic lane values per backend.
A further 38 scalar and vector forms cover signed saturating absolute
value and negation, and mixed-sign saturating addition. The mixed-sign
cases include signed minima and unsigned maxima at all vector widths.

Run `python3 tools/test-aarch64-narrow.py "$root/bin/rustc" "$plugin"`
to compare 21 vector and two scalar right shift forms at every legal
immediate, nine saturating moves and six rounded high-half sums and
differences. The integer model checks 15,072 result lanes per backend,
including ties, saturation boundaries and wraparound. This probe also
excludes FPSR effects.

Run `python3 tools/test-aarch64-dot.py "$root/bin/rustc" "$plugin"`
to check widening sums, four-byte dot products and two-by-two matrix
multiply-accumulates. Inputs cover signed and unsigned bytes and
accumulator wraparound. With QEMU user mode and AArch64 GNU binutils on
PATH, both backends execute all 21 forms and check 2,688 lane results
each. Unicorn 2.1.4 cannot execute the five LLVM controls using I8MM.
Without QEMU or binutils, the script lists those skipped forms and checks
1,536 LLVM results. All candidate functions run under Unicorn.

Run `python3 tools/test-aarch64-table.py "$root/bin/rustc" "$plugin"`
to check TBL and TBX with one through four tables. Each backend executes
all 256 byte indices on both vector lengths, including 4,096 result bytes
and guard checks for short stores.

### AArch64 NEON floating-point operations

Run `python3 tools/test-aarch64-neon-fp.py "$root/bin/rustc" "$plugin"`
with the GNU cross linker and QEMU. The test compares 390 calls to public
`core::arch::aarch64` intrinsics on 512 sets of operands at optimization
levels 0 and 3. The processor must support FP16, FCMA, FHM, FRINTTS and JSCVT.
The cases include complex rotations, widening fused multiply-add and
multiply-subtract, half-precision absolute differences and comparisons,
rounding to integer ranges and narrowing to odd. Scalar integer cases
cover absolute value, saturating operations and rounded shifts.
Signed and unsigned fixed-point conversions run in both directions
with fraction widths of one bit, half the permitted maximum and the maximum.
The test compares the output bits directly, including NaN
payloads and signed zero. Both compilers run on the same CPU model
because reciprocal and square-root estimates can vary across CPUs.

For the scalar FP16 fixed-point overloads, the pinned LLVM backend
converts in a 16-bit SIMD lane even for 32- and 64-bit integer arguments
and results. Rustle matches the low input bits and the zeroed upper
result bits. The reference build disables SLP vectorization at level 3
because combining those calls causes an LLVM instruction-selection error.

The wrapper loads each scalar or vector at its declared width and
executes the corresponding Arm instruction. The four-lane f32 sum
uses two pairwise additions to preserve the order of rounding.

### AArch64 NEON structured loads and stores

Run `python3 tools/test-aarch64-memory.py "$root/bin/rustc" "$plugin"`
with the pinned AArch64 GNU sysroot, aarch64-linux-gnu-gcc, qemu-aarch64
and `QEMU_LD_PREFIX` set to the target runtime root. The test calls
`core::arch::aarch64` from an executable built separately with Rustle and
LLVM at optimization levels 0 and 3. It compares 366 results per build
with a byte model, including sentinel bytes around every store.

The cases use two to four vectors, both 64-bit and 128-bit, with signed
8-, 16-, 32- and 64-bit integers and 16-, 32- and 64-bit floats. They cover
sequential and interleaved access, replicated loads and the first and
last lanes. They do not check instruction selection or fault behavior.

### AArch64 NEON insertion, multiplication and conversion

Run `tools/test-aarch64-insert.py` and `tools/test-aarch64-fcvt.py` with
the pinned rustc and plugin paths. Both run Rustle and LLVM objects in
Unicorn and compare each result with a separate numerical model.

* Shift insertion across 240 immediate and vector combinations and three
  signed saturating doubling multiply-long forms cover 15,552 lanes per
  compiler.
* Conversion to signed and unsigned integers covers 48 scalar and vector
  forms and 2,688 lanes per compiler. Cases include ties, adjacent values,
  saturation boundaries, subnormal inputs, infinities and NaNs.

Run `tools/test-aarch64-abs.py` the same way for 4,096 comparisons and
absolute differences per compiler across 16 forms. NaN differences
are checked by classification without comparing payloads.

These checks cover result bits only. Floating-point and saturation status
flags remain unverified.

### x86-64 SIMD arguments

`python3 tools/test-win64-simd.py "$root/bin/rustc" "$plugin"` compares
MSVC, GNU and GNU-LLVM Windows objects and SysV objects from Linux,
Darwin and FreeBSD under Unicorn with pyelftools installed. Across 17 target and ABI combinations,
the harness checks 4,984 mixed calls and 2,492 LLVM controls. It exercises
register and stack placement, symbol decoration, payload bits, hidden
return pointers, alignment and nonvolatile registers. Single-lane cases
include signed and unsigned 64- and 128-bit integers, f16 and f128. Half vectors with one through eight lanes
exercise Windows spill slots and register placement. Direct
integer vectors and records containing a vector can use different register
banks even when they have identical sizes.

On x86-64 Linux, the pinned rustc passes a bare `Simd<u64, 1>` in a
general-purpose register. GCC passes its eight-byte vector in XMM. Use
`uint64_t` on the C side for the bare Rust argument and return value.
Wrapping the vector in a single-field `repr(C)` struct uses XMM on both
sides. [The GCC probe](../tools/ffi-varargs/vector.rs) exercises both
forms, including a named argument before the variadic arguments.

On GNU/Linux, `tools/test-big-simd-interop.py` links separate caller
and callee objects in both directions at O0 and O3. The default target
is x86-64. Cross runs need the corresponding GNU linker, target standard
library and QEMU user emulator.

```bash
for target in aarch64-unknown-linux-gnu riscv64gc-unknown-linux-gnu; do
  python3 tools/test-big-simd-interop.py "$root/bin/rustc" "$plugin" --target "$target"
done
```

On x86-64 Linux with AVX, GCC, Unicorn and pyelftools, run
`python3 tools/test-win64-wide.py "$root/bin/rustc" --llvm-control`
to check the LLVM calling convention independently. Replace
`--llvm-control` with `"$plugin"` to cross-call both compilers.
The harness runs ELF code and extracted Windows COFF functions on the
Linux host. AVX-512F is required for the 64-byte cases.

For Windows `vectorcall`, the probes cover aligned pointers to 32- and
64-byte vectors after the first six parameter slots, including the slot
used by a hidden result pointer. Other probes check binary128 lanes
returned in separate XMM registers. Windows x64 `vectorcall` functions
can send and receive 32-byte arguments in YMM0–5 and 64-byte arguments
in ZMM0–5. A COFF entry wrapper copies the incoming vectors into aligned
storage in its own stack frame and calls the private body. The wrapper
has PE unwind records. Named executable sections contain the public
entry and its private body. Frames of 4096 bytes or more use the target
stack probe before moving the stack pointer. The unwind record accounts
for the probe call. The linked tests exercise a caller and a callee with
600 trailing integer arguments. For the tested `C`, `win64` and `vectorcall` signatures,
32-byte and 64-byte vectors return through YMM0 and ZMM0 respectively.
The caller saves the result to private storage before clearing the upper
register lanes. The frame probe checks unwind records for both sides
of the call. Variadic `C` probes return wide vectors assembled from a
fixed double and unnamed doubles. The tests vary the number of named
arguments so that the cursor starts in a register slot or on the stack.

The COFF section probes compare short and long function section names
on x86-64 and AArch64 Windows MSVC. They include two functions in one
section and a decorated x86-64 vectorcall entry. The PE frame test
also links two vectorcall entries in a custom executable section.

### Named sections and thread-local storage

`tools/test-cross-objects.py` checks ELF section types, flags, initializer
bytes and constructor relocations on x86-64 FreeBSD, RV64GC Linux and
s390x Linux. The fixtures use `#[link_section]` for functions, zero-filled
data, and initialized and zero-filled thread-local variables. The x86-64
and AArch64 Darwin probes inspect the Mach-O sections and the relocation
counts on two thread-local variable descriptors. The Windows MSVC and
x86-64 UEFI probes distinguish zero-filled `.bss` from `.bss.x`, which
holds ordinary initialized data in COFF.

Run `python3 tools/test-macho-tls.py "$root/bin/rustc" "$plugin" --mix`
with Unicorn and rust-lld. For x86-64 and AArch64 Darwin this links a
caller and a separate TLS provider into a dylib. It checks local and
external descriptors, template bytes, zero fill and both directions of
interoperation with LLVM. Use `--llvm-control` in place of `"$plugin" --mix`
for the all-LLVM control. The fixture installs a test resolver and does
not run dyld.

Run `python3 tools/test-aarch64-tls.py "$root/bin/rustc" "$plugin"`
with Unicorn and the pinned rust-lld. The test links Windows DLLs for
ARM64 MSVC, GNU-LLVM and UWP MSVC, and x64 MSVC, GNU and Win7 GNU.
It compares LLVM and Rustle under emulation, switching between two thread
blocks. Each block contains initialized data, a named `.tls$` subsection,
a zero-initialized variable and an external variable from a second Rust
object. That object also supplies the loader's `_tls_index`. Windows ARM64
accesses the thread environment block through X18.

Run `python3 tools/test-coff-emutls.py "$root/bin/rustc" "$plugin"`
and repeat with `--llvm-control` in place of the plugin for explicit
emulated TLS. A test resolver returns the descriptor for inspection of
writability, size, alignment and initializer bytes. These tests use the
LLVM linker. Native loader behavior and the platform's per-thread
allocation remain unverified.

On x86-64 and AArch64 OpenHarmony, and on x86-64, AArch64 and RV64
Android and OpenBSD, the object probe checks the default emulated TLS
descriptor's size, alignment, writable storage and initializer relocation.
On x86-64 Cygwin it checks the descriptor and runtime symbols. These
checks do not exercise a platform loader or a target runtime.

With Unicorn and GNU ld.bfd for the tested architectures, run
`python3 tools/test-aarch64-musl-tls.py "$root/bin/rustc" "$plugin"`
and `python3 tools/test-riscv64-tls.py "$root/bin/rustc" "$plugin"`.
Repeat with `--llvm-control` in place of the plugin. Static x86-64 and
AArch64 musl links cover local-dynamic, initial-exec and local-exec.
RV64 GNU and musl cover initial-exec and local-exec with relaxation
disabled and a TLS offset above 4 KiB. Each image resolves a variable
in two synthetic thread blocks. These tests do not exercise native
thread setup or a dynamic loader.

For global-dynamic TLS descriptors on x86-64, AArch64 and RV64 Fuchsia
and RV64 Android, run
`python3 tools/test-elf-tlsdesc.py "$root/bin/rustc" "$plugin"`.
Repeat with `--llvm-control`. The probe links a shared object with
GNU ld.bfd and `-z defs`, then uses Unicorn to call a synthetic resolver
returning positive and negative offsets. The Android case explicitly
selects native global-dynamic TLS and preserves the emulated default.

### Windows static data imports

Run `python3 tools/test-aarch64-windows-imports.py "$root/bin/rustc" "$plugin"`
with the pinned toolchain. The producer exports a mutable static in a Rust
archive. The probe links a Rust consumer against the archive, then
checks the address and value in the PE image on x64 MSVC, x64 GNU,
ARM64 MSVC and x64 Cygwin. Both mixed compiler directions and a
Rustle-only pair are covered. The probe does not execute the image.

Run `python3 tools/test-aarch64-windows-dll.py "$root/bin/rustc" "$plugin"`
with Unicorn and the pinned toolchain to exercise DLL imports. The test
links a Rustle consumer to an LLVM provider's import library. On x64
MSVC, ARM64 MSVC and x64 GNU, it places two addresses in the import
table and checks the data address returned by the consumer. On MSVC
it also checks function addresses. MinGW permits a local thunk for
function pointers. This simulates import resolution without a Windows loader.

### Windows x64 frame recovery

`python3 tools/test-win64-frame.py "$root/bin/rustc" "$plugin"` links
DLLs with rust-lld and uses Unicorn to suspend 33 calls per backend
on each of MSVC and GNU. It decodes the linked PE unwind records to
recover the caller's stack pointer and nonvolatile GPRs and XMM registers,
then resumes execution to check the normal return. The emitter checks
spill instructions and uses RSP-based records above 240 bytes for
Windows fastcall and System V functions. Cases up to 1,100,000 bytes exercise large allocations
and far save offsets. The harness provides stack probe, memcpy and memset helpers.
Language-specific handlers and native Windows exception dispatch remain
unverified.

### x86-64 variadic calls

Run `python3 tools/test-win64-variadic.py "$root/bin/rustc" "$plugin"`
with Unicorn and pyelftools installed. Each of MSVC, GNU
and GNU-LLVM has 199 control calls, 199 Rustle caller cases and 199
Rustle callee cases. The fixtures include fixed floating-point slots,
indirect arguments, named SIMD arguments, direct vector returns and a hidden return pointer. These are COFF object
execution tests under emulation. No Windows runtime is linked.

The same variadic probe checks Darwin and the eleven additional LP64
SysV targets used by the aggregate test. Including Windows, it runs
5,970 mixed compiler calls and 2,985 control calls in total.

On an x86-64 Linux host, run
`python3 tools/test-sysv-va-aggregate.py "$root/bin/rustc" "$plugin"`
with a C compiler installed. For each backend, a native C driver performs
18 calls per target with Linux and FreeBSD objects. These checks exercise
fixed aggregates before variadic arguments in both directions, including
a hidden result pointer, exhausted register banks and 32-byte alignment.
The FreeBSD object runs with the Linux host driver and C runtime.

### Library stability labels and Cargo command inventory

```bash
LD_LIBRARY_PATH="$root/lib" python3 tools/library-inventory.py "$root" --control --backend "$plugin"
ohm=$(rustc +ohm --print sysroot)
LD_LIBRARY_PATH="$ohm/lib" python3 tools/library-inventory.py "$ohm" --control
```

The inventory reads direct stability attributes with a leading feature
name in the installed core, alloc and std source trees. It omits labels
generated through macros and declarations in other trees. The probe
enables labels in batches on one Vec and String function and splits
rejected batches to identify individual diagnostics. It adds the
required adt_const_params prerequisite for two gates. Each result is
a feature admission check on x86-64 Linux. It gives no assurance that
the APIs behind that gate execute correctly.

| Toolchain | Labels | Object emitted | Unknown feature E0635 | Cargo help commands |
| --- | ---: | ---: | ---: | ---: |
| Pinned nightly, stock and Rustle | 1,783 | 1,747 | 36 | 38 |
| Ohm distribution, stock | 1,751 | 1,716 | 35 | 40 |

All nightly admission outcomes agreed by name. The unknown labels include
platform-specific APIs. To compare with a separate host, pass the control
digest using `--expect` and omit `--control`. The digest covers the labels
and gate results only. The Cargo check isolates configuration and PATH,
excludes aliases and removed commands, and exercises help only. Ohm also
lists gc and worktree. This inventory does not execute their operations.

### Cargo platform queries

Cargo may query a platform belonging to an unselected workspace member.
The staged compiler includes the pinned default CPU features for 75
built-in ARM and Thumb platforms and 26 x86 platforms. It applies feature toggles
through rustc, including x86 `x87` and hard-float ARM `fpregs`.
Run `python3 tools/test-arm-cfg.py "$root/bin/rustc" "$plugin"` to compare
`target_arch`, `target_abi` and `target_feature` against the pinned compiler.
The same command checks another 107 built-in platforms, including PowerPC,
32-bit RISC-V and WebAssembly. These additional defaults apply only to
read-only platform queries and do not enable instruction emission.
The tables are generated by `tools/generate-arm-cfg.py`. This comparison
excludes backend-specific floating-point reliability flags and custom CPU
presets. The Cranelift backend cannot emit 32-bit ARM or x86 instructions.

To compare both Cargo wrappers with the same pinned stock compiler,
run the following from the repository root. Set `wrapper` to the native
`cargo-rustle` executable. Omit `--reference` for a discovery-only run
that needs no stock codegen backend.

```bash
python3 tools/test-cargo-platforms.py "$root/bin/rustc" "$plugin" "$wrapper" \
    --also-wrapper bin/rustle-cli.py --reference "$stock/bin/rustc"
```

The comparison covers the printed file names, sysroot, split-debug
settings, crate name and full cfg output, including floating-point
reliability flags. It compares bytes without sorting the lines.
For the pinned nightly both wrappers match all 336 effective platform
configurations and 335 defaults. Rustle selects a static CRT on
`riscv64gc-unknown-linux-musl`. The probe compares this target separately
with stock defaults and with `-Ctarget-feature=+crt-static -Clink-self-contained=yes`.
These counts describe discovery. Compiling and linking a program
requires separate target support.
