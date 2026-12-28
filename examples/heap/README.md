# Scoped byte allocations on Rattle

This direct-engine example uses Rust's standard `Box` and `Vec` types with a custom entry point. The final executable uses Rattle for every reachable function. The adapter checks page allocation, performs byte stores and loads, and unmaps each allocation at Drop.

Follow the [setup instructions](../../README.md) to install the pinned toolchain, adapter and release plugin. From the checkout root, run the following commands. The expected exit status is 42.

```sh
export RUSTLE_ENGINE=direct RUSTLE_EXTENDED=1 RUSTLE_TRACE=1
cd examples/heap
cargo +nightly-2026-11-13 rustle run --locked --offline || test "$?" = 42
cargo +nightly-2026-11-13 rustle run --release --locked --offline || test "$?" = 42
RUSTLE_MODE=daemon cargo +nightly-2026-11-13 rustle run --locked --offline || test "$?" = 42
cargo +nightly-2026-11-13 rustle daemon stop
```

The direct engine accepts a single nonescaping default-allocator buffer per recognized straight-line function. `Box<u8>` and boxed byte arrays support mutation. `Vec<u8>` supports an empty constructor followed by a statically bounded sequence of pushes and constant indices. The compiler reserves the final length once. The address and capacity cannot be observed, and reads require prior initialization. The maximum logical size is 4096 bytes. Each live buffer occupies one page. Allocation failure traps. General allocator hooks, arbitrary dynamic growth and ownership transfers require the hosted engine.
