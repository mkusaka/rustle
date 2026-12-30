"""Compare direct calls and B-key return signing on the AArch64 PAuth test ABI."""
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile

from elftools.elf.elffile import ELFFile

BASE = runpy.run_path(str(Path(__file__).with_name("target-matrix.py")))["SOURCE"].split(b"#[unsafe")[0]
TARGET = "aarch64-unknown-linux-pauthtest"
ENTRY = b"""
.text
.global _start, callback
_start:
    mov x0, #42
    bl outer
    cmp x0, #42
    cset x0, ne
    mov x8, #93
    svc #0
callback:
    mov x0, #0
    ret
"""


def executable_sections(path):
    with Path(path).open("rb") as stream:
        return [s.data() for s in ELFFile(stream).iter_sections() if s["sh_flags"] & 4]


def check(path):
    with Path(path).open("rb") as stream:
        elf = ELFFile(stream)
        note = elf.get_section_by_name(".note.gnu.property")
        assert note["sh_flags"] & 2
        attrs = elf.get_section_by_name(".ARM.attributes")
        frame = elf.get_section_by_name(".eh_frame").data()
        assert b"zRB\0" in frame or b"zBR\0" in frame
        body = b"".join(s.data() for s in elf.iter_sections() if s["sh_flags"] & 4)
        assert bytes.fromhex("7f2303d5") in body  # pacibsp
        assert bytes.fromhex("ff0f5fd6") in body  # retab
        # A direct imported call must use BL, not an indirect GOT load.
        assert any(rel["r_info_type"] == 283  # R_AARCH64_CALL26
                   for sec in elf.iter_sections() if sec["sh_type"] == "SHT_RELA"
                   for rel in sec.iter_relocations())
        return note.data(), attrs.data()


def main(compiler, plugin):
    with tempfile.TemporaryDirectory() as cwd:
        def run(*args, **kwargs):
            subprocess.run(args, cwd=cwd, check=True, timeout=120, **kwargs)

        run("aarch64-linux-gnu-as", "-o", "entry.o", "-", input=ENTRY)
        for level in ("0", "3"):
            for name, callee in (("outer", "inner"), ("inner", "callback")):
                src = BASE + f"""
impl Copy for u64 {{}}
unsafe extern "C" {{ fn {callee}(x: u64) -> u64; }}
#[unsafe(no_mangle)] pub extern "C" fn {name}(x: u64) -> u64 {{
    unsafe {{ {callee}(x); }}
    x
}}
""".encode()
                for label, engine in (("candidate", plugin), ("control", "llvm")):
                    run(compiler, "-Zcodegen-backend="+engine, "--target="+TARGET,
                        "--crate-name="+name, "--crate-type=lib", "--emit=obj",
                        "-Cpanic=abort", "-Copt-level="+level, "-o", name+label+".o",
                        "-", input=src)
                assert check(Path(cwd, name+"candidate.o")) == check(Path(cwd, name+"control.o"))
                # GNU ld 2.44 fails to merge the PAuth note even on stock
                # objects. Check it above, then use code-identical copies
                # for the freestanding instruction execution test.
                for label in ("candidate", "control"):
                    original = name + label + ".o"
                    copy = "exec-" + original
                    run("aarch64-linux-gnu-objcopy", "-R", ".note.gnu.property", original, copy)
                    assert executable_sections(Path(cwd, original)) == executable_sections(Path(cwd, copy))
            for outer in ("candidate", "control"):
                for inner in ("candidate", "control"):
                    run("aarch64-linux-gnu-ld", "-o", "probe", "entry.o",
                        "exec-outer"+outer+".o", "exec-inner"+inner+".o")
                    run("qemu-aarch64", "-cpu", "max", "./probe")
                    print(level, outer, inner, flush=True)


if __name__ == "__main__":
    main(*(str(Path(p).resolve(strict=True)) for p in sys.argv[1:]))
