# Rustle pipeline example

This package exercises an aggregate argument, a conditional, type sizes and two trait method implementations. The size masks and method masks cancel each other. The binary returns 42 for input 41. The custom integration test checks both branches and returns zero on success.

Follow the [tool setup](../../README.md) through building the CLI and plugin and exporting `PATH` and `RUSTLE_BACKEND`. Run the commands below from the repository root on x86-64 Linux.

```sh
cd examples/p5
export RUSTLE_ENGINE=direct RUSTLE_MODE=oneshot
export RUSTLE_EXTENDED=1 RUSTLE_SHARE_GENERICS=1 RUSTLE_TRACE=1

status=0
cargo +nightly-2026-11-13 rustle run --locked --offline || status=$?
test "$status" = 42
status=0
cargo +nightly-2026-11-13 rustle run --locked --offline --release || status=$?
test "$status" = 42
cargo +nightly-2026-11-13 rustle test --locked --offline --no-run
cargo +nightly-2026-11-13 rustle test --locked --offline
cargo +nightly-2026-11-13 rustle test --locked --offline --release
```

During compilation the sharing trace reports nine instances reduced to seven bodies on the pinned nightly. The release trace includes Rattle O3 optimization and fallback counts. Cargo can skip a fresh target. To compare with ordinary monomorphization, set `RUSTLE_SHARE_GENERICS=0` and rerun the commands.

The Cargo manifest sets `harness = false` on the integration test and disables the binary's built-in test harness. Both entry points follow Rustle's `no_std`, `no_main` convention. This example has no external dependencies. Unsupported target operations fail compilation.

For repeated dev runs, start the watcher and edit the XOR constant in [pipeline.rs](src/pipeline.rs). Changing it from 3 to 2 changes the program's exit status from 42 to 43. Restore the constant to make the test pass again. Use Ctrl-C to end the watcher.

```sh
cargo +nightly-2026-11-13 rustle watch --run --locked --offline
cargo +nightly-2026-11-13 rustle daemon stop
```

## Ohm Cargo with nightly rustc

From `examples/p5`, use the installed `ohm` toolchain for Cargo and select the pinned nightly compiler for the Rustle plugin. This combination disables Ohm defaults automatically. Extended MIR requires the native plugin, so leave the text bridge disabled.

```sh
unset RUSTLE_OHM_MIR
export RUSTLE_TOOLCHAIN=nightly-2026-11-13
export RUSTLE_EXTENDED=1 RUSTLE_SHARE_GENERICS=1 RUSTLE_TRACE=1
export RUSTLE_ENGINE=direct RUSTLE_MODE=oneshot

status=0
cargo +ohm rustle run --offline --locked || status=$?
test "$status" = 42
cargo +ohm rustle test --no-run --offline --locked
cargo +ohm rustle test --offline --locked
status=0
cargo +ohm rustle run --release --offline --locked || status=$?
test "$status" = 42
cargo +ohm rustle test --release --offline --locked
unset RUSTLE_TOOLCHAIN
```
