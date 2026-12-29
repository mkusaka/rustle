#!/usr/bin/env bash
# Verify a relocated copy with an empty home and no rustup on the compiler path.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd -P)
python3 "$root/tools/audit-native.py" --host "$root/target/host" --portable "$root/target/portable"
tmp=$(mktemp -d)
tmp=$(realpath -e "$tmp")
trap 'rm -rf -- "$tmp"' EXIT
cd "$tmp"
mkdir src home logs
PATH=/usr/bin:/bin "$(command -v python3)" "$root/tools/audit-native.py" --guard-path "$tmp/guard"
cat >Cargo.toml <<'TOML'
[package]
name = "relocated"
version = "0.1.0"
edition = "2024"
[workspace]
TOML
cat >src/lib.rs <<'RS'
/// ```
/// assert_eq!(relocated::answer(41, 3), 42);
/// ```
#[inline(never)]
pub fn answer(n: u8, mask: u8) -> u8 { n ^ mask }
#[test]
fn check() { assert_eq!(answer(41, 3), 42); }
RS
echo 'fn main() { println!("{}", relocated::answer(41, 3)); }' >src/main.rs
env -i TMPDIR="$tmp" HOME="$tmp/home" PATH="$tmp/guard:/usr/bin:/bin" ROOT="$root" \
    LD_DEBUG=libs LD_DEBUG_OUTPUT="$tmp/logs/loader" RUSTLE_TRACE=1 bash -eu -c '
    source "$ROOT/tools/activate-portable.sh"
    cargo rustle run --offline >result
    grep -Fxq 42 result
    # Exercise both direct entry points with bare cargo/rustc blocked.
    PATH="$TMPDIR/guard:$PATH" cargo-rustle run --offline >direct
    grep -Fxq 42 direct
    PATH="$TMPDIR/guard:$PATH" "$ROOT/bin/rustle-cli.py" run --offline >direct-python
    grep -Fxq 42 direct-python
    cargo rustle test --offline --lib >unit
    grep -Fq "1 passed; 0 failed" unit
    cargo rustle test --offline --doc >doc
    grep -Fq "1 passed; 0 failed" doc
    python3 "$ROOT/tools/coverage.py" --source-root . -o run.info -- cargo rustle test --offline --lib >coverage
    grep -Fxq "SF:src/lib.rs" run.info
    python3 "$ROOT/tools/xray.py" -o events.json -- cargo rustle run --offline >traced
    grep -Fxq 42 traced
    for phase in generate use; do
        python3 "$ROOT/tools/pgo.py" "$phase" train.pgo -- cargo rustle run --release --offline >trained
        grep -Fxq 42 trained
    done
' 2>build.log || { echo 'Relocated Cargo smoke test failed.' >&2; exit 1; }
if [[ -e guard/called || -e guard/llvm-called ]]; then
    echo 'The relocated build attempted to use a default compiler or LLVM tool' >&2
    exit 1
fi
python3 - <<'PYTHON'
import json
from pathlib import Path

events = json.loads(Path("events.json").read_text())["traceEvents"]
if not {"entry", "return"} <= {e["cat"] for e in events if "answer" in e["name"]}:
    raise SystemExit("Missing relocated function trace")

records = [json.loads(line[8:]) for line in Path("build.log").read_text().splitlines()
           if line.startswith("rustle: {")]
if (not all(r["backend"] == "cranelift" and not r["llvm"] and not r["llvm_items"] for r in records)
        or not any(r["rattle_functions"] for r in records)
        or not any(r["cranelift_items"] for r in records)):
    raise SystemExit("Expected both Quick and Cranelift in the relocated installation")
PYTHON
python3 "$root/tools/audit-registered.py" logs
echo 'Relocated build, libtest, doctest, instrumentation and loader checks passed.'
