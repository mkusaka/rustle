# Using a Rust compiler without a runtime LLVM dependency

The Linux x86-64 GNU host build supplies its own rustc, compiler driver,
rustdoc and Cranelift. They share one compiler build. The compiler defaults
to Cranelift and rejects `-Zcodegen-backend=llvm`. The Rustle plugin must be
built against this same driver, even when the upstream commit is identical.
The standard rustup nightly's compiler driver loads libLLVM even if a
different backend handles code generation.

## Build and activate

Start in the repository root, in Bash, with rustup on PATH. Install GCC,
GNU binutils (including as, objcopy and ld.bfd), Python 3.12+, curl, GNU tar and xz. Allow
several GiB of free disk space for the temporary compiler build and Cargo
caches. The first command installs the bootstrap compiler.

```bash
rustup toolchain install nightly-2026-11-13 --profile minimal --component rustc-dev,rust-src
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

The default output directories are `target/host` and `target/portable`.
The builders require fresh destinations. For custom directories, pass the
host directory to `bootstrap-host.sh` and both directories in the same order
to `build-portable.sh` and `activate-portable.sh`. Set `JOBS` to adjust
parallelism. For a local source archive, set `RUSTLE_HOST_ARCHIVE` to the
matching `rustc-nightly-src.tar.xz`. The bootstrap checks its SHA-256 and
commit even when it is supplied locally.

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
Cranelift's unwinding support is experimental. Target-specific SIMD and
intrinsics still have gaps. LLVM instrumentation, sanitizers and explicit
LTO are unsupported. An application can also invoke external tools such as
Clang from a build script. The runtime dependency checks apply to the
inspected binaries, not to arbitrary subprocesses.

The initial nightly, its prebuilt host standard library and Cargo remain
bootstrap inputs. The nightly uses LLVM to produce the new compiler and
rustdoc. A host that can subsequently run without libLLVM does not imply
an LLVM-free bootstrap or a proof of code generation correctness.

The staged backend lowers the high half of signed and unsigned 16-bit
vector products by widening each lane before multiplication. The
[boundary-value test](../tools/test-mulhi.rs) compares SSE2 and, when
available, AVX2 results to scalar arithmetic. The same lowering accepts
the corresponding AVX-512 intrinsic names. This does not imply general
AVX-512 support.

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

## Native interoperation checks

The staged backend's x86-64 Linux tests include C callers built by GCC,
struct returns, a C frame on an unwind path and scalar variadic arguments
in registers and on the stack. `VaList::next_arg` supports promoted 32-bit
and 64-bit integers, pointers and doubles. Run
`python3 tools/test-feature-crate.py --fetch` to check that an explicit
`+avx2` reaches a locked `no_std` dependency on a compatible machine.

The baseline CPU build supports runtime dispatch to the unsafe stdarch
`cmpxchg16b` operation. Callers must check CPU support and ensure the
operand is aligned and writable. With `-Ctarget-feature=+cmpxchg16b`,
the backend also uses Cranelift's 128-bit atomic instructions. The target
specification still determines whether the standard library exposes
`AtomicU128`.

## Explicit tail calls on x86-64

The staged compiler implements direct self recursion with a MIR back
edge after copying the new arguments into temporary storage. For nightly
`extern "tail"`, it also uses Cranelift's tail convention for direct
and function-pointer transfers with direct argument and result layouts.
The [recursion checks](../tools/test-tail-calls.rs) exercise both forms
at two optimization levels. The x86-64 backend retains frame pointers
because Cranelift needs them for these transfers, including generic code
imported from other crates. This choice can affect register allocation.

Cross-function `become` with the ordinary Rust ABI, virtual tail calls and
tail transfers requiring indirect argument storage remain unsupported.
Build all participants in the experimental tail ABI with the same backend.
