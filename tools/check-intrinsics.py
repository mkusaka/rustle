#!/usr/bin/env python3
"""Make missing LLVM intrinsic emulation a compile error in staged cg_clif."""
import argparse
from pathlib import Path
import re


def patch(root):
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


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="staged rustc_codegen_cranelift directory")
    patch(parser.parse_args().source)
