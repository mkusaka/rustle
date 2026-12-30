#!/usr/bin/env bash
# Build a Linux x86-64 or ARM64 stage-1 rustc, rustdoc and Cranelift with one driver.
# The initial nightly needs LLVM. RUSTLE_HOST_SEED reuses a staged host.
set -euo pipefail
if (( $# > 1 )); then
    echo 'Usage: tools/bootstrap-host.sh [new host directory]' >&2
    exit 2
fi
tools=$(realpath "$(dirname "$0")")
dest=$(realpath -m "${1:-$tools/../target/host}")
mkdir -p "$(dirname "$dest")"
if [[ -e $dest || -L $dest ]]; then
    echo "Choose a new host directory to avoid mixing compiler revisions" >&2
    exit 1
fi
stage0=nightly-2026-11-13
source "$tools/host-seed.sh"
host=$(rustle_host_triple)
# Only the first host needs a nightly driver. Build a private Cranelift
# plugin for it unless an existing one was supplied explicitly.
initial=0
case ${RUSTLE_STAGE0_CODEGEN:-cranelift} in
    cranelift)
        if [[ -z ${RUSTLE_HOST_SEED:-} && -z ${RUSTLE_STAGE0_CLIF:-} ]]; then initial=1; fi
        : "${RUSTLE_REBUILD_HOST_STD:=1}" "${RUSTLE_REBUILD_CARGO:=1}"
        ;;
    nightly)
        if [[ -n ${RUSTLE_HOST_SEED:-} || -n ${RUSTLE_STAGE0_CLIF:-} ]]; then
            echo "Nightly codegen conflicts with an explicit seed or Cranelift plugin" >&2
            exit 2
        fi
        ;;
    *) echo "Expected RUSTLE_STAGE0_CODEGEN=cranelift or nightly" >&2; exit 2 ;;
esac
if [[ -n ${RUSTLE_STAGE0_CLIF:-} ]]; then
    if [[ -n ${RUSTLE_HOST_SEED:-} ]]; then
        echo 'Choose either a Rustle seed or a stage0 Cranelift plugin' >&2
        exit 2
    fi
    RUSTLE_STAGE0_CLIF=$(realpath -e "$RUSTLE_STAGE0_CLIF")
fi
case ${RUSTLE_REBUILD_CARGO:-0} in
    0|1) ;;
    *) echo "Expected RUSTLE_REBUILD_CARGO=0 or 1" >&2; exit 1 ;;
esac
case ${RUSTLE_BUILD_CLIPPY:-0} in
    0) ;;
    1) [[ ${RUSTLE_REBUILD_HOST_STD:-0} == 1 && ${RUSTLE_REBUILD_CARGO:-0} == 1 ]] || {
        echo "Clippy requires a rebuilt host std and Cargo" >&2
        exit 2
    } ;;
    *) echo "Expected RUSTLE_BUILD_CLIPPY=0 or 1" >&2; exit 2 ;;
esac
case ${RUSTLE_REBUILD_HOST_STD:-0} in
    0) ;;
    1) [[ $initial == 1 || -n ${RUSTLE_HOST_SEED:-} || -n ${RUSTLE_STAGE0_CLIF:-} ]] || {
        echo "Rebuilding host std requires Cranelift" >&2
        exit 1
    } ;;
    *) echo "Expected RUSTLE_REBUILD_HOST_STD=0 or 1" >&2; exit 1 ;;
esac
if [[ -n ${RUSTLE_HOST_SEED:-} ]]; then
    sysroot=$(realpath -e "$RUSTLE_HOST_SEED")
    if [[ ! -d $sysroot/lib/rustlib/src/rust/library ]]; then
        echo "The host seed needs matching standard library sources" >&2
        exit 1
    fi
else
    sysroot=$(rustc "+$stage0" --print sysroot)
    src=$sysroot/lib/rustlib/rustc-src/rust
    if [[ ! -d $src/compiler || ! -d $sysroot/lib/rustlib/src/rust/library ]]; then
        echo "Install rustc-dev and rust-src on $stage0" >&2
        exit 1
    fi
fi
if [[ -n ${RUSTLE_HOST_ARCHIVE:-} ]]; then RUSTLE_HOST_ARCHIVE=$(realpath -e "$RUSTLE_HOST_ARCHIVE"); fi
work=$(mktemp -d "$(dirname "$dest")/.host-build.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
if (( initial )); then
    RUSTLE_STAGE0_CLIF=$work/librustc_codegen_cranelift.so
    "$tools/build-cranelift.sh" "$RUSTLE_STAGE0_CLIF"
fi
cd "$work"
unset RUSTFLAGS CARGO_BUILD_TARGET CARGO_BUILD_RUSTC CARGO_BUILD_RUSTC_WRAPPER CARGO_BUILD_RUSTC_WORKSPACE_WRAPPER
unset CARGO_BUILD_RUSTDOC RUSTDOCFLAGS CARGO_BUILD_RUSTDOCFLAGS
export CARGO_ENCODED_RUSTDOCFLAGS=''
unset RUSTC RUSTDOC RUSTC_WRAPPER RUSTC_WORKSPACE_WRAPPER CARGO_TARGET_DIR CARGO_BUILD_TARGET_DIR CARGO_BUILD_BUILD_DIR
# Cargo otherwise falls back to target and build rustflags during metadata
# probes and the Cargo rebuild. Compiler, std and rustdoc supply their own.
export CARGO_ENCODED_RUSTFLAGS=''
export CFG_RELEASE=1.102.0-nightly CFG_RELEASE_CHANNEL=nightly
export CFG_VERSION='1.102.0-nightly (8eb778d04 2026-11-12)'
export CFG_VER_HASH=8eb778d04094d3af4b26580cab327e0413eb1e02 CFG_VER_DATE=2026-11-12
export CFG_COMPILER_HOST_TRIPLE=$host CFG_DEFAULT_CODEGEN_BACKEND=cranelift RUSTC_INSTALL_BINDIR=bin
if [[ -n ${RUSTLE_HOST_SEED:-} ]]; then
    rustle_use_host_seed "$sysroot" "$CFG_VER_HASH"
    cargo=(rustle_with_gnu_tools "$host" env RUSTC_WORKSPACE_WRAPPER="$work/link-driver" "$sysroot/bin/cargo")
else
    rustc "+$stage0" -vV | grep -Fx "commit-hash: $CFG_VER_HASH" >/dev/null
    if [[ -n ${RUSTLE_STAGE0_CLIF:-} ]]; then
        rustle_use_stage0_clif "$sysroot" "$RUSTLE_STAGE0_CLIF"
        cargo=(rustle_with_gnu_tools "$host" env RUSTC_WORKSPACE_WRAPPER="$work/link-driver" "$sysroot/bin/cargo")
    else
        cargo=(cargo "+$stage0")
    fi
fi

# A staged host needs no installed rustc-dev. The same pinned archive
# supplies compiler sources, rustdoc and the rustc_attr_ir doc examples.
digest=6a29f7a52fcbd208ecfecd3774d7d6fa9a40f862460168dd05e584487bbefc71
archive=rustc-nightly-src.tar.xz
if [[ -n ${RUSTLE_HOST_ARCHIVE:-} ]]; then
    cp "$RUSTLE_HOST_ARCHIVE" "$archive"
else
    curl -fsSL --connect-timeout 20 --speed-limit 1024 --speed-time 45 --max-time 1200 --retry 3 --retry-max-time 1800 "https://static.rust-lang.org/dist/2026-11-13/$archive" -o "$archive"
fi
if ! echo "$digest  $archive" | sha256sum -c --status; then
    echo "Host source archive checksum mismatch" >&2
    exit 1
fi
mkdir compiler-src docs
extra=()
if [[ -n ${RUSTLE_HOST_SEED:-} ]]; then
    extra=(rustc-nightly-src/compiler rustc-nightly-src/library/proc_macro)
else
    cp -a "$src/compiler" "$src/library" compiler-src/
fi
if [[ ${RUSTLE_REBUILD_CARGO:-0} == 1 ]]; then
    extra+=(rustc-nightly-src/src/tools/cargo)
fi
if [[ ${RUSTLE_BUILD_CLIPPY:-0} == 1 ]]; then
    extra+=(rustc-nightly-src/src/tools/clippy rustc-nightly-src/Cargo.lock)
fi
tar -xJf "$archive" --strip-components=1 \
    "${extra[@]}" rustc-nightly-src/git-commit-hash rustc-nightly-src/tests/ui/attributes/doc_examples \
    rustc-nightly-src/src/librustdoc rustc-nightly-src/src/tools/rustdoc \
    rustc-nightly-src/src/rustdoc-json-types
[[ $(cat git-commit-hash) == "$CFG_VER_HASH" ]]
rm -f "$archive"
if [[ -n ${RUSTLE_HOST_SEED:-} ]]; then mv compiler library compiler-src/; fi
mv tests compiler-src/
if [[ ${RUSTLE_REBUILD_CARGO:-0} == 1 ]]; then
    mv src/tools/cargo cargo-src
fi
if [[ ${RUSTLE_BUILD_CLIPPY:-0} == 1 ]]; then
    mv src/tools/clippy clippy-src
fi
mv src docs/
cat > compiler-src/Cargo.toml <<'TOML'
[workspace]
resolver="3"
members=["compiler/rustc", "compiler/rustc_codegen_cranelift"]
[profile.dev]
incremental=false
debug=0
debug-assertions=false
overflow-checks=false
# Optimize the hot code generation path without requiring a release build
# of the entire compiler.
# The stock collection/partition query runs on each changed crate before
# Rustle can select Quick leaves, including edits with a delta link.
[profile.dev.package.rustc_monomorphize]
opt-level=2
[profile.dev.package.cranelift-codegen]
opt-level=2
[profile.dev.package.regalloc2]
opt-level=2
[profile.dev.package.cranelift-frontend]
opt-level=2
[profile.dev.package.rustc_codegen_cranelift]
opt-level=2
TOML
# cg_clif normally resolves rustc_private from the active sysroot. Wire
# all its compiler imports to the *same* fresh build as rustc-main.
python3 - <<'PY'
import re
from pathlib import Path
root = Path("compiler-src/compiler/rustc_codegen_cranelift")
deps = re.findall(r"^extern crate (rustc_\w+);", (root/"src/lib.rs").read_text(), re.M)
# These imports are added after manifest wiring by tail-calls.py, emutls.py and nostd-memory.py.
deps.extend(("rustc_lint_defs", "rustc_metadata", "rustc_crate_store"))
assert "rustc_driver" in deps and "rustc_codegen_llvm" not in deps
paths = "\n".join(f'{d} = {{ path = "../{d}" }}' for d in deps)
manifest = root/"Cargo.toml"
manifest.write_text(manifest.read_text().replace("[dependencies]", "[dependencies]\n" + paths, 1))
PY
python3 "$tools/host-asm.py" compiler-src/compiler
python3 "$tools/host-bitcode.py" compiler-src/compiler
python3 "$tools/host-gvn.py" compiler-src/compiler
# Reuse the edges already deduplicated by items_of_instance.
patch --batch --forward --fuzz=0 -p1 -d compiler-src/compiler < "$tools/host-mono.patch"
python3 "$tools/stage-clif.py" compiler-src/compiler/rustc_codegen_cranelift
cp "$tools/host.lock" compiler-src/Cargo.lock
jobs=${JOBS:-3}
# Resolve internal driver function calls at link time. Keep data symbols
# interposable and never apply this option to application crates or plugins.
cat > link-driver <<'SH'
#!/usr/bin/env bash
set -eu
if [[ ${2:-} == --crate-name && ${3:-} == rustc_driver ]]; then
    exec "$@" -Clink-arg=-Wl,-Bsymbolic-functions
fi
exec "$@"
SH
chmod +x link-driver
"${cargo[@]}" metadata --manifest-path compiler-src/Cargo.toml --locked --format-version 1 \
    --filter-platform "$host" --features rustc_codegen_cranelift/unwinding,rustc_codegen_cranelift/inline_asm_sym \
    | python3 "$tools/stage-codegen.py"
host_std="$sysroot/lib/rustlib/$host/lib"
compiler_flags=(-Awarnings -Zunstable-options)
if [[ ${RUSTLE_REBUILD_HOST_STD:-0} == 1 ]]; then
    RUSTLE_STD_RUSTC="$RUSTC" RUSTLE_CLIF_BACKEND="$RUSTLE_BUILD_CLIF" \
        rustle_with_gnu_tools "$host" "$tools/build-sysroot.sh" --host-std "$work/host-std"
    host_std="$work/host-std/lib/rustlib/$host/lib"
    compiler_flags+=("--sysroot=$work/host-std")
    export LD_LIBRARY_PATH="$LD_LIBRARY_PATH:$host_std"
fi
# Cargo must apply the new sysroot to proc macros and build scripts too.
RUSTC_WORKSPACE_WRAPPER="$work/link-driver" \
RUSTC_BOOTSTRAP=rustc_macros \
CARGO_ENCODED_RUSTFLAGS=$(IFS=$'\x1f'; printf '%s' "${compiler_flags[*]}") \
    "${cargo[@]}" build --manifest-path compiler-src/Cargo.toml --locked -j "$jobs" \
    -p rustc-main -p rustc_codegen_cranelift --features rustc_codegen_cranelift/unwinding,rustc_codegen_cranelift/inline_asm_sym

root=$work/stage1
lib=$root/lib/rustlib/$host
mkdir -p "$lib/lib" "$lib/codegen-backends" "$root/bin" "$root/lib/rustlib/src"
cp "$sysroot/bin/cargo" "$root/bin/"
# Install the same host std used for the driver and its plugins.
if [[ -n ${RUSTLE_HOST_SEED:-} || ${RUSTLE_REBUILD_HOST_STD:-0} == 1 ]]; then
    rustle_copy_host_std "$host_std" "$lib/lib"
else
    while IFS=: read -r kind file; do
        if [[ $kind == file && $file == lib/rustlib/$host/lib/* && $file != *.a ]]; then
            cp "$sysroot/$file" "$root/$file"
        fi
    done < "$sysroot/lib/rustlib/manifest-rust-std-$host"
fi
cp -r "$sysroot/lib/rustlib/src/rust" "$root/lib/rustlib/src"
cp "$lib/lib"/libstd-*.so "$root/lib/"
out=compiler-src/target/debug
ln "$out/rustc-main" "$root/bin/rustc"
ln "$out/librustc_codegen_cranelift.so" "$lib/codegen-backends/librustc_codegen_cranelift-$CFG_RELEASE.so"
for path in "$out"/build/*/*/out/lib*.{rmeta,so}; do
    [[ $path == */librustc_codegen_cranelift* ]] && continue
    ln "$path" "$lib/lib/"
done
ln "$lib/lib"/librustc_driver*.so "$root/lib/"

cat > docs/Cargo.toml <<'TOML'
[workspace]
resolver="3"
members=["src/tools/rustdoc"]
[profile.dev]
debug=0
incremental=false
TOML
cp "$tools/host-rustdoc.lock" docs/Cargo.lock
# The pinned rustdoc adds both an attribute and an extern crate line.
# Count both in the signed offset sent to standalone coverage builds.
python3 - <<'PY'
from pathlib import Path
source = Path("docs/src/librustdoc/doctest/make.rs")
text = source.read_text()
anchor = r'''crate_level_code.push_str(&format!("extern crate r#{crate_name};\n"));
            line_offset += 1;'''
if text.count(anchor) != 1:
    raise SystemExit("Unexpected rustdoc crate injection")
text = text.replace(anchor, anchor + """
            if std::env::var_os("RUSTLE_COVERAGE_DIR").is_some() {
                line_offset += 1;
            }""")
source.write_text(text)
PY
export DOC_RUST_LANG_ORG_CHANNEL=nightly
if [[ -n ${RUSTLE_HOST_SEED:-} || -n ${RUSTLE_STAGE0_CLIF:-} ]]; then
    # Build rustdoc using the new compiler and its own backend and metadata.
    rustle_use_host_seed "$root" "$CFG_VER_HASH" --building-rustdoc
    cargo=(rustle_with_gnu_tools "$host" "$root/bin/cargo")
fi
CARGO_ENCODED_RUSTFLAGS="-Awarnings"$'\x1f'"--sysroot=$root" \
    "${cargo[@]}" build --manifest-path docs/Cargo.toml --locked -j "$jobs" -p rustdoc-tool
ln docs/target/debug/rustdoc-tool-binary "$root/bin/rustdoc"
# Replace the pending guard for every remaining build and verification step.
rustle_use_host_seed "$root" "$CFG_VER_HASH"
if [[ ${RUSTLE_REBUILD_CARGO:-0} == 1 ]]; then
    # Build Cargo last with the finished host. Its own lockfile lives
    # outside the synthetic compiler and rustdoc workspaces.
    [[ $(cat cargo-src/git-commit-hash) == ede6cefea9731cb595942338824c2f9a610b8189 ]]
    # Cargo's requested_kinds omits additional per-package targets.
    # Use the same complete set as rustdocflags and sysroot libdirs.
    python3 - <<'PYTHON'
from pathlib import Path

source = Path("cargo-src/src/compiler/compilation.rs")
text = source.read_text()
requested = """            .build_config
            .requested_kinds
            .iter()
            .chain(Some(&CompileKind::Host))"""
if text.count(requested) != 2:
    raise SystemExit("Unexpected Cargo runner or linker map initialization")
source.write_text(text.replace(requested, """            .all_kinds
            .iter()"""))
PYTHON
    unset CFG_OMIT_GIT_HASH
    CARGO_INCREMENTAL=0 CARGO_PROFILE_DEV_DEBUG=0 CARGO_PROFILE_DEV_DEBUG_ASSERTIONS=false \
        CFG_VER_DESCRIPTION="Rustle Cranelift" \
        rustle_with_gnu_tools "$host" "$root/bin/cargo" build --manifest-path cargo-src/Cargo.toml --locked \
        --target-dir "$work/cargo-out" -p cargo --bin cargo -j "$jobs"
    # Check the release, upstream revision and locally compiled variant.
    rebuilt="$work/cargo-out/debug/cargo"
    "$rebuilt" --version | grep -Fx "cargo $CFG_RELEASE (ede6cefea 2026-11-11) (Rustle Cranelift)"
    mv -T "$rebuilt" "$root/bin/cargo"
    # The bootstrap compiler wrapper intentionally prohibits custom linkers.
    RUSTC_WRAPPER= "$tools/test-cargo-target-tools.sh" "$root"
fi
if [[ ${RUSTLE_BUILD_CLIPPY:-0} == 1 ]]; then
    "$tools/build-host-clippy.sh" "$root" "$work/clippy-src" "$work/Cargo.lock"
fi
export LD_LIBRARY_PATH="$root/lib:$lib/lib"
for exe in "$root/bin"/{cargo,rustc,rustdoc} "$lib"/codegen-backends/*.so; do
    ldd "$exe" > dependencies
    if [[ ${RUSTLE_REBUILD_HOST_STD:-0} == 1 && $exe != "$root/bin/cargo" ]]; then
        grep -Fq "=> $root/lib/libstd-" dependencies || {
            echo "Expected a rebuilt standard library for ${exe##*/}" >&2
            exit 1
        }
    fi
    if rustle_unexpected_libraries dependencies; then
        echo "Unexpected runtime dependency for ${exe##*/}" >&2
        exit 1
    fi
done
"$root/bin/rustc" -vV | tee "$lib/codegen-backends/librustc_codegen_cranelift-$CFG_RELEASE.so.rustc-version"
"$root/bin/rustdoc" -vV
verifier=verify-clif.py
if [[ $host == aarch64-unknown-linux-gnu ]]; then verifier=test-aarch64-native.py; fi
python3 "$tools/$verifier" "$root/bin/rustc" \
    "$lib/codegen-backends/librustc_codegen_cranelift-$CFG_RELEASE.so"
cp "$tools/test-host-asm.rs" probe.rs
probe_compiler=("$root/bin/rustc" --edition=2024 -Clinker=gcc -Clink-arg=-fuse-ld=bfd)
if [[ $host == x86_64-unknown-linux-gnu ]]; then probe_compiler+=(-Clinker-features=-lld); fi
"${probe_compiler[@]}" -O --crate-type=lib --emit=obj "$tools/test-big-uninit.rs" -o big-uninit.o
# Verify the standalone host as well as the explicit Cargo linker path.
# Bare cc and ld may resolve to Clang or LLD on the user's system.
mkdir linker-guard
for name in cc ld ld.lld; do
    printf '#!/bin/sh\nexit 97\n' >"linker-guard/$name"
    chmod +x "linker-guard/$name"
done
PATH="$PWD/linker-guard:$PATH" "$root/bin/rustc" --edition=2024 -Cpanic=unwind probe.rs -o probe
./probe
printf '%s\n' '-C' 'embed_bitcode=yes' >bitcode.args
if "${probe_compiler[@]}" @bitcode.args --emit=obj probe.rs -o unexpected.o 2>bitcode.log; then
    echo "Accepted an explicit request for embedded LLVM bitcode" >&2
    exit 1
fi
grep -Fq -- "-Cembed-bitcode=yes is not supported" bitcode.log
"${probe_compiler[@]}" @bitcode.args -Cembed-bitcode=no --emit=obj probe.rs -o plain.o
# The compiler itself must reject LLVM output even when Cargo and the
# launchers are absent. Check response file expansion and mixed outputs.
mkdir emit-probe
for kind in llvm-ir llvm-bc; do
    printf '%s\n' '--emit' "metadata=emit-probe/partial,$kind=emit-probe/requested" >emit.args
    if "${probe_compiler[@]}" @emit.args probe.rs 2>emit.log; then
        echo "Accepted unsupported output $kind" >&2
        exit 1
    fi
    grep -Fq -- "--emit=$kind is not supported by Rustle Cranelift" emit.log
    [[ ! -e emit-probe/partial && ! -e emit-probe/requested ]]
done
"${probe_compiler[@]}" --crate-type=lib --emit=metadata=emit-probe/llvm-ir probe.rs
[[ -s emit-probe/llvm-ir ]]
runtime_probe=test-mulhi.rs
if [[ $host == aarch64-unknown-linux-gnu ]]; then runtime_probe=test-asm-unwind.rs; fi
"${probe_compiler[@]}" "$tools/$runtime_probe" -o runtime-probe
./runtime-probe
if "${probe_compiler[@]}" -Zcodegen-backend=llvm probe.rs -o unexpected 2>/dev/null; then
    echo "Unexpected LLVM backend" >&2
    exit 1
fi
if [[ ${RUSTLE_REBUILD_HOST_STD:-0} == 1 && ${RUSTLE_REBUILD_CARGO:-0} == 1 ]]; then
    python3 "$tools/audit-native.py" --host-target "$host" --host "$root"
else
    echo "Development host reused bootstrap artifacts. Native artifact audit skipped." >&2
fi
mv -T "$root" "$dest"
echo "Host compiler ready. See docs/host.md for setup and limitations."
