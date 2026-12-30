"""Select GNU BFD for standalone Linux and freestanding ELF probes."""
import platform


def gnu_linker(target):
    arch = target.split("-")[0].removesuffix("gc").removesuffix("_be")
    return "ld.bfd" if platform.machine() == arch else f"{arch}-linux-gnu-ld.bfd"
