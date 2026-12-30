"""Execute mixed narrow vector calls on SystemZ with the vector facility."""
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile

base = b"#![feature(repr_simd, simd_ffi, auto_traits)]\n" + runpy.run_path(
    str(Path(__file__).with_name("target-matrix.py")))["SOURCE"].split(b"#[unsafe")[0] + b"""
#[lang="freeze"] unsafe auto trait Freeze {}
#[lang="drop_glue"] unsafe fn drop_glue<T: PointeeSized>(_: &mut T) {}
impl Copy for u8 {}
impl Copy for u16 {}
impl Copy for u32 {}
impl Copy for u64 {}
"""
attr = '#[target_feature(enable="vector")] #[unsafe(no_mangle)] pub unsafe extern "C" fn'


def fixture():
    caller, callee = [base.decode()], [base.decode()]
    start = [".text", ".globl _start", "_start:", "aghi %r15,-160"]
    data = [".section .rodata", ".balign 8"]
    count = 0
    for size in (1, 2, 4, 8, 16):
        name = f"V{size}"
        definition = f"#[repr(simd)] pub struct {name}([u8;{size}]);"
        caller.append(definition)
        callee.append(definition)
        for wrapped in (False, True):
            arg = f"W{size}" if wrapped else name
            if wrapped:
                definition = f"#[repr(C)] pub struct {arg}({name});"
                caller.append(definition)
                callee.append(definition)
            params = ", ".join(f"v{i}: {arg}" for i in range(8))
            tag = f"pick{arg}"
            caller.append(f'unsafe extern "C" {{ fn {tag}(index: u64, {params}) -> {name}; }}')
            arms = ", ".join(f"{i} => v{i}" for i in range(7)) + ", _ => v7"
            result = ".0" if wrapped else ""
            callee.append(f"""{attr} {tag}(index: u64, {params}) -> {name} {{
                (match index {{ {arms} }}){result}
            }}""")
            values = [bytes(range(128 + i * size, 128 + (i + 1) * size)) for i in range(8)]
            args = [f"{name}({list(v)})" for v in values]
            if wrapped:
                args = [f"{arg}({v})" for v in args]
            caller.append(f"""{attr} call{arg}(index: u64) -> u64 {{
                let value = {tag}(index, {", ".join(args)});
                *(&raw const value as *const u{8 * min(size, 8)}) as u64
            }}""")
            for i, value in enumerate(values):
                count += 1
                start.extend([f"lghi %r2,{i}", f"brasl %r14,call{arg}", f"larl %r1,expected{count}",
                              "cg %r2,0(%r1)", f"je ok{count}", f"lghi %r2,{count}",
                              "svc 1", f"ok{count}:"])
                data.append(f"expected{count}: .quad 0x{value[:8].hex()}")
    # Interleave FP and vector registers. The spill sequence is a full
    # vector, a narrow float, another full vector and a stack integer.
    for unit in (caller, callee):
        unit.append("#[repr(simd)] pub struct Full([u8;16]);")
    params = ("index: u64, p: f32, _: V8, q: f64, _: V8, r: f32, _: V8, s: f64, " +
              "_: V8, " * 5 + "a: Full, t: f32, b: Full, " + "_: u64, " * 4 + "tail: u64")
    caller.append(f'unsafe extern "C" {{ fn spills({params}) -> Full; }}')
    callee.append(f"""{attr} spills({params}) -> Full {{
        match p as u32 {{ 11 => {{}}, _ => return Full({list(range(16))}) }}
        match q as u32 {{ 12 => {{}}, _ => return Full({list(range(16))}) }}
        match r as u32 {{ 13 => {{}}, _ => return Full({list(range(16))}) }}
        match s as u32 {{ 14 => {{}}, _ => return Full({list(range(16))}) }}
        match t as u32 {{ 15 => {{}}, _ => return Full({list(range(16))}) }}
        match tail {{ 0xabc => {{}}, _ => return Full({list(range(16))}) }}
        match index {{ 0 => a, _ => b }}
    }}""")
    short = "V8([1,2,3,4,5,6,7,8]), "
    args = "".join(f"{n}.5, {short}" for n in range(11, 15)) + short * 4
    values = [bytes(range(16, 32)), bytes(range(48, 64))]
    args += ", 15.5, ".join(f"Full({list(v)})" for v in values)
    caller.append(f"""{attr} callSpills(index: u64) -> u64 {{
        let value = spills(index, {args}, 1, 2, 3, 4, 0xabc);
        *(&raw const value as *const u64)
    }}""")
    for i, value in enumerate(values):
        count += 1
        start.extend([f"lghi %r2,{i}", "brasl %r14,callSpills", f"larl %r1,expected{count}",
                      "cg %r2,0(%r1)", f"je ok{count}", f"lghi %r2,{count}",
                      "svc 1", f"ok{count}:"])
        data.append(f"expected{count}: .quad 0x{value[:8].hex()}")
    def check(name, expected):
        nonlocal count
        count += 1
        start.extend([f"brasl %r14,{name}", f"larl %r1,expected{count}", "cg %r2,0(%r1)",
                      f"je ok{count}", f"lghi %r2,{count}", "svc 1", f"ok{count}:"])
        data.append(f"expected{count}: .quad 0x{expected.hex()}")

    # A short spilled vector begins at the high end of an eight-byte
    # slot. Follow both short and full register prefixes, without FPRs.
    for size in (1, 2, 4, 8):
        lead = "V8" if size < 4 else "Full"
        prefix = f"_: {lead}, " * 8
        params = f"{prefix} a: V{size}, b: V{size}"
        caller.append(f'unsafe extern "C" {{ fn spills{size}({params}) -> V{size}; }}')
        callee.append(f"{attr} spills{size}({params}) -> V{size} {{ b }}")
        lead_value = list(range(8 if lead == "V8" else 16))
        prefix = f"{lead}({lead_value}), " * 8
        sample = bytes(range(211, 211 + size))
        caller.append(f"""{attr} stack{size}() -> u64 {{
            let value = spills{size}({prefix} V{size}({list(range(size))}), V{size}({list(sample)}));
            *(&raw const value as *const u{size * 8}) as u64
        }}""")
        check(f"stack{size}", sample)

    # Only f0 precedes the first spill. Check that later FP register and
    # stack parameters keep their positions, with a hidden return pointer.
    for unit in (caller, callee):
        unit.append("#[repr(C)] pub struct Record(u64, u64);")
    params = ("first: f32, " + "_: V4, " * 8 +
              "x: V4, a: f64, y: V8, b: f32, c: f64, d: f32, last: V2")
    caller.append(f'unsafe extern "C" {{ fn mixed({params}) -> Record; }}')
    callee.append(f"""{attr} mixed({params}) -> Record {{
        match first as u32 {{ 11 => {{}}, _ => return Record(0,1) }}
        match a as u32 {{ 12 => {{}}, _ => return Record(0,2) }}
        match b as u32 {{ 13 => {{}}, _ => return Record(0,3) }}
        match c as u32 {{ 14 => {{}}, _ => return Record(0,4) }}
        match d as u32 {{ 15 => {{}}, _ => return Record(0,5) }}
        match *(&raw const x as *const u32) {{ 0x11223344 => {{}}, _ => return Record(0,6) }}
        match *(&raw const y as *const u64) {{ 0x0123456789abcdef => {{}}, _ => return Record(0,7) }}
        Record(0, *(&raw const last as *const u16) as u64)
    }}""")
    prefix = "V4([1, 2, 3, 4]), " * 8
    caller.append(f"""{attr} callMixed() -> u64 {{
        mixed(11.5, {prefix} V4([17,34,51,68]), 12.5, V8([1,35,69,103,137,171,205,239]),
              13.5, 14.5, 15.5, V2([215, 238])).1
    }}""")
    check("callMixed", bytes([215, 238]))
    start.extend(["lghi %r2,0", "svc 1"])
    return caller, callee, count, "\n".join(start + data) + "\n"


def main(compiler, plugin):
    caller, callee, count, assembly = fixture()
    with tempfile.TemporaryDirectory() as cwd:
        def run(cmd, **opts):
            return subprocess.run(cmd, cwd=cwd, timeout=60, check=True, **opts)

        run(["s390x-linux-gnu-as", "-o", "start.o", "-"], input=assembly.encode())
        backends = {"llvm": "llvm"}
        if plugin != "--llvm-control":
            backends["candidate"] = str(Path(plugin).resolve(strict=True))
            source = base + f"""
#[repr(simd)] pub struct V([u8; 8]);
unsafe extern "C" {{ fn variadic(x: V, ...) -> V; }}
{attr} call(x: V) -> V {{ variadic(x, 1u32) }}
""".encode()
            result = subprocess.run([compiler, "-Zcodegen-backend=" + backends["candidate"],
                                     "--target=s390x-unknown-linux-gnu", "--crate-type=lib", "-Cpanic=abort",
                                     "--emit=obj", "-o", "unsupported.o", "-"],
                                    cwd=cwd, input=source, capture_output=True, timeout=60)
            assert result.returncode and b"unsupported SystemZ vector stack" in result.stderr
            assert not (Path(cwd) / "unsupported.o").exists()
        for level in ("0", "3"):
            for label, backend in backends.items():
                for role, src in (("caller", caller), ("callee", callee)):
                    run([compiler, "-Zcodegen-backend=" + backend, "--target=s390x-unknown-linux-gnu",
                         "--crate-type=lib", "--crate-name=" + role, "-Cpanic=abort", "-Copt-level=" + level,
                         "-Awarnings", "--emit=obj", "-o", label + role + ".o", "-"],
                        input="\n".join(src).encode())
            for a in backends:
                for b in backends:
                    run(["s390x-linux-gnu-ld", "-o", "probe", "start.o", a + "caller.o", b + "callee.o"])
                    run(["qemu-s390x", "-cpu", "max", "./probe"])
                    print(level, a, b, count, flush=True)


if __name__ == "__main__":
    main(str(Path(sys.argv[1]).resolve(strict=True)), sys.argv[2])
