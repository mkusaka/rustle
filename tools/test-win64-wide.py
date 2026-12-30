"""Cross-call wide COFF and ELF vector probes on an AVX-capable Linux x64 host."""
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile

h = runpy.run_path(str(Path(__file__).with_name("test-x64-aggregate.py")))


def fixtures(*, windows=True):
    src = ["#![feature(repr_simd,auto_traits,abi_vectorcall,f128)]", h["SOURCE"].decode(),
           '#[lang="freeze"] pub unsafe auto trait Freeze {}']
    c = ["""#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#ifdef SYSV_HOST
#define WIN
#else
#define WIN __attribute__((ms_abi))
#endif
static _Alignas(64) __attribute__((used)) uint64_t data[8] = {11,22,33,44,55,66,77,88};
"""]
    tests = []
    pointer_vectors = ((32, "avx"), (64, "avx512f")) if windows else ()
    for width, feature in pointer_vectors:
        src.append(f"""
#[repr(simd)] pub struct V{width}([u8;{width}]);
impl Copy for V{width} {{}}
#[repr(C)] struct Last{width} {{ pad:[u8;{width-8}], tail:u64 }}
""")
        for abi in ("C", "win64", "vectorcall"):
            positions = (6, 7, 9) if abi == "vectorcall" else (0, 3, 4, 6)
            for index in positions:
                key = f"V{width}_{abi}_{index}" if abi == "vectorcall" else f"{abi}_{width}_{index}"
                names = "".join(f"a{i}:u64," for i in range(index))
                attrs = f'#[unsafe(no_mangle)] #[target_feature(enable="{feature}")]'
                src.append(f"""
{attrs} pub unsafe extern "{abi}" fn read_{key}({names}x:V{width}) -> u64 {{
    unsafe {{ (*(&raw const x as *const Last{width})).tail }}
}}
{attrs} pub unsafe extern "C" fn send_{key}(
    sink:unsafe extern "{abi}" fn({"u64,"*index}V{width})->u64, src:*const V{width}
) -> u64 {{ unsafe {{ sink({"0,"*index}*src) }} }}
""")
                args = "".join(f"uint64_t a{i}," for i in range(index))
                c.append(f"""
typedef uint64_t (WIN *Sink_{key})({args}const uint64_t*);
static WIN uint64_t check_{key}({args}const uint64_t *p) {{
    assert(p != data && (uintptr_t)p % {width} == 0);
    assert(!memcmp(p, data, {width}));
    return p[{width//8-1}];
}}
""")
                for engine in ("llvm", "rustle"):
                    c.append(f"""
extern WIN uint64_t {engine}_read_{key}({args}const uint64_t*);
extern WIN uint64_t {engine}_send_{key}(Sink_{key},const uint64_t*);
""")
                tests.append(f'if (__builtin_cpu_supports("{feature}")) {{')
                for sender in ("llvm", "rustle"):
                    for receiver in ("llvm_read", "rustle_read", "check"):
                        tests.append(f"assert({sender}_send_{key}({receiver}_{key}, data) == data[{width//8-1}]);")
                tests.append("count += 6; }")
    if windows:
        src.insert(0, "#![feature(intrinsics,rustc_attrs)]")
        src.append("""
#[lang="destruct"] pub trait Destruct {}
#[lang = "va_list"]
#[repr(C)] pub struct VaList<'a> { pub stack:*mut u8, pub phantom:[&'a u8;0] }
#[rustc_intrinsic] pub const unsafe fn va_arg<T>(ap:&mut VaList<'_>)->T;
#[rustc_intrinsic] pub unsafe fn volatile_store<T>(dst:*mut T,val:T);
""")
        for width, feature in pointer_vectors:
            lanes = width // 8
            fields = ",".join(f"a{i}:f64" for i in range(lanes))
            src.append(f"#[repr(C,align(64))] pub struct Words{width} {{ {fields} }}")
            for count in (1, 2, 3, 4, 6):
                # A fixed double, then every remaining GPR and the stack.
                key = f"var{width}_{count}"
                params = "".join(f"n{i}:u64," for i in range(count-1))
                args = "0,"*(count-1) + ",".join(f"(*input).a{i}" for i in range(lanes))
                values = "".join(f"volatile_store(&raw mut words.a{i},va_arg(&mut ap));" for i in range(1, lanes))
                fields = ",".join(f"a{i}:0.0" for i in range(lanes))
                src.append(f"""
#[unsafe(no_mangle)] #[target_feature(enable="{feature}")]
pub unsafe extern "C" fn read_{key}({params}a0:f64, mut ap:...) -> V{width} {{
    unsafe {{
        let mut words = Words{width} {{ {fields} }};
        volatile_store(&raw mut words.a0,a0);
        {values}
        *(&raw const words as *const V{width})
    }}
}}
#[unsafe(no_mangle)] #[target_feature(enable="{feature}")]
pub unsafe extern "C" fn send_{key}(
    sink:unsafe extern "C" fn({"u64,"*(count-1)}f64, ...)->V{width},
    input:*const Words{width}, out:*mut V{width}
) {{ unsafe {{ *out = sink({args}) }} }}
""")
                tests.append(f'if (__builtin_cpu_supports("{feature}")) {{ _Alignas(64) uint64_t out[8];')
                for engine in ("llvm", "rustle"):
                    c.append(f"extern void {engine}_read_{key}(void);")
                    c.append(f"extern WIN void {engine}_send_{key}(void (*)(void),const void*,void*);")
                    for receiver in ("llvm", "rustle"):
                        tests.append(f"memset(out,0,sizeof(out)); {engine}_send_{key}({receiver}_read_{key},data,out);")
                        tests.append(f"assert(!memcmp(out,data,{width}));")
                tests.append("count += 4; }")
        # Register positions four and five occupy XMM4/5 and still reserve
        # stack slots. Read two consecutive vector pointers and a sentinel.
        src.append("""
#[repr(C)] pub struct Capture { e:f64, f:f64, x:u64, y:u64, z:u64 }
#[unsafe(no_mangle)] #[target_feature(enable="avx512f")]
pub unsafe extern "vectorcall" fn read_mixed_vectorcall_6(
    a:u64,b:u64,c:u64,d:u64,e:f64,f:f64,x:V32,y:V64,z:u64,out:*mut Capture
) {
    unsafe {
        (*out).e = e;
        (*out).f = f;
        (*out).x = (*(&raw const x as *const Last32)).tail;
        (*out).y = (*(&raw const y as *const Last64)).tail;
        (*out).z = z;
    }
}
#[unsafe(no_mangle)] #[target_feature(enable="avx512f")]
pub unsafe extern "C" fn send_mixed(
    sink:unsafe extern "vectorcall" fn(u64,u64,u64,u64,f64,f64,V32,V64,u64,*mut Capture),
    x:*const V32, y:*const V64, out:*mut Capture
) { unsafe { sink(0,0,0,0,*(&raw const *x as *const f64),*(&raw const *y as *const f64),*x,*y,123,out) } }
""")
        c.append(r"""
static _Alignas(32) uint64_t other[4] = {101,102,103,104};
extern void check_mixed(void);
__asm__(".pushsection .text\ncheck_mixed:\n"
        "movq 56(%rsp), %r10\nmovq 64(%rsp), %r11\nmovq 80(%rsp), %rax\n"
        "testq $31, %r10\njnz 1f\ntestq $63, %r11\njnz 1f\n"
        "cmpq %r10, %r11\nje 1f\n"
        "movq %xmm4, (%rax)\nmovq %xmm5, 8(%rax)\n"
        "movq 24(%r10), %r10\nmovq %r10, 16(%rax)\n"
        "movq 56(%r11), %r11\nmovq %r11, 24(%rax)\n"
        "movq 72(%rsp), %r10\nmovq %r10, 32(%rax)\n"
        "1: ret\n.popsection");
""")
        for engine in ("llvm", "rustle"):
            c.append(f"""
extern void {engine}_read_mixed_vectorcall_6(void);
extern WIN void {engine}_send_mixed(void (*)(void),const void*,const void*,void*);
""")
        tests.append('if (__builtin_cpu_supports("avx512f")) { uint64_t out[5];')
        for sender in ("llvm", "rustle"):
            for reader in ("llvm_read_mixed_vectorcall_6", "rustle_read_mixed_vectorcall_6", "check_mixed"):
                tests.extend([
                    f"memset(out,0,sizeof(out)); {sender}_send_mixed({reader}, other, data, out);",
                    "assert(out[0]==101 && out[1]==11 && out[2]==104 && out[3]==88 && out[4]==123);",
                ])
        tests.append("count += 6; }")
        # Five fixed integer arguments plus a hidden aggregate result
        # leave the same stack offsets as six ordinary integer arguments.
        # Odd vector lanes share the full-width ABI size but have padding.
        src.append("""
#[repr(C)] pub struct Triple { x:u64, y:u64, z:u64 }
#[repr(simd)] pub struct Odd3([u64;3]); impl Copy for Odd3 {}
#[repr(simd)] pub struct Odd7([u64;7]); impl Copy for Odd7 {}
#[repr(C)] struct Last3 { pad:[u64;2], tail:u64 }
#[repr(C)] struct Last7 { pad:[u64;6], tail:u64 }
""")
        for kind, indirect, odd in (("sret", True, False), ("odd", False, True), ("both", True, True)):
            n = 5 if indirect else 6
            key = f"{kind}_vectorcall_{n}"
            named = "".join(f"a{i}:u64," for i in range(n))
            x, y, lx, ly = ("Odd3", "Odd7", 3, 7) if odd else ("V32", "V64", 32, 64)
            result = " -> Triple" if indirect else ""
            dst = "" if indirect else ",out:*mut Triple"
            ptr = "" if indirect else ",*mut Triple"
            write = "" if indirect else "*out = "
            assign, last = ("*out = ", "") if indirect else ("", ",out")
            src.append(f"""
#[unsafe(no_mangle)] #[target_feature(enable="avx512f")]
pub unsafe extern "vectorcall" fn read_{key}({named}x:{x},y:{y},z:u64{dst}){result} {{
    unsafe {{ {write}Triple {{
        x: (*(&raw const x as *const Last{lx})).tail,
        y: (*(&raw const y as *const Last{ly})).tail,
        z,
    }} }}
}}
#[unsafe(no_mangle)] #[target_feature(enable="avx512f")]
pub unsafe extern "C" fn send_{kind}(
    sink:unsafe extern "vectorcall" fn({"u64,"*n}{x},{y},u64{ptr}){result},
    x:*const {x}, y:*const {y}, out:*mut Triple
) {{ unsafe {{ {assign}sink({"0,"*n}*x,*y,123{last}) }} }}
""")
            # The independent reader sees the hidden pointer in RCX and
            # returns it in RAX. Read only the final initialized lane.
            xo, yo = (16, 48) if odd else (24, 56)
            body = [".pushsection .text", f"check_{kind}:",
                    "movq %rcx, %rax" if indirect else "movq 80(%rsp), %rax",
                    "movq 56(%rsp), %r10", "movq 64(%rsp), %r11",
                    "testq $31, %r10", "jnz 1f", "testq $63, %r11", "jnz 1f",
                    f"movq {xo}(%r10), %r10", "movq %r10, (%rax)",
                    f"movq {yo}(%r11), %r11", "movq %r11, 8(%rax)",
                    "movq 72(%rsp), %r10", "movq %r10, 16(%rax)",
                    "1: ret", ".popsection"]
            c.append(f"extern void check_{kind}(void);")
            c.append('__asm__("' + "\\n".join(body) + '");')
            tests.append('if (__builtin_cpu_supports("avx512f")) { uint64_t out[3];')
            for engine in ("llvm", "rustle"):
                c.append(f"""
extern void {engine}_read_{key}(void);
extern WIN void {engine}_send_{kind}(void (*)(void),const void*,const void*,void*);
""")
                for reader in (f"llvm_read_{key}", f"rustle_read_{key}", f"check_{kind}"):
                    tests.extend([
                        f"memset(out,0,sizeof(out)); {engine}_send_{kind}({reader},other,data,out);",
                        f"assert(out[0]==other[{xo//8}] && out[1]==data[{yo//8}] && out[2]==123);",
                    ])
            tests.append("count += 6; }")
        # RCX holds a hidden Capture pointer. Windows C/win64 use stack
        # slots 4/5 for doubles. Vectorcall keeps XMM4/5 but reserves the
        # same stack space, so the first wide pointer is always at RSP+56.
        for abi in ("C", "win64", "vectorcall"):
            key = f"shift_{abi}_5"
            src.append(f"""
#[unsafe(no_mangle)] #[target_feature(enable="avx512f")]
pub unsafe extern "{abi}" fn read_{key}(
    a:u64,b:u64,c:u64,e:f64,f:f64,x:V32,y:V64,z:u64
) -> Capture {{
    unsafe {{ Capture {{
        e, f,
        x: (*(&raw const x as *const Last32)).tail,
        y: (*(&raw const y as *const Last64)).tail,
        z,
    }} }}
}}
#[unsafe(no_mangle)] #[target_feature(enable="avx512f")]
pub unsafe extern "C" fn send_{key}(
    sink:unsafe extern "{abi}" fn(u64,u64,u64,f64,f64,V32,V64,u64)->Capture,
    x:*const V32, y:*const V64, out:*mut Capture
) {{ unsafe {{
    *out = sink(0,0,0,*(&raw const *x as *const f64),*(&raw const *y as *const f64),*x,*y,123)
}} }}
""")
            body = [".pushsection .text", f"check_{key}:", "movq %rcx, %rax"]
            if abi == "vectorcall":
                body.extend(["movq %xmm4, (%rax)", "movq %xmm5, 8(%rax)"])
            else:
                body.extend(["movq 40(%rsp), %r10", "movq %r10, (%rax)",
                             "movq 48(%rsp), %r11", "movq %r11, 8(%rax)"])
            body.extend(["movq 56(%rsp), %r10", "movq 64(%rsp), %r11",
                         "testq $31, %r10", "jnz 1f", "testq $63, %r11", "jnz 1f",
                         "movq 24(%r10), %r10", "movq %r10, 16(%rax)",
                         "movq 56(%r11), %r11", "movq %r11, 24(%rax)",
                         "movq 72(%rsp), %r10", "movq %r10, 32(%rax)",
                         "1: ret", ".popsection"])
            c.append(f"extern void check_{key}(void);")
            c.append('__asm__("' + "\\n".join(body) + '");')
            tests.append('if (__builtin_cpu_supports("avx512f")) { uint64_t out[5];')
            for engine in ("llvm", "rustle"):
                c.append(f"""
extern void {engine}_read_{key}(void);
extern WIN void {engine}_send_{key}(void (*)(void),const void*,const void*,void*);
""")
                for reader in (f"llvm_read_{key}", f"rustle_read_{key}", f"check_{key}"):
                    tests.extend([
                        f"memset(out,0,sizeof(out)); {engine}_send_{key}({reader},other,data,out);",
                        "assert(out[0]==101 && out[1]==11 && out[2]==104 && out[3]==88 && out[4]==123);",
                    ])
            tests.append("count += 6; }")
        # Check each wide register with both compiled receivers and
        # an independent assembly receiver that records all lane bits.
        c.append("_Alignas(64) uint64_t saved_lanes[16];")
        for width, feature in pointer_vectors:
            for index in range(6):
                key = f"register_{width}_{index}"
                read = f"read_V{width}_vectorcall_{index}"
                params = "".join(f"a{i}:u64," for i in range(index))
                src.append(f"""
#[unsafe(no_mangle)] #[target_feature(enable="{feature}")]
pub unsafe extern "vectorcall" fn {read}({params}x:V{width}) -> u64 {{
    unsafe {{ (*(&raw const x as *const Last{width})).tail }}
}}
#[unsafe(no_mangle)] #[target_feature(enable="{feature}")]
pub unsafe extern "C" fn send_{key}(
    sink:unsafe extern "vectorcall" fn({"u64,"*index}V{width})->u64, src:*const V{width}
) -> u64 {{ unsafe {{ sink({"0,"*index}*src) }} }}
""")
                store = "vmovdqu %ymm" if width == 32 else "vmovdqu64 %zmm"
                body = [".pushsection .text", f"check_{key}:",
                        f"{store}{index}, saved_lanes(%rip)",
                        f"movq saved_lanes+{width-8}(%rip), %rax",
                        "vzeroupper", "ret", ".popsection"]
                c.append(f"extern void check_{key}(void);")
                c.append('__asm__("' + "\\n".join(body) + '");')
                tests.append(f'if (__builtin_cpu_supports("{feature}")) {{')
                for engine in ("llvm", "rustle"):
                    c.append(f"extern WIN uint64_t {engine}_send_{key}(void (*)(void),const void*);")
                    tests.extend([
                        "memset(saved_lanes,0,sizeof(saved_lanes));",
                        f"assert({engine}_send_{key}(check_{key},data)==data[{width//8-1}]);",
                        f"assert(!memcmp(saved_lanes,data,{width}));",
                    ])
                    c.append(f"extern void {engine}_{read}(void);")
                    for receiver in ("llvm", "rustle"):
                        tests.append(f"assert({engine}_send_{key}({receiver}_{read},data)==data[{width//8-1}]);")
                tests.append("count += 6; }")
        # The hidden return pointer shifts the two vectors to positions
        # four and five. A public scalar argument follows on the stack.
        src.append("""
#[unsafe(no_mangle)] #[target_feature(enable="avx512f")]
pub unsafe extern "vectorcall" fn read_pair_vectorcall_3(
    a:u64,b:f64,c:u64,x:V32,y:V64,z:u64
) -> Triple { unsafe { Triple {
    x:(*(&raw const x as *const Last32)).tail,
    y:(*(&raw const y as *const Last64)).tail, z,
} } }
#[unsafe(no_mangle)] #[target_feature(enable="avx512f")]
pub unsafe extern "C" fn send_register_mix(
    sink:unsafe extern "vectorcall" fn(u64,f64,u64,V32,V64,u64)->Triple,
    x:*const V32, y:*const V64, out:*mut Triple
) { unsafe {
    *out = sink(0,*(&raw const *x as *const f64),42,*x,*y,123)
} }
""")
        c.append(r"""
extern void check_register_mix(void);
__asm__(".pushsection .text\ncheck_register_mix:\n"
        "vmovdqu %ymm4, saved_lanes(%rip)\n"
        "vmovdqu64 %zmm5, saved_lanes+64(%rip)\n"
        "movq %xmm2, (%rcx)\nmovq %r9, 8(%rcx)\n"
        "movq 56(%rsp), %r10\nmovq %r10, 16(%rcx)\n"
        "movq %rcx, %rax\nvzeroupper\nret\n.popsection");
""")
        tests.append('if (__builtin_cpu_supports("avx512f")) { uint64_t out[3];')
        for engine in ("llvm", "rustle"):
            c.append(f"extern WIN void {engine}_send_register_mix(void (*)(void),const void*,const void*,void*);")
            tests.extend([
                "memset(out,0,sizeof(out)); memset(saved_lanes,0,sizeof(saved_lanes));",
                f"{engine}_send_register_mix(check_register_mix,other,data,out);",
                "assert(out[0]==101 && out[1]==42 && out[2]==123);",
                "assert(!memcmp(saved_lanes,other,32) && !memcmp(saved_lanes+8,data,64));",
            ])
            c.append(f"extern void {engine}_read_pair_vectorcall_3(void);")
            for receiver in ("llvm", "rustle"):
                tests.append(f"{engine}_send_register_mix({receiver}_read_pair_vectorcall_3,other,data,out);")
                tests.append("assert(out[0]==104 && out[1]==88 && out[2]==123);")
        tests.append("count += 6; }")
        # An independent producer returns all bits directly in YMM0/ZMM0.
        for width, feature in pointer_vectors:
            reg = "vmovdqu data(%rip), %ymm0" if width == 32 else "vmovdqu64 data(%rip), %zmm0"
            c.append(f'extern void produce{width}(void);')
            c.append(f'__asm__(".pushsection .text\\nproduce{width}:\\n{reg}\\nret\\n.popsection");')
            for abi in ("C", "win64", "vectorcall"):
                for index in (0, 4, 7):
                    key = f"direct{width}_{abi}_{index}"
                    names = "".join(f"a{i}:u64," for i in range(index))
                    attrs = f'#[unsafe(no_mangle)] #[target_feature(enable="{feature}")]'
                    src.append(f"""
{attrs} pub unsafe extern "{abi}" fn read_{key}({names}x:V{width}) -> V{width} {{ x }}
{attrs} pub unsafe extern "C" fn send_{key}(
    sink:unsafe extern "{abi}" fn({"u64,"*index}V{width})->V{width}, src:*const V{width}, out:*mut V{width}
) {{ unsafe {{ *out = sink({"0,"*index}*src) }} }}
""")
                    tests.append(f'if (__builtin_cpu_supports("{feature}")) {{ _Alignas(64) uint64_t out[8];')
                    for engine in ("llvm", "rustle"):
                        c.append(f"extern void {engine}_read_{key}(void);")
                        c.append(f"extern WIN void {engine}_send_{key}(void (*)(void),const void*,void*);")
                        for reader in (f"llvm_read_{key}", f"rustle_read_{key}", f"produce{width}"):
                            tests.append(f"memset(out,0,sizeof(out)); {engine}_send_{key}({reader},data,out);")
                            tests.append(f"assert(!memcmp(out,data,{width}));")
                    tests.append("count += 6; }")
    # Vectors of 128-bit integers become independent words and a hidden
    # result pointer. Check both register and stack arguments, and compare
    # only logical lanes, since three-lane vectors have trailing padding.
    # Binary128 has pointer arguments on Win64, individual XMM
    # registers on SysV, and a different vectorcall return convention.
    for kind, count in ((k, n) for k in ("I", "F") for n in (2, 3, 4)):
        feature = "avx" if count == 2 else "avx512f"
        element = "f128" if kind == "F" else ("i128" if count == 3 else "u128")
        src.append(f"#[repr(simd)] pub struct {kind}{count}([{element};{count}]); impl Copy for {kind}{count} {{}}")
        if kind == "F":
            # A direct identity call can leave argument registers intact.
            # Produce the result independently, with no vector arguments.
            src.append(f"""
#[unsafe(no_mangle)] #[target_feature(enable="{feature}")]
pub unsafe extern "C" fn send_result{count}(
    sink:unsafe extern "vectorcall" fn()->F{count}, dst:*mut F{count}
) {{ unsafe {{ *dst = sink() }} }}
""")
            c.append(f'extern void provide{count}(void);')
            body = [".pushsection .text", f"provide{count}:"]
            body.extend(f"vmovdqu data+{i*16}(%rip), %xmm{i}" for i in range(count))
            body.extend(["ret", ".popsection"])
            c.append('__asm__("' + "\\n".join(body) + '");')
            for engine in ("llvm", "rustle"):
                c.append(f"extern WIN void {engine}_send_result{count}(void (*)(void), void*);")
                tests.extend([
                    f'if (__builtin_cpu_supports("{feature}")) {{ _Alignas(64) uint64_t out[8] = {{0}};',
                    f"{engine}_send_result{count}(provide{count}, out);",
                    f"assert(!memcmp(out, data, {16*count})); count++; }}",
                ])
        for abi in ("C", "win64", "vectorcall"):
            positions = (0, 2, 3, 5, 6, 7) if kind == "F" and abi == "vectorcall" else (0, 5)
            for position in positions:
                key = f"{kind}{count}_{abi}_{position}"
                named = "".join(f"a{i}:u64," for i in range(position))
                attrs = f'#[unsafe(no_mangle)] #[target_feature(enable="{feature}")]'
                src.append(f"""
{attrs} pub unsafe extern "{abi}" fn read_{key}({named}x:{kind}{count}) -> {kind}{count} {{ x }}
{attrs} pub unsafe extern "C" fn send_{key}(
    sink:unsafe extern "{abi}" fn({"u64,"*position}{kind}{count})->{kind}{count}, src:*const {kind}{count}, dst:*mut {kind}{count}
) {{ unsafe {{ *dst = sink({"0,"*position}*src) }} }}
""")
                for engine in ("llvm", "rustle"):
                    c.append(f"""
extern void {engine}_read_{key}(void);
extern WIN void {engine}_send_{key}(void (*)(void), const void*, void*);
""")
                tests.append(f'if (__builtin_cpu_supports("{feature}")) {{ _Alignas(64) uint64_t out[8];')
                for sender in ("llvm", "rustle"):
                    for receiver in ("llvm", "rustle"):
                        tests.append(f"memset(out, 0, sizeof(out)); {sender}_send_{key}({receiver}_read_{key}, data, out);")
                        tests.append(f"assert(!memcmp(out, data, {16*count}));")
                tests.append("count += 4; }")
    c.extend(["int main(void) { int count = 0;", *tests,
              'printf("%d wide vector calls passed\\n", count); return count ? 0 : 77; }'])
    return "\n".join(src).encode(), "\n".join(c)


def assembly(engine, code, copies):
    for name, data in code.items():
        symbol = name
        if "_vectorcall_" in name and name.startswith("read_"):
            symbol, suffix = name.split("@@")
            _, ty, _, position = symbol.split("_")
            width = 32 if ty in ("I2", "F2", "V32", "direct32") else 64
            if ty in ("mixed", "odd"):
                width = 32 + 64 + 8 + 8
            elif ty in ("sret", "both", "shift", "pair"):
                width = 32 + 64 + 8
            if int(suffix) != width + 8 * int(position):
                raise AssertionError("wrong vectorcall symbol decoration")
        yield f".balign 16\n.globl {engine}_{symbol}\n{engine}_{symbol}:"
        start = 0
        for end in [*copies.get(name, ()), len(data)]:
            if end <= start:
                raise AssertionError("overlapping COFF relocations")
            yield ".byte " + ",".join(map(str, data[start:end]))
            if end != len(data):
                yield ".long .Lcopy_ptr - . - 4"
            start = end + 4


def check_sections(compiler, plugin, target):
    # Short and long COFF section names, multiple symbols in one
    # section, and a split vectorcall entry with a decorated name.
    source = f"""#![feature(repr_simd,abi_vectorcall)]
{h["SOURCE"].decode()}
#[unsafe(no_mangle)] #[unsafe(link_section=".xshort")]
pub extern "C" fn section_one(x:u64) -> u64 {{ x }}
#[unsafe(no_mangle)] #[unsafe(link_section=".text$rustle_long")]
pub extern "C" fn section_two(x:u32) -> u32 {{ x }}
#[unsafe(no_mangle)] #[unsafe(link_section=".text$rustle_long")]
pub extern "C" fn section_three(x:u16) -> u16 {{ x }}
#[cfg(target_arch="x86_64")]
#[repr(simd)] pub struct V([u8;32]);
#[cfg(target_arch="x86_64")]
#[unsafe(no_mangle)] #[target_feature(enable="avx")]
#[unsafe(link_section=".text$rustle_long")]
pub unsafe extern "vectorcall" fn section_vector(x:V) -> V {{ x }}
"""
    root = Path(subprocess.check_output([compiler, "--print", "sysroot"], text=True).strip())
    dump, = (root / "lib/rustlib").glob("*/bin/llvm-objdump")
    expected = {"section_one": ".xshort", "section_two": ".text$rustle_long",
                "section_three": ".text$rustle_long"}
    if target.startswith("x86_64-"):
        expected["section_vector@@32"] = ".text$rustle_long"
    with tempfile.TemporaryDirectory() as directory:
        for backend in ("llvm", plugin):
            cmd = [compiler, "--target", target, "--crate-type=lib", "--emit=obj",
                   "-Zcodegen-backend=" + backend, "-Cpanic=abort", "-Awarnings",
                   "-o", "sections.o", "-"]
            subprocess.run(cmd, input=source, text=True, cwd=directory, check=True, timeout=90)
            out = subprocess.check_output([dump, "-h", "-t", "sections.o"], cwd=directory,
                                          text=True, timeout=30)
            sections = {}
            seen = {}
            for line in out.splitlines():
                fields = line.split()
                if len(fields) > 3 and fields[0].isdigit() and "TEXT" in fields:
                    sections[int(fields[0]) + 1] = fields[1]
                if "(sec " in line and fields[-1] in expected:
                    index = int(line.split("(sec ", 1)[1].split(")", 1)[0])
                    seen[fields[-1]] = sections[index]
            if seen != expected:
                raise AssertionError((target, expected, seen))


def check_linux(compiler, plugin):
    # The same wide integer probes are real ELF objects on Linux. Give
    # each compiler its own symbol namespace and remove vectorcall
    # decoration only from the private aliases used by the test driver.
    src, c = fixtures(windows=False)
    with tempfile.TemporaryDirectory() as directory:
        def run(*cmd, **kwargs):
            return subprocess.run(cmd, cwd=directory, check=True, timeout=90, text=True, **kwargs)

        Path(directory, "driver.c").write_text(c)
        for name, engine in (("llvm", "llvm"), ("rustle", plugin)):
            obj = name + ".o"
            run(compiler, "-Zcodegen-backend=" + engine, "-Zmerge-functions=disabled",
                "-Cpanic=abort", "-O", "-Awarnings", "--crate-type=lib", "--emit=obj",
                "-o", obj, "-", input=src.decode())
            renames = []
            for line in run("nm", "--defined-only", obj, capture_output=True).stdout.splitlines():
                symbol = line.split()[-1]
                if symbol.startswith(("read_", "send_", "rustle_identity")):
                    alias = name + "_" + symbol.partition("@@")[0]
                    renames.append(f"--redefine-sym={symbol}={alias}")
            run("objcopy", *renames, obj)
        run("gcc", "-O2", "-no-pie", "-DSYSV_HOST", "driver.c", "llvm.o", "rustle.o",
            "-o", "probe")
        print("x86_64-unknown-linux-gnu", flush=True)
        run("./probe")


def main(compiler, plugin):
    if plugin != "llvm":
        for target in ("x86_64-pc-windows-msvc", "aarch64-pc-windows-msvc"):
            check_sections(compiler, plugin, target)
    check_linux(compiler, plugin)
    src, c = fixtures()
    root = Path(subprocess.check_output([compiler, "--print", "sysroot"], text=True).strip())
    dump, = (root / "lib/rustlib").glob("*/bin/llvm-objdump")
    # Only the compiler-generated test bodies are used. Provide the one
    # supported external relocation through a native Win64 memcpy routine.
    prefix = """
.section .note.GNU-stack,"",@progbits
.section .rodata
.balign 8
.Lcopy_ptr: .quad .Lcopy
.text
.Lcopy:
    push %rsi
    push %rdi
    mov %rcx, %rax
    mov %rcx, %rdi
    mov %rdx, %rsi
    mov %r8, %rcx
    rep movsb
    pop %rdi
    pop %rsi
    ret
"""
    for target in ("x86_64-pc-windows-msvc", "x86_64-pc-windows-gnu", "x86_64-pc-windows-gnullvm"):
        asm = [prefix]
        for engine, backend in (("llvm", "llvm"), ("rustle", plugin)):
            copies = {}
            code = h["compile_code"](compiler, dump, target, backend, src, win_copies=copies)
            asm.extend(assembly(engine, code, copies))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "driver.c").write_text(c)
            (root / "bodies.s").write_text("\n".join(asm) + "\n")
            subprocess.run(["gcc", "-O2", "-no-pie", "driver.c", "bodies.s", "-o", "probe"],
                           cwd=root, check=True, timeout=60)
            print(target, flush=True)
            subprocess.run(["./probe"], cwd=root, check=True, timeout=30)


if __name__ == "__main__":
    compiler, backend = sys.argv[1:]
    main(str(Path(compiler).resolve(strict=True)),
         "llvm" if backend == "--llvm-control" else str(Path(backend).resolve(strict=True)))
