# Scoped byte allocations on Rattle

This direct-engine example uses Rust's standard `Box` and `Vec` types with a custom entry point. The final executable uses Rattle for every reachable function. The adapter checks page allocation, performs byte stores and loads, and unmaps the page after the last live byte is dropped.

Follow the [setup instructions](../../README.md) to install the pinned toolchain, adapter and release plugin. From the checkout root, run the following commands. The expected exit status is 42.

```sh
export RUSTLE_ENGINE=direct RUSTLE_EXTENDED=1 RUSTLE_TRACE=1
cd examples/heap
cargo +nightly-2026-11-13 rustle run --locked --offline || test "$?" = 42
cargo +nightly-2026-11-13 rustle run --release --locked --offline || test "$?" = 42
RUSTLE_MODE=daemon cargo +nightly-2026-11-13 rustle run --locked --offline || test "$?" = 42
cargo +nightly-2026-11-13 rustle daemon stop
```

The direct engine supports multiple nonescaping byte buffers in recognized straight-line functions. Boxes and vectors share up to 4096 live bytes. Moving an owner preserves its slots and dropping it makes those slots reusable. Vector pushes must be statically bounded. Allocation failure traps. See [storage and destructor limits](../../docs/heap.md) for details.
