# Reusing work during hosted edits

Ordinary hosted `run`, `build` and `test` invocations now share one Rustle target directory when their compiler, backend, tools, mode and relevant options match. Cargo still decides freshness, including features, profiles, test harnesses and source changes. For example, an integration test that starts the application via `CARGO_BIN_EXE_*` can reuse the binary just built by `cargo rustle run`. Bare tests have different panic settings and stay isolated.

The native CLI resolves a nested member's workspace and target directory with one Cargo metadata query per invocation. It uses that result to inspect entry points. Package selection is recalculated on each invocation.

In Cranelift mode, discovering `.cargo/config.toml`, `.cargo/config` or a Cargo home configuration keeps the watcher on the native path. Cargo applies the configured rustflags and resolves the target directory. An explicit `--target-dir` takes precedence. Other engines use the Python planner for discovered configuration and pass ordered `--config` overrides to both Cargo metadata and the build. Cranelift rejects inline `--config` overrides.

## Optional compiler worker

Follow the [setup instructions](../README.md) for the plugin, adapter, nightly and search paths. From the checkout root, build the two sibling executables together.

```sh
cargo +nightly-2026-11-13 build --manifest-path crates/cli/Cargo.toml --locked --release --features resident
export PATH="$PWD/bin:$PWD/target/tools:$PATH"
export RUSTLE_BACKEND="$PWD/crates/backend/target/release/librustc_codegen_rustle.so"
export RUSTLE_MIR_ADAPTER="$PWD/target/tools/rustle-mir-adapter"
unset RUSTLE_ENGINE RUSTLE_MODE RUSTLE_OHM_MIR
cd examples/hosted
RUSTLE_RESIDENT=1 RUSTLE_TRACE=1 cargo +nightly-2026-11-13 rustle watch --offline
```

Save an edit to `src/lib.rs`. The trace prints `resident compiler status 0` for a successful request. For an application that exits on its own, use `watch --run` and put its arguments after `--`. Stop the watcher with Ctrl-C. The separate Quick daemon can be stopped with `RUSTLE_ENGINE=direct cargo +nightly-2026-11-13 rustle daemon stop`.

The feature builds a helper linked against the private compiler API. Only `RUSTLE_RESIDENT=1` on the native hosted dev watcher activates it. The ordinary CLI builds and works without the helper. One-shot runs, tests, release builds, the polling fallback and bare programs use the existing compiler path.

## Isolation and limits

- One single-threaded listener per watcher loads the pinned rustc driver. Each eligible primary target gets a fresh forked child using `rustc_driver::compiler_entrypoint`. The listener never initializes a compiler session or loads a project's proc macros. Compiler globals, cwd and environment changes stay in the child. Type contexts and MIR queries are regenerated subject to rustc's normal incremental cache.
- Cargo schedules the graph. Host tooling, dependencies, compiler probes, non-UTF-8 requests, stdin sources and explicit sysroot overrides follow the normal rustc wrapper path. The listener serializes primary-package requests. Cargo jobserver descriptor numbers cannot be reused across this channel and are removed from the child's make flags. This can affect parallelism and build tools inspecting those flags.
- Requests include compiler arguments, cwd and environment over private Linux FIFOs in a per-watcher directory under the isolated target. Treat the project, build scripts and proc macros as trusted. The listener does not log request payloads. Compiler output is buffered in anonymous files. The worker sends ordinary diagnostics as UTF-8 strings and preserves binary output as byte arrays, with a combined limit below 16 MiB and a 300-second transport wait timeout. A signal can leave an unused FIFO directory under the build target.
- If the helper is missing, rebuild the CLI with the feature. A connection failure before sending a compilation falls back to rustc. An ambiguous failure after sending a request fails the build to prevent duplicate writes. Errors propagate to Cargo. A failed edit never launches the previous program. Restart watch after replacing a compiler, adapter, backend or watcher binary.

## Measurements

These local wall-clock measurements were taken on a shared Linux host with the pinned nightly, release-built tools and dev-profile applications. Results depend on concurrent load.

| Edited operation | Before | After |
| --- | ---: | ---: |
| Standalone package, run then integration test | 333.9 ms | 196.5 ms |
| Nested member, run then integration test | 529.0 ms | 244.6 ms |

These are medians of nine warm edit pairs before and after the CLI cache and workspace changes. Each iteration changed the argument error message in a copy of `examples/hosted/src/main.rs`, ran the filter with mask 32, then ran `test --test stdio` with locked offline Cargo. Both output and test success were checked. Cargo JSON reported two rebuilt units per standalone pair before sharing and one after. The nested member already shared artifacts in the Python planner. Its native replacement avoided repeated interpreter and compiler probes.

| Hosted watch, edit to observed stdout | Median | p95 |
| --- | ---: | ---: |
| Ordinary rustc startup | 127.94 ms | 215.75 ms |
| Preloaded worker | 136.70 ms | 201.85 ms |

Two isolated watchers alternated first position for each edit. Each built a tiny binary printing the result of a non-inlined `u8` XOR function called with 41. After a cold start and two warm-up edits, each watcher received 20 atomic replacements changing the XOR constant. Timing started immediately before writing the replacement and ended when a 1 ms polling loop observed the expected output. Every measured link reported a cache hit with one changed function. The worker had a slower median in this run and remains opt-in. These numbers compare Rustle configurations. They do not establish a speedup over stock LLVM.
