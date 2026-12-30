#!/usr/bin/env bash
# Compare the target's prebuilt standard library on both code generators.
set -euo pipefail
loader="${QEMU_S390X_LD_PREFIX:-${QEMU_LD_PREFIX:-/usr/s390x-linux-gnu}}"
rustc=$(realpath -e "${1:?expected pinned rustc}")
plugin=$(realpath -e "${2:?expected matching backend}")
source=$(realpath -e "${BASH_SOURCE[0]%.sh}.rs")
atomic=$(dirname "$source")/test-atomic-contention.rs
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
cd "$work"
flags=(--edition=2024 --target=s390x-unknown-linux-gnu -Clinker=s390x-linux-gnu-gcc
       -Clink-arg=-fuse-ld=bfd --crate-name=sx)
for level in 0 3; do
    for engine in llvm rustle; do
        backend=$plugin
        if [[ $engine == llvm ]]; then backend=llvm; fi
        for mode in run test; do
            kind=(-Cpanic=abort)
            args=()
            if [[ $mode == test ]]; then
                kind=(--test -Cpanic=unwind)
                args=(--test-threads=1 --quiet)
            fi
            "$rustc" "${flags[@]}" "-Zcodegen-backend=$backend" "-Copt-level=$level" \
                "${kind[@]}" "$source" -o app
            timeout 60 qemu-s390x -L "$loader" \
                ./app "${args[@]}" >"$engine.$mode"
            if [[ $mode == run ]]; then
                grep -Fxq 's390x 1023 (7, 23)' "$engine.$mode"
            else
                grep -Fq '2 passed; 0 failed' "$engine.$mode"
            fi
        done
        "$rustc" "${flags[@]}" "-Zcodegen-backend=$backend" "-Copt-level=$level" \
            -Cpanic=abort "$atomic" -o contention
        if [[ $engine == rustle ]]; then
            s390x-linux-gnu-objdump -d contention >disassembly
            grep -Eq '[[:space:]]cdsg[[:space:]]' disassembly
            grep -q '<__rustle_cdsg_' disassembly
        fi
        timeout 120 qemu-s390x -L "$loader" ./contention
    done
    cmp llvm.run rustle.run
    echo "s390x std, TLS, unwind and atomic contention passed at O$level"
done
