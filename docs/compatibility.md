# Ordinary Cargo projects

See the [compatibility matrix](compatibility-matrix.md) for tested configurations and open gaps.

Build the CLI, native plugin and adapter as described in the [setup guide](../README.md). Keep the plugin path and both tool directories on your environment's search paths as shown there. No project manifest, entry point or source changes are required for ordinary Rust binaries and tests on x86-64 Linux.

```sh
unset RUSTLE_ENGINE RUSTLE_MODE RUSTLE_OHM_MIR RUSTLE_EXTENDED RUSTLE_SHARE_GENERICS
cargo rustle run -- --help
cargo rustle test
cargo rustle test --lib
cargo rustle test --release -- --list
```

These examples assume the corresponding targets exist. Cargo still selects packages and features. Use `-p NAME`, `--bin NAME`, `--example NAME` and `--manifest-path` as usual. Everything after `--` goes to the runnable binary or test harness. Rustle keeps its artifacts under an isolated target directory. Project configuration and build scripts are trusted code.

## Verify mixed code generation

The [byte filter](../examples/hosted) is a regular Cargo package with a library, binary, unit tests, an integration test and a doctest. Run these commands from the checkout root after setup.

```sh
cd examples/hosted
export RUSTLE_TRACE=1
printf 'Hello\n' | cargo rustle run -- 32
cargo rustle test
printf 'Rustle\n' | cargo rustle run --release -- 32
cargo rustle test --release
```

The filter writes `hELLO` and `rUSTLE` respectively, preserving the newline. It reads stdin into a `Vec<u8>`, mutates a borrowed slice and writes stdout. Its scalar transform and line-ending check are candidates for Rattle Quick. Unit tests check both functions on every byte value.

Rustle reports the selected backend on stderr. Set `RUSTLE_TRACE=1` to see a per-compilation JSON record with `hosted`, `backend`, `cranelift_items`, `llvm_items` and `rattle_functions`. A binary and its library produce separate records. Look for nonzero `rattle_functions` on the library in this example. The application may have zero eligible functions. Cargo can reuse an unchanged result or replay diagnostics. Check Cargo's `fresh` field in `--message-format=json` output when counting newly compiled targets.

## Compare published crates

With the portable host and pinned stock nightly installed, run these
optional suites from the checkout root. Each selection uses a published
crate archive with a pinned SHA-256 checksum and its original lockfile.

```sh
python3 tools/verify-cranelift.py --portable target/portable --compare --fetch \
  --package aho-corasick --package memchr --package clru
```

| Package | Cargo selection | Expected passes | Coverage |
| --- | --- | ---: | --- |
| aho-corasick 1.1.4 | `test --lib` | 163 | Automata, overlapping matches and packed searches |
| memchr 2.8.4 | `test --lib` | 142 | Forward and reverse byte searches, substring search and iterators |
| clru 0.6.3 | `test` | 51 | Weighted cache eviction, borrowed keys, iterators and two doctests |

Omit `--fetch` once the Cargo cache contains the packages and dependencies.
Each build runs offline with separate artifacts. The runner compares test
names and outcomes and checks that the Rustle run loads no LLVM, Clang or
LLD. The `memchr` test build can use Cranelift for every item. Its optimized
build and generated packed-pair tests share a 30-minute timeout.
Randomized tests can generate different inputs across runs. A passing test may skip
an instruction path that the host CPU lacks.

The [SIMD streaming check](simd.md#streaming-utf-8-validation) additionally
requires AVX2 and SSE4.2. All four suites require explicit selection.

### Profile packed-pair execution

On x86-64 Linux, use the same pinned `memchr` archive to compare a long
test workload without waiting for the full suite. Supply a matching host
and portable product. No toolchain registration is required.

```sh
python3 tools/bench-packedpair.py --host target/host --portable target/portable --samples 4
```

Add `--fetch` for an empty Cargo cache. The tool creates a temporary binary
crate using the original generator and `arch::all::packedpair::Finder`.
It takes the first 120,000 cases from each of five seeds. This favors short
needles. Each run includes data generation, allocation, finder construction
and search. It checks each applicable match against the generated answer,
then compares counts, total haystack bytes, summed match positions and AVX2
detection with stock LLVM. Runtime dispatch also works without AVX2.

The two offline Cargo builds use separate targets and the test profile.
The runner checks optimization level 3, debug assertions and overflow
checks. It disables debug info and incremental compilation for both builds
and omits QuickCheck and libtest. The loader audit covers the Rustle build.
Timing covers executable launches only. JSON reports individual runs and
medians for wall time and child CPU time (user plus system). Choose an even
number of samples per compiler to balance execution order. Use the samples
to assess variation under load. For correctness coverage, run the full
`--package memchr` comparison above.

## Upstream compiler fixtures

The nightly source archive is pinned by SHA-256 in
`tools/test-rust-run-pass.py`. On x86-64 GNU/Linux the `--elf` suite
compares alignment, symbol visibility, backtraces and tail-call diagnostics.
The `--build-pass` suite inspects linked binaries and archive members without
executing them. Run the additional object checks with a staged host:

```sh
python3 tools/test-rust-objects.py "$RUSTLE_HOST_ARCHIVE" target/host/bin/rustc \
  target/host/lib/rustlib/x86_64-unknown-linux-gnu/codegen-backends/librustc_codegen_cranelift-*.so
```

Each of the 1,231 pinned sources must produce a fresh relocatable x86-64 ELF
object with both compilers. This checks code generation only. It does not
run upstream FileCheck directives or the build scripts from run-make.

Run `tools/test-rust-lto.py` with the same three arguments to compare
15 LTO fixtures and two backtrace fixtures covering native thin and fat LTO, dynamic linkage,
thread destructors, global allocation and panic strategies. The driver
uses the pinned compiler flags, compiles dependencies separately and
checks exit status and both output streams. The abort case normalizes
the child thread ID. The backtrace checks validate helper line numbers and
callback locations across a dynamically linked library. The `--compiler-options` suite of
`test-rust-run-pass.py` covers additional Cargo projects, including
proc macros, EII and helper executables.

### Large stack frames

The staged SysV adapter can reserve oversized array, tuple and ADT locals in the
caller frame for Rust and C functions with integer, pointer, floating-point and aggregate
arguments. The adapter uses the classified SysV parameter list for
register pairs, memory arguments and padding before spilled 128-bit
integers. Adapted wide-vector parameters use a separate path. The adapter preserves the order of spilled SysV arguments
and accounts for a hidden return pointer. It also handles nonempty local
arrays, tuples and ADTs with alignment of at least 4,096 bytes. For a C or sysv64 call with
one by-value aggregate aligned to at least 4,096 bytes, the adapter
copies the aggregate to aligned stack storage. Additional scalar
arguments can use up to four general-purpose registers (including a
hidden return pointer) and eight floating-point registers. Both GCC
callers and Rust callers can receive scalar and indirect results. Both forms probe each page. Compiling a function with a
large frame does not increase the thread stack limit. Other signatures
remain subject to Cranelift's stack and argument size limits.

On GNU/Linux x86-64, AArch64 and RV64GC and on AArch64 and RV64GC
Linux with musl, optimized builds at levels
2 and 3 without debug information can forward a complete byte fill to
its final destination. This removes temporary stack copies of at least
4 KiB when no other access observes the slot. Partial fills and escaped
pointers retain their original storage. The RV64 [frame test](../tools/test-riscv64-frame.sh)
compares LLVM and Rustle on a 64 KiB thread stack with a 128 KiB array,
then checks escaped pointers and partial writes. Run
`python3 tools/test-musl-forward-fill.py "$root/bin/rustc" "$plugin"`
to check both static musl targets at both optimization levels with Rustle.

### Externally implementable items

On the pinned x86-64 Linux compiler, `extern_item_impls` supports default
and explicit implementations across rlibs. A direct tail jump preserves
the caller location and indirect return pointer. Static aliases use the
same storage as the implementation. The regression test in
`tools/test-eii.py` checks both the default and an override at two
optimization levels.

## Which compiler runs?

- **Default or `RUSTLE_ENGINE=auto`** selects Quick plus Cranelift for ordinary binaries, libraries and libtest. For a program with an explicit leading `#![no_main]` attribute, Rustle attempts the bare entry convention. The launcher checks the crate root before compilation because bare code requires abort semantics across its dependency graph. For workspaces or custom binary targets, it consults Cargo metadata. This is a heuristic. Generated attributes, conditional startup, mixed workspaces or unusual target selection can require an explicit engine.
- **`RUSTLE_ENGINE=cranelift`** uses Quick for supported functions and Cranelift for other items. Build scripts, proc macros and doctests use Cranelift. See [setup and limitations](cranelift-cli.md) and [building a host without libLLVM](host.md).
- **`RUSTLE_ENGINE=hosted`** requires a plugin built with `--features llvm`. Rustle lets LLVM handle standard startup, allocation, unwinding, ordinary references, harnesses and unsupported code. Rustle writes eligible Quick functions directly to a separate ELF object. The system linker combines the objects. Without the adapter, Rustle warns and uses LLVM alone. A broken adapter can stop compilation. LLVM usage is intentional in this mode.
- **`RUSTLE_ENGINE=direct` or `rattle`** requires the restricted Rustle entry convention. The direct path supplies binary MIR to the adapter. In these modes `--release` uses Rattle O3 and test binaries require a custom `harness = false` target. See [the bare example](../examples/p5/README.md). Explicit strict modes never substitute LLVM for unsupported target operations.

Hosted Quick currently targets a [subset of non-generic functions](abi.md) with up to six argument registers, including some references and small aggregates. Candidate selection also depends on linkage, optimized MIR and compiler flags. Calls, allocation and general pointer manipulation stay with the selected host backend.

### Optional LLVM compatibility mode

The following behavior applies only to `RUSTLE_ENGINE=hosted`. Normal release builds can use Quick with local ThinLTO. Bitcode-bearing rlibs, forced frame pointers, whole-program thin or fat LTO, sanitizers, coverage, profile-guided optimization and unsupported output types can leave all functions with LLVM. The hosted release path does not request whole-program Rattle O3. Hosted builds retain normal panic behavior, including libtest's `#[should_panic]`. Build scripts and procedural macros use the host toolchain. Rustdoc runs doctests. Hosted watch reruns Cargo and enables the [hosted incremental linker](hosted-link.md). The [preloaded compiler](resident.md) is opt-in. The bare engine uses Rattle’s separate incremental linker.

## Toolchain selection

The plugin uses rustc internal APIs and must match its compiler exactly. The tested nightly is `nightly-2026-11-13`. The launcher checks compatibility before loading the plugin.

- For an unqualified hosted `cargo rustle` invocation, when rustup reports that it selected the default Cargo, Rustle keeps that Cargo and uses the pinned nightly rustc and rustdoc. This requires the nightly toolchain and matching plugin already installed. It does not modify rustup defaults. The default-Cargo route was tested with rustup 1.29.4 and Ohm as the default in an isolated rustup home.
- An explicit `+toolchain`, project toolchain file or environment override takes precedence. Older rustup versions and standalone Cargo installations may omit the selection origin. If the selected compiler is incompatible, use `cargo +nightly-2026-11-13 rustle test` or set `RUSTLE_TOOLCHAIN=nightly-2026-11-13` to pair the current Cargo with the nightly compiler.
- To use Ohm Cargo with native hosted compilation, run `RUSTLE_TOOLCHAIN=nightly-2026-11-13 cargo +ohm rustle test`. Ohm defaults are disabled. The separate `RUSTLE_OHM_MIR=1` bridge is limited to bare single binaries.
