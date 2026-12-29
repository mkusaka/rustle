# Source from a rustup shell after tools/link-toolchain.sh.
if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
    echo 'Use source tools/activate-ohm.sh [registered Rustle toolchain]' >&2
    exit 2
fi

rustle_activate_ohm() {
    local name=${1:-rustle} repo cargo bundle product search_path version tool
    repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P) || return 1
    version=$(cargo +ohm -V) || {
        echo "Start in a rustup shell with Ohm registered as ohm" >&2
        return 1
    }
    if [[ $version != *"(ohm-"* ]]; then
        echo "Expected Ohm Cargo from cargo +ohm" >&2
        return 1
    fi
    cargo=$(rustup which --toolchain "$name" cargo) || return 1
    cargo=$(realpath -e "$cargo") || return 1
    bundle=$(dirname "$(dirname "$cargo")")
    if [[ ! $bundle/repo -ef $repo || ! -L $bundle/host || ! -L $bundle/product ]]; then
        echo "Use a Rustle toolchain registered by this checkout's tools/link-toolchain.sh" >&2
        return 1
    fi
    product=$(realpath -e "$bundle/product") || return 1
    # A build script may invoke bare rustc/rustdoc instead of Cargo's
    # RUSTC/RUSTDOC. Ohm sets RUSTUP_TOOLCHAIN=ohm, so leaving the rustup
    # proxies first would load Ohm's LLVM even for a Cranelift build.
    # Prepare the compiler-only directory on first activation, including
    # for previously registered bundles. Never shadow the Cargo proxy.
    if [[ -L $bundle/compilers ]]; then
        echo 'Expected a private compiler directory in the Rustle bundle' >&2
        return 1
    fi
    mkdir -p "$bundle/compilers" || return 1
    for tool in cargo rustup; do
        if [[ -f $bundle/compilers/$tool && -x $bundle/compilers/$tool ]]; then
            echo "Unexpected $tool executable in the compiler directory" >&2
            return 1
        fi
    done
    for tool in rustc rustdoc; do
        if [[ ! -e $bundle/compilers/$tool ]]; then
            ln -s "../bin/$tool" "$bundle/compilers/$tool" 2>/dev/null || true
        fi
        if [[ ! $bundle/compilers/$tool -ef $bundle/host/bin/$tool ]]; then
            echo "Expected Rustle $tool in the compiler directory" >&2
            return 1
        fi
    done
    source "$repo/tools/activate-portable.sh" "$bundle/host" "$product" --ohm || return 1
    # Keep rustup's cargo proxy ahead of the host's plain cargo. Cargo
    # must resolve cargo-rustle from the portable distribution.
    # Remove the portable prefix but keep any Cargo home entry at the end.
    search_path=${PATH#"$product:${CARGO%/*}:"}
    unset CARGO
    export PATH="$product:$bundle/compilers:$search_path" RUSTLE_TOOLCHAIN="$name"
}
rustle_activate_ohm "$@" || return 1
unset -f rustle_activate_ohm
