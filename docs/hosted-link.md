# Incremental links for hosted Rust

When only the instructions of existing Quick functions change, the Rustle
daemon can skip the final linker. Cargo still decides which crates to rebuild.
On x86-64 Linux the [portable toolchain](cranelift-cli.md) uses Cranelift
for the remaining code and GCC with GNU ld.bfd for linking. The hosted
compatibility engine uses LLVM and lld.

## Try a source edit

After activating the portable toolchain or completing the
[hosted setup](../README.md#build-and-run), run the following in a trusted
Cargo workspace. Keep the compiler, tools and environment fixed.

```sh
export RUSTLE_MODE=daemon RUSTLE_TRACE=1
mkdir -p target
export RUSTLE_LINK_TRACE="$PWD/target/rustle-links.jsonl"
cargo rustle run
# Edit a leaf function and rerun, or use cargo rustle watch --run.
cargo rustle run
cargo rustle test
RUSTLE_ENGINE=direct cargo rustle daemon stop
unset RUSTLE_MODE RUSTLE_TRACE RUSTLE_LINK_TRACE
```

The daemon shares the direct engine's endpoint. For a private session, set
`RUSTLE_SOCKET` to a socket in a directory owned by you with mode 0700.
Keep the socket and link log outside watched sources. Restart the daemon
after changing Rustle, the adapter, native tools or the host environment.
Use one-shot builds for release artifacts.

## When the linker can be skipped

1. Rustc processes the crate and the plugin checks optimized MIR against
   the [Rust ABI](abi.md). The daemon requests only missing bodies by hash,
   deduplicates them and submits one RSL2 batch to a persistent Quick
   adapter. It returns machine code for the full selection. Clients can
   request one hex string per function to avoid parsing a JSON number per
   byte. Both sides still accept the original integer-array protocol.
   The plugin writes a relocatable ELF object with one 16-byte-aligned text
   section per function and the requested symbol visibility.
2. A cacheable first link runs the local compiler driver. Rustle requests
   a linker dependency file and disables the ELF build ID to avoid stale
   IDs. The daemon checks that every selected function has a unique,
   non-overlapping range with matching bytes and size in the linked image.
   Missing symbols or unsupported layouts prevent reuse. Quick relocations
   are allowed only for absolute 32-bit or 64-bit references written into
   non-allocated `.debug_info` and `.debug_line` sections. Changes to debug
   data or relocation records require a fresh link.
3. On each request the daemon checks the output path, working directory,
   ordered arguments, selected environment, tool identities, dependencies,
   native object contents and Quick object layout. Only Quick function
   bytes are masked for comparison. Changes to code size, other executable
   code or linker inputs require a new link.
4. For ordinary GNU rlibs up to 16 MiB outside the toolchain's `rustlib`
   tree, Rustle checks the symbol index and native members in order.
   Rustc consumes the Rust metadata. The daemon hashes native members
   directly from the archive buffer and copies Quick members before masking
   them. Larger archives and toolchain rlibs use device, inode, size,
   ctime and mtime.

### GNU linker checks

Rustle selects `gcc -fuse-ld=bfd` for Cranelift. The daemon checks that
`gcc` and `ld.bfd` resolve to the system tools on each request. It caches
discovery of compiler helpers, search paths and system libraries, then
checks their identities again before reuse. It also tracks missing search
directories and library candidates that could shadow an earlier resolution.
An ambiguous toolchain override, unfamiliar option or unsupported search
path requests a regular link.

The GNU dependency parser requires the output rule and matching phony rules,
all explicit objects and rlibs, and the expected startup and runtime inputs.
Incomplete dependency data leaves the linked program usable but uncached.
Cargo test harnesses use the same path as binaries. Rustdoc runs doctests
separately against the rebuilt library.

## Publication and cost

The daemon retains up to four images of at most 64 MiB each and 4,096 Quick
entries. For a link hit it patches a private snapshot and publishes a new
file by atomic rename. A running program or an old hard link keeps its
original bytes. Writing through a shared mapping of the published executable
would violate that guarantee.

When supported, a private reflink snapshot allows a copy-on-write update even
after Cargo removes the old output. Otherwise Rustle writes nonzero pages
from the edited snapshot directly to a temporary file. If the set of zero
pages changes, Rustle copies the old nonzero pages and applies the edits
separately to preserve sparse writes. A dense executable may require
copying nearly its entire size for one changed function. In the JSON link
log, `hit` means the final linker was skipped. Compare `changed` and
`patch_bytes` with `copied_bytes` and `cloned_bytes` to see the publication
cost. These are logical byte counts. Actual disk I/O depends on the filesystem.
The separate `rustle-leaves` trace reports sent and reused function bodies.
Cargo may replay diagnostics for fresh targets.

## Verification and timing

Run the cache and publication tests from the repository root.

```sh
PYTHONPATH=tests:. python3 -m unittest test_mixed_cache test_bfd_cache test_daemon
```

[GNU linker tests](../tests/test_bfd_cache.py) link and execute small programs,
including a search-path shadow, an edited rlib and a preserved old hard link.
[Cranelift tests](../tests/test_cranelift_cli.py) also check that a leaf edit
reaches both libtest and doctests, including failure and recovery.

For an end-to-end comparison, use a shell with stock Cargo and rustup on
`PATH` and supply the staged host and product directories explicitly.

```sh
python3 tools/bench-hosted-edits.py --host target/host --portable target/portable --fetch
```

The benchmark warms each mode once, rotates the run order, times from source
write through process exit and checks the output after timing. It compares
stock Cargo, one-shot Rustle and daemon Rustle with separate targets,
incremental compilation enabled and debug info disabled. The workloads change a mask
in a 32-function program and a predicate exercised by a shlex unit test.
A link hit alone does not establish an end-to-end speedup.
