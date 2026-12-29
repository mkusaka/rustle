#!/usr/bin/env python3
"""Backport Fn and AsyncFn ABI eligibility to the staged Ohm compiler."""
from pathlib import Path
import sys


# From rust-lang/rust 8eb778d04094d3af4b26580cab327e0413eb1e02,
# compiler/rustc_abi/src/extern_abi.rs (MIT OR Apache-2.0).
# Both pins have the same variants. Use an exhaustive match so that a
# future ABI addition requires explicit review before enabling Fn shims.
METHOD = """    /// Returns whether safe functions with this ABI implement the `Fn` traits.
    /// `false` only for uncallable or internal ABIs.
    pub fn is_fn_trait_compatible(self) -> bool {
        match self {
            ExternAbi::C { .. }
            | ExternAbi::System { .. }
            | ExternAbi::Rust
            | ExternAbi::RustCold
            | ExternAbi::RustPreserveNone
            | ExternAbi::RustTail
            | ExternAbi::EfiApi
            | ExternAbi::Swift
            | ExternAbi::Aapcs { .. }
            | ExternAbi::CmseNonSecureCall
            | ExternAbi::CmseNonSecureEntry
            | ExternAbi::Cdecl { .. }
            | ExternAbi::Stdcall { .. }
            | ExternAbi::Fastcall { .. }
            | ExternAbi::Thiscall { .. }
            | ExternAbi::Vectorcall { .. }
            | ExternAbi::SysV64 { .. }
            | ExternAbi::Win64 { .. } => true,
            ExternAbi::RustCall
            | ExternAbi::RustInvalid
            | ExternAbi::LlvmIntrinsic
            | ExternAbi::Custom
            | ExternAbi::GpuKernel
            | ExternAbi::PtxKernel
            | ExternAbi::AvrInterrupt
            | ExternAbi::AvrNonBlockingInterrupt
            | ExternAbi::Msp430Interrupt
            | ExternAbi::RiscvInterruptM
            | ExternAbi::RiscvInterruptS
            | ExternAbi::X86Interrupt => false,
        }
    }"""
END = "\n}\n\npub fn all_names() -> Vec<&'static str> {"
OLD = "!self.c_variadic() && self.safety().is_safe() && self.abi() == ExternAbi::Rust"
NEW = "!self.c_variadic() && self.safety().is_safe() && self.abi().is_fn_trait_compatible()"


def patch(root):
    abi = root / "rustc_abi/src/extern_abi.rs"
    ty = root / "rustc_type_ir/src/ty_kind.rs"
    source, types = abi.read_text(), ty.read_text()
    if source.count(END) != 1 or "fn is_fn_trait_compatible" in source or types.count(OLD) != 1:
        raise SystemExit("Unexpected Ohm function ABI eligibility")
    # Leave the original ABI on the callable, including its unwind bit.
    # Safety, variadic and target-feature constraints still apply.
    abi.write_text(source.replace(END, "\n\n" + METHOD + END))
    ty.write_text(types.replace(OLD, NEW))


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: ohm-async.py STAGED_COMPILER_DIR")
    patch(Path(sys.argv[1]))
