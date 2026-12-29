"""Apply the same compiler changes to standalone and host Cranelift builds."""
from pathlib import Path
import subprocess
import sys

for script in (
    "check-intrinsics", "x86-extra", "asm-linkage", "asm-identity", "asm-sysv", "asm-labels", "asm-masks",
    "asm-pressure", "asm-rbx", "asm-wide", "asm-unwind", "eh-personality",
    "varargs", "va-list", "offload-query", "target-features", "atomics", "volatile", "small-fill", "wide-constant",
    "integer-intrinsics", "black-box", "tail-calls", "sysv-stack", "const-pool",
    "codegen-options", "mcount", "emit-obj", "stack-protector", "stack-sizes", "patchable-entry",
    "function-sections", "pair-transmute", "vectorcall", "simd-views", "slice-debug", "cf-return", "jump-tables", "retag", "gnu-as", "return-thunk", "retpoline", "lto", "split-dwarf", "debug-locals", "asm-frame", "native-coverage", "native-pgo",
    "xray-stage", "unwind-tables", "visibility", "odr", "available", "emutls", "debug-profile", "interrupt",
):
    subprocess.run([sys.executable, Path(__file__).with_name(script + ".py"), *sys.argv[1:]],
                   check=True)
