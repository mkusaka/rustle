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

# While rustdoc is being built, neither bare invocations nor Cargo's
# RUSTDOC may fall through to the nightly installed later on PATH.
rustle_pending_rustdoc() {
    local guard=$work/pending-doc
    mkdir -p "$guard" || return 1
    if [[ ! -e $guard/rustdoc ]]; then
        printf '#!/bin/sh\necho "Rustdoc is not yet staged" >&2\nexit 1\n' >"$guard/rustdoc" || return 1
        chmod +x "$guard/rustdoc" || return 1
    fi
    export PATH="$guard:$PATH" RUSTDOC="$guard/rustdoc"
}

# Select the running Linux host before reading any seed executable.
# Cross-target libraries must never change the compiler loader search path.
rustle_host_triple() {
    case $(uname -sm) in
        "Linux x86_64") echo x86_64-unknown-linux-gnu ;;
        "Linux aarch64") echo aarch64-unknown-linux-gnu ;;
        *) echo "Expected a Linux x86-64 or AArch64 host" >&2; return 1 ;;
    esac
}

rustle_use_host_seed() {
    local seed=$1 expected=$2 triple
    triple=$(rustle_host_triple) || return 1
    local lib=$seed/lib/rustlib/$triple file deps version
    local plugins=("$lib"/codegen-backends/librustc_codegen_cranelift*.so)
    if [[ ${#plugins[@]} != 1 || ! -f ${plugins[0]} ]]; then
        echo "Expected one staged Cranelift backend" >&2
        return 1
    fi
    export LD_LIBRARY_PATH="$seed/lib:$lib/lib"
    local -a binaries=("$seed/bin/cargo" "$seed/bin/rustc" "${plugins[0]}")
    if [[ ${3-} != --building-rustdoc ]]; then
        if [[ ! -f $seed/bin/rustdoc || ! -x $seed/bin/rustdoc ]]; then
            echo "Expected an executable seed rustdoc" >&2
            return 1
        fi
        binaries+=("$seed/bin/rustdoc")
    fi
    for file in "${binaries[@]}"; do
        deps=$(ldd "$file") || return 1
        if rustle_unexpected_libraries <<<"$deps"; then
            echo "Unexpected runtime dependency of seed ${file##*/}" >&2
            return 1
        fi
    done
    for file in rustc rustdoc; do
        if [[ $file == rustdoc && ${3-} == --building-rustdoc ]]; then continue; fi
        version=$("$seed/bin/$file" -vV) || return 1
        if ! grep -Fxq "binary: $file" <<<"$version" ||
           ! grep -Fxq "commit-hash: $expected" <<<"$version" ||
           ! grep -Fxq "host: $triple" <<<"$version" ||
           ! grep -q '^Cranelift version:' <<<"$version"; then
            echo "Expected the pinned Cranelift host $file" >&2
            return 1
        fi
    done
    export PATH="$seed/bin:$PATH" RUSTC="$seed/bin/rustc"
    unset CARGO_BUILD_RUSTDOC RUSTDOCFLAGS CARGO_BUILD_RUSTDOCFLAGS
    export CARGO_ENCODED_RUSTDOCFLAGS=''
    if [[ ${3-} == --building-rustdoc ]]; then
        rustle_pending_rustdoc || return 1
    else
        export RUSTDOC="$seed/bin/rustdoc"
    fi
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
    local root=$1 plugin=$2 version triple
    triple=$(rustle_host_triple) || return 1
    if [[ ! -f $plugin || ! -f $plugin.rustc-version ]] ||
       ! cmp -s "$plugin.rustc-version" <("$root/bin/rustc" -vV); then
        echo "Expected a matching stamped stage0 Cranelift plugin" >&2
        return 1
    fi
    version=$("$root/bin/rustc" "-Zcodegen-backend=$plugin" -vV) || return 1
    if ! grep -Fxq "host: $triple" <<<"$version" ||
       ! grep -Eq '^Cranelift version: .*[(]rustle-gnu-as-v1[)] ' <<<"$version"; then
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
    export LD_LIBRARY_PATH="$root/lib:$root/lib/rustlib/$triple/lib"
    export RUSTLE_STAGE0_RUSTC="$root/bin/rustc" RUSTLE_STAGE0_WRAPPER="$tools/clif-rustc"
    export PATH="$work/stage0-bin:$root/bin:$PATH" RUSTC="$work/stage0-bin/rustc"
    rustle_pending_rustdoc || return 1
    export RUSTLE_SEED_LIB="$root/lib" RUSTLE_BUILD_CLIF="$plugin"
    export RUSTC_WRAPPER="$tools/host-seed.sh"
}

# Call before enabling loader tracing so every nested GNU tool uses the
# GCC plugin, including when the compiler or Cargo invokes ar by name.
rustle_guard_binutils() {
    local guard=$1 plugin name tool
    # GNU BFD tools can dlopen every installed plugin (including LLVMgold)
    # even for an ordinary ELF file. Select GCC's plugin explicitly. Use
    # absolute binutils paths because gcc-nm may look up nm on PATH again.
    # This probe precedes both PATH interposition and loader tracing.
    if [[ -e $guard/gcc ]]; then
        echo 'Expected GNU gcc for the host rebuild' >&2
        exit 1
    fi
    plugin=$(gcc -print-file-name=liblto_plugin.so)
    [[ $plugin == /* && -f $plugin ]] || { echo 'Missing GCC linker plugin' >&2; exit 1; }
    for name in nm ar ranlib; do
        if [[ -e $guard/$name ]]; then
            echo "Expected GNU binutils for the host rebuild" >&2
            exit 1
        fi
        tool=$(realpath -e "$(type -P "$name")")
        printf '#!/usr/bin/env bash\nexec %q --plugin=%q "$@"\n' "$tool" "$plugin" >"$guard/$name"
        chmod +x "$guard/$name"
    done
}

# Input archives require an independently trusted digest. Always unpack
# a private snapshot. The caller audits the host before executing it.
rustle_unpack_seed() {
    local seed=$1 work=$2
    if [[ ! ${RUSTLE_SEED_SHA256:-} =~ ^[[:xdigit:]]{64}$ ]]; then
        echo 'An archived seed requires a trusted RUSTLE_SEED_SHA256 digest' >&2
        return 2
    fi
    # Hash and extract the same private snapshot. Neither archive members
    # nor seed executables are consulted until its digest matches.
    cp -- "$seed" "$work/seed.tar.xz"
    if ! (cd "$work" && printf '%s  seed.tar.xz\n' "$RUSTLE_SEED_SHA256" | sha256sum -c --status); then
        echo 'Host seed archive checksum mismatch' >&2
        exit 1
    fi
    unset RUSTLE_SEED_SHA256
    seed="$work/seed"
    mkdir "$seed"
    python3 - "$work/seed.tar.xz" "$seed" <<'PYTHON'
import lzma
import sys
import tarfile

try:
    with tarfile.open(sys.argv[1], "r:xz") as archive:
        archive.extractall(sys.argv[2], filter="data")
except (OSError, ValueError, EOFError, lzma.LZMAError, tarfile.TarError):
    raise SystemExit("Cannot unpack host seed archive") from None
PYTHON
    rm -- "$work/seed.tar.xz"
}
