# Rebuilding Rust's standard library with Cranelift

Rustle can use a separate set of target libraries built from the matching Rust sources. The target is `x86_64-unknown-linux-gnu`. Follow the [project setup](../README.md) to build Rustle and its adapter. Use a trusted compiler and matching backend. All commands below start in the repository root.

## Distribution backend

```sh
rustup component add --toolchain nightly-2026-11-13 rust-src rustc-codegen-cranelift-preview
unset RUSTLE_STD_RUSTC RUSTLE_CLIF_BACKEND RUSTLE_MODE RUSTLE_OHM_MIR
tools/build-sysroot.sh
export RUSTLE_ENGINE=cranelift RUSTLE_SYSROOT="$PWD/target/sysroot"
cargo +nightly-2026-11-13 rustle test --manifest-path examples/hosted/Cargo.toml
```

This route uses the distributed Cranelift backend's abort strategy. The CLI uses subprocess isolation for tests, including `#[should_panic]`. Ordinary panics terminate the process. `catch_unwind` cannot recover and cleanup on panic is unavailable. A panic in a procedural macro compiled with this strategy may terminate rustc. The distributed Cranelift backend can invoke LLVM to assemble Rust assembly blocks. Use the custom backend below to route assembly through GNU as.

## Experimental unwinding

The compiler sources shipped with the pinned `rustc-dev` include the Cranelift backend and its dependency lockfile. [The backend builder](../tools/build-cranelift.sh) enables `unwinding` and `inline_asm_sym`, sets `CG_CLIF_FORCE_GNU_AS=1` at backend build time, rejects unsupported LLVM intrinsics during code generation and tests both inline and global assembly. This needs the same components as above plus `rustc-dev`. Cargo may download locked dependencies on the first run.

```sh
tools/build-cranelift.sh
export RUSTLE_CLIF_BACKEND="$PWD/target/tools/librustc_codegen_cranelift.so"
tools/build-sysroot.sh target/sysroot-unwind
export RUSTLE_ENGINE=cranelift RUSTLE_SYSROOT="$PWD/target/sysroot-unwind"
cargo +nightly-2026-11-13 rustle test --manifest-path examples/hosted/Cargo.toml
```

An external backend needs a sibling file named by appending `.rustc-version` to the full library name. The builder writes the exact bytes of the selected compiler's `-vV` output, including its trailing newline. The stamp identifies a trusted build configured for unwinding. A version match alone cannot guarantee compatibility with a different compiler build. Keep the backend, stamp, compiler, Rustle plugin and sysroot together.

## What the script checks

[The sysroot builder](../tools/build-sysroot.sh) runs Cargo offline against the compiler's vendored `library/sysroot` workspace. The compiler wrapper selects Cranelift for target crates and host build scripts and selects GCC with GNU ld.bfd for linking. Target crates get an empty sysroot during compilation so they cannot resolve the installed Rust standard library. The compiler-only `proc_macro` bridge is built at optimization level zero to reduce bootstrap time. Only freshly generated target rlibs and metadata are staged. Cargo's host build scripts still bootstrap against the compiler's own host libraries.

The builder validates core, compiler builtins, allocation, the standard library, panic runtimes, proc-macro support and libtest. It executes allocation and expected-panic tests before publishing the directory. The unwinding route additionally checks a destructor during panic recovery. `rustle-sysroot.json` records the compiler version, target, backend name and SHA-256 digest, panic strategy and built crate names. Always use a new destination to avoid mixing revisions.

The standard rustup compiler process can still load LLVM, and its prebuilt host libraries may contain LLVM-generated code. To use another matching compiler, set `RUSTLE_STD_RUSTC` to its absolute executable path. The build uses that compiler's Cargo, sources, host libraries and backend. See [the host bootstrap](../tools/bootstrap-host.sh) and [portable build](../tools/build-portable.sh). Rebuilding a sysroot does not guarantee that every Rust feature is implemented by Cranelift or Quick.

## Reuse a stage-0 sysroot for development

A debug build of stage-1 rustc can spend several minutes checking just the core library. To reuse a sysroot from the experimental unwinding procedure, first build [the matching host](host.md). Start in the repository root and use a new output directory.

```sh
tools/pair-sysroot.sh target/sysroot-unwind \
    target/tools/librustc_codegen_cranelift.so target/host target/sysroot-paired
```

To pair while building a new portable distribution, supply the same inputs directly to the portable builder.

```sh
RUSTLE_BOOTSTRAP_SYSROOT="$PWD/target/sysroot-unwind" \
RUSTLE_BOOTSTRAP_CLIF="$PWD/target/tools/librustc_codegen_cranelift.so" \
    tools/build-portable.sh target/host target/portable
```

The pairing tool compares the pinned compiler commit, release and target, verifies the producer backend digest and both version stamps, and copies the target libraries. It runs the allocation, libtest and unwind checks using the consumer compiler. It also compiles a procedural macro, loads it into the consumer compiler and runs an application that invokes it. Only a successful run publishes the directory.

The original `rustle-sysroot.json` stays byte-for-byte intact. A separate `rustle-consumer.json` records the consumer compiler identity and backend digest and identifies the original manifest by SHA-256. After activating a portable build for that host, set `RUSTLE_SYSROOT` to the absolute path of the paired directory to use it. Pairing is a compatibility check. It does not certify the origins of untrusted libraries or establish ABI compatibility for every crate. A paired build still uses a stage-0 compiler when producing the target libraries.

## Comparing the Rust library suites

The portable builder stages the source tree separately. In that copy,
unit values implement the internal bytewise equality marker. Every pair
of units compares equal, so this lets the standard slice comparison
check the lengths without traversing up to `usize::MAX` elements. The
optimization excludes other zero-sized types, which can implement
custom equality. The [sysroot smoke tests](../tools/sysroot-smoke.rs)
exercise both cases. The producer manifest records `unit_bytewise_eq`.
The compiler also remaps source paths in target metadata and diagnostics.
This does not remove paths embedded explicitly as string data.

After building a fresh portable host and target library, run the comparison
in the repository from a shell with the pinned rustup nightly and rust-src.

```sh
python3 tools/test-rust-library.py --suite coretests
python3 tools/test-rust-library.py --suite alloctests
```

The runner copies the upstream test packages unchanged, resolves the three
vendored dependencies offline and compares test names and outcomes with
stock rustc. The control enables optimization for the maximal unit-slice
tests. The Rustle side uses the development profile and checks the loader
trace as well as the code generation observations. The runner targets the main
`coretests` and `alloctests` integration tests. Other rustc suites are outside this check.
