#!/usr/bin/env bash
# Tested with the Rattle Foundation Preview 4 compiler and the source tree
# from anthropics/rattle at 3237c1496bb7566637d2bacf51c67d8c984d4e56.
# Run tools/build-verified.sh first to generate that checkout's tables.
set -euo pipefail
if (( $# != 2 )); then
    echo "usage: RUSTLE_RATTLE=rattle $0 RATTLE_SOURCE OUTPUT" >&2
    exit 2
fi
compiler=$(type -P "${RUSTLE_RATTLE:-rattle}") || { echo "missing Rattle compiler" >&2; exit 1; }
compiler=$(realpath "$compiler")
adapter=$(realpath "$(dirname "$0")/mir-adapter.rt")
output=$(realpath -m "$2")
cd "$1"
# shellcheck source=/dev/null
source bootstrap/steps.sh
tmp=$(mktemp -d build/rustle.XXXXXXXX)
trap 'rm -rf -- "$tmp"' EXIT
# Only the unproved adapter uses smaller relink reserves. Rattle emits a
# replacement image when edits exhaust the space available for patches.
case ${RUSTLE_FULL_RESERVE:-0} in
    0)
        cp -RL compiler/limits/src "$tmp/limits"
        resize_reserve() {
            local decl="pub const $1: $2 =" lib="$tmp/limits/lib.rt"
            if [[ $(grep -Fxc "$decl $3;" "$lib") != 1 ]]; then
                echo "unexpected Rattle $1, check compiler version or set RUSTLE_FULL_RESERVE=1" >&2
                exit 1
            fi
            sed -i "s/^$decl $3;\$/$decl $4;/" "$lib"
        }
        resize_reserve SPARE_CODE_BYTES usize '4 << 20' '64 << 10'
        resize_reserve SPARE_DATA_BYTES usize '1 << 20' '16 << 10'
        resize_reserve SPARE_POINTERS usize 8192 128
        resize_reserve SPARE_SYMBOLS u64 8192 128
        ;;
    1) ;;
    *) echo "RUSTLE_FULL_RESERVE must be 0 or 1" >&2; exit 2 ;;
esac
inputs=()
for crate in $({ crates compiler/cli/verified; crates compiler/backend/build/objects; } | awk '!seen[$0]++'); do
    [[ $crate != compiler/cli/verified ]] || continue
    file=$(root "$crate")
    [[ -f $file ]] || { echo "missing $crate, run build-verified.sh first" >&2; exit 1; }
    if [[ $crate == compiler/limits && -d $tmp/limits ]]; then
        [[ $file == compiler/limits/src/lib.rt ]] || { echo "unexpected limits root" >&2; exit 1; }
        file="$tmp/limits/lib.rt"
    fi
    spec="$(name "$crate")=$file"
    for dep in $(dependencies "$crate"); do
        spec+=",$(name "$dep")"
    done
    inputs+=("$spec")
done
cp "$adapter" "$tmp/main.rt"
cp "$(dirname "$adapter")/hosted.rt" "$tmp/hosted.rt"
inputs+=("rustle_adapter=$tmp/main.rt,core,std,base,cli,codegen,limits,mir,backend,pool,objects,mir_library,link,o3_worker,flat,layout,x64_backend")
"$compiler" build --unproved --threads "${JOBS:-2}" \
    --library-crates core,os,access,heap,global,alloc,std \
    --crate-name rustle_adapter --output "$output" "${inputs[@]}"
