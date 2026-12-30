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
driver = "#include <stdint.h>\ntypedef unsigned __int128 uint128_t;\n"
calls = ""
for width in (8, 16, 32, 64, 128):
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

source += """
#[unsafe(no_mangle)]
pub unsafe extern "C" fn wide(p: *mut u128, out: *mut u128) {
    unsafe {
        let high = const { (1u128 << 100) | 7 };
        atomic_store::<_, { Release }, false>(p, high);
        *out = atomic_xadd::<_, _, { AcqRel }>(p, const { 1u128 << 80 });
        let (old, won) = atomic_cxchg::<_, { SeqCst }, { Acquire }>(
            p, high | const { 1u128 << 80 }, const { 3u128 << 99 }
        );
        *out.wrapping_add(1) = old;
        *out.wrapping_add(2) = won as u128;
    }
}
#[unsafe(no_mangle)]
pub extern "C" fn to_bits(x: f32) -> u32 { x.to_bits() }
#[unsafe(no_mangle)]
pub unsafe extern "C" fn pointer(slot: *mut *mut u8, base: *mut u8, out: *mut *mut u8) {
    unsafe {
        atomic_store::<_, { Release }, false>(slot, base);
        *out = atomic_xadd::<_, _, { Relaxed }>(slot, 3usize);
        *out.wrapping_add(1) = atomic_xsub::<_, _, { Acquire }>(slot, 1usize);
        *out.wrapping_add(2) = atomic_xchg::<_, { AcqRel }>(slot, base);
        *out.wrapping_add(3) = atomic_load::<_, { SeqCst }, false>(slot);
    }
}
#[unsafe(no_mangle)]
pub unsafe extern "C" fn update(cell: *mut u64, big: *mut u128, n: u64) {
    unsafe {
        atomic_xadd::<_, _, { Relaxed }>(big, const { (1u128 << 80) + 1 });
        atomic_umax::<_, { AcqRel }>(big.wrapping_add(1), (n as u128) | const { 1u128 << 80 });
    }
    unsafe {
        atomic_xadd::<_, _, { Relaxed }>(cell, 1u64);
        atomic_umax::<_, { AcqRel }>(cell.wrapping_add(1), n);
        atomic_umin::<_, { Release }>(cell.wrapping_add(2), n);
    }
}
"""
driver += """
#include <pthread.h>
extern void wide(uint128_t *, uint128_t *);
extern uint32_t to_bits(float);
extern void pointer(uint8_t **, uint8_t *, uint8_t **);
extern void update(uint64_t *, uint128_t *, uint64_t);
static uint128_t big[2];
static uint64_t words[] = {0, 0, UINT64_MAX};
static void *worker(void *arg) {
    uint64_t start = *(uint64_t *)arg;
    for (unsigned i = 0; i < 1024; ++i) update(words, big, start + i);
    return 0;
}
"""
calls += """
    uint128_t word = 0, results[3] = {0};
    wide(&word, results);
    uint128_t high = ((uint128_t)1 << 100) | 7;
    if (word != ((uint128_t)3 << 99) || results[0] != high ||
        results[1] != (high | ((uint128_t)1 << 80)) || results[2] != 1) return 24;
    if (to_bits(-0.0f) != 0x80000000u) return 23;
    uint8_t buf[4], *slot = 0, *history[4] = {0};
    pointer(&slot, buf, history);
    if (slot != buf || history[0] != buf || history[1] != buf + 3 ||
        history[2] != buf + 2 || history[3] != buf) return 19;
    pthread_t threads[4];
    uint64_t bases[] = {1024, 0, 3072, 2048};
    for (int i = 0; i < 4; ++i)
        if (pthread_create(&threads[i], 0, worker, &bases[i])) return 20;
    for (int i = 0; i < 4; ++i)
        if (pthread_join(threads[i], 0)) return 21;
    if (words[0] != 4096 || words[1] != 4095 || words[2] != 0) return 22;
    if (big[0] != (((uint128_t)4096 << 80) | 4096) ||
        big[1] != (((uint128_t)1 << 80) | 4095)) return 25;
"""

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
            for width in (8, 16, 32, 64, 128):
                for op in ("store", "load", "exchange", "fetch_add", "compare_exchange_val"):
                    assert f"__tsan_atomic{width}_{op}".encode() in symbols, (width, op)
            # LLVM can use libatomic for the 128-bit min/max CAS. Rustle
            # must perform the operation through the TSan callback itself.
            if engine != "llvm" and any(sym.startswith(b"__atomic_") for sym in symbols):
                raise RuntimeError("Unexpected uninstrumented atomic library call")
            subprocess.run(["gcc", "-fno-pie", "-no-pie", "-fsanitize=thread", "-pthread",
                            "probe.o", "driver.c", *(["-latomic"] if engine == "llvm" else []),
                            "-o", "probe"], cwd=tmp, check=True, timeout=60)
            subprocess.run(["./probe"], cwd=tmp, check=True, timeout=30)
            print("LLVM" if engine == "llvm" else "Rustle", opt, "passed")
