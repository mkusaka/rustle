#!/usr/bin/env bash
# Check the staged Ohm driver and backend in the same private workspace.
set -euo pipefail
if (( $# != 2 )) || [[ ! -d $1 || -e $2 || -L $2 ]]; then
    echo "Usage: tools/check-ohm-build.sh OHM_SOURCE NEW_BUILD_DIR" >&2
    exit 2
fi
tools=$(realpath -e "$(dirname "$0")")
src=$(realpath -e "$1")
work=$(realpath -m "$2")
host=x86_64-unknown-linux-gnu
source "$tools/host-seed.sh"
python3 "$tools/check-ohm-source.py" "$src" --require-lock
mkdir "$work"
if [[ -n ${RUSTLE_HOST_SEED:-} ]]; then
    sysroot=$(realpath -e "$RUSTLE_HOST_SEED")
    rustle_use_host_seed "$sysroot" 8eb778d04094d3af4b26580cab327e0413eb1e02
else
    sysroot=$(rustc +nightly-2026-11-13 --print sysroot)
    plugin=$(realpath -e "${RUSTLE_STAGE0_CLIF:-$tools/../target/tools/librustc_codegen_cranelift.so}")
    rustle_use_stage0_clif "$sysroot" "$plugin"
fi
cd "$work"
mkdir -p compiler-src/library compiler-src/tests/ui/attributes
cp -R "$src/compiler" compiler-src/
cp -R "$src/library/proc_macro" compiler-src/library/
cp -R "$src/tests/ui/attributes/doc_examples" compiler-src/tests/ui/attributes/
cat >compiler-src/Cargo.toml <<'TOML'
[workspace]
resolver="3"
members=["compiler/rustc", "compiler/rustc_codegen_cranelift"]
[profile.dev]
incremental=false
debug=0
debug-assertions=false
overflow-checks=false
TOML
python3 - "$tools" "$src" <<'PY'
from pathlib import Path
import runpy
import sys
probe = runpy.run_path(str(Path(sys.argv[1]) / "check-ohm-source.py"))
manifest = Path("compiler-src/compiler/rustc_codegen_cranelift/Cargo.toml")
_, wired = probe["wire"](Path(sys.argv[2]), manifest.read_text())
manifest.write_text(wired)

# The 1.102 seed has folded pattern_type_macro into pattern_types.
# Keep the gate that both the seed and the index macro still require.
for crate, gate in (("rustc_data_structures", "#![feature(pattern_type_macro)]"),
                    ("rustc_index_macros", "        pattern_type_macro,")):
    path = Path("compiler-src/compiler") / crate / "src/lib.rs"
    source = path.read_text()
    if source.count(gate + "\n") != 1 or "pattern_types" not in source:
        raise SystemExit(f"Unexpected pattern-type gates in {crate}")
    path.write_text(source.replace(gate + "\n", ""))
PY
python3 "$tools/ohm-relink.py" compiler-src/compiler
python3 "$tools/host-asm.py" compiler-src/compiler --ohm-1.100.0-18
python3 "$tools/host-bitcode.py" compiler-src/compiler
python3 "$tools/stage-clif.py" --ohm-1.100.0-18 compiler-src/compiler/rustc_codegen_cranelift
cp "$tools/ohm-host.lock" compiler-src/Cargo.lock
unset RUSTFLAGS RUSTC_WORKSPACE_WRAPPER CARGO_BUILD_TARGET
unset CFG_DEFAULT_LINKER CFG_DISABLE_UNSTABLE_FEATURES CFG_DEFAULT_NEXT_SOLVER_GLOBALLY CFG_DEFAULT_POLONIUS_NEXT CFG_DEFAULT_LINKER_SELF_CONTAINED_LLD_CC
export CARGO_TARGET_DIR="$work/target" CARGO_BUILD_BUILD_DIR="$work/target"
export CFG_RELEASE=1.100.0-dev CFG_RELEASE_CHANNEL=dev
export CFG_VERSION='1.100.0-dev (0b3807717 2026-12-13) (ohm-1.100.0-18)'
export CFG_VER_HASH=0b38077174b1df40ae83c6f02897361f5af1d321 CFG_VER_DATE=2026-12-13
export CFG_COMPILER_HOST_TRIPLE="$host" CFG_DEFAULT_CODEGEN_BACKEND=cranelift RUSTC_INSTALL_BINDIR=bin CFG_LIBDIR_RELATIVE=lib
export RUSTC_BOOTSTRAP=rustc_macros
export CARGO_ENCODED_RUSTFLAGS=$'-Awarnings\x1f-Zunstable-options'
cargo=(rustle_with_gnu_tools "$host" "$sysroot/bin/cargo")
args=(--manifest-path compiler-src/Cargo.toml --locked --features rustc_codegen_cranelift/unwinding,rustc_codegen_cranelift/inline_asm_sym)
"${cargo[@]}" metadata "${args[@]}" --format-version 1 --filter-platform "$host" | python3 "$tools/stage-codegen.py"
"${cargo[@]}" check --keep-going "${args[@]}" -j "${JOBS:-3}" -p rustc-main -p rustc_codegen_cranelift
