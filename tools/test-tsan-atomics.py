"""Compare gnutsan intrinsics with LLVM using a system TSan runtime."""
from pathlib import Path
import subprocess
import sys
import tempfile

compiler, backend, build = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
core, = build.glob("core/*/out/libcore-*.rmeta")
builtins, = build.glob("compiler_builtins/*/out/libcompiler_builtins-*.rmeta")
source = """
#![no_std]
#![allow(internal_features)]
#![feature(core_intrinsics)]
use core::intrinsics::{*, AtomicOrdering::*};
"""
driver = "#include <stdint.h>\n"
calls = ""
for width in (8, 16, 32, 64):
    source += """
#[unsafe(no_mangle)]
pub unsafe extern "C" fn probeBITS(p: *mut uBITS, out: *mut uBITS) {
    unsafe {
        atomic_store::<_, { Release }, false>(p, 4);
        *out = atomic_load::<_, { Acquire }, false>(p);
        *out.wrapping_add(1) = atomic_xchg::<_, { SeqCst }>(p, 7);
        *out.wrapping_add(2) = atomic_xadd::<_, _, { Relaxed }>(p, 5uBITS);
        *out.wrapping_add(3) = atomic_xsub::<_, _, { Release }>(p, 2uBITS);
        *out.wrapping_add(4) = atomic_and::<_, _, { Acquire }>(p, 7uBITS);
        *out.wrapping_add(5) = atomic_or::<_, _, { AcqRel }>(p, 5uBITS);
        *out.wrapping_add(6) = atomic_xor::<_, _, { SeqCst }>(p, 3uBITS);
        let (old, yes) = atomic_cxchg::<_, { AcqRel }, { Acquire }>(p, 4, 11);
        *out.wrapping_add(7) = old;
        *out.wrapping_add(8) = yes as uBITS;
        let (old, yes) = atomic_cxchgweak::<_, { SeqCst }, { Relaxed }>(p, 4, 13);
        *out.wrapping_add(9) = old;
        *out.wrapping_add(10) = yes as uBITS;
        *out.wrapping_add(11) = atomic_nand::<_, _, { SeqCst }>(p, 3uBITS);
        *out.wrapping_add(12) = atomic_umin::<_, { Acquire }>(p, 7);
        *out.wrapping_add(13) = atomic_umax::<_, { Release }>(p, 12);
        *out.wrapping_add(14) = atomic_min::<_, { Relaxed }>(p as *mut iBITS, -4) as uBITS;
        *out.wrapping_add(15) = atomic_max::<_, { AcqRel }>(p as *mut iBITS, -3) as uBITS;
        *out.wrapping_add(16) = atomic_min::<_, { SeqCst }>(p as *mut iBITS, 2) as uBITS;
        atomic_fence::<{ SeqCst }>();
        atomic_singlethreadfence::<{ Acquire }>();
    }
}
""".replace("BITS", str(width))
    driver += f"extern void probe{width}(uint{width}_t *, uint{width}_t *);\n"
    calls += """
    {
        uintBITS_t n = 0, out[17] = {0};
        const uintBITS_t expected[] = {4,4,7,12,10,2,7,4,1,11,0,11,-4,7,12,-4,-3};
        probeBITS(&n, out);
        for (int i=0; i<17; ++i) if (out[i] != expected[i]) return i+1;
        if (n != (uintBITS_t)-3) return 18;
    }
""".replace("BITS", str(width))

with tempfile.TemporaryDirectory() as tmp:
    Path(tmp, "driver.c").write_text(driver + "int main(void) {" + calls + "return 0;}\n")
    for engine in ("llvm", backend):
        for opt in (0, 3):
            subprocess.run([compiler, f"-Zcodegen-backend={engine}", f"-Copt-level={opt}",
                            "--target=x86_64-unknown-linux-gnutsan", "-Cpanic=abort",
                            "--crate-type=lib", "--edition=2024", "--emit=obj",
                            "--extern", f"core={core}", "--extern", f"compiler_builtins={builtins}",
                            "-o", "probe.o", "-"], input=source.encode(), cwd=tmp,
                           check=True, timeout=120)
            symbols = subprocess.check_output(["nm", "-u", "probe.o"], cwd=tmp).split()
            for width in (8, 16, 32, 64):
                for op in ("store", "load", "exchange", "fetch_add", "compare_exchange_val"):
                    assert f"__tsan_atomic{width}_{op}".encode() in symbols, (width, op)
            subprocess.run(["gcc", "-fno-pie", "-no-pie", "-fsanitize=thread",
                            "probe.o", "driver.c", "-o", "probe"], cwd=tmp, check=True, timeout=60)
            subprocess.run(["./probe"], cwd=tmp, check=True, timeout=30)
            print("LLVM" if engine == "llvm" else "Rustle", opt, "passed")
