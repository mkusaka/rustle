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
host=x86_64-unknown-linux-gnu
libs="$root/lib/rustlib/$host"
fail() { echo "$1" >&2; exit 1; }
: "${RUSTLE_HOST_SEED:?Expected the Ohm compiler build seed}"
: "${RUSTLE_OHM_PRIVATE:?Expected matching Ohm private metadata}"
source "$tools/ohm-private.sh"
[[ $cargo == "$(realpath -e "$seed/bin/cargo")" ]] || fail "Unexpected Ohm build Cargo"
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
        --locked --features resident --bin cargo-rustle -j "${JOBS:-3}"

# Only the listener links rustc_driver. Its private crates use the ABI of
# the compiler that built Ohm, not the target ABI used for cargo-rustle.
# Adapt the single renamed entry point in a private copy, leaving regular
# nightly builds and the pinned Cargo dependency graph untouched.
mkdir -p cli/src/bin
cp "$tools/../crates/cli"/Cargo.{toml,lock} cli/
for crate in transport codegen; do
    ln -s "$tools/../crates/$crate" "$crate"
done
python3 - "$tools/../crates/cli/src/bin/rustle-rustc.rs" <<'PY'
from pathlib import Path
import sys

source = Path(sys.argv[1]).read_text()
call = "rustc_driver::compiler_entrypoint(&args,"
if source.count(call) != 1:
    raise SystemExit("Unexpected resident compiler entry point")
Path("cli/src/bin/rustle-rustc.rs").write_text(source.replace(call, "rustc_driver::run_compiler(&args,"))
PY
(
    export HOME="$work/home" CARGO_HOME="$work/cargo-home" LC_ALL=C
    export PATH="$work/bin:$work/guard:/usr/bin:/bin" RUSTC_BOOTSTRAP=1
    export CARGO_TARGET_DIR="$work/resident" CARGO_BUILD_BUILD_DIR="$work/resident"
    export CARGO_INCREMENTAL=0 CARGO_PROFILE_DEV_DEBUG=0
    unset RUSTFLAGS CARGO_BUILD_TARGET RUSTC_WORKSPACE_WRAPPER CARGO_BUILD_RUSTC
    unset CARGO_TARGET_X86_64_UNKNOWN_LINUX_GNU_LINKER
    export LD_DEBUG=libs LD_DEBUG_OUTPUT="$work/logs/loader"
    rustle_ohm_private rustle-rustc
    rustle_with_gnu_tools "$host" "$work/bin/cargo" build --manifest-path "$work/cli/Cargo.toml" \
        --frozen --features resident --bin rustle-rustc -j "${JOBS:-3}"
)
ln build/debug/cargo-rustle bin/
ln resident/debug/rustle-rustc bin/
audit bin/cargo-rustle
audit bin/rustle-rustc
grep -Fq "=> $root/lib/librustc_driver" deps || fail "Expected the staged Ohm driver for rustle-rustc"
# An empty request list exercises startup without invoking the compiler.
: >requests
LD_DEBUG=libs LD_DEBUG_OUTPUT="$work/logs/loader" timeout 15 bin/rustle-rustc | grep -Fxq ready
[[ ! -e guard/called && ! -e guard/llvm-called ]]
python3 - "$tools/verify-cranelift.py" <<'PY'
from pathlib import Path
import runpy
import sys

runpy.run_path(sys.argv[1])["audit_loader"](Path("logs"), strict=True)
PY
for exe in cargo cargo-rustle rustle-rustc; do
    ln "bin/$exe" "$root/bin/$exe"
done
