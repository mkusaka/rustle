# Incremental links for hosted Rust

This opt-in development mode keeps LLVM, the system runtime and normal Cargo dependency tracking. It can skip the final linker when only the machine code in existing Quick functions changes. It works with the native Rustle CLI and pinned x86-64 Linux toolchain. Use a trusted workspace, compiler, linker, local daemon and build directory.

After [setup](../README.md#build-and-run), run the following in a regular Cargo package. Keep the environment and compiler tools fixed for a session.

```sh
export RUSTLE_MODE=daemon RUSTLE_TRACE=1
export RUSTLE_LINK_TRACE="$PWD/target/rustle-links.jsonl"
mkdir -p target
cargo rustle run
# Edit a leaf and rerun, or use cargo rustle watch --run.
cargo rustle run
cargo rustle test
RUSTLE_ENGINE=direct cargo rustle daemon stop
```

Use a private directory for a custom `RUSTLE_SOCKET`. The hosted daemon shares the direct engine's endpoint. Restart after changing Rustle, the adapter, native tools or the host environment. Run `unset RUSTLE_MODE` before using `--release`. Release builds require one-shot code generation. A custom linker, configurations that require the Python planner and unsupported link inputs can disable incremental links.

## Reuse criteria

1. The plugin visits optimized MIR and checks the [Rust ABI](abi.md). It sends the daemon hashes of the eligible function packets. The daemon requests only missing bodies, deduplicates them, and sends one RSL2 batch to a persistent Quick adapter. It returns the machine code for the full selected set. Rustc still runs its frontend and LLVM still processes other codegen units.
2. The first link runs the system compiler driver with lld. Rustle asks for its dependency file and disables the ELF build ID for cacheable images to avoid stale IDs. The daemon verifies each selected symbol's bytes and size in the executable. Unsupported inputs and missing symbols force normal links.
3. The cache compares the output path, ordered arguments, selected environment, tool and dependency file identities, native object bytes, and Quick object layout. For ordinary GNU Rust archives up to 16 MiB outside the sysroot, it checks the symbol index and native members in order. Rust metadata is consumed by rustc. Larger archives and sysroot rlibs use device, inode, size and timestamps. A new relocation, changed code size, different LLVM bytes or a changed dependency requires a full link.
4. On a match the daemon replaces only affected instructions in a private snapshot. Publication always uses an atomic rename. Previously running executables and existing hard links retain their old bytes. Filesystems without reflink support need a sparse copy, which can approach the full executable size. The daemon keeps up to four images of up to 64 MiB each and 4,096 Quick entries. Normal links remain available after cache eviction.

The optional link log records `hit`, the number of changed functions, and logical patch and physical copy counts. A hit skips the linker. A full link can still benefit from cached Quick results. The `rustle-leaves` line records sent and reused bodies. Cargo can replay old compiler diagnostics for fresh targets. The cache is a local development optimization. It assumes stable system search paths, startup objects, tools, filesystem semantics and compiler options. Use the default one-shot route for release artifacts.

[Integration tests](../tests/test_hosted_link.py) exercise direct and cross-crate edits, reverting to a cached body, preservation of old hard links and an LLVM-side edit. [Cache tests](../tests/test_mixed_cache.py) cover native inputs and dependency changes. Run `python3 tools/bench-hosted-edits.py --fetch` to compare source edits against stock Cargo.
