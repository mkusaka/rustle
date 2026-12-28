# SIMD on the staged x86-64 host

Rustle stages a patched Cranelift backend. A stdarch declaration with an
`llvm.x86.*` link name identifies an intrinsic in rustc's input. Cranelift
can implement it with scalar operations or lower it to a native instruction
assembled by GNU as. Neither path needs LLVM to generate the target code.
These changes do not extend Rattle's verification guarantees.

## Inventory and limits

Run the [inventory](../tools/inventory-x86.py) with the pinned nightly's
`rust-src` and `rustc-dev` components installed.

```sh
python3 tools/inventory-x86.py --names
```

The scan merges identical names from x86 and x86_64 and includes unstable
APIs. It compares explicit stdarch link names with literal names in the
staged x86 dispatcher. A match means the backend recognizes the name.
It says nothing about the compiler accepting every signature or immediate,
instruction availability, numerical accuracy or execution on the current
machine. The inventory also checks all 75 fixed-size `simd_*` declarations in
`core::intrinsics::simd` against the generic dispatcher. The pinned backend
names all 75. This count excludes Arm SVE scalable vectors and the generic
`llvm.prefetch.p0` performance hint. On x86-64, constant data-cache hints
use PREFETCHNTA, PREFETCHT2, PREFETCHT1 or PREFETCHT0 according to locality.
Write intent uses the same instructions on the baseline CPU. The backend
may ignore instruction-cache and dynamic hints. These instructions, PAUSE
and VZEROUPPER use out-of-line assembly helpers, so measure their cost
on the intended CPU.

The pinned 2026-11-13 nightly has 1,121 distinct x86 declarations.
All 1,121 have named dispatch entries. The [object checks](../tools/test-movrs.py)
inspect instruction bytes at optimization levels 0 and 3. They cover
PAUSE, VZEROUPPER, data prefetch, both AMX interfaces, MOVRS, state operations,
Key Locker, SHA-512, SM3 and SM4. They do not execute those instructions.
By-value AMX builds a fresh tile configuration for each operation and
releases it afterward. Do not rely on named tile state surviving these calls.

Calls with unsupported intrinsic names produce a compiler diagnostic.
Successful assembly of a hardware instruction does not enable that CPU
feature. Use the same feature checks and safety preconditions as with
stdarch. In particular, compile-only coverage of AMX, MOVRS and supervisor
state operations is separate from runtime tests. Do not run privileged
state instructions in user mode.

## Reproducing checks

With a staged compiler and its matching backend library, run

```sh
python3 tools/check-intrinsics.py --verify "$RUSTC" "$BACKEND"
```

The check rejects unknown names and several nonconstant immediate operands.
It builds and runs standalone programs for the following cases.

- [Vector arithmetic and memory](../tools/test-simd.rs) includes guarded
  AVX-512 paths. A machine without the requisite feature skips that path.
- [Dot products](../tools/test-vnni.rs), [bit operations](../tools/test-x86-bits.rs)
  and [half conversions](../tools/test-neconvert.rs) exercise scalar
  lowerings with independent expected results. The bit tests also check all
  256 input bytes for each carry and borrow flag, unaligned 16- and 32-byte
  reads and masked AVX2 gathers with signed byte offsets.
- [State and instruction checks](../tools/test-x86-hardware.rs) compare
  128-bit lanes across vector widths and exercise cache flush and register
  save/restore. RTM may abort every attempt even when CPUID reports support.
  The test validates a commit or explicit abort when one occurs.
- [Generic SIMD](../tools/test-simd-generic.rs) checks non-power-of-two
  lane counts, masks wider than an integer, funnel shifts and lane products.
- [Extended lane tests](../tools/test-simd-extended.rs) check the
  absolute value of every binary16 bit pattern, binary128 arithmetic,
  and signed and unsigned 128-bit integer division and remainder.
  The pinned LLVM backend rejects the two unordered binary128 reductions,
  so these tests use explicit expected values.

These are regression tests for particular inputs and target configurations.
A green run does not imply runtime coverage of every recognized name.

### Upstream portable SIMD tests

The [portable SIMD runner](../tools/test-portable-simd.py) builds the
pinned nightly's `core_simd` crate and runs five upstream test modules
with both stock rustc and the staged compiler. It checks that both runs
pass the same named tests. The modules cover autoderef, masked loads and
stores, swizzles, byte conversions and conversions from slices.

```sh
python3 tools/test-portable-simd.py "$RUSTC" "$BACKEND"
```

This optional comparison needs `rust-src` and the stock nightly. It omits
the property suites that depend on `proptest` and `test_helpers`.

### Streaming UTF-8 validation

On a Linux host with AVX2 and SSE4.2, run the 13 integration tests from
`simdutf8` 0.1.5 with its `public_imp` feature enabled. The command uses
the checksum-pinned Cargo cache entry. Add `--fetch` to populate a cold cache.

```sh
python3 tools/verify-cranelift.py --portable target/portable --package simdutf8 --compare
```

The check requires both architecture-specific chunked streaming tests to
run. It compares each test name and outcome against a separate stock
nightly build with the same CPU flags. It audits the Rustle build for LLVM
loads and accepts a fully Cranelift-generated SIMD crate. The default
package suite excludes this hardware-specific check.
