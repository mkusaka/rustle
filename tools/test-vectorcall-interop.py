#!/usr/bin/env python3
"""Link an LLVM control object into a portable Rustle executable and call both ways."""
import argparse
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import tempfile

TOOLS = Path(__file__).resolve().parent
AUDIT = runpy.run_path(str(TOOLS / "verify-cranelift.py"))
environment = runpy.run_path(str(TOOLS / "check-portable-edits.py"))["environment"]


def check(host, product):
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        (root / "src").mkdir()
        shutil.copyfile(TOOLS / "test-vectorcall-interop.rs", root / "src/main.rs")
        (root / "Cargo.toml").write_text(
            '[package]\nname="vectorcall-interop"\nversion="0.0.0"\nedition="2024"\n'
            '[features]\ncontrol=[]\n')
        (root / "Cargo.lock").write_text(
            'version = 4\n[[package]]\nname = "vectorcall-interop"\nversion = "0.0.0"\n')

        # Keep stock rustc outside the loader audit. The object uses only the
        # vectorcall interface and requires no stock runtime or LLVM at link time.
        clean = {k: v for k, v in os.environ.items()
                 if not k.startswith(("RUSTC", "RUSTLE_", "RUSTFLAGS", "CARGO_ENCODED_"))}
        result = subprocess.run(["rustc", AUDIT["NIGHTLY"], "--edition=2024", "--crate-type=lib",
                                 "--emit=obj", "-O", "--cfg", 'feature="control"',
                                 "src/main.rs", "-o", "control.o"],
                                cwd=root, env=clean, capture_output=True, timeout=120)
        AUDIT["require"](result.returncode == 0, "stock vectorcall control compilation failed")
        symbols = subprocess.check_output(["gcc-nm", "control.o"], cwd=root, text=True)
        expected = {("T", "control@@72"), ("U", "callback@@64"),
                    ("T", "control_vectors@@24"), ("U", "callback_vectors@@24")}
        observed = {tuple(line.split()[-2:]) for line in symbols.splitlines()}
        AUDIT["require"](expected <= observed, "unexpected vectorcall symbols in stock object")

        env = environment(host, product, False)
        env.update(AUDIT_CARGO=str(host / "bin/cargo"),
                   CARGO_ENCODED_RUSTFLAGS="-Clink-arg=" + str(root / "control.o"))
        stdout, row = AUDIT["run"](root, env, ["run"], strict=True)
        AUDIT["require"](stdout == "vectorcall-ok\n", "vectorcall round trip failed")
        print(json.dumps(dict(row, package="vectorcall-interop", matched_llvm=True)), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", type=Path, default=TOOLS.parent / "target/host")
    parser.add_argument("--portable", type=Path, default=TOOLS.parent / "target/portable")
    opts = parser.parse_args()
    check(opts.host.resolve(strict=True), opts.portable.resolve(strict=True))
