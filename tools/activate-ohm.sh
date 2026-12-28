# Source from a rustup shell after tools/link-toolchain.sh.
if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
    echo 'Use source tools/activate-ohm.sh [registered Rustle toolchain]' >&2
    exit 2
fi

rustle_activate_ohm() {
    local name=${1:-rustle} repo cargo bundle product original_path=$PATH version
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
    source "$repo/tools/activate-portable.sh" "$bundle/host" "$product" || return 1
    # Keep rustup's cargo proxy ahead of the host's plain cargo. Cargo
    # must resolve cargo-rustle from the portable distribution.
    export PATH="$product:$original_path" RUSTLE_TOOLCHAIN="$name"
}
rustle_activate_ohm "$@" || return 1
unset -f rustle_activate_ohm
