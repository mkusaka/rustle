# Rustle

Rustle is an experimental [Rattle](https://github.com/anthropics/rattle) codegen backend for Rust on x86-64 Linux. It works with Cargo and [Ohm](https://github.com/astral-experiments/ohm-rust) without a Cargo fork. Ordinary Cargo projects keep their source, manifests, standard library and libtest harness. Rustle sends eligible functions to Rattle Quick and uses Cranelift for the remaining items. A separate strict mode builds a smaller Rust subset entirely through Rattle. Use trusted projects only. No proof covers the Rust translation, the compiled program or incremental publication.

The experimental [native ARM64 GNU/Linux build](docs/host.md#build-the-cranelift-plugin-on-an-aarch64-host)
uses Cranelift for all functions and can target
[x86-64 and RV64 Linux](docs/host.md#cross-compile-from-arm64-linux).
On an x86-64 GNU/Linux host, Rustle can cross-compile to
[ARM64 Linux](docs/host.md#cross-compile-to-aarch64-linux) and
[RV64 Linux](docs/host.md#cross-compile-to-rv64-linux). An explicit
`--target aarch64-unknown-linux-gnu` or `--target riscv64gc-unknown-linux-gnu`
selects Cranelift for the target. Cargo can run binaries and tests through QEMU.
The [ABI probes](docs/compatibility-matrix.md#aarch64-c-calls) also cover
selected Darwin and Windows calls under emulation.

## Cargo without a runtime LLVM dependency

On x86-64 GNU/Linux, follow [the host setup](docs/host.md) to build rustc, rustdoc, Rustle and the target standard library. This route uses Rattle Quick, Cranelift with experimental unwinding, GNU as and GNU ld.bfd. The initial bootstrap uses an LLVM-based nightly. The finished compiler has no LLVM backend. From the checkout after installation:

```bash
source tools/activate-portable.sh
cargo rustle test --manifest-path examples/features/Cargo.toml
printf 'Hello' | cargo rustle run --manifest-path examples/hosted/Cargo.toml -- 32
```

Keep that shell open to run the same subcommands in other Cargo projects.
Alternatively, register an explicit rustup selector after the portable build.

```bash
tools/link-toolchain.sh
printf 'Hello' | cargo +rustle run --manifest-path examples/hosted/Cargo.toml -- 32
cargo +rustle test --manifest-path examples/features/Cargo.toml
```

With this checkout's `bin` on PATH and the default registration name
`rustle`, a rustup shell can also run `cargo rustle run`, `cargo rustle test`
and `cargo +ohm rustle run` without activation. The first two use the
registered Cargo when rustup reports the default toolchain. Explicit
project toolchains and backend selections retain their own behavior.
The Ohm selector keeps Ohm's Cargo and uses the registered Rustle compiler.
Automatic selection rejects conflicting compiler and wrapper environment
variables. Use `cargo +rustle` for an unambiguous selection, including on
older rustup versions without toolchain source reporting.

See [toolchain selection](docs/host.md#select-rustle-with-rustup) for custom
directories and removal.

See [engine selection](docs/cranelift-cli.md) for a faster setup using the stock nightly, which still loads libLLVM. To audit a freshly built host and plugin, run the following **before** activation in a rustup shell. Fetching the locked packages is separate from the offline tests.

```bash
python3 tools/verify-cranelift.py --portable target/portable --fetch --compare
```

The optional `--compare` flag also runs a separate LLVM control outside the audit and compares test names and outcomes. The audit checks test counts, input files, compiler trace records and glibc loader events across Cargo's process tree. It fails if it observes libLLVM or libclang in a portable run. It cannot detect arbitrary statically linked code. The [feature example](examples/features) covers a build script, a procedural macro, rustdoc, libtest, panic recovery, SIMD, assembly, threads, async and C calls.

The portable CLI also supports `check --all-targets`, `bench`, `doc`,
`rustdoc`, `rustc`, `nextest list` and `nextest run`. See the [Cargo commands](docs/cranelift-cli.md)
for supported options. The [standard library comparison](docs/sysroot.md)
checks the pinned upstream test targets against stock rustc. Each run
uses the selected compiler for the entire Cargo project, including host tools.

## Build and run

Use Linux x86-64 with AVX2, Python 3.12+, rustup, a C toolchain, binutils, Bash, curl, GNU tar and xz. Run these commands from the checkout root. The bootstrap script downloads checksum-pinned archives and executes compiler and build tools from them. Review [the script](tools/bootstrap.sh) before running it.

```sh
rustup toolchain install nightly-2026-11-13 --profile minimal --component rustc-dev,rustc-codegen-cranelift-preview,rustfmt,clippy
tools/bootstrap.sh
cargo +nightly-2026-11-13 build --locked --release --manifest-path crates/backend/Cargo.toml
cargo +nightly-2026-11-13 build --locked --release --features resident --manifest-path crates/cli/Cargo.toml
export PATH="$PWD/bin:$PWD/target/tools:$PATH"
export RUSTLE_BACKEND="$PWD/crates/backend/target/release/librustc_codegen_rustle.so"
unset RUSTLE_ENGINE RUSTLE_MODE RUSTLE_OHM_MIR
```

This development setup uses the nightly compiler driver, which still loads libLLVM. Its Cranelift preview uses abort semantics and process isolation for tests. For panic recovery, native LTO or a compiler without a runtime LLVM dependency, use the [portable host](docs/host.md). To test LLVM compatibility, rebuild the backend with `--features llvm` and set `RUSTLE_ENGINE=hosted`.

### Existing projects

In a package that already supports Cargo run or test, use the same arguments with the Rustle subcommand. The [hosted example](examples/hosted) uses an ordinary `fn main`, stdio, arguments, a library, mutable references, heap storage and standard tests. It also runs with stock Cargo.

```sh
cargo rustle run
cargo rustle test
cargo rustle test --release
```

To try the example from the Rustle checkout and inspect code generation, run the following commands. Use `cargo +nightly-2026-11-13 rustle` if the active toolchain is incompatible. The plugin requires the exact nightly compiler it was built for.

```sh
(
  cd examples/hosted
  export RUSTLE_TRACE=1
  printf 'Hello\n' | cargo rustle run -- 32
  cargo rustle test
)
```

Build scripts and procedural macros use Cranelift. A default compile reports `rattle_functions` for Quick and `cranelift_items` for the remaining monomorphized items, which include non-functions. Some crates have zero eligible functions. Cargo may replay compiler messages on a fresh build. The launcher reports the backend and sysroot on stderr. See [toolchain and mode selection](docs/compatibility.md) and [real-crate measurements](BENCHMARKS.md#hosted-source-edits).

**How hosted builds work.** The plugin uses rustc's normal monomorphization and partitioning. It submits eligible local leaf functions to Quick in a batch. Only successful, relocation-free results leave the Cranelift codegen units. Rustle packages Quick's machine code as a separate native object with the original Rust symbols, then passes that object to rustc's normal archiver or linker. Rustc handles startup, panic unwinding, standard allocation, libtest and the rest of the program. The rustdoc wrapper selects Cranelift for doctests.

The [mixed ABI](docs/abi.md) checks rustc's argument passing modes and field offsets. Quick accepts up to six integer argument registers, including selected shared and mutable references, newtypes and scalar pairs. Calls, checked panic paths, packed data and unsupported layouts stay with the selected host backend. With debug info enabled, Quick maps each function to its definition line. It has no per-instruction source map or local variable information.

### Repeated edits to ordinary projects

```sh
RUSTLE_MODE=daemon cargo rustle run
RUSTLE_MODE=daemon cargo rustle test
RUSTLE_MODE=daemon RUSTLE_RESIDENT=1 cargo rustle watch --run
RUSTLE_ENGINE=direct cargo rustle daemon stop
```

The [hosted daemon](docs/hosted-link.md) caches Quick bodies and can skip the linker when only fixed-size Quick code changes in a binary or a linked rlib. The [optional compiler worker](docs/resident.md) preloads rustc and forks an isolated process for each eligible compilation. Cargo still decides what to compile. Normal run and test share the hosted target cache. Neither option eliminates Rust frontend work after a source edit.

### Strict Rattle projects

The remaining examples use a separate entry convention. Explicit strict engines reject unsupported target code. Choosing one for an ordinary std application will usually fail.

```sh
export RUSTLE_ENGINE=direct
cargo +nightly-2026-11-13 rustle doctor
cargo +nightly-2026-11-13 rustle run --manifest-path examples/workspace/Cargo.toml -p demo
echo "$?"  # The example deliberately exits with 42.
```

The compiler plugin must match the selected rustc. The CLI checks compatibility before loading it. `RUSTLE_BACKEND` defaults to the debug dylib for development. Building the tools with `--release` optimizes Rustle itself. The target application uses the dev profile by default. See the [extended example](examples/p5) for release, testing and generic sharing.

For repeated edits, `cargo-rustle run` launches the selected Cargo directly, avoiding an extra Cargo process to dispatch the external command. The native launcher uses the pinned nightly unless RUSTUP_TOOLCHAIN is set. The Python fallback uses the ambient Cargo. Both forms run Cargo's dependency resolution and compilation. Target builds are isolated by compiler, backend, engine and configuration. Host build scripts and procedural macros use the regular compiler.

### Incremental mode

```sh
export RUSTLE_ENGINE=direct RUSTLE_MODE=daemon RUSTLE_TRACE=1
cargo-rustle run --manifest-path examples/workspace/Cargo.toml -p demo
cargo-rustle daemon status
cargo-rustle watch --manifest-path examples/workspace/Cargo.toml -p demo
# Stop watch with Ctrl-C, then stop the daemon.
cargo-rustle daemon stop
```

Watch coalesces inotify events and runs Cargo build. Use `watch --run` to invoke Cargo run on each edit. A failed compilation never starts the previous artifact. The native watcher can interrupt an application running from its own target directory when another edit arrives. A custom runner or polling fallback may need the application to exit first. It falls back to polling if required. The daemon starts on demand, holds a compiler per output and keeps state until stopped. Stop it before changing Rustle or its compiler. Source and direct engines use separate endpoints. Override `RUSTLE_SOCKET` inside a private directory to isolate sessions. IPC uses a Unix socket or private FIFOs where sockets are unavailable.

| Setting | Behavior |
| --- | --- |
| `RUSTLE_MODE=oneshot` | Default. Compile and atomically replace the ELF without a daemon. |
| `RUSTLE_MODE=daemon` | Send the function manifest, transfer requested bodies and reuse compiler and link state. |
| Engine unset | Select Quick plus Cranelift for ordinary projects and strict codegen for detected bare applications. |
| `RUSTLE_ENGINE=cranelift` | Quick plus Cranelift with no LLVM fallback in Rustle. |
| `RUSTLE_ENGINE=hosted` | Select Quick plus LLVM when built with `--features llvm`. |
| `RUSTLE_ENGINE=rattle` | Generate a Rattle source unit and invoke the Preview 4 compiler. |
| `RUSTLE_ENGINE=direct` | Encode scalar IR as RSU1 and construct Rattle MIR in the adapter, bypassing Rattle source parsing. |
| `RUSTLE_ENGINE=baseline` or `verified` | One-shot reference pipelines through generated Rattle source, explicit MirFile and `verified compile --unproved`. |
| `RUSTLE_SYNC=0` | Skip file fsync in development. Atomic rename still protects existing readers. The default is 1. Neither setting guarantees directory durability after power loss. |
| `RUSTLE_MIR_OUT` | Dump the scalar IR when the target compiles. Cargo may skip an unchanged build. Use a separate dump path per binary to avoid overwrites. |
| `RUSTLE_PYTHON=1` | Force the compatibility CLI for diagnostics. The plugin can still use native transport. |

The release CLI handles common build, run and watch commands. Custom Cargo configurations, ambiguous workspace roots, reference engines and management commands can use the Python planner. Python also manages the resident workers and ELF snapshots. Rustc still starts and walks reachable MIR on every dirty build. There is no hot reload of a running process.

### Ohm

Tested with Ohm 1.100.0-18 registered in rustup as `ohm`. Its distribution lacks the development metadata for the native plugin. Both examples below exit 42. Ohm-specific defaults are disabled.

```sh
# Ohm Cargo with the pinned nightly rustc and Rustle plugin
RUSTLE_TOOLCHAIN=nightly-2026-11-13 cargo +ohm rustle run --manifest-path examples/workspace/Cargo.toml -p demo

# Ohm's rustc, currently limited to a single target binary
RUSTLE_OHM_MIR=1 cargo +ohm rustle run --manifest-path examples/ohm/Cargo.toml
```

For ordinary projects with build scripts, procedural macros and doctests,
use [Ohm Cargo with the registered Rustle compiler](docs/host.md).
The distributed Ohm compiler loads libLLVM even when it only emits MIR.
The [compiler probe](docs/ohm-compiler.md) reports that dependency separately
from Rustle's code generation counts. The [Ohm source build](docs/ohm-source.md)
is experimental and uses a separate compiler workspace and dependency lock.

For the [extended example](examples/p5), use the first path with the nightly plugin. The second path receives unstable textual MIR over a pipe. Its parser can break with compiler changes. Direct mode replaces the Rattle frontend in either case.

## Strict extensions, custom tests and release

[The example package](examples/p5/README.md) has a binary and an integration test with no external dependencies. Start from the setup above.

```sh
export RUSTLE_ENGINE=direct RUSTLE_EXTENDED=1 RUSTLE_MODE=oneshot
export RUSTLE_SHARE_GENERICS=1 RUSTLE_TRACE=1
cd examples/p5
cargo +nightly-2026-11-13 rustle build --release
cargo +nightly-2026-11-13 rustle test --no-run
cargo +nightly-2026-11-13 rustle test
cargo +nightly-2026-11-13 rustle test --release
cargo +nightly-2026-11-13 rustle watch --run
# After Ctrl-C
cargo +nightly-2026-11-13 rustle daemon stop
cd ../..
```

- **Extended MIR** uses the pinned native plugin with `-Zmir-opt-level=4`. Rustle flattens supported fixed arrays, tuples, structs, shared borrows, enums and closure captures into scalar locals. Logical tags and field indices stay internal. A promoted reference to a constant aggregate may be rejected. Programs observing raw layout, niche encodings, pointer identity, arbitrary mutation or foreign ABIs are outside this model. Return values are still scalar. The Ohm text bridge does not implement this extension.
- **Control flow** includes dynamic byte indexing and checked byte operations for supported MIR patterns. A failed assertion must have a recognized panic handler. Rustle preserves a simple infinite loop or a trap and rejects unknown handlers. Local guards can hold several mutable byte borrows and run straight-line destructors in MIR order.
- **Mutable borrows** support nonescaping scalar, field and array updates. Direct helper calls can be inlined for the supported borrow patterns. Recursion through a mutable borrow, escaping references and ambiguous aliases are rejected.
- **Libraries** include inlined core operations, borrowed `Cow<u8>`, and selected std expressions with `#![no_main]`. [The heap example](examples/heap) exercises scoped mutable boxes, boxed byte arrays and a byte vector. A recognized straight-line allocation uses a checked Rattle page mapping with an explicit unmap. [Scoped storage](docs/heap.md) supports multiple nonescaping owners, explicit drop, moves and slot reuse within a 4096-byte page. Observing capacity or addresses, dynamic growth, arbitrary destructors and custom allocators require hosted mode.
- **Generic sharing** is an independent experiment enabled by `RUSTLE_SHARE_GENERICS=1`. After rustc specialization, Rustle groups instances of one definition with matching scalar signatures and control flow. Differing constants such as type sizes become extra arguments. A pair of different static method targets can share a body using a boolean dispatch argument. Incompatible instances remain separate. Rustc still visits each specialization.
- **Testing** uses explicit `[[test]]` targets with `harness = false`, the same entry convention, panic abort and exit status zero for success. Disable the implicit harness on binary and library targets or select a named test. Unsupported libtest targets fail explicitly.
- **Release** selects whole-program Rattle O3 in a one-shot adapter with an optimization worker. Trace fields under `o3` report offered and optimized units, rewrites, fallbacks and retries. Release rejects daemon and watch mode. Explicit strict engines never substitute LLVM target objects.

## Implementation

- **Rust input.** Baseline binaries require `#![no_std]`, `#![no_main]`, a panic handler, abort semantics and a crate-root `pub fn entry() -> u8`. The result becomes the exit status. Supported operations include direct calls, bool branches, comparisons, bit operations and wrapping byte addition and subtraction. The baseline rejects checked overflow MIR, unwinding, general layouts, allocation, standard startup, foreign calls and test harnesses.
- **Dependencies.** Libraries use rustc metadata with encoded MIR. The final crate specializes reachable direct calls, including generics over supported types. Function IDs use stable instance hashes. Unrepresentable reachable instructions fail compilation.
- **Direct compilation.** The Rust plugin passes separate function bodies to the transport in daemon mode. One-shot compilation pipes RSU1 to [the adapter](tools/mir-adapter.rt). The adapter constructs a Rattle Unit and can write a MirFile or invoke the backend. The daemon caches encoded function fragments and sends the assembled RSU1 graph to a persistent Quick worker. The worker uses `changes_since`, `Kept.patch` with renewal on failure, and `link_shared`. It returns a whole ELF or actual linker patches.
- **Publication.** Rustle shares unchanged snapshot blocks, preserves loaded bytes and symbols, and uses reflinks or sparse private files. It may intern duplicate spare symbol names in an unloaded string table. A successful update is published by rename. Old processes and hard links keep their prior image.
- **Observability.** Trace fields `sent`, `compiled` and `reused` count Rustle functions. `body_bytes` excludes framing. `mir_changes` and `kept_patch` report direct-worker changes and Quick reuse. A Quick renewal can still yield linker patches. `snapshot_bytes`, `copied_bytes`, `cloned_bytes` and `patch_bytes` measure different stages.

The direct adapter reserves 64 KiB of code, 16 KiB of data, 128 pointers and 128 symbols for edits. Larger changes can trigger a full relink. The next edit can patch the replacement. To restore the upstream reserves, rebuild with `RUSTLE_FULL_RESERVE=1 tools/bootstrap.sh`. The build modifies a temporary copy of the limits module.

## Native coverage

With a matching portable host, run the following from the checkout. Use a
fresh output path for each report.

```bash
python3 tools/coverage.py --source-root . -o hosted.info -- cargo +rustle test --offline --manifest-path examples/hosted/Cargo.toml
python3 tools/coverage.py --source-root . --level branch -o branches.info -- cargo +rustle test --offline --manifest-path examples/hosted/Cargo.toml
```

The runner builds a small collector with GCC and passes
`-Cinstrument-coverage -Zno-profiler-runtime` to target crates and doctest binaries. The patched
compiler emits atomic counters for MIR source regions. Each normally
exiting test process writes a private file. The runner sums counts for
identical regions and uses the highest region count on each line for LCOV.
Use `CARGO_ENCODED_RUSTFLAGS` for additional flags. The examples use
`--source-root .` to emit relative paths for existing files under the
checkout and omit external dependencies. Without this option reports can
contain absolute local paths. Review reports before sharing them.
This mode counts emitted code
and can omit functions or regions removed before code generation.
It does not produce LLVM profiles or PGO data.

LCOV function counts (`FN`, `FNDA`, `FNF`, `FNH`) use the MIR entry
counter when rustc maps it to source. A loop on the declaration line
does not increase the call count. Instantiations and inlined copies of
the same definition share an entry. Closures have separate entries.
The collector omits rustdoc’s temporary merged doctest runner and bundle.
Older backends without function records still report line counts.

Use `--level block` for line and function coverage, or `--level branch` or
`--level condition` to request the corresponding rustc instrumentation.
For each branch span, LCOV edge 0 counts true outcomes and edge 1 counts
false outcomes. A dash marks a branch that was never evaluated. Spans
on the same line have separate block IDs.

## Validation and profiling

See [benchmark results](BENCHMARKS.md) for measured latency, reuse and limitations.

The patched Cranelift host on x86-64 GNU/Linux supports the following nightly
options. Rebuild the compiler and its matching Rustle plugin together.
The Cargo wrapper checks the backend version before enabling each option.

- `-Zcf-protection=branch` emits the GNU IBT property and places
  `ENDBR64` at generated indirect targets, including exception landing
  thunks. Switches use direct branches. Handwritten global and naked
  assembly must provide its own landing instructions for indirect calls.
  `return` emits the SHSTK property and `full` combines both. The latter
  two modes reject wide ABI tail transfers. Authors must ensure their
  assembly is compatible. GNU ld can drop a property when linking unmarked
  inputs such as startup code. Enforcement depends on the loader, kernel
  and CPU.
- `-Zinstrument-mcount=yes` inserts gprof calls in MIR functions. The
  `instrument_fn` opt-out is honored. Naked functions and assembly have
  no MIR entry hook. `-Zinstrument-mcount=fentry` instead calls
  `__fentry__` after any patchable NOPs and before the prologue.
  The target does not support `fentry-record` or `fentry-nop-record`.
- `-Zpatchable-function-entry=N,M` reserves N bytes of NOPs with M
  before the entry symbol for supported MIR functions. The ELF records
  follow the function through linker garbage collection. Per-function
  attributes can override this layout. Assembly and generated shims do
  not receive MIR entry padding.
- `-Zdebuginfo-compression=zlib` or `zstd` compresses DWARF sections in
  ELF objects and rlib members using GNU objcopy. Enable debug information
  with `-Cdebuginfo=2`. GNU binutils must support the requested algorithm.
  The default `none` skips this step.
- `-Zemit-stack-sizes` emits ELF stack records with link-order associations.
  The records describe fixed machine frames, including the saved frame
  pointer. The linker can discard unused functions with their records.
- `-Zstack-protector=strong` guards functions with explicit stack slots.
  `all` also covers register-only returning MIR functions. Both modes
  check the guard before ordinary and tail returns. Already compiled
  dependencies keep their original protection settings. A whole-program
  protection claim requires rebuilding the dependencies and sysroot too.

On x86-64 Cranelift, single `mov` reads of RBP or RSP into a 64-bit
`out(reg)` or `lateout(reg)` with `options(nomem)` use the Rust function's
own registers in Intel and AT&T syntax. General inline assembly uses
out-of-line helpers with their own stack pointer. Helpers preserve
the enclosing RBP unless `may_unwind` requires a separate frame.

For unoptimized x86-64 builds with full debuginfo (`-g`), Cranelift
keeps directly named MIR locals and arguments in addressable stack
slots. GDB can inspect their values in the function body after
initialization. This can increase debug stack usage. Locations are
function-wide, without lexical lifetimes. Shadowed names, projections,
split bindings and indirect arguments without fixed stack slots are
not covered. Quick objects retain their existing line information.

With debug information enabled, `-Csplit-debuginfo=unpacked` stores
GNU DWARF 2–4 or DWARF 5 units in separate `.dwo` files. The `packed` mode
lets rustc combine them into a `.dwp` alongside the executable. Both support
`-Zsplit-dwarf-kind=single`, which keeps the units inside object files
until packaging. Other DWARF versions and older Cranelift builds require
`-Csplit-debuginfo=off` for code generation.

The patched compiler honors `-Cjump-tables=no` for integer matches and
inline assembly label dispatch. It uses full-width direct comparisons for
128-bit match keys even when jump tables are enabled.

On x86-64 GNU/Linux, the patched AOT backend supports
`-Zcodegen-emit-retag` using the pinned compiler’s retag planner, including
`no-precise-im` and `no-precise-pin`. Supply the non-unwinding C hooks
`__rust_retag_reg` (return the retagged pointer at the same address) and
`__rust_retag_mem` (update the pointer slot in place). Hook selection depends
on whether the backend keeps the pointer in a register or in memory.
Unsized places and raw LLVM intrinsic results requiring retags are rejected.

On x86-64 GNU/Linux, `-Zfunction-return=thunk-extern` redirects compiler
returns and generated assembly helper epilogues to `__x86_return_thunk`.
Supply this symbol at link time. Returns inside user-written assembly and
prebuilt dependencies are unchanged. The build stages a private copy of
the locked Cranelift emitter resolved by Cargo and leaves its registry
cache untouched.

On the same target, `-Zretpoline` routes indirect calls and tail jumps
through an internal R11 thunk and disables jump tables.
`-Zretpoline-external-thunk` requests a link-time definition of
`__x86_indirect_thunk_r11` instead. `-Zindirect-branch-cs-prefix` prefixes
calls and jumps to these thunks. These ABI flags must match across crates,
including the sysroot. Retpolines with shadow stacks are rejected.
User-written assembly retains its original instructions.

The backend checks unsupported instrumentation even for direct compiler
invocations. Cargo and freshly bootstrapped Rustle hosts also reject an explicit
request for embedded LLVM bitcode. With a stock rustc and a standalone
Cranelift plugin, the backend cannot distinguish this option from its
implicit default after argument parsing.

Build the debug plugin for tests and install cargo-nextest (CI uses 0.9.154). Keep the release CLI and bootstrapped tools from above.

```sh
unset RUSTLE_ENGINE RUSTLE_MODE RUSTLE_TRACE RUSTLE_BACKEND RUSTLE_EXTENDED RUSTLE_SHARE_GENERICS RUSTLE_MIR_OUT
export RUSTLE_RATTLE="$(command -v rattle)"
export RUSTLE_VERIFIED="$(command -v verified)"
export RUSTLE_MIR_ADAPTER="$(command -v rustle-mir-adapter)"
cargo +nightly-2026-11-13 build --locked --manifest-path crates/backend/Cargo.toml
for crate in codegen transport backend cli; do
  manifest="crates/$crate/Cargo.toml"
  cargo +nightly-2026-11-13 fmt --manifest-path "$manifest" --check
  cargo +nightly-2026-11-13 clippy --manifest-path "$manifest" --locked --all-targets -- -D warnings
  cargo +nightly-2026-11-13 nextest run --manifest-path "$manifest" --locked
done
python3 -m unittest discover -s tests -v
export RUSTLE_BACKEND="$PWD/crates/backend/target/release/librustc_codegen_rustle.so"
python3 tools/bench.py --mir
python3 tools/bench.py --mir --ohm
python3 tools/bench.py --mir --functions 100
python3 tools/bench.py --mir --standalone
python3 tools/bench-generics.py
python3 tools/bench-watch.py --functions 100
python3 tools/bench-crate.py --fetch
python3 tools/bench-crate.py --dirty
python3 tools/bench-hosted-edits.py
```

Check for skips if any tools are missing. The strict `bench.py` benchmark interleaves modes and rotates their order, checks every exit code and reports median and p95 over 30 edits after two warmups. It includes Cargo through process exit. LLVM uses a minimal syscall entry and Rustle uses Rattle startup. Use `--raw` to include individual samples.

## Remaining limitations

- **Rust compatibility.** Both mixed backends require pinned rustc internals. The default pairs Quick with Cranelift. The hosted comparison engine requires an explicit LLVM build. Cranelift has gaps in target-specific intrinsics and supports [limited CLIF LTO](docs/cranelift-cli.md#native-clif-lto). Native PGO supports block placement. An optional system LeakSanitizer runtime is available. LLVM coverage remains unsupported. The standalone Rattle path still requires a custom entry point, panic abort and a restricted type model. Cross-compilation is unsupported.
- **Incremental compilation.** Rustc still walks the reachable graph. The next optimization to evaluate is caching lowering results with dependency tracking for constants, type changes and inlining. The adapter currently receives an assembled graph from the daemon. The rustc client only transfers changed bodies.
- **Measurements.** Use the direct daemon for experiments. The defaults stay conservative because short workloads and tail latency vary by compiler and invocation. The current watch comparison starts the watcher once and includes file events. It should not be interpreted as a backend-only speedup.
- **Trust.** The binary adapter accepts Rustle-generated inputs. It assumes the encoder has checked semantic types. Rustle validates the executable header, program bounds and a file-backed entry point before native one-shot publication. None of these checks establish semantic equivalence.

## Tool provenance

[Preview 4](https://github.com/rattle-foundation/rattle/releases/tag/v0.1.0-preview.4) is an independent community fork. Its Rattle and AnTT binaries build the adapter and reference CLI against [Anthropic's pinned source tree](https://github.com/anthropics/rattle/tree/3237c1496bb7566637d2bacf51c67d8c984d4e56). The bootstrap script checks SHA-256 digests, caches downloads under `target/tools`, and works in a disposable source tree. The build and reference compilation use `--unproved`. Checksums pin bytes and do not establish trust.
