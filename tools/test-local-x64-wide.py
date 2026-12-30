"""Run libc-free ELF objects against native SysV x87 and YMM/ZMM callbacks."""
from pathlib import Path
import platform
import subprocess
import sys
import tempfile

TARGETS = (
    "x86_64-unknown-linux-gnu", "x86_64-unknown-freebsd", "x86_64-unknown-netbsd",
    "x86_64-unknown-openbsd", "x86_64-unknown-illumos", "x86_64-unknown-dragonfly",
    "x86_64-pc-solaris", "x86_64-linux-android", "x86_64-unknown-fuchsia",
    "x86_64-unknown-redox", "x86_64-unknown-haiku", "x86_64-unknown-hurd-gnu",
)

SOURCE = """
#![feature(no_core,lang_items,repr_simd,simd_ffi)]
#![allow(internal_features)]
#![no_core]
#[lang = "pointee_sized"] pub trait PointeeSized {}
#[lang = "meta_sized"] pub trait MetaSized: PointeeSized {}
#[lang = "sized"] pub trait Sized: MetaSized {}
#[lang = "copy"] pub trait Copy {}
#[lang = "x87_f80_raw"] struct Raw {}
#[lang = "x87_f80"] pub struct Ext(Raw);
#[cfg(not(wide512))] #[repr(simd)] pub struct Wide([u64;4]);
#[cfg(wide512)] #[repr(simd)] pub struct Wide([u64;8]);
#[unsafe(no_mangle)] pub extern "C" fn echo_ext(d:f64,v:Wide,x:Ext,n:u64) -> Ext {
    x
}
#[unsafe(no_mangle)] pub extern "C" fn echo_wide(n:u64,x:Ext,d:f64,v:Wide) -> Wide {
    v
}
#[unsafe(no_mangle)] pub extern "C" fn send_ext(sink:extern "C" fn(f64,Wide,Ext,u64)->Ext,n:u64,x:Ext,d:f64,v:Wide)->Ext {
    sink(d,v,x,n)
}
#[unsafe(no_mangle)] pub extern "C" fn send_wide(sink:extern "C" fn(u64,Ext,f64,Wide)->Wide,d:f64,v:Wide,x:Ext,n:u64)->Wide {
    sink(n,x,d,v)
}
type Spill = extern "C" fn(
    u64, u64, u64, u64, u64, u64, u64,
    f64, f64, f64, f64, f64, f64, f64,
    Wide, Wide, Ext, u64,
)->Wide;
#[unsafe(no_mangle)] pub extern "C" fn send_spill(
    sink:Spill, a:Wide, b:Wide, x:Ext, d:f64, n:u64,
)->Wide {
    sink(1, 2, 3, 4, 5, 6, 7, d, d, d, d, d, d, d, a, b, x, n)
}
#[unsafe(no_mangle)] pub extern "C" fn read_spill(
    _:u64, _:u64, _:u64, _:u64, _:u64, _:u64, _:u64,
    _:f64, _:f64, _:f64, _:f64, _:f64, _:f64, _:f64,
    _:Wide, b:Wide, _:Ext, _:u64,
)->Wide {
    b
}
"""

DRIVER = """
#include <assert.h>
#include <stdint.h>
#include <string.h>
#ifndef BITS
#define BITS 256
#endif
typedef uint64_t Wide __attribute__((vector_size(BITS/8)));
typedef long double Ext;
extern Ext echo_ext(double,Wide,Ext,uint64_t);
extern Wide echo_wide(uint64_t,Ext,double,Wide);
extern Ext send_ext(Ext (*)(double,Wide,Ext,uint64_t),uint64_t,Ext,double,Wide);
extern Wide send_wide(Wide (*)(uint64_t,Ext,double,Wide),double,Wide,Ext,uint64_t);
static Wide ref;
static void verify(uint64_t n, Ext x, double d, Wide v){
    assert(n == 42);
    assert(x == 0x1.0000000000000002p+0L);
    assert(d == 31.25);
    assert(!memcmp(&v,&ref,sizeof ref));
}
static Ext read_ext(double d, Wide v, Ext x, uint64_t n){
    verify(n,x,d,v);
    return x;
}
static Wide read_wide(uint64_t n, Ext x, double d, Wide v){
    verify(n,x,d,v);
    return v;
}
typedef uint64_t U;
typedef Wide Spill(U,U,U,U,U,U,U,double,double,double,double,double,double,double,Wide,Wide,Ext,U);
extern Wide send_spill(Spill*,Wide,Wide,Ext,double,U);
extern Spill read_spill;
static Wide verify_spill(U a,U b,U c,U d,U e,U f,U g,
                         double h,double i,double j,double k,double l,double m,double y,
                         Wide first, Wide second, Ext x, U n){
    assert(a==1 && b==2 && c==3 && d==4 && e==5 && f==6 && g==7);
    verify(n,x,y,first);
    return second;
}
int main(){
    for (unsigned i=0;i<sizeof(ref)/8;i++) ref[i] = 0x123456789abcdef0ULL+i;
    Ext x = 0x1.0000000000000002p+0L;
    for (int i=0;i<32;i++){
        Wide other = ~ref;
        Wide from_stack = read_spill(1,2,3,4,5,6,7,1,2,3,4,5,6,7,ref,other,x,42);
        assert(!memcmp(&from_stack,&other,sizeof other));
        from_stack = send_spill(verify_spill,ref,other,x,31.25,42);
        assert(!memcmp(&from_stack,&other,sizeof other));
        Ext y = echo_ext(31.25,ref,x,42);
        assert(y == x);
        Wide v = echo_wide(42,x,31.25,ref);
        assert(!memcmp(&v,&ref,sizeof ref));
        y = send_ext(read_ext,42,x,31.25,ref);
        assert(y == x);
        v = send_wide(read_wide,31.25,ref,x,42);
        assert(!memcmp(&v,&ref,sizeof ref));
    }
}
"""


def main(compiler, plugin):
    if (platform.system(), platform.machine()) != ("Linux", "x86_64"):
        raise SystemExit("requires a Linux x86-64 host")
    features = [set(line.split()[2:]) for line in Path("/proc/cpuinfo").read_text().splitlines()
                if line.startswith("flags")]
    if not features or not all("avx2" in f for f in features):
        raise SystemExit("native wide interop requires AVX2")
    widths = [(256, "avx2", [])]
    if all("avx512f" in f for f in features):
        widths.append((512, "avx512f", ["--cfg", "wide512"]))
    with tempfile.TemporaryDirectory() as cwd:
        Path(cwd, "call.rs").write_text(SOURCE)
        Path(cwd, "driver.c").write_text(DRIVER)
        for width, feature, flags in widths:
            subprocess.run(["cc", "-O2", "-m" + feature, "-DBITS=" + str(width),
                            "-c", "driver.c", "-o", "driver.o"], cwd=cwd, check=True, timeout=60)
            for target in TARGETS:
                for engine in ("llvm", plugin):
                    for artifact, emit in (("libcall.rlib", "--emit=link"), ("call.o", "--emit=obj")):
                        Path(cwd, artifact).unlink(missing_ok=True)
                        subprocess.run([compiler, "--target", target, "-Zcodegen-backend=" + engine,
                                        "-Cpanic=abort", "--crate-type=rlib", "-Ctarget-feature=+" + feature,
                                        "-Clinker=cc", *flags, "-O", "-Awarnings", "call.rs",
                                        emit, "-o", artifact], cwd=cwd, check=True, timeout=60)
                        if artifact == "call.o":
                            header = Path(cwd, artifact).read_bytes()[:20]
                            if engine == "llvm":
                                control = header
                            elif header != control:
                                raise AssertionError(f"wrong ELF header for {target}: {header.hex()} != {control.hex()}")
                        subprocess.run(["cc", "driver.o", artifact, "-o", "driver"],
                                       cwd=cwd, check=True, timeout=60)
                        subprocess.run(["./driver"], cwd=cwd, check=True, timeout=10)
            print(f"{len(TARGETS)} x86-64 ELF targets passed {width}-bit and x87 callbacks")


if __name__ == "__main__":
    main(*(str(Path(p).resolve(strict=True)) for p in sys.argv[1:]))
