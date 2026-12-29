"""Check machine returns, assembler wrappers, stack helpers and callee cleanup."""
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

compiler, backend = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
env = dict(os.environ, RUSTC_BOOTSTRAP="1", LC_ALL="C")
source = Path(__file__).resolve().with_suffix(".rs")
flags = [compiler, f"-Zcodegen-backend={backend}", "--edition=2024", "-Cpanic=abort",
         "-Ccodegen-units=1", "--emit=obj", "--crate-type=lib", source, "-o", "test.o"]


with tempfile.TemporaryDirectory() as tmp:
    def run(*args):
        return subprocess.check_output(args, cwd=tmp, env=env, text=True, timeout=120)

    # This observer only tests the jump and preserved return ABI. A real
    # deployment supplies its own platform-specific mitigation thunk.
    Path(tmp, "observer.S").write_text("""
.text
.globl __x86_return_thunk
.type __x86_return_thunk,@function
__x86_return_thunk:
    incq seen(%rip)
    ret
.section .note.GNU-stack,"",@progbits
""")
    Path(tmp, "main.c").write_text("""
unsigned long seen;
extern unsigned long leaf(unsigned long), wrapper(unsigned long), via_tail(unsigned long);
int main(void) {
    if (leaf(41) != 42 || wrapper(41) != 42 || !seen) return 1;
    for (unsigned long i = 0; i < 100000; i++)
        if (via_tail(i) != i + 1) return 2;
    return seen < 200002;
}
""")
    for level in (0, 3):
        opt = f"-Copt-level={level}"
        run(*flags, opt, "-Zfunction-return=keep")
        if "__x86_return_thunk" in run("gcc-nm", "-u", "test.o"):
            raise SystemExit("External thunk emitted for unmodified returns")
        for extra in ([], ["-Zstack-protector=all", "-Zpatchable-function-entry=8,2",
                            "-Zallow-partial-mitigations=stack-protector", "-Apartial_stack_protector"]):
            run(*flags, opt, "-Zfunction-return=thunk-extern", *extra)
            asm = run("objdump", "-dr", "test.o")
            if re.search(r"\sretq?(?:\s|$)", asm) or "__x86_return_thunk" not in asm:
                raise SystemExit(f"Incorrect external returns at {opt} {extra}")
            for symbol in ("leaf", "many", "wrapper", "via_tail"):
                body = asm.split(f"<{symbol}>:", 1)[1].split("\n\n", 1)[0]
                if not re.search(r"\bjmp\s+[^\n]+\n\s*\w+: R_X86_64_PLT32\s+__x86_return_thunk", body):
                    raise SystemExit(f"Missing external jump in {symbol} at {opt} {extra}")
            run("gcc", "-fuse-ld=bfd", "test.o", "main.c", "observer.S", "-o", "probe")
            run("./probe")
