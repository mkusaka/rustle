# Scoped heap storage and Drop in strict mode

The [heap example](../examples/heap) uses the strict backend with extended MIR lowering. Run it from the repository root after building the adapter and plugin.

```sh
RUSTLE_EXTENDED=1 RUSTLE_ENGINE=direct cargo +nightly-2026-11-13 rustle run --manifest-path examples/heap/Cargo.toml
```

The process returns exit status 42. Use `RUSTLE_ENGINE=o3` for Rattle O3. Ordinary hosted programs use the Rust runtime and LLVM for allocation and destructors.

## Storage

For a straight-line function with byte inputs and a byte result, Rustle follows the pinned compiler's optimized MIR for the following operations.

- Create a `Box<u8>` or a boxed nonempty byte array from a literal or repeated byte.
- Create a `Vec<u8>` with `Vec::new()`, push bytes, read or write constant indices and convert its length to a byte.
- Keep several owners live, move them between locals, and consume them through explicit `drop` or normal scope exit.

Rustle assigns a physical slot to each live byte at compile time. At runtime the first store in a group of live buffers maps a 4096-byte page through Rattle. A null mapping aborts. Each push takes a vacant slot or extends the used part of that page. Dropping an owner releases its slots immediately. The last live byte releases the page through Rattle's `UnmapPages`. A later allocation starts a fresh mapping. The compiler tracks each owner's identity separately from its slots and rejects accesses through released owners.

For example, this function uses two slots. The last box reuses slot zero while the second box remains live.

```rust
fn update(x: u8, y: u8) -> u8 {
    let a = Box::new(x);
    let mut b = Box::new(y);
    *b ^= *a;
    drop(a);
    let c = Box::new(y);
    *b ^ *c
}
```

The IR's `alloc` operand gives the peak live byte count of the group. Only initialized bytes can be read. Slot assignments can be noncontiguous because the accepted code cannot observe addresses or capacity. Dynamic allocation counts, pointer escape, custom allocators, more than 4096 simultaneously live bytes, unchecked indexing and missing drops are outside this lowering.

## User-defined Drop

A separate lowering supports local guard structs whose fields are all exclusive borrows of byte locals. It follows the order of MIR drop terminators, including moves introduced by `drop(guard)`. The destructor must lower to one returning block of supported scalar operations. Multiple guards and multiple borrowed fields are supported. Heap owners and user-defined guards use separate lowerings and cannot yet share a strict function. Nested destructor calls, unwinding and arbitrary side effects require hosted mode.

[The differential tests](../tests/test_heap.py) compile the same functions with LLVM and both Rattle engines, execute them, and inspect the generated allocation and store instructions. They also check rejection of unsupported ownership and destructor patterns.
