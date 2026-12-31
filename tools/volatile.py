"""Preserve volatile accesses when optimizing a staged Cranelift backend."""
from pathlib import Path
import sys

path = Path(sys.argv[1]) / "src/intrinsics/mod.rs"
src = path.read_text()
# raw_eq (non-power-of-two arrays) and compare_bytes both use memcmp.
# In compiler-builtins the symbol may resolve to the caller itself.
call = 'let cmp = fx.lib_call("memcmp", params, returns, args)[0];'
if src.count(call) != 2:
    raise SystemExit("Unexpected raw_eq or compare_bytes lowering")
for indent in (16, 12):
    pad = " " * indent
    anchor = "\n" + pad + call
    if src.count(anchor) != 1:
        raise SystemExit("Unexpected memcmp call indentation")
    src = src.replace(anchor, f"""
{pad}let cmp = if fx.pointer_type == types::I64
{pad}    && matches!(fx.tcx.sess.target.arch, rustc_target::spec::Arch::AArch64 | rustc_target::spec::Arch::RiscV64)
{pad}    && fx.tcx.is_compiler_builtins(LOCAL_CRATE)
{pad}{{
{pad}    rustle_builtin_compare(fx, args)
{pad}}} else {{
{pad}    fx.lib_call("memcmp", params, returns, args)[0]
{pad}}};""")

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
