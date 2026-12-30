"""Cross-call wide COFF vector argument probes on an AVX-capable Linux x64 host."""
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile

h = runpy.run_path(str(Path(__file__).with_name("test-x64-aggregate.py")))


def fixtures():
    src = ["#![feature(repr_simd,auto_traits)]", h["SOURCE"].decode(),
           '#[lang="freeze"] pub unsafe auto trait Freeze {}']
    c = ["""#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#define WIN __attribute__((ms_abi))
static _Alignas(64) uint64_t data[8] = {11,22,33,44,55,66,77,88};
"""]
    tests = []
    for width, feature in ((32, "avx"), (64, "avx512f")):
        src.append(f"""
#[repr(simd)] pub struct V{width}([u8;{width}]);
impl Copy for V{width} {{}}
#[repr(C)] struct Last{width} {{ pad:[u8;{width-8}], tail:u64 }}
""")
        for abi in ("C", "win64"):
            for index in (0, 3, 4, 6):
                key = f"{abi}_{width}_{index}"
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
    c.extend(["int main(void) { int count = 0;", *tests,
              'printf("%d wide vector calls passed\\n", count); return count ? 0 : 77; }'])
    return "\n".join(src).encode(), "\n".join(c)


def assembly(engine, code, copies):
    for name, data in code.items():
        yield f".balign 16\n.globl {engine}_{name}\n{engine}_{name}:"
        start = 0
        for end in [*copies.get(name, ()), len(data)]:
            if end <= start:
                raise AssertionError("overlapping COFF relocations")
            yield ".byte " + ",".join(map(str, data[start:end]))
            if end != len(data):
                yield ".long .Lcopy_ptr - . - 4"
            start = end + 4


def check_guards(compiler, plugin, target):
    for abi, element, count, signature in (
        ("C", "u8", 32, "(x:*const V) -> V { unsafe { *x } }"),
        ("vectorcall", "u8", 32, "(x:V) {}"),
        ("C", "u128", 2, "(x:V) {}"),
        ("win64", "f128", 2, "(x:V) {}"),
    ):
        source = f"""#![feature(repr_simd,abi_vectorcall,f128)]
{h["SOURCE"].decode()}
#[repr(simd)] pub struct V([{element}; {count}]);
impl Copy for V {{}}
#[unsafe(no_mangle)] #[target_feature(enable="avx")]
pub unsafe extern "{abi}" fn read_guard{signature}
"""
        with tempfile.TemporaryDirectory() as directory:
            cmd = [compiler, "--target", target, "--crate-type=lib", "--emit=obj",
                   "-Cpanic=abort", "-Awarnings", "-o", "guard.o", "-"]
            subprocess.run([*cmd, "-Zcodegen-backend=llvm"], input=source, text=True,
                           cwd=directory, timeout=60, check=True)
            result = subprocess.run([*cmd, "-Zcodegen-backend=" + plugin], input=source,
                                    text=True, cwd=directory, capture_output=True, timeout=60)
            if not result.returncode or "wide SIMD by-value ABI requires" not in result.stderr:
                raise AssertionError((abi, element, signature))


def main(compiler, plugin):
    check_guards(compiler, plugin, "x86_64-pc-windows-msvc")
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
    main(*(str(Path(p).resolve(strict=True)) for p in sys.argv[1:]))
