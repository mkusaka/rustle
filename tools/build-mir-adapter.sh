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
inputs=()
for crate in $({ crates compiler/cli/verified; crates compiler/backend/build/objects; } | awk '!seen[$0]++'); do
    [[ $crate != compiler/cli/verified ]] || continue
    file=$(root "$crate")
    [[ -f $file ]] || { echo "missing $crate, run build-verified.sh first" >&2; exit 1; }
    spec="$(name "$crate")=$file"
    for dep in $(dependencies "$crate"); do
        spec+=",$(name "$dep")"
    done
    inputs+=("$spec")
done
tmp=$(mktemp -d build/rustle.XXXXXXXX)
trap 'rm -rf -- "$tmp"' EXIT
cp "$adapter" "$tmp/main.rt"
inputs+=("rustle_adapter=$tmp/main.rt,core,std,base,cli,codegen,limits,mir,backend,pool,objects,mir_library,link")
"$compiler" build --unproved --threads "${JOBS:-2}" \
    --library-crates core,os,access,heap,global,alloc,std \
    --crate-name rustle_adapter --output "$output" "${inputs[@]}"
