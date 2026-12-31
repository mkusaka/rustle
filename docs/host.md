# Using a Rust compiler without a runtime LLVM dependency

The Linux x86-64 GNU host build supplies its own rustc, compiler driver,
rustdoc and Cranelift. They share one compiler build. The compiler defaults
to Cranelift and rejects `-Zcodegen-backend=llvm`. The Rustle plugin must be
built against this same driver, even when the upstream commit is identical.
The standard rustup nightly's compiler driver loads libLLVM even if a
different backend handles code generation.

## Build and activate

Start in the repository root, in Bash, with rustup on PATH. Install GCC,
G++, pkg-config, development headers for OpenSSL, libcurl and zlib, GNU patch,
GNU binutils (including as, objcopy and ld.bfd), Python 3.12+, curl, GNU tar and xz. Allow
several GiB of free disk space for the temporary compiler build and Cargo
caches. The first command installs the bootstrap compiler.

```bash
rustup toolchain install nightly-2026-11-13 --profile minimal --component rustc-dev,rust-src,rustc-codegen-cranelift-preview
tools/bootstrap.sh
tools/bootstrap-host.sh
tools/build-portable.sh
source tools/activate-portable.sh
rustc -vV
rustdoc -vV
cargo rustle test --manifest-path examples/hosted/Cargo.toml
```

Skip `tools/bootstrap.sh` if the matching Rattle adapter is already installed
in `target/tools`. Activation changes the current shell. Use plain `cargo` in
that shell. A rustup `+toolchain` selector would bypass the intended toolchain.
Use a fresh shell to return to rustup.

Portable activation, including the registered Rustle and Ohm routes, defaults
`CC`, `CXX`, `AR`, `RANLIB` and `NM` to `gcc`, `g++`, `gcc-ar`, `gcc-ranlib` and
`gcc-nm`. Keep GNU binutils on PATH for the GCC wrappers. Explicit environment
settings and target-specific cc-rs overrides still apply. Build scripts that
choose their own compilers can load LLVM independently of Rustle.

For a single invocation with the default output directories, place this
checkout's `bin` on PATH and use the matching host Cargo directly. The
launcher checks the Cargo executable against this checkout's host. It
activates the portable pair for that command only, without rustup or a
registered toolchain.

```bash
PATH="$PWD/bin:$PATH" target/host/bin/cargo rustle test --manifest-path examples/features/Cargo.toml
```

If another `cargo-rustle` is installed, list `$CARGO_HOME/bin` (normally
`$HOME/.cargo/bin`) later in PATH so Cargo respects the search order. For custom output
directories use shell activation.

The default output directories are `target/host` and `target/portable`.
The builders require fresh destinations. For custom directories, pass the
host directory to `bootstrap-host.sh` and both directories in the same order
to `build-portable.sh` and `activate-portable.sh`. Set `JOBS` to adjust
parallelism. For a local source archive, set `RUSTLE_HOST_ARCHIVE` to the
matching `rustc-nightly-src.tar.xz`. The bootstrap checks its SHA-256 and
commit even when it is supplied locally.

## Move a trusted installation to another machine

After a full host and portable build, create a private installation in a new
directory. The source machine needs the matching adapter in `target/tools`.

```bash
tools/install-portable.sh target/installation
```

For a reseeded pair, append its host and portable directories in that order.
The installer copies only the selected runtime files and both toolchain
trees. It checks native artifacts and runs an offline program, unit test and
doctest under the loader audit before publishing the directory. The faster
nightly bootstrap with stock host libraries fails this check.

Transfer the complete directory privately to a compatible x86-64 GNU/Linux
system. Keep executable permissions. From the transferred directory, run

```bash
tools/check-install.sh
source tools/activate-portable.sh
```

Use `cargo rustle run` and `cargo rustle test` in the project directory.
The receiving machine needs compatible system libraries, Python, GCC and
GNU binutils. It needs neither rustup nor a nightly compiler. Optional
rustup registration and Ohm require those tools separately. Run
`tools/link-toolchain.sh` at the final location if using rustup.

Keep the copy private. Compiler artifacts and source trees may contain build
paths. The installer does not prepare a public release or verify provenance.
Only run it with a trusted host, product and adapter.

## Start with Cranelift code generation

On the first build, `tools/bootstrap-host.sh` uses the nightly driver and
its Cranelift preview to build a matching Cranelift plugin in a temporary
directory. The plugin builds the host standard library and compiler.
The new compiler then builds rustdoc and Cargo. The target libraries
are built separately by `tools/build-portable.sh`.

To reuse a previously verified plugin for multiple builds, prepare it
once with `tools/build-cranelift.sh`. Then use a fresh host directory.

```bash
RUSTLE_STAGE0_CLIF=target/tools/librustc_codegen_cranelift.so tools/bootstrap-host.sh target/another-host
```

The shipped preview normally starts a second rustc to assemble code with
LLVM. A temporary compiler driver recognizes that specific request and
passes the assembly to GNU as. The new plugin uses GNU as directly.
The host builder checks the plugin's compiler stamp and assembler support.
The initial nightly driver still loads libLLVM and uses prebuilt
dependencies. With an existing host, the following section explains how to
skip the nightly driver entirely.

Main and `ci/first-clif-*` exercise the default first build. For faster
comparisons on other branches, `RUSTLE_STAGE0_CODEGEN=nightly` explicitly
selects the nightly code generator and copies its host standard library.
That development configuration retains LLVM-generated objects and embedded
bitcode. It is unsuitable for a clean host distribution.

## Rebuild from a staged host

An existing Rustle host from the pinned revision can compile another host
without running rustup or loading the nightly LLVM driver. Use a fresh
destination. The seed and its standard library stay in place.

```bash
tools/test-host-seed.sh target/host
RUSTLE_HOST_SEED=target/host tools/bootstrap-host.sh target/host-next
tools/build-portable.sh target/host-next target/portable-next
```

The seed path uses the same checksum-verified source archive for the
compiler and rustdoc. Set `RUSTLE_HOST_ARCHIVE` to a local copy to avoid
downloading it. Cargo still needs the packages in both lockfiles. The
seed's Cargo and Cranelift build the new driver and backend with GNU
binutils. During compilation a wrapper keeps the seed driver first on
the dynamic loader's search path. Both drivers have the filename
`librustc_driver.so`, and Cargo adds the new driver's directory to the
search path before launching rustc. The new compiler builds rustdoc
against its own private metadata.
The builder checks the seed's host triple, compiler commit and runtime
dependencies. By default it rebuilds both the host standard library and
Cargo. The portable builder compiles target libraries separately.

This builds static and dynamic std with the seed's Cranelift backend,
runs static and dynamic smoke tests, and selects the resulting sysroot
for the whole compiler workspace, including build scripts and procedural
macros. The new compiler then builds rustdoc. The loader check requires
rustc, its backend and rustdoc to resolve the new libstd in the installed
host. Set `RUSTLE_REBUILD_HOST_STD=0` or `RUSTLE_REBUILD_CARGO=0`
only for development builds that can reuse those artifacts from the seed.

The new compiler builds Cargo from
the pinned Rust source archive using Cargo's own lockfile. The build needs
a C and C++ toolchain, pkg-config and development headers for OpenSSL,
libcurl and zlib. The builder checks the revision and version before
replacing the staged executable. The input seed remains unchanged.

```bash
RUSTLE_HOST_SEED=target/host RUSTLE_REBUILD_HOST_STD=1 RUSTLE_REBUILD_CARGO=1 \
    tools/bootstrap-host.sh target/host-next
target/host-next/bin/cargo --version
```

The output includes `(Rustle Cranelift)`. The `ci/cargo` branch exercises
the Cargo option with the first host. The first compiler still requires
a bootstrap toolchain.

The rebuild also patches the pinned Cargo revision to load each package's
configured linker and runner for targets introduced by `per-package-target`.
The bootstrap checks this by forcing one package to the host triple while
requesting a different target and verifying both tools ran.

In [the first Cargo rebuild](https://github.com/mkusaka/rustle/actions/runs/52394999599/job/162068827965),
the staged compiler built Cargo in 12 min 58 s. The resulting Cargo built
Rustle and the target libraries. All 115 package and fixture tests matched
the LLVM control. [The results](../benchmarks/host-cargo.json) cover a
first-stage host that still used the nightly host standard library.

The smoke test rejects a mismatched compiler and an invalid archive,
checks the copied library layout, builds a proc macro and a small
`rustc_private` driver, and runs a doctest through that driver. It does
not build a complete second compiler.

### Rebuild from an existing host without a nightly

Use a trusted Rustle host matching the pinned compiler revision. The seed
must include Cargo, the Cranelift plugin and library sources. Start with a
fresh output directory outside the seed. Run the adapter bootstrap once
per checkout if the pinned Rattle tools are missing.

```bash
tools/bootstrap.sh
tools/reseed-portable.sh target/seed target/rebuilt
source tools/activate-portable.sh target/rebuilt/host target/rebuilt/portable
cargo rustle test --manifest-path examples/hosted/Cargo.toml
```

To transfer only the seed privately, start with a complete host built
with the default Cranelift settings. On the trusted source machine run

```bash
python3 tools/audit-native.py --host target/host
tar -cJf seed.tar.xz -C target/host .
sha256sum seed.tar.xz
```

Keep the archive private because compiler artifacts may include build
paths. Supply the SHA-256 through a separate trusted channel. A checksum
verifies the bytes but cannot establish who built them. On the receiving
machine, set `RUSTLE_SEED_SHA256` to the trusted 64-digit hex digest and run

```bash
tools/bootstrap.sh
RUSTLE_SEED_SHA256="${RUSTLE_SEED_SHA256:?}" tools/reseed-portable.sh seed.tar.xz target/rebuilt
source tools/activate-portable.sh target/rebuilt/host target/rebuilt/portable
```

The runner checks a private snapshot before extracting it, audits the native
host artifacts before running the seed and removes the copy when finished.
Allow additional temporary space for both the archive and extracted host.
Use Python 3.12+ for filtered tar extraction. The directory form requires
`RUSTLE_SEED_SHA256` to be unset. Both forms check the host artifacts
before executing a seed tool, including when loader tracing is disabled. `RUSTLE_HOST_ARCHIVE` still selects the
compiler source archive independently.

The build regenerates the host standard library, compiler, rustdoc, Cargo,
Rustle plugin and CLI, and target standard library. It publishes both
directories together. It blocks default rustup and compiler commands and
uses the selected host for build scripts. Native dependencies use GCC and
GNU binutils. The adapter builds with the pinned Rattle and AnTT tools.
The Rust source archive and Cargo dependencies are still required.

`tools/bootstrap.sh` runs the adapter and reference builds separately
from the Rust compiler rebuild. Both use a private home, a restricted
search path and glibc loader traces. The checks reject compiler fallbacks
and observed LLVM loads, including late loads missed by `ldd`. The build
scripts can use `JOBS` and `RUSTLE_FULL_RESERVE`. This check runs even when
`RUSTLE_AUDIT_RESEED=0` and does not establish the origin of static code.

By default the loader audit records glibc library loads and program starts
in a private temporary directory. It checks for Cargo, rustc, rustdoc,
the driver and Cranelift and rejects observed LLVM, Clang and LLD use.
Allow extra temporary space for the traces. Set `RUSTLE_AUDIT_RESEED=0` to skip this check. This cannot establish the
provenance of statically linked code, or observe programs that clear
the loader environment. It does not cover creation of the seed.

CI branches starting with `ci/portable-seed-` exercise this audited path.
CI creates its seed with the pinned nightly before the audit begins.

To exercise the full rebuild in GitHub Actions, manually run the
`Test` workflow with `reseed` enabled or push a validation commit to
`ci/reseed`. The `portable` job first builds
`target/seed` with the nightly, then builds `target/host` using that seed
and runs the portable checks against the second host. The initial seed
uses optimization level 2 to reduce the second build's compiler overhead.
The `ci/reseed-std` branch sets both `RUSTLE_REBUILD_HOST_STD=1` and
`RUSTLE_REBUILD_CARGO=1` for the second host. Both `ci/reseed-std` and
`ci/cargo` also run the offline std unit tests.
On Linux with loopback networking and local name resolution,
`python3 tools/test-std-unit.py --network` compares the full 476-entry
pinned harness including socket tests and libtest's single-run checks of
benchmarks. Rustle traces the test binary separately from compilation.
Use `ci/std-unit-*` for this check on a branch. Portable reseed branches
exercise both the default offline selection and the full harness.

[The initial reseed run](https://github.com/mkusaka/rustle/actions/runs/52533304999)
passed the native artifact and dynamic loader checks for the rebuilt host
and product. The initial seed used a nightly driver linked to LLVM.
The rebuilt toolchain matched the nightly control on the following pinned
library tests.

| Suite | Passed | Ignored |
| --- | ---: | ---: |
| coretests | 3043 | 2 |
| alloctests | 1502 | 0 |
| stdtests | 483 | 1 |
| stdunit (offline selection) | 386 | 1 |

[A separate full harness run](https://github.com/mkusaka/rustle/actions/runs/52560511745)
passed 475 entries with one ignored and observed no LLVM loads during the
staged build or test run. It includes the offline selection. These counts
cover the test workspaces constructed by the scripts, including their
specified feature gates and vendored dependencies.

### Slice and string debug types

With full debug information the staged compiler describes slice pointers
and string references in function results and static variables as a
two-field structure. The data pointer uses the original mutability and
element type. The length counts elements, including zero-sized ones.
`tools/test-slice-debug.py` checks DWARF structure size, member names and
offsets with GNU readelf at optimization levels 0 and 3. This change
does not add local variable locations or trait object metadata.

The default developer build optimizes `rustc_monomorphize` alongside
Cranelift. Even a one-function edit goes through rustc's collection and
partition query before Quick selection. Use the resident benchmark's
`--timings` flag to inspect the `stock_partition` interval, which includes
queries requested by the partitioner. For a differential link,
`link_setup` measures the linker's argument preparation, identity checks
and connection setup. `link_exchange` measures the request and response,
including daemon validation and publication. Both are nested within
`backend_link`. Byte counts are medians over differential links only.

A push to `ci/optimized` builds a single host and the portable toolchain
with `CARGO_PROFILE_DEV_OPT_LEVEL=2` for timing comparisons. The benchmark
steps use the same application profile on both compilers. The final
`--no-sync` comparison skips file fsync in the Rustle daemon and still
uses atomic replacement. The normal measurement keeps fsync enabled.

## Build the Cranelift plugin on an AArch64 host

On native AArch64 GNU/Linux, install GCC and GNU binutils, then run
the following from the repository root.

```bash
rustup toolchain install nightly-2026-11-13 --profile minimal --component rustc-dev,rust-src,rustc-codegen-cranelift-preview
tools/build-cranelift.sh
tools/test-native-arm64-cli.sh target/tools/librustc_codegen_cranelift.so
```

The build selects the running host and checks the compiler triple.
The AArch64 verifier exercises object generation, stack use, TLS,
unwinding and GNU assembly. It also runs as a cross test under QEMU.
The nightly driver still loads LLVM. The CLI test builds the Rustle backend and both launchers run check, run and test in Cranelift-only mode.
The native ARM64 bootstrap is experimental. The Rattle adapter requires
x86-64. To exercise the Cranelift-only compiler and installation on ARM64,
install the host build dependencies above and continue with a fresh output
directory.

```bash
RUSTLE_STAGE0_CLIF="$PWD/target/tools/librustc_codegen_cranelift.so" RUSTLE_BUILD_CLIPPY=1 tools/bootstrap-host.sh
tools/test-host-seed.sh target/host
tools/build-portable.sh
tools/install-portable.sh "$HOME/rustle-arm64"
```

The installer audits the copied compiler and product and runs programs
and tests from the relocated tree. Only transfer it to a compatible ARM64
GNU/Linux system.

Run the local Cargo examples from the checkout after building the host and
portable product. The feature suite uses ARM64 assembly and NEON, exercises
a build script and a procedural macro, and checks cleanup on unwind.

```bash
python3 tools/verify-cranelift.py --portable target/portable --package hosted --package features
python3 tools/check-portable-edits.py
python3 tools/test-portable-watch.py
```

On ARM64 the watch checks exercise repeated builds, failed edits,
libtest recovery and changes to sample profiles in Cranelift-only mode.
The resident Quick linker requires x86-64.

Run the optional SIMD suites with network access for dependency downloads.
The audited build and the LLVM control use separate Cargo output directories.
The control needs the pinned rustup compiler.

```bash
python3 tools/verify-cranelift.py --portable target/portable --compare --fetch \
    --package simdutf8 --package pulp --package memchr
```

The ARM64 checks select the NEON implementation in simdutf8 and the
AArch64 tests in pulp and memchr. The safe_arch integration suite requires
x86-64 with AVX2 and SSE4.2.

## Cross-compile from ARM64 Linux

Use the native ARM64 plugin with the pinned nightly and the selected
target standard library. For x86-64 install `gcc-x86-64-linux-gnu`,
`libc6-dev-amd64-cross` and `qemu-user` on Ubuntu. The target linker is
`x86_64-linux-gnu-gcc` with GNU ld.bfd. Build scripts and proc macros
still run on ARM64 with native GCC.

```bash
rustup target add --toolchain nightly-2026-11-13 x86_64-unknown-linux-gnu
export RUSTLE_CLIF_BACKEND="$PWD/target/tools/librustc_codegen_cranelift.so"
export CARGO_TARGET_X86_64_UNKNOWN_LINUX_GNU_RUNNER="qemu-x86_64 -L /usr/x86_64-linux-gnu"
tools/test-cross-cli.sh "$RUSTLE_CLIF_BACKEND" x86_64
```

Use a recent static QEMU for x86-64. QEMU 8 on ARM64 can crash when
reading `/proc/self/maps` ([upstream issue](https://gitlab.com/qemu-project/qemu/-/issues/2168)).
On GitHub Actions the probe substitutes a checksum-pinned Debian ARM64
QEMU 10 binary for the QEMU 8 default. An explicit Cargo runner takes
precedence and suppresses the download.

For RV64 use the [RV64 toolchain](#cross-compile-to-rv64-linux) and pass
`riscv64` to the same probe. The probe exercises both launchers, target
selection, host overrides, executable output, libtest and doctests.
It uses a nightly host and does not certify an LLVM-free bootstrap.

## Cross-compile to AArch64 Linux

On a Linux x86-64 GNU host, use an explicit `--target aarch64-unknown-linux-gnu`
with `check`, `build`, `rustc`, `run`, `test`, `bench`, `fix`, `clippy`, `package`, `nextest list`, `nextest run`, non-resident `watch`, `doc` or `rustdoc`. The launcher uses Cranelift
in oneshot mode for this target. Host build scripts and procedural macros
stay on x86-64. Target executables link with `aarch64-linux-gnu-gcc` and
GNU ld.bfd. Configure a Cargo runner to execute binaries, tests and doctests.

The smoke tests for both architectures also need `cargo-nextest` on PATH. CI uses 0.9.154.
To exercise both launchers with rustup's pinned nightly, install the Debian
packages `gcc-aarch64-linux-gnu`, `libc6-dev-arm64-cross`, `binutils-aarch64-linux-gnu`
and `qemu-user`. From the checkout, before activating another Rustle toolchain,
run the following commands.

```bash
rustup component add --toolchain nightly-2026-11-13 rust-src clippy
rustup target add --toolchain nightly-2026-11-13 aarch64-unknown-linux-gnu
tools/build-cranelift.sh
tools/test-arm64-cli.sh target/tools/librustc_codegen_cranelift.so
export RUSTLE_CLIF_BACKEND="$PWD/target/tools/librustc_codegen_cranelift.so"
export CARGO_TARGET_AARCH64_UNKNOWN_LINUX_GNU_RUNNER="qemu-aarch64 -L /usr/aarch64-linux-gnu"
printf 'Hello' | PATH="$PWD/bin:$PATH" cargo +nightly-2026-11-13 rustle run --target aarch64-unknown-linux-gnu --manifest-path examples/hosted/Cargo.toml -- 32
```

The CLI smoke test exercises both launchers with the nightly compiler and
its prebuilt target standard library. It also runs the native launcher with
`-Zbuild-std` and the vendored sources in `rust-src`. This second pass builds
`core`, `alloc`, `std` and `test` for the target, runs unit tests, a doctest
and an executable under QEMU, and generates the library documentation.
The same checks run for RV64 below. These checks cover target code generation.
The host compiler's dependencies require a separate audit.

To test the target runtime separately, run
`tools/test-arm64-std.sh target/tools/librustc_codegen_cranelift.so`.
The script uses the pinned nightly host and rebuilds the target's
`std` and abort runtime from vendored source with Rustle's patched
Cranelift backend. It runs a threaded application with QEMU. This
does not audit the host compiler's own dynamic dependencies.

## Cross-compile to RV64 Linux

On the same x86-64 GNU/Linux host, select `--target riscv64gc-unknown-linux-gnu`
for LP64D. This uses the same Cranelift-only commands as AArch64. The launcher
selects `riscv64-linux-gnu-gcc` for target code and keeps build scripts and
procedural macros on the host. Install `gcc-riscv64-linux-gnu`,
`libc6-dev-riscv64-cross`, `binutils-riscv64-linux-gnu` and `qemu-user` on Debian.

After building the plugin with `tools/build-cranelift.sh`, run the following
from the checkout with the pinned nightly and its prebuilt target library.

```bash
rustup component add --toolchain nightly-2026-11-13 rust-src clippy
rustup target add --toolchain nightly-2026-11-13 riscv64gc-unknown-linux-gnu
export RUSTLE_CLIF_BACKEND="$PWD/target/tools/librustc_codegen_cranelift.so"
export CARGO_TARGET_RISCV64GC_UNKNOWN_LINUX_GNU_RUNNER="qemu-riscv64 -L /usr/riscv64-linux-gnu"
tools/test-cross-cli.sh "$RUSTLE_CLIF_BACKEND" riscv64
tools/test-cross-std.sh "$RUSTLE_CLIF_BACKEND" riscv64
printf 'Hello' | PATH="$PWD/bin:$PATH" cargo +nightly-2026-11-13 rustle run --target riscv64gc-unknown-linux-gnu --manifest-path examples/hosted/Cargo.toml -- 32
```

The last step of `test-cross-cli.sh` runs unit tests, a doctest, a binary
and documentation generation with `-Zbuild-std`. It checks for the expected
target libraries and programs, then inspects files throughout the target
debug directory, including intermediate objects and build script outputs.
This covers ELF headers, archive members, bitcode signatures and known LLVM
symbols and dependencies. This artifact check does not cover the host tools
that produced the files.

The CLI, installation, nextest, build-std and library probes inspect
the target code generation records. Every record must identify Cranelift,
report zero LLVM items and zero Rattle functions, and set the LLVM flag
to false. An empty crate may report zero items, but a probe with no
positive code generation fails. Replay a captured trace with
`python3 tools/audit-cross-trace.py trace`.

## Compare published crate tests

For s390x install the matching `s390x-unknown-linux-gnu` standard library,
`s390x-linux-gnu-gcc`, GNU binutils and `qemu-s390x`. Set
`CARGO_TARGET_S390X_UNKNOWN_LINUX_GNU_RUNNER` to override the default
`qemu-s390x -L /usr/s390x-linux-gnu`.

With the same cross tools, put the published archives in Cargo's cache
using `cargo info` for each pinned version. Run

```bash
for crate in cfg-if@1.0.5 heck@0.5.0 utf8parse@0.2.2 version_check@0.9.5; do
  cargo info "$crate"
done
for arch in x86_64 aarch64 riscv64 s390x; do
  python3 tools/test-cross-crates.py "$RUSTLE_CLIF_BACKEND" "$arch"
done
```

The published-crate probe uses the host architecture to select native
execution and GCC. For a different architecture it defaults to QEMU.
An explicit Cargo runner such as `CARGO_TARGET_AARCH64_UNKNOWN_LINUX_GNU_RUNNER`
takes precedence. For the default runner, select a guest library directory
with `QEMU_AARCH64_LD_PREFIX` or `QEMU_RISCV64_LD_PREFIX`. Otherwise the
probe uses `QEMU_LD_PREFIX` or the target's GNU directory under `/usr`.

The offline probe verifies each archive checksum, unpacks separate
copies for LLVM and Rustle and compares individual test names and
outcomes, including doctests. It expects four passing cases for cfg-if
and 127 for heck, one for utf8parse and 36 for version_check. Each
project retains its published files. Where no lockfile ships with the
crate, Cargo generates one in the temporary copy.
Use `--package cfg-if-1.0.5` for a shorter run. The Rustle invocation
requires Cranelift-only traces and uses prebuilt standard libraries.

### Additional AArch64, RISC-V and s390x Linux coverage

Cache `ppv-lite86@0.2.21` and `libc@0.2.192` with `cargo info`. In an
unpacked copy of each archive, run
`cargo +nightly-2026-11-13 fetch --target aarch64-unknown-linux-gnu` to
cache dependencies. Repeat with `riscv64gc-unknown-linux-gnu` and
`s390x-unknown-linux-gnu`. With the GNU cross linkers and QEMU runners available,
compare both crates offline.

```bash
for arch in aarch64 riscv64 s390x; do
  python3 tools/test-cross-crates.py "$RUSTLE_CLIF_BACKEND" "$arch" \
    --package ppv-lite86-0.2.21 --package libc-0.2.192
done
```

Expect 19 passing and five ignored cases per compiler. The eight x86 SIMD
tests ignored in the x86-64 ppv-lite86 run are absent on these three targets.

### Shell words and Rust symbols on AArch64 and RV64

Compare eight tests for shell word parsing and quoting with 62 tests
for Rust symbol demangling. The runner checks the names and outcomes
against the pinned compiler for each package separately. Populate the
Cargo cache first, including the optional workspace dependency listed
in the published demangler lockfile.

```bash
cargo +nightly-2026-11-13 info shlex@2.0.1
cargo +nightly-2026-11-13 info rustc-demangle@0.1.28
cargo +nightly-2026-11-13 info rustc-std-workspace-core@1.0.1
for arch in aarch64 riscv64; do
  python3 tools/test-cross-crates.py "$RUSTLE_CLIF_BACKEND" "$arch" \
    --package shlex-2.0.1 --package rustc-demangle-0.1.28
done
```

### ISLE and regular expression parsing

The optional suite compares 76 tests and doctests from `cranelift-isle`
and 195 from `regex-syntax`. Both packages ship lockfiles. Populate
the Cargo cache before starting the offline comparison. Use a temporary
copy so that fetching dependencies cannot modify the registry sources.

```bash
(
  set -eu
  work=$(mktemp -d)
  trap 'rm -rf -- "$work"' EXIT
  for package in cranelift-isle@0.137.0 regex-syntax@0.8.8; do
    cargo +nightly-2026-11-13 info "$package"
    name=${package/@/-}
    cp -R "${CARGO_HOME:-$HOME/.cargo}"/registry/src/index.crates.io-*/"$name" "$work/$name"
    cargo +nightly-2026-11-13 fetch --locked --manifest-path "$work/$name/Cargo.toml" \
      --target aarch64-unknown-linux-gnu --target riscv64gc-unknown-linux-gnu \
      --target x86_64-unknown-linux-gnu
  done
)
for arch in aarch64 riscv64 x86_64; do
  python3 tools/test-cross-crates.py "$RUSTLE_CLIF_BACKEND" "$arch" \
    --package cranelift-isle-0.137.0 --package regex-syntax-0.8.8
done
```

### Encoding, text differences and scoped thread-local storage

The optional suite compares 34 cases from `leb128fmt`, 12 from
`dissimilar` and eight from `scoped-tls`. Each of the three targets
runs the same 54 tests and doctests per compiler.

```bash
for package in leb128fmt@0.1.0 dissimilar@1.0.10 scoped-tls@1.0.1; do
  cargo +nightly-2026-11-13 info "$package"
done
for arch in aarch64 riscv64 x86_64; do
  python3 tools/test-cross-crates.py "$RUSTLE_CLIF_BACKEND" "$arch" \
    --package leb128fmt-0.1.0 --package dissimilar-1.0.10 --package scoped-tls-1.0.1
done
```

### String similarity on AArch64, RV64 and x86-64

Compare all 107 tests and doctests in `strsim` 0.11.1, including Unicode
strings, edit distances and floating-point similarity scores. This package
has no external dependencies.

```bash
cargo +nightly-2026-11-13 info strsim@0.11.1
for arch in aarch64 riscv64 x86_64; do
  python3 tools/test-cross-crates.py "$RUSTLE_CLIF_BACKEND" "$arch" --package strsim-0.11.1
done
```

### Numeric conversions on AArch64, RV64 and x86-64

Cache `num-traits@0.2.19` with `cargo info` and fetch dependencies from
the unpacked crate for the selected target. Compare the 67 unit and
integration tests of arithmetic operations, casts and numeric bounds.
This optional comparison uses `--lib --tests` and excludes doctests.

```bash
python3 tools/test-cross-crates.py "$RUSTLE_CLIF_BACKEND" aarch64 --package num-traits-0.2.19
python3 tools/test-cross-crates.py "$RUSTLE_CLIF_BACKEND" riscv64 --package num-traits-0.2.19
python3 tools/test-cross-crates.py "$RUSTLE_CLIF_BACKEND" x86_64 --package num-traits-0.2.19
```

### Additional x86-64 Linux coverage

With the pinned nightly, debug CLI, Rustle backend and Cranelift plugin,
cache these published crates and their dependencies, then run the offline
comparison. The suite includes build scripts, filesystem traversal, CPU
detection, child compiler queries and doctests.

```bash
for crate in version_check@0.9.5 same-file@1.0.6 walkdir@2.5.0 cpufeatures@0.2.17 ppv-lite86@0.2.21 libc@0.2.192; do
  cargo +nightly-2026-11-13 info "$crate"
done
python3 tools/test-cross-crates.py "$RUSTLE_CLIF_BACKEND" x86_64 --host-suite
```

The info commands cache just the root archives. For missing dependencies,
run `cargo +nightly-2026-11-13 fetch --target x86_64-unknown-linux-gnu` in
a temporary unpacked copy of the relevant crate. For packages without a
published lockfile, the runner resolves from the local index and checks
that both runs generated identical lockfiles.

Expect 142 passing and 13 ignored cases per compiler. The runner compares
ignored names as well as passing names. For a longer error-handling suite,
cache `wasmtime-internal-core@50.0.0` and its dependencies, then use
`--package wasmtime-internal-core-50.0.0` instead of `--host-suite` for
104 passing and two ignored cases. This package also runs separately on
AArch64 and RV64. The comparison includes the names of both ignored tests.

```bash
for arch in aarch64 riscv64; do
  python3 tools/test-cross-crates.py "$RUSTLE_CLIF_BACKEND" "$arch" --package wasmtime-internal-core-50.0.0
done
```

Two releases fail on the stock pinned nightly. The reentrant initialization
test in once_cell 1.21.4 looks for a sibling examples directory under
Cargo's previous layout. A doctest in wasmtime-internal-core 48.0.0 asserts
an older integer conversion error message. The suite omits those releases
and runs the included packages without test filters.

## Compare selected rust-src tests under QEMU

After building the Rustle CLI and backend with `tools/test-cross-cli.sh`,
run the relevant command using the same cross tools and pinned nightly.

```bash
python3 tools/test-cross-library.py "$RUSTLE_CLIF_BACKEND" aarch64
python3 tools/test-cross-library.py "$RUSTLE_CLIF_BACKEND" riscv64
python3 tools/test-cross-library.py "$RUSTLE_CLIF_BACKEND" s390x
```

The probe limits module declarations in temporary copies of the upstream
test harnesses. It preserves each selected module and compares individual
test names and outcomes to the LLVM control. The pinned subset covers
290 core tests and 364 allocation tests per target, including atomics,
pointer operations, unwinding, reference counting and vectors. It uses
prebuilt target libraries and checks the Rustle code generation traces.

Use `--suite coretests` or `--suite alloctests` to select a test binary.
The following options keep the upstream module lists unchanged. The runner
checks the total and filtered counts against the pinned source.

* `--extended` selects 3,038 core cases and 1,064 allocation cases per target,
  including upstream tests marked as ignored. It omits the cubic `slice::select_nth_unstable`
  check and 438 sorting cases that include inputs up to 1.1 million elements.
* `--stress` adds those long-running checks. The prebuilt cross libraries
  still require filtering six `split_off` and `split_off_mut` cases whose
  debug comparisons can visit `usize::MAX` unit elements.
* `--build-std` stages private library sources with bytewise equality for
  `()` and rebuilds both runtimes. This includes those six maximal cases.
  The runner verifies the pinned Cargo unit graph selects the staged core
  library before running them.
* `--split-core` runs the extended core suite in five sequential groups to
  limit compiler memory use. It partitions only the scratch module list.
  Each backend runs the same groups and the runner checks for duplicate
  names and missing cases across groups.
* Repeat `--core-group` to run a subset, for example `--core-group 4 --core-group 5`.
  The runner checks the selected case count and reports only those groups.
  Add `--suite coretests --suite alloctests` to also run allocation tests.

Combine `--build-std --stress` to run both upstream test binaries without
additional filters. The 3,045 core and 1,502 allocation entries include
upstream ignores and benchmark smoke tests. QEMU runs can take hours.

On the pinned nightly, AArch64 and RV64 each matched LLVM for 3,043
passing core cases, two upstream ignores and 1,502 passing allocation
cases. These totals combine separate QEMU runs across backend revisions.
Both targets ran the cubic selection test and sorting cases separately.
RV64 used a staged core for the five groups. AArch64 used prebuilt
libraries for those groups and a staged core for the six maximal cases.
The separate AArch64 selection test used baseline CPU features.

The extended AArch64 core tests use `-Ctarget-feature=+fp16` and QEMU's
`max` CPU for **both** compilers. To compare baseline and native-half
fused multiply-add at optimization levels 0 and 3, run
`tools/test-arm64-f16-fma.sh "$RUSTLE_CLIF_BACKEND"`. The script checks
the scalar result and SIMD vectors with three and four lanes, including
both signs and signed zero. The exact magnitude lies just above a
binary16 midpoint. At level 0 the pinned baseline LLVM compiler rounds
through binary32 and returns `0x3000` instead of `0x3001`. The script
reports that known difference and requires the correctly rounded
magnitude for every other configuration.

## Run standard library integration tests on GNU/Linux

The GNU Linux probe uses the pinned nightly compiler, its `rust-src`
component, the cross GCC and the corresponding QEMU user emulator.
Install the target standard library for each architecture.

```bash
root=$(rustc +nightly-2026-11-13 --print sysroot)
export LD_LIBRARY_PATH="$root/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
python3 tools/test-cross-std-integration.py "$root/bin/rustc" "$RUSTLE_CLIF_BACKEND" aarch64
python3 tools/test-cross-std-integration.py "$root/bin/rustc" "$RUSTLE_CLIF_BACKEND" riscv64
```

The runner uses the local kernel when the requested architecture matches
the Linux host. Otherwise it uses QEMU user mode. Use `x86_64` for the
GNU/Linux x86-64 suite. For a separate run without the LLVM control,
add `--rustle-only`. The Cargo wrapper selects the Rustle Cranelift plugin
for host build scripts and compiler probes as well as target compilations.
Combine it with `--build-std` to rebuild the target standard library.
This selects the code generator. A distributed rustc can still load
libLLVM, so this check alone does not certify an LLVM-free host.

The runner copies the upstream `library/std/tests` sources into an offline
Cargo project and compares names and statuses with LLVM. The default
AArch64 selection has 481 passing cases across 23 suites. RV64 has 480
across 22 suites because this nightly has no RV64 test in
`run-time-detect`. Each selection also has one upstream ignore,
`oneshot::recv_timeout_before_send`. Both compilers enable the
`sync_poison_mod` feature on the synchronization test crate.

Repeat `--suite` to narrow the selection, for example
`--suite thread --suite thread_local --suite sync_view`. Add
`--build-std` to rebuild the target libraries separately with each
backend. Add `--stress` to include `rwlock::test_rwlock_max_readers`.
It acquires 1,073,741,822 read guards on Linux and can take hours under
QEMU. The runner checks the pinned case count and filters no other test
in the selected suites. Use `--include-ignored` to require the upstream
`oneshot::recv_timeout_before_send` case to pass. Upstream ignores it by
default because a busy machine can delay the sender past its deadline.
Combine both switches to require all 340 synchronization cases.

Running that case separately against the distributed target libraries
also matched LLVM on both targets. Including it brings the totals
across runs to 482 passes on AArch64 and 481 on RV64, with one upstream
ignore each. These counts exclude the separate process fixtures.

Both targets also compile the upstream `ambiguous-hash_map` macro
resolution fixture. Its empty test harness runs with both backends
and contributes zero cases to the totals above.

The default probe excludes Windows-only crates and two process tests.
Stage the latter in a new directory for a matching GNU/Linux host or
full-system guest.

```bash
python3 tools/test-cross-std-integration.py "$root/bin/rustc" "$RUSTLE_CLIF_BACKEND" aarch64 --stage-process arm-process
```

With `--rustle-only --stage-process DIR` only the Rustle binaries are
built. The generated script checks the child's exit status and the
upstream pipe confirmation without requiring the LLVM directory.
The native ARM64 CLI check runs this variant.

Copy the entire directory to writable, executable storage on the target
and run `sh arm-process/run.sh`. Use `riscv64` for RV64. Staging compiles
both versions and does not count as an execution pass. The runner checks
`process_spawning` by name, including the child copied to a temporary
directory and found through PATH. It runs `pipe_subprocess` with the
upstream harness disabled and compares the confirmation printed after
the parent reads its child's pipe. Both tests re-execute target binaries.
QEMU user mode alone cannot generally execute these children.

## Check the GNU C variadic ABI

Use the corresponding cross GCC, QEMU and prebuilt target libraries above.
Run one command for each installed architecture.

```bash
tools/test-cross-ffi.sh "$RUSTLE_CLIF_BACKEND" aarch64
tools/test-cross-ffi.sh "$RUSTLE_CLIF_BACKEND" riscv64
```

Both targets passed at optimization levels 0 and 3 with the patched Cranelift
backend and the LLVM control. GCC calls a Rust variadic function and Rust
calls a C variadic function. Each side forwards a copied argument list back
across the language boundary. The check covers a 24-byte input and result,
ten integer and double pairs spanning registers and the stack, a negative
integer and a 64-bit value with its high bit set. This comparison uses the
pinned nightly and does not audit the host's LLVM dependencies.

## Audit a portable cross build

After building the staged host and portable product, install the GNU
cross tools and QEMU described above. From the checkout, choose a target
that differs from the host architecture.

```bash
tools/test-portable-cross.sh aarch64  # on x86-64
tools/test-portable-cross.sh x86_64  # on ARM64
tools/test-portable-cross.sh riscv64 # on either host
```

Each command starts with an empty Cargo home and builds the target libraries
offline. The test checks the architecture of the executable, test harness
and archive members and rejects embedded LLVM bitcode. It also checks
dynamic loader traces for LLVM libraries and unexpected compiler tools.
This audit covers the staged build and its tests. It excludes the initial
nightly bootstrap. Running RV64 programs under QEMU does not test an RV64 host.

## Select Rustle with rustup

After building the portable host and product, run this from a normal
rustup shell in the checkout.

```bash
tools/link-toolchain.sh
cargo +rustle check --all-targets --manifest-path examples/hosted/Cargo.toml
cargo +rustle test --manifest-path examples/features/Cargo.toml
```

The link is opt-in. The installer rejects occupied names and keeps your
default toolchain. For custom paths or an additional installation use
`tools/link-toolchain.sh HOST PRODUCT NAME`, then `cargo +NAME run`.
The checkout, host, product and generated directory under
`target/toolchains` must remain in place. Unregister with
`rustup toolchain uninstall rustle` before moving the checkout.

Cargo's verbosity, color, lockfile, offline and supported inline config
options can precede the subcommand. For example,
`cargo +rustle --offline --config build.jobs=1 run` sets the job count.
The shim also accepts `-Zbuild-std`, `-Zbuild-std-features=...` and
`-Zunstable-options` before the subcommand, including split forms like
`cargo +rustle -Z build-std=core build --offline` for a no_std library.
Use `cargo +rustle -Zunstable-options -C app run` or
`cargo rustle -Zunstable-options -C app run` to select the working
directory before project discovery. Relative manifest paths resolve
from that directory. Put `-Zunstable-options` before an alias such as
`r` or `b`. The first positional argument to `run`, `rustc` or `rustdoc`
starts the arguments for the program or compiler. Put Cargo options
before that argument or the explicit `--` delimiter.
`cargo +rustle -Z help` and
`cargo +rustle --explain E0382` query the host Cargo.
Run a single-file package with `cargo +rustle -Zscript tool.rs arg`.
Use an explicit path for extensionless scripts, such as
`cargo +rustle -Zscript ./tool arg`. Arguments following the script path
are passed directly to the program. With `script = true` under
`[unstable]` in `.cargo/config.toml`, use `cargo +rustle tool.rs arg`.
The shim also accepts `--config unstable.script=true` and the profile
opt-ins `-Zprofile-rustflags`, `-Zcodegen-backend` and
`-Zpanic-immediate-abort` before a subcommand. Rustle still validates
the selected profile and backend.
For a nightly workspace with artifact dependencies, use
`cargo +rustle -Zbindeps build`. Record a session with
`cargo +rustle -Zbuild-analysis --config build.analysis.enabled=true build`
and inspect it with
`cargo +rustle -Zbuild-analysis report sessions` in the same workspace.
Cargo stores these sessions under `$CARGO_HOME/log` across targets and
build directories. Use `report timings --id ID` or `report rebuilds --id ID`
to inspect a particular session with `-Zbuild-analysis`.
For peak memory per compilation unit and the time spent in each compiler
phase, use `cargo +rustle -Zmem-stats -Zsection-timings build --timings`.
The HTML report is under the Rustle target directory in `cargo-timings/`.
These three nightly options also accept booleans under `[unstable]` in a
`--config` file.
For a shared CI configuration, use
`cargo +rustle --config ci/build.toml build`. The file accepts the same
[build, terminal, network and profile settings](cranelift-cli.md#cargo-profiles-and-targets)
as inline overrides. With `watch`, changes to a supplied config file or its
included files refresh the project and target selection.
Place other supported flags after the subcommand. The shim sends build,
check, fix, run, test, bench, doc, rustdoc, rustc, clippy, install,
package, watch and nextest through the portable CLI. The short aliases
`b`, `c`, `d`, `r` and `t` also work. For custom shortcuts, see the
[supported alias commands](cranelift-cli.md#workspace-build-aliases).
With nextest, place Cargo flags before `nextest`, as in
`cargo +rustle --offline -q nextest -P default list --lib`. The shim passes
Cargo verbosity settings as `--cargo-quiet` or `--cargo-verbose` and keeps
nextest options and test filters separate.
`cargo +rustle package` verifies the extracted crate with Rustle and writes
the archive under `target/rustle/<cache-key>/package/` by default.
To inspect the file list before building the backend, use
`cargo +rustle package --list` or `cargo rustle package -l`.

Use `cargo +rustle install --path . --root ./local` to build a local
executable with Rustle and install it under `./local/bin`. Cargo reads
target configuration from the package directory. The launcher accepts
a single local path and rejects Git and registry installs. A workspace
root package keeps its own target settings for installation even when
`workspace.default-members` lists only other packages. The target in
Cargo's installation record reflects a package's `forced-target`.
Inspect that installation with `cargo +rustle install --list --root ./local`
and remove a package with `cargo +rustle uninstall --root ./local NAME`.

Both `cargo +rustle` and `cargo rustle` accept metadata, locate-project, tree,
pkgid, info, config, read-manifest, verify-project, fetch, generate-lockfile
and vendor. Cargo requires `-Zunstable-options` for `config get`. For example,
`cargo rustle fetch --target aarch64-unknown-linux-gnu` resolves dependencies
without compiling the project.

Both forms forward new, init, add, remove and update to the host Cargo.
A direct `rm` selects `remove` only when no alias overrides it. For example, run `cargo +rustle new hello`
followed by `cd hello` and `cargo +rustle run`. Use `cargo +rustle vendor`
to copy registry and Git dependencies for offline builds. Merge the printed
source configuration into `.cargo/config.toml` before running
`cargo +rustle build --frozen`.

`cargo +rustle --list` shows the host Cargo command inventory, including
commands the shim rejects. Direct `rustc +rustle` and
`rustdoc +rustle` select the host binaries and their host sysroot.
Use `cargo +rustle rustc` for Rustle's project backend and target sysroot.

For automatic selection from a normal rustup shell, register the default
name `rustle` and put this checkout's `bin` directory on PATH. In a
project using rustup's default toolchain, `cargo rustle run` and
`cargo rustle test` select the registered compiler. The command
`cargo +ohm rustle run` keeps Ohm Cargo. To verify the compiler
selection, set `RUSTLE_TRACE=1` and look for `"backend":"cranelift"`
on a fresh build. Explicit non-Ohm toolchain selections, project rustup
overrides and explicit Rustle engine settings skip automatic selection.
Use `cargo +rustle` to override a project toolchain or when rustup
does not report the toolchain source.

Run `tools/test-toolchain.sh HOST PRODUCT` to test registration in a
temporary rustup home, argument forwarding, libtest and the loader trace.

## Use Ohm Cargo with the portable compiler

In a fresh Bash shell, use an Ohm distribution registered as `ohm` and
a Rustle toolchain registered by `tools/link-toolchain.sh` from the same
checkout. Keep rustup's Cargo proxy on PATH.

```bash
source tools/activate-ohm.sh
printf 'Hello\n' | cargo +ohm rustle run --manifest-path examples/hosted/Cargo.toml -- 32
cargo +ohm rustle test --manifest-path examples/features/Cargo.toml
```

The first command after activation prints `hELLO`. For a custom Rustle
registration, pass its name to `source tools/activate-ohm.sh`. Activation
is local to that shell. It selects the matching portable product and sets
`RUSTLE_TOOLCHAIN` to that registration. Ohm Cargo handles the workspace
with Ohm defaults disabled. The staged compiler, backend and rustdoc handle
compilation, build scripts, proc macros and doctests. On first activation
the script adds a compiler-only directory to the Rustle bundle. In this
shell, bare `rustc` and `rustdoc` commands also select the staged host,
including commands started by a build script. The Cargo proxy still handles
`cargo +ohm`. Use a fresh shell for rustup's compiler proxies. Ohm's own
rustc and its single-binary MIR bridge are separate from this path.

Run `tools/test-ohm-portable.sh HOST PRODUCT` from a rustup shell to exercise
both example projects with an isolated rustup home. The script checks
watch rebuilds, runs nextest when installed and inspects backend traces
and loaded libraries for unexpected LLVM dependencies.
The installed Ohm distribution and the default toolchain stay unchanged.

## Rebuild the standard library with Cargo

New portable builds include the matching Rust library sources. Use
`cargo +rustle build --offline -Zbuild-std=core` for a no_std library or
`cargo +rustle run --offline -Zbuild-std` for an ordinary executable.
Cargo recompiles these libraries under the project's profile. The first
build can take several minutes. The pinned standard library dependencies
come from the bundled vendor directory. The application's own dependencies
still use its configured sources and must be cached for offline use.

## Inspect installed artifacts

The default host and portable builders inspect native artifacts before
publishing their output. To repeat this check with GNU readelf, run

```bash
python3 tools/audit-native.py --host target/host --portable target/portable
```

The audit inspects compiler tools, libraries, plugins and object members
of Rust archives. It rejects LLVM bitcode, LLVM sections and unexpected
standalone archives such as bundled sanitizer runtimes. It excludes
vendored source fixtures. For shared libraries, it checks filenames,
ELF sonames, dependencies, filters, auxiliary libraries and loader audit
modules. A search path alone does not identify a library.
GNU readelf also checks definitions and unresolved
references for selected LLVM C and C++ entry points in symbol tables. This
cannot detect every static library, especially after stripping. Machine code alone cannot establish which compiler
produced it. Use the loader audit during reseeding to check the running tools.

## Scope of the checks

[The host builder](../tools/bootstrap-host.sh) uses the 2026-11-13
nightly's compiler sources and the matching source distribution for rustdoc
and compiler documentation examples. It builds rustc-main and
rustc_codegen_cranelift together, without enabling rustc_codegen_llvm. It
checks dynamic dependencies with ldd, runs panic recovery and private
assembly-symbol probes, and checks that selecting the LLVM backend fails. The two Cargo workspaces use
[the compiler lockfile](../tools/host.lock) and
[the rustdoc lockfile](../tools/host-rustdoc.lock).

The host uses the GNU assembler for both inline and global assembly.
Cranelift normally starts an LLVM-backed rustc for this step. With GNU as,
assembly and Rust code are emitted into separate object files.
[The assembly adjustment](../tools/host-asm.py) keeps private symbols used by
assembly visible to the linker across those files. For local copies, the
[ELF emitter](../tools/asm-linkage.rs) creates a hidden alias specific to
that codegen unit and redirects the corresponding assembler reference with
GNU objcopy. Dead-code elimination stays enabled. Run
`python3 tools/test-asm-symbols.py` to exercise private and cross-crate
references from inline, naked and global assembly at both optimization levels.
See [assembly support](asm.md) for register constraints, unwinding and test commands.

Both build paths [stage the same changes](../tools/stage-clif.py). The
backend uses rustc's feature implication rules for x86-64 Linux and maps
supported features to Cranelift ISA flags. It also sets the SysV AMD64
vector argument count for direct and indirect C variadic calls, including
calls with floating-point arguments. Variadic Rust definitions can consume
promoted scalar arguments via `VaList` and forward the list to libc. [Backend checks](../tools/verify-clif.py)
exercise feature flags, C calls and scalar references for x86 SIMD.
[The intrinsic check](../tools/check-intrinsics.py)
turns known missing-intrinsic fallbacks into compiler errors, so those sites
cannot silently produce a runtime trap. These changes affect only the
temporary compiler sources. Cargo's lockfile can still list optional LLVM
dependencies that were never built.

[The portable builder](../tools/build-portable.sh) uses the resulting host
to build the Rustle plugin, CLI and [target standard library](sysroot.md).
Cranelift's unwinding support is experimental. The staged compiler supports
[GNU profiling, stack guards and ELF metadata](../README.md#validation-and-profiling).
[CLIF LTO](cranelift-cli.md#native-clif-lto) supports integer and scalar floating-point leaf inlining. Native coverage, training and optional system LeakSanitizer are described in the [CLI guide](cranelift-cli.md). LLVM profile formats are unsupported.
The loader audit records initialized shared libraries and executable
names in the Cargo process tree. It rejects the LLVM compiler backend,
LLVM and Clang libraries, LLD, and recognized LLVM command names. A build
script can remove the tracing environment or run statically linked
code under another name. The audit cannot rule those cases out.

The first build starts with a nightly driver linked to libLLVM.
Rebuilding with `RUSTLE_HOST_SEED` avoids the nightly driver. These checks
do not prove code generation correctness.

The staged backend lowers the high half of signed and unsigned 16-bit
vector products by widening each lane before multiplication. The
[boundary-value test](../tools/test-mulhi.rs) compares SSE2 and, when
available, AVX2 results to scalar arithmetic. The same lowering accepts
the corresponding AVX-512 intrinsic names. SSE and AVX floating-point
comparisons and extrema use native instructions to preserve NaN and
exception-flag behavior. The [SIMD checks](simd.md#reproducing-checks)
cover selected inputs and skip execution when a CPU feature is missing.
See [inventory and limits](simd.md#inventory-and-limits) for the distinction
between recognized stdarch names, compile-only checks and runtime coverage.

To skip rebuilding the target libraries with the debug host, build an
[unwind-enabled sysroot](sysroot.md#experimental-unwinding) ahead of time.
Use a fresh product directory and the matching producer library.

```bash
RUSTLE_BOOTSTRAP_SYSROOT=target/sysroot-unwind \
RUSTLE_BOOTSTRAP_CLIF=target/tools/librustc_codegen_cranelift.so \
    tools/build-portable.sh
```

This runs the compatibility probes from [sysroot pairing](sysroot.md#reuse-a-stage-0-sysroot-for-development).
The standard library was compiled with Cranelift under a rustup host
that loads LLVM. The default portable build compiles it under the
Cranelift-only host. The audit reports which route was used.

## Offload host metadata

The staged compiler can write rustc's kernel manifest for a single host
crate. Use a matching compiler and run this from the checkout with a
source file that declares kernels using `#![feature(gpu_offload)]`.

```bash
target/host/bin/rustc --edition=2024 --crate-type=lib --emit=metadata \
    -Zunstable-options -Csymbol-mangling-version=v0 \
    -Zoffload=HostMetadata=kernels.manifest kernels.rs
```

This pass collects kernel instances and skips machine code and linking.
Use one nonempty manifest path and metadata output, optionally with
`dep-info`. Cargo wrappers reject this setting because a shared output path
would overwrite manifests across crates. On x86-64 GNU/Linux, direct AOT compilation also supports
`-Zoffload=Test` with `-Zunstable-options -Csymbol-mangling-version=v0`.
This emits the OpenMP entry table and calls the begin mapper, kernel
launcher and end mapper. Supply those symbols at link time. Test mode
does not generate a device image or execute the kernel on the CPU.
Kernels must return unit. Arguments use the pinned compiler's mapping
rules for scalars up to 64 bits and supported scalar pairs. Other
argument ABIs are rejected. The [Host path](cranelift-cli.md) embeds a supplied
ELF device image for final executable links. Tests use a mock provider.
Device code generation and PTX assembly remain unsupported. The separate
`core::intrinsics::offload_get_num_devices` query calls
`omp_get_num_devices` and needs a linked provider at runtime.

## Native interoperation checks

These checks target ahead-of-time code generation for x86-64 GNU/Linux
with the 64-bit System V ABI. The stack, variadic and vector adapters
are specific to this calling convention. The tests include C callers built
by GCC, struct returns, a C frame on an unwind path and scalar variadic
arguments in registers and on the stack.

`VaList::next_arg` supports promoted 32-bit and 64-bit integers, pointers
and doubles. On the pinned nightly the
`c_variadic_int128` and `f128` features also enable 128-bit integer and
quad-precision arguments respectively. Forwarding a list to C retains
the full 128 bits of each XMM register. Use a C helper to consume
aggregates, SIMD values or x87 `long double` from a forwarded list.
The Rust `next_arg` implementation only handles the scalar types above.

On x86-64 GNU/Linux the AOT backend supports variadic calls through
explicit `extern "sysv64"` and `extern "win64"` declarations. For Win64
it reserves the four home slots and mirrors register floating-point
arguments in the corresponding general registers. A hidden result
pointer uses the first slot. The checks cover calls from Rust into
foreign code. On this target the pinned rustc frontend rejects ordinary
Rust definitions with `extern "win64"` and `...`. Naked assembly definitions
can still implement that calling convention.

### Win64 calls with unwinding

On this ELF target, `extern "win64-unwind"` uses the Win64 argument and
return conventions. The system unwinder still delivers the exception
payload in RAX and RDX. Rustle uses the System V clobber set for those
exception edges. The [ABI test](../tools/test-win64-unwind.rs) checks
normal returns, cleanup order, panic payloads, register preservation and
a nested call with a hidden result pointer at optimization levels 0 and 3.

**Stock compiler discrepancy on x86-64 GNU/Linux.** The [original comparison](https://github.com/mkusaka/rustle/actions/runs/52470075861)
observed only the callee's update at optimization level 3. A reduced test
uses separate static atomics for the caller's cleanup count and a scalar
tag. The pinned stock compiler emitted a cleanup in the IR and ran it
once, but the optimized Win64 unwind path read the wrong tag from RDI.
The Win64 calling convention preserves RDI on normal return. The ELF
unwinder can overwrite it before transferring control to the landing pad.
The C-unwind control and the unoptimized Win64 case preserved the tag.
Rustle checks the tag and cleanup count at both optimization levels
without using the live value as an address.

The [extended ABI checks](../tools/ffi-varargs/extended.rs) cover odd-sized
aggregates, `f16`, `f16b`, `f128` and x86-64 Linux `long double`. Rust's
`x87_f80` uses a 16-byte argument slot with ten data bytes and returns
through the x87 register stack. It is distinct from IEEE binary128.

For 32-byte and 64-byte vectors passed by value, build both sides with
matching vector features and run on a CPU that supports them. The
[wide vector checks](../tools/ffi-varargs/wide-varargs.rs) exercise fixed
arguments in YMM or ZMM registers and unnamed arguments on the stack.
Other wide vector layouts may be rejected.

In the GCC 14.2 control, the pinned LLVM backend failed the first
`c_fixed` assertion at optimization levels 0 and 3 for both AVX2 and
AVX-512F. The call combines a named vector, a record aligned to 64 bytes
and ten integer/double pairs. Rustle returned the expected first four
lanes `[7, 11, 58, 59]` in all four cases. This test checks agreement with
the GCC caller. It does not establish interoperability with the pinned
LLVM backend for this signature.

There is a known GCC interoperability issue with very short vectors. In a
variadic call with a fixed 2-byte or 4-byte `signed char` vector, GCC passed
the vector in an integer register. Both the pinned LLVM backend and Rustle
expected an XMM register. The 8-byte case passed. For the shorter widths,
use a scalar or a struct with the same C layout on both sides.

## ELF data sections and thread-local storage

The [visibility checks](../tools/test-visibility.py) inspect Rust functions
and statics under default, hidden and protected visibility and link them
into a shared library. [Weak and ODR definitions](../tools/test-odr.py)
are also tested against strong definitions. For
[`available_externally`](../tools/test-available.py), the provider must
supply any symbol still referenced after optimization. Use `extern_weak`
on a foreign declaration and `weak` on a replaceable definition.

On this host the [static data checks](../tools/test-const-pool.rs) cover
named thread-local storage (TLS), an initializer in `.init_array`, and a
TLS pointer that needs a relocation. Zero-filled `.bss`, `.tbss` and their
dot-suffixed subsections use ELF `NOBITS` storage. A nonzero initializer or
a relocation in such a section produces a diagnostic. Place initialized
TLS in `.tdata` or one of its subsections.

For Linux GNU targets, the object writer sets the GNU OSABI when a static
requires `SHF_GNU_RETAIN` and the object has no other OSABI. This lets GNU
ld honor retention during section garbage collection. The
[verifier](../tools/verify-clif.py) checks the linked executable for two
unreferenced `#[used]` statics in the same BSS subsection and one in a
custom initialized section. This check covers objects included in the
link. Archive member selection remains a separate linker decision.

## CPU feature checks

Run
`python3 tools/test-feature-crate.py --fetch` to check that an explicit
`+avx2` reaches a locked `no_std` dependency on a compatible machine.

On x86-64 with Cranelift 0.137, `-Ctarget-cpu=native` enables APX integer
addition only when the standard detector sees both CPU and OS support.
Explicit `-Ctarget-feature=-apxf` disables it. Forcing `+apxf` can produce
instructions that older machines cannot execute. The
[CPU checks](../tools/test-cpu-cfg.py) inspect the object bytes without
executing forced-APX code. Ohm's Cranelift 0.135 keeps `apxf` available
for Rust cfg and has no APX instruction selector.

The baseline CPU build supports runtime dispatch to the unsafe stdarch
`cmpxchg16b` operation. Callers must check CPU support and ensure the
operand is aligned and writable. A function annotated with
`#[target_feature(enable = "cmpxchg16b")]` can use 128-bit atomic intrinsics
without enabling the feature for the whole crate. The backend uses locked
compare-exchange loops for stores and read-modify-write operations and a
single locked compare-exchange for a load. These operations provide
sequential consistency even when weaker ordering was requested.

With `-Ctarget-feature=+cmpxchg16b`, the backend uses Cranelift's native
128-bit atomic instructions. The target specification still determines
whether the standard library exposes `AtomicU128`.

## Explicit tail calls on x86-64

The staged compiler lowers direct self recursion to a loop. On x86-64 Linux,
ordinary Rust and C functions can also use `become` across functions, through
function pointers and via virtual dispatch. A tracked callee uses rustc's
function-pointer shim to supply its location. The compiler forwards
matching indirect Rust arguments and the original return slot. It copies
stack arguments to temporary storage before a permutation can overwrite
an incoming value, including spilled 128-bit integers and C aggregates.

On ordinary returns from such functions, a small assembly routine restores
System V stack cleanup and result register placement when needed. It has
unwind information and runs only once at the end of a chain.
The [recursion checks](../tools/test-tail-calls.rs) cover 100,001 transfers
on a 128 KiB thread stack, pair and 128-bit returns, panic propagation
through 64-byte-aligned stack frames, owned strings and arrays. Cranelift requires frame pointers for these
transfers, which can affect register allocation.

An ordinary tail transfer requires enough incoming stack space and
alignment for the target. With matching YMM or ZMM layouts the transfer
also releases the vector adapter's frame before jumping to the target.
The [vector checks](../tools/ffi-varargs/wide.rs) cover both register
widths, including a by-value aggregate and unwinding. Nightly
`extern "tail"` uses the Cranelift tail convention for both participants.
Build all participants in the experimental tail ABI with the same backend.

## Rust preserve-none ABI

On AArch64 GNU/Linux, the pinned compiler's `extern "rust-preserve-none"`
passes integer arguments in x20–x28, x0–x7, x10–x14, x9 and x15, in that
order. An indirect result pointer takes x20. A 128-bit argument may
straddle x15 and the stack. The
[mixed-backend probe](../tools/test-aarch64-preserve-none.py) checks
calls in both directions, function pointers, slices, register and stack
arguments with `f16`, `f32`, `f64` and `f128`, an indirect sibling tail
call and a caught panic at optimization levels 0 and 3.

On RV64GC GNU/Linux both backends use the ordinary Rust register
assignment. See the [RV64 call tests](compatibility-matrix.md#rv64-calling-convention).
Elsewhere Rustle uses the conservative convention allowed by this
unstable ABI. Build both sides with the same backend on those targets
because LLVM may use a different register assignment.

## x86 interrupt entry points

On x86-64 GNU/Linux the staged backend can emit ordinary
`extern "x86-interrupt"` definitions with `-Cpanic=abort -Cno-redzone=yes`
and the baseline x86-64 CPU. The first argument uses the hardware frame
and must occupy 1 to 40 bytes with alignment at most 8. A second argument,
if present, is a `u64` or `usize` error code. Calls through this ABI are
rejected. Naked definitions and foreign symbols remain addressable.

The assembly entry saves the general registers and legacy floating-point
and SSE state before calling a private body. This assumes FXSAVE64 is
available. Extended vector state is outside this contract. All code
reachable from the body, including assembly and dependencies, must also
respect the baseline and red-zone restrictions. The backend cannot
verify these conditions across a linked image.

The [object checks](../tools/test-interrupt.py) inspect emitted symbols,
relocations, instructions and unwind tables. They do not install or execute
an interrupt handler.
