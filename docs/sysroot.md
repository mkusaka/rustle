# Rebuilding Rust's standard library with Cranelift

Rustle can use a separate set of target libraries built from the matching Rust sources. The target is `x86_64-unknown-linux-gnu`. Follow the [project setup](../README.md) to build Rustle and its adapter. Use a trusted compiler and matching backend. All commands below start in the repository root.

## Distribution backend

```sh
rustup component add --toolchain nightly-2026-11-13 rust-src rustc-codegen-cranelift-preview
unset RUSTLE_STD_RUSTC RUSTLE_CLIF_BACKEND RUSTLE_MODE RUSTLE_OHM_MIR
tools/build-sysroot.sh
export RUSTLE_ENGINE=cranelift RUSTLE_SYSROOT="$PWD/target/sysroot"
cargo +nightly-2026-11-13 rustle test --manifest-path examples/hosted/Cargo.toml
```

This route uses the distributed Cranelift backend's abort strategy. The CLI uses subprocess isolation for tests, including `#[should_panic]`. Ordinary panics terminate the process. `catch_unwind` cannot recover and cleanup on panic is unavailable. A panic in a procedural macro compiled with this strategy may terminate rustc. The distributed Cranelift backend can invoke LLVM to assemble Rust assembly blocks. Use the custom backend below to route assembly through GNU as.

## Experimental unwinding

The compiler sources shipped with the pinned `rustc-dev` include the Cranelift backend and its dependency lockfile. [The backend builder](../tools/build-cranelift.sh) enables `unwinding` and `inline_asm_sym`, replaces the recursive LLVM assembler path with GNU as, rejects unsupported LLVM intrinsics during code generation and tests both inline and global assembly. This needs the same components as above plus `rustc-dev`. Cargo may download locked dependencies on the first run.

```sh
tools/build-cranelift.sh
export RUSTLE_CLIF_BACKEND="$PWD/target/tools/librustc_codegen_cranelift.so"
tools/build-sysroot.sh target/sysroot-unwind
export RUSTLE_ENGINE=cranelift RUSTLE_SYSROOT="$PWD/target/sysroot-unwind"
cargo +nightly-2026-11-13 rustle test --manifest-path examples/hosted/Cargo.toml
```

An external backend needs a sibling file named by appending `.rustc-version` to the full library name. The builder writes the exact bytes of the selected compiler's `-vV` output, including its trailing newline. The stamp identifies a trusted build configured for unwinding. A version match alone cannot guarantee compatibility with a different compiler build. Keep the backend, stamp, compiler, Rustle plugin and sysroot together.

## What the script checks

[The sysroot builder](../tools/build-sysroot.sh) runs Cargo offline against the compiler's vendored `library/sysroot` workspace. The compiler wrapper selects Cranelift for target crates and host build scripts and selects GCC with GNU ld.bfd for linking. Target crates get an empty sysroot during compilation so they cannot resolve the installed Rust standard library. The compiler-only `proc_macro` bridge is built at optimization level zero to reduce bootstrap time. Only freshly generated target rlibs and metadata are staged. Cargo's host build scripts still bootstrap against the compiler's own host libraries.

The builder validates core, compiler builtins, allocation, the standard library, panic runtimes, proc-macro support and libtest. It executes allocation and expected-panic tests before publishing the directory. The unwinding route additionally checks a destructor during panic recovery. `rustle-sysroot.json` records the compiler version, target, backend name and SHA-256 digest, panic strategy and built crate names. Always use a new destination to avoid mixing revisions.

The standard rustup compiler process can still load LLVM, and its prebuilt host libraries may contain LLVM-generated code. To use another matching compiler, set `RUSTLE_STD_RUSTC` to its absolute executable path. The build uses that compiler's Cargo, sources, host libraries and backend. See [the host bootstrap](../tools/bootstrap-host.sh) and [portable build](../tools/build-portable.sh). Rebuilding a sysroot does not guarantee that every Rust feature is implemented by Cranelift or Quick.

## Reuse a stage-0 sysroot for development

A debug build of stage-1 rustc can spend several minutes checking just the core library. To reuse a sysroot from the experimental unwinding procedure, first build [the matching host](host.md). Start in the repository root and use a new output directory.

```sh
tools/pair-sysroot.sh target/sysroot-unwind \
    target/tools/librustc_codegen_cranelift.so target/host target/sysroot-paired
```

To pair while building a new portable distribution, supply the same inputs directly to the portable builder.

```sh
RUSTLE_BOOTSTRAP_SYSROOT="$PWD/target/sysroot-unwind" \
RUSTLE_BOOTSTRAP_CLIF="$PWD/target/tools/librustc_codegen_cranelift.so" \
    tools/build-portable.sh target/host target/portable
```

The pairing tool compares the pinned compiler commit, release and target, verifies the producer backend digest and both version stamps, and copies the target libraries. It runs the allocation, libtest and unwind checks using the consumer compiler. It also compiles a procedural macro, loads it into the consumer compiler and runs an application that invokes it. Only a successful run publishes the directory.

The original `rustle-sysroot.json` stays byte-for-byte intact. A separate `rustle-consumer.json` records the consumer compiler identity and backend digest and identifies the original manifest by SHA-256. After activating a portable build for that host, set `RUSTLE_SYSROOT` to the absolute path of the paired directory to use it. Pairing is a compatibility check. It does not certify the origins of untrusted libraries or establish ABI compatibility for every crate. A paired build still uses a stage-0 compiler when producing the target libraries.

## Comparing the Rust library suites

The portable builder stages the source tree separately. In that copy,
unit values implement the internal bytewise equality marker. Every pair
of units compares equal, so this lets the standard slice comparison
check the lengths without traversing up to `usize::MAX` elements. The
optimization excludes other zero-sized types, which can implement
custom equality. The [sysroot smoke tests](../tools/sysroot-smoke.rs)
exercise both cases. The producer manifest records `unit_bytewise_eq`.
The compiler also remaps source paths in target metadata and diagnostics.
This does not remove paths embedded explicitly as string data.

After building a fresh portable host and target library, run the comparison
in the repository from a shell with the pinned rustup nightly and rust-src.

```sh
python3 tools/test-rust-library.py --suite coretests
python3 tools/test-rust-library.py --suite alloctests
python3 tools/test-rust-library.py --suite stdtests
```

The runner copies the upstream test packages unchanged, resolves the three
vendored dependencies offline and compares test names and outcomes with
stock rustc. The control enables optimization for the maximal unit-slice
tests. The Rustle side uses the development profile and checks the loader
trace as well as the code generation observations. By default the runner checks
the main `coretests` and `alloctests` integration targets.

The optional `stdtests` suite copies `std/tests` into a standalone package
with the pinned manifest's test targets and random-number dependencies.
Both compilers enable the missing `sync_poison_mod` gate for test crates
through `-Zcrate-attr`. The comparison also requires the separate pipe
subprocess test to complete. This suite covers integration tests only.
It excludes unit tests embedded in `std/src`.

The upstream `oneshot::recv_timeout_before_send` stays ignored because its
one-second scheduling assumption can fail on a busy runner. A separate
Rustle test holds the sender until the first timeout, then checks delivery
through the returned receiver without assuming when the worker will run.
`oneshot_timeout_then_send` reports that result outside the upstream counts.

The sort tests in `alloctests` normally reseed every ten seconds. The
comparison sets `OVERRIDE_SEED=20261113` on both sides by default. Supply
another unsigned 64-bit value to exercise a different sequence. On failure,
CI reports error categories and failed test identifiers matched against the
reference run. Compiler output and panic messages stay out of the audit log.

### Recorded results on x86-64 GNU/Linux

These development runs used the pinned 2026-11-13 nightly as the control.
The `coretests` run used the [portable CI host](https://github.com/mkusaka/rustle/actions/runs/52357476446).
The remaining runs used a local Cranelift-only host with a paired Cranelift
sysroot, after the anonymous constant pooling fix. Test names and outcomes
matched for each target. The counts include dependencies in the compiler
trace, and exclude the LLVM control from the loader audit.

| Target | Passed | Ignored | Quick functions | Cranelift items | LLVM items |
| --- | ---: | ---: | ---: | ---: | ---: |
| coretests | 3,043 | 2 | 24 | 46,044 | 0 |
| alloctests | 1,502 | 0 | 10 | 30,982 | 0 |
| std integration tests | 483 | 1 | 7 | 17,326 | 0 |

The separate pipe harness also completed on both compilers. The 29 loader
logs for `alloctests` and 193 for `stdtests` showed no LLVM or Clang library
initialization. The suites were run at different development revisions.
Repeat the commands above when changing the backend or the sysroot.

### Compiler rebuilt with Cranelift

In [one CI run](https://github.com/mkusaka/rustle/actions/runs/52385805234/job/162037578429)
the first Cranelift host built the second compiler. The second host built
rustdoc, Rustle and the target standard library. All three integration
suites matched the LLVM control in that run, with 5,028 passes and three
ignored tests. The five external packages (shlex, cfg-if, autocfg,
rustc-demangle and rustfilt) matched in 102 tests. The two local fixtures
matched in another 13. The [per-target results](../benchmarks/reseed.json)
exclude compiler bootstrap from the loader audit. This run reused the
first host's standard library and Cargo executable.

[The follow-up run](https://github.com/mkusaka/rustle/actions/runs/52387811744/job/162044440028)
also built the second compiler's host standard library with Cranelift.
The static and dynamic host smoke tests passed five cases each.
The [recorded checks](../benchmarks/reseed-std.json) show the same
5,028 passes, three ignored tests and 115 matching fixture and package
tests. This stage still copied Cargo from the seed. Neither run tested
the unit tests embedded in the standard library source.

### Unit tests inside std

Run `python3 tools/test-std-unit.py` after the portable build to compare
a fixed offline subset of tests embedded in `std/src`. The harness copies
the pinned sources and build script into a temporary package, uses the
vendored random-number dependencies and binds each compiler to its own
sysroot libraries. The normal std library supplies lang items under
`cfg(test)`. The audit checks compiler and linker loads while building
the Rustle harness. Both binaries run separately with a private working
directory, a minimal environment and one test thread.

Both compilers must discover the same 470 tests and six benchmarks.
The harness selects 387 entries by name and compares libtest JSON
outcomes, including upstream ignores. The selection leaves out 89
entries involving network access, name resolution and socket operations.
It includes anonymous socket pairs and runs selected benchmarks once in
test mode. Run this on an isolated GNU/Linux development machine with
GNU coreutils. The suite starts subprocesses and exercises process-group,
filesystem and signal behavior.

### Rebuilding the host tools together

[The combined CI run](https://github.com/mkusaka/rustle/actions/runs/52399358571/job/162083586361)
rebuilt the compiler, rustdoc, static and shared host standard libraries
and Cargo with Cranelift after the initial nightly bootstrap.
The [recorded checks](../benchmarks/reseed-all.json) matched the LLVM
control on 5,028 integration tests and 386 offline std unit and benchmark
cases. Four more entries were ignored and the offline selection excluded
89 entries. The two fixtures and five external packages matched on 115
tests. No LLVM load was observed in the audited Rustle builds. This
observation excludes the initial bootstrap and the LLVM control builds.

## Comparing rustc run-pass tests

Use the staged host, portable product and the same source archive as
`tools/bootstrap-host.sh`. With `RUSTLE_HOST_ARCHIVE` pointing to the
2026-11-13 `rustc-nightly-src.tar.xz`, run

```sh
python3 tools/test-rust-run-pass.py "$RUSTLE_HOST_ARCHIVE"
```

The driver checks the archive digest and runs 325 upstream
`tests/ui` programs on x86-64 GNU/Linux. These cover Rust and C ABIs,
inline assembly, async traits, coroutines, packed drops, SIMD, constant
evaluation, thread-local storage and unwinding across assembly frames.
Each source becomes an unchanged Cargo binary with its declared edition.
The nightly LLVM control and staged `cargo rustle build` use separate
targets. Both binaries must succeed. By default stdout and stderr must match.
Backtraces are disabled. In panic diagnostics the driver renumbers OS
thread IDs in order of first appearance, preserving the thread names,
source locations and messages.
Only the Rustle build and execution undergo the loader audit for LLVM,
Clang and LLD. The driver also checks Rustle's codegen trace for every
case. Some fixtures use their upstream module trees or specific revisions.

Add `--auxiliary` for 61 more comparisons. These include 33 ABI tests
linked against Rust's upstream C helpers, 24 SIMD tests using the
upstream `minisimd.rs`, a macro test linked to the C helpers, both revisions of `asm/cfg.rs` and the x86-64
revision of `asm/label-operand.rs`. The driver builds the C helpers
with GCC and gcc-ar under the same loader audit and links the same
archive into both binaries. GNU tar extracts just the selected files
from the checksum-verified source archive. Only the LLVM control needs
the pinned nightly installed in rustup. No default toolchain is needed.

Use `--rust-auxiliary` separately to run 265 upstream tests with Rust path
dependencies. The driver stages each helper as a local library or procedural
macro using its declared edition and a generated lockfile. Both Cargo runs
build offline. The fixtures include transitive dependencies and C helpers.

For the 265 auxiliary cases on GNU/Linux AArch64 and RV64, use the
pinned nightly with the Cranelift plugin and target libraries installed.
The runner builds both the host procedural macros and the target code
with the selected backend. It checks the compiler invocations in Cargo's
verbose output before comparing the two executions. The target GNU C
compiler and archiver must be on PATH. A non-native host also needs
QEMU user mode. Set `QEMU_AARCH64_LD_PREFIX` or `QEMU_RISCV64_LD_PREFIX`
if the target C libraries are outside the usual cross-toolchain directory.

```bash
python3 tools/test-cross-aux.py "$plugin" "$RUSTLE_HOST_ARCHIVE" --arch aarch64
python3 tools/test-cross-aux.py "$plugin" "$RUSTLE_HOST_ARCHIVE" --arch riscv64 --shard 1 8
```

Run all eight indices for the full sharded selection. For a single test
use `--case proc-macro/custom-attr-only-one-derive.rs` instead of a shard.

Two other suites use the same cross-target Cargo runner. Select
`--suite results` for 32 programs with upstream output expectations, or
`--suite revisions` for 220 configurations with per-revision editions,
compiler flags and checks. Four SIGPIPE configurations explicitly ignore
cross-compilation. Use `--case path/to/test.rs:revision` for one revision.

For drivers that require native process creation, signal handling or
backtraces, stage the ELF suite and run it on the target Linux kernel.
A full-system emulator also works. The script compares exit status, stdout
and stderr. It normalizes OS thread numbers in panic messages and checks
both child stack-overflow diagnostics. The suite selects 17 AArch64 and
14 RV64 tests, respecting the upstream target and cross-compilation guards.

```bash
python3 tools/test-cross-aux.py "$plugin" "$RUSTLE_HOST_ARCHIVE" --arch aarch64 --stage-elf elf-arm64
# Copy the directory to the target, then run
./elf-arm64/run.sh
```

For upstream build-pass tests, compile with the plugin and the stock
compiler, then inspect the ELF entry point or the relocatable code in the
rlib. These tests never execute the programs. Seven x86-only tests are
excluded. AArch64 has 189 tests, including 12 libraries. RV64 has 188,
including 11 libraries. The omitted naked-function library contains only
x86-64 and AArch64 functions, so it emits no RV64 code.

```bash
python3 tools/rust-ui-build.py "$plugin" "$RUSTLE_HOST_ARCHIVE" --arch aarch64
python3 tools/rust-ui-build.py "$plugin" "$RUSTLE_HOST_ARCHIVE" --arch riscv64 --shard 1 8
```

Use `--additional` for a separate scan of standalone run-pass sources.
The scanner reports how many files it excludes for unsupported directives,
external source dependencies, known helper modules and existing coverage.
On this pin the scan selects 2,628 x86-64, 2,632 AArch64 and 2,626 RV64
programs. It preserves combined optimization, MIR validation, debug and
overflow-check options in their original order. Test sources stay intact.
For fixtures using the internal libc crate, the runner selects the target
rlib and any matching metadata file to avoid compiler-only metadata.

A small set of tests needs output checks specific to the fixture. Threaded
tests validate message counts and ordering constraints on both executions.
Two pointer tests check output syntax, alignment and, for two live objects,
non-overlap. A nested panic test requires matching panic diagnostics and
a backtrace on both sides, allowing the stack frames to differ. The concurrent panic hook test checks each
execution against the messages and sites allowed by its joined worker
groups. Workers can observe another thread's silent hook. The child
panic test normalizes thread IDs in its printed subprocess report.
The no-runtime test runs without a searchable `test` executable and must
not print a failed child report. The string-slice match test receives the same
argv[0] on both sides. A formatter panic comparison removes only the sysroot
prefix from the location of the same core I/O source file.

The following suites run individually on the pinned source archive.

- `--panics` selects 105 standalone run-fail tests. Both executions must exit
  with code 101 and report the required literal patterns in order. For the
  bounds overflow fixture the reported index must agree with the runtime
  address and element width.
- `--libtest` runs 40 test configurations via Cargo, including custom test
  frameworks, filters and list modes. Some fixtures include expected output.
  Timing fields in libtest summaries are normalized.
- `--check-run-results` checks another 32 binaries against both upstream
  output streams, including empty streams. It expands the fixture directory
  placeholder in the debug macro snapshot. Four async closure programs
  use the upstream executor and compare capture, clone and drop behavior
  against the original stdout snapshots.
- `--revisions` runs complete or explicitly selected configurations, including edition
  ranges, trait solvers, MIR settings and method lookup combinations.
  Drop order comparisons exercise the original 2021 and 2024 programs
  without applying or validating the separate rustfix migration edits.
  The runner also checks the expected warning counts for array and boxed
  slice iteration and `f32` fallback, runs both extern path forms against
  a local helper crate and checks signed enum discriminants. It does not
  check pretty-printer output.
  Float classification runs with optimizations, with MIR optimization
  disabled and in constant evaluation, including the optional `f16` and
  `f128` branches when enabled by the compiler.
- `--compiler-options` also exercises helper executables, native linkage,
  procedural macros, compile-time environments and signal handling.
  It runs ten selected programs from `tests/mir-opt` and compares their
  behavior, including calls through trait objects, async closure shims,
  borrows across await points, async destruction and custom MIR references.
  It also compiles three unmodified MIR fixtures as libraries. Separate
  test binaries check the values yielded and returned by a resumed
  coroutine, calls through a trait object with an associated type, and
  polling a completed future with `-Zasync-panic=false`.
  These runs check the programs' own assertions and compare both output
  streams. They do not validate MIR snapshots or FileCheck patterns.
- `--build-pass` compares 184 binary and 12 library builds. Cases include
  higher-ranked trait bounds, async closure coercions and object method
  resolution under the next trait solver, plus MIR optimization levels
  2 through 4 and explicit global value numbering. Each binary build must
  produce a fresh x86-64 ELF executable whose entry point lies in a
  file-backed executable segment. Library archives must contain x86-64 relocatable objects with
  nonempty executable text. The harness never runs these binaries.
- `--elf` runs 22 x86-64 Linux cases covering stack probes, alternate
  signal stacks, unwinding, explicit tail calls, symbol versions and linkage.
  The glibc fixture imports two versions of `nftw` and checks their different
  behavior at runtime.

The separate object check compiles 1,231 pinned fixtures with both compilers.
It requires relocatable x86-64 ELF objects. It does not check the LLVM IR
patterns, optimized assembly or execution of those objects. Run it from the
checkout root with a staged compiler and the same source archive.

```bash
python3 tools/test-rust-objects.py "$RUSTLE_HOST_ARCHIVE" target/host/bin/rustc \
  target/host/lib/rustlib/x86_64-unknown-linux-gnu/codegen-backends/librustc_codegen_cranelift-*.so
```

### Cross-target run-pass checks

On a GNU/Linux x86-64 host with the pinned ARM64 and RV64 standard
libraries, install both cross GCC toolchains and QEMU user emulation.
Use the same checksum-pinned Rust archive as the native run-pass suite.

```bash
plugin=target/tools/librustc_codegen_cranelift.so
python3 tools/test-cross-ui.py "$plugin" "$RUSTLE_HOST_ARCHIVE"
tools/test-cross-unwind.sh "$plugin" aarch64
tools/test-cross-unwind.sh "$plugin" riscv64
tools/test-riscv64-frame.sh "$plugin"
```

The UI driver builds the unmodified sources twice per target, with the
stock LLVM backend and the Rustle Cranelift plugin. It checks successful
execution and compares stdout and stderr after normalizing panic thread
IDs. The 61 shared cases cover async cancellation and drop order, panic
cleanup, const-generic type names, atomics, volatile accesses, packed fields, trait objects, SIMD,
FFI and the target-specific revision of `asm/label-operand.rs`. Five
C variadic programs exercise list copies, inherent and trait methods and
round trips including `f128`. The ABI programs also cover foreign types,
position-independent code and unwinding with `rust-preserve-none`.
There are 11 multi-file programs. Each build receives a fresh module tree so relative paths
and nested imports resolve independently. Six more ARM64
cases cover bfloat16 conversions and formatting, constants, symbol references,
unwinding, register widths and half-precision assembly. Override `QEMU_AARCH64_LD_PREFIX` or
`QEMU_RISCV64_LD_PREFIX` to use a different guest library directory.

The default cross run also builds 29 programs with `rustc --test` on
each target. Add `--libtest` to run just these programs. Six have
upstream output files for test selection, summaries or listing formats.
The runner checks both backends against those files and compares the two
runs after normalizing test durations and panic thread IDs. It preserves
source locations in JSON listings. Under QEMU the MPSC stress test gets
20 minutes per backend because it creates 20,400 worker threads.
The separate Cargo suite covers auxiliary runners, revision matrices
and the process test that launches external programs.

Run the upstream SIMD fixtures with the original `auxiliary/minisimd.rs`
on both targets or select one using `--arch aarch64` or `--arch riscv64`.

```bash
python3 tools/test-cross-ui.py "$plugin" "$RUSTLE_HOST_ARCHIVE" --minisimd
```

These 23 cases cover floating-point and saturating arithmetic, casts,
comparisons, masks, reductions, gather and scatter operations, and
packed layouts. Each build uses a fresh copy of the relative source
tree. The x86 target-feature fixture launches subprocesses for SSE,
AVX and AVX-512 and stays in the native test suite.

For broader checks, select one architecture and use the same archive.
The discovery rules recognize that architecture's compiletest directives
and exclude the existing curated native fixtures and supporting modules.
The runner reports the number selected and the exclusions. For example,
run all eligible ARM64 programs or the first of eight RV64 shards with

```bash
python3 tools/test-cross-ui.py "$plugin" "$RUSTLE_HOST_ARCHIVE" --arch aarch64 --discover
python3 tools/test-cross-ui.py "$plugin" "$RUSTLE_HOST_ARCHIVE" --arch riscv64 --discover --shard 1 8
```

Shards interleave sorted relative paths. Run indices 1 through 8 with
the same pinned archive to cover that selection. Each failed control,
candidate or output comparison fails the shard. A matching native
host runs the binaries directly with the system GCC. On QEMU without
binfmt registration, use `--subprocess exclude` and run the complementary
`--subprocess only` selection on the target host. The default includes
both sets. A child that cannot execute a foreign binary fails the test.

Use `--panics` in place of `--discover` for standalone `run-fail` tests
with literal `error-pattern` directives. The runner preserves each source
file and checks that each backend independently exits with status 101
and prints all required diagnostics to stderr in order. It then compares
the two outputs with the same thread ID normalization as for passing
programs. Sharding and subprocess selection work in both modes.

```bash
python3 tools/test-cross-ui.py "$plugin" "$RUSTLE_HOST_ARCHIVE" --arch aarch64 --panics
python3 tools/test-cross-ui.py "$plugin" "$RUSTLE_HOST_ARCHIVE" --arch riscv64 --panics
```

The separate RV64 frame test exercises wrapping arithmetic, including
copies with larger stack frames. It checks that branch veneers cannot
overwrite a pending stack adjustment during function entry or return.

## Shared target std and offline builds

New portable builds keep the target `libstd` shared library alongside its
rlib. This allows Cargo projects with multiple Rust dylib dependencies to
use a single copy of std. The target uses a distinct Cargo metadata suffix
to avoid colliding with the compiler's own shared library. Cargo sets the
runtime search path for `run` and `test`. When launching a dynamically
linked executable directly, also include the target library directory
and any project dylibs in the loader path.

For an explicitly paired, prebuilt sysroot, the available artifacts depend
on the producer. Rebuild the portable product from source for shared std.

After `tools/build-portable.sh`, exercise both normal Cargo and libtest
with the bundled library sources and a local procedural macro.

```bash
bash tools/test-build-std.sh
```

This starts with an empty Cargo home and a fresh target directory.
It checks the compiler traces, dynamic loader logs and rebuilt native
artifacts. The first compile can be slow. To use non-default directories,
pass the host and portable directories in that order.

On x86-64 and AArch64 GNU/Linux, the check exercises all four native TLS
models against the installed sysroot. It inspects unlinked archive
relocations before the linker can relax them and checks thread isolation
and destructor counts at runtime. On x86-64 it also rebuilds and runs
the standard library with emulated TLS.

## Comparing x86 intrinsics

Run `python3 tools/test-core-arch.py --fetch` with the pinned nightly,
rust-src and the portable product. Subsequent runs can omit `--fetch`.
The driver builds the upstream core_arch tests twice with isolated
build directories. It keeps the Rust sources intact and omits Windows
and WebAssembly test dependencies on Linux. It compares test names
and outcomes, including CPU-dependent skips, and audits the Rustle
process tree for LLVM loads. Instruction spelling checks are disabled
because the two backends can emit different equivalent instructions.
The comparison covers the available CPU features only.
