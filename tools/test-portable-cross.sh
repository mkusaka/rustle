#!/usr/bin/env bash
# Rebuild target std and libtest with a staged host and an empty Cargo home.
set -euo pipefail
arch=${1:?expected x86_64, aarch64 or riscv64}
case "$arch" in
    x86_64) target=x86_64-unknown-linux-gnu ;;
    aarch64) target=aarch64-unknown-linux-gnu ;;
    riscv64) target=riscv64gc-unknown-linux-gnu ;;
    *) echo 'expected x86_64, aarch64 or riscv64' >&2; exit 2 ;;
esac
if [[ $arch == "$(uname -m)" ]]; then
    echo "expected a target different from the portable host" >&2
    exit 2
fi
shift
tools=$(cd "$(dirname "$0")" && pwd -P)
source "$tools/activate-portable.sh" "$@"
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
mkdir "$work/logs" "$work/home"
python3 - "$tools" "$work" <<'PY'
from pathlib import Path
import runpy
import sys

tools, work = map(Path, sys.argv[1:])
runpy.run_path(str(tools / "audit-native.py"))["guard_path"](work / "guard")
PY
export RUSTLE_TEST_CLI="$(dirname "$RUSTLE_BACKEND")/cargo-rustle"
export PATH="$(dirname "$RUSTLE_TEST_CLI"):$(dirname "$CARGO"):$work/guard:/usr/bin:/bin"
export HOME="$work/home" CARGO_HOME="$work/home/cargo" RUSTLE_TRACE=1
export PROBE_TARGET="$target" PROBE_ARCH="$arch"
runner="CARGO_TARGET_${target^^}_RUNNER"
runner=${runner//-/_}
source "$tools/cross-runner.sh"
rustle_test_cross_runner "$runner" "$arch" "$work"
LD_DEBUG=libs LD_DEBUG_OUTPUT="$work/logs/loader" \
    "$tools/test-cross-build-std.sh" "$RUSTLE_SYSROOT"
if [[ -f $work/guard/called || -f $work/guard/llvm-called ]]; then
    echo "Unexpected tool fallback during portable cross build" >&2
    exit 1
fi
python3 "$tools/audit-registered.py" "$work/logs"
