# Shared setup for binaries using the Ohm driver's compiler-private crates.
# Source from a staging script with root, host, work and tools already set.
seed_revision=8eb778d04094d3af4b26580cab327e0413eb1e02
seed=
stage0=
if [[ -n ${RUSTLE_HOST_SEED:-} ]]; then
    seed=$(realpath -e "$RUSTLE_HOST_SEED")
    host_std=$(realpath -e "${RUSTLE_OHM_HOST_STD:-$seed/lib/rustlib/$host/lib}")
    seed_libs="$seed/lib:$seed/lib/rustlib/$host/lib"
    private=$(realpath -e "${RUSTLE_OHM_PRIVATE:-$root/lib/rustlib/$host/lib}")
    if [[ -n ${RUSTLE_STAGE0_CLIF:-} ]]; then
        deps=$(LD_LIBRARY_PATH="$seed_libs" ldd "$seed/bin/rustc")
        # An inherited plugin setting cannot exempt a clean seed from tracing.
        if grep -Eq '(^|[[:space:]/])libLLVM[^/[:space:]]*[[:space:]]+=>' <<<"$deps"; then
            stage0=$(realpath -e "$RUSTLE_STAGE0_CLIF")
        fi
    fi
fi

# Run in a subshell to keep the seed library search path out of runtime checks.
rustle_ohm_private() {
    local sysroot libs file
    sysroot="$root"
    if [[ -n $seed ]]; then
        # Set the seed loader path before even the helper's first -vV.
        # Seed and staged compiler can share a driver soname.
        export LD_LIBRARY_PATH="$seed_libs"
        if [[ -n $stage0 ]]; then
            echo "Stock LLVM-linked stage0 compiles $1. This seed compilation is outside the loader audit." >&2
            unset LD_DEBUG LD_DEBUG_OUTPUT
            rustle_use_stage0_clif "$seed" "$stage0"
            "$RUSTC" -vV | grep -Fx "commit-hash: $seed_revision" >/dev/null ||
                fail "Expected the pinned stage0 compiler for $1"
        else
            rustle_use_host_seed "$seed" "$seed_revision" --building-rustdoc
        fi
        sysroot="$work/compile"
        libs="$sysroot/lib/rustlib/$host/lib"
        mkdir -p "$libs"
        rustle_copy_host_std "$host_std" "$libs"
        for file in "$libs"/libstd-*.so; do
            cmp -s "$file" "$root/lib/${file##*/}" || fail "Ohm driver requires its original host std"
        done
        # The staged target has paired rlibs and metadata. Compiler-private
        # metadata is installed without rlibs alongside the driver's dylibs.
        for file in "$private"/*.rmeta; do
            [[ -f $file && ! -f ${file%.rmeta}.rlib ]] || continue
            ln -s "$file" "$libs/"
        done
        ln -s "$root/lib"/librustc_driver*.so "$libs/"
        for file in "$private"/*.so; do
            [[ -f $file && ${file##*/} != libstd-*.so && ${file##*/} != librustc_driver*.so ]] || continue
            ln -s "$file" "$libs/"
        done
        export CARGO_ENCODED_RUSTFLAGS="-Awarnings"$'\x1f'"--sysroot=$sysroot"
        export LD_LIBRARY_PATH="$LD_LIBRARY_PATH:$libs"
    fi
    "$RUSTC_WRAPPER" "$RUSTC" --sysroot "$sysroot" --crate-name probe --emit=metadata - <<'RS'
#![feature(rustc_private, test)]
extern crate rustc_driver;
extern crate rustc_interface;
extern crate rustc_macros;
extern crate test;
fn main() {}
RS
}
