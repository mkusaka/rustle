#!/usr/bin/env python3
"""Make missing LLVM intrinsic emulation a compile error in staged cg_clif."""
import argparse
import os
from pathlib import Path
import re
import subprocess
import tempfile


def mulhi(root):
    path = root / "src/intrinsics/llvm_x86.rs"
    text = path.read_text()
    anchor = '        "llvm.x86.sse2.pause"'
    if text.count(anchor) != 1 or '"llvm.x86.sse2.pmulhu.w"' in text:
        raise SystemExit("Unexpected x86 mulhi implementation, check compiler revision")
    code = """
        "llvm.x86.sse2.pmulhu.w" | "llvm.x86.sse2.pmulh.w"
        | "llvm.x86.avx2.pmulhu.w" | "llvm.x86.avx2.pmulh.w"
        | "llvm.x86.avx512.pmulhu.w.512" | "llvm.x86.avx512.pmulh.w.512" => {
            intrinsic_args!(fx, args => (a, b); intrinsic);
            let unsigned = intrinsic.contains(".pmulhu.");
            simd_pair_for_each_lane(fx, a, b, ret, &|fx, _, _, x, y| {
                let (x, y) = if unsigned {
                    (fx.bcx.ins().uextend(types::I32, x), fx.bcx.ins().uextend(types::I32, y))
                } else {
                    (fx.bcx.ins().sextend(types::I32, x), fx.bcx.ins().sextend(types::I32, y))
                };
                let product = fx.bcx.ins().imul(x, y);
                let upper = fx.bcx.ins().ushr_imm_u(product, 16);
                fx.bcx.ins().ireduce(types::I16, upper)
            });
        }
"""
    path.write_text(text.replace(anchor, code + anchor))


def patch(root):
    mulhi(root)
    updates = {}
    for suffix, arch in (("", ""), ("_x86", "x86 "), ("_aarch64", "AArch64 ")):
        path = root / "src" / "intrinsics" / f"llvm{suffix}.rs"
        # Preserve the existing block terminator. rustc discards the result
        # when the diagnostic context reports an error at the end of codegen.
        pattern = (r'\.warn\(format!\(\s*"unsupported ' + arch +
                   r'llvm intrinsic \{\}; replacing with trap",\s*intrinsic\s*\)\);')
        replacement = '.err(format!("unsupported ' + arch + 'llvm intrinsic {}", intrinsic));'
        source = path.read_text()
        patched, count = re.subn(pattern, replacement, source)
        if count != 1 or "replacing with trap" in patched:
            raise SystemExit(f"Unexpected intrinsic fallback in {path.name}, check compiler revision")
        updates[path] = patched
    for path, text in updates.items():
        path.write_text(text)


def verify(compiler, backend):
    with tempfile.TemporaryDirectory() as folder:
        for prefix, arch in (("", ""), ("x86.", "x86 "), ("aarch64.", "AArch64 ")):
            name = f"llvm.{prefix}rustle.missing"
            source = f'''
#![feature(link_llvm_intrinsics)]
#![allow(internal_features)]
unsafe extern "llvm-intrinsic" {{
    #[link_name = "{name}"] fn missing();
}}
fn main() {{ unsafe {{ missing() }} }}
'''
            output = Path(folder) / "probe.o"
            result = subprocess.run(
                [compiler.resolve(strict=True), f"-Zcodegen-backend={backend.resolve(strict=True)}",
                 "--emit=obj", "-o", output, "-"],
                env=dict(os.environ, RUSTC_BOOTSTRAP="1"), cwd=folder,
                capture_output=True, text=True, input=source)
            message = f"error: unsupported {arch}llvm intrinsic {name}"
            if (result.returncode != 1 or output.exists() or message not in result.stderr
                    or "internal compiler error" in result.stderr):
                raise SystemExit(f"Expected a compile error and no object for {name}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("source", type=Path, nargs="?", help="staged rustc_codegen_cranelift directory")
    action.add_argument("--verify", type=Path, nargs=2, metavar=("RUSTC", "BACKEND"),
                        help="check the built backend rejects unknown intrinsics")
    args = parser.parse_args()
    if args.verify:
        verify(*args.verify)
    else:
        patch(args.source)
