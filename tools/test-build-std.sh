#!/usr/bin/env bash
# Optional full rebuild, considerably slower than test-toolchain.sh's unit graphs.
# Usage: bash tools/test-build-std.sh [host directory] [portable directory]
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd -P)
if ! source "$repo/tools/activate-portable.sh" "$@" 2>/dev/null; then
    echo 'build-std: portable activation failed' >&2
    exit 1
fi
if [[ ! -f $RUSTLE_SYSROOT/lib/rustlib/src/rust/library/Cargo.lock ]]; then
    echo 'build-std: staged library sources missing' >&2
    exit 1
fi
unset CARGO_BUILD_BUILD_DIR CARGO_BUILD_TARGET CARGO_BUILD_TARGET_DIR \
      RUSTFLAGS RUSTDOCFLAGS CARGO_ENCODED_RUSTFLAGS CARGO_ENCODED_RUSTDOCFLAGS
python3 - <<'PYTHON'
from collections import Counter
import os
from pathlib import Path
import runpy
import tempfile

tools = Path(os.environ["RUSTLE_ROOT"]) / "tools"
phase = "setup"
try:
    run = runpy.run_path(str(tools / "verify-cranelift.py"))["run"]
    inspect = runpy.run_path(str(tools / "audit-native.py"))["_inspect"]
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        (root / "src").mkdir()
        (root / "Cargo.toml").write_text("""[workspace]
[package]
name = "std_smoke"
version = "0.1.0"
edition = "2024"
[dependencies]
maker = { path = "maker" }
""")
        (root / "Cargo.lock").write_text("""version = 4
[[package]]
name = "maker"
version = "0.1.0"

[[package]]
name = "std_smoke"
version = "0.1.0"
dependencies = ["maker"]
""")
        (root / "maker/src").mkdir(parents=True)
        (root / "maker/Cargo.toml").write_text("""[package]
name = "maker"
version = "0.1.0"
edition = "2024"
[lib]
proc-macro = true
""")
        (root / "maker/src/lib.rs").write_text("""use proc_macro::TokenStream;
#[proc_macro]
pub fn six(_: TokenStream) -> TokenStream {
    "6usize".parse().unwrap()
}
""")
        (root / "src/main.rs").write_text("""fn main() {
    assert_eq!([2usize, 3].into_iter().product::<usize>(), maker::six!());
    println!("six={}", maker::six!());
}
#[test]
fn works() {
    assert_eq!([1, 2, 3].iter().sum::<usize>(), maker::six!());
}
""")
        # Use the activated Cargo, keep compiler logs private even outside CI,
        # and share only this smoke test's fresh cache across the two commands.
        target = root / "target"
        env = dict(os.environ, AUDIT_CARGO="cargo", CI="1", RUSTLE_TRACE="1",
                   CARGO_HOME=str(root / "home"), CARGO_TARGET_DIR=str(target),
                   CARGO_PROFILE_DEV_DEBUG="0", CARGO_PROFILE_TEST_DEBUG="0",
                   CARGO_INCREMENTAL="0", CARGO_TERM_COLOR="never")
        for phase, expected in (("run", "six=6"), ("test", "1 passed; 0 failed")):
            print(f"build-std: auditing {phase}", flush=True)
            try:
                output, _ = run(root, env, [phase, "-Zbuild-std", "-j2"], strict=True, timeout=3600)
            except RuntimeError as error:
                # The shared verifier emits fixed labels and a redacted failure summary.
                raise SystemExit(f"build-std: {phase}: {error}") from None
            if expected not in output:
                raise SystemExit(f"build-std: unexpected {phase} output")

        phase = "artifact audit"
        archives = list(target.rglob("*.rlib"))
        names = {path.stem.split("-", 1)[0] for path in archives}
        missing = {"libcore", "libcompiler_builtins", "libstd", "libtest"} - names
        if missing:
            raise SystemExit("build-std: missing rebuilt " + ", ".join(sorted(missing)))
        programs = [path for path in target.rglob("std_smoke*")
                    if path.is_file() and os.access(path, os.X_OK)]
        if not any(path.name == "std_smoke" for path in programs) or not any(
                path.name.startswith("std_smoke-") for path in programs):
            raise SystemExit("build-std: missing executable outputs")
        problems = Counter()
        for path in archives + programs:
            inspect(path, problems)
        if problems:
            raise SystemExit("build-std: rejected artifacts: " + ", ".join(sorted(problems)))
        print(f"build-std: checked {len(archives)} archives and {len(programs)} executables")
except Exception:
    raise SystemExit(f"build-std: {phase} failed") from None
PYTHON
