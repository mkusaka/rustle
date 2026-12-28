#!/usr/bin/env bash
# Build Rattle's "verified" filter for experiments, without generating a verdict.
# Use a trusted checkout. Its bootstrap helpers regenerate files under build/.
set -euo pipefail

if (( $# != 2 )); then
    echo "usage: RUSTLE_RATTLE=rattle $0 RATTLE_SOURCE OUTPUT" >&2
    exit 2
fi
compiler=$(type -P "${RUSTLE_RATTLE:-rattle}") || { echo "missing Rattle compiler" >&2; exit 1; }
compiler=$(realpath "$compiler")
output=$(realpath -m "$2")
command -v antt >/dev/null || { echo "missing antt on PATH" >&2; exit 1; }
cd "$1"
# shellcheck source=/dev/null
source bootstrap/steps.sh
generate_sources

inputs=()
for crate in $(crates compiler/cli/verified); do
    file=$(root "$crate")
    [[ -f $file ]] || { echo "missing crate root for $crate" >&2; exit 1; }
    spec="$(name "$crate")=$file"
    for dep in $(dependencies "$crate"); do
        spec+=",$(name "$dep")"
    done
    inputs+=("$spec")
done

"$compiler" build --unproved --threads "${JOBS:-4}" \
    --library-crates core,os,access,heap,global,alloc,std \
    --crate-name verified --output "$output" "${inputs[@]}"
