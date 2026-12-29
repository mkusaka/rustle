"""Compile-only instruction checks, including hosts with older binutils."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

compiler, backend = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
tools = Path(__file__).resolve().parent
encodings = (
    "0f1820", "0f388a10", "660f388b10", "0f388b10", "480f388b10",
    "0fc729", "480fc729", "0fc719", "480fc719", "0f01d1",
)
# Compare with GNU as encodings, including the tile register tuple
# (3,4,5), the EAX row index and the immediate row index 5.
amx = (
    "c4e2784900", "c4e2794900", "c4e27849c0", "c4e27b49d8",
    "c4e27b4b2410", "c4e2794b2c10", "c4e27a4b1c10", "c4e27b4a2410", "c4e2794a2c10",
    "c4e2535edc", "c4e2525edc", "c4e2515edc", "c4e2505edc",
    "c4e2525cdc", "c4e2535cdc", "c4e2516cdc", "c4e2506cdc",
    "c4e550fddc", "c4e551fddc", "c4e552fddc", "c4e553fddc",
    "62f27d484ac3", "62f37d4807c305", "62f27e484ac3", "62f37e4807c305",
    "62f27c486dc3", "62f37c4807c305", "62f27d486dc3", "62f37f4877c305",
    "62f27f486dc3", "62f37f4807c305", "62f27e486dc3", "62f37e4877c305",
)


# Compiler-allocated tiles use TMM0 as destination, TMM1 and TMM2
# as inputs and 64-byte scratch rows. Each operation loads a local
# configuration and releases the tile state before returning.
tile_values = (
    "c4e27b49c0", "c4e27b4b0410", "c4e2794b0410", "c4e27a4b0410",
    "c4e27b4a0410", "c4e2794a0410",
    "c4e26b5ec1", "c4e26a5ec1", "c4e2695ec1", "c4e2685ec1",
    "c4e26a5cc1", "c4e26b5cc1", "c4e2696cc1", "c4e2686cc1",
    "c4e568fdc1", "c4e569fdc1", "c4e56afdc1", "c4e56bfdc1",
    "62f27d484ac0", "62f27e484ac0", "62f27c486dc0",
    "62f27d486dc0", "62f27f486dc0", "62f27e486dc0",
) + ("c4e2784906", "c4e27849c0") * 24 + ("c4827a4b0408",) * 17


def check(tmp, source, encodings, *, flags=(), writes=None):
    obj = Path(tmp) / "state.o"
    for level in ("0", "3"):
        subprocess.run([compiler, f"-Zcodegen-backend={backend}", "--edition=2024",
                        "-Ccodegen-units=1", "-Copt-level=" + level, "--crate-type=lib",
                        "--emit=obj", *flags, source, "-o", obj], cwd=tmp, check=True,
                       env=dict(os.environ, RUSTC_BOOTSTRAP="1"))
        # Count occurrences separately so e.g. the REX.W form doesn't mask
        # a missing 32-bit load. Inspect executable sections only.
        dump = subprocess.check_output(["objdump", "-s", "-w", obj],
                                       text=True)
        sections = []
        for section in dump.split("Contents of section ")[1:]:
            if not section.startswith(".text"):
                continue
            data = "".join(line[6:41].replace(" ", "") for line in section.splitlines()[1:])
            sections.append(bytes.fromhex(data))
        if writes is not None:
            count = sum(s.count(bytes.fromhex("0f0d08")) for s in sections)
            if count != writes:
                raise SystemExit(f"expected {writes} PREFETCHW instructions, got {count} at opt-level {level}")
        for pattern in sorted(set(encodings)):
            expected = sum(other.endswith(pattern) for other in encodings)
            count = sum(s.count(bytes.fromhex(pattern)) for s in sections)
            if count < expected:
                raise SystemExit(f"missing instruction {pattern} at opt-level {level}")


with tempfile.TemporaryDirectory() as tmp:
    check(tmp, tools / "test-movrs.rs", encodings)
    # stdarch and core each request all four read and write localities.
    # The local opt-in applies only to core_hints, even with global -prfchw.
    for flags, writes in (
        (("-Ctarget-feature=-prfchw",), 0),
        (("-Ctarget-feature=-prfchw", "--cfg=local_write"), 4),
        (("-Ctarget-feature=+prfchw",), 8),
    ):
        # Two stdarch sets, two core sets and one legacy read-only set.
        hints = ("0f1800", "0f1818", "0f1810", "0f1808") * (5 - writes // 4)
        check(tmp, tools / "test-x86-hints.rs", ("f390", "c5f877") + hints,
              flags=flags, writes=writes)
    check(tmp, tools / "test-amx.rs", amx)
    check(tmp, tools / "test-amx-internal.rs", tile_values)
    check(tmp, tools / "test-isa.rs", (
        "c4e27fccc1", "c4e27fcdc1", "c4e277cbc2",
        "c4e270dac2", "c4e271dac2", "c4e371dec206",
        "c4e27adac1", "c4e27bdac1", "c4e27edac1", "c4e27fdac1",
        "f30f38dcca", "f30f38fac0", "f30f38fbc0",
        "f30f38dc000f9401", "f30f38dd000f9401", "f30f38de000f9401", "f30f38df000f9401",
        "f30f38d8000f9401", "f30f38d8080f9401", "f30f38d8100f9401", "f30f38d8180f9401",
    ))
