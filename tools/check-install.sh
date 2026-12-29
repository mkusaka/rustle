#!/usr/bin/env bash
# Verify a relocated copy with an empty home and no rustup on the compiler path.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd -P)
python3 "$root/tools/audit-native.py" --host "$root/target/host" --portable "$root/target/portable"
tmp=$(mktemp -d)
tmp=$(realpath -e "$tmp")
trap 'rm -rf -- "$tmp"' EXIT
cd "$tmp"
mkdir src home logs guard
printf '#!/bin/sh\nexit 99\n' >guard/rustup
chmod +x guard/rustup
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
    cargo rustle test --offline --lib >unit
    grep -Fq "1 passed; 0 failed" unit
    cargo rustle test --offline --doc >doc
    grep -Fq "1 passed; 0 failed" doc
' 2>build.log || { echo 'Relocated Cargo smoke test failed.' >&2; exit 1; }
python3 - <<'PYTHON'
import json
from pathlib import Path

records = [json.loads(line[8:]) for line in Path("build.log").read_text().splitlines()
           if line.startswith("rustle: {")]
if (not all(r["backend"] == "cranelift" and not r["llvm"] and not r["llvm_items"] for r in records)
        or not any(r["rattle_functions"] for r in records)
        or not any(r["cranelift_items"] for r in records)):
    raise SystemExit("Expected both Quick and Cranelift in the relocated installation")
PYTHON
python3 "$root/tools/audit-registered.py" logs
echo 'Relocated build, libtest, doctest and loader checks passed.'
