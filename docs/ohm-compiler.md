# Testing Ohm's compiler

`tools/test-ohm-portable.sh` uses Ohm Cargo with the registered Rustle
compiler. To test the Ohm compiler itself, install the pinned Ohm release
with `tools/ci-install.sh ohm` on a CI runner or link the same distribution
as `ohm` with rustup. Build the native CLI and bootstrap the direct adapter,
then run the test from the repository root.

```sh
RUSTLE_MIR_ADAPTER="$PWD/target/tools/rustle-mir-adapter" python3 tests/test_ohm_compiler.py -v
```

The test runs both Rustle wrappers with the executable selected by
`rustup which --toolchain ohm rustc`. Its compiler proxy accepts MIR and
dependency output only. Each wrapper must produce a reachable function
graph, a dependency file and an executable returning 42, then 43 after
an edit. The integration case skips if the compiler, CLI or adapter is
unavailable. The parser regression runs independently.

The test reports dynamic LLVM loads by the compiler. Set
`RUSTLE_REQUIRE_OHM_LLVM_FREE=1` to fail the integration case when an
LLVM library loads, prerequisites are missing or the loader produces no records.
This check cannot
exclude statically linked LLVM. Even a frontend-only invocation can load
the compiler's own codegen libraries.

## Native plugin boundary

The [Ohm release](https://github.com/astral-experiments/ohm-rust/blob/0b38077174b1df40ae83c6f02897361f5af1d321/compiler/rustc_codegen_ssa/src/traits/backend.rs)
and the [pinned upstream compiler](https://github.com/rust-lang/rust/blob/8eb778d04094d3af4b26580cab327e0413eb1e02/compiler/rustc_codegen_ssa/src/traits/backend.rs)
have different codegen interfaces. For example, Ohm retains
`print_pass_timings`, `print_statistics` and `print_statistics_json`.
The upstream plugin cannot be loaded into Ohm. A native port requires
matching compiler development metadata, a compatible Cranelift backend,
and a Rustle plugin rebuilt against that compiler.

## Build scripts with the scalar MIR bridge

The text bridge still requires a single scalar target binary. Cargo host
compilations are refused unless you explicitly select a registered
Cranelift host for build scripts and their static Rust dependencies.
After registering the portable pair with `tools/link-toolchain.sh`, run

```sh
RUSTLE_OHM_MIR=1 RUSTLE_OHM_HOST_TOOLCHAIN=rustle RUSTLE_ENGINE=direct \
  cargo +ohm rustle run --offline
```

Ohm retains compiler probes and target MIR emission. The host helper
checks the registered compiler, backend and sysroot, then uses them for
Cargo host jobs. The build script exchanges ordinary Cargo directives
with the target. Proc macros and dynamic host libraries cannot cross
this compiler ABI boundary and are rejected. Arbitrary commands started
by the build script itself, including direct calls to `$RUSTC`, are
outside the host compiler selection. Use Ohm Cargo with the registered
Rustle compiler for ordinary projects requiring proc macros.
