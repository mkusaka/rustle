#!/usr/bin/env bash
# Rebuild Ohm from a completed Rustle host. The new, empty Cargo home can
# fetch pinned dependencies. It must never consult a rustup installation.
set -euo pipefail
export PATH=/usr/bin:/bin
unset LD_PRELOAD LD_AUDIT LD_DEBUG LD_DEBUG_OUTPUT LD_LIBRARY_PATH
fail() { printf '%s\n' "$1" >&2; exit 1; }
fork=0
if [[ ${1:-} == --ohm-cargo ]]; then
    fork=1
    shift
fi
if (( $# != 3 )) || [[ ! -d $1 || ( ! -d $2 && ! -f $2 ) || -z $3 || -e $3 || -L $3 ]]; then
    fail 'Usage: tools/test-ohm-seed.sh [--ohm-cargo] OHM_SOURCE SEED OUTPUT'
fi
tools=$(cd "$(dirname "$0")" && pwd -P)
src=$(realpath -e "$1")
seed=$(realpath -e "$2")
out=$(realpath -m "$3")
if [[ $out == "$seed"/* || $out == "$src"/* || -e $out || -L $out ]]; then
    fail 'Choose a new output outside the seed and Ohm source'
fi
source "$tools/host-seed.sh"
jobs=${JOBS:-3}
[[ $jobs =~ ^[1-9][0-9]*$ ]] || fail 'Expected a positive job count'
target=x86_64-unknown-linux-gnu
tmp=$(realpath -e "$(mktemp -d)")
trap 'rm -rf -- "$tmp"' EXIT
cd "$tmp"
mkdir home cargo logs
clean=(env -i HOME="$tmp/home" CARGO_HOME="$tmp/cargo" LC_ALL=C JOBS="$jobs")
guard="$tmp/guard"
"${clean[@]}" PATH="$PATH" python3 "$tools/audit-native.py" --guard-path "$guard"
rustle_guard_binutils "$guard"
if [[ -f $seed ]]; then
    rustle_unpack_seed "$seed" "$tmp"
    seed="$tmp/seed"
elif [[ -v RUSTLE_SEED_SHA256 ]]; then
    fail 'RUSTLE_SEED_SHA256 requires an archived seed'
fi
check_guard() {
    [[ ! -e $guard/called ]] || fail 'Unexpected Rust tool fallback'
    [[ ! -e $guard/llvm-called ]] || fail 'Unexpected LLVM tool fallback'
}
check_host() (
    root=$1
    shift
    export PATH="$root/bin:$guard:/usr/bin:/bin"
    for name in cargo rustc rustdoc "$@"; do
        [[ $(command -v "$name") == "$root/bin/$name" ]] || fail 'Missing staged Rust tool'
    done
    [[ $(command -v rustup) == "$guard/rustup" ]] || fail 'Unexpected rustup on PATH'
    # The host audit intentionally excludes rustlib/src, including vendor
    # fixtures. It inspects the installed libraries, programs and plugins.
    "${clean[@]}" PATH="$guard:/usr/bin:/bin" python3 "$tools/audit-native.py" --host "$root"
)
check_host "$seed"
check_guard

# rustle_use_host_seed prepends the selected seed. Do not put the guard
# ahead of that compiler, or a second seed behind the guard. No CI branch
# variables or stage0 plugin overrides enter this invocation.
trace=(LD_DEBUG=libs LD_DEBUG_OUTPUT="$tmp/logs/loader")
echo 'Building Ohm with an isolated Rustle seed and an empty Cargo home'
# Emit each known milestone once, never the build line or any suffix.
# Read bytes so malformed diagnostic text cannot interrupt the build.
progress() {
    python3 -Ic '
import sys
import time

start = time.monotonic()
pending = {
    b"Ohm sysroot routing passed": "Ohm sysroot routing passed",
    b"Compiling rustc_driver v": "Compiling Ohm driver",
    b"Ohm driver and no_core object passed": "Ohm driver and no_core object passed",
    b"Verified Ohm driver, Cranelift and Rustle plugin identity": "Building target libraries",
    b"Ohm driver, relink markers and native std program passed": "Native std program passed",
    b"Ohm Rustle plugin passed": "Ohm Rustle plugin passed",
    b"Compiling rustdoc v": "Compiling rustdoc",
    b"Compiling cargo-rustle v": "Compiling Cargo subcommand",
    b"Ohm Cargo run and test passed": "Ohm Cargo run and test passed",
}
for line in sys.stdin.buffer:
    line = line.lstrip()
    for prefix in tuple(pending):
        if line.startswith(prefix):
            print(f"[+{int(time.monotonic() - start)}s] {pending.pop(prefix)}", flush=True)
            break
'
}
cargo_selection=()
if (( fork )); then
    echo 'Building pinned Ohm Cargo from the isolated Rustle seed'
    "${clean[@]}" PATH=/usr/bin:/bin "$tools/build-ohm-cargo.sh" "$seed" "$tmp/fork" >fork.log 2>&1 || {
        if ! grep -q '^Staged Ohm Cargo ' fork.log; then
            fail 'Ohm Cargo source staging failed'
        elif grep -Fxq 'Pinned Ohm Cargo build failed' fork.log; then
            fail 'Ohm Cargo failed to compile with the staged seed'
        fi
        fail 'Ohm Cargo failed its runtime or identity audit'
    }
    cargo_selection=(RUSTLE_STAGED_OHM_CARGO="$tmp/fork/bin/cargo")
fi
status=0
"${clean[@]}" "${cargo_selection[@]}" "${trace[@]}" PATH="$guard:/usr/bin:/bin" RUSTLE_HOST_SEED="$seed" \
    "$tools/check-ohm-build.sh" --driver "$src" "$out" 2>&1 \
    | tee build.log | progress 2>/dev/null || status=$?
check_guard
# pipefail preserves a failed build even when the progress filter succeeds.
# Keep diagnostics private except for numeric compiler error codes.
if (( status != 0 )); then
    python3 - <<'PY'
from pathlib import Path
import re

log = Path("build.log").read_text(errors="replace")
for code in sorted(set(re.findall(r"^error\[(E[0-9]{4})\]", log, re.M))):
    print("compiler error", code)
for stage in ("rustdoc", "cli", "resident", "cargo", "instrumentation", "edits",
              "benchmark", "shlex", "build-std"):
    if f"Ohm probe failed [{stage}]" in log.splitlines():
        print("failed Ohm check", stage)
PY
    fail 'Isolated Ohm driver build or verification failed'
fi

# Probe the installed tools with no seed on PATH or in the library search
# path. Nested smoke tests can run their own loader audits, so capture
# the installed driver, rustdoc and both code generators here as well.
root="$out/driver"
check_host "$root" cargo-rustle rustle-rustc
lib="$root/lib/rustlib/$target"
plugin="$root/lib/rustle/librustc_codegen_rustle.so"
clif=("$lib"/codegen-backends/librustc_codegen_cranelift*.so)
[[ -f $plugin && ${#clif[@]} == 1 && -f ${clif[0]} ]] || fail 'Missing installed Ohm plugins'
consumer=("${clean[@]}" "${trace[@]}" PATH="$root/bin:$guard:/usr/bin:/bin"
          LD_LIBRARY_PATH="$root/lib:$lib/lib" CARGO_NET_OFFLINE=true RUSTC_BOOTSTRAP=1)
"${consumer[@]}" cargo --version >cargo-version 2>errors || fail 'Installed Cargo failed'
if (( fork )); then
    cmp -s "$root/bin/cargo" "$tmp/fork/bin/cargo" || fail 'Wrong Cargo installed'
    grep -Fq '(ohm-' cargo-version || fail 'Missing Ohm Cargo identity'
fi
for tool in rustc rustdoc; do
    "${consumer[@]}" "$tool" -vV >"$tool-version" 2>errors || fail 'Installed Ohm tool failed'
    grep -Fxq 'commit-hash: 0b38077174b1df40ae83c6f02897361f5af1d321' "$tool-version" &&
        grep -q '^Cranelift version: 0\.135\.' "$tool-version" || fail 'Unexpected Ohm tool version'
done
"${consumer[@]}" RUSTLE_ENGINE=cranelift RUSTLE_HOSTED=1 RUSTLE_CLIF_BACKEND="${clif[0]}" \
    rustc "-Zcodegen-backend=$plugin" -vV >plugin-version 2>errors ||
    fail 'Installed Ohm compiler could not load Rustle'
cmp -s rustc-version plugin-version || fail 'Ohm plugin version mismatch'
check_guard
"${clean[@]}" PATH="$guard:/usr/bin:/bin" python3 - "$tools/verify-cranelift.py" "$seed" "$root" "$plugin" <<'PY'
from pathlib import Path
import runpy
import sys

try:
    audit = runpy.run_path(sys.argv[1])["audit_loader"]
    audit(Path("logs"), strict=True, rebuilding=True)
    required = {Path(sys.argv[4]).resolve()}
    for host in map(Path, sys.argv[2:4]):
        driver, = (host / "lib").glob("librustc_driver*.so")
        required.add(driver.resolve())
    for log in Path("logs").glob("loader.*"):
        with log.open(errors="replace") as lines:
            for line in lines:
                if "calling init:" in line and "librustc_" in line:
                    required.discard(Path(line.split("calling init:", 1)[1].strip()).resolve())
        if not required:
            break
    if required:
        raise SystemExit("Missing seed, Ohm driver or installed Rustle plugin observation")
except (OSError, RuntimeError, ValueError):
    raise SystemExit("Incomplete Ohm loader trace or unexpected LLVM dependency") from None
PY
check_guard
echo 'Verified isolated Rustle seed, Ohm host, target libraries and hosted Cranelift plugin'
