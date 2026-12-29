"""Compare constant 128-bit operations against Python arbitrary precision."""
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

compiler, backend = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
env = dict(os.environ, RUSTC_BOOTSTRAP="1")
mask = (1 << 128) - 1
values = [0, 1, 3, (1 << 64) - 1, (1 << 64) + 15, (1 << 127) - 1,
          1 << 127, (1 << 127) + 1, mask - 6, mask]
functions = {}
checks = []


def probe(name, ty, ops, expected):
    ret = ", ".join([ty] * len(ops))
    functions[name] = f"""
#[unsafe(no_mangle)]
#[inline(never)]
pub fn {name}(x: {ty}) -> ({ret}) {{
    ({", ".join(ops)})
}}
"""
    cases = ", ".join(f"({x}{ty}, ({a}{ty}, {b}{ty}))" for x, (a, b) in expected)
    checks.append(f"""
    for (x, want) in [{cases}] {{
        assert_eq!({name}(std::hint::black_box(x)), want, "{name}");
    }}
""")


for count in (0, 1, 31, 63, 64, 65, 95, 126, 127):
    for ty in ("u128", "i128"):
        signed = ty == "i128"

        def wrap(x):
            x &= mask
            return x - (1 << 128) if signed and x >> 127 else x

        inputs = [wrap(x) for x in values]
        probe(f"shift_{ty}_{count}", ty, (f"x << {count}u32", f"x >> {count}u8"),
              [(x, (wrap(x << count), x >> count)) for x in inputs])
        if not count:
            continue
        d = 1 << count
        divisors = [-d] if signed and count == 127 else [d, -d] if signed else [d]
        for div in divisors:
            expected = []
            for x in inputs:
                q = abs(x) // abs(div)
                if (x < 0) != (div < 0):
                    q = -q
                expected.append((x, (q, x - q * div)))
            label = "neg" if div < 0 else "pos"
            probe(f"div_{ty}_{label}_{count}", ty, (f"x / ({div}{ty})", f"x % ({div}{ty})"),
                  expected)

source = "".join(functions.values()) + "fn main() {\n" + "".join(checks) + "}\n"
with tempfile.TemporaryDirectory() as tmp:
    for opt in ("0", "3"):
        subprocess.run([compiler, f"-Zcodegen-backend={backend}", "--edition=2024",
                        "-Clinker=gcc", "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd",
                        "-Ccodegen-units=1", f"-Copt-level={opt}", "-Coverflow-checks=yes",
                        "--emit=obj=probe.o,link=probe", "-"], cwd=tmp, env=env,
                       text=True, input=source, check=True)
        subprocess.run(["./probe"], cwd=tmp, env=env, check=True, timeout=30)
    dump = subprocess.check_output(["objdump", "-dr", "-Mintel", "probe.o"], cwd=tmp, text=True)
    for name in functions:
        body = dump.partition(f"<{name}>:")[2].partition("\n\n")[0]
        if not body or re.search(r"__(?:u?div|u?mod)ti3|\b(?:shr|sar|shl|shrd|shld)\s+[^\n]*,cl\b",
                                 body):
            raise SystemExit(f"Expected fixed-count instructions in {name}")
