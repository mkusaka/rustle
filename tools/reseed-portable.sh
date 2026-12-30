#!/usr/bin/env bash
# Rebuild a complete host and target product without selecting a nightly.
set -euo pipefail
if (( $# != 2 )) || [[ ( ! -d $1 && ! -f $1 ) || -z $2 || -e $2 || -L $2 ]]; then
    echo 'Usage: tools/reseed-portable.sh SEED_DIRECTORY NEW_DIRECTORY' >&2
    echo '   or: RUSTLE_SEED_SHA256=... tools/reseed-portable.sh SEED.tar.xz NEW_DIRECTORY' >&2
    exit 2
fi
tools=$(realpath -e "$(dirname "$0")")
source "$tools/host-seed.sh"
target=$(rustle_host_triple)
seed=$(realpath -e -- "$1")
seed_archive=0
if [[ -f $seed ]]; then
    seed_archive=1
    if [[ ! ${RUSTLE_SEED_SHA256:-} =~ ^[[:xdigit:]]{64}$ ]]; then
        echo 'An archived seed requires a trusted RUSTLE_SEED_SHA256 digest' >&2
        exit 2
    fi
elif [[ -v RUSTLE_SEED_SHA256 ]]; then
    echo 'RUSTLE_SEED_SHA256 requires an archived seed' >&2
    exit 2
fi
out=$(realpath -m -- "$2")
if [[ $out == "$seed"/* || -e $out || -L $out ]]; then
    echo 'Choose a fresh destination outside the seed' >&2
    exit 2
fi
mkdir -p "$(dirname "$out")"
work=$(mktemp -d "$(dirname "$out")/.reseed.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
mkdir "$work/pair"
python3 "$tools/audit-native.py" --guard-path "$work/guard"
unset CARGO RUSTC RUSTDOC RUSTC_WRAPPER RUSTC_WORKSPACE_WRAPPER RUSTUP_TOOLCHAIN \
      CARGO_BUILD_TARGET CARGO_BUILD_RUSTC CARGO_BUILD_RUSTDOC CARGO_BUILD_RUSTC_WRAPPER \
      CARGO_BUILD_RUSTC_WORKSPACE_WRAPPER RUSTLE_BOOTSTRAP_SYSROOT RUSTLE_BOOTSTRAP_CLIF \
      LD_LIBRARY_PATH RUSTLE_STAGE0_CLIF RUSTLE_STAGE0_CODEGEN
rustle_guard_binutils "$work/guard"
export PATH="$work/guard:$PATH"
audit=${RUSTLE_AUDIT_RESEED:-1}
case $audit in
    0) ;;
    1)
        mkdir "$work/trace"
        export LD_DEBUG=libs LD_DEBUG_OUTPUT="$work/trace/loader"
        ;;
    *) echo 'Expected RUSTLE_AUDIT_RESEED=0 or 1' >&2; exit 2 ;;
esac
if (( seed_archive )); then
    rustle_unpack_seed "$seed" "$work"
    seed="$work/seed"
fi
# The same native input requirements apply to unpacked and local hosts.
# Check even when loader tracing is disabled, before executing any seed tool.
python3 "$tools/audit-native.py" --host-target "$target" --host "$seed"
host="$work/pair/host"
if [[ $audit == 1 ]]; then export LD_DEBUG_OUTPUT="$work/trace/loader.host"; fi
RUSTLE_HOST_SEED="$seed" RUSTLE_REBUILD_HOST_STD=1 RUSTLE_REBUILD_CARGO=1 \
    "$tools/bootstrap-host.sh" "$host"
if [[ $audit == 1 ]]; then export LD_DEBUG_OUTPUT="$work/trace/loader.product"; fi
PATH="$host/bin:$PATH" rustle_with_gnu_tools "$target" \
    "$tools/build-portable.sh" "$host" "$work/pair/portable"
if [[ -e $work/guard/llvm-called ]]; then
    echo 'A build step attempted to use an LLVM tool' >&2
    exit 1
fi
if [[ -e $work/guard/called ]]; then
    echo 'A build step attempted to use the default toolchain' >&2
    exit 1
fi
if [[ $audit == 1 ]]; then
    unset LD_DEBUG LD_DEBUG_OUTPUT
    python3 - "$tools/verify-cranelift.py" "$work/trace" <<'PYTHON'
from pathlib import Path
import runpy
import sys

try:
    # A compiler loading both libraries during a version probe cannot
    # stand in for a separate process in the other build.
    compiler = ("librustc_driver", "librustc_codegen_cranelift")
    phases = {
        "host": {"cargo": (), "rustc": compiler, "rustdoc": ("librustc_driver",)},
        "product": {"cargo": (), "rustc": compiler},
    }
    runpy.run_path(sys.argv[1])["audit_loader"](
        Path(sys.argv[2]), True, rebuilding=True, stages=phases,
    )
except RuntimeError as error:
    raise SystemExit(str(error)) from None
except OSError:
    raise SystemExit("Could not inspect the host rebuild loader traces") from None
print("Staged host and portable product passed the loader audit.")
PYTHON
fi
# Keep an incomplete pair private, and never replace a concurrent build.
mv -nT "$work/pair" "$out"
if [[ -e $work/pair ]]; then
    echo 'Destination appeared while building' >&2
    exit 1
fi
echo 'Rebuild complete. Use tools/activate-portable.sh with the host and portable subdirectories.'
