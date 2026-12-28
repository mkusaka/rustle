# Rustle

An experimental Cargo backend for compiling a small Rust subset to Linux x86-64 ELF with [Rattle](https://github.com/anthropics/rattle). No Cargo fork is required. Use it on trusted projects only. Builds use `--unproved`. The translation, input properties and incremental updates have no proof of correctness.

## Try it

Use Linux x86-64, Python 3.12+, rustup, a host C toolchain and binutils. Run the following from the repository root.

```sh
rustup toolchain install nightly-2026-11-13 --profile minimal --component rustc-dev,llvm-tools-preview,rustfmt,clippy
cargo +nightly-2026-11-13 build --locked --manifest-path crates/backend/Cargo.toml
export PATH="$PWD/bin:$PATH"
export RUSTLE_RATTLE="$(command -v rattle)"
cargo +nightly-2026-11-13 rustle doctor
cargo +nightly-2026-11-13 rustle run --manifest-path examples/workspace/Cargo.toml -p demo
echo "$?"  # 42 is the example's intentional exit status
```

CI uses the Linux x86-64 compiler from [Rattle Foundation Preview 4](https://github.com/rattle-foundation/rattle/releases/tag/v0.1.0-preview.4), an independent community fork. The [workflow](.github/workflows/test.yml) pins SHA-256 for the release archive and the extracted compiler. Set `RUSTLE_RATTLE` to the executable itself. Rustle passes only its generated scalar unit as a library crate to avoid implicit core trap dependencies. Checked arithmetic MIR remains unsupported. The original [Anthropic checkout](https://github.com/anthropics/rattle/tree/3237c1496bb7566637d2bacf51c67d8c984d4e56) is the source for the optional reference compiler below.

The plugin checks the compiler version before loading. Its rustc-private ABI requires a matching compiler and development components. Set `RUSTLE_BACKEND` to override the debug dylib. Target builds are isolated under Cargo's target directory. Host build scripts and procedural macros use the regular compiler.

### Ohm

Tested with [Ohm](https://github.com/astral-experiments/ohm-rust) 1.100.0-18 registered in rustup as `ohm`. The tested distribution lacks the development metadata needed to build the plugin for its own rustc. These commands exercise different paths.

```sh
# Ohm Cargo with the nightly rustc plugin, including target libraries
RUSTLE_TOOLCHAIN=nightly-2026-11-13 cargo +ohm rustle run --manifest-path examples/workspace/Cargo.toml -p demo

# Experimental native Ohm rustc, single target binary only
RUSTLE_OHM_MIR=1 cargo +ohm rustle run --manifest-path examples/ohm/Cargo.toml
```

Both examples exit 42. Ohm-specific defaults are disabled. The second command parses unstable textual MIR and may break when the compiler changes. It does not load the plugin.

### Incremental builds

```sh
export RUSTLE_MODE=daemon RUSTLE_TRACE=1
cargo +nightly-2026-11-13 rustle build --manifest-path examples/workspace/Cargo.toml
cargo +nightly-2026-11-13 rustle daemon status
cargo +nightly-2026-11-13 rustle watch --manifest-path examples/workspace/Cargo.toml
# After stopping watch with Ctrl-C
cargo +nightly-2026-11-13 rustle daemon stop
```

The default is `oneshot`. Watch polls the workspace and invokes Cargo build on edits. The daemon starts on demand and retains a compiler per output until stopped. Stop it after changing Rustle or Rattle. Use `RUSTLE_SOCKET` in a private directory to isolate sessions. Local IPC uses a Unix socket or private FIFOs where sockets are unavailable.

## Implementation and limits

- **P0** The nightly plugin extracts reachable Rust MIR into a scalar control-flow graph. Rustle generates a Rattle source unit and uses the upstream frontend to construct MIR. There is no direct binary MirFile encoder. Supported operations include direct calls, branches, comparisons, bit operations and simple unchecked-overflow-mode byte addition and subtraction.
- **P1** Cargo build and run target dev binaries with `#![no_std]`, `#![no_main]`, a panic handler, abort semantics and a crate-root `pub fn entry() -> u8`. See [the example](examples/ohm/src/main.rs). The return value becomes the exit status. No standard Rust startup, general ABI, unwind, heap, foreign calls, test harness or release profile.
- **P2** Libraries carry rustc metadata with encoded MIR. The final crate specializes reachable direct calls using rustc instances. Function keys use stable instance hashes and body hashes track edits. Types are limited to u8 and bool. Unsupported reachable MIR fails the build.
- **P3** Every build still walks reachable MIR. The driver sends a manifest followed by only requested bodies. Rustle reuses generated functions and rewrites the whole source unit for a persistent Rattle incremental compiler. Rattle handles machine-code dependencies including inlining. Trace fields `compiled`, `sent`, `reused` count Rustle functions. `body_bytes` excludes protocol overhead. No upstream machine-code regeneration count is available.
- **P4** Rustle observes the worker's private ELF, computes byte changes for same-inode, same-size updates and publishes through atomic replacement. It falls back to full images on replacement or growth. A private clone or saved memory image protects existing readers and hard links. Patch size can be much smaller than bytes copied. Running processes keep the old program.

## Validation

```sh
cargo +nightly-2026-11-13 clippy --manifest-path crates/backend/Cargo.toml --locked --all-targets -- -D warnings
cargo +nightly-2026-11-13 nextest run --manifest-path crates/backend/Cargo.toml --locked
python3 -m unittest discover -s tests -v
python3 tools/bench.py
python3 tools/bench.py --ohm
```

Build the debug plugin first and install cargo-nextest (CI uses 0.9.154). The Rust integration tests load the dylib in rustc and check reachable and unreachable MIR. Check for skips when tools are missing. Tests cover all 256 byte inputs against stock rustc, Cargo dependencies and host tools, worker failure, rollback and machine-code stability across a 100-function edit. Identical bytes do not establish that compilation work was skipped.

The benchmark alternates a leaf edit in a two-function package and checks every exit status. It times Cargo through process exit after two warmups, with 30 samples per mode. The LLVM executable uses a minimal syscall entry while Rustle uses Rattle startup. This is a small end-to-end experiment. The daemon has not consistently beaten a single-shot build or stock LLVM here and remains opt-in. Phase medians cover Rustle lowering, the Rattle build including linking, and atomic publication. They exclude Cargo, rustc and startup costs.

### Reference compilation

With the upstream `verified` CLI, Rustle can also round-trip an explicit Rattle MirFile. Both reference modes are single-shot. The upstream frontend builds the Units, entry ID, limits and hints from the generated source. The compiler runs with `--unproved` even when its executable is named `verified`.

```sh
export RUSTLE_VERIFIED="$(command -v verified)"
RUSTLE_ENGINE=baseline cargo +nightly-2026-11-13 rustle doctor
RUSTLE_ENGINE=verified cargo +nightly-2026-11-13 rustle run --manifest-path examples/workspace/Cargo.toml -p demo
python3 -m unittest discover -s tests -p test_verified.py -v
```

To build this CLI from a trusted upstream checkout containing the sibling directories `rattle`, `antt` and `x86-model`, set `UPSTREAM` to the parent of those directories. The helper runs upstream bootstrap scripts and regenerates files inside the checkout's build directory.

```sh
cargo +nightly-2026-11-13 build --manifest-path "$UPSTREAM/antt/Cargo.toml" --locked -p antt
export PATH="$UPSTREAM/antt/target/debug:$PATH"
mkdir -p target
tools/build-verified.sh "$UPSTREAM/rattle" target/verified
export RUSTLE_VERIFIED="$PWD/target/verified"
```

The baseline uses `verified compile --unproved --baseline`, while the second mode uses the compiler's default dev configuration. The optional reference test checks a native Rattle example, a generated scalar program and rejection of a truncated MirFile.
