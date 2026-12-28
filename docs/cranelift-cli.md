# Cargo builds with Rustle and Cranelift

Use `RUSTLE_ENGINE=cranelift` for ordinary Cargo projects on
`x86_64-unknown-linux-gnu`. The engine is opt-in. For a compiler that can
run without libLLVM, follow the [host build](host.md) and activate it in
your shell. Then use plain `cargo rustle run` and `cargo rustle test`.

## Try it with the pinned rustup compiler

Start in the Rustle repository after [setup](../README.md). This route
uses the distribution compiler and its prebuilt standard library. The
compiler can load libLLVM and those libraries contain LLVM-generated code.
See [rebuilding the standard library](sysroot.md) to replace them.

```bash
rustup component add --toolchain nightly-2026-11-13 rustc-codegen-cranelift-preview
cargo +nightly-2026-11-13 build --locked --release --manifest-path crates/cli/Cargo.toml
cargo +nightly-2026-11-13 build --locked --release --no-default-features --manifest-path crates/backend/Cargo.toml
export PATH="$PWD/bin:$PWD/target/tools:$PATH"
export RUSTLE_BACKEND="$PWD/crates/backend/target/release/librustc_codegen_rustle.so"
export RUSTLE_ENGINE=cranelift RUSTLE_TRACE=1
unset RUSTLE_MODE RUSTLE_OHM_MIR RUSTLE_SYSROOT RUSTLE_CLIF_BACKEND
printf 'Hello' | cargo +nightly-2026-11-13 rustle run --manifest-path examples/hosted/Cargo.toml -- 32
cargo +nightly-2026-11-13 rustle test --manifest-path examples/hosted/Cargo.toml
```

The first program prints `hELLO`. Keep the environment and change to a
project directory to run these commands without `--manifest-path`.

## What Cargo runs

* The Rustle plugin handles target code, including dependencies and test
  harnesses. It routes eligible functions to Rattle and uses Cranelift for
  remaining code. Trace records show `backend`, `rattle_functions`,
  `cranelift_items`, `llvm` and `llvm_items`. The latter two should be
  `false` and `0` for this engine.
* Host build scripts, procedural macros and doctests use Cranelift directly.
  Look for `rustle-clif: host` and `rustle-clif: rustdoc` on a fresh build.
  The rustdoc wrapper requires Python 3. Cargo can reuse cached artifacts
  without producing compiler traces.
* The wrappers select GCC with GNU ld.bfd. Build scripts can invoke native
  tools independently. Trace records describe Rust compilation only.
* The engine has its own Cargo artifact cache. A missing or incompatible
  backend stops the build. There is no automatic fallback to LLVM.

## Compatibility

The distribution backend uses `panic=abort`. Cargo tests use process
isolation for expected panics. A panic in a procedural macro can terminate
the compiler. Use the [unwinding build](sysroot.md#experimental-unwinding)
for `catch_unwind` and cleanup during panic.

| Feature | Behavior |
| --- | --- |
| One-shot builds, run, libtest, doctests | Supported |
| Inline assembly and SIMD | The [CLI tests](../tests/test_cranelift_cli.py) exercise x86 register assembly, portable SIMD, SSE2 and AVX2 when detected. Other intrinsics may be missing. |
| Explicit thin or fat LTO, linker plugin LTO | Rejected |
| LLVM coverage, profile generation or use, XRay, sanitizers | Rejected to avoid silently omitting instrumentation |
| Other compiler backends, custom linker selection or direct `--sysroot` flags | Rejected. Use `RUSTLE_SYSROOT` for a matching Rustle sysroot. |
| Watch, nextest run, optional Rattle daemon | Supported with the native CLI |
| Ohm MIR bridge, inline Cargo `--config` | Unsupported |

This mode provides no proof of Rust compilation correctness. Test each
project's required features before adopting it.

The distribution backend can replace an unknown LLVM intrinsic with a
runtime trap after a warning. The Rustle [host](host.md) and
[unwinding backend](sysroot.md#experimental-unwinding) builders
[change those fallback diagnostics](../tools/check-intrinsics.py) to
compile errors in their staged compiler sources. The verification step
compiles an unknown generic, x86 and AArch64 intrinsic and requires an
error without a final object in each case. These probes exercise the three
diagnostic paths on x86-64. They do not establish support for every
instruction or for cross-compilation.

## Verify Cargo reuse after editing

After building the portable host and product, run
`tools/check-portable-edits.py` in the repository root. It builds a
temporary project offline, reads Cargo's artifact freshness flags and
executes the resulting binary after every step. A library edit rebuilds
the library and caller while reusing the procedural macro. A caller edit
rebuilds the binary alone. A macro edit rebuilds the macro and caller.
A repeated build without edits must reuse all three artifacts. These
checks measure Cargo's crate-level reuse. They do not measure how much
code Cranelift regenerates within a modified crate.

## Matching a target library build

A custom sysroot requires a `rustle-sysroot.json` producer manifest.
Rustle checks the target, backend, compiler version, panic strategy and
SHA-256 digest of the code generator. An unstamped distribution backend
cannot select an unwinding sysroot. For a separately validated compiler,
[the pairing script](../tools/pair-sysroot.sh) retains the original
manifest and records the consumer in `rustle-consumer.json`. Both
compilers must use the same source commit, target, backend type, panic
strategy and library set. Rustle verifies the producer manifest digest
and the active compiler and backend before using cached builds. These
checks require trusted build inputs and do not authenticate downloaded
artifacts.

## Compiler probes

The autotests for autocfg 1.5.0 include disposable stdin probes requesting
LLVM IR. The only result consumed is rustc's exit status. Rustle recognizes
the generated crate name and argument sequence and compiles these probes to
a discarded native object. This does not provide LLVM IR output to users.
The audit includes the library, `no_std` and `tests` targets. The rustflags integration
test expects the dependency rlib alongside the test executable and fails
with stock Cargo's newer directory layout as well.

## Cargo profiles and targets

In Cranelift mode Cargo can select custom profiles from the project's
manifest. For example, if `quick-check` inherits `dev`, use
`cargo rustle build --profile quick-check --all-targets`. Select individual
groups with `--tests`, `--examples` or `--benches`. For test execution use
`cargo rustle test --profile quick-check`. The profile's effective options
still need to be supported by the backend and the selected sysroot.

## Watch and nextest

With the portable host activated, use these commands in a trusted project.

```bash
cargo rustle watch --run --offline
RUSTLE_RESIDENT=1 cargo rustle watch --run --offline
cargo rustle nextest run --locked --lib
```

Watch reruns Cargo on workspace edits. The second command also keeps a
compiler process loaded and forks a child for each eligible primary-package
invocation. This needs the native CLI and the matching `rustle-rustc`
executable included by the portable builder. Dependencies and build scripts
use regular compiler processes. By default each rebuild links through Cargo.

Install `cargo-nextest` on PATH for the third command. Use `--cargo-profile`
for a Cargo build profile and `--profile` for a nextest runner profile.
Only `nextest run` is supported. Rustle rejects imported binary metadata
and archived builds because it cannot verify their code generator.

## Incremental Rattle compilation and ELF updates

With the portable host activated, run the following in a trusted workspace.

```bash
RUSTLE_MODE=daemon RUSTLE_RESIDENT=1 RUSTLE_TRACE=1 cargo rustle watch --run
cargo rustle daemon stop
```

The daemon also works with individual `cargo rustle run` and
`cargo rustle test` commands. The native CLI sends hashes of eligible
Rattle functions and transfers only missing bodies. The compiler still
processes the changed crate and uses Cranelift for other code. Set
`RUSTLE_LINK_TRACE` to an absolute file outside the watched project for
JSON link events.

On x86-64 Linux, Rustle can reuse a linked executable when the GNU linker
inputs, dependencies and layout match and the changed Rattle code fits.
Other edits, unknown options and unsupported toolchains cause a regular
GCC/ld.bfd link. Snapshot creation disables the ELF build ID.
An update publishes a separate executable to preserve existing hard links.
Filesystems without reflink support may copy the entire image even for a
small patch. This mode needs Python for the daemon and the direct MIR
adapter. Use `RUSTLE_MODE=oneshot` to disable it.

## Build timings

Set `RUSTLE_TIMINGS=1` before a source edit to emit lines prefixed with
`rustle-timing: `. Each JSON record reports a compiler process ID, a phase
name and elapsed nanoseconds. For example, use
`RUSTLE_TIMINGS=1 cargo rustle build`. Fresh Cargo artifacts need no
code generation and can produce no records.

Compare partitioning, leaf selection, Rattle compilation, formatting,
repartitioning, backend generation, joining, object output and linking
separately. For Quick leaves, `quick_format` includes ELF serialization.
The `quick_assemble` phase writes the object at join time without starting
an assembler. Other inline assembly can still require GNU as. Some records only appear for crates with Rattle functions.
Backend work can run asynchronously, so the sum of these measurements
does not measure the entire Cargo command. Measure wall time separately.
