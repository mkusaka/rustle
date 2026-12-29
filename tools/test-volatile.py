"""Verify optimized volatile operations by inspecting object code as well as values."""
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

compiler, backend = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
source = Path(__file__).with_suffix(".rs").resolve()
env = dict(os.environ, RUSTC_BOOTSTRAP="1")
with tempfile.TemporaryDirectory() as tmp:
    binary = Path(tmp) / "volatile"
    obj = Path(tmp) / "volatile.o"
    for opt in ("0", "3"):
        subprocess.run(
            [compiler, f"-Zcodegen-backend={backend}", "--edition=2024",
             "-Clinker=gcc", "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd",
             "-Ccodegen-units=1", f"-Copt-level={opt}", f"--emit=obj={obj},link={binary}", source],
            cwd=tmp, env=env, check=True)
        subprocess.run([binary], cwd=tmp, env=env, check=True, timeout=30)
        dump = subprocess.check_output(["objdump", "-dr", "-Mintel", obj], text=True)
        if "__llvm_mem" in dump:
            raise SystemExit("Unexpected runtime helper for atomic transfer")
        for width in ("BYTE", "WORD", "DWORD", "QWORD"):
            body = dump.partition(f"<atomic_{width.lower()}>:")[2].partition("\n\n")[0]
            if ("mfence" not in body or not re.search(rf"\bmov\s+{width} PTR", body)
                    or not re.search(rf"\bmov(?:zx)?\s+\w+,{width} PTR", body)):
                raise SystemExit(f"Missing {width} atomic transfer at opt-level={opt}")
        for label in ("copy", "fill", "large", "volatile"):
            body = dump.partition(f"<direct_inline_{label}>:")[2].partition("\n\n")[0]
            if not body or re.search(r"\bcallq?\s|R_X86_64_(?:PLT32|GOTPCREL)", body):
                raise SystemExit(f"Expected call-free inline {label} at opt-level={opt}")
            if label in ("large", "volatile") and len(body.splitlines()) > 250:
                raise SystemExit("Large inline transfer expanded without a bounded loop")
            if label == "volatile":
                # Pinned x86-64 lowers atomic byte stores to MOV + MFENCE,
                # with no implicit read from the destination.
                if (body.count("mfence") < 4 or re.search(r"\b(?:lock|xchg)\s+.*PTR", body)
                        or len(re.findall(r"\bmovzx\s+\w+,BYTE PTR", body)) < 2
                        or len(re.findall(r"\bmov\s+BYTE PTR", body)) < 4):
                    raise SystemExit(f"Unexpected volatile inline byte accesses at opt-level={opt}")
        if opt == "3":
            # An unused load and a repeated load/store are semantically
            # observable even if ordinary RAM returns the same values.
            for label, expected in (("discard", 1), ("unaligned", 1), ("repeat", 2), ("writes", 2)):
                body = dump.partition(f"<volatile_{label}>:")[2].partition("\n\n")[0]
                calls = len(re.findall(r"\bcallq?\s", body))
                if calls != expected:
                    raise SystemExit(f"volatile_{label} emitted {calls} calls, expected {expected}")
                # The inline-asm wrappers transfer one word between the
                # supplied address and private scratch. No wider access.
                blocks = [block for block in dump.split("\n\n")
                          if f"<volatile_{label}__inline_asm_" in block.split("\n")[0]]
                for block in blocks:
                    if (block.count("eax,DWORD PTR [rsi]") != 1
                            or block.count("DWORD PTR [rdi],eax") != 1):
                        raise SystemExit(f"unexpected volatile_{label} access width")
                if len(blocks) != expected:
                    raise SystemExit(f"missing volatile_{label} access wrappers")
    direct = dump.partition("<volatile_direct>:")[2].partition("\n\n")[0]
    if len(re.findall(r"\bcallq?\s", direct)) != 2:
        raise SystemExit("Repeated volatile memset calls did not survive optimization")
    for name, signature, args, *error in (
        ("llvm.memset.element.unordered.atomic.p0.i32", "p: *mut u8, b: u8, n: u32, w: bool",
         "p, 0, 0, true"),
        ("llvm.memmove.element.unordered.atomic.p0.p0.i64", "p: *mut u8, q: *const u8, n: u64, w: u32",
         "p, p, 0, std::hint::black_box(4)", "requires a constant element size"),
        ("llvm.memset.element.unordered.atomic.p0.i32", "p: *mut u8, b: u8, n: u32, w: u32",
         "p, 0, 0, { let mut w = 4; *std::hint::black_box(&mut w) = 8; w }",
         "requires a constant element size"),
        *(("llvm.memcpy.element.unordered.atomic.p0.p0.i32", "p: *mut u8, q: *const u8, n: u32, w: u32",
           f"p, p, 0, {size}", "requires a constant element size") for size in (0, 3, 16)),
        ("llvm.memcpy.p0.p0.i64", "p: *mut u8, q: *const u8, n: u32, v: bool", "p, p, 0, true"),
        ("llvm.memmove.p0.p0.i32", "p: *mut u8, q: u64, n: u32, v: bool", "p, 0, 0, false"),
        ("llvm.memset.p0.i64", "p: *mut u8, b: u32, n: u64, v: bool", "p, 0, 0, false"),
        ("llvm.memset.p0.i32", "p: *mut u8, b: u8, n: u32, v: bool", "p, 0, 0, std::hint::black_box(true)"),
        ("llvm.memcpy.inline.p0.p0.i64", "p: *mut u8, q: *const u8, n: u64, v: bool",
         "p, p, std::hint::black_box(1), false", "requires a constant length"),
    ):
        expected = error[0] if error else f"invalid signature for {name}"
        probe = f'''
#![feature(link_llvm_intrinsics)]
#![allow(internal_features)]
unsafe extern "llvm-intrinsic" {{
    #[link_name = "{name}"] fn transfer({signature});
}}
fn main() {{
    let p = std::ptr::null_mut();
    unsafe {{ transfer({args}); }}
}}
'''
        result = subprocess.run(
            [compiler, f"-Zcodegen-backend={backend}", "--edition=2024", "-Zmir-opt-level=0",
             "--emit=obj=bad.o", "-"], text=True, input=probe, capture_output=True,
            env=env, cwd=tmp, timeout=60)
        if (result.returncode != 1 or (Path(tmp) / "bad.o").exists()
                or expected not in result.stderr or name not in result.stderr):
            raise SystemExit(f"Missing {name} diagnostic ({expected})")
