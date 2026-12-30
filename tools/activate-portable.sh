# Source in Bash from any directory after bootstrap-host.sh and build-portable.sh.
if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
    echo 'Use source tools/activate-portable.sh [host directory] [product directory]' >&2
    exit 2
fi

rustle_activate_portable() {
    local repo host product triple backend cargo_home cargo_bin cwd
    local -a adapters=()
    case $(uname -sm) in
        "Linux x86_64") triple=x86_64-unknown-linux-gnu ;;
        "Linux aarch64") triple=aarch64-unknown-linux-gnu ;;
        *) echo "Expected a Linux x86-64 or AArch64 host" >&2; return 1 ;;
    esac
    repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd) || return 1
    host=$(realpath -e "${1:-$repo/target/host}") || return 1
    product=$(realpath -e "${2:-$repo/target/portable}") || return 1
    for backend in "$product/librustc_codegen_rustle.so" "$product/sysroot/rustle-sysroot.json"; do
        if [[ ! -f "$backend" ]]; then
            echo "Missing ${backend##*/}. Complete the portable build first." >&2
            return 1
        fi
    done
    # PATH would otherwise skip non-executable files and find a rustup
    # proxy or the checkout's ordinary Cargo plugin later in the search.
    if [[ $triple == x86_64-unknown-linux-gnu ]]; then
        adapters=("$repo/target/tools/rustle-mir-adapter")
    fi
    for backend in "$host"/bin/{rustc,rustdoc,cargo} "$product/cargo-rustle" \
                   "${adapters[@]}" "$repo/bin/rustle-rustdoc"; do
        if [[ ! -f "$backend" || ! -x "$backend" ]]; then
            echo "Expected executable ${backend##*/} in the portable setup." >&2
            return 1
        fi
    done
    # The product precedes both the host and rustup on PATH. A reused
    # output directory must not silently select a different toolchain.
    for backend in "$product"/{cargo,rustup,rustc,rustdoc}; do
        if [[ -f $backend && -x $backend ]]; then
            echo "Unexpected ${backend##*/} executable in the portable product" >&2
            return 1
        fi
    done
    # Cargo implicitly searches its home bin *before* PATH unless that
    # directory is listed explicitly. rustup does the same for +ohm, even
    # when only compiler proxies are installed. Keep both behind the
    # selected tools. Preserve Cargo's spelling (including "..").
    cargo_home=${CARGO_HOME-}
    if [[ -z $cargo_home ]]; then
        cargo_home=~
        cargo_home=${cargo_home:+$cargo_home/}.cargo
    fi
    if [[ $cargo_home != /* ]]; then
        cwd=$(pwd -P) || return 1
        cargo_home="$cwd/$cargo_home"
    fi
    cargo_bin=${cargo_home%/}/bin
    if [[ ${3-} == --ohm ]] ||
       [[ -f $cargo_bin/cargo-rustle && -x $cargo_bin/cargo-rustle &&
          ! $cargo_bin/cargo-rustle -ef $product/cargo-rustle ]]; then
        if [[ $cargo_bin == *:* ]]; then
            echo 'Cannot order tools under a Cargo home containing a PATH separator' >&2
            return 1
        fi
        # Keep relative CARGO_HOME and PATH in agreement after a cd.
        export CARGO_HOME="$cargo_home"
        if [[ :$PATH: != *":$cargo_bin:"* ]]; then
            PATH="$PATH:$cargo_bin"
        fi
    fi
    unset CARGO RUSTUP_TOOLCHAIN CARGO_ALIAS_RUSTLE RUSTLE_WRAPPING \
          CARGO_BUILD_RUSTC CARGO_BUILD_RUSTDOC CARGO_BUILD_RUSTC_WRAPPER CARGO_BUILD_RUSTC_WORKSPACE_WRAPPER \
          RUSTC RUSTDOC RUSTC_WRAPPER RUSTC_WORKSPACE_WRAPPER RUSTLE_TOOLCHAIN RUSTLE_CLIF_BACKEND \
          RUSTLE_OHM_MIR RUSTLE_MODE RUSTLE_DRIVER RUSTLE_RESIDENT RUSTLE_PYTHON RUSTUP_TOOLCHAIN_SOURCE
    # Direct cargo-rustle commands have no parent Cargo to set this.
    # Keep the exact host selected above, including out-of-tree builds.
    export CARGO="$host/bin/cargo"
    export RUSTLE_ROOT="$repo" RUSTLE_ENGINE=cranelift
    if (( ${#adapters[@]} )); then
        export RUSTLE_MIR_ADAPTER="${adapters[0]}"
    else
        unset RUSTLE_MIR_ADAPTER
        export RUSTLE_CLIF_ONLY=1
    fi
    export RUSTLE_BACKEND="$product/librustc_codegen_rustle.so" RUSTLE_SYSROOT="$product/sysroot"
    # Match the audited search path. A previous toolchain's shared
    # libraries must not fill gaps in a partial installation.
    export LD_LIBRARY_PATH="$host/lib:$host/lib/rustlib/$triple/lib"
    # Native build scripts can otherwise pick up Clang via cc or c++.
    # Preserve explicit choices and let cc-rs prefer target-specific tools.
    export CC="${CC-gcc}" CXX="${CXX-g++}" AR="${AR-gcc-ar}"
    export RANLIB="${RANLIB-gcc-ranlib}" NM="${NM-gcc-nm}"
    export PATH="$product:$host/bin:$PATH"
}
rustle_activate_portable "$@" || return 1
unset -f rustle_activate_portable
