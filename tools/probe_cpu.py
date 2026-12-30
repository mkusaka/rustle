"""Reset a single-threaded Unicorn ABI probe between independent calls."""
from functools import cache

from unicorn import Uc


@cache
def _machine(arch, mode, base, size):
    cpu = Uc(arch, mode)
    cpu.mem_map(base, size)
    return cpu, cpu.context_save(), bytes(size)


def fresh_cpu(arch, mode, base, size):
    # Only for probes with one fixed mapping and no per-call hooks.
    # The register snapshot omits RAM and translated blocks. Clear both
    # before loading a new caller and receiver at the same addresses.
    cpu, initial, blank = _machine(arch, mode, base, size)
    cpu.context_restore(initial)
    cpu.ctl_remove_cache(base, base + size)
    cpu.mem_write(base, blank)
    return cpu
