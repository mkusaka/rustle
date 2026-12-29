#!/usr/bin/env bash
# Build only the Cargo frontend pinned by Ohm. No official/nightly seed mode.
set -euo pipefail
if (( $# < 2 )); then
    echo "Usage: tools/build-ohm-cargo.sh CLEAN_SEED NEW_INSTALL_DIR [--repository DIR] [--rust-repository DIR]" >&2
    exit 2
fi
tools=$(realpath -e "$(dirname "$0")")
seed=$(realpath -e "$1")
[[ ! -L $2 && ! -e $2 ]] || { echo "Expected a new Cargo installation" >&2; exit 1; }
dest=$(realpath -m "$2")
shift 2
mkdir -p "$(dirname "$dest")"
work=$(mktemp -d "$(dirname "$dest")/.ohm-cargo.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
python3 "$tools/stage-ohm-cargo.py" "$work/source" "$@"
cd "$work"
mkdir home logs probe product product/bin
python3 "$tools/audit-native.py" --guard-path "$work/guard"
source "$tools/host-seed.sh"
rustle_guard_binutils "$work/guard"

# No inherited Cargo profiles, compiler wrappers, linker flags or rustup.
# Only network settings for fetching the locked registry dependencies survive.
network=()
for var in HTTPS_PROXY HTTP_PROXY ALL_PROXY NO_PROXY https_proxy http_proxy all_proxy no_proxy SSL_CERT_FILE CARGO_HTTP_CAINFO; do
    if [[ -v $var ]]; then network+=("$var=${!var}"); fi
done
env -i HOME="$work/home" PATH="$work/guard:/usr/bin:/bin" LC_ALL=C \
    CARGO_HOME="$work/cargo-home" CARGO_INCREMENTAL=0 CARGO_PROFILE_DEV_DEBUG=0 \
    RUSTC_BOOTSTRAP=1 "${network[@]}" \
    bash -eu -o pipefail -s -- "$tools" "$seed" "${JOBS:-3}" <<'BUILD'
tools=$1 seed=$2 jobs=$3 work=$PWD
source "$tools/host-seed.sh"
# Classify private child logs while they still exist. Report a fixed phase
# even when grep, ldd or a tool exits silently.
phase=seed
diagnose() {
    local status=$?
    if (( status != 0 )); then
        unset LD_DEBUG LD_DEBUG_OUTPUT
        printf 'Ohm check: frontend %s\n' "$phase" >&2
        case "$phase" in
            compile) python3 -I "$tools/ohm-diagnostics.py" "$work/build.log" >&2 ;;
            subcommand) python3 -I "$tools/ohm-diagnostics.py" "$work/probe/smoke.log" >&2 ;;
        esac
    fi
}
trap diagnose EXIT
host=x86_64-unknown-linux-gnu
export LD_DEBUG=libs LD_DEBUG_OUTPUT="$work/logs/loader.seed"
rustle_use_host_seed "$seed" 8eb778d04094d3af4b26580cab327e0413eb1e02
phase=compile
(
    export CFG_RELEASE=1.100.0-dev CFG_RELEASE_CHANNEL=dev CFG_VER_DESCRIPTION=ohm-1.100.0-18
    export CARGO_TARGET_DIR="$work/target" LD_DEBUG_OUTPUT="$work/logs/loader.build"
    # Keep curl. The opt-in ohm-defaults feature selects Wild on Linux.
    rustle_with_gnu_tools "$host" "$seed/bin/cargo" build --locked --manifest-path source/Cargo.toml \
        -p cargo --bin cargo --no-default-features --features http-transport-curl \
        --message-format=json-render-diagnostics -j "$jobs" >events 2>build.log
) || { echo "Pinned Ohm Cargo build failed" >&2; exit 1; }
unset LD_DEBUG LD_DEBUG_OUTPUT
phase=artifact
python3 - <<'PY'
import json
from pathlib import Path

with open("events") as events:
    artifacts = [event for event in map(json.loads, events)
                 if event["reason"] == "compiler-artifact" and
                 event["target"]["name"] == "cargo" and event["target"]["kind"] == ["bin"]]
if (len(artifacts) != 1 or "ohm-defaults" in artifacts[0]["features"] or
        "http-transport-curl" not in artifacts[0]["features"] or
        not Path("target/debug/cargo").samefile(artifacts[0]["executable"])):
    raise SystemExit("Unexpected Ohm Cargo artifact or features")
PY
ln target/debug/cargo product/bin/cargo
cargo="$work/product/bin/cargo"
phase=libraries
env -u LD_LIBRARY_PATH ldd "$cargo" >deps
if rustle_unexpected_libraries deps; then
    echo "Unexpected Ohm Cargo runtime dependency" >&2
    exit 1
fi
# Exercise the external subcommand protocol before installing Rustle itself.
# The subcommand must delegate to the new frontend, even with seed Cargo on PATH.
cat >probe/cargo-rustle <<'SH'
#!/bin/sh
set -eu
[ "$#" = 2 ] && [ "$1" = rustle ] && [ "$2" = run ] || exit 1
[ "$CARGO" -ef "$EXPECTED_CARGO" ]
exec "$CARGO" --offline run --quiet
SH
chmod +x probe/cargo-rustle
mkdir probe/src
printf '[package]\nname="ohm_probe"\nversion="0.1.0"\nedition="2024"\n[workspace]\n' >probe/Cargo.toml
echo 'fn main() { println!("ohm cargo ok"); }' >probe/src/main.rs
export PATH="$work/product/bin:$work/probe:$PATH" EXPECTED_CARGO="$cargo"
export LD_DEBUG=libs LD_DEBUG_OUTPUT="$work/logs/loader.smoke"
cd probe
phase=version
"$cargo" -vV >version
grep -Eq '^cargo 1\.100\.0-dev \(3abfb6976 [0-9-]+\) \(ohm-1\.100\.0-18\)$' version
phase=revision
grep -Fxq 'commit-hash: 3abfb697692377d6b9228c1581127155f88e2ff2' version
phase=flags
"$cargo" -Zhelp >flags
grep -Fq 'ohm-defaults' flags
grep -Fq 'ohm-shared-stages' flags
phase=subcommand
rustle_with_gnu_tools "$host" "$cargo" rustle run >result 2>smoke.log
phase=output
grep -Fxq 'ohm cargo ok' result
BUILD

if [[ -e guard/called || -e guard/llvm-called ]]; then
    echo 'Ohm check: frontend guard' >&2
    exit 1
fi
python3 - "$tools/verify-cranelift.py" <<'PY'
from pathlib import Path
import runpy
import sys

compile_stage = {"cargo": (), "rustc": ("librustc_driver", "librustc_codegen_cranelift")}
try:
    runpy.run_path(sys.argv[1])["audit_loader"](
        Path("logs"), strict=True, rebuilding=True,
        stages={"seed": {"rustdoc": ()}, "build": compile_stage, "smoke": {**compile_stage, "ohm_probe": ()}},
    )
except (OSError, RuntimeError) as error:
    print("Ohm check: frontend loader", file=sys.stderr)
    if isinstance(error, RuntimeError):
        raise SystemExit(str(error)) from None
    raise SystemExit("Could not audit loader trace") from None
PY
[[ ! -e $dest && ! -L $dest ]]
mv -T product "$dest"
echo "Verified pinned Ohm Cargo with Cranelift and GNU tools (ohm-defaults disabled)"
