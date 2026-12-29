#!/usr/bin/env bash
# Sourced for host setup, executed as Cargo's outer compiler wrapper.
if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
    set -euo pipefail
    # Cargo prepends dependency directories for each invocation. When
    # linking rustc-main or cg_clif these include the *new* driver, which
    # shares the seed driver's unversioned librustc_driver.so soname.
    export LD_LIBRARY_PATH="${RUSTLE_SEED_LIB:?}${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
    exec "$(dirname "$0")/clif-rustc" "$@"
fi

# Accept an ldd report on stdin or in a file. Keep resolved paths out of CI.
rustle_unexpected_libraries() {
    local names='libLLVM|libclang|liblld|libLTO[.-]|LLVMgold[.-]|librustc_codegen_llvm|libcompiler[-_]rt'
    grep -Eiq "(^|[[:space:]/])($names)[^/[:space:]]*([[:space:]]|$)|not found" "$@"
}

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
        if rustle_unexpected_libraries <<<"$deps"; then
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
    export RUSTLE_SEED_LIB="$seed/lib"
    export RUSTC_WRAPPER="$tools/host-seed.sh" RUSTLE_BUILD_CLIF="${plugins[0]}"
}

# cc-rs prefers target-specific tool names and combines flags from every
# spelling. Scope these overrides to Cargo's native dependencies. Use env
# because the literal target triple contains hyphens.
rustle_with_gnu_tools() {
    local triple=$1 setting name value
    shift
    local -a settings=(RUSTC_WORKSPACE_WRAPPER=)
    for setting in CC=gcc CXX=g++ AR=gcc-ar RANLIB=gcc-ranlib NM=gcc-nm AS=as LD=ld.bfd \
                   CFLAGS= CXXFLAGS= CPPFLAGS= LDFLAGS= ARFLAGS= RANLIBFLAGS= ASFLAGS= NMFLAGS=; do
        name=${setting%%=*}
        value=${setting#*=}
        settings+=("$setting" "HOST_$setting" "TARGET_$setting"
                   "${name}_$triple=$value" "${name}_${triple//-/_}=$value")
    done
    env "${settings[@]}" "$@"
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

# The official compiler driver still links libLLVM. Use a locally built
# Cranelift backend and GNU assembler for code generation until the new
# compiler can take over. This path must never pass the host seed audit.
rustle_use_stage0_clif() {
    local root=$1 plugin=$2 version
    if [[ ! -f $plugin || ! -f $plugin.rustc-version ]] ||
       ! cmp -s "$plugin.rustc-version" <("$root/bin/rustc" -vV); then
        echo "Expected a matching stamped stage0 Cranelift plugin" >&2
        return 1
    fi
    version=$("$root/bin/rustc" "-Zcodegen-backend=$plugin" -vV) || return 1
    if ! grep -Eq '^Cranelift version: .*[(]rustle-gnu-as-v1[)] ' <<<"$version"; then
        echo "Expected a patched Rustle stage0 Cranelift plugin" >&2
        return 1
    fi
    # Cargo's wrapper does not intercept build scripts that invoke rustc
    # by name or through RUSTC. Give both routes the same selection.
    mkdir "$work/stage0-bin"
    cat >"$work/stage0-bin/rustc" <<'SH'
#!/usr/bin/env bash
set -euo pipefail
# The backend stamp describes the compiler that loads the plugin.
if [[ $# == 1 && $1 == -vV ]]; then exec "$RUSTLE_STAGE0_RUSTC" -vV; fi
selected=0
for arg; do
    case $arg in
        "-Zcodegen-backend=$RUSTLE_BUILD_CLIF") selected=1 ;;
        *codegen-backend*|*codegen_backend*) echo 'Conflicting stage0 backend' >&2; exit 1 ;;
    esac
done
if (( selected )); then
    exec "$RUSTLE_STAGE0_RUSTC" "$@" "-Zcodegen-backend=$RUSTLE_BUILD_CLIF"
fi
exec "$RUSTLE_STAGE0_WRAPPER" "$RUSTLE_STAGE0_RUSTC" "$@"
SH
    chmod +x "$work/stage0-bin/rustc"
    export LD_LIBRARY_PATH="$root/lib:$root/lib/rustlib/x86_64-unknown-linux-gnu/lib"
    export RUSTLE_STAGE0_RUSTC="$root/bin/rustc" RUSTLE_STAGE0_WRAPPER="$tools/clif-rustc"
    export PATH="$work/stage0-bin:$root/bin:$PATH" RUSTC="$work/stage0-bin/rustc"
    export RUSTLE_SEED_LIB="$root/lib" RUSTLE_BUILD_CLIF="$plugin"
    export RUSTC_WRAPPER="$tools/host-seed.sh"
}
