"""Exercise fixed AMD64 aggregates before a mixed variadic suffix in both directions."""
from pathlib import Path
import platform
import runpy
import subprocess
import sys
import tempfile

SOURCE = runpy.run_path(str(Path(__file__).with_name("target-matrix.py")))["SOURCE"]
RUST = '#![feature(intrinsics,rustc_attrs,auto_traits)]\n' + SOURCE.decode() + """
#[lang="destruct"] pub trait Destruct {}
#[lang="freeze"] pub unsafe auto trait Freeze {}
#[lang="va_list"]
#[repr(C)] pub struct VaList<'a> {
    pub gp_offset:i32, pub fp_offset:i32, pub stack:*mut u8, pub save:*mut u8,
    pub phantom:[&'a u8;0],
}
#[rustc_intrinsic] pub const unsafe fn va_arg<T>(ap:&mut VaList<'_>)->T;
#[repr(C)] pub struct Mixed { a:u64, x:f64 }
#[repr(C,align(32))] pub struct Aligned { a:u64, x:f64 }
#[repr(C)] pub struct Record { a:u64, x:f64, b:u64, y:f64, c:u64, z:f64 }
"""
DRIVER = """
#include <stdint.h>
#include <stdarg.h>
#include <assert.h>
typedef uint64_t U;
typedef struct { U a; double x; } Mixed;
typedef struct __attribute__((aligned(32))) { U a; double x; } Aligned;
typedef struct { U a; double x; U b; double y; U c; double z; } Record;
static void verify(Record r) {
    assert(r.a == 41 && r.x == 1.5 && r.b == 42 && r.y == 2.5 && r.c == 43 && r.z == 3.5);
}
"""


def fixture():
    # Record takes a hidden pointer. A mixed aggregate is passed entirely
    # on the stack if either register bank runs out. The other register
    # bank must stay available to subsequent unnamed arguments.
    rs, c, checks = [RUST], [DRIVER], []
    for ty, positions in (
        ("Mixed", ((0, 0), (4, 7), (5, 0), (4, 8), (6, 9))),
        ("Aligned", ((0, 0), (6, 0), (6, 8), (7, 9))),
    ):
        for gp, fp in positions:
            key = f"{ty}_{gp}_{fp}"
            types = ["u64"] * gp + ["f64"] * fp
            named = "".join(f"_a{i}:{t}," for i, t in enumerate(types))
            rust_types = "u64," * gp + "f64," * fp
            rust_args = "n," * gp + "x," * fp
            rs.append(f"""
#[unsafe(no_mangle)] pub unsafe extern "C" fn read_{key}(
    {named}fixed:{ty}, mut ap:...
) -> Record {{
    unsafe {{
        let b:u64 = va_arg(&mut ap);
        let y:f64 = va_arg(&mut ap);
        let c:u64 = va_arg(&mut ap);
        let z:f64 = va_arg(&mut ap);
        Record {{a:fixed.a, x:fixed.x, b,y,c,z}}
    }}
}}
#[unsafe(no_mangle)] pub unsafe extern "C" fn send_{key}(
    sink:unsafe extern "C" fn({rust_types}{ty},...)->Record, n:u64,x:f64,y:f64,z:f64
) -> Record {{
    unsafe {{sink({rust_args}{ty}{{a:n,x}},42u64,y,43u64,z)}}
}}
""")
            params = "".join(f"{t} p{i}," for i, t in enumerate(["U"]*gp + ["double"]*fp))
            c.append(f"""
typedef Record Fn_{key}({params}{ty} fixed,...);
extern Fn_{key} read_{key};
extern Record send_{key}(Fn_{key} *,U,double,double,double);
static Record check_{key}({params}{ty} fixed,...) {{
    va_list ap;
    va_start(ap, fixed);
    U b = va_arg(ap, U);
    double y = va_arg(ap, double);
    U c = va_arg(ap, U);
    double z = va_arg(ap, double);
    va_end(ap);
    return (Record){{fixed.a, fixed.x, b, y, c, z}};
}}
""")
            args = "(U)41," * gp + "1.5," * fp
            checks.extend((
                f"verify(read_{key}({args}({ty}){{41,1.5}},(U)42,2.5,(U)43,3.5));",
                f"verify(send_{key}(check_{key},41,1.5,2.5,3.5));",
            ))
    c.extend(("int main(void) {", *checks, "return 0; }"))
    return "\n".join(rs), "\n".join(c), len(checks)


def main(compiler, plugin):
    if (platform.system(), platform.machine()) != ("Linux", "x86_64"):
        raise SystemExit("requires a Linux x86-64 host")
    source, driver, count = fixture()
    with tempfile.TemporaryDirectory() as cwd:
        def run(*args, **kw):
            subprocess.run(args, cwd=cwd, text=True, check=True, timeout=90, **kw)
        Path(cwd, "driver.c").write_text(driver)
        run("cc", "-std=c11", "-O2", "-Wno-psabi", "-c", "driver.c", "-o", "driver.o")
        for target in ("x86_64-unknown-linux-gnu", "x86_64-unknown-freebsd"):
            for name, backend in (("LLVM", "llvm"), ("Rustle", plugin)):
                run(compiler, "--target", target, "-Zcodegen-backend=" + backend, "-Awarnings",
                    "-Cpanic=abort", "-O", "--crate-type=lib", "--emit=obj", "-o", "abi.o",
                    "-", input=source)
                run("cc", "-no-pie", "driver.o", "abi.o", "-o", "probe")
                run("./probe")
                print(target, name, count, "fixed aggregate variadic calls passed", flush=True)


if __name__ == "__main__":
    main(*(str(Path(p).resolve(strict=True)) for p in sys.argv[1:]))
