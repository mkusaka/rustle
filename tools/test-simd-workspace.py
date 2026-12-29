"""Compare pinned portable SIMD integration tests by target and test name."""
import argparse
import json
import os
from pathlib import Path
import resource
import runpy
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
suite = runpy.run_path(str(ROOT / "tools/test-rust-library.py"))
audit = suite["audit"]
require = audit["require"]
TARGET = audit["BENCH"]["TARGET"]
DEFAULT = ("layout", "pointers", "masked_load_store", "swizzle_dyn", "mask_ops", "f16_ops", "f32_ops")


def settings(env, output):
    env = {k: v for k, v in env.items() if not k.startswith(("PROPTEST_", "RUST_TEST_"))}
    return dict(env, CARGO_TARGET_DIR=str(output), CARGO_BUILD_BUILD_DIR=str(output),
                CARGO_INCREMENTAL="0", CARGO_PROFILE_TEST_DEBUG="0", CARGO_PROFILE_DEV_DEBUG="0",
                RUSTC_BOOTSTRAP="1", CARGO_BUILD_JOBS="1", RUST_TEST_THREADS="1")


def compare(host, product, tests, fetch):
    source = host / "lib/rustlib/src/rust/library/portable-simd"
    native = suite["environment"](host, product, False)
    native.update(AUDIT_CARGO=str(host / "bin/cargo"), CI="1")
    control = {k: v for k, v in os.environ.items() if not k.startswith(
        ("RUSTC", "RUSTDOC", "RUSTLE_", "CARGO_BUILD_", "CARGO_PROFILE_", "CARGO_ENCODED_"))
        and k not in ("RUSTFLAGS", "CARGO_TARGET_DIR", "LD_DEBUG", "LD_DEBUG_OUTPUT")}
    cargo = ["cargo", audit["NIGHTLY"]]
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "portable-simd"
        shutil.copytree(source, root)
        if fetch:
            subprocess.run([*cargo, "fetch", "--locked", "--target", TARGET], cwd=root,
                           env=control, check=True, capture_output=True, timeout=300)
        for name in dict.fromkeys(tests):
            args = ["test", "-p", "core_simd", "--test", name]
            result = subprocess.run(
                [*cargo, *args, "--offline", "--locked", "--target", TARGET], cwd=root,
                env=settings(control, root.parent / "control"), capture_output=True,
                text=True, timeout=1800)
            if result.returncode:
                raise RuntimeError(f"{name} control failed " + audit["failure_summary"](result))
            expected = suite["outcomes"](result.stdout)
            stdout, row = audit["run"](root, settings(native, root.parent / "native"), args,
                                       strict=True, timeout=3600, reference=expected)
            require(row["cranelift_items"] > 0, "missing Cranelift codegen")
            require(suite["outcomes"](stdout) == expected, f"{name} outcomes differ from LLVM")
            print(json.dumps(dict(suite=name, passed=suite["expected_count"](expected, "ok"),
                                  ignored=suite["expected_count"](expected, "ignored"), **row)), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", type=Path, default=ROOT / "target/host")
    parser.add_argument("--portable", type=Path, default=ROOT / "target/portable")
    parser.add_argument("--fetch", action="store_true", help="fetch dependencies before offline tests")
    parser.add_argument("--test", action="append", help="select an upstream test target, repeatable")
    opts = parser.parse_args()
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    try:
        compare(opts.host.resolve(strict=True), opts.portable.resolve(strict=True),
                opts.test or DEFAULT, opts.fetch)
    except RuntimeError as error:
        raise SystemExit(str(error)) from None
    except (OSError, subprocess.SubprocessError, KeyError, ValueError, TypeError):
        raise SystemExit("portable-simd setup, command or result decoding failed") from None
