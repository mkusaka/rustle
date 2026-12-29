#!/usr/bin/env bash
# Compile the Cargo subcommand with the new Ohm compiler and Rustle plugin.
set -euo pipefail
if (( $# != 3 )); then
    echo "Usage: tools/build-ohm-cli.sh DRIVER PLUGIN CARGO" >&2
    exit 2
fi
tools=$(realpath -e "$(dirname "$0")")
source "$tools/host-seed.sh"
root=$(realpath -e "$1")
plugin=$(realpath -e "$2")
cargo=$(realpath -e "$3")
libs="$root/lib/rustlib/x86_64-unknown-linux-gnu"
clif=("$libs"/codegen-backends/librustc_codegen_cranelift*.so)
[[ ${#clif[@]} == 1 && -f ${clif[0]}.rustc-version ]]
for exe in cargo cargo-rustle rustle-rustc; do
    [[ ! -e $root/bin/$exe && ! -L $root/bin/$exe ]]
done
work=$(mktemp -d "$root/.cli.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
mkdir "$work/logs" "$work/home" "$work/bin"
cp "$cargo" "$work/bin/cargo"
cd "$work"
python3 "$tools/audit-native.py" --guard-path "$work/guard"
# Build scripts invoking bare rustc see the Ohm driver and default backend.
export LD_LIBRARY_PATH="$root/lib:$libs/lib"
audit() {
    ldd "$1" >deps
    if rustle_unexpected_libraries deps; then
        echo "Unexpected runtime dependency in ${1##*/}" >&2
        exit 1
    fi
}
audit bin/cargo
audit "$plugin"
audit "$root/bin/rustc"
env -i HOME="$work/home" PATH="$root/bin:$work/bin:$work/guard:/usr/bin:/bin" LC_ALL=C \
    LD_LIBRARY_PATH="$LD_LIBRARY_PATH" LD_DEBUG=libs LD_DEBUG_OUTPUT="$work/logs/loader" \
    CARGO_HOME="$work/cargo-home" CARGO_TARGET_DIR="$work/build" CARGO_INCREMENTAL=0 \
    CARGO_PROFILE_DEV_DEBUG=0 RUSTC_BOOTSTRAP=1 RUSTC="$root/bin/rustc" \
    RUSTC_WRAPPER="$tools/clif-rustc" RUSTLE_BUILD_CLIF="$plugin" \
    RUSTLE_CLIF_BACKEND="${clif[0]}" RUSTLE_HOSTED=1 RUSTLE_ENGINE=cranelift \
    CC=gcc CXX=g++ AR=gcc-ar RANLIB=gcc-ranlib LD=ld.bfd \
    "$work/bin/cargo" build --manifest-path "$tools/../crates/cli/Cargo.toml" \
        --locked --features resident --bins -j "${JOBS:-3}"
[[ ! -e guard/called && ! -e guard/llvm-called ]]
python3 - "$tools/verify-cranelift.py" <<'PY'
from pathlib import Path
import runpy
import sys

runpy.run_path(sys.argv[1])["audit_loader"](Path("logs"), strict=True)
PY
for exe in cargo-rustle rustle-rustc; do
    audit "build/debug/$exe"
    ln "build/debug/$exe" "bin/$exe"
done
for exe in cargo cargo-rustle rustle-rustc; do
    ln "bin/$exe" "$root/bin/$exe"
done
