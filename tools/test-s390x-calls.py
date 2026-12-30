"""Execute mixed s390x Linux ABI calls with GNU binutils and qemu-s390x."""
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile

SOURCE = runpy.run_path(str(Path(__file__).with_name("target-matrix.py")))["SOURCE"].split(b"#[unsafe")[0]


def fixture():
    caller, callee = [SOURCE.decode()], [SOURCE.decode()]
    asm = [".text", ".globl _start", "_start:", "aghi %r15,-160"]
    types = ["u64", "f64"] * 7
    args = ",".join(f"a{i}:{t}" for i, t in enumerate(types))
    values = ",".join(str(i+17) + (".0" if t == "f64" else "") for i, t in enumerate(types))
    for i, ty in enumerate(types):
        caller.append(f"""
unsafe extern "C" {{ fn pick{i}({args})->{ty}; }}
#[unsafe(no_mangle)] pub extern "C" fn call{i}()->{ty} {{ unsafe {{pick{i}({values})}} }}
""")
        callee.append(f"""
#[unsafe(no_mangle)] pub extern "C" fn pick{i}({args})->{ty} {{ a{i} }}
""")
    # Verify indirect returns as well as the placement of a struct after
    # register exhaustion. Keep all fields distinct to catch slot swaps.
    for k, fields in enumerate((("u64",), ("f64",), ("u64", "f64"), ("f64", "u64", "f64"))):
        decl = ",".join(f"a{j}:{ty}" for j, ty in enumerate(fields))
        name = f"Record{k}"
        record = f"#[repr(C)] pub struct {name} {{ {decl} }}"
        caller.append(record)
        callee.append(record)
        for count in (0, 6):
            key = f"record{k}_{count}"
            args = "".join(f"g{j}:u64, f{j}:f64," for j in range(count)) + "item:" + name
            prefix = "".join(f"{j+1},{j+1}.0," for j in range(count))
            caller.append(f'unsafe extern "C" {{ fn {key}({args})->{name}; }}')
            callee.append(f'#[unsafe(no_mangle)] pub extern "C" fn {key}({args})->{name} {{ item }}')
            base = len(types)+17
            values = ",".join(f"a{j}:{base+j}" + (".0" if ty == "f64" else "")
                              for j, ty in enumerate(fields))
            for j, ty in enumerate(fields):
                i = len(types)
                types.append(ty)
                caller.append(f"""
#[unsafe(no_mangle)] pub extern "C" fn call{i}()->{ty} {{
    unsafe {{ {key}({prefix}{name}{{{values}}}).a{j} }}
}}
""")
    for i, ty in enumerate(types):
        asm.append(f"brasl %r14,call{i}")
        if ty == "f64":
            asm.extend([f"larl %r1,expected{i}", "cdb %f0,0(%r1)", f"jne fail{i}", f"jo fail{i}"])
        else:
            asm.extend([f"cghi %r2,{i+17}", f"jne fail{i}"])
    asm.extend(["lghi %r2,0", "svc 1"])
    for i in range(len(types)):
        asm.extend([f"fail{i}:", f"lghi %r2,{i+1}", "svc 1"])
    asm.extend([".section .rodata", ".balign 8"])
    for i in range(len(types)):
        asm.append(f"expected{i}: .double {i+17}.0")
    return caller, callee, len(types), "\n".join(asm)+"\n"


def main(compiler, plugin):
    caller, callee, count, start = fixture()
    with tempfile.TemporaryDirectory() as cwd:
        def run(cmd, **opts):
            return subprocess.run(cmd, cwd=cwd, timeout=60, check=True, **opts)

        run(["s390x-linux-gnu-as", "-o", "start.o", "-"], input=start.encode())
        for level in ("0", "3"):
            for label, backend in (("candidate", plugin), ("control", "llvm")):
                for role, src in (("caller", caller), ("callee", callee)):
                    run([compiler, "-Zcodegen-backend="+backend, "--target=s390x-unknown-linux-gnu",
                         "--crate-type=lib", "--crate-name="+role, "-Cpanic=abort", "-Copt-level="+level,
                         "-Awarnings", "--emit=obj", "-o", label+role+".o", "-"],
                        input="\n".join(src).encode())
            for a, b in (("control", "control"), ("candidate", "control"),
                         ("control", "candidate"), ("candidate", "candidate")):
                run(["s390x-linux-gnu-ld", "-o", "probe", "start.o", a+"caller.o", b+"callee.o"])
                run(["qemu-s390x", "./probe"])
                print(level, a, b, count, flush=True)


if __name__ == "__main__":
    main(*(str(Path(p).resolve(strict=True)) for p in sys.argv[1:]))
