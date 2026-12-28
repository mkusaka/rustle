# Sourced by bootstrap-host.sh and the isolated seed smoke test.
rustle_use_host_seed() {
    local seed=$1 expected=$2 triple=x86_64-unknown-linux-gnu
    local lib=$seed/lib/rustlib/$triple file deps version
    local plugins=("$lib"/codegen-backends/librustc_codegen_cranelift*.so)
    if [[ ${#plugins[@]} != 1 || ! -f ${plugins[0]} ]]; then
        echo "Expected one staged Cranelift backend" >&2
        return 1
    fi
    export LD_LIBRARY_PATH="$seed/lib:$lib/lib"
    # During the second step rustdoc has yet to be linked.
    for file in "$seed/bin/cargo" "$seed/bin/rustc" "${plugins[0]}"; do
        deps=$(ldd "$file") || return 1
        if grep -Eiq 'libLLVM|libclang|not found' <<<"$deps"; then
            echo "Unexpected runtime dependency of seed ${file##*/}" >&2
            return 1
        fi
    done
    version=$("$seed/bin/rustc" -vV) || return 1
    if ! grep -Fxq "commit-hash: $expected" <<<"$version" ||
       ! grep -Fxq "host: $triple" <<<"$version" ||
       ! grep -q '^Cranelift version:' <<<"$version"; then
        echo "Expected the pinned Cranelift host" >&2
        return 1
    fi
    export PATH="$seed/bin:$PATH" RUSTC="$seed/bin/rustc"
    export RUSTC_WRAPPER="$tools/clif-rustc" RUSTLE_BUILD_CLIF="${plugins[0]}"
}

# This host layout only supplies rlibs for std. Leave behind private
# compiler metadata, plugins and the unsupported sanitizer runtimes.
rustle_copy_host_std() {
    local from=$1 to=$2 archive
    for archive in "$from"/*.rlib; do
        cp "$archive" "${archive%.rlib}.rmeta" "$to/"
    done
    cp "$from"/libstd-*.so "$to/"
}
