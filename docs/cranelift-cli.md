# Cargo builds with Rustle and Cranelift

Use `RUSTLE_ENGINE=cranelift` for ordinary Cargo projects on
`x86_64-unknown-linux-gnu`. This is the default for ordinary Cargo projects. Explicit selection also bypasses bare entry point detection. For a compiler that can
run without libLLVM, follow the [host build](host.md) and activate it in
your shell. Then use plain `cargo rustle run` and `cargo rustle test`.

To use the Rustle plugin without a Quick adapter, set
`RUSTLE_ENGINE=cranelift RUSTLE_CLIF_ONLY=1` and unset
`RUSTLE_MIR_ADAPTER`. This selects Cranelift for all target functions
and uses a separate Cargo output directory. The normal mode still
requires the adapter. Both modes check the plugin and sysroot identity.

With `RUSTLE_ENGINE=auto`, a package can contain a library and a bare
Rustle `entry()` binary. A hosted sibling binary can be built in the same
Cargo invocation. The library keeps native objects and encoded MIR.
The strict binary recompiles reachable functions from that MIR and uses
aborting panics. Only propagation-only unwind edges on imported calls
can be elided in this abort build. Cleanup edges remain unsupported.
Rustle recognizes `#![no_main]` across line breaks, neighboring attributes
and nested comments. Text inside documentation or string literals does
not count as a function declaration.
A C `main` uses the hosted backend, including a Rust function with
`#[unsafe(export_name = r#"main"#)]`. A build script may also link a
C startup object that calls an exported Rust callback. In automatic
mode this needs both a build script and an exported C ABI function.
A visible Rustle `fn entry()` keeps the bare startup for such callbacks.
If the package has a build script or a procedural macro library, automatic
mode uses Cranelift for these host units and Rustle for the entry binary.
For a bare binary with dependencies, Rustle checks Cargo's unit graph for
host units pulled in by active features and transitive dependencies.
For examples the check includes development dependencies as well.
With `-Zbindeps`, it uses the mixed backend for active hosted binary,
`staticlib` and `cdylib` artifact dependencies. A bare binary that depends
only on another bare binary still uses the strict backend. A hosted
package can also use a bare executable as a build dependency. Cargo
provides its path to the build script through `CARGO_BIN_FILE_*`.

The same package can also expose a `staticlib` or `cdylib`. A default
build includes those outputs. Selecting a single binary skips an FFI-only
library when Cargo does not need it. An example declared with
`crate-type = ["cdylib"]` uses the hosted backend even with `#![no_main]`.

For an integration test that runs a bare binary via `env!("CARGO_BIN_EXE_app")`,
set `test = false` and `bench = false` on the corresponding `[[bin]]` target.
In automatic mode, Rustle asks Cargo for the selected units, including
binaries needed by tests and benchmarks. For example, `cargo rustle build
--tests` builds the binary alongside the hosted test harness and
`cargo rustle test --test smoke` runs the integration test.

A mixed build needs the MIR adapter and cannot use `RUSTLE_CLIF_ONLY=1`. Backend selection
uses Cargo metadata, local feature aliases and source markers. Macros
that generate an entry point can evade detection.

When you omit `--bin` and `--example`, `cargo rustle run` and
`cargo rustle watch --run` look for a single `default-run` across the
selected workspace members. Cargo reports an ambiguity if several members
declare defaults. Versioned selectors such as `cargo rustle run -p runner@0.5`
also honor the selected package's default. Build commands still consider all selected binaries.

Global options such as `--offline`, `--locked`, `--color`, `--config`, `-q` and
`-v` can precede Cargo commands. For example,
`cargo rustle --offline --config build.jobs=1 test --lib` runs library tests.
The same ordering works for `cargo rustle --offline fetch` and
`cargo rustle --locked package --list`.

As with Cargo, `cargo rustle run input.txt --target output` passes all
three arguments to the binary. Put build options before the first positional
argument. Use `--` if the first application argument starts with a dash.
The same rules apply to `r` and `watch --run`.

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

Use `cargo rustle metadata`, `cargo rustle locate-project`, `cargo rustle tree`
or `cargo rustle pkgid` to inspect a workspace with the selected Cargo.
These commands do not require a Rustle plugin build. Cargo reports its
configured directories before Rustle adds isolated build subdirectories.
Use `--offline --locked` to query an existing lockfile without fetching
packages or changing dependency resolution.

In Cranelift mode Rustle accepts Cargo's built-in `b`, `c`, `d`, `r` and `t`
aliases for `build`, `check`, `doc`, `run` and `test`. Cargo handles package
selection. In a workspace with packages named `runner` and `server`,
these commands build both, run the first and skip the second during testing.

```sh
cargo rustle b --workspace
cargo rustle r -p runner
cargo rustle t --workspace --exclude server
```

### Workspace build aliases

On nightly Cargo and Ohm, Rustle reads custom aliases from the configuration
that applies in the invocation directory. Use `-C` with `-Zunstable-options`
to select a different directory. A member's configuration applies when
running there. Merely passing `--manifest-path` does not change the lookup
directory.

For example, a workspace can put these aliases in `.cargo/config.toml`.

```toml
[alias]
ci-unit = ["test", "--workspace", "--locked"]
ci-all = "ci-unit --all-features"
"ci.fast" = "check --workspace"
```

Run `cargo +rustle ci-all --frozen` or
`cargo +ohm rustle ci-all --frozen` with the matching installation.
Specify the toolchain immediately after `cargo`. Cargo passes alias arguments
before arguments written on the command line. Arrays keep spaces inside a
single argument. A string is split on whitespace. Quote dotted alias names
in TOML and invoke them directly, for example `cargo +rustle ci.fast`.
A literal alias such as `"demo.rs"` takes precedence over a script with the
same name. Run `cargo +rustle -Zscript ./demo.rs` to select the file.

Alias names can contain ASCII letters, digits, underscores and hyphens.
Periods separate nonempty parts, each beginning with a letter, digit or
underscore. Rustle resolves up to eight aliases with Cargo's read-only
`config get -Zunstable-options --offline` command. If an active feature
policy blocks this query, spell out the final command instead. Failed
lookups stop dispatch, including for short forms that could edit a project.

The short forms `b`, `c`, `d`, `r`, `t` and `rm` use their usual Cargo defaults
unless explicitly redefined in the project, user configuration or environment.
Only a direct, unconfigured `rm` resolves to `remove`. An alias cannot invoke
a dependency removal.

The final command must be `build`, `check`, `doc`, `run`, `test`, `bench`,
`rustc`, `rustdoc`, `clippy` or a corresponding built-in abbreviation.
Clippy aliases such as `lint = "clippy --all-targets -- -D warnings"` use the
verified driver. Invoke `clippy --fix` directly so the registered toolchain
can check conflicting compiler wrappers before activation. Use direct
commands for `fix`, `watch`, `nextest`, `install`, `package` and project
queries, including `package --list`. Rustle rejects cycles, external
commands and aliases for project edits. Define aliases in Cargo
configuration files or `CARGO_ALIAS_*` variables. Command-line `--config`
overrides are processed after alias lookup.

A final alias such as `start = ["--color=never", "run", "--", "fixed"]`
accepts leading Cargo options. When the command itself is another alias,
including a built-in abbreviation, Cargo discards that alias definition's
leading options during expansion. For reliable locking and offline operation,
put `--locked` and `--offline` on the command line before the alias.

## What Cargo runs

* The Rustle plugin handles target code, including dependencies and test
  harnesses. It routes eligible functions to Rattle and uses Cranelift for
  remaining code. Trace records show `backend`, `rattle_functions`,
  `cranelift_items`, `llvm` and `llvm_items`. The latter two should be
  `false` and `0` for this engine.
* Host build scripts, procedural macros and doctests use Cranelift directly.
  Look for `rustle-clif: host` and `rustle-clif: rustdoc` on a fresh build.
  The rustdoc wrapper requires Python 3. Cargo can reuse cached artifacts
  without producing compiler traces. Build scripts invoking bare `rustc`
  or `rustdoc` through PATH also use the Cranelift wrappers, including
  without `RUSTLE_TOOLCHAIN`. When the host compiler defaults to LLVM,
  Cargo also receives an absolute `RUSTC` proxy for build scripts that
  invoke it directly. Cargo's wrapper dispatches to the original compiler
  or configured shim. The stock compiler driver still links LLVM.
  The caller's Cargo remains on PATH, including when running Ohm.
* The wrappers select GCC with GNU ld.bfd. For native build dependencies,
  the CLI defaults unset `CC`, `CXX`, `AR`, `RANLIB` and `NM` to `gcc`, `g++`,
  `gcc-ar`, `gcc-ranlib` and `gcc-nm`. Explicit environment choices take
  precedence. Build scripts can invoke other tools independently. Trace
  records describe Rust compilation only.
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
| GNU mcount, stack protection, stack sizes, patchable entries | Supported on [matching staged compilers](../README.md#validation-and-profiling). The CLI checks each capability before codegen. |
| Cargo thin or fat LTO | [Native CLIF leaf inlining](#native-clif-lto) on matching staged backends |
| OpenMP host launches | [Test mode](#openmp-test-mode) with a matching staged compiler and a caller-provided runtime |
| ThreadSanitizer | [Explicit system libtsan and rebuilt std](#optional-thread-checks) on x86-64 GNU/Linux |
| AddressSanitizer | [Experimental outlined access checks](#optional-address-checks) with GNU libasan |
| LeakSanitizer | [Optional GCC runtime](#optional-system-leaksanitizer) on x86-64 GNU/Linux |
| Native function tracing | [Entry, return and tail events](#native-function-tracing) on matching staged compilers |
| Native function, line, branch and condition coverage | [LCOV and source-span JSON](#native-source-coverage) with a matching portable host |
| `-Cremark=clif-branch` or `-Cremark=all` | Report folded zero comparisons and known branches with source locations on the staged compiler. Other pass names are rejected. Quick is disabled for these requests. |
| XRay sleds | [Forced entry, return and tail events](#xray-entry-sleds) on x86-64 and AArch64 GNU/Linux |
| LLVM coverage, LLVM profiles, other XRay modes and other sanitizers | Rejected to avoid silently omitting instrumentation |
| Other compiler backends, custom linker selection or direct `--sysroot` flags | Rejected. Use `RUSTLE_SYSROOT` for a matching Rustle sysroot. |
| Watch, nextest run and list, optional Rattle daemon | Supported with the native CLI |
| Cargo configuration files | The native CLI reads the target directory through Cargo metadata. Cargo applies `rustflags` and the compiler wrapper validates the resulting arguments. |
| Cargo `--config` assignments and TOML files | [Scalar build, network and profile settings](#cargo-profiles-and-targets) |
| Ohm MIR bridge | Unsupported |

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

## Clean test comparison with stock Cargo

All 291 test names and outcomes matched across seven published crate
versions on `x86_64-unknown-linux-gnu`. Both runs passed every test with
none ignored. The comparison used the default crate features and the
portable Rustle host with a paired Cranelift sysroot built for unwinding.
The stock compiler was `nightly-2026-11-13` (rustc `8eb778d04`).

| Crate | Unit | Integration | Doctests |
| --- | ---: | ---: | ---: |
| shlex 1.3.0 | 10 | 0 | 1 |
| shlex 2.0.1 | 7 | 0 | 1 |
| heck 0.5.0 | 111 | 0 | 16 |
| percent-encoding 2.3.2 | 18 | 0 | 6 |
| rustc-hash 2.1.1 | 7 | 0 | 3 |
| cfg-if 1.0.5 | 2 | 1 | 1 |
| strsim 0.11.1 | 88 | 8 | 11 |
| **Total** | **243** | **9** | **39** |

Each comparison used a fresh copy of the published crate with its source
and manifest unchanged. After `cargo generate-lockfile --offline`, both
`cargo test --offline --locked` and `cargo rustle test --offline --locked`
used that lockfile and separate empty target directories. Both set
`CARGO_INCREMENTAL=0`, `CARGO_PROFILE_DEV_DEBUG=0`, `CARGO_BUILD_JOBS=2`
and `RUST_TEST_THREADS=2`.

With `RUSTLE_TRACE=1` the 16 Rustle compilation records reported 4,212
Cranelift items, 25 Rattle functions and zero LLVM items. These counts
include repeated compilations of the same code. Dynamic loader logs
(`LD_DEBUG=libs`) showed libLLVM in every stock run and none in the
Rustle runs. Loader logs cannot establish how a binary was built or
detect statically linked LLVM code.

### Additional offline test with local dependency resolution

`unicode-width` 0.2.2 passed the same 37 tests on each compiler (1 unit,
34 integration and 2 doctests). Only the stock run loaded libLLVM. This
comparison is separate because the offline cache lacked the optional
`rustc-std-workspace-std` 1.0.1 package. An external Cargo
`[patch.crates-io]` table pointed `rustc-std-workspace-std` and
`rustc-std-workspace-alloc` to the pinned toolchain's `rust-src` copies
at version 1.99.0. Both runs used the same regenerated lockfile.
`cargo tree --offline --locked` showed no active dependencies with
default features. The crate source, tests and manifest remained unchanged.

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

The native CLI caches the compiler compatibility check and Cranelift digest
under a private Cargo home. It still reads the sysroot manifests and checks
tool and library identities on each invocation. Sorting by exact OS path
bytes avoids repeatedly walking path components. The manifest scan looks
for whole `workspace` keys so a package name such as
`rustc-std-workspace-core` does not trigger an extra Cargo metadata query.

To measure warm startup, use a dependency-free project and run
`cargo rustle build --offline --message-format=json` once before timing.
Repeat with the same compiler, CLI, profile and directories. Verify that
every `compiler-artifact` event has `fresh: true` in the timed runs. This
includes Cargo's own startup and freshness checks. When comparing two CLI
binaries, warm each separately and alternate their order. The
[CLI tests](../tests/test_cranelift_cli.py) exercise cache invalidation
after replacing the plugin or code generator and workspace selection with
an intentionally broken excluded package.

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

Use repeated `--config KEY=VALUE` or `--config=KEY=VALUE` arguments to
override individual settings for one invocation.

```bash
cargo rustle build --config build.jobs=2 --config net.offline=true --config 'profile.dev.opt-level="s"'
```

Cargo accepts `--target host-tuple` as an alias for
`--target x86_64-unknown-linux-gnu` on this host. Explicit `--target` arguments override
all configured defaults. For scalar values, inline `--config build.target=...`
takes precedence over `CARGO_BUILD_TARGET`, then the nearest `.cargo/config.toml`
or legacy `.cargo/config`, followed by the Cargo home configuration. Cargo
looks for configuration starting from the invocation directory, including
when using `--manifest-path` or its short form `-m`. For example,
`cargo rustle test -m project/Cargo.toml --lib` runs the library tests
from a parent directory. Target arrays combine across files and includes.
Use either host spelling, `aarch64-unknown-linux-gnu`,
`aarch64-unknown-linux-musl` (static by default), `riscv64gc-unknown-linux-gnu`,
`riscv64gc-unknown-linux-musl` (static by default) or `s390x-unknown-linux-gnu` as a
string or an array. For example, to build for both the host and AArch64,
pass `--config 'build.target=["host-tuple","aarch64-unknown-linux-gnu"]'`.
A later scalar assignment can replace an earlier scalar. Rustle checks
backend support for every effective target after applying these overrides.
Cross-compilation uses Cranelift alone and requires a target toolchain.

Rustle reads the nightly `per-package-target` manifest feature.
An explicit `--target` or a configured `build.target` overrides the package's
`default-target`. A `forced-target` takes precedence over both.
For workspace builds, checks, runs, tests, benches, documentation,
package verification, `fix` and `clippy`, Rustle follows Cargo's default
members, `-p`, `--workspace` and `--exclude`.
A workspace can build a host tool and an ARM64 binary in one invocation.
Cargo may query platform information even for unselected members. Rustle
forwards the pinned Cargo's standard target information probe to Cranelift
for other built-in triples, such as wasm32-unknown-unknown. The query
accepts cfg, lint and profile switches that Cargo inserts before `--target`,
such as `RUSTFLAGS="-Dwarnings --cfg guest -Copt-level=2"`. Profile options
cover optimization, codegen units, debug information, stripping, debug
assertions, overflow checking and panic strategy. Cargo can also forward
frame pointer and unwind table settings, v0 symbol mangling,
`-Csplit-debuginfo=off` and `-Cembed-bitcode=no`. The platform must support the
query. Compiling for it still requires a supported code generation target.
For target selection, Rustle matches member names, versions and exact
IDs from `cargo pkgid` against Cargo metadata without dependencies.
For a member at version `0.1.0`, `-p guest@0`, `-p guest@0.1` and
`-p guest@0.1.0` all match. A pre-release requires its full tag, as in
`-p guest@0.1.0-beta.2`. A build suffix such as `+build.1` is optional.
Globs and other complex
specifications use Cargo's unstable unit graph when per-package target
selection is active.

Cargo's `rustc --print` queries the explicit or configured target, falling
back to the host. For example, `cargo rustle rustc -Zunstable-options
-p guest --print cfg` skips package target selection. To see the settings
for the guest package itself, put the compiler option after the delimiter
with `cargo rustle rustc -p guest -- --print=cfg`.

For tests that mix host and cross targets in one workspace, use the
[rebuilt Cargo](host.md) to pick up the runner and linker for every
package target. The stock pinned Cargo can skip tools for a target that
only appears in a manifest. With stock Cargo, test each target separately,
for example `cargo rustle test -p guest --target aarch64-unknown-linux-gnu`
and `cargo rustle test -p host --target host-tuple`.

For a static ARM64 musl executable, install the pinned prebuilt
`aarch64-unknown-linux-musl` Rust standard library and put
`aarch64-linux-gnu-gcc` and GNU BFD on PATH. Rust uses its bundled
musl startup objects and libc. Set
`CARGO_TARGET_AARCH64_UNKNOWN_LINUX_MUSL_RUNNER=qemu-aarch64` on x86-64
to run `cargo rustle test --target aarch64-unknown-linux-musl`.
This uses the default static CRT and self-contained runtime. The GNU
compiler drives the link only. Native C dependencies
still require musl-compatible headers and libraries.

For RV64GC musl, install the pinned `riscv64gc-unknown-linux-musl` Rust
standard library and put `riscv64-linux-gnu-gcc` and GNU BFD on PATH.
The pinned target defaults to a dynamic CRT. Rustle defaults to static
executables and adds `-Ctarget-feature=+crt-static` and
`-Clink-self-contained=yes` for this target, including Cargo configuration
queries and rustdoc. To run static tests with QEMU, set
`CARGO_TARGET_RISCV64GC_UNKNOWN_LINUX_MUSL_RUNNER=qemu-riscv64` and use
`cargo rustle test --target riscv64gc-unknown-linux-musl`.

For dynamic ARM64 or RV64GC musl, put the corresponding GNU driver
`aarch64-linux-musl-gcc` or `riscv64-linux-musl-gcc` on PATH. Its sysroot must provide musl startup
objects, libc and a musl build of libgcc_s. Pass all three settings together
in target rustflags so Cargo selects the same dependencies as rustc.

```sh
RUSTFLAGS='-Clinker=aarch64-linux-musl-gcc -Clink-self-contained=no -Ctarget-feature=-crt-static' \
  cargo rustle build --target aarch64-unknown-linux-musl
RUSTFLAGS='-Clinker=riscv64-linux-musl-gcc -Clink-self-contained=no -Ctarget-feature=-crt-static' \
  cargo rustle build --target riscv64gc-unknown-linux-musl
```

For mixed-target projects, set the three flags under the exact musl
target. The inline form also works for Cargo configuration probes.

```sh
cargo rustle build --target aarch64-unknown-linux-musl \
  --config 'target.aarch64-unknown-linux-musl.rustflags=["-Clinker=aarch64-linux-musl-gcc","-Clink-self-contained=no","-Ctarget-feature=-crt-static"]'
```

Conflicting or incomplete CRT overrides are rejected. Set the QEMU
runner to use a matching dynamic sysroot with the shared libraries and
`/lib/ld-musl-aarch64.so.1` or `/lib/ld-musl-riscv64.so.1`. The [dynamic probe](../tools/test-dynamic-musl.sh)
checks Cargo's target-specific dependency choice, build script configuration,
ELF interpreter and a spawned thread in both CLI implementations.

With matching Rust library sources installed, Cargo can rebuild a subset of
the standard library. For example, pass `--config 'unstable.build-std=["core","alloc"]'`.
Both `build-std` and `build-std-features` accept arrays of names in the
`[unstable]` table of a `--config` file.

Cargo directory overrides allow quoted key segments and whitespace
around the dot, for example `--config '"build" . target-dir="out dir"'`.
The launcher resolves these paths before applying Rustle cache isolation.
For terminal output, use `term.color`, `term.quiet`, `term.verbose`,
`term.hyperlinks`, `term.unicode`, `term.progress.when`, `term.progress.width`
and `term.progress.term-integration`. For example, use `--config term.hyperlinks=false`
to turn off hyperlinks in CI logs.

For a project with `[profile.dev]` set to `panic = "abort"`, use
`cargo +rustle -Zpanic-abort-tests test --lib` or
`cargo rustle test --lib --config unstable.panic-abort-tests=true`.
When a QEMU runner cannot start a second guest process, use
`-- -Zunstable-options --force-run-in-process` for tests that should pass.
A panic in this mode aborts the entire test process.

To run tests serially, use
`cargo rustle test --config 'env.RUST_TEST_THREADS="1"'`.
For programs using Rayon's default pool, use
`cargo rustle run --config 'env.RAYON_NUM_THREADS="2"'` to select two
worker threads. Set it to `"0"` for automatic selection. This is independent
of Cargo's parallel build jobs and the libtest thread count.
The `env` overrides also support `RUST_TEST_NOCAPTURE` (`"0"` or `"1"`),
`RUST_BACKTRACE` and `RUST_LIB_BACKTRACE` (`"0"`, `"1"` or `"full"`).
Use `NO_COLOR`, `CLICOLOR` and `CLICOLOR_FORCE` (`""`, `"0"` or `"1"`) to
control color in applications that read those variables.
Use `TERM` for a terminal name such as `xterm-256color` or `dumb`, and
`COLORTERM` for `"truecolor"`, `"24bit"` or an empty string.

QuickCheck accepts decimal strings for `QUICKCHECK_TESTS`, `QUICKCHECK_MAX_TESTS`,
`QUICKCHECK_GENERATOR_SIZE` and `QUICKCHECK_MIN_TESTS_PASSED`. For example,
`cargo rustle test --config 'env.QUICKCHECK_TESTS="500"'` requests 500
successful checks per property.

Cargo keeps inherited values unless you set `force = true` alongside
`value` in your config file.

For build scripts that read target-specific `CC` and `AR` variables, set
defaults for that triple. For example, with `--target aarch64-unknown-linux-gnu`
on x86-64, pass the following file with `--config tools.toml`.

```toml
[env]
CC_aarch64_unknown_linux_gnu = "aarch64-linux-gnu-gcc"
AR_aarch64_unknown_linux_gnu = "aarch64-linux-gnu-ar"
```

The suffix accepts the target triple with hyphens or underscores. Use
`gcc` and `ar` for the native target, or the corresponding GNU cross tools.
Rustle also accepts the exact absolute path selected by `PATH`. These
settings preserve inherited tools and do not accept `force` or `relative`.

For conditional compilation, pass `--cfg` and `--check-cfg` in `build.rustflags`,
`build.rustdocflags` or the corresponding `target.<triple>` keys. For example,
`cargo rustle run --config 'build.rustflags=["--cfg","project_ci","--check-cfg=cfg(project_ci)"]'`.
A supported target triple can also be quoted, as in
`target."x86_64-unknown-linux-gnu".rustflags=["--cfg=project_ci"]`.
These overrides accept strings and argument arrays. Use a TOML array when
a single argument contains spaces. Cargo merges the settings and applies
its usual environment and target-specific precedence. With `-Zprofile-rustflags`,
the same conditional flags work in profile, build-override and package
`rustflags` arrays, for example `--config 'profile.dev.rustflags=["--cfg=project_ci"]'`.
These flag settings also accept lint levels such as `-Dwarnings`, `-A unused`,
`--warn=rust-2018-idioms` and `--deny=rustdoc::broken_intra_doc_links`.
For example, `cargo rustle check --config 'build.rustflags=["-Dwarnings"]'`
makes warnings fail the check. To limit the maximum lint level, use
`--cap-lints` with `allow`, `warn`, `deny` or `forbid`.

For a build tuned to the current machine, use
`cargo rustle test --config 'build.rustflags=["-Ctarget-cpu=native"]'`.
Use the same setting in `build.rustdocflags` for doctests. To select
individual features on a compatible machine, use a target-specific setting
such as `target.x86_64-unknown-linux-gnu.rustflags=["-Ctarget-feature=+sse4.2"]`.
The backend checks the selected CPU and features. The resulting binary may
require a newer CPU than the default target.

For profiling, use
`build.rustflags=["-Cforce-frame-pointers=yes","-Cforce-unwind-tables=yes"]`.
These options also work in `build.rustdocflags` and in target-specific flags.
You can also set `-Copt-level` (`0`, `1`, `2`, `3`, `s` or `z`),
`-Cdebug-assertions` and `-Coverflow-checks` independently. For example,
`build.rustflags=["-Copt-level=s","-Cdebug-assertions=yes","-Coverflow-checks=yes"]`
keeps both kinds of checks enabled in an optimized build.
Use `-Ccodegen-units` with a positive count. For example, to produce an
AArch64 executable with one codegen unit and abort on panic, set
`target.aarch64-unknown-linux-gnu.rustflags=["-Ccodegen-units=1","-Cpanic=abort"]`.
The `abort` and `unwind` strategies are accepted in build and target
`rustflags` only. A backend configured for abort still rejects unwinding.

To inspect Rust v0 symbol names, including otherwise unused public
functions, use
`build.rustflags=["-Csymbol-mangling-version=v0","-Clink-dead-code=yes","-Cstrip=none"]`.
Keeping unused code can increase binary size.

Codegen option names accept hyphens or underscores. For example,
`-Cdebug_assertions=no` and `-Cdebug-assertions=no` have the same effect.
Rustle leaves option values unchanged.

To emit debug information in separate files on a backend with split DWARF
support, use `build.rustflags=["-g","-Csplit-debuginfo=unpacked","-Cstrip=none"]`.
The short options `-g` and `-O` work only in rustc flags. Both rustc and
rustdoc accept `-Cdebuginfo` and `-Csplit-debuginfo` in their respective
flags. Rustle checks split DWARF support for the selected target.
To prefer Rust dynamic libraries and request runtime search paths, use
`build.rustflags=["-Cprefer-dynamic","-Crpath"]`. You can also enable
runtime search paths with `profile.dev.rpath=true` in a top-level profile.
Cargo supplies additional library directories to `run` and `test`. If you
move a binary, check that its shared libraries are still discoverable.

For a stripped position-independent executable, use
`build.rustflags=["-Crelocation-model=pie","-Ccode-model=small","-Cstrip=symbols"]`.
Cargo merges these flags before the backend checks which code models and
relocation modes the selected architecture supports. For `-Cstrip`, use
`none`, `debuginfo` or `symbols`.
For an existing sample or instrumentation profile, pass `-Cprofile-sample-use`
or `-Cprofile-use` in `build.rustflags` or target rustflags. For example,
`--config 'target.aarch64-unknown-linux-gnu.rustflags=["-Cprofile-sample-use=/data/arm.txt"]'`
selects samples for ARM64. Use an absolute path to share the same input
across workspace packages. The selected backend must support the profile format.
Other codegen options, backend selectors and linker flags remain outside this subset.

To link a prebuilt native archive without a build script, use an absolute
native search path and a static library name in `rustflags`. For example,
to link `/opt/aarch64/lib/libprobe.a` use the following target settings.

```toml
[target.aarch64-unknown-linux-gnu]
rustflags = ["-Lnative=/opt/aarch64/lib", "-lstatic=probe"]
```

Use `-ldylib=probe` for `libprobe.so`. Make the shared library available to
the target's runtime loader as well. The `-Lnative` directory controls
link-time lookup.

For doctests, put `#[link(name = "probe", kind = "static")]` on the
`extern` block and pass the search directory to rustdoc with
`build.rustdocflags = ["-Lnative=/opt/aarch64/lib"]`. Rustdoc also accepts
`--library-path=native=/opt/aarch64/lib`. The `-l` option belongs to rustc.

For a package declaring `links = "nativeprobe"`, Cargo can skip its build
script and link a prebuilt native library. For example, pass this file with
`--config prebuilt.toml` when building for AArch64 Linux.

```toml
[target.aarch64-unknown-linux-gnu.nativeprobe]
rustc-link-lib = ["static=probe"]
rustc-link-search = ["native=/opt/aarch64/lib"]
rustc-cfg = ["vendored"]
root = "/opt/aarch64"
include = "/opt/aarch64/include"
libdir = "/opt/aarch64/lib"
```

The same overrides work as dotted command-line assignments. Use a concrete
target triple, simple library names (optionally with `static=` or `dylib=`),
absolute library search paths and bare cfg identifiers. The optional
`root`, `include` and `libdir` values are absolute paths passed to dependent
build scripts as `DEP_NATIVEPROBE_ROOT`, `DEP_NATIVEPROBE_INCLUDE` and
`DEP_NATIVEPROBE_LIBDIR`. The override must supply all required settings
since Cargo skips the entire build script.

For host build scripts and procedural macros, use `-Zhost-config` together
with `-Ztarget-applies-to-host`. Set `target-applies-to-host = false` and
put conditional flags in `host.rustflags` or `host.<host-triple>.rustflags`.
Cargo keeps these separate from the flags for the final target.
Use `host.linker` or `host.<host-triple>.linker` to select `gcc` or the exact
absolute path returned by `command -v gcc` for host tools. The GNU cross
linker remains specific to the final target. Cargo selects a host-specific
table as a unit, so put any host rustflags in that same table.
With `-Zany-build-script-metadata`, a dependency without a `links` key can
pass `cargo::metadata=val=42` to its dependent's build script. For example,
the dependency `meta-child` sets `CARGO_DEP_META_CHILD_VAL` to `42`.

For a cross build, `-Zdual-proc-macros` builds the macro library for both
architectures. Expansion still runs on the host. You can also use
`--config unstable.dual-proc-macros=true`. Use a target different from the
host to avoid Cargo presenting two matching macro libraries to rustc.

For reproducible source paths, use `--remap-path-prefix=FROM=TO`. For
example, `build.rustflags=["--remap-path-prefix=src=project","--remap-path-scope=diagnostics"]`
changes paths in rustc diagnostics. Rustdoc also accepts the prefix option.
Some scopes and rustdoc scope selection require nightly opt-ins. These
options do not rewrite messages from Cargo, build scripts or other tools.

Use `build.rustdocflags` or `target.<triple>.rustdocflags` to pass these
conditional compilation options only to rustdoc. For example, to enable
documentation gated by `#[cfg(docsrs)]`, run
`cargo rustle doc --no-deps --config 'build.rustdocflags=["--cfg","docsrs"]'`.
For internal API documentation, set
`build.rustdocflags=["--document-private-items","--default-theme=ayu"]`.
The built-in themes are `light`, `dark` and `ayu`. These options apply only to rustdoc.
For items marked `#[doc(hidden)]`, use nightly rustdoc with
`--config 'build.rustdocflags=["-Zunstable-options","--document-hidden-items"]'`.
The same explicit opt-in also enables `--sort-modules-by-appearance` for
module ordering and `--display-doctest-warnings` for doctest diagnostics.

For machine-readable API documentation, select JSON output on the pinned
nightly. For example, to document a library's AArch64 interface:

```bash
cargo rustle doc --lib --no-deps --target aarch64-unknown-linux-gnu \
  --config 'target.aarch64-unknown-linux-gnu.rustdocflags=["-Zunstable-options","--output-format=json"]'
```

For HTML documentation, the same nightly opt-in enables `--show-type-layout`,
`--generate-link-to-definition` and `--enable-index-page`. Use these options in
`rustdocflags` so that they reach only rustdoc.

To compile doctests without running them, disable merging explicitly.

```bash
cargo rustle test --doc --config 'build.rustdocflags=["-Zunstable-options","--merge-doctests=no","--no-run"]'
```

The pinned nightly rustdoc can still execute merged Rust 2024 doctests with
`--no-run` alone, with `--merge-doctests=auto` or with `--merge-doctests=yes`.
Forcing a merge can fail if the snippets or crate edition prevent merging.
Nightly rustdoc also accepts `--no-capture` to show test output.

For doctest filters, use one `--test-args` per argument. For example,
`cargo rustle test --doc --config 'build.rustdocflags=["--test-args=--ignored"]'`
selects ignored doctests. Additional harness arguments can follow `--`.
Cargo gives `CARGO_ENCODED_RUSTDOCFLAGS` and then `RUSTDOCFLAGS` precedence
over these settings.

Cargo also evaluates conditional target tables for `rustflags`, `rustdocflags`,
`linker` and `runner` in config files and inline overrides. For example, `[target.'cfg(all(unix, target_arch = "aarch64"))']`
with `rustflags = ["--cfg=arm_ci"]` enables the flag for AArch64 Unix targets.
The same restrictions on flag values apply to every target table. The
selected linker must match the active target, such as `gcc` for the host
or `aarch64-linux-gnu-gcc` for a cross-build targeting AArch64 Linux.

Nightly Cargo accepts `-Zfeature-unification` with
`--config 'resolver.feature-unification="workspace"'` to unify features across
all members, even for a single `-p` selection. The other modes are `selected`
and `package`. For feature-gated binaries, Rustle consults Cargo's unit graph
when another member could enable the target.

Use `--config 'resolver.incompatible-rust-versions="fallback"'` to prefer
dependencies compatible with the workspace's declared Rust version during
resolution. Use `"allow"` to ignore that preference. Cargo keeps existing
locked versions when possible. For a fresh resolution, nightly Cargo accepts
`-Zminimal-versions` to select the lowest compatible versions across the
dependency graph. Use `-Zdirect-minimal-versions` to apply that policy only
to direct dependencies. These options also accept boolean settings in
the `[unstable]` table of a `--config` file.

To restrict unstable Cargo and Rust features in CI, pass
`--config 'unstable.allow-features=["bindeps","trait_alias"]'` or set
`allow-features` in the `[unstable]` table of a configuration file.
An empty array denies all unstable features. With stock Cranelift,
include `panic-abort-tests` for test and benchmark harnesses.
Ordinary builds do not require it. Include `unstable-options`
when requesting Cargo's experimental options or a unit graph. In a
workspace using `per-package-target`, a member name, matching version,
exact package ID or package pattern can resolve the target without a unit
graph when the selected members share a platform. Rustle also uses target
names, including test and benchmark patterns, to narrow the selection.
A default `cargo test` includes enabled tests, doctests and ordinary examples.
`--tests` selects enabled tests. Explicit `--doc` also includes Rust libraries
marked `doctest = false`. For `cargo bench` and `--benches`, the launcher
reads each selected package's benchmark settings from its manifest.
When every dependency is a workspace member, build, check, test, bench,
doc, fix, Clippy and nextest can exclude targets with inactive
`required-features` on packages that neither depend on nor are used by
other members.
For example, a separate board binary need not support the guest platform
when running `cargo rustle test --workspace --test guest-check`.
In automatic mode, a separate bare binary in another member does not
force a graph for an exact selection of a hosted package with ordinary
workspace or external dependencies. A local package URL such as `file:///work/app#client@0.1`
can use this shortcut when its source matches Cargo metadata. For entry
point detection Rustle also recognizes
name patterns such as `-p 'hos?'`, `--exclude 'board-[0-9]'` and
`--bin 'cli*tool*'`. Quote patterns to prevent expansion by the shell.
Explicit unit tests and doctests can ignore unrelated
binaries. Default test runs can do the same when the package has no
integration tests or benchmarks enabled for testing. The same rule applies
to benchmark runs with the package's benchmark settings. Explicitly naming a
disabled integration test can still select its own package's binaries.
An integration test in another workspace member does not select them. Filtered test runs and benchmarks skip
unselected bare examples. An unfiltered `cargo test` still builds ordinary
examples. Enabling `-Zbindeps` on the command line or
`unstable.bindeps = true` in Cargo configuration can still require Cargo's
graph to identify binary artifacts in external dependencies.

Cargo can ask for configuration and file names on every platform in a
workspace, including those of unselected packages. To exercise its
read-only query on each built-in platform, run
`python3 tools/test-cargo-platforms.py "$root/bin/rustc" "$plugin" crates/cli/target/release/cargo-rustle`
or pass `bin/rustle-cli.py` as the final argument. This tests platform discovery.
A platform may still lack code generation or have different CPU features.
Append `--reference /path/to/pinned/rustc` to compare the full output using
the same sysroot. The optional comparison reports differences from the
target defaults separately and fails on any mismatch with the effective
configuration, including the static CRT flags Rustle uses by default
on RV64 musl. It also compares explicit dynamic CRT queries for both
ARM64 and RV64 musl with the corresponding reference configuration.

If an offline vendor directory omits dev-dependencies, use
`cargo rustle build --offline -Zavoid-dev-deps` or
`--config unstable.avoid-dev-deps=true`. Cargo can then skip those
dependencies for ordinary builds. Tests that need them still require
the corresponding packages.

To produce Cargo's experimental SBOM precursor alongside a binary, use
`cargo rustle build -Zsbom --config build.sbom=true`. A configuration file
can instead set both `unstable.sbom=true` and `build.sbom=true`. Cargo exposes
the precursor path to the crate through `env!("CARGO_SBOM_PATH")`.

To copy final artifacts out of the isolated cache, use
`cargo rustle build -Zunstable-options --config 'build.artifact-dir="dist"'`.
The pinned Cargo requires `-Zunstable-options` for this setting.
In a config file, the export path follows the same file-relative rules as
`build.target-dir`. Use `build.warnings="deny"` to fail on compiler warnings,
`"allow"` to hide them or `"warn"` for normal reporting.

Set `--config 'build.dep-info-basedir="."'` to make paths under the current
directory relative in Cargo's Makefile-style `.d` files. In a TOML file,
relative values follow Cargo's normal config-file base. The setting reaches
Cargo unchanged after path resolution and does not move the artifact cache.
To distribute a standalone `.rlib` for use with `rustc --extern`, set
`--config unstable.embed-metadata=true` or `-Zembed-metadata=yes`. The
pinned Cargo otherwise stores full metadata separately in a `.rmeta` file.
For tools expecting hashed libraries under `debug/deps`, the pinned Cargo
honors `--config unstable.build-dir-new-layout=false`. Its old
`-Zbuild-dir-new-layout` flag only prints a stabilization warning.

To include linked libraries in the dependency list, pass `-Zbinary-dep-depinfo`.
For generated documentation inputs such as a Markdown file under `target/`
read via `include_str!`, use `cargo rustle doc -Zrustdoc-depinfo` so Cargo
can notice changes to that file. To show calls from a package's examples in
its API docs, pass `-Zrustdoc-scrape-examples`. Use `-Zrustdoc-mergeable-info`
to let Cargo merge the generated documentation across crates. These nightly
options also accept booleans in the `[unstable]` table of a `--config` file.

To link registry types from `doc --no-deps`, use `-Zrustdoc-map` and an
HTTP or HTTPS base URL such as
`--config='doc.extern-map.registries.crates-io="https://docs.rs/"'`.
Cargo expands `{pkg_name}` and `{version}` in URL templates. The setting
controls generated links and works with offline vendored dependencies.

Use `doc.extern-map.std` with `"local"`, `"remote"` or an HTTP or HTTPS
base URL to select standard library documentation. To override links
embedded in the standard library, add both rustdoc flags below.

```bash
cargo rustle doc --no-deps -Zrustdoc-map \
  --config 'doc.extern-map.std="https://docs.example.org/rust/"' \
  --config 'build.rustdocflags=["-Zunstable-options","--extern-html-root-takes-precedence"]'
```

Other supported keys are `build.jobs`, `build.incremental`, `build.target-dir`, `build.build-dir`, `net.offline`, `net.retry`
and `profile.<name>.<field>`, where the field is `opt-level`, `codegen-units`,
`debug`, `debug-assertions`, `overflow-checks`, `strip`, `split-debuginfo`, `inherits`,
`panic`, `rpath`, `lto`, `incremental`, `trim-paths` or `hint-mostly-unused`.
The pinned Cargo accepts `trim-paths` values `"none"`, `"object"` and
`"all"`. For example, use `--config 'profile.dev.trim-paths="all"'` to
remap build paths in artifacts and diagnostics. This setting also works in
package and build overrides.
Build scripts and procedural macros accept `profile.<name>.build-override.<field>`.
Use `profile.<name>.package.<package>.<field>` for a package name with ASCII
letters, digits, hyphens or underscores. To select one version of a dependency,
quote its package ID, for example `profile.dev.package."libc@0.2.189".debug=0`.
Both `@` and `:` can separate the package and version. Use `"*"` for all
non-workspace dependencies.
Use `inherits`, `panic` and `lto` only at the profile level. A custom profile can
inherit a base profile without changing the manifest. Inline linker configuration
accepts `gcc` on the host, `aarch64-linux-gnu-gcc` on AArch64,
`riscv64-linux-gnu-gcc` on RV64 and `s390x-linux-gnu-gcc` on s390x using `target.<triple>.linker`.

To launch the executable via a runner, use `target.<triple>.runner` in
`--config` with a string or an argument array, for example
`--config 'target.aarch64-unknown-linux-gnu.runner=["qemu-aarch64","-L","/usr/aarch64-linux-gnu"]'`.
In a TOML file the runner program follows Cargo's file-relative path rules
when it contains a slash. Use an array for paths or arguments containing spaces.

```bash
cargo rustle test --config profile.dev.build-override.opt-level=1 --config profile.dev.package.serde_derive.debug=0
cargo rustle run --profile local --config 'profile.local.inherits="dev"' --config 'profile.local.strip="debuginfo"'
```

Use plain decimal integers, booleans or quoted
Cargo keywords, with one assignment per argument. The selected backend
must support the resulting codegen options. Inline assignments reject
additional keys, tables, comments and multiline values.

Use `cargo rustle build --config ci/build.toml` to supply these settings
in a TOML file. Rustle reads a snapshot before selecting the target and
applies overrides in command-line order. Cargo resolves relative build and
target directories from the parent of the directory containing the file.
For example, `target-dir = "output"` in `ci/build.toml` selects `./output`.
For offline builds with vendored crates.io dependencies, save the configuration
printed by `cargo vendor` in `ci/vendor.toml` and run
`cargo rustle build --offline --config ci/vendor.toml`. Rustle accepts
`source.<name>.replace-with` and `source.<name>.directory` with bare source names
such as `vendored-sources`. For a local registry of packaged crates, use
`source.<name>.local-registry` instead of `directory`. Point it to the
directory containing `index/` and the `.crate` archives. Cargo checks the
archives against their index checksums. The same file-relative base applies
to both layouts and to local crates.io patches such as
`[patch.crates-io]` with `my_crate = { path = "local/my_crate" }`.
Inline paths such as `--config 'patch.crates-io.my_crate.path="local/my_crate"'`
are relative to the invocation directory. To patch two versions of the same
crate, give each entry a distinct key and specify the package name.

```toml
[patch.crates-io]
old = { package = "my_crate", path = "local/v1" }
new = { package = "my_crate", path = "local/v2" }
```

For a local dependency override that keeps the same dependency graph, set `paths = ["local/my_crate"]`
at the top level of the config file. The same path rules apply.
Use a regular file. If its name contains `=`, give an explicit path such as
`--config ./os=linux.toml` or `--config ci/os=linux.toml`. An `include` list can
load other TOML files relative to the including file, for example
`include = ["base.toml", { path = "local.toml", optional = true }]`.
Each included file keeps its own path base. Settings apply in list order,
then the including file wins for scalar values. Rustle rejects repeated
includes, compiler wrappers and fields outside the supported list.
For `watch`, changes to Cargo's project and home configuration files,
`--config` files and their includes refresh the build plan, including
target and cache selection. This also covers files
outside the workspace and the creation of a missing optional include.
An invalid override stops the watcher before the next build.

For a nightly Cargo workspace using artifact dependencies, pass
`cargo rustle test -Zbindeps --workspace`. Rustle forwards the explicit
opt-in to Cargo's metadata queries as well as the test command.
The same applies to `-Zprofile-rustflags`, `-Zcodegen-backend` and
`-Zpanic-immediate-abort` when parsing profiles. Use `-Zpublic-dependency`
to check for private dependencies in public interfaces. Cargo also accepts
`-Zhint-min-opt-level` and `-Zprofile-hint-mostly-unused` for dependency
optimization hints, including a per-package override such as
`--config profile.dev.package.dep.hint-mostly-unused=true`.
You can also set the
corresponding booleans in an `[unstable]` table in a `--config` file,
or use an inline setting such as `--config unstable.bindeps=true`.
This lets the workspace
declare other profiles, even if Rustle cannot build them. Selecting an
incompatible backend still fails.

When a checkout or a restored build cache preserves source timestamps,
enable Cargo's content checks with both settings in a config file.

```toml
[unstable]
checksum-freshness = true

[build]
fingerprint = "content"
```

Pass the file to `cargo rustle watch --run --config ci.toml`. Both launchers
detect a replaced source file even if its size and modification time match.
For a single build use
`cargo +rustle -Zchecksum-freshness build --config 'build.fingerprint="content"'`.
The pinned Cargo keeps the default `"mtime"` mode with the flag alone.

To print diagnostics relative to the directory above your package, run
`cargo +rustle -Zroot-dir=.. -Zrustc-unicode check` from the package directory.
The equivalent settings are `root-dir = ".."` and `rustc-unicode = true` under
`[unstable]`. Cargo resolves this root from the working directory even when
the settings come from a separate `--config` file.

To pass each package's minimum Rust version to the compiler for linting,
use `cargo +rustle -Zhint-msrv check` or
`cargo rustle check --config unstable.hint-msrv=true`.
With this option enabled, the pinned compiler requires all three version
components, for example `rust-version = "1.65.0"`.

For a single-file package, `cargo rustle -Zscript tool.rs --help` passes
`--help` to the program. Use a path such as `./tool` for extensionless scripts.
To pass Cargo options after the command, use `cargo rustle run -Zscript -m tool.rs`
or `cargo rustle test -Zscript -m tool.rs`. Cargo supplies the script's
cache directories, even when the file sits inside another workspace.
In automatic mode, Rustle looks for `#![no_main]` after the script's
shebang and embedded TOML manifest, including in extensionless scripts.

Keep repeated `--config` options on the same side of a Cargo built-in.
For example, `cargo +rustle --config ci.toml run --config build.jobs=2`
uses only `build.jobs=2`. Use
`cargo +rustle run --config ci.toml --config build.jobs=2` to apply both.
Cargo expands aliases such as `r` differently and retains both groups.
The same rule applies separately to `-Z`. When using `-C`, keep
`-Zunstable-options` on the same side of the command as other `-Z` options.
Program arguments named `--config` or `-Z` do not affect the build.

For final artifacts Cargo uses `--target-dir`, then `CARGO_TARGET_DIR`,
then `--config build.target-dir=...`, `CARGO_BUILD_TARGET_DIR`, and config
files in that order.

To put intermediate files on a separate volume, use Cargo's `build.build-dir`
setting or `CARGO_BUILD_BUILD_DIR`. For example, `cargo rustle test --config
'build.build-dir="{workspace-root}/intermediate"'` uses Cargo to resolve
the workspace placeholder. In `--config` TOML files, `{workspace-root}` and
`{cargo-cache-home}` at the start of a build directory refer to the selected
workspace and Cargo home. A relative build directory such as
`cache/{workspace-path-hash}` uses the parent of the configuration file's
directory, even with `--manifest-path`. Later directory assignments win.
Inline paths require a nonempty quoted string
without embedded quotes or backslashes. Rustle keeps a separate `rustle`
subdirectory under each root. Changing either root selects a new cache.

When a build script launches Cargo for a helper package, give the helper
its own `--target-dir`. Rustle passes both isolated cache paths to the outer
Cranelift build command, including Clippy, nextest, package verification and
local installs. The helper inherits the compiler wrappers without waiting
for the outer cache lock.

For concurrent builds sharing a cache, use
`cargo +rustle -Zfine-grain-locking build` or
`cargo rustle build --config unstable.fine-grain-locking=true`.
The pinned Cargo creates per-unit locks in the intermediate build directory.
Cargo still coordinates writes to the final artifact directory.

If cache cleanup relies on last use, run `cargo +rustle -Zmtime-on-use build`
or set `mtime-on-use = true` in `[unstable]`. Cargo updates the fingerprint's
modification time when it reuses a fresh unit without recompiling it.

## Checking code

With `RUSTLE_ENGINE=cranelift`, run `cargo rustle check --all-targets` to
type-check ordinary targets, examples, tests and benchmarks. Use
`cargo rustle c --workspace` to check the default targets of every member.
Both spellings require Cranelift and accept Cargo's `--profile` option.

Cargo can compile and run build scripts and procedural macros during a
check. These host tools use Cranelift. Cargo normally requests metadata
only for the selected target crates, so there may be no target codegen
trace. For those metadata-only units Rustle omits Cargo's profile LTO flags.
Units that emit code still require support for the selected link mode.
A successful check does not verify linking or run the tests.

To review warnings about changes in a future Rust release, run the report
from the same workspace with the same Rustle engine, toolchain, launcher
and target and build directories as the check.

```bash
cargo rustle check --workspace --future-incompat-report
cargo rustle report future-incompatibilities
```

Cargo stores reports alongside the isolated Rustle build data. Use
`--id` to select an earlier report or `--package name@version` to filter it.
With `per-package-target`, Rustle infers the targets of the workspace's
default members. The report's `--package` option filters warnings within
that cache. For a build that selected different members, specify the
effective targets with `--target` on the report command. Host, AArch64,
RV64 and combined builds keep separate reports.

## Running Clippy

Install the matching component with
`rustup component add --toolchain nightly-2026-11-13 clippy`. From a
checkout, use `cargo +nightly-2026-11-13 rustle clippy --all-targets -- -D warnings`.
Both CLI entry points use the Python launcher for Clippy. Rustle invokes
the selected compiler's sibling `cargo-clippy`, validates `clippy-driver`
against rustc with the selected Cranelift backend and reserves a separate
artifact directory for lint checks. Build scripts and procedural macros
continue to use Cranelift.

On main, the x86-64 and ARM64 portable builds request Clippy from the
same pinned source archive as rustc. When building the product,
`tools/test-host-clippy.py` checks lint rejection, a corrected program and
`clippy --fix` under the loader audit.

The distribution Clippy driver can load LLVM. To build the pinned Clippy
sources with a Cranelift host, enable the optional component when building
a fresh host and product. Supply an existing audited seed to avoid a
distribution compiler during this build.

```sh
RUSTLE_HOST_SEED=target/host RUSTLE_BUILD_CLIPPY=1 tools/bootstrap-host.sh target/lint-host
tools/build-portable.sh target/lint-host target/lint-product
```

After activation, use `cargo rustle clippy --all-targets`. A registered
toolchain also supports `cargo +rustle clippy`. Use `cargo +rustle clippy --fix`
to apply suggestions with Cargo's usual version-control safeguards. Rustle
keeps the verified Clippy driver and Cranelift selection active while Cargo
manages the edits. To query the validated
driver outside a workspace, use `cargo +rustle clippy --version`,
`cargo +rustle clippy --help` or `cargo +rustle clippy --explain bool_comparison`.
With the Ohm frontend
and a registered Rustle compiler, use `cargo +ohm rustle clippy`.

This option requires a rebuilt Cargo and host std. Before publishing the
product, the builder runs Clippy on a local project with a build script
and a proc macro. It checks a rejected lint, a corrected build and the
compiler libraries loaded in both runs. Rustle checks local file digests
for the host and both Clippy tools before launching them. Hosts without
this component, including the Ohm build, reject the command without
searching PATH for another driver.

## Passing options to rustc

With Cranelift selected, use `cargo rustle rustc` to pass extra compiler
options to one target. For example, from a library crate on the build host,
the following command requests a native object and Rust metadata.

```bash
cargo rustle rustc --lib -- -Ctarget-cpu=native -Ccodegen-units=1 --emit=obj=sample.o,metadata=sample.rmeta
```

Use `--bin NAME` to select one binary instead. Cargo handles flags before
`--` and passes the remainder to rustc. Rustle checks the extra flags before
compiling and checks the full compiler arguments again in its wrapper.
Backend and sysroot overrides, alternative linkers and response files are
rejected. Cargo projects can keep a matching target linker configuration.

```toml
[target.x86_64-unknown-linux-gnu]
linker = "gcc"
```

Rustle accepts explicit `-Clinker=gcc`, `-Clinker-flavor=gcc`,
`-Clinker-features=-lld`, `-Clink-self-contained=no` and
`-Clink-arg=-fuse-ld=bfd` in compiler and doctest flags. These settings
retain the GNU linker path. You can also specify the absolute path selected
by `PATH`, for example `--config "target.aarch64-unknown-linux-gnu.linker='$(command -v aarch64-linux-gnu-gcc)'"`.
Other paths are rejected even when the filename matches.
Each occurrence is checked against the Cargo target, including flags passed to
`cargo rustle rustc` after `--` and options forwarded through
`--doctest-build-arg`. Combining `+lld` with `-lld` is
rejected even if the final option disables LLD.

Inline `rustflags` and `rustdocflags` can select GNU BFD and disable
LTO and embedded bitcode. For example, a cross project can use
`--config 'build.rustflags=["-Clink-arg=-fuse-ld=bfd","-Clink-self-contained=no","-Clto=off","-Cembed-bitcode=no"]'`.
Use `-Clinker-features=-lld` on x86-64. The pinned AArch64 compiler
requires unstable options for that flag and already uses the GNU linker.

The selected CPU affects which machines can run the generated code.
The x86-64 GNU/Linux ABI requires `sse2` (which implies `sse`) and `x87`,
and forbids `soft-float`. Rustle checks the CPU preset and all
`-Ctarget-feature` options together before writing metadata or machine code.
For example, `-Ctarget-feature=-sse2,+sse2` restores SSE2, while
`-Ctarget-feature=+avx2,-sse2` fails because the last option removes SSE2.

On x86-64 GNU/Linux, a backend with `(rustle-static-reloc-v1)` accepts
`-Crelocation-model=static` with the default or small code model. Imported
data addresses use absolute relocations. Link such objects into a non-PIE
executable with `gcc -no-pie`. Use the default PIC model for shared libraries.
This flag controls address generation. It does not select a static C runtime.
Quick can still compile relocation-free scalar leaves in all three modes.
The default code model is small. With `(rustle-medium-v1)`, select
`-Ccode-model=medium` to access distant data via the GOT in PIC or PIE
code and via absolute addresses in static code. Keep code and the GOT
within signed 32-bit relative range. Place large allocations in dedicated
sections via `#[unsafe(link_section = "...")]` and a linker script.
With `(rustle-kernel-v1)`, `-Ccode-model=kernel` supports an image in the
upper 2 GiB of the x86-64 address space. Relative displacements within
that image fit signed 32 bits. Select `-Crelocation-model=static` for
absolute imported addresses and `-Cno-redzone=yes` separately when needed.
The test links objects at high virtual addresses and executes a second
low-address link in user space. It does not boot a kernel.

With `(rustle-large-static-v1)`, use `-Ccode-model=large` together with
`-Crelocation-model=static` for absolute data and function references.
Rustle also emits absolute function addresses in the unwind records. For
widely separated sections, use a non-PIE link with `--no-eh-frame-hdr`
and ensure all input objects support the distances in the linker script.
The GNU frame index and ordinary PC-relative relocations in assembly,
instrumentation and third-party objects can still impose a 2 GiB limit.
PIC and PIE large-model output are rejected.

On AArch64 Linux with glibc or musl, `(rustle-aarch64-static-reloc-v1)` enables
`-Crelocation-model=static`. Use a non-PIE link for static relocation.
The small model can address nearby symbols with ADRP and ADD.
For data beyond the ADRP range, `(rustle-aarch64-large-static-v1)`
enables `-Ccode-model=large` with static relocation. Use the small model
for PIC or PIE code. The kernel model remains x86-64 only.

On RV64GC Linux with glibc or musl, `(rustle-rv64-static-reloc-v1)` supports
`-Crelocation-model=static` for non-PIE links. The default medium
code model uses PC-relative AUIPC and ADDI. The small code model
uses absolute LUI and ADDI. PIC and PIE retain GOT addressing.
RV64GC rejects the kernel and large models. The
[relocation probe](../tools/test-riscv64-relocation.py) checks data
and function addresses against pinned rustc, including symbols supplied
by a C shared library. It reassembles GNU listings and executes Rust
programs with both dynamic and static glibc. For static musl on both
architectures, the [model probe](../tools/test-cross-musl-models.py)
checks ELF address relocations, stack guards and static linkage.

The default TLS model is global-dynamic. On x86-64 and AArch64 GNU/Linux,
use `-Ztls-model=initial-exec` for TLS available at
process startup, including in startup-loaded shared libraries. Use
`-Ztls-model=local-exec` only for TLS defined in the executable. Rustle rejects
local-exec for shared-library outputs.

For libraries loaded later with `dlopen`, use the default or
`-Ztls-model=local-dynamic`. AArch64 uses the ELF TLS descriptor sequence
(TLSDESC) for both dynamic models. Initial-exec uses a GOT entry with the
thread-pointer offset. Local-exec materializes that offset directly.
Check for `(rustle-aarch64-tls-exec-v1)` in the backend version before
requesting these executable models on AArch64.

On x86-64, local-dynamic resolves the current module's TLS
base and adds the variable's offset for local and hidden definitions.
Imported, weak and exported symbols retain global-dynamic addressing because
they can resolve in another module.

`-Ztls-model=emulated` uses libgcc's `__emutls_get_address` on x86-64
and AArch64 GNU/Linux. On AArch64 this requires the backend marker
`(rustle-aarch64-emutls-v1)`.
Use this model consistently for declarations and definitions of shared TLS
variables. A direct TLS import named `foo` requires a writable
`__emutls_v.foo` descriptor. Linking it against only a native ELF TLS symbol
`foo` fails. Normal functions can call into code that uses native TLS internally.
Android and OpenBSD on x86-64, AArch64 and RV64 default to this descriptor
ABI, as do the x86-64 and AArch64 OpenHarmony targets.
The final link must provide the matching emutls runtime, such as compiler-rt
on Android or libgcc on GNU/Linux. For emulated TLS,
`#[unsafe(link_section = ".my_section")]` places the initializer template
in that section. The writable descriptor stays in ordinary data and the runtime
allocates a copy for each thread. Rustle rejects native TLS and
zero-fill section names such as `.tdata`, `.tbss` and `.bss`, and assembly
symbol operands for emulated TLS. Debug information omits the per-thread
variable location.

Weak and linkonce definitions bind the descriptor itself weakly. A strong
definition can override the descriptor and its initializer together.
A foreign `#[thread_local]` pointer with `#[linkage = "extern_weak"]` instead
uses a private per-thread pointer cell. Its initializer is the address of an
ordinary weak symbol, or null if the symbol is absent. An optional function
pointer and a direct declaration may refer to the same function. The
[static musl probe](../tools/test-musl-weak.py) tests both ordinary and
thread-local pointers on AArch64 and RV64GC from two threads.

For position-independent executables, use the default PIC model or specify
`-Crelocation-model=pie`. Both use PIC addressing and let rustc select the
executable link mode. For example, run `RUSTFLAGS=-Crelocation-model=pie cargo rustle run`.

## Generating documentation

With Cranelift selected, run `cargo rustle doc --no-deps` or
`cargo rustle d --no-deps` to generate HTML for your package. Cargo prints
the index location inside Rustle's target directory. Omit `--no-deps`
to also document dependencies. Use `cargo rustle rustdoc --lib -- --document-private-items`
to forward options to rustdoc for one library target.

Both commands require Cranelift. Rustle runs the rustdoc installed with
the selected compiler, including when an explicit `RUSTC` selects the
Python CLI. This takes precedence over `RUSTDOC` and the shell search path.
The wrapper uses the same backend and target sysroot for doctests. Rustle
checks `RUSTDOCFLAGS` and forwarded rustdoc options for conflicting backend
and linker settings.
Use `cargo rustle test --doc` to execute documentation examples.

## Benchmarks and custom harnesses

`cargo rustle bench` requires `RUSTLE_ENGINE=cranelift`. The portable
activation script sets this variable. The default compatibility engine
and the strict engines reject the command before running benchmarks.

```bash
cargo rustle bench --no-run
cargo rustle bench --bench throughput -- --list
cargo rustle test --test runner -- --custom-option
```

Replace `throughput` and `runner` with the target names in your project.
Cargo uses its `bench` profile by default and accepts `--profile NAME`.
The same codegen restrictions as a Cranelift build apply, including the
check for explicit LTO. Both libtest and targets with `harness = false`
receive arguments after `--`. Cargo adds `--bench` to benchmark invocations,
so a custom benchmark must accept it. The custom harness decides which
other options such as `--list` it supports.

## Retag instrumentation

On x86-64, AArch64 and RV64 GNU/Linux and AArch64 and RV64GC Linux with
musl, a backend advertising `(rustle-retag-v1)`
accepts `-Zcodegen-emit-retag` for ahead-of-time builds. AArch64 also
requires `(rustle-aarch64-retag-v1)` and RV64GC requires
`(rustle-rv64-retag-v1)`. Supply an
uninstrumented observer when linking. [The retag test](../tools/test-retag.py)
checks the hook payloads at optimization levels 0 and 3, with and without
precise interior mutability and pinning information. Pass
`aarch64-unknown-linux-musl` or `riscv64gc-unknown-linux-musl` after the
compiler and backend paths to test a static executable.

## Scalar automatic differentiation

On x86-64, AArch64 and RV64 GNU/Linux and AArch64 and RV64GC Linux with
musl, a staged backend advertising `(rustle-autodiff-forward-v1)` accepts one `-Zautodiff=Enable`. A backend
advertising `(rustle-autodiff-nott-v1)` also accepts `NoTT` to omit
Enzyme type trees. With `(rustle-autodiff-nopostopt-v1)`, `NoPostopt`
disables a separate post-AD LLVM optimization pipeline. Rustle emits
neither type trees nor that pipeline. Normal Cranelift optimization
still follows `-Copt-level`. Each modifier may occur once, either in
a comma list with `Enable` or as a separate `-Zautodiff` option. Use
`cargo rustle rustc --bin myapp -- -Zautodiff=Enable` on the pinned nightly.
AArch64 requires `(rustle-aarch64-autodiff-v1)` and RV64GC requires
`(rustle-rv64-autodiff-v1)`. The
[static musl test](../tools/test-musl-autodiff.py) exercises single- and
double-precision forward and reverse derivatives at optimization levels
0 and 3. It checks both sides of a branch and inspects the Rust object
for external Enzyme references and LLVM bitcode.

For example, this computes the primal value and the directional derivative
with seed 2 using Cranelift operations directly.

```rust
#![feature(autodiff)]
use core::autodiff::autodiff_forward;

#[autodiff_forward(dsquare, Dual, Dual)]
fn square(x: f64) -> f64 { x * x }

fn main() {
    assert_eq!(dsquare(3., 2.), (9., 12.));
}
```

The implementation follows optimized MIR and specializes a generic primal
using the concrete types supplied to its wrapper. For example, one
`fn square<T: Copy + Mul<Output = T>>(x: &T) -> T { *x * *x }` can be
differentiated for both `f32` and `f64`. The instantiated body must use
supported operations.
For cross-crate differentiation, compile the primal and its dependencies
with `-Zalways-encode-mir` so their rlibs also contain the MIR of non-inlined
functions. A compiled symbol alone does not provide a derivative.
The backend resolves concrete trait implementations and inherent methods.
A shared struct receiver marked `Const` supplies primal fields without a
shadow. A `Duplicated` receiver adds each active field's contribution to
the corresponding field of its mutable shadow.
The backend supports copies, constants, negation, addition, subtraction,
multiplication, division, remainder and direct scalar calls with available MIR.
Direct calls to generic free functions and inherent methods specialize
each helper using its own type and const arguments. A local function
pointer is supported when it is a direct coercion of one function item
or an unaliased copy of such a local (at most 16 steps). A constant
function pointer must resolve to a function at offset zero whose signature
matches its pointer type exactly. Calls through
runtime parameters or reassigned pointers remain unsupported. Boolean inputs marked `Const` can control branches, including in
non-generic helpers and loops. Branch conditions can combine comparison results and boolean literals
with eager boolean operators (`&`, `|`, `^`), negation and all six comparisons
(`false < true`). Non-generic helpers returning a boolean can supply those
predicates, including `is_nan`, `is_finite` and `is_infinite`. Outside loops,
`is_sign_positive` and `is_sign_negative` inspect the sign bit directly, including
for signed zeros and NaNs. Only the selected
branch contributes to the derivative. The backend differentiates `sqrt`, `exp`, `exp2`, `ln`, `log2`, `log10`, `sin`,
`cos`, `min`, `max`, `mul_add`, `powi`, `powf` and `copysign` through standard library intrinsics.
For `f32` and `f64`, the backend also differentiates individual fields of
a standard `sin_cos()` result before MIR inlining, including destructuring.
The `is_normal` and `is_subnormal` predicates use the IEEE magnitude
bits for `f32` and `f64`, including when the call is not inlined.
Repeated pointer casts in an inlined autodiff wrapper are accepted only
when every write resolves to the same unaliased function instance.
Direct `match`, `matches!` and comparisons with `FpCategory` constants
using `==` or `!=` on `x.classify()` route the derivative to the
selected arm using the compiler's actual `FpCategory` discriminants.
For `clamp`, the input carries the derivative at either bound and for a
NaN input. Outside the interval the selected bound carries it. The backend
calls the original method, including its panic for reversed or NaN bounds.
For `cbrt` lowered through `core`, both modes divide the seed by
`3 * cbrt(x)²`, including on the negative real axis.
The nightly `float_erf` methods `erf` and `erfc` use opposite derivatives
computed from the input, even when the primal has rounded to 0 or 1.
It also supports `hypot`, `atan2`, `atan`, `asin`, `acos`, `asinh`, `acosh`,
`tan`, `tanh`, `sinh`, `cosh`, `ln_1p` and `exp_m1` for `f32` and
`f64` when they lower to the standard library's C math declarations. User-defined
foreign declarations with the same names remain unsupported. For the standard library's `atanh` implementation
using `ln_1p`, the derivative divides by `(1 - x) * (1 + x)` to avoid
cancellation near −1. It yields NaN outside the real domain.
The derivatives of `tanh` and `exp_m1` use the input to preserve gradients when the result rounds
to 1 or −1. For divisions with a literal +1 or −1 numerator, the
derivative divides the seed twice so an overflowing reciprocal can still
have a finite seeded derivative. With other inactive numerators and
an active divisor, Rustle scales both factors of the derivative before
multiplication when both ratios are normal. When both operands are
active, forward mode first combines the numerator terms for cancellation.
If their sum overflows or the denominator contribution underflows,
it retries with separate scaling. Dividing a finite nonzero value by
itself disables both derivative contributions when both operands have
the same primal value and derivative node in the graph. For `log2` and `log10`, a subnormal or overflowing
seed-to-input ratio triggers rescaling before division. For extreme `exp`, `exp2`, `exp_m1`, `sinh` and `cosh` inputs,
the backend
applies four quarter powers to the seed so an overflowing or underflowing
exponential does not discard a representable derivative. For finite inputs, `hypot` and `atan2` scale both coordinates before
squaring them to avoid intermediate overflow or underflow. If normalization
loses a small coordinate, the backend can scale the seed instead. At the origin their
partials are undefined and yield NaN.
`min` and `max` route the derivative to the chosen input. Equal values
select the second argument. A single NaN selects the other argument.
For `midpoint`, forward mode averages the two tangents using their own
magnitudes to avoid overflowing their sum or underflowing both halves.
The IEEE `minimum` and `maximum` methods instead propagate a NaN and
route the derivative to that input. They order −0 below +0. Identical
values and pairs of NaNs use the second input.
For `x.powf(n)` the base derivative uses `n * x.powf(n - 1)`.
For integral exponents from −16 through 16, `powi` and `powf` apply the
base factors directly to the seed if the ordinary coefficient is zero,
subnormal or infinite. This preserves finite gradients for large or tiny
inputs. Larger integral powers and positive-base fractional powers with
`|n| < 2^24` use four quarter powers of the absolute base on this path for
finite nonzero inputs.
The ordinary coefficient supplies the sign. The primal is unchanged.
When the preceding integral exponent is outside the exact range of the
float, the implementation divides the primal by a finite nonzero base to
preserve parity. At signed zero and infinity it uses the sign of the base
and the primal magnitude for the preceding odd power. The exponent derivative uses `x.powf(n) * x.ln()`
for positive bases. For finite positive bases and finite exponents, four
quarter powers preserve the seeded exponent derivative when the power or
the derivative coefficient overflows or underflows. A negative base with an active exponent gives a NaN
exponent derivative. Inactive exponents avoid the logarithm. The exponent
derivative is zero for a unit base or a zero base with a positive exponent.
For `a % b` the primal uses the system floating-point remainder function.
The derivative treats the integer quotient as constant, including at a
multiple of the divisor. The `*_algebraic` and `*_fast` intrinsics use the same
derivatives as the corresponding scalar operators. Fast arithmetic still requires
finite inputs and results. The primal `mul_add` and `fmuladd` retain fused rounding.
When one multiplier is inactive, forward mode also fuses the tangent's
multiplication and addition. The exponent of `powi` can be
a literal or a `Const` input of type `i32`. It stays integral for the
power calculation, including `i32::MIN`. The derivative of `copysign`
uses the input sign bits, including at signed zero, and treats the sign
source as locally constant. The derivative of `abs` uses the same sign
convention, giving slopes +1 at positive zero and −1 at negative zero.
For `floor`, `ceil`, `trunc`, `round` and `round_ties_even`, the transform
evaluates the primal without propagating a tangent. Consequently the
standard `x - x.trunc()` implementation of `fract` propagates the tangent
of `x`. These conventions also apply at discontinuities.
Expansion is bounded to
32 nested functions and 256 bodies per derivative. Arguments and result
use the same scalar float type (`f32` or `f64`), except for inactive controls.
Signed and unsigned integer inputs up to 64 bits marked `Const` can be
compared, passed to helpers or cast to another supported integer or the
float type. Casting a boolean control or comparison result to an integer
produces zero or one with no tangent. A float cast to one of these integer
types uses Rust's saturating conversion (including NaN to zero). Its
tangent is set to zero by convention, even at discontinuities.
Bitwise operations and shifts preserve the integer width,
signed right shift and the primal's shift overflow checks. A cast contributes
its primal value without a tangent, including for loop counters. Integer
negation, addition, subtraction and multiplication preserve the primal's overflow
checks. Integer division and remainder preserve Rust's truncation toward
zero, including the sign of the remainder. Zero divisors and signed
`MIN / -1` or `MIN % -1` still panic with overflow checks disabled.
Forward inputs can be `Dual` or `Const`, with a `Dual` or `DualOnly` result.
For one direction a `Const` scalar result returns just the tangent, as in
the pinned standard library's nested-function example.

Read-only references to scalar floats, tuples of 1 to 32 fields,
ordinary structs and fixed arrays of 1 to 128 floats can be
`Dual` inputs. Non-packed
structs with up to 32 fields may mix the primal float type with nested
tuples, non-packed structs and fixed arrays. Each path supports up to eight
field or index steps, with at most 32 distinct paths per input.
A shared record or array may use runtime indices at multiple levels
on a path to a scalar of the result float type. Each dimension uses
rustc's stride and a bounds check. Only the selected scalar and its
shadow are accessed. Borrowed and by-value structs and tuples may contain booleans and
integers up to 64 bits used as controls or coefficients. They supply no
tangent and their shadow fields are never read or written.
Other fields, including recursive pointers, may be present but
cannot be accessed by the primal. Their shadows remain untouched.
Field accesses use rustc's layout for both the input and its shadow.
Forward mode also accepts non-packed structs and tuples passed by value
as `Dual` inputs, including fields holding shared references to scalar
floats. Supply each tangent by value with the same field types.
Both modes accept non-packed structs and tuples without destructors as
by-value `Const` coefficients alongside active arguments.
Give each direction a separate seed
reference of the same type as its primal. Array indexing supports literal indices
and inactive `usize` inputs with bounds checks. These inputs are read-only.

A unit-returning forward function may use one `Dual` output of type
`&mut f32` or `&mut f64`. Pass a mutable scalar reference for each
direction after that output. On normal return, assignments replace the
primal value and its tangents. Reading the output first includes its old
value and tangents in the computation. A branch with no assignment
preserves them.

A scalar-returning function may also update one mutable scalar with
scalar arguments. Forward mode uses `Dual` with separate tangents for
the return and stored values. Reverse mode uses `Duplicated`: the
incoming shadow seeds the final stored value and the explicit seed
weights the return. The shadow receives the combined gradient with respect
to the original stored value. Both modes accept arithmetic, branches and
loops with scalar helper calls. A helper can return its result directly
into the mutable scalar. A loop may instead return `()`
and update just the mutable scalar. In reverse mode its incoming shadow
is then the only output seed. Integer arithmetic checks are
supported. Prior primal writes are committed before scalar calls and
on failed checks. Shadow updates require a normal return. In reverse loops the
mutable input and each `Duplicated` shared scalar count toward the limit
of 16 independent inputs. Shared scalar inputs may also be `Const`, or
`Dual` in forward mode. A shared input's adjoint accumulates into its
shadow even when other arguments reference the same primal value.

Forward-over-reverse supports one Hessian-vector product for a primal
that reads a fixed array of 1–32 floats and assigns one scalar output.
The reverse macro uses `Duplicated, Duplicated`. Its enclosing forward
function must pass all four arguments directly to the generated reverse
function and do nothing else. The forward macro uses four `Dual` inputs.
With output seed `s`, seed tangent `ds` and direction `v`, the gradient
accumulates `s ∇f` and its tangent accumulates `ds ∇f + s H v`. Both seeds
are cleared. This path accepts fixed indices, copies, constants, addition,
subtraction and multiplication in straight-line code up to 1,024 nodes.

A forward function of the form `fn f(x: &[f32], y: &mut [f32])` (also
`f64`) can write fixed indices of `y` using scalar arithmetic on fixed
indices of `x`. Rustle calls the primal once, preserving its assertions,
then writes tangents for the indices that it assigned. Reading `y`, loops
and data-dependent stores are unsupported. The limit is 128 stores and
1,024 graph nodes. With `Dual, Dual`, give each direction its own slice.
With `Dualv, Dualv`, concatenate the directions into one slice per input
or output. The stride is the corresponding primal slice's full length.
Each shadow access is bounds checked.

Forward mode accepts widths 1 through 16. To compute multiple directions
with one primal evaluation, place the width after the derivative name and
pass each `Dual` argument followed by its seeds. For example,
`#[autodiff_forward(dp, 2, Dual, Dual, Dual)]` on
`fn product(x: f64, y: f64) -> f64 { x*y }` makes
`dp(3., 1., 0., 4., 0., 1.)` return `[12., 4., 3.]`. For widths above
one, the result is an array with one tangent per direction and a leading
primal value only for `Dual`.

A backend also advertising `(rustle-autodiff-reverse-v1)` accepts
width-one `#[autodiff_reverse]` with `Active`, `Const` and `Duplicated` inputs.
Use at least one `Active` or `Duplicated` input and an `Active` or
`ActiveOnly` result. Pass the output
seed last. For `#[autodiff_reverse(grad, Active, Active, Active)]` on
`fn f(x: f64, y: f64) -> f64 { x * y }`, calling `grad(2., 3., 4.)` yields
`(6., 12., 8.)`. The first field holds the primal result. `ActiveOnly`
omits that field. A single gradient is returned as a scalar, and multiple
gradients are returned as a tuple.

A scalar function without loops can mix `f32` and `f64` inputs,
use explicit casts in either direction and branch on booleans, integer
controls or float comparisons. Integer casts and checked arithmetic
follow the operand types, including conversions through a narrower float.
Scalar helpers and math intrinsics can use either width. An acyclic
scalar helper with available MIR can accept different input and result
widths and cast inside the function. Intrinsics still use a single width.
Primitive `From` and `Into` calls support widening `f32` to `f64`, float
identity conversions and lossless integer or boolean conversions to
floats. Discrete inputs contribute only their primal value. Predicates and `to_bits` use the type of
their float argument regardless of the enclosing function's result.
Mixed widths do not extend to mutable float references or loop helpers.
User-defined foreign declarations remain unsupported even when they
have the name of a standard math function. Only the selected branch contributes a derivative. This includes shared scalar
references (`Dual`, `Duplicated` or `Const`) and float fields
of tuples and non-packed structs, borrowed or passed by value with the
supported activities. Unused fields retain their shadow values.
The tangent follows the
primal cast. In reverse mode the seed has the output type and each
gradient has the corresponding input type, including unused inputs.

For an integer-only reverse function, Rustle follows the inactive integer
rule in [Enzyme's activity analysis](https://github.com/EnzymeAD/Enzyme/blob/main/enzyme/Enzyme/ActivityAnalysis.cpp).
For example, `fn square(x: &i32) -> i32 { x * x }` with a `Duplicated`
input and an `Active` result returns the ordinary integer square and leaves
the existing shadow unchanged for any seed. The primal retains Rust's
overflow behavior. This path accepts shared references to the same
integer type, copies, constants, addition, subtraction and multiplication.
It includes `i128` and `u128` when the target ABI returns one direct scalar.
Floating-point intermediates and bitcasts remain unsupported.

On targets supporting half and quad arithmetic, reverse mode also accepts
straight-line `f16` or `f128` functions whose inputs are all `Duplicated`
references of the same float type. Use explicit dereferencing, copies,
constants, negation, addition, subtraction, multiplication and division.
The same arithmetic lowering handles both the primal and its gradient.
Branches, loops and math intrinsics require `f32` or `f64`.

For a read-only `&f64` or `&mut f64` argument, use `Duplicated` and
pass a mutable gradient reference immediately after the primal argument.
For example, differentiating `fn square(x: &f64) -> f64 { *x * *x }` with
`#[autodiff_reverse(grad, Duplicated, Active)]` makes
`grad(&3.0, &mut dx, 2.0)` return 9 and add 12 to `dx`. The same rules
apply to `f32`, the non-packed structs described above, tuples
of up to 32 elements and arrays of up to 128 elements of the result type.
Shared references to scalars, tuples and fixed arrays can also be marked
`Const` in forward and reverse mode. For example, a coefficient array
`&[f32; 3]` takes one argument even in a batched forward call. It receives
no shadow or gradient.
Arrays accept literal or inactive `usize` indices. In both modes, a function
with one array input can copy the entire input to a fresh local array
of the same type via a non-inlined helper wrapping `ptr::copy_nonoverlapping`.
The helper must only perform that copy. Subsequent reads of the local array
must use constant indices. Partial copies and writes after copying are
unsupported.
A straight-line function may read a float field directly from a shared
union reference. Use a non-packed union whose fields are all the result
float type or integers of the same width. Initialize every byte of the
primal and shadows. Multiple names for the same float share a single
gradient. Nested unions, pointers and partially overlapping fields are
unsupported.

Shared scalar inputs support arithmetic with or without explicit dereferencing
(for example, `x * x` for `x: &f64`) and can be passed to scalar helpers.
In acyclic functions, floating-point slices support `.len()` and indexing
by a literal or an inactive `usize`. The selected element must be in bounds
for both the primal slice and each shadow slice. Shared `&[f32]` and
`&[f64]` coefficient slices may be marked `Const`. They take no shadow
argument and keep their normal Rust bounds checks. A shared Boolean mask
or integer slice (up to 64 bits) may also be indexed as a `Const` input.
A whole-slice sum
of a `Const` input has zero tangent in every lane. Empty slices work on paths
without an element access. A shared slice of non-packed structs, tuples or fixed
arrays can also select a float by index, following up to eight nested
fields or array indices. Each lane checks its own slice length, and each
inner index is checked against the corresponding array length. Boolean
flags and integer coefficients inside a row use only the primal. This also
works with fixed arrays of rows or inactive controls up to 32 elements.
In acyclic arithmetic, an indexed float can be cast between `f32` and
`f64`. Every shadow uses the input field's precision and alignment.
A function taking a single floating-point slice
or shared `&Vec<f32>` or `&Vec<f64>` can return `a.iter().sum()` in forward
or reverse mode. A primitive float slice also accepts `.iter().copied().sum()`
or `.iter().cloned().sum()`. For vectors, an explicit `a.as_slice().iter().sum()`
also works. Both forms use the initialized length of each vector,
regardless of allocation capacity. Every shadow must
cover the primal length. Reverse mode adds the seed to each corresponding
element and leaves any trailing shadow elements unchanged. Other iterator
adapters and user-defined folds on dynamic slices remain unsupported.

Reverse mode supports widths 1 through 16 for a unit-returning function
with one `Duplicated` input array, one `Const` parameter array and one
`Duplicated` writable output array. Each array has 1 to 16 elements of
the same `f32` or `f64` type. Assign each output once in index order from
`x.iter().map(...).sum()` or `x.windows(k).map(...).sum()`, with constant
window size between one and the input length. Each closure captures the
parameter array by shared reference and can combine constant indices,
scalar arithmetic and constant-exponent `powi`. Each lane adds its
contributions to the input gradient, including overlapping windows,
and consumes its output seeds. The compiler limits closure expansion
to 16,384 MIR statements and terminators.

A non-packed dynamically sized struct containing a float followed by a
slice of the same float type supports `p.bias + p.data.iter().sum::<f32>()`
(or the corresponding `f64` expression). The scalar field is added after
the slice reduction. Its shadow receives the same reverse seed as each
element. Unit slices also support a length cast such as `xs.len() as f64`
without loading or writing any elements.
Only the selected branch contributes to each gradient. Writes through
the primal reference are rejected for these scalar-returning functions.

Reverse mode accepts direct read-only loads from `*const f32`, `*mut f32`
and their `f64` equivalents as `Duplicated` inputs. The shadow is a mutable
raw pointer to the same float type. Access occurs only on a selected path.
Callers must ensure the primal is readable and the initialized shadow is
writable, correctly aligned, live and separate from the primal on that path.
Pointer arithmetic and stores through raw pointers are unsupported.
A borrowed `&Box<f32>` or `&Box<f64>` also accepts a `Duplicated` shadow
of type `&mut Box<_>`. Direct dereferences contribute to the boxed
gradient without replacing the allocation or mutating the primal.

A single fixed-array input also supports loops over constant `usize`
ranges, such as `for i in 0..2 { for j in 0..3 { sum += a[i][j]; } }`.
A `while` loop can compare static `usize` counters and update them with
addition or subtraction when the result fits the target's `usize`.
Both modes unroll the index calculations and differentiate the actual
float operations, including negation and supported same-precision math
intrinsics such as `sqrt`, `abs` and `mul_add`. This path accepts up to
eight nonempty dimensions and
128 total elements. A float comparison may select arithmetic updates
with `if` or `if/else`. The paths must rejoin within eight basic blocks
without calls or nested branches. Data-dependent exits
are unsupported. The backend limits unrolling
to 16,384 MIR statements and terminators. Other loops over duplicated
references remain unsupported.

For a unit-returning reverse-mode function, one `Duplicated` argument
may be a writable `&mut f32` or `&mut f64` destination. Its gradient
slot supplies the seed for the final value. The wrapper updates the
destination and replaces its gradient with the derivative contribution
for the original value. For example, storing `x*x` into the destination
overwrites the original, so the old value receives zero gradient. A path
that leaves it unchanged preserves the seed.
For a single borrowed float array and mutable scalar output, reverse mode
also supports a local array initialized by a constant repeat (1–128 values),
fixed-index arithmetic including constant-exponent `powi`, and an
`iter().sum()` stored in the output.

A width-one wrapper for a function returning `()` with no inputs or
only `Const` arguments calls the original function once. Supported inputs
are `f32`, `f64`, `bool`, integers up to 64 bits and shared or mutable
references to those scalars or arrays and slices of them. Slice arguments
preserve both the pointer and length. Forward and reverse modes preserve primal
side effects, including updates to borrowed storage, without additional
seed or shadow arguments. A width-one reverse wrapper with only `Const`
inputs also accepts an `Active` or `ActiveOnly` scalar float result. The
primal runs once, including when the wrapper discards the return value.
The seed has no gradient to update.

For acyclic scalar functions, unused unit and zero-sized struct or tuple
arguments without destructors may be marked `Const`. Pass each marker in
its original position without a tangent or shadow. In particular,
`fn f(_: (), x: &mut f64) {}` with forward activities `Const, Dual`
leaves both the scalar and its tangent unchanged.

A float comparison in the differentiated function can select an `if` arm.
Each arm runs its own derivative, following Rust's comparison semantics at
ties and for NaN. For example, `if x >= y { x } else { y }` routes the
gradient to `x` at a tie. In acyclic functions, a branch in a directly
called scalar helper can also select the path. Each path continues in the
caller with its own derivative graph. The compiler expands up to 32
conditional splits across the derivative's call tree.

Both modes support loops in the differentiated function with
scalar float arithmetic and comparisons. Loop counters may be integer
locals or `Const` integer parameters up to 64 bits, including `usize`.
They support copies, comparisons, negation, addition, subtraction, multiplication,
division, remainder, bitwise operations, shifts and integer casts with
the primal's overflow checks. For example, `while i < n { acc *= x; i += 1; }`
can use a `usize` counter and a `Const` iteration count. Each iteration
evaluates the primal once. All directions follow the same branches and
iteration count.

For a scalar-output loop, `#[autodiff_reverse]` supports up to 16 active
inputs. It propagates one partial derivative per active input, then
multiplies these by the output seed at the return. This uses storage
independent of iteration count. The order of floating-point operations
can produce different rounding or intermediate overflow from the
backward sweep used for acyclic functions.

A scalar wrapper may call a non-inlined helper that contains a loop.
The wrapper can reorder, repeat or compute scalar arguments before the
call and use the result in a straight-line return expression. The call
must have a single return continuation and no pending branches.

A non-inlined scalar helper called in a loop can return one of two float
expressions selected by a boolean. Both arms must go straight to a common
return and use only scalar copies, constants, negation, addition,
subtraction and multiplication. The inactive arm contributes no tangent.

Other loops in non-inlined callees, more complex branching helpers in loops, recursion,
unresolved indirect calls and other Enzyme options produce compile errors. No external differentiation pass
or LTO is required.

### Check autodiff on AArch64 or RV64 GNU/Linux

The cross check runs the primary forward and reverse derivative fixture
at optimization levels 0 and 3. It also exercises bounds and overflow
behavior and inspects the target object for unexpected LLVM payloads
or external differentiation dependencies. Install the matching Rust
target, GNU cross toolchain and QEMU user emulator. Set
`QEMU_LD_PREFIX` if the target libraries are outside their usual path.

```sh
python3 tools/test-autodiff.py "$RUSTC" "$BACKEND" --cross-positive aarch64
python3 tools/test-autodiff.py "$RUSTC" "$BACKEND" --cross-positive riscv64
```

The type-tree matrix and compile-failure cases run separately.

### Reproduce the autodiff type-tree matrix

Use the pinned Ohm source checkout with both the `type-trees` and `rlib`
directories under `tests/run-make/autodiff`. The full matrix is opt-in.

```sh
python3 tools/test-autodiff.py "$RUSTC" "$BACKEND" \
    "$OHM_SOURCE/tests/run-make/autodiff/type-trees" --full-type-tree-matrix
```

At each of the six optimization levels (`0`, `1`, `2`, `3`, `s`, `z`),
the harness runs 24 programs invoking derivatives and 12 exercising only
the primal. It also compiles the dynamically sized type library to an
object, for a total of 222 checks. This exercises unchanged Rust sources
through Rustle. The upstream LLVM IR FileCheck assertions are excluded.
Without the flag, the harness skips primal-only fixtures and runs the other
cases at levels 0 and 3, plus the three-dimensional array at all levels.

Separately, the harness appends Rust tests to in-memory copies of the
upstream examples to check derivatives that the original programs leave
untested. At levels 0 and 3 it checks union, vector and array gradients and
verifies that integer shadows are unchanged. The default run covers
`i128` and `u128`. The full run covers all ten integer fixtures and adds
checks for discarded derivative results and dynamically sized inputs,
for 52 supplementary test runs in total. These tests do not count toward the 222
unchanged-source checks.

## OpenMP Test mode

A staged Cranelift backend advertising `(rustle-offload-test-v1)` accepts a
single `-Zoffload=Test` on x86-64, AArch64 and RV64GC GNU/Linux. Static
musl executables on AArch64 and RV64GC also support this option. For a nightly
crate using the experimental offload intrinsics, pass the flags to the
kernel's host crate with
`cargo rustle rustc --bin myapp -- -Zunstable-options -Csymbol-mangling-version=v0 -Zoffload=Test`.

Test and Host modes require `(rustle-aarch64-offload-v1)` on AArch64
and `(rustle-rv64-offload-v1)` on RV64GC. The
[RV64 instrumentation test](../tools/test-riscv64-instrumentation.py)
uses private host providers to check query and launch arguments, image
registration and unregistration. It does not execute code on a GPU.
Test mode emits OpenMP registration records and host calls. Link a provider
for `__tgt_target_data_begin_mapper`, `__tgt_target_kernel` and
`__tgt_target_data_end_mapper`. The [ABI test](../tools/test-offload-query.py)
uses a C stub to check scalar and borrowed arguments without a GPU. This
mode does not compile a device image. To run the ABI test on a static
musl host executable, pass `aarch64-unknown-linux-musl` or
`riscv64gc-unknown-linux-musl` after the compiler and backend paths. The
test supplies static OpenMP providers for image registration and launch
callbacks.

### Registering a prebuilt device image

For a backend advertising `(rustle-offload-elf-v1)`, pass the absolute path
to a matching little-endian ELF64 device image to the final executable only.
Install compatible OpenMP host libraries (`libomptarget` and `libomp`) and
the appropriate device runtime separately.

```bash
CARGO_INCREMENTAL=0 cargo rustle rustc --bin myapp -- \
  -Zunstable-options -Csymbol-mangling-version=v0 "-Zoffload=Host=$PWD/device.elf"
```

The host embeds the image, registers its descriptor at startup and unregisters
it at exit. Cargo tracks the image in rustc's dependency file. Tests use mock
runtime libraries and check byte-for-byte registration after replacing the
image. They do not exercise GPU execution. Host mode supports link output
with optional dep-info. GNU/Linux targets require dynamic linking. For
AArch64 and RV64GC Linux with static musl, supply matching static archives
`libomptarget.a` and `libomp.a` via `-Lnative=/path/to/libraries`.
The Cargo wrappers reject
PTX assembly, `HostMetadata`, `Device` and combinations of modes.

## Optional thread checks

With the pinned nightly, rust-src and a backend advertising
`(rustle-tsan-access-v1)`, rebuild the target standard library using the
same sanitizer and panic settings as the binary. The example requires
GCC's shared libtsan and an x86-64 GNU/Linux host with compatible shadow
memory mappings. This optional runtime is outside the LLVM-free bootstrap.

```sh
flags='-Cpanic=abort -Zsanitizer=thread -Zunstable-options -Crelocation-model=static -Clink-arg=-no-pie'
flags="$flags -Zexternal-clangrt -Zpre-link-arg=-Wl,--push-state,--no-as-needed,-l:libtsan.so,--pop-state"
RUSTLE_ENGINE=cranelift RUSTLE_CLIF_ONLY=1 CARGO_PROFILE_DEV_PANIC=abort RUSTFLAGS="$flags" \
    cargo rustle run -Zbuild-std --target x86_64-unknown-linux-gnu
```

The launchers require explicit linkage and the exact backend marker.
Instrumentation covers explicit memory operations and selected atomic
intrinsics. It cannot see memory references inside assembly. See the
[compatibility matrix](compatibility-matrix.md) for other limits.

## Optional address checks

On x86-64 GNU/Linux, backends advertising `(rustle-asan-access-v1)`
support outlined checks with GCC's shared libasan. Like liblsan, this
optional runtime shares code with compiler-rt. It is outside the
LLVM-free bootstrap. To opt in for a dynamically linked executable, use

```sh
flags='-Zsanitizer=address -Zexternal-clangrt -Zpre-link-arg=-Wl,--push-state,--no-as-needed,-l:libasan.so,--pop-state'
RUSTFLAGS="$flags" cargo rustle run
```

The standalone `x86_64-unknown-linux-gnuasan` target enables the same
checks by default. Each object retains startup entries for `__asan_init`
and the v8 runtime ABI check. Linking requires the explicit external
runtime and pre-link arguments above. The test builds and runs a
`no_core` executable with system libasan. Target std and Cargo support
for this triple remain unverified.

Rustle calls `__asan_loadN` and `__asan_storeN` for explicit CLIF memory
operations in instrumented functions before machine lowering. Automatic
allocation tracking depends on the runtime's allocator interposition.
Functions marked `#[sanitize(address = "off")]` skip these checks.
The implementation does not add stack or global redzones, instrument
inline assembly or rebuild precompiled dependencies. Bulk memory calls
depend on runtime interceptors. This mode cannot establish that all
accesses are safe. Use `-Zsanitizer-recover=address` with
`ASAN_OPTIONS=halt_on_error=0` to continue after an outlined check reports
an error. The default callbacks terminate the process. Ignorelists are rejected.

## Optional system LeakSanitizer

A matching staged Cranelift backend can link GCC's shared `liblsan.so`
for x86-64 GNU/Linux executables that use the system allocator. This is an
optional external dependency. GCC's sanitizer runtime shares source with
LLVM compiler-rt and is outside the LLVM-free bootstrap. No rustc sanitizer
archive or LLVM code generator is required by this mode.

```bash
flags='-Zsanitizer=leak -Zexternal-clangrt -Zpre-link-arg=-Wl,--push-state,--no-as-needed,-l:liblsan.so,--pop-state'
RUSTFLAGS="$flags" RUSTDOCFLAGS="$flags" cargo +rustle test --target x86_64-unknown-linux-gnu
```

The explicit target keeps host build scripts and procedural macros separate.
The pre-link flag retains the shared runtime before libc even when rustc
uses `-nodefaultlibs`. Only AOT executables and rlibs are supported. Avoid
static CRT, custom allocators and other sanitizers. Leak checks require a
host where LSan can suspend threads. Some sandboxes and debuggers prevent
this. Run `python3 tools/test-lsan.py <rustc> <backend>` to check a clean
process, an intentional leak and a program using `-Zcodegen-emit-retag`
with separate C hooks. Its `--link-only` mode checks dependency order
and compiler diagnostics without testing leak detection.

## Native source coverage

Use [the coverage runner](../tools/coverage.py) with the portable host.
Choose a fresh output file. Both commands also instrument doctests.

```sh
python3 tools/coverage.py --source-root . --level branch -o coverage.info -- cargo +rustle test --offline
python3 tools/coverage.py --source-root . --level condition --format json -o spans.json -- cargo +rustle test --offline
```

For GNU/Linux cross runs and static AArch64 and RV64GC Linux musl builds,
the coverage, native trace and PGO runners compile their collector with
the target GCC. They read Cargo's
`--target` option before the workload's `--`, then fall back to
`CARGO_BUILD_TARGET`. If you select the target in a Cargo configuration
file, repeat it explicitly here. Use one architecture per run and
configure the Cargo runner for that target. For example, with QEMU and
the RV64GC GNU cross toolchain installed, run the following command.

```sh
export CARGO_TARGET_RISCV64GC_UNKNOWN_LINUX_GNU_RUNNER="qemu-riscv64 -L /usr/riscv64-linux-gnu"
python3 tools/coverage.py --source-root . --level branch -o rv.info -- cargo +rustle run --target riscv64gc-unknown-linux-gnu
```

The default `block` level records code regions and function entries.
`branch` adds true and false outcomes. `condition` also measures the last
operand in expressions such as `let enabled = a && b;`. If `a` is false,
that evaluation contributes to neither outcome of `b`. The compiler
does not record combinations of condition outcomes needed for MC/DC.

The default LCOV report summarizes line and function hits and includes
branch edges when available. JSON format `rustle-spans-v1` has a `files`
array with `path`, `functions`, `regions` and `branches` per file. Function
entries include the name, first line and hits. When different definitions
share a function path in one file (for example, under different `#[cfg]`
conditions), their names include `@line:byte`. Repeated calls and generic
instantiations of one definition share its count. Regions and branches use
one-based line numbers and zero-based UTF-8 byte offsets within each line.
The end position is exclusive. Branch `block` numbers match LCOV's IDs
within the file. `evaluated` is the sum of `true_hits` and `false_hits`.
`never_evaluated` means neither edge was taken in any recorded run.

Use `--standalone-doctests` to measure each snippet in a separate process,
including in Rust 2024 crates. This passes `--merge-doctests=no` to rustdoc
only. This mode rejects doctest compiler options that disable coverage or
discard all source spans. Otherwise, a successful test run could report
only calls into the library. Use the matching Rustle rustdoc for snippet
coverage. The pinned
upstream version reports lines one too high when it inserts an `extern crate`
declaration. The Rustle host corrects this offset during native coverage.

For standalone doctests, rustdoc supplies the original source path and a
line offset. Function names end with `@<line>` to distinguish separate
snippets in the same file. Byte offsets refer to the compiled snippet
and exclude documentation comment prefixes. Merged doctests still
measure the library calls, but the temporary runner and bundle are omitted.

Use `--source-root .` before sharing a report. It includes only existing
files inside that directory and emits relative paths. Without it, both
formats can include absolute compiler source paths.

If rustc remaps the checkout to `/project`, pass
`--source-root . --source-prefix /project` to the coverage runner.
Only recorded paths under that prefix are considered. The runner looks
up each suffix under the local root and checks that the file stays
inside it. Use `--source-prefix .` for workspace-relative records when
running from another directory.

## Native function tracing

With a matching portable GNU/Linux host, run from the checkout and
choose a fresh trace path. The [cross-run instructions](#native-source-coverage)
also apply to native function tracing.

```bash
python3 tools/xray.py -o trace.json -- cargo +rustle test --offline --manifest-path examples/hosted/Cargo.toml
```

The runner adds `--cfg=rustle_native_trace` and a GCC-built collector to
Cargo and doctest builds. Open the resulting Trace Event JSON in a local
viewer. Each instant event carries a symbol, a monotonic timestamp, a
process and thread ID, and a category (`entry`, `return`, `tail` or `unwind`).
The `unwind` event records a MIR cleanup resuming exception propagation
after local drops. The unwinder can skip frames without cleanup, so an
entry may have no matching exit. A self tail call lowered to a loop stays
in the same function. Build scripts can contribute events.

Instrumentation covers emitted MIR functions, excluding naked functions
and `#[instrument_fn = "off"]`. Prebuilt dependencies and inlined calls
have no separate events. The collector appends each event to a private
file and exits with status 125 on I/O failure. Use short runs because logging
changes timings and traces grow with call count. Review symbols before
sharing.

## XRay entry sleds

On a staged GNU/Linux x86-64 backend advertising `(rustle-xray-entry-v1)`,
use `RUSTFLAGS="-Zinstrument-xray=always,skip-exit" cargo rustle build`
to emit XRay entry sleds. Each instrumented function has a two-byte
aligned jump over nine NOPs and a version 2 ELF `xray_instr_map` record.
Backends advertising `(rustle-xray-exit-v1)` also support
`-Zinstrument-xray=always` for entries and exits together. Each normal
return gets an aligned RET and ten NOPs. Tail transfers get a jump over
nine NOPs before the final branch. The version 2 map uses kind 1 for
returns and kind 2 for tail transfers. Self-recursion lowered to a loop
stays inside the function. Unwinding can bypass the return sled.

On AArch64 Linux with GNU or static musl, use a backend advertising
`(rustle-aarch64-xray-v1)`.
Each sled is a 32-byte sequence consisting of a branch over seven NOPs,
at the entry or immediately before a return or tail branch. The same
three map kinds, compiler modes and trace formats apply. Activation
requires the event handler to be in range of a direct BL instruction
(±128 MiB). The x86-specific combinations with FENTRY, CET and return
thunks do not apply to AArch64.

For exits alone, use `-Zinstrument-xray=always,skip-entry` with a
backend advertising `(rustle-xray-skip-entry-v1)`. The reader resolves
each return or tail event using the function address in its own map
record. Functions without a machine return or tail transfer emit no
events in this mode.

The program runs normally with the sleds inactive. To collect all three events
from one executable, link the optional GNU/Linux runtime into the final
binary. For example, from the repository root with your binary name
substituted, run

```sh
gcc -O2 -fPIE -c tools/xray-entry.c -o xray-entry.o
RUSTFLAGS="-Zinstrument-xray=always" cargo rustle rustc --bin myapp -- \
  -Clink-arg="$PWD/xray-entry.o" -Clink-arg=-lc -Clink-arg=-Wl,-z,start-stop-gc
RUSTLE_XRAY_FILE=entries.bin target/debug/myapp
python3 tools/xray.py --entries entries.bin --elf target/debug/myapp -o entries.json
```

Use a fresh file for each run. By default each little-endian `<QQ` record contains
the Linux thread ID and the sled's ELF virtual address, independent of
PIE relocation. The map resolves sled addresses to function symbols, including padded entries.
This compact Rustle stream has no timestamps. The reader checks the entry map and resolves names with
GNU objdump and gcc-nm using the original unstripped executable. Keep it
with the trace. By default the stream has no build ID, so a different executable with
overlapping entry addresses can give incorrect names.

Set `RUSTLE_XRAY_BUILD_ID=1` to check the binary before converting a trace.
Link with GNU `-Wl,--build-id`. The main executable must carry one mapped
GNU build ID of 1 to 64 bytes. Missing IDs cause exit status 125. Both
compact and timed streams then start with `RXELF001`, a little-endian
64-bit ID length, and the raw ID bytes. The converter uses GNU `readelf`
to reject a missing or mismatched ID before creating the output. Keep
the original unstripped executable. A build ID cannot detect changes
made after linking.

For compact streams the Chrome Trace Event JSON field `ts` counts records starting at zero in
file order across all threads. The viewer's time axis represents sequence
only. Each event includes the thread ID, sequence number and ELF address.

To collect timestamps and process IDs, run the same binary with
`RUSTLE_XRAY_TIMED=1 RUSTLE_XRAY_FILE=timed.bin target/debug/myapp`.
The reader detects the eight-byte ASCII header `RXTIME01`. Each subsequent
little-endian `<4Q` record holds the thread ID, ELF address, process ID and
`CLOCK_MONOTONIC` timestamp in nanoseconds. The viewer uses microseconds
for `ts` and retains nanoseconds in `args.monotonic_ns`. Concurrent writes
can arrive out of timestamp order. The sequence field still reflects file
order. Timed mode adds two system calls per event. The reader gets
each sled's function and event category from the executable. To include
unwind events, use the native trace runner above.

Tracing covers the main executable. With glibc it starts in preinit.
On AArch64 with static musl, compile `tools/xray-entry.c` with
`-DRUSTLE_XRAY_MUSL` and link it using `-Zpre-link-arg=xray-entry.o`.
Activation runs in a priority-101 constructor after musl initializes the
environment. Earlier constructors run with inactive sleds. To exercise
this path, run `python3 tools/test-aarch64-xray.py "$root/bin/rustc" "$plugin" --musl`.

Activation needs a single thread at startup, readable `/proc/self/task`,
supported page sizes
(4 KiB on x86-64 and 4, 16 or 64 KiB on AArch64) and
permission to change sled pages from RX to RW and back at startup.
It never requests RWX. Missing or invalid maps, denied activation,
existing output or a failed event write cause exit status 125. Leave
`RUSTLE_XRAY_FILE` unset to keep all sleds inactive.

This mode excludes naked functions and `#[instrument_fn = "off"]`.
With `always,skip-exit`, the compiler accepts `ignore-loops` and
`instruction-threshold=N` in any order. The `always` setting forces
instrumentation even for small functions with no loop. For example,
`-Zinstrument-xray=ignore-loops,instruction-threshold=200,always,skip-exit`
emits the same entries as `-Zinstrument-xray=always,skip-exit`.
On hosts advertising `(rustle-xray-select-v1)`, `-Zinstrument-xray` selects
functions with at least 200 Cranelift machine instructions or a natural
loop in the optimized control-flow graph. For example,
`-Zinstrument-xray=instruction-threshold=80,ignore-loops` uses the size
test alone. Zero selects all eligible functions. Counts come from Cranelift
VCode before binary emission, so functions near the threshold can differ
from LLVM builds. A wide ABI wrapper follows its private body's selection.
`#[instrument_fn = "on"]` forces selection. Skipping both event types and
using JIT remain unsupported.

On AArch64 GNU/Linux, `-Zinstrument-mcount=yes` requires a backend
advertising `(rustle-aarch64-mcount-v1)`. It passes the caller return
address in x0 to glibc's `_mcount`. GNU gprof records calls to MIR
functions unless excluded with `#[instrument_fn = "off"]`. Naked
functions keep their own entry sequence. FENTRY remains x86-64 only.

On RV64GC GNU/Linux, use `-Zinstrument-mcount=yes` with
`(rustle-rv64-mcount-v1)`. The backend passes the caller return address
to glibc's `_mcount` in a0. The [RV64 profiling test](../tools/test-riscv64-mcount.py)
checks GNU gprof call counts at optimization levels 0 and 3, including
exclusions for naked functions and `#[instrument_fn = "off"]`. The
`fentry` option remains unavailable on RV64.

On static Linux musl executables for AArch64 and RV64GC, provide a
profiling hook when using `-Zinstrument-mcount=yes`. The hook receives
the caller return address in x0 for AArch64 (`_mcount`) or a0 for RV64GC
(`mcount`). Compile it separately without profiling and pass the object
with `-Zpre-link-arg=collector.o`. The [musl probe](../tools/test-musl-mcount.py)
checks caller addresses and counts at optimization levels 0 and 3 using
a private collector. It does not require glibc or generate `gmon.out`.

With `(rustle-xray-mcount-v1)`, XRay can run alongside ordinary GNU
`-Zinstrument-mcount=yes` or `-Zinstrument-mcount=fentry`. The XRay entry
sled precedes the hook. A size or loop filter affects XRay alone, while
`#[instrument_fn = "off"]` disables both hooks on that function.
The `fentry-record` and `fentry-nop-record` modes remain unsupported.

With `(rustle-xray-pfe-v1)`, XRay and `-Zpatchable-function-entry` can be
combined. Per-function patch attributes override the global pad. Prefix NOPs
precede the public symbol. Entry NOPs follow the optional ENDBR64 and precede
the XRay sled. On x86-64, odd counts may require one extra NOP for alignment.
AArch64 GNU/Linux requires `(rustle-aarch64-pfe-v1)`. Counts on AArch64
refer to four-byte NOP instructions. For example,
`-Zpatchable-function-entry=8,3,custom` places three NOPs before the symbol
and five at the entry. The `custom` section points to the first prefix NOP.
The patch table and the XRay map use separate addresses. Use a matching
`xray-entry.c` runtime and leave the entry NOPs intact until activation.

On Linux, `-Zstack-protector=strong` and `-Zstack-protector=all` require
`(rustle-aarch64-ssp-v1)` for AArch64 and `(rustle-rv64-ssp-v1)` for
RV64GC, in addition to `(rustle-ssp-v1)`. The generated
helpers read the glibc or musl `__stack_chk_guard` through the GOT and call
`__stack_chk_fail` on a mismatch. Strong mode covers explicit stack
slots. All mode also covers register-only functions with normal or
tail exits. Use the pinned compiler's
`-Zallow-partial-mitigations=stack-protector` for a partially protected
dependency graph.

On AArch64 Linux with glibc or musl, `-Zemit-stack-sizes` requires
`(rustle-aarch64-sizes-v1)`. Each ELF `.stack_sizes` record contains the
function address and the static frame size in bytes, including the saved
frame pointer, link register and any extra space for tail arguments.
Prefix NOPs do not shift the record away from the public function symbol.

For `-Zcf-protection=branch` or `full`, each entry sled follows the
four-byte ENDBR64 instruction. The map retains the function's original
address. Build the runtime and other native code with compatible GCC
`-fcf-protection` flags. The runtime verifies the landing instruction
before activating an entry. Existing shadow-stack restrictions on wide
tail transfers still apply.
On hosts with `(rustle-xray-thunk-v1)`, `-Zfunction-return=thunk-extern` retains
the jump to your `__x86_return_thunk` after each return sled. Use the matching
Rustle runtime so activation preserves the jump and records a return event.
With `(rustle-xray-wide-tail-v1)`, a wide SysV tail transfer emits its tail
event from the assembly helper, attributed to the public wrapper. Selection
follows the wrapper even when the body is filtered by size or loop count.
The shadow-stack restriction on these transfers still applies.
Use `-Zinstrument-xray=never` to disable instrumentation.

## AArch64 GNU branch protection

On AArch64 GNU/Linux, a nightly backend advertising
`(rustle-aarch64-branch-v1)` accepts `-Zbranch-protection=bti`,
`-Zbranch-protection=pac-ret` and combinations such as
`-Zbranch-protection=bti,pac-ret,leaf`. Return addresses use key A.
The `leaf` modifier also signs functions without a stack frame.
The pinned compiler treats branch protection as an ABI setting. Use a
matching sysroot or rebuild the standard library and dependencies with
the same settings. The C interoperability probe uses a core-free crate
so the test does not mix Rust libraries compiled with different options.

The staged emitter marks jump-table default destinations and unwind
handlers as indirect branch targets. The latter lets the unwinder
transfer control to a catch handler with BTI enabled. To test both the
application and libtest with a matching standard library, run
`bash tools/test-aarch64-branch-std.sh "$plugin"`. This offline probe
needs rust-src and cached build-std dependencies for the pinned nightly,
AArch64 GNU GCC and binutils, and qemu-aarch64 with BTI support.
It rebuilds with `bti,pac-ret,leaf` and checks an indirect callback,
a spawned thread and a panic caught with `catch_unwind`.

The compiler records the requested features in the ELF GNU property
note. The final executable also depends on compatible startup files and
libraries. Handwritten assembly remains responsible for its own landing
instructions.

With patchable entries, the public symbol remains a valid BTI landing
point. Entry NOPs follow BTI. The patch table points to the first
prefix NOP if present, otherwise to the first entry NOP.

The backend rejects GCS, B-key and PC-modified signing and XRay
instrumentation when combined with branch protection.
The separate `aarch64-unknown-linux-pauthtest` target keeps its own ABI.

## Cross binutils for standalone Linux output

When cross-compiling for AArch64 or RV64GC Linux with glibc or musl,
install GNU binutils with the prefix `aarch64-linux-gnu-` or
`riscv64-linux-gnu-`. If the target defaults to `cc` and no linker is
specified, Rustle selects the prefixed assembler, linker and object tools
for `--emit=obj` and `--emit=asm`. An explicit `-Clinker` still controls
tool discovery. For a final executable, specify a suitable cross linker.

Run `python3 tools/test-cross-binutils.py "$root/bin/rustc" "$plugin"`
to check all four targets, including assembly replay and symbol retention.

## RV64 Linux output options

For `riscv64gc-unknown-linux-gnu` and `riscv64gc-unknown-linux-musl`, check
the Cranelift version line for the RV64 marker for each output. Use the GNU cross linker and
install the corresponding binutils.

| Option | Required RV64 marker |
|---|---|
| `--emit=asm` | `(rustle-rv64-asm-v1)` |
| `-Zemit-stack-sizes` | `(rustle-rv64-sizes-v1)` |
| `-Zpatchable-function-entry` | `(rustle-rv64-pfe-v1)` |
| `-Zdebuginfo-compression=zlib` or `zstd` | `(rustle-rv64-dwarf-v1)` |
| `-Csplit-debuginfo=unpacked` or `packed` | `(rustle-rv64-dwo-v1)` |

For split DWARF on RV64, the pinned nightly requires
`-Zunstable-options`. For example, use
`-g -Zunstable-options -Csplit-debuginfo=unpacked -Cstrip=none`.
The [RV64 debug information test](../tools/test-riscv64-dwarf.py)
checks the skeleton and split unit IDs for versions 2 through 5
with both `-Zsplit-dwarf-kind=single` and `split`. It compares the
packed index with the executable and checks RVC and LP64D flags on
unpacked objects.

## AArch64 Linux debug information

With `(rustle-aarch64-dwarf-v1)`, `-Zdebuginfo-compression=zlib` and
`-Zdebuginfo-compression=zstd` use GNU objcopy from the target toolchain.
With `(rustle-aarch64-dwo-v1)`, use `-g -Csplit-debuginfo=unpacked` for
individual debug units or `-g -Csplit-debuginfo=packed` for a combined
`.dwp`. Split DWARF versions 2 through 5 are supported. For AArch64
and RV64 static musl, use `-Zunstable-options` and run
`tools/test-aarch64-dwarf.py "$root/bin/rustc" "$plugin" --musl` with Python 3.

## AArch64 GNU assembly

With `(rustle-aarch64-asm-v1)`, use `--emit=asm=entry.s` to generate a
GNU assembler listing for `aarch64-unknown-linux-gnu`. Set
`-Clinker=aarch64-linux-gnu-gcc` when cross-compiling. The backend uses
the matching GNU objdump to append a disassembly as comments. The listing
preserves AArch64 instructions with `.inst` and ELF fixups with `.reloc`.
Reassemble with `aarch64-linux-gnu-as entry.s -o entry.o` or with
`as entry.s -o entry.o` on a native AArch64 machine. Unsupported
relocation types produce a diagnostic.

## Freestanding AArch64 and RV64 compiler jobs

With `(rustle-bare-bfd-v1)`, the Cranelift-only rustc wrappers accept
the ten bare-metal and NuttX triples listed in
[the assembly probe](../tools/probe-bare-asm.py). The wrappers pass
`-Clinker-flavor=ld` and select GNU `ld.bfd` from the target toolchain.
The assembler, intermediate relocatable link and final link all use
the same prefix. A freestanding executable must supply its own entry
point. Hosted Cargo target selection and rustdoc retain their existing
target lists.

To exercise both wrappers with inline assembly, global assembly and an
entry point that exits through the QEMU user-mode interface, run

```sh
python3 tools/probe-bare-asm.py "$root/bin/rustc" "$plugin" \
    bin/rustle-cli.py crates/cli/target/release/cargo-rustle
```

The probe uses no core library, board startup code or NuttX services.

## Native CLIF LTO

For local optimization across codegen units within a single crate, a
matching backend accepts `-Zthinlto` on native links. An explicit `-Clto`
setting takes precedence. This mode keeps Cargo dependencies as separate
libraries. With `(rustle-z-output-v1)`, local ThinLTO supports native
object and assembly output. Use `-Ccodegen-units=4 --emit=obj=unit.o`.
Without multiple explicit units, or with `-o`, the pinned rustc forces
one codegen unit and disables local ThinLTO. Rustle issues a warning
when this happens.


Use `lto = "thin"` or `lto = true` in a non-incremental release profile.
On x86-64, AArch64 and RV64GC GNU/Linux and AArch64 and RV64GC Linux
with musl, the staged backend advertises
`(rustle-lto-v1)`. The Rust objects in each input archive must match
the selected target architecture. AArch64 also requires
`(rustle-aarch64-lto-v1)`. RV64GC requires `(rustle-rv64-lto-v1)` and
objects using the LP64D calling convention. For static musl links, use
`-Clink-self-contained=yes -Ctarget-feature=+crt-static`. Run
`tools/test-aarch64-lto.py` or `tools/test-riscv64-lto.py` with the compiler,
the backend path and `--musl` to check leaf imports, ABI validation and
merged assembly and Rust objects under both thin and fat LTO.
Cargo's `-Clinker-plugin-lto` for rlibs writes native objects with optional
CLIF summaries in excluded ELF sections. No external LTO plugin or
LLVM bitcode is used. Final links import eligible leaves from other
codegen units and rlibs into local callers. The pass handles
8-, 16-, 32- and 64-bit System V integer expressions with matching ABI
signatures and up to four arguments. Supported operations include
arithmetic and bitwise operations, shifts, rotates, byte swaps, bit
counts, comparisons and integer conversions. Small conditionals become
selects only when both paths are free of side effects and cannot trap.
Loops, integer division and memory accesses stay native.

The scalar floating-point pass accepts up to four arguments with the
same type as the result, either `f32` or `f64`, using the System V
calling convention. It preserves constant bits and operation order for
addition, subtraction, multiplication, division, negation and absolute
value. It skips conditional FP expressions, mixed types and conversions.
The `.rustle.clif.fp.v1` section is separate from integer records in
`.rustle.clif.v3`. Older consumers can still import integer leaves and
call the native floating-point functions. The
[float LTO probe](../tools/probe-float-lto.py) takes the compiler,
plugin and one or more Linux target triples. Pass `--legacy` followed
by a previous plugin path to check a mixed-version link.

Multiple definitions
of a symbol, including weak alternatives, prevent inlining across
the participating Rust objects. For library outputs, calls to symbols
on rustc's LTO export list stay intact so the dynamic linker can
resolve them to a definition in the executable. Other functions and
`#[inline(never)]` definitions retain their native implementations.
There is no interprocedural optimization between precompiled dependencies.

For a single binary, `cargo rustle rustc --release -- -Clto=thin`
selects LTO for the final link. Backends with `(rustle-rlib-lto-v1)`
also accept `RUSTFLAGS="-Clto=thin" cargo rustle nextest run --release`
when the library is an rlib. rustc defers the rlib's graph optimization
to the consuming binary. The same applies to fat LTO.

Use the Cargo profile for packages that emit both an rlib and a shared
library. Cargo can choose the correct mode per target. The pinned rustc
rejects forcing graph LTO on these mixed outputs in a single invocation.
With `(rustle-mixed-rlib-v1)`, optimized builds that produce an rlib
alongside another library include eligible CLIF summaries in the rlib
even when Cargo omits the producer flag. A later test executable can
inline those functions when it links the rlib. The companion shared
library retains its exports and excludes the summary section.

Backends with `(rustle-obj-lto-v1)` support explicit graph LTO with
`--emit=obj`, including Cargo's simultaneous link and object requests.
For example, to export a relocatable ELF object from a binary target, run

```sh
cargo rustle rustc --release -- -Clto=thin -Ccodegen-units=1 --emit=obj=app.o
```

For a named object, ThinLTO processes the units in one worker and merges
their output with `ld.bfd -r`. Cross builds use the target GNU linker,
such as `aarch64-linux-gnu-ld.bfd` or `riscv64-linux-gnu-ld.bfd` on x86-64.
A simultaneous link includes the Rust
dependencies selected by rustc for LTO. With `--emit=obj` alone, rustc can
leave external symbols for a later linker. Rlib-only invocations still
defer graph LTO. Cargo can emit a native object alongside its rlib using the
automatic `-Clinker-plugin-lto` producer flag. External plugin paths remain
unsupported.

With `(rustle-asm-lto-v1)`, replace `--emit=obj=app.o` above with
`--emit=asm=app.s` to get one GNU assembler listing of the merged object.
The listing uses byte and relocation directives with a commented
disassembly. Reassemble with `as --64 -o app.o app.s` on x86-64 or
`as -o app.o app.s` on AArch64. Including a
link can make this file large because it includes standard library code.
With `(rustle-z-output-v1)`, both requests support `-Zdylib-lto`. A
relocatable object can be linked with C callers through exported C ABI
symbols. Include `link` in the request to produce a Rust dylib with the
compiler metadata required by downstream Rust crates.

With `(rustle-split-output-v1)`, both outputs support packed and unpacked
split DWARF. A simultaneous link uses the original optimized units to
retain each skeleton's matching debug data. Keep the resulting DWP or
unpacked units alongside the program. With no link, no DWP is built.
Preserve the referenced `.dwo` files or, for `-Zsplit-dwarf-kind=single`,
the numbered objects when moving the output.

Both modes require native ELF inputs. Ordinary ThinLTO links use separate objects.
Fat mode normally merges optimized objects with `ld.bfd -r`. With packed or
unpacked split DWARF, it preserves each optimized object and its debug
file for the final link. For packed single-file DWARF, GNU `objcopy`
removes duplicate DWO sections from temporary copies of upstream objects.
The packager reads the original debug units from their rlibs. If the
build also produces a static library, its archive retains these debug
units as separate members.
Final links support executables and, with `(rustle-lto-ffi-v1)`, C-facing
`staticlib` and `cdylib` outputs. Explicit plugin paths and LLVM bitcode
inputs are unsupported.

On the pinned x86-64 GNU/Linux toolchain, backends advertising
`(rustle-dylib-lto-v1)` also support Rust `dylib` links with the explicit
nightly flag `-Zdylib-lto`. Cargo may omit the profile LTO setting for
the dylib itself. To request ThinLTO for both a Rust dylib and its
executable consumer, use a workspace with a `dylib` dependency and run

```sh
RUSTFLAGS="-Cprefer-dynamic -Zdylib-lto -Clto=thin" cargo rustle run --release
```

For a dylib-only library with integration tests, use
`RUSTFLAGS="-Cprefer-dynamic -Zdylib-lto" cargo rustle nextest run --release`
with the release LTO profile. This lets the test executable and dylib
share the same Rust standard library.

The dylib can import eligible leaves from statically linked rlibs.
Its consumer retains dynamic symbol references, including references to
dependencies already linked into the dylib. No inlining crosses the
shared-library boundary.

For a procedural macro crate, a backend advertising `(rustle-proc-lto-v1)`
can optimize the macro library itself. Use
`cargo rustle rustc --release --lib -- -Zdylib-lto -Clto=thin` in the
macro package. Cargo normally builds procedural macros for the host
and can omit target rustflags from those builds. The optimization
applies to the macro library. The consuming compiler still loads the
shared object and runs the macro during expansion.

Cargo projects can keep `-Cembed-bitcode=no` in their rustflags.
On a validated native LTO link, the wrappers omit this redundant option
because rustc checks it against `-Clto` before loading the backend.
Rustle continues to use native ELF objects. Explicit bitcode generation
and `-Cembed-bitcode=yes` remain unsupported.

With `(rustle-lto-inc-v1)`, both modes retain rustc query caching for incremental builds.
The final crate regenerates every codegen unit on recompilation. CLIF
summaries do not contain enough information to rebuild an arbitrary
caller when an imported function changes. Fat LTO holds the current
compilation’s live CLIF units in memory until linking. Cargo can still reuse fresh
dependencies and skip an unchanged build.

## Watch and nextest

With the portable host activated, use these commands in a trusted project.

```bash
cargo rustle watch --run --offline
RUSTLE_RESIDENT=1 cargo rustle watch --run --offline
cargo rustle nextest list --locked --lib --message-format json
cargo rustle nextest run --locked --lib
```

Watch reruns Cargo on workspace edits. For path dependencies outside the
workspace it monitors `src/`, `build.rs` and `Cargo.toml`. This includes local
paths in workspace `[patch]` and `[replace]` tables, plus `patch` and `paths`
overrides in Cargo configuration or `--config`. An unused override can also
wake Cargo, which decides whether any crate needs a rebuild. From each external
manifest it follows explicit paths in dependencies and build-dependencies,
including target-specific tables. This can include inactive optional or
target-specific packages. It skips external dev-dependencies. When a
dependency inherits paths from an external workspace, watch asks Cargo to
resolve them through `metadata --no-deps` and tracks the workspace manifest.
Each watch plan reuses the query for other members of the same workspace.

Watch also tracks package-relative files named by `lib.path`, `package.build`
and the `path` field of each `[[bin]]` entry. This covers binary artifact
dependencies used with `-Zbindeps`. Rustle skips paths containing `..`
and does not scan the entire parent directory. Editing a tracked manifest refreshes the watch list.
If Cargo cannot parse the edited manifest, watch
reports the error and waits for another edit.

The second command also keeps a
compiler process loaded and forks a child for each eligible primary-package
invocation. This needs the native CLI and the matching `rustle-rustc`
executable included by the portable builder. Dependencies and build scripts
use regular compiler processes. By default each rebuild links through Cargo.

Install `cargo-nextest` on PATH for the last two commands. Use `--cargo-profile`
for a Cargo build profile and `--profile` for a nextest runner profile.
Both `nextest list` and `nextest run` build the test binaries under Rustle.
Put Cargo flags before `nextest`, as in
`cargo rustle --offline -q nextest -P default list --lib`. Rustle translates
outer verbosity to `--cargo-quiet` and `--cargo-verbose`, leaving nextest's
own `-v` unchanged. Nextest global options can precede its subcommand, as in
`cargo rustle nextest --manifest-path member/Cargo.toml -P default r`.
The nextest alias `r` runs the selected tests. Use `cargo rustle nextest --version`
or `cargo rustle nextest list --help` even outside a workspace.
Rustle rejects imported binary metadata and archived builds because it
cannot verify their code generator.

Nextest uses a single target runner for each invocation. In a workspace
with `per-package-target`, use `-p` or `--workspace --exclude` to select
packages for one architecture at a time. For instance,
`cargo rustle nextest run -p guest` uses the guest package's default target
and its configured runner.

On an x86-64 GNU/Linux host, nextest uses Cargo's target runner to list and
run AArch64 or RV64 tests. Install the corresponding cross tools and target
standard library described in [host.md](host.md). For example, on Debian
with QEMU and the AArch64 cross libraries installed, run

```bash
export CARGO_TARGET_AARCH64_UNKNOWN_LINUX_GNU_RUNNER="qemu-aarch64 -L /usr/aarch64-linux-gnu"
cargo rustle nextest run --target aarch64-unknown-linux-gnu --lib
```

Use `cargo rustle watch --run --target aarch64-unknown-linux-gnu` with the same
runner to rebuild and restart a program after a source edit. Replace
`--run` with `--run-tests` to rerun the tests. AArch64 and RV64 cross
watch commands use oneshot Cranelift without the resident compiler.
For a long-running program, use the QEMU user-mode runner directly.
The watcher checks the QEMU guest executable against the build directory.
It leaves the process running if it encounters an unknown emulator option.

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

Use `python3 tools/bench-resident-edits.py --package shlex --timings -n 10`
to profile repeated edits. The resident row reports each phase's median
milliseconds and sample count. Multiple calls to a phase during one edit
count as a single sample with their durations added together. Edits without
that phase are excluded from its median. Both modes exclude warmup runs.
Run again without `--timings` for a wall-time comparison without tracing.

### Run tests on save

With the portable environment active, start the watcher from the project
root. The Rustle option `--run-tests` selects Cargo's test command and
leaves `--test NAME` available for selecting integration targets.

```sh
RUSTLE_RESIDENT=1 RUSTLE_MODE=daemon cargo rustle watch --run-tests --lib
cargo rustle watch --run-tests --test integration -- --nocapture
```

The watcher waits for the current test command to finish. An edit during
that command queues another run. A failed test or compilation keeps the
watcher alive. Each run prints Cargo's exit status. Use either `--run`
or `--run-tests`. Arguments after `--` are forwarded to the test harness.
Tests that write files under watched directories can trigger another run.
Watch also checks `-Cprofile-use` and `-Cprofile-sample-use` inputs outside
the workspace or under `target/`. For flags from Cargo configuration,
the compiler wrapper records the selected paths and file timestamps in
`.rustle-profiles` inside the local Rustle target directory so warm builds
can pick them up too. The watcher tracks each package and target triple
separately, so a combined host and ARM64 build can use different profiles.
Like Cargo dep-info they can contain absolute paths, so exclude build output
when archiving project sources. Cargo resolves relative profile paths
from each package directory. Give replacements a newer modification time
so Cargo notices the update when the watcher wakes it.

On Linux the native watcher keeps directory watches across file edits.
With `--run` or `--run-tests`, a single `IN_CLOSE_WRITE` event starts the
next run without a delay. For queued bursts and rename saves it waits
2 ms to group events. Build-only watch waits 15 ms. Directory changes
and queue overflow trigger a fresh scan.

[The resident benchmark](../tools/bench-resident-edits.py) measures the
time from a file write through Cargo exit notification.
It compares an already running watcher with separate stock Cargo invocations.
Both paths warm up once and alternate order across edits. This is a
workflow comparison. Use [the hosted benchmark](../tools/bench-hosted-edits.py)
to include CLI startup on both sides.

```sh
python3 tools/bench-resident-edits.py --fetch -n 10
```

### Portable edit benchmark

[Ten paired edits on Ubuntu](../benchmarks/portable-edits.json) used
`CARGO_PROFILE_DEV_OPT_LEVEL=2` for both the host and portable builds.
The benchmarked projects used the same incremental development profile
with debug information disabled. Each sample includes Cargo startup,
file modification, execution and process exit.

| Workload | Stock LLVM median | Rustle one-shot | Rustle daemon |
| --- | ---: | ---: | ---: |
| 32 functions | 66.16 ms | 151.70 ms | 80.18 ms |
| shlex 2.0.1 test | 110.84 ms | 268.98 ms | 132.68 ms |

Every warm daemon build patched one function. The daemon was still
about 21% and 20% slower than stock Cargo respectively. These numbers
exclude the separate resident watch workflow described above.

## Native profile-guided block layout

For static Linux musl executables, run `tools/test-arm-instrumentation.py`
or `tools/test-riscv64-profile.py` with the compiler path, backend path
and `--musl`. These probes verify branch coverage, native function traces
and block placement using both instrumented and sampled profiles.

Run a representative workload with the portable host and use the resulting
profile with the same source, compiler and optimization settings.

```sh
python3 tools/pgo.py generate train.pgo -- cargo +rustle run --release
python3 tools/pgo.py use train.pgo -- cargo +rustle build --release
```

To train on doctests, use `cargo +rustle test --doc --offline` as the command
in both steps. The runner sends the instrumentation flags to Cargo and
rustdoc so that both the library and the doctest executable participate.

For direct rustc builds, link the collector compiled from
`tools/native-coverage.c` with `-DRUSTLE_PGO -fPIC` and pass
`-Zno-profiler-runtime -Cprofile-generate=DIR` with incremental compilation
off. Pass `-Zpre-link-arg=collector.o` so the system libraries selected
by rustc resolve the collector's `pthread_atfork` and `mkstemp` calls.
A trailing `-lc` can add a dependency on shared libc to a static PIE
with no dynamic loader. The coverage, trace and training runners place
their collector before the system libraries automatically. The dynamic
system ASan, TSan and LSan modes reserve this position for their
runtime. In those modes the runners append the collector and rescan
libc instead.

The training binary embeds `DIR`. Prefer a relative path to avoid
recording a local absolute path. At normal exit the collector resolves
relative paths from the process's current directory, creates missing
directories and writes native `regions.*` files. Set `RUSTLE_PGO_DIR` at
runtime to override the embedded directory. Without an override, conflicting
directories in linked codegen units cause exit status 125. The direct
collector produces raw records. To convert them from the checkout root,
substitute your output directory for `DIR` in the following example.

```sh
python3 - <<'PYTHON'
from pathlib import Path
from tools.pgo import merge
merge(Path("DIR"), Path("train.pgo"))
PYTHON
```

The runner disables incremental compilation. Training adds an atomic
counter per reachable MIR block. GCC builds a small collector that writes
per-process records at normal exit. The runner merges these into a new
`RUSTPGO1` file. The second build uses the profile digest to invalidate
Cargo's cache and emits no training counters. When the busiest block
has at least 100 hits, Cranelift marks non-entry blocks with fewer than
1% of that count as cold. Unmatched functions retain their usual
layout. Function and control-flow hashes are hints, so retrain after
source changes. This only affects code layout. LLVM profdata and value profiling
remain unsupported.

For a flat text sample profile, use the staged backend with
`CARGO_INCREMENTAL=0 RUSTFLAGS="-Cprofile-sample-use=flat.prof" cargo rustle build --release`.
Use an absolute profile path for workspaces. A record begins with the
exact linker symbol, total samples and entry samples. Each indented row
gives a line offset relative to the line containing the function name,
followed by its sample count.

```text
choose:2001:10
 2: 2000
 4.0: 1
```

Here `choose` is an unmangled symbol. Rust symbols may change between builds.
Only explicit line counts drive layout. Rustle accepts a file containing
only function headers and warns that it cannot guide block layout. An
explicit zero count is a line record. For each non-entry, non-cleanup
block, Rustle takes the highest matching count among its statements and
terminator. Source locations from MIR-inlined callees do not vote, even
when they share the caller's file. With a peak of at least 100 in that
function, blocks below 1% of the peak are cold. Missing lines have no vote. Nonzero discriminators,
call contexts, indirect targets and binary profiles are rejected. Sample
use cannot be combined with counter training, counter profiles or
incremental compilation. Quick is disabled during sample use.

Set `RUSTLE_PGO_REPORT=1` during profile use to check whether the training
data matches the code being compiled. Each rebuilt codegen unit with local
functions prints a line such as `rustle-pgo: local=12 matched=10 cold_blocks=3`.
`local` counts local function instances considered for profiling, `matched`
counts those with a training key, and `cold_blocks` counts applied layout
hints for those functions. A flat profile can match without marking any
blocks cold. Zero matches can indicate new code or stale data. The build
still succeeds. Cached Cargo artifacts produce no new report.
