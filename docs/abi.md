# Hosted Rust ABI

Rustle can use Rattle Quick for small leaf functions on `x86_64-unknown-linux-gnu`. The other functions, including their callers, use Cranelift with [`RUSTLE_ENGINE=cranelift`](cranelift-cli.md) or LLVM with `RUSTLE_ENGINE=hosted`. Both modes require a plugin built for the selected rustc. Rustle selects whole functions after MIR optimization. No source annotations are required.

For example, these two functions can use Quick when emitted as separate functions. The first reads through a shared reference and updates the caller's storage through an exclusive reference. The second receives a pair of scalar values.

```rust
struct Pair {
    first: u8,
    second: i64,
}

fn update(p: &mut Pair, mask: &i64) -> u8 {
    p.second ^= *mask;
    p.first ^= 41;
    p.first
}

fn combine(p: Pair) -> i64 {
    p.second ^ (p.first as i64)
}
```

## Register and memory layout

The [ABI encoder](../crates/backend/src/hosted/leaf/abi.rs) queries rustc's `FnAbi` for each candidate. It checks the Rust calling convention, argument count, pass modes and lowered layout. There are at most six integer argument registers **after** splitting pairs. Compiler versions can change these decisions.

| Value | Quick accepts |
| --- | --- |
| Scalar | `bool`, `char`, signed and unsigned 8-, 16-, 32- and 64-bit integers, `isize` and `usize` passed directly |
| One-field struct or tuple | A directly passed scalar at offset zero, including a scalar return |
| Two-field struct or tuple | An argument with `PassMode::Pair` and a matching scalar-pair layout. Each field consumes one register |
| `&T` or `&mut T` | A direct 64-bit pointer to a scalar, or to a flat struct or tuple of 1–16 scalar fields |
| `()` | An ignored return from a function taking at least one supported reference |

For a pair, rustc may place `second` before `first`. Quick takes the two registers in memory order and maps field indices to those registers. For a reference, the adapter loads and stores individual scalars at rustc's byte offsets. It leaves padding untouched. Only an `&mut` argument permits a store. The function cannot return, reassign or pass the pointer onward.

Packed structs, types with destructors, nested aggregates, raw pointers, slices, returned pairs, indirect arguments and stack arguments fall outside this subset. A byte field access such as `p.first` is supported. Array or slice indexing that remains in MIR, including constant-index projections, stays with the selected backend. A reference to an individual byte selected by the caller can still qualify.

## Integer behavior and control flow

The [MIR encoder](../crates/backend/src/hosted/leaf.rs) accepts scalar copies, constants, integer casts, bitwise operations, comparisons and plain addition, subtraction and multiplication. Quick evaluates plain arithmetic modulo the type width for both signed and unsigned types. Comparisons and casts retain signedness. Rustle leaves Cargo's overflow-check settings intact. Checked arithmetic with an overflow flag or a panic edge stays with the selected backend, so an ordinary `x + 1` can take different paths in dev and release builds.

Only returns, jumps and integer switches are accepted as terminators. Calls, drops, assertions, unwinding, allocation, division and shifts that remain after MIR optimization rule out Quick. The encoder limits a function to 32 basic blocks, 32 explicit cases per switch, 64 scalar slots including temporaries, and 128 encoded operations excluding terminators.

## Unwinding and stack traces

A Quick leaf cannot call a function that panics or start a Rust panic itself. Panic handling and cleanup stay with the selected backend. In Cranelift mode, the [distribution backend](sysroot.md#distribution-backend) uses `panic=abort`. The [experimental unwinding build](sysroot.md#experimental-unwinding) supports panic recovery.

Quick emits raw instructions without source-level debug information or call frame information (CFI). A profiler or signal handler that samples execution **inside a Quick leaf** may be unable to walk back to the caller, even on Linux where rustc normally emits unwind tables by default. Pass `-Cforce-unwind-tables=yes` in `RUSTFLAGS` to keep target functions on the selected backend. This disables Quick selection and preserves the backend's own stack-trace support.

## Selection and verification

[Partitioning](../crates/backend/src/hosted/partition.rs) excludes the entry point, generic instances, special linkage and unsupported codegen options. Forced frame pointers and bitcode-bearing rlibs also prevent Quick selection. The staged Cranelift backend supports [limited CLIF LTO](cranelift-cli.md#native-clif-lto). The CLI rejects LLVM coverage, sanitizers and profile-guided optimization. In LLVM hosted mode these options exclude Quick. Quick must produce relocation-free code. The Cranelift CLI requires the adapter. LLVM hosted builds can proceed without it. An adapter error can stop either build.

Set `RUSTLE_TRACE=1` on a clean build to inspect `backend`, `rattle_functions`, `cranelift_items` and `llvm_items`. `rattle_functions` counts functions Quick emitted. The backend item counts can include non-function items. Cargo can replay prior compiler diagnostics. See [compatibility](compatibility.md) for engine and compiler selection.

The [scalar tests](../tests/test_mixed_abi.py) compare narrow returns, signed casts, switches and wrapping arithmetic against stock LLVM. The [reference tests](../tests/test_hosted_references.py) check field order, caller-visible mutations, all supported integer widths and cases excluded from Quick. The [Cranelift CLI tests](../tests/test_cranelift_cli.py) check mixed code generation and host tools. These tests provide evidence for the pinned compiler. The Rust-to-Rattle translation has no formal correctness proof.
