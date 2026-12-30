# Building the Ohm compiler from source

The source build selects the running x86-64 or AArch64 GNU/Linux host.
AArch64 support is experimental. The regular
[Ohm Cargo route](host.md) runs the Rustle compiler. This workspace
builds the fork's driver and backend against the same compiler crates.
The released Ohm driver and the upstream Rustle plugin have different ABIs.

The source path requires a matching native compiler and GNU toolchain.
The prebuilt Ohm download used for x86-64 CI is separate. Run
`python3 -m unittest discover -s tests -p test_ohm_platform.py` to check
the host paths and sysroot wrapper for both architectures. This simulates
host selection. A full native build must also compile the fork, check
the installed artifacts and run the Cargo and driver probes.

The [Ohm compiler workflow](../.github/workflows/ohm.yml) runs on native
x86-64 and AArch64 Linux runners for changes to the listed compiler,
staging and audit files on main. It also accepts manual runs. Each job
builds a Rustle seed with the pinned nightly, then runs the isolated
`tools/test-ohm-seed.sh` check below with the seed's Cargo. A successful
seed bootstrap alone does not count as an Ohm driver build. The separate
`--ohm-cargo` option also rebuilds the fork's Cargo frontend.

## Checking a clean workspace

From a checkout with the [pinned nightly and compiler components](host.md),
use new output directories for each run.

```sh
tools/fetch-ohm-source.sh target/ohm-src
tools/build-cranelift.sh
tools/check-ohm-build.sh target/ohm-src target/ohm-check
```

The first command checks the archive digest before extraction. The next
step builds the Rustle backend for the nightly driver. When a validated
Rustle host is already available, set `RUSTLE_HOST_SEED` to its root
and omit `tools/build-cranelift.sh`. The nightly route loads LLVM during
bootstrap. The host seed route checks the seed binaries and their
dynamic dependencies before use.

The default command checks the driver, the patched Cranelift backend and
the Rustle plugin with Cargo. It resolves rustdoc in a separate workspace.
For an experimental full build with target libraries and doctests, run

```sh
tools/check-ohm-build.sh --driver target/ohm-src target/ohm-build
```

The full build creates a disposable compiler under `target/ohm-build/driver`.
The driver probe checks its dynamic dependencies, requires Cranelift as
the default backend, rejects an explicit LLVM request and runs a Rust
function called from C. It checks the Rustle plugin against the new
driver before compiling programs with it.

The compiler process loads the seed's runtime from the driver's `lib`.
Target programs use a separate standard library and libtest built by
Ohm under `lib/rustlib/<host-triple>/lib`. The bootstrap
builds rustdoc with the same seed as the compiler, using private compiler
metadata outside the target directory. The doctest must compile and run
using the new driver. A partial build directory is unsafe to reuse.
The full build needs network access for locked crates and backtrace-rs.

This port is under development. The CI branch prefix `ci/ohm-host-full-`
selects the full build. The `ci/ohm-host-full-seed-` variant also stages
a Cranelift seed first. That initial seed still needs the pinned nightly.

## Rebuilding with a staged seed

Start with a native Rustle host built at the pinned revision. To create
one locally, first install the pinned nightly and components listed above.
Creating that initial seed requires an LLVM-linked compiler.

```sh
RUSTLE_STAGE0_CODEGEN=cranelift RUSTLE_REBUILD_HOST_STD=1 RUSTLE_REBUILD_CARGO=1 \
    tools/bootstrap-host.sh target/ohm-seed
```

Once the seed and the extracted Ohm source are available, run

```sh
tools/test-ohm-seed.sh target/ohm-src target/ohm-seed target/ohm-clean
```

A trusted [host archive](host.md#rebuild-from-an-existing-host-without-a-nightly)
can replace the seed directory. Supply the SHA-256 digest separately.
The script checks a private copy before extracting it and audits the host
before running any of its tools. It deletes the temporary seed on exit.

```sh
RUSTLE_SEED_SHA256="${RUSTLE_SEED_SHA256:?}" \
    tools/test-ohm-seed.sh target/ohm-src seed.tar.xz target/ohm-clean
```

This starts with an empty Cargo home. It needs network access for pinned
inputs. It guards against rustup fallback and inspects loaded libraries.
The staged Cargo acceptance test exercises a build script, a procedural
macro, a path dependency, the binary and both unit and integration tests.
It runs with the plugin selected directly and through the installed
`cargo rustle` subcommand in Cranelift-only mode.

The staged tree includes the native CLI, resident worker and runtime
tools. From a clean shell select the installed compiler and Cargo together.

```bash
root=$(realpath target/ohm-clean/driver)
export PATH="$root/bin:$PATH"
source tools/host-seed.sh
export LD_LIBRARY_PATH="$root/lib:$root/lib/rustlib/$(rustle_host_triple)/lib"
printf 'Hello\n' | cargo rustle run --manifest-path examples/hosted/Cargo.toml -- 32
cargo rustle test --manifest-path examples/features/Cargo.toml
```

The installation defaults to Cranelift-only code generation. The native
coverage, PGO and trace tools are available in `$root/tools`. By default the Cargo
executable comes from the seed.

To build the Cargo fork pinned by the Ohm source with the same audited
compiler seed, request it explicitly and use a fresh destination.

```sh
tools/test-ohm-seed.sh --ohm-cargo target/ohm-src target/ohm-seed target/ohm-fork
```

The compiler-private builds still run under seed Cargo. The staged tree
first runs the sample workspace under that Cargo, then installs the fork
in the new driver directory and repeats the workspace checks. The seed
directory stays unchanged. The new Cargo uses GNU linking with Ohm's
automatic linker selection disabled. This path requires network access
for the pinned Git revision and locked registry dependencies.

For a separate LLVM comparison use the original nightly installation
as the third argument. The benchmark checks the names and outcomes of
shlex library tests for cold builds, unchanged runs and timestamp-only
rebuilds. It exercises the plugin directly. It does not measure Quick.

```sh
driver=target/ohm-clean/driver
python3 tools/bench-ohm-host.py "$driver" \
    "$driver/lib/rustle/librustc_codegen_rustle.so" \
    "$(rustc +nightly-2026-11-13 --print sysroot)"
```

Pass `--package semver` to benchmark the published semver 1.0.27 parser
and version requirement matcher. The full crates CI also runs this variant.
The command uses the default features and checks all 20 `test_version_req`
integration tests against nightly. Cargo fetches the locked dependency
index before timing. Timed builds compile only the library and test target.
The touched run advances the timestamp of `src/lib.rs` without rewriting
the source and checks that Cargo rebuilt both targets. This measures
incremental recompilation and test execution after a timestamp change.

## Source inputs

The source check uses Python 3.11+ and a local Git object database or
an unpacked archive. It reads [Ohm 1.100.0-18](https://github.com/astral-experiments/ohm-rust/tree/0b38077174b1df40ae83c6f02897361f5af1d321)
by commit, even when another branch is checked out. No development
metadata from a binary Ohm installation is required.

For an archive, unpack the [pinned source](https://codeload.github.com/astral-experiments/ohm-rust/tar.gz/0b38077174b1df40ae83c6f02897361f5af1d321)
and set `OHM_SOURCE` to the directory containing `compiler/`. Keep
`Cargo.lock`, `src/version`, `src/stage0`, `src/bootstrap/src/core/build_steps/compile.rs`
and the compiler subtree. Each consumed archive file is verified against
the SHA-256 digest in `tools/ohm-inputs.json`. A local directory containing
just those 88 inputs at their original paths is sufficient.

```sh
python3 tools/check-ohm-source.py "$OHM_SOURCE"
python3 tools/check-ohm-source.py "$OHM_SOURCE" --seed target/host --require-lock
```

The first command verifies compiler manifests, Cranelift imports and
two source transformations in a disposable directory. The second
also runs the specified compiler's version probe and checks the revision and
digest of the standalone Ohm lock. Passing this check does not establish that
the compiler builds or that its dependencies are LLVM-free.

## Build entry points

- [Ohm bootstrap](https://github.com/astral-experiments/ohm-rust/blob/0b38077174b1df40ae83c6f02897361f5af1d321/src/bootstrap/src/core/build_steps/compile.rs)
  builds `compiler/rustc/Cargo.toml` and separately exposes
  `rustc_codegen_cranelift` and `cg_clif` as aliases for the Cranelift
  backend. Its own [stage0](https://github.com/astral-experiments/ohm-rust/blob/0b38077174b1df40ae83c6f02897361f5af1d321/src/stage0)
  is Rust 1.99.0. A Rustle seed built from the newer pinned nightly
  still needs compiler compatibility testing.
- The equivalent Rustle standalone build would use a private Cargo
  workspace with `rustc-main` and `rustc_codegen_cranelift`, explicit
  compiler path dependencies for the latter, and its `unwinding` and
  `inline_asm_sym` features. Omit `rustc-main/llvm` and set
  `CFG_DEFAULT_CODEGEN_BACKEND=cranelift` for the new compiler. These
  settings alone do not select the backend used by the seed.
- The Ohm backend's own Cargo.lock pins Cranelift 0.135.0. Rustle's
  tools/host.lock selects 0.137.5. The combined Ohm workspace uses the
  separate 343-package graph in `tools/ohm-host.lock`. The remaining
  Cranelift transformations still need to be ported. Ohm already deduplicates outgoing mono-item edges and exposes
  `UsageMap::used_items`. Skip Rustle's host-mono.patch on this fork.
  Its size estimate query also uses `InstanceKind`, so the isolated
  preflight selects the Ohm anchors in host-asm.py.

Any eventual native Rustle plugin and sysroot must be rebuilt for that
Ohm driver. Mixing the pinned upstream plugin with a fork's driver
would cross the rustc-private ABI boundary.

## Resolving the standalone host lock

```sh
python3 tools/ohm-lock.py "$OHM_SOURCE" ohm.seed.lock --seed-only
python3 tools/ohm-lock.py "$OHM_SOURCE" ohm.host.lock
cmp ohm.host.lock tools/ohm-host.lock
```

The first command accepts a Git tree or a checked archive and needs Python only. It reads the compiler
workspace lock and the separate Cranelift lock from the same commit,
keeps dependencies reachable from the two compiler roots, and wires
the backend to the fork's compiler crates. It prefers the higher
compatible numeric version for overlapping packages. The provisional
graph contains 346 packages. Its SHA-256 is
`09d3a344cc76719f24d44f649f4694c867e17c49352b40426fc05d9b456d86c7`.
This file is a resolver input. Cargo still needs to check version
constraints and remove features that came from other workspace members.

The second command requires Cargo and an offline registry cache containing
the selected crates and index entries. It constructs a temporary
manifest-only workspace and runs Cargo metadata twice, the second time
with `--locked`. It checks registry versions and checksums against the
seed and rejects active LLVM edges from either build root. Optional
LLVM packages can still appear in Cargo.lock. Neither invocation runs
build scripts or compiles Rust code. Both refuse to overwrite an existing
output. A validated lock is specific to the isolated compiler workspace
and does not replace Rustle's upstream host.lock.

## Cargo cache options

The resolver is offline by default. Choose one of these alternatives
when the required packages are missing locally.

```sh
python3 tools/ohm-lock.py "$OHM_SOURCE" ohm.host.lock --fetch
python3 tools/ohm-lock.py "$OHM_SOURCE" ohm.host.lock --vendor "$VENDOR_DIR"
```

`--fetch` enables a single `cargo fetch --locked` for the native GNU/Linux
target only after Cargo reports a missing offline package. It checks the pinned
standalone lock against both upstream graphs before fetching and
retries metadata offline. `--vendor` uses an
existing standard Cargo vendor directory with a temporary source
replacement. It never requests a network fetch.

## Compare installed Ohm with nightly on registry crates

Set `OHM_DRIVER` to the full driver directory and run

```sh
python3 tools/verify-cranelift.py --ohm "$OHM_DRIVER" --fetch --compare \
  --control-host "$(rustc +nightly-2026-11-13 --print sysroot)" \
  --package shlex --package cfg-if --package autocfg --package rustc-demangle \
  --package rustfilt --package clru --package aho-corasick --package memchr \
  --package thiserror --package anyhow --package tempfile
```

The check verifies archive checksums and compares test names and outcomes
across separate build directories. The installed driver must report
Cranelift code generation with zero Quick or LLVM items and pass the
dynamic loader audit. The control intentionally uses LLVM. Keep it outside
the isolated compiler rebuild.

Branches starting with `ci/ohm-host-full-crates-` run the comparison after
the full driver probes. The autocfg selection excludes the upstream test
that assumes a pre-1.100 Cargo layout. The aho-corasick and memchr runs
select library tests only.

The thiserror 2.0.17 comparison selects 39 integration tests for display,
conversion, error sources and transparent forwarding. The Ohm check also
requires the compiler to load the thiserror-impl procedural macro alongside
its driver in the same process. It excludes the compile-fail suite, whose
diagnostics vary between compiler releases. A [later run](https://github.com/mkusaka/rustle/actions/runs/52573425002/job/162671215525)
matched these 39 tests and the 458 below. Two separate generic floating-point
probes failed in that job.

The suite also selects 36 anyhow 1.0.103 tests for boxed errors, context
chains, downcasting, alignment, formatting, representation and auto traits.
It checks that the driver loaded thiserror-impl and the anyhow build script
ran. Another 28 tempfile 3.23.0 tests exercise directory cleanup during
thread unwinding and the transition from memory buffers to files. These
two packages were added after the runs reported here.

[The full Ohm job](https://github.com/mkusaka/rustle/actions/runs/52528783287/job/162516555817)
at `a64d242f0` matched all 458 selected tests against the stock LLVM
compiler. With the installed Ohm driver, each audited Cargo operation
reported zero Quick functions and no LLVM loads. This observation applies
to the execution of the staged toolchain. Its initial compiler used the
LLVM-linked nightly. The separate LLVM OpenMP control in the same workflow
required fat LTO and was [fixed and rerun](https://github.com/mkusaka/rustle/actions/runs/52531568004).

| Published crate | Matched tests |
| --- | ---: |
| shlex 2.0.1 | 8 |
| cfg-if 1.0.5 | 4 |
| autocfg 1.5.0 | 21 |
| rustc-demangle 0.1.28 | 62 |
| rustfilt 0.2.2 | 7 |
| clru 0.6.3 | 51 |
| aho-corasick 1.1.4 | 163 |
| memchr 2.8.4 | 142 |

### Serde derive and build scripts

Run this separate suite on an installed Ohm driver with a stock nightly control.

```sh
python3 tools/verify-cranelift.py --ohm "$OHM_DRIVER" --fetch --compare \
  --control-host "$(rustc +nightly-2026-11-13 --print sysroot)" \
  --package serde_json
```

The suite selects 94 tests from the `test` and `stream` integration targets
in serde_json 1.0.145. It retains default std support and enables `raw_value`
and `float_roundtrip`. Both builds use the published package and its lockfile.
The Ohm loader audit checks that the package build script ran and that
rustc loaded the serde_derive macro. The LLVM build runs in a separate
target directory and must match the test names and outcomes.
Branches starting with `ci/ohm-host-full-serde-` or a full driver build
with `RUSTLE_OHM_SERDE=1` select this suite outside the isolated seed build.

### Token streams and derive inputs

The `ci/ohm-host-full-macros-` branch prefix selects a separate suite.
To run it locally, use the same installed driver and nightly reference.

```sh
python3 tools/verify-cranelift.py --ohm "$OHM_DRIVER" --fetch --compare \
  --control-host "$(rustc +nightly-2026-11-13 --print sysroot)" \
  --package quote --package proc-macro2 --package darling \
  --package rustversion --package async-trait
```

| Package | Selected tests | Checks |
| --- | ---: | --- |
| quote 1.0.45 | 41 | Token repetition, interpolation and spans |
| proc-macro2 1.0.106 | 51 | Token parsing, comments, formatting and source spans with `span-locations` |
| darling 0.20.11 | 42 | Derive input parsing with syn, generics, nested attributes and defaults |
| rustversion 1.0.22 | 2 | Compiler version parsing and conditional attributes, plus a compile-only const target |
| async-trait 0.1.89 | 4 | Async methods, tracing spans, const generics and drop order |

The installed compiler must load darling_macro during the darling build
and each root proc macro during the rustversion and async-trait tests.
The loader audit checks that the quote, proc-macro2 and rustversion build
scripts ran. The rustversion script queries the active compiler with
`--version`. The selection excludes compiler diagnostic snapshots and
network corpus tests. Syn is exercised through darling's published dependencies.

The macro suite also runs `cargo rustle test --doc` with an absolute
manifest path for rustversion (edition 2018) and async-trait (edition 2021).
Each has five pinned examples. Two async-trait examples must fail to compile.
The suite checks source locations and outcomes against the same expectations
on both compilers. A separate loader trace must show rustdoc, a Cranelift
compiler loading the root macro, and a generated test program. The target
plugin is checked during the integration build because root proc macros
compile for the host.
