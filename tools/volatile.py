"""Preserve volatile accesses when optimizing a staged Cranelift backend."""
from pathlib import Path
import sys

path = Path(sys.argv[1]) / "src/intrinsics/mod.rs"
src = path.read_text()
anchor = "        sym::volatile_copy_memory | sym::volatile_copy_nonoverlapping_memory => {"
if src.count(anchor) != 1 or "Rustle volatile" in src:
    raise SystemExit("Unexpected volatile lowering, check compiler revision")
src = src.replace(anchor, Path(__file__).with_suffix(".rs").read_text() + anchor)
path.write_text(src + "\n" + Path(__file__).with_name("direct-memory.rs").read_text())

path = path.with_name("llvm.rs")
src = path.read_text()
anchor = "    match intrinsic {"
if src.count(anchor) != 1 or '"llvm.mem' in src:
    raise SystemExit("Unexpected memory intrinsic dispatch, check compiler revision")
path.write_text(src.replace(anchor, anchor + """
        "llvm.memcpy.element.unordered.atomic.p0.p0.i32"
        | "llvm.memcpy.element.unordered.atomic.p0.p0.i64"
        | "llvm.memmove.element.unordered.atomic.p0.p0.i32"
        | "llvm.memmove.element.unordered.atomic.p0.p0.i64"
        | "llvm.memset.element.unordered.atomic.p0.i32"
        | "llvm.memset.element.unordered.atomic.p0.i64"
        | "llvm.memcpy.inline.p0.p0.i32" | "llvm.memcpy.inline.p0.p0.i64"
        | "llvm.memset.inline.p0.i32" | "llvm.memset.inline.p0.i64"
        | "llvm.memcpy.p0.p0.i32" | "llvm.memcpy.p0.p0.i64"
        | "llvm.memmove.p0.p0.i32" | "llvm.memmove.p0.p0.i64"
        | "llvm.memset.p0.i32" | "llvm.memset.p0.i64" if rustle_x64(fx) || rustle_arm_memory_target(fx) => {
            rustle_direct_memory(fx, intrinsic, args, ret, span);
        }
"""))
