# Assembly on x86-64 Linux

The [staged Cranelift backend](host.md) uses GNU `as` for Rust assembly.
These checks cover ahead-of-time builds for `x86_64-unknown-linux-gnu`.
A stock Cranelift component does not include the adjustments in
[stage-clif.py](../tools/stage-clif.py).

## How assembly reaches the executable

For `asm!`, Cranelift calls a generated SysV wrapper with a pointer to the
input and output slots. The wrapper loads the selected registers, executes
the template and stores its results. An assembly label branches to an exit
that records the MIR successor. The caller dispatches to that block after
the wrapper returns. `global_asm!` and `naked_asm!` are emitted as assembly
directly, without this wrapper.

GNU `as` produces a separate object for each codegen unit that needs it.
When one side references a private definition on the other side, Rustle
can create a hidden alias specific to that unit. This preserves the address
of the original function and allows another unit to reuse a local name.
Local assembly definitions referenced by Rust must be in the same codegen
unit. Ambiguous section names prevent creation of a reverse alias.

With `--emit=obj`, Rustle uses `ld.bfd -r` to combine a unit's Rust and
assembly objects. Cargo links can keep the objects separate. The build
requires GNU binutils, including `objcopy`, and a GCC linker driver.

## What the tests exercise

| Area | Coverage |
| --- | --- |
| [Symbol linkage](../tools/test-asm-symbols.py) | Inline and global references, naked tail jumps, cross-crate function addresses, quoted names and collisions with private symbols |
| [Object emission](../tools/test-emit-obj.py) | Linking a standalone object from C, quoted data, Intel and AT&T syntax, stack alignment and callee-saved registers |
| [Labels](../tools/test-asm-labels.rs) | Fallthrough, indirect branches and multiple exits with `noreturn` |
| [Register allocation](../tools/test-asm-pressure.rs) | Mixed `reg`, `reg_byte` and `reg_abcd` constraints, including high bytes that cannot be encoded with a REX prefix |
| [SysV calls](../tools/test-asm-rbx.rs) | Four simultaneous `reg_abcd` inputs and outputs, branches, nested calls and caller register preservation |
| [Vectors](../tools/test-asm-wide.rs) and [masks](../tools/test-asm-masks.rs) | Wrapped XMM outputs, YMM and ZMM bit patterns, and 8-, 16-, 32- and 64-bit mask transfers |
| [Unwinding](../tools/test-asm-unwind.rs) and [mixed C frames](../tools/ffi-varargs/nested.rs) | Normal return, panic payloads, `noreturn`, Rust destructors and GCC cleanup handlers in reverse call order |

## Reproduce

After building the host and portable tools, run from the repository root.

```bash
host=target/host
target=x86_64-unknown-linux-gnu
LD_LIBRARY_PATH="$host/lib:$host/lib/rustlib/$target/lib" \
    python3 tools/verify-clif.py "$host/bin/rustc" \
    "$host/lib/rustlib/$target/codegen-backends/"librustc_codegen_cranelift-*.so
python3 tools/test-asm-symbols.py --host "$host" --portable target/portable
```

The direct probes compile at optimization levels 0 and 3. The Cargo probe
uses dev and release profiles. Hardware-specific tests check CPU features
before running the affected instructions. A pass on a machine without
AVX-512 only confirms compilation of those paths.

## Standalone GNU assembly on Linux x86-64

With the staged compiler, request a single assembly file for a library.

```sh
cargo rustle rustc --lib -- -Ccodegen-units=1 --emit=asm=library.s
as --64 library.s -o library.o
```

Cranelift supplies encoded instructions. The listing represents them as
GNU assembler byte directives with symbols and explicit relocations.
An Intel-syntax disassembly from GNU objdump appears in comments for
inspection. Editing the comments has no effect on the machine code.
The listing stands alone after the original object is deleted.
Unrecognized section flags, symbol kinds and relocation types produce
a diagnostic. Check the round trip with `tools/test-emit-obj.py`.

## Limits

- Explicit `rbx` operands remain subject to rustc's restriction. An implicit
  `reg_abcd` constraint can use RBX when the other three registers are busy.
  Register allocation can still reject a template if it cannot find a
  valid assignment. Exact register choices and generated code can differ
  across backends.
- Wide assembly transfers copy words through memory. This does not establish
  support for every vector intrinsic or every SIMD calling convention.
- `options(may_unwind)` requires the nightly `asm_unwind` feature and a
  backend built with unwinding enabled. The wrapper emits DWARF frame
  information and connects the call to the MIR cleanup edge. The template
  remains responsible for ABI-correct calls and stack discipline.
- The checks cover selected GNU assembler syntax and ELF linkage cases.
  They do not cover every LLVM assembler extension, JIT execution, other
  platforms or every possible combination of constraints.

## AArch64 GNU/Linux checks

The AArch64 wrapper for `options(may_unwind)` uses x29 as its frame
pointer and reserves 160 bytes for x29, x30, x19 through x28 and the
low 64 bits of v8 through v15. The DWARF entries describe the saved
values even when a panic bypasses the ordinary loads at function exit.
The [unwind fixture](../tools/test-asm-unwind.rs) exercises a callback
that returns normally, a repeated panic and a non-returning call.

[The ARM64 host probe](../tools/test-aarch64-host-asm.py) cross-compiles
from x86-64 Linux. It checks GNU assembly, private symbol operands, and
the standalone object produced by `--emit=obj,link`. It uses the AArch64
GNU assembler, objcopy and linker, then executes the result with QEMU.
See [the host setup](host.md#build-the-cranelift-plugin-on-an-aarch64-host)
for the native plugin check.

## RV64 GNU/Linux checks

The RV64 Linux wrapper for `options(may_unwind)` uses a 208-byte frame.
It saves the return address, s0 through s11 and fs0 through fs11.
The canonical frame address stays in s0 across the user template.
This path requires the D extension on the RV64GC GNU or musl target.
The GNU test exercises normal returns, Rust cleanup during unwinding
and a non-returning call. It clobbers integer and floating-point registers.

```sh
for opt in 0 3; do
    rustc --target riscv64gc-unknown-linux-gnu -Clinker=riscv64-linux-gnu-gcc \
        -Clink-arg=-fuse-ld=bfd -Copt-level="$opt" -Zcodegen-backend="$plugin" \
        tools/test-asm-unwind.rs -o probe
    qemu-riscv64 -L /usr/riscv64-linux-gnu ./probe
done
```
