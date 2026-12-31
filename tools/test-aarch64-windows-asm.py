"""Check the Linux GNU as text importer on Windows ARM64 standalone objects and archives."""
import json
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile

from unicorn import UC_HOOK_CODE, Uc, UC_ARCH_ARM64, UC_MODE_ARM
from unicorn import arm64_const as reg


Runtime = runpy.run_path(str(Path(__file__).with_name("aarch64_coff_runtime.py")))["Runtime"]
parts = runpy.run_path(str(Path(__file__).with_name("aarch64_probe.py")))["coff_parts"]
BASE = runpy.run_path(str(Path(__file__).with_name("probe-bare-asm.py")))["SOURCE"].replace(
    "OP", json.dumps("add {n}, {n}, #4"))
BASE += """
#[rustc_builtin_macro] macro_rules! naked_asm { () => {} }
#[unsafe(no_mangle)]
#[unsafe(naked)]
pub extern "C" fn naked_add(_: u64) -> u64 {
    naked_asm!("add x0, x0, #9", "ret");
}
#[unsafe(no_mangle)]
#[unsafe(naked)]
pub extern "C" fn naked_sub(_: u64) -> u64 {
    naked_asm!("sub x0, x0, #7", "ret");
}
"""
NAKED = {"naked_add": 9, "naked_sub": -7}
HELPER = BASE.partition("#[rustc_builtin_macro]")[0].replace("#![feature(rustc_attrs)]", "") + """
#[unsafe(no_mangle)]
pub extern "C" fn outside(value: u64) -> u64 { value }
"""
WIDE = 0x112233445566778899aabbccddeeff00
BASE += f"\n#[unsafe(no_mangle)] pub static mut wide_global: u128 = {WIDE};\n"
ASM = """
.text
.globl plus
plus:
    stp x29,x30,[sp,#-16]!
    add x0,x0,#17
    bl cold
    ldp x29,x30,[sp],#16
    ret
.globl jump
jump:
    b outside
.local within
within:
    sub x0,x0,#5
    ret
.globl page_addr
page_addr:
    adrp x9, wide_global
    add x0, x9, :lo12:wide_global
    ret
"""
WIDTHS = {1: ("b", "w0"), 2: ("h", "w0"), 4: ("", "w0"), 8: ("", "x0"), 16: ("", "q0")}
PAGES = ["wide_global", "page_addr"]
for size, (suffix, operand) in WIDTHS.items():
    for operation in ("ldr", "str"):
        function = f"page_{operation}{size}"
        PAGES.append(function)
        ASM += f"""
.globl {function}
{function}:
    adrp x9, wide_global
    {operation}{suffix} {operand}, [x9, :lo12:wide_global]
    ret
"""



def check(directory, target):
    members = list(directory.glob("*.o"))
    assert members
    found = {}
    for member in members:
        data = member.read_bytes()
        assert data[:2] == b"\x64\xaa", member
        sections, symbols = parts(data)
        table = int.from_bytes(data[8:12], "little")
        for i, (name, index, value, binding) in symbols.items():
            if index > 0 and name in NAKED:
                # IMAGE_SCN_LNK_COMDAT and the section auxiliary record's
                # IMAGE_COMDAT_SELECT_NODUPLICATES must survive conversion.
                assert value == 0 and binding == 2 and sections[index][1] & 0x1000
                section = ".text" if target.endswith("msvc") else f".text${name}"
                assert symbols[i-2] == (section, index, 0, 3)
                assert data[table + 18*(i-1) + 14] == 1
            if index > 0 and name in ("plus", "within"):
                assert name not in found
                found[name] = binding
    assert found == {"plus": 2, "within": 3}, found
    runtime = Runtime(members, [*PAGES, *NAKED, "plus", "bump", "jump", "cold", "outside"])
    cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    cpu.mem_map(0x10000, 0x800000)
    symbols = {}
    runtime.load(cpu, symbols, [])
    calls = []

    def record(cpu, address, size, symbol):
        calls.append(symbol)

    for symbol in ("cold", "outside"):
        pc = symbols[symbol]
        cpu.hook_add(UC_HOOK_CODE, record, symbol, begin=pc, end=pc)
    for name, delta in (("plus", 17), ("bump", 4), ("jump", 0), *NAKED.items()):
        for value in (0, 5, (1 << 64) - 2):
            sp, stop = 0xe0000, 0x40000
            cpu.reg_write(reg.UC_ARM64_REG_X0, value)
            cpu.reg_write(reg.UC_ARM64_REG_X18, 0x8822)
            cpu.reg_write(reg.UC_ARM64_REG_X19, 0x7711)
            cpu.reg_write(reg.UC_ARM64_REG_LR, stop)
            cpu.reg_write(reg.UC_ARM64_REG_SP, sp)
            calls.clear()
            cpu.emu_start(symbols[name], stop, count=500)
            assert calls == {"plus": ["cold"], "jump": ["outside"]}.get(name, [])
            assert cpu.reg_read(reg.UC_ARM64_REG_PC) == stop
            assert cpu.reg_read(reg.UC_ARM64_REG_SP) == sp
            assert cpu.reg_read(reg.UC_ARM64_REG_X18) == 0x8822
            assert cpu.reg_read(reg.UC_ARM64_REG_X19) == 0x7711
            assert cpu.reg_read(reg.UC_ARM64_REG_X0) == (value + delta) % (1 << 64)


    def invoke(function):
        cpu.reg_write(reg.UC_ARM64_REG_LR, stop)
        cpu.emu_start(symbols[function], stop, count=50)
        assert cpu.reg_read(reg.UC_ARM64_REG_PC) == stop

    address = symbols["wide_global"]
    invoke("page_addr")
    assert cpu.reg_read(reg.UC_ARM64_REG_X0) == address
    assert cpu.mem_read(address, 16) == WIDE.to_bytes(16, "little")
    value = (WIDE + 61).to_bytes(16, "little")
    other = bytes(v ^ 0xff for v in value)
    for size in WIDTHS:
        arg = reg.UC_ARM64_REG_Q0 if size == 16 else reg.UC_ARM64_REG_X0
        cpu.mem_write(address, value)
        cpu.reg_write(arg, 0)
        invoke(f"page_ldr{size}")
        assert cpu.reg_read(arg) == int.from_bytes(value[:size], "little")
        cpu.reg_write(arg, int.from_bytes(other[:size], "little"))
        invoke(f"page_str{size}")
        assert cpu.mem_read(address, 16) == other[:size] + value[size:]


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
                # jump is resolved from a separate object. The BL to cold
                # instead refers to a definition in the original Rust CGU.
                subprocess.run([*flags, "--emit=obj", "-o", "helper.o", "-"], cwd=tmp,
                               input=HELPER, text=True, check=True, timeout=90)
                check(Path(tmp), target)
                print(target, kind, "inline, naked and global text passed")
        with tempfile.TemporaryDirectory() as tmp:
            # A configured driver must retain its assembler prefix.
            missing = Path(tmp) / "missing-gcc"
            result = subprocess.run([*flags, f"-Clinker={missing}", "--emit=obj", "-"],
                                    cwd=tmp, input=BASE.replace("ENTRY", json.dumps(ASM)),
                                    text=True, capture_output=True, timeout=90)
            assert result.returncode and str(Path(tmp) / "missing-as") in result.stderr, result.stderr
            for asm, diagnostic in (
                    (".data\n.byte 3", "cannot import section .data"),
                    (".quad outside", "cannot import relocation"),
                    ("bl cold+4", "requires aligned zero-addend relocations"),
                    ("adrp x9, wide_global+16", "requires aligned zero-addend relocations"),
                    ("adrp x9, unknown_data", "missing Windows ARM64 assembly relocation symbol"),
                    ("bl LIVE", "cannot branch to a data symbol"),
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
