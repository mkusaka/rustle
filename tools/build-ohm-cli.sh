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
host=$(rustle_host_triple)
libs="$root/lib/rustlib/$host"
fail() { echo "$1" >&2; exit 1; }
: "${RUSTLE_HOST_SEED:?Expected the Ohm compiler build seed}"
: "${RUSTLE_OHM_PRIVATE:?Expected matching Ohm private metadata}"
source "$tools/ohm-private.sh"
[[ $cargo == "$(realpath -e "$seed/bin/cargo")" ]] || fail "Unexpected Ohm build Cargo"
clif=("$libs"/codegen-backends/librustc_codegen_cranelift*.so)
[[ ${#clif[@]} == 1 && -f ${clif[0]}.rustc-version ]]
runtime=(bin/rustle-{cli.py,driver,rustdoc,wrapper} bin/selected/rust{c,doc}
         rustle/{__init__,codegen,daemon,direct,engine,mixed,verified}.py
         tools/{coverage.py,pgo.py,native_flags.py,native-coverage.c,xray.py,xray.c,xray-entry.c})
for path in bin/{cargo,cargo-rustle,rustle-rustc,selected} rustle tools "${runtime[@]}"; do
    [[ ! -e $root/$path && ! -L $root/$path ]]
done
work=$(mktemp -d "$root/.cli.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
mkdir "$work/logs" "$work/home" "$work/bin"
cp "$cargo" "$work/bin/cargo"
cd "$work"
python3 "$tools/audit-native.py" --guard-path "$work/guard"
rustle_guard_binutils "$work/guard"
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
    LD_LIBRARY_PATH="$LD_LIBRARY_PATH" LD_DEBUG=libs LD_DEBUG_OUTPUT="$work/logs/loader.consumer" \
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
    unset CARGO_TARGET_X86_64_UNKNOWN_LINUX_GNU_LINKER CARGO_TARGET_AARCH64_UNKNOWN_LINUX_GNU_LINKER
    export LD_DEBUG=libs LD_DEBUG_OUTPUT="$work/logs/loader"
    rustle_ohm_private rustle-rustc
    if [[ -z $stage0 ]]; then export LD_DEBUG_OUTPUT="$work/logs/loader.seed"; fi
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
LD_DEBUG=libs LD_DEBUG_OUTPUT="$work/logs/loader.listener" timeout 15 "$work/bin/rustle-rustc" | grep -Fxq ready
# The native CLI also delegates bare compiler calls by build scripts to
# bin/selected, and doctor/help to Python. Ship only those runtime files.
mkdir bin/selected rustle tools
for path in "${runtime[@]}"; do
    cp "$tools/../$path" "$path"
done
ln "$root/rustle-sysroot.json" .
ln "$root/bin/rustc" bin/
ln -s "$root/lib" lib
# Launch from a separate working directory and a fresh installation path
# with neither checkout variables nor user site packages on the search path.
(
    cd home
    env -i HOME="$PWD" PATH="$work/bin:$work/guard:/usr/bin:/bin" LC_ALL=C \
        CARGO_HOME="$work/cargo-home" PYTHONDONTWRITEBYTECODE=1 PYTHONNOUSERSITE=1 \
        LD_LIBRARY_PATH="$LD_LIBRARY_PATH" LD_DEBUG=libs LD_DEBUG_OUTPUT="$work/logs/loader.help" \
        "$work/bin/cargo" rustle help >help
    grep -Fq 'cargo [+toolchain] rustle build|run' help
    env -i HOME="$PWD" PATH="$work/guard:/usr/bin:/bin" LC_ALL=C \
        LD_DEBUG=libs LD_DEBUG_OUTPUT="$work/logs/loader.imports" \
        python3 -IB - "$work/bin/rustle-driver" <<'PY'
from pathlib import Path
import runpy
import sys

launcher = Path(sys.argv[1])
runpy.run_path(str(launcher))
from rustle import codegen, daemon, direct, engine, mixed, verified

for module in (codegen, daemon, direct, engine, mixed, verified):
    if Path(module.__file__).resolve().parent != launcher.parents[1] / "rustle":
        raise SystemExit("Expected staged Python modules")
PY
)
[[ ! -e guard/called && ! -e guard/llvm-called ]]
python3 - "$tools/verify-cranelift.py" "${stage0:+stock}" <<'PY'
from pathlib import Path
import runpy
import sys

stages = {
    "consumer": {"cargo": (), "rustc": ("librustc_driver", "librustc_codegen_rustle", "librustc_codegen_cranelift")},
    "listener": {"rustle-rustc": ("librustc_driver",)},
    "help": {"cargo": (), "cargo-rustle": (), "python3": ()},
    "imports": {"python3": ()},
}
if not sys.argv[2]:
    stages["seed"] = {"cargo": (), "rustc": ("librustc_driver", "librustc_codegen_cranelift")}
runpy.run_path(sys.argv[1])["audit_loader"](Path("logs"), strict=True, stages=stages)
PY
mkdir "$root/bin/selected" "$root/rustle" "$root/tools"
for path in "${runtime[@]}" bin/{cargo,rustle-rustc,cargo-rustle}; do
    ln "$path" "$root/$path"
done
