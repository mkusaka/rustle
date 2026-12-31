"""Select GNU BFD for standalone Linux and freestanding ELF probes."""
import platform


def gnu_linker(target):
    arch = target.split("-")[0].removesuffix("gc").removesuffix("_be")
    if arch in ("riscv64im", "riscv64imac"):
        arch = "riscv64"
    elif arch == "aarch64v8r":
        arch = "aarch64"
    return "ld.bfd" if platform.machine() == arch else f"{arch}-linux-gnu-ld.bfd"
