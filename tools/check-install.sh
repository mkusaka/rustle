#!/usr/bin/env bash
# Verify a relocated copy with an empty home and no rustup on the compiler path.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd -P)
source "$root/tools/host-seed.sh"
target=$(rustle_host_triple)
python3 "$root/tools/audit-native.py" --host-target "$target" --host "$root/target/host" --portable "$root/target/portable"
tmp=$(mktemp -d)
tmp=$(realpath -e "$tmp")
trap 'rm -rf -- "$tmp"' EXIT
cd "$tmp"
mkdir src home logs
PATH=/usr/bin:/bin "$(command -v python3)" "$root/tools/audit-native.py" --guard-path "$tmp/guard"
# A stale installed plugin must not outrank the selected Cargo plugin.
mkdir -p home/.cargo/bin
ln -s "$tmp/guard/cargo" home/.cargo/bin/cargo-rustle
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
env -i TMPDIR="$tmp" HOME="$tmp/home" PATH="$tmp/guard:/usr/bin:/bin" ROOT="$root" HOST_TARGET="$target" \
    CARGO="$tmp/guard/cargo" LD_DEBUG=libs LD_DEBUG_OUTPUT="$tmp/logs/loader" RUSTLE_TRACE=1 bash -eu -c '
    # Only fixed stage names go to CI. Compiler diagnostics stay private.
    stage=activation
    report_failure() {
        if (( $? != 0 )); then
            echo "Relocated $stage failed." >&3
        fi
    }
    trap report_failure EXIT
    (
        expected_home="$HOME/.cargo"
        unset HOME
        export CARGO_HOME=home/.cargo
        source "$ROOT/tools/activate-portable.sh"
        cd src
        [[ $CARGO_HOME == "$expected_home" && :$PATH: == *":$expected_home/bin:"* ]]
    )
    stage="unregistered Cargo"
    (
        unset CARGO
        export PATH="$ROOT/bin:$PATH:$HOME/.cargo/bin"
        "$ROOT/target/host/bin/cargo" rustle run --offline \
            --target-dir "$TMPDIR/unregistered-target" >unregistered 2>unregistered.log
        grep -Fxq 42 unregistered
        test -d unregistered-target/rustle
    )
    stage=activation
    [[ $HOME == "$TMPDIR/home" && ! -v CARGO_HOME ]]
    source "$ROOT/tools/activate-portable.sh"
    [[ $CARGO -ef "$ROOT/target/host/bin/cargo" && $(command -v cargo) -ef $CARGO ]]
    [[ $(command -v cargo-rustle) -ef "$ROOT/target/portable/cargo-rustle" ]]

    stage="Cargo run"
    cargo rustle run --offline >result
    grep -Fxq 42 result

    # Force both direct launchers to compile with bare cargo/rustc blocked.
    stage="direct native run"
    PATH="$TMPDIR/guard:$PATH" cargo-rustle run --offline \
        --target-dir "$TMPDIR/native-target" >direct 2>native.log
    grep -Fxq 42 direct
    test -d native-target/rustle
    stage="direct Python run"
    PATH="$TMPDIR/guard:$PATH" "$ROOT/bin/rustle-cli.py" run --offline \
        --target-dir "$TMPDIR/python-target" >direct-python 2>python.log
    grep -Fxq 42 direct-python
    test -d python-target/rustle

    stage=libtest
    cargo rustle test --offline --lib >unit
    grep -Fq "1 passed; 0 failed" unit
    stage=doctest
    cargo rustle test --offline --doc >doc
    grep -Fq "1 passed; 0 failed" doc
    if [[ -f $ROOT/target/host/lib/rustlib/rustle-clippy.json ]]; then
        stage="relocated Clippy"
        cp src/lib.rs original.rs
        echo "pub fn lint(b: bool) -> bool { b == true }" >>src/lib.rs
        if cargo rustle clippy --offline --lib -- -D clippy::bool_comparison >lint.out 2>lint.log; then
            exit 1
        fi
        grep -Fq "clippy::bool" lint.log
        mv original.rs src/lib.rs
        cargo rustle clippy --offline --lib -- -D clippy::bool_comparison >lint.out
    fi
    if [[ $HOST_TARGET == aarch64-unknown-linux-gnu ]]; then
        stage="ARM64 Cranelift release"
        [[ $RUSTLE_CLIF_ONLY == 1 && ! -v RUSTLE_MIR_ADAPTER ]]
        cargo rustle run --release --offline >release
        grep -Fxq 42 release
    else
        stage=coverage
        python3 "$ROOT/tools/coverage.py" --source-root . -o run.info -- cargo rustle test --offline --lib >coverage
        grep -Fxq "SF:src/lib.rs" run.info
        stage=tracing
        python3 "$ROOT/tools/xray.py" -o events.json -- cargo rustle run --offline >traced
        grep -Fxq 42 traced
        for phase in generate use; do
            stage="PGO $phase"
            python3 "$ROOT/tools/pgo.py" "$phase" train.pgo -- cargo rustle run --release --offline >trained
            grep -Fxq 42 trained
        done
    fi
' 3>&2 2>build.log
# The guard records calls beside argv[0], including the plugin symlink.
if [[ -e guard/called || -e guard/llvm-called || -e home/.cargo/bin/called ]]; then
    echo 'The relocated build attempted to use a default compiler or LLVM tool' >&2
    exit 1
fi
python3 - "$target" <<'PYTHON'
import json
import sys
from pathlib import Path

arm = sys.argv[1] == "aarch64-unknown-linux-gnu"
if not arm:
    events = json.loads(Path("events.json").read_text())["traceEvents"]
    if not {"entry", "return"} <= {e["cat"] for e in events if "answer" in e["name"]}:
        raise SystemExit("Missing relocated function trace")

for log, route in (("build.log", "Cargo"), ("unregistered.log", "unregistered Cargo"),
                   ("native.log", "direct native"), ("python.log", "direct Python")):
    records = [json.loads(line[8:]) for line in Path(log).read_text().splitlines()
               if line.startswith("rustle: {")]
    if (not records
            or not all(r["backend"] == "cranelift" and not r["llvm"] and not r["llvm_items"] for r in records)):
        raise SystemExit(f"Missing or invalid relocated {route} backend trace")
    if arm:
        if any(r["rattle_functions"] for r in records) or not any(r["cranelift_items"] for r in records):
            raise SystemExit(f"Expected only Cranelift on the relocated ARM64 {route} route")
    elif log == "build.log" and not (any(r["rattle_functions"] for r in records)
                                   and any(r["cranelift_items"] for r in records)):
        raise SystemExit("Expected both Quick and Cranelift in the relocated installation")
PYTHON
python3 "$root/tools/audit-registered.py" logs
if [[ $target == aarch64-unknown-linux-gnu ]]; then
    echo 'Relocated ARM64 Cranelift build, libtest, doctest, release and loader checks passed.'
else
    echo 'Relocated build, libtest, doctest, instrumentation and loader checks passed.'
fi
