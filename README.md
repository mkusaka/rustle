# Rustle

Rustle is an experimental [Rattle](https://github.com/anthropics/rattle) codegen backend for Rust on x86-64 Linux. It works with Cargo and [Ohm](https://github.com/astral-experiments/ohm-rust) without a Cargo fork. It supports a small Rust subset with an opt-in extension for aggregates, selected library operations and custom test binaries. Use trusted projects only. No proof covers the Rust translation, the compiled program or incremental publication.

## Build and run

Use Linux x86-64 with AVX2, Python 3.12+, rustup, a C toolchain, binutils, Bash, curl, GNU tar and xz. Run these commands from the checkout root. The bootstrap script downloads checksum-pinned archives and executes compiler and build tools from them. Review [the script](tools/bootstrap.sh) before running it.

```sh
rustup toolchain install nightly-2026-11-13 --profile minimal --component rustc-dev,llvm-tools-preview,rustfmt,clippy
tools/bootstrap.sh
cargo +nightly-2026-11-13 build --locked --release --manifest-path crates/backend/Cargo.toml
cargo +nightly-2026-11-13 build --locked --release --manifest-path crates/cli/Cargo.toml
export PATH="$PWD/bin:$PWD/target/tools:$PATH"
export RUSTLE_BACKEND="$PWD/crates/backend/target/release/librustc_codegen_rustle.so"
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
| `RUSTLE_ENGINE=rattle` | Default. Generate a Rattle source unit and invoke the Preview 4 compiler. |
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

For the [extended example](examples/p5), use the first path with the nightly plugin. The second path receives unstable textual MIR over a pipe. Its parser can break with compiler changes. Direct mode replaces the Rattle frontend in either case.

## Extended Rust, tests and release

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
- **Control flow** includes dynamic byte indexing and checked byte operations for supported MIR patterns. A failed assertion must have a recognized panic handler. Rustle preserves a simple infinite loop or a trap and rejects unknown handlers. Drop support is limited to a local guard with a single mutable byte borrow and a straight-line destructor.
- **Libraries** include inlined core operations, borrowed `Cow<u8>`, and selected std expressions with `#![no_main]`. A recognized nonescaping `*Box::new(byte)` with the default allocator maps a page through Rattle, checks the allocation, stores and loads the byte and unmaps the page. This experiment changes allocation granularity. It does not implement a general Rust heap, custom allocators, libstd startup, I/O or arbitrary drop glue.
- **Generic sharing** is an independent experiment enabled by `RUSTLE_SHARE_GENERICS=1`. After rustc specialization, Rustle groups instances of one definition with matching scalar signatures and control flow. Differing constants such as type sizes become extra arguments. A pair of different static method targets can share a body using a boolean dispatch argument. Incompatible instances remain separate. Rustc still visits each specialization.
- **Testing** uses explicit `[[test]]` targets with `harness = false`, the same entry convention, panic abort and exit status zero for success. Disable the implicit harness on binary and library targets or select a named test. Unsupported libtest targets fail explicitly.
- **Release** selects whole-program Rattle O3 in a one-shot adapter with an optimization worker. Trace fields under `o3` report offered and optimized units, rewrites, fallbacks and retries. Release rejects daemon and watch mode. No Rustle path silently substitutes LLVM target objects.

## Implementation

- **Rust input.** Baseline binaries require `#![no_std]`, `#![no_main]`, a panic handler, abort semantics and a crate-root `pub fn entry() -> u8`. The result becomes the exit status. Supported operations include direct calls, bool branches, comparisons, bit operations and wrapping byte addition and subtraction. The baseline rejects checked overflow MIR, unwinding, general layouts, allocation, standard startup, foreign calls and test harnesses.
- **Dependencies.** Libraries use rustc metadata with encoded MIR. The final crate specializes reachable direct calls, including generics over supported types. Function IDs use stable instance hashes. Unrepresentable reachable instructions fail compilation.
- **Direct compilation.** The Rust plugin passes separate function bodies to the transport in daemon mode. One-shot compilation pipes RSU1 to [the adapter](tools/mir-adapter.rt). The adapter constructs a Rattle Unit and can write a MirFile or invoke the backend. The daemon caches encoded function fragments and sends the assembled RSU1 graph to a persistent Quick worker. The worker uses `changes_since`, `Kept.patch` with renewal on failure, and `link_shared`. It returns a whole ELF or actual linker patches.
- **Publication.** Rustle shares unchanged snapshot blocks, preserves loaded bytes and symbols, and uses reflinks or sparse private files. It may intern duplicate spare symbol names in an unloaded string table. A successful update is published by rename. Old processes and hard links keep their prior image.
- **Observability.** Trace fields `sent`, `compiled` and `reused` count Rustle functions. `body_bytes` excludes framing. `mir_changes` and `kept_patch` report direct-worker changes and Quick reuse. A Quick renewal can still yield linker patches. `snapshot_bytes`, `copied_bytes`, `cloned_bytes` and `patch_bytes` measure different stages.

The direct adapter reserves 64 KiB of code, 16 KiB of data, 128 pointers and 128 symbols for edits. Larger changes can trigger a full relink. The next edit can patch the replacement. To restore the upstream reserves, rebuild with `RUSTLE_FULL_RESERVE=1 tools/bootstrap.sh`. The build modifies a temporary copy of the limits module.

## Validation and profiling

See [benchmark results](BENCHMARKS.md) for measured latency, reuse and limitations.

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
```

Check for skips if any tools are missing. The benchmark interleaves modes and rotates their order, checks every exit code and reports median and p95 over 30 edits after two warmups. It includes Cargo through process exit. LLVM uses a minimal syscall entry and Rustle uses Rattle startup. Use `--raw` to include individual samples.

## Remaining limitations

- **Rust compatibility.** Standard `fn main`, libtest, general mutable references, heap collections, trait objects, arbitrary destructors and unwinding need independent ABI and behavior tests. A source using std may work when its reachable optimized MIR fits the supported operations.
- **Incremental compilation.** Rustc still walks the reachable graph. The next optimization to evaluate is caching lowering results with dependency tracking for constants, type changes and inlining. The adapter currently receives an assembled graph from the daemon. The rustc client only transfers changed bodies.
- **Measurements.** Use the direct daemon for experiments. The defaults stay conservative because short workloads and tail latency vary by compiler and invocation. The current watch comparison starts the watcher once and includes file events. It should not be interpreted as a backend-only speedup.
- **Trust.** The binary adapter accepts Rustle-generated inputs. It assumes the encoder has checked semantic types. Rustle validates the executable header, program bounds and a file-backed entry point before native one-shot publication. None of these checks establish semantic equivalence.

## Tool provenance

[Preview 4](https://github.com/rattle-foundation/rattle/releases/tag/v0.1.0-preview.4) is an independent community fork. Its Rattle and AnTT binaries build the adapter and reference CLI against [Anthropic's pinned source tree](https://github.com/anthropics/rattle/tree/3237c1496bb7566637d2bacf51c67d8c984d4e56). The bootstrap script checks SHA-256 digests, caches downloads under `target/tools`, and works in a disposable source tree. The build and reference compilation use `--unproved`. Checksums pin bytes and do not establish trust.
