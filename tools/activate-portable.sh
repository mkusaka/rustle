# Source in Bash from any directory after bootstrap-host.sh and build-portable.sh.
if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
    echo 'Use source tools/activate-portable.sh [host directory] [product directory]' >&2
    exit 2
fi

rustle_activate_portable() {
    local repo host product triple backend
    triple=x86_64-unknown-linux-gnu
    repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd) || return 1
    host=$(realpath -e "${1:-$repo/target/host}") || return 1
    product=$(realpath -e "${2:-$repo/target/portable}") || return 1
    for backend in "$host"/bin/{rustc,rustdoc,cargo} "$product/cargo-rustle" \
                   "$product/librustc_codegen_rustle.so" "$product/sysroot/rustle-sysroot.json" \
                   "$repo/target/tools/rustle-mir-adapter"; do
        if [[ ! -f "$backend" ]]; then
            echo "Missing ${backend##*/}. Complete the portable build first." >&2
            return 1
        fi
    done
    unset RUSTC RUSTDOC RUSTC_WRAPPER RUSTC_WORKSPACE_WRAPPER RUSTLE_TOOLCHAIN RUSTLE_CLIF_BACKEND \
          RUSTLE_OHM_MIR RUSTLE_MODE RUSTLE_DRIVER RUSTLE_RESIDENT RUSTLE_PYTHON RUSTUP_TOOLCHAIN_SOURCE
    export RUSTLE_ROOT="$repo" RUSTLE_ENGINE=cranelift
    export RUSTLE_MIR_ADAPTER="$repo/target/tools/rustle-mir-adapter"
    export RUSTLE_BACKEND="$product/librustc_codegen_rustle.so" RUSTLE_SYSROOT="$product/sysroot"
    export LD_LIBRARY_PATH="$host/lib:$host/lib/rustlib/$triple/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
    export PATH="$product:$host/bin:$PATH"
}
rustle_activate_portable "$@" || return 1
unset -f rustle_activate_portable
