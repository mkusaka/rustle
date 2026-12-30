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
static _Alignas(64) uint64_t data[8] = {11,22,33,44,55,66,77,88};
"""]
    tests = []
    pointer_vectors = ((32, "avx"), (64, "avx512f")) if windows else ()
    for width, feature in pointer_vectors:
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
    # Vectors of 128-bit integers become independent words and a hidden
    # result pointer. Check both register and stack arguments, and compare
    # only logical lanes, since three-lane vectors have trailing padding.
    # Binary128 has pointer arguments on Win64, individual XMM
    # registers on SysV, and a different vectorcall return convention.
    for kind, count in ((k, n) for k in ("I", "F") for n in (2, 3, 4)):
        feature = "avx" if count == 2 else "avx512f"
        element = "f128" if kind == "F" else ("i128" if count == 3 else "u128")
        src.append(f"#[repr(simd)] pub struct {kind}{count}([{element};{count}]); impl Copy for {kind}{count} {{}}")
        abis = ("C", "win64") if kind == "F" and count > 2 else ("C", "win64", "vectorcall")
        for abi in abis:
            for position in (0, 5):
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
            if int(suffix) != (32 if ty in ("I2", "F2") else 64) + 8 * int(position):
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


def check_guards(compiler, plugin, target):
    for abi, element, count, signature in (
        ("C", "u8", 32, "(x:*const V) -> V { unsafe { *x } }"),
        ("vectorcall", "u8", 32, "(x:V) {}"),
        ("vectorcall", "f128", 3, "(x:*const V) -> V { unsafe { *x } }"),
    ):
        feature = "avx512f" if element == "f128" else "avx"
        source = f"""#![feature(repr_simd,abi_vectorcall,f128)]
{h["SOURCE"].decode()}
#[repr(simd)] pub struct V([{element}; {count}]);
impl Copy for V {{}}
#[unsafe(no_mangle)] #[target_feature(enable="{feature}")]
pub unsafe extern "{abi}" fn read_guard{signature}
"""
        with tempfile.TemporaryDirectory() as directory:
            cmd = [compiler, "--target", target, "--crate-type=lib", "--emit=obj",
                   "-Cpanic=abort", "-Awarnings", "-o", "guard.o", "-"]
            subprocess.run([*cmd, "-Zcodegen-backend=llvm"], input=source, text=True,
                           cwd=directory, timeout=60, check=True)
            result = subprocess.run([*cmd, "-Zcodegen-backend=" + plugin], input=source,
                                    text=True, cwd=directory, capture_output=True, timeout=60)
            error = ("vectorcall binary128 results require" if element == "f128"
                     else "wide SIMD by-value ABI requires")
            if not result.returncode or error not in result.stderr:
                raise AssertionError((abi, element, signature))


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
    check_guards(compiler, plugin, "x86_64-pc-windows-msvc")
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
    main(*(str(Path(p).resolve(strict=True)) for p in sys.argv[1:]))
