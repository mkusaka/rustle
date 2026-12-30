"""Check that repeated ABI probes at a fixed address remain independent."""
from pathlib import Path
import runpy
import unittest


class ProbeReset(unittest.TestCase):
    def test_reuse(self):
        try:
            import unicorn as uc
        except ImportError:
            self.skipTest("requires the optional Unicorn emulator")
        from unicorn.arm64_const import UC_ARM64_REG_X0
        from unicorn.riscv_const import UC_RISCV_REG_A0

        fresh = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/probe_cpu.py"))["fresh_cpu"]
        base, size = 0x10000, 0x40000
        for arch, mode, reg, opcode, shift in (
            (uc.UC_ARCH_ARM64, uc.UC_MODE_ARM, UC_ARM64_REG_X0, 0xd2800000, 5),
            (uc.UC_ARCH_RISCV, uc.UC_MODE_RISCV64, UC_RISCV_REG_A0, 0x513, 20),
        ):
            with self.subTest(arch=arch):
                for n in (1, 42, 7, 1):
                    cpu = fresh(arch, mode, base, size)
                    self.assertEqual(cpu.reg_read(reg), 0)
                    self.assertEqual(cpu.mem_read(base, 4), bytes(4))
                    self.assertEqual(cpu.mem_read(base + size - 4, 4), bytes(4))
                    cpu.mem_write(base, (opcode | (n << shift)).to_bytes(4, "little"))
                    cpu.mem_write(base + size - 4, b"data")
                    cpu.emu_start(base, base + 4, count=1)
                    self.assertEqual(cpu.reg_read(reg), n)
