"""Use a standalone ABI fixture; preserve rustc's cross-crate ABI checks."""
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

compiler, backend = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
source = Path(__file__).resolve().with_suffix(".rs")
env = dict(os.environ, RUSTC_BOOTSTRAP="1", LC_ALL="C")
flags = [compiler, f"-Zcodegen-backend={backend}", "--edition=2024", "-Cpanic=abort",
         "--emit=obj", "--crate-type=lib", "-Ccodegen-units=1", source, "-o", "probe.o"]

with tempfile.TemporaryDirectory() as tmp:
    def run(*args):
        return subprocess.check_output(args, env=env, cwd=tmp, text=True, timeout=120)

    Path(tmp, "caller.c").write_text("""
#include <stdarg.h>
typedef unsigned long U;
extern U var_helper(U);
U variadic_sum(U n, ...) {
    va_list args;
    va_start(args, n);
    U result = 0;
    for (U i=0; i<n; i++) result += va_arg(args, U);
    va_end(args);
    return result;
}
typedef U (*One)(U);
typedef U (*Many)(U,U,U,U,U,U,U,U);
extern U probe(One,U), many(Many,U), via_tail(U), cases(U);
static U add(U x) { return x + 1; }
One NEXT = add;
static U sum(U a,U b,U c,U d,U e,U f,U g,U h) {
    return a+b+c+d+e+f+g+h;
}
int main(void) {
    if (probe(add,41) != 77 || probe(add,0) != 0 || via_tail(41) != 42) return 1;
    if (many(sum,14) != 88 || many(sum,1) != 1) return 2;
    if (var_helper(14) != 42) return 4;
    U expected[] = {1,3,5,7,4,3,23,55,14};
    for (U i=0; i<9; i++) if (cases(i) != expected[i]) return 3;
    return 0;
}
""")
    Path(tmp, "external.S").write_text("""
.text
.globl __x86_indirect_thunk_r11
.type __x86_indirect_thunk_r11,@function
__x86_indirect_thunk_r11:
    call 2f
1:  pause
    lfence
    jmp 1b
2:  movq %r11, (%rsp)
    ret
.section .note.GNU-stack,"",@progbits
""")
    for level in (0, 3):
        for mode in ("none", "internal", "external"):
            for prefix in (False, True):
                extra = ["-Zindirect-branch-cs-prefix"] if prefix else []
                if mode != "none":
                    extra.append("-Zretpoline" if mode == "internal" else "-Zretpoline-external-thunk")
                run(*flags, f"-Copt-level={level}", *extra)
                asm = run("objdump", "-dr", "probe.o")
                indirect = re.search(r"\b(call|jmp)q?\s+\*", asm)
                if bool(indirect) != (mode == "none"):
                    raise SystemExit(f"Unexpected indirect branch policy at {level} {extra}")
                cs = re.findall(r"\bcs\s+(?:call|jmp)\b", asm)
                transfers = re.findall(r"R_X86_64_PLT32\s+__(?:rustle_retpoline|x86_indirect_thunk)_r11", asm)
                if len(cs) != (len(transfers) if prefix else 0):
                    raise SystemExit(f"Incorrect CS prefixes at {level} {extra}")
                if mode != "none":
                    name = "__rustle_retpoline_r11" if mode == "internal" else "__x86_indirect_thunk_r11"
                    for symbol, op in (("probe", "call"), ("many", "call"), ("via_tail", "jmp")):
                        body = asm.split(f"<{symbol}>:", 1)[1].split("\n\n", 1)[0]
                        if not re.search(rf"\b{op}\s+[^\n]+\n\s*\w+: R_X86_64_PLT32\s+{name}", body):
                            raise SystemExit(f"Missing {op} to {name} in {symbol} at {level}")
                    if mode == "internal":
                        thunk = asm.split(f"<{name}>:", 1)[1].split("\n\n", 1)[0]
                        if not re.search(r"call.*pause.*lfence.*jmp.*mov\s+%r11,\(%rsp\).*ret", thunk, re.S):
                            raise SystemExit("Unexpected internal retpoline")
                    elif name not in run("gcc-nm", "-u", "probe.o"):
                        raise SystemExit("External mode did not import the requested thunk")
                runtime = ["external.S"] if mode == "external" else []
                run("gcc", "-fuse-ld=bfd", "caller.c", "probe.o", *runtime, "-o", "probe")
                run("./probe")

    # A shadow stack would still contain the capture-loop return address.
    conflict = subprocess.run([*flags, "-Zretpoline", "-Zcf-protection=full"], env=env, cwd=tmp,
                              stderr=subprocess.PIPE, text=True, timeout=120)
    if conflict.returncode == 0 or "incompatible with shadow stacks" not in conflict.stderr:
        raise SystemExit("Retpoline and shadow-stack conflict was not diagnosed")

    # The ABI flags must still match across crate boundaries.
    base = [compiler, f"-Zcodegen-backend={backend}", "--edition=2024", "-Cpanic=abort"]
    run(*base, "--crate-name=policy_dep", "--crate-type=rlib", source, "-o", "libpolicy_dep.rlib")
    Path(tmp, "consumer.rs").write_text(
        "#![feature(no_core)]\n#![no_core]\nextern crate policy_dep;\n")
    for flag in ("-Zretpoline", "-Zretpoline-external-thunk", "-Zindirect-branch-cs-prefix"):
        result = subprocess.run([*base, "--crate-type=lib", "--extern=policy_dep=libpolicy_dep.rlib",
                                 "consumer.rs", flag, "--emit=metadata"], env=env, cwd=tmp,
                                stderr=subprocess.PIPE, text=True, timeout=120)
        if result.returncode == 0 or "ABI mismatch" not in result.stderr:
            raise SystemExit(f"Expected an ABI conflict for {flag}: {result.stderr}")
