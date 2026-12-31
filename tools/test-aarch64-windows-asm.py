"""Check the Linux GNU as text importer on Windows ARM64 standalone objects and archives."""
import json
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile

from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
from unicorn import arm64_const as reg


Runtime = runpy.run_path(str(Path(__file__).with_name("aarch64_coff_runtime.py")))["Runtime"]
parts = runpy.run_path(str(Path(__file__).with_name("aarch64_probe.py")))["coff_parts"]
BASE = runpy.run_path(str(Path(__file__).with_name("probe-bare-asm.py")))["SOURCE"].replace(
    "OP", json.dumps("add {n}, {n}, #4"))
ASM = """
.text
.globl plus
plus:
    add x0,x0,#17
    ret
.local within
within:
    sub x0,x0,#5
    ret
"""


def check(directory):
    members = list(directory.glob("*.o"))
    assert members
    found = {}
    for member in members:
        data = member.read_bytes()
        assert data[:2] == b"\x64\xaa", member
        for name, index, _, binding in parts(data)[1].values():
            if index > 0 and name in ("plus", "within"):
                assert name not in found
                found[name] = binding
    assert found == {"plus": 2, "within": 3}, found
    runtime = Runtime(members, ["plus", "bump"])
    cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    cpu.mem_map(0x10000, 0x800000)
    symbols = {}
    runtime.load(cpu, symbols, [])
    for name, delta in (("plus", 17), ("bump", 4)):
        for value in (0, 5, (1 << 64) - 2):
            sp, stop = 0xe0000, 0x40000
            cpu.reg_write(reg.UC_ARM64_REG_X0, value)
            cpu.reg_write(reg.UC_ARM64_REG_X18, 0x8822)
            cpu.reg_write(reg.UC_ARM64_REG_X19, 0x7711)
            cpu.reg_write(reg.UC_ARM64_REG_LR, stop)
            cpu.reg_write(reg.UC_ARM64_REG_SP, sp)
            cpu.emu_start(symbols[name], stop, count=500)
            assert cpu.reg_read(reg.UC_ARM64_REG_PC) == stop
            assert cpu.reg_read(reg.UC_ARM64_REG_SP) == sp
            assert cpu.reg_read(reg.UC_ARM64_REG_X18) == 0x8822
            assert cpu.reg_read(reg.UC_ARM64_REG_X19) == 0x7711
            assert cpu.reg_read(reg.UC_ARM64_REG_X0) == (value + delta) % (1 << 64)


def main(compiler, plugin):
    for target in ("aarch64-pc-windows-msvc", "aarch64-pc-windows-gnullvm"):
        flags = [compiler, f"-Zcodegen-backend={plugin}", "--target", target,
                 "--crate-name=win_asm", "--crate-type=lib", "-Cpanic=abort"]
        for kind, filename in (("obj", "result.o"), ("link", "libresult.rlib")):
            with tempfile.TemporaryDirectory() as tmp:
                subprocess.run([*flags, f"--emit={kind}", "-o", filename, "-"], cwd=tmp,
                               input=BASE.replace("ENTRY", json.dumps(ASM)), text=True,
                               check=True, timeout=90)
                if kind == "link":
                    subprocess.run(["ar", "x", filename], cwd=tmp, check=True, timeout=60)
                check(Path(tmp))
                print(target, kind, "inline and global text passed")
        with tempfile.TemporaryDirectory() as tmp:
            # A configured driver must retain its assembler prefix.
            missing = Path(tmp) / "missing-gcc"
            result = subprocess.run([*flags, f"-Clinker={missing}", "--emit=obj", "-"],
                                    cwd=tmp, input=BASE.replace("ENTRY", json.dumps(ASM)),
                                    text=True, capture_output=True, timeout=90)
            assert result.returncode and str(Path(tmp) / "missing-as") in result.stderr, result.stderr
            for asm, diagnostic in (
                    (".data\n.byte 3", "cannot import section .data"),
                    ("bl outside", "cannot import relocations"),
                    (".cfi_startproc\nret\n.cfi_endproc", "cannot import"),
                    (".p2align 14\nret", "unsupported Windows ARM64 assembly alignment"),
                    (".global inner\n.hidden inner\ninner:\nret", "cannot import symbol inner"),
                    (".weak weak_impl\nweak_impl:\nret", "cannot import symbol weak_impl")):
                obj = Path(tmp) / "rejected.o"
                result = subprocess.run([*flags, "--emit=obj", "-o", obj, "-"], cwd=tmp,
                                        input=BASE.replace("ENTRY", json.dumps(asm)), text=True,
                                        capture_output=True, timeout=90)
                assert result.returncode and diagnostic in result.stderr and not obj.exists(), result.stderr
            print(target, "unsupported sections, relocations and bindings rejected")


if __name__ == "__main__":
    main(*(Path(arg).resolve(strict=True) for arg in sys.argv[1:]))
