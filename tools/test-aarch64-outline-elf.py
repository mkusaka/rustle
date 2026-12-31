"""Run AArch64 outline calls in ELF objects against the GNU runtime ABI."""
from pathlib import Path
import runpy
import struct
import subprocess
import sys
import tempfile

from elftools.elf.elffile import ELFFile
from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM, UC_HOOK_CODE
from unicorn import arm64_const as reg

SOURCE = runpy.run_path(str(Path(__file__).with_name("test-aarch64-cas.py")))["SOURCE"] + b"""
#[rustc_intrinsic]
pub unsafe fn atomic_xadd<T,U,const A:Ordering>(p:*mut T,x:U)->T;
#[unsafe(no_mangle)]
pub unsafe extern "C" fn read_add(p:*mut u64,x:u64)->u64 {
    unsafe { atomic_xadd::<_,_,{Ordering::SeqCst}>(p,x) }
}
"""


def execute(path, lse, *, load=None, shadow=False):
    cpu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    cpu.ctl_set_cpu_model(reg.UC_CPU_ARM64_MAX if lse else reg.UC_CPU_ARM64_A53)
    cpu.mem_map(0x10000, 0x800000)
    if path is None:
        # A COFF runtime loader supplies both the callers and helpers.
        assert load is not None
        symbols = {}
    else:
        with path.open("rb") as file:
            image = ELFFile(file)
            for segment in image.iter_segments():
                if segment["p_type"] == "PT_LOAD":
                    cpu.mem_write(segment["p_vaddr"], segment.data())
            symbols = {sym.name: sym["st_value"] for sym in image.get_section_by_name(".symtab").iter_symbols()}
    if load is not None:
        load(cpu, symbols)
    end, data, stack = 0x20000, 0x30000, 0x50000
    mask = (1 << 64) - 1
    visits = []
    if shadow:
        def at_entry(cpu, address, size, name):
            assert cpu.reg_read(reg.UC_ARM64_REG_X18) == 0x60008
            assert cpu.mem_read(0x60000, 8) == end.to_bytes(8, "little")
            visits.append(name)

        for name in ("__aarch64_ldadd8_acq_rel", "__aarch64_cas16_acq_rel"):
            addr = symbols[name]
            cpu.hook_add(UC_HOOK_CODE, at_entry, name, begin=addr, end=addr)

    def call(name, *args):
        for i, value in enumerate(args):
            cpu.reg_write(reg.UC_ARM64_REG_X0 + i, value & mask)
        cpu.reg_write(reg.UC_ARM64_REG_X18, 0x60000)
        cpu.reg_write(reg.UC_ARM64_REG_SP, stack)
        cpu.reg_write(reg.UC_ARM64_REG_LR, end)
        cpu.emu_start(symbols[name], end, count=3000)
        assert cpu.reg_read(reg.UC_ARM64_REG_PC) == end
        assert cpu.reg_read(reg.UC_ARM64_REG_SP) == stack
        assert cpu.reg_read(reg.UC_ARM64_REG_X18) == 0x60000
        return cpu.reg_read(reg.UC_ARM64_REG_X0) | cpu.reg_read(reg.UC_ARM64_REG_X1) << 64

    if lse:
        call("__rust_enable_lse")
    cpu.mem_write(data, struct.pack("<Q", mask - 1))
    assert call("read_add", data, 7) & mask == mask - 1
    assert cpu.mem_read(data, 8) == struct.pack("<Q", 5)
    initial = 0xfedcba98765432100123456789abcdef
    new = initial ^ ((1 << 128) - 1)
    for diff in (0, 1, 1 << 127):
        cpu.mem_write(data, initial.to_bytes(16, "little"))
        expected = initial ^ diff
        assert call("read_cas", expected, expected >> 64, new, new >> 64, data) == initial
        assert cpu.mem_read(data, 16) == (initial if diff else new).to_bytes(16, "little")
    if shadow:
        assert visits == ["__aarch64_ldadd8_acq_rel"] + ["__aarch64_cas16_acq_rel"] * 3


def main(compiler, plugin, directory):
    syslib = subprocess.check_output([compiler, "--target=aarch64-unknown-linux-gnu",
                                      "--print=target-libdir"], text=True).strip()
    archive, = Path(syslib).glob("libcompiler_builtins-*.rlib")
    for target in ("aarch64-unknown-fuchsia", "aarch64-linux-android", "aarch64-oe-linux-gnu",
                   "aarch64-unknown-freebsd", "aarch64-unknown-openbsd"):
        for engine in ("llvm", plugin):
            obj = directory / "probe.o"
            exe = directory / "probe"
            subprocess.run([compiler, f"-Zcodegen-backend={engine}", "--target", target,
                            "--crate-type=lib", "--edition=2024", "-Cpanic=abort",
                            "--emit=obj", "-o", obj, "-"], input=SOURCE, check=True, timeout=60)
            names = subprocess.check_output(["aarch64-linux-gnu-nm", "-u", obj], text=True).split()
            for symbol in ("__aarch64_cas16_acq_rel", "__aarch64_ldadd8_acq_rel"):
                assert symbol in names, (target, symbol)
            subprocess.run(["aarch64-linux-gnu-ld", "-static", "--gc-sections", "-e", "read_cas",
                            "-u", "read_add", "-u", "__rust_enable_lse", obj, archive, "-o", exe],
                           check=True, timeout=60)
            for lse in (False, True):
                execute(exe, lse, shadow=target.endswith("-fuchsia"))
            print(target, Path(engine).name, "CAS and fetch_add passed both runtime paths")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        main(Path(sys.argv[1]).resolve(strict=True), sys.argv[2], Path(tmp))
