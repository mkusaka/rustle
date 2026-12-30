#!/usr/bin/env bash
# Check the staged Ohm driver and backend in the same private workspace.
set -euo pipefail
driver=0
if [[ ${GITHUB_ACTIONS:-} == true && ${GITHUB_REF:-} == refs/heads/ci/ohm-host-full-* ]]; then
    driver=1
fi
if [[ ${1:-} == --driver ]]; then
    driver=1
    shift
fi
if (( $# != 2 )) || [[ ! -d $1 || -e $2 || -L $2 ]]; then
    echo "Usage: tools/check-ohm-build.sh [--driver] OHM_SOURCE NEW_BUILD_DIR" >&2
    exit 2
fi
tools=$(realpath -e "$(dirname "$0")")
src=$(realpath -e "$1")
work=$(realpath -m "$2")
source "$tools/host-seed.sh"
host=$(rustle_host_triple)
linker_features=()
if [[ $host == x86_64-unknown-linux-gnu ]]; then linker_features+=(-Clinker-features=-lld); fi
python3 "$tools/check-ohm-source.py" "$src" --require-lock
mkdir "$work"
# Build the seed outside the compiler workspace. The initial nightly
# still links LLVM. Only the subsequent Ohm build can use an audited host.
if [[ -n ${RUSTLE_HOST_SEED:-} && -n ${RUSTLE_STAGE0_CLIF:-} ]]; then
    echo "Choose either a staged seed or a stage0 Cranelift plugin" >&2
    exit 2
fi
if [[ -z ${RUSTLE_HOST_SEED:-} && ${GITHUB_ACTIONS:-} == true &&
      ${GITHUB_REF:-} == refs/heads/ci/ohm-host-full-seed-* ]]; then
    initial=$(realpath -e "$tools/../target/tools/librustc_codegen_cranelift.so")
    RUSTLE_STAGE0_CLIF="$initial" "$tools/bootstrap-host.sh" "$work/seed"
    # Re-enter with only the new seed and the GNU tools visible. The
    # isolated runner removes all CI branch variables before calling us.
    cargo_mode=()
    if [[ $GITHUB_REF == refs/heads/ci/ohm-host-full-seed-cargo-* ]]; then
        cargo_mode=(--ohm-cargo)
    fi
    exec "$tools/test-ohm-seed.sh" "${cargo_mode[@]}" "$src" "$work/seed" "$work/rebuilt"
fi
if [[ -n ${RUSTLE_HOST_SEED:-} ]]; then
    sysroot=$(realpath -e "$RUSTLE_HOST_SEED")
    rustle_use_host_seed "$sysroot" 8eb778d04094d3af4b26580cab327e0413eb1e02
else
    sysroot=$(rustc +nightly-2026-11-13 --print sysroot)
    plugin=$(realpath -e "${RUSTLE_STAGE0_CLIF:-$tools/../target/tools/librustc_codegen_cranelift.so}")
    export RUSTLE_STAGE0_CLIF="$plugin"
    rustle_use_stage0_clif "$sysroot" "$plugin"
fi
cd "$work"
unset GIT_DIR GIT_WORK_TREE GIT_COMMON_DIR RUSTC_OVERRIDE_VERSION_STRING
export GIT_CEILING_DIRECTORIES="$work"
"$tools/test-ohm-sysroot.sh"
python3 "$tools/../tests/test_ohm_plugin.py"
python3 "$tools/../tests/test_ohm_doctest_loader.py"
python3 "$tools/../tests/test_ohm_library.py"
python3 "$tools/../tests/test_ohm_build_std.py"
# A docs workspace must not inherit compiler-only feature resolution.
OHM_SOURCE="$src" python3 "$tools/../tests/test_ohm_relink.py"
python3 "$tools/stage-ohm-rustdoc.py" "$src" "$work/docs"
# Validate vendoring and relocation before the expensive compiler build.
root="$work/driver"
library="$root/lib/rustlib/src/rust/library"
python3 "$tools/stage-ohm-library.py" "$src" "$library" --cargo "$sysroot/bin/cargo" --fetch
python3 "$tools/../tests/check-ohm-library.py" "$src" "$library" --cargo "$sysroot/bin/cargo"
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
hot=(cranelift-codegen cranelift-frontend regalloc2 rustc_codegen_cranelift)
driver_hot=()
all_driver=0
if [[ ${GITHUB_REF:-} == refs/heads/ci/ohm-host-full-perf-driver-all-* || ${RUSTLE_OHM_PERF_DRIVER:-} == all ]]; then
    all_driver=1
fi
if [[ ${GITHUB_REF:-} == refs/heads/ci/ohm-host-full-perf-driver-* || ${RUSTLE_OHM_PERF_DRIVER:-} == 1 ]] ||
    (( all_driver )); then
    # Keep the same compiler ABI across the whole installation and both
    # measurements. Validate these compiler artifacts during the second build.
    driver_hot=(
        rustc_driver rustc_driver_impl rustc_interface rustc_middle rustc_data_structures
        rustc_query_impl rustc_incremental rustc_metadata rustc_monomorphize
        rustc_hir_analysis rustc_hir_typeck rustc_infer rustc_trait_selection
        rustc_mir_build rustc_mir_transform rustc_mir_dataflow rustc_borrowck
    )
    if (( all_driver )); then
        # Includes span, symbol, type, expansion and other shared utilities.
        # Cargo still uses its normal profile for build scripts. Keep only
        # the four paired backend packages at O0 for the first measurement.
        echo 'opt-level=2' >>compiler-src/Cargo.toml
        for crate in "${hot[@]}"; do
            printf '\n[profile.dev.package.%s]\nopt-level=0\n' "$crate" >>compiler-src/Cargo.toml
        done
        driver_hot+=(
            rustc_span rustc_abi rustc_hir rustc_type_ir rustc_index rustc_parse
            rustc_expand rustc_resolve rustc_const_eval rustc_ty_utils rustc_next_trait_solver
        )
        echo 'Optimizing the Ohm compiler and its dependencies for the driver comparison'
    else
        for crate in "${driver_hot[@]}"; do
            printf '\n[profile.dev.package.%s]\nopt-level=2\n' "$crate" >>compiler-src/Cargo.toml
        done
        echo "Optimizing ${#driver_hot[@]} Ohm compiler packages for the driver comparison"
    fi
fi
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
python3 "$tools/ohm-drop.py" compiler-src/compiler
python3 "$tools/ohm-async.py" compiler-src/compiler
python3 "$tools/ohm-math.py" compiler-src/compiler "$library"
python3 "$tools/ohm-core.py" "$library"
python3 "$tools/ohm-collections.py" "$library"
python3 "$tools/host-asm.py" compiler-src/compiler --ohm-1.100.0-18
python3 "$tools/host-bitcode.py" compiler-src/compiler
python3 "$tools/host-gvn.py" compiler-src/compiler
python3 "$tools/stage-clif.py" --ohm-1.100.0-18 compiler-src/compiler/rustc_codegen_cranelift
cp "$tools/ohm-host.lock" compiler-src/Cargo.lock
python3 "$tools/stage-ohm-plugin.py" compiler-src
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
"${cargo[@]}" metadata --locked --format-version 1 --manifest-path docs/Cargo.toml --filter-platform "$host" >/dev/null
args=(--manifest-path compiler-src/Cargo.toml --locked --features rustc_codegen_cranelift/unwinding,rustc_codegen_cranelift/inline_asm_sym)
"${cargo[@]}" metadata "${args[@]}" --format-version 1 --filter-platform "$host" | python3 "$tools/stage-codegen.py"
if (( !driver )); then
    "${cargo[@]}" check --keep-going "${args[@]}" -j "${JOBS:-3}" -p rustc-main -p rustc_codegen_cranelift -p rustc_codegen_rustle
    echo "Checked the Ohm driver and backend sources. No host was built."
    exit 0
fi
# GNU ld binds calls within the driver locally. Apply this only to
# rustc_driver, leaving interposition for plugins and the standard library.
cat >"$work/link-driver" <<'SH'
#!/usr/bin/env bash
set -eu
if [[ ${2:-} == --crate-name && ${3:-} == rustc_driver ]]; then
    exec "$@" -Clink-arg=-Wl,-Bsymbolic-functions
fi
exec "$@"
SH
chmod +x "$work/link-driver"
rustle_with_gnu_tools "$host" env RUSTC_WORKSPACE_WRAPPER="$work/link-driver" \
    "$sysroot/bin/cargo" build -Zembed-metadata=no --keep-going "${args[@]}" -j "${JOBS:-3}" -p rustc-main -p rustc_codegen_cranelift -p rustc_codegen_rustle
out="$work/target/debug"
lib="$root/lib/rustlib/$host"
mkdir -p "$work/compiler-lib" "$lib/lib" "$lib/codegen-backends" "$root/bin"
ln "$out/rustc-main" "$root/bin/rustc"
plugin="$lib/codegen-backends/librustc_codegen_cranelift-$CFG_RELEASE.so"
paired=0
if [[ ${GITHUB_REF:-} == refs/heads/ci/ohm-host-full-perf-* || ${RUSTLE_OHM_PERF:-} == 1 ]] ||
    (( ${#driver_hot[@]} )); then
    # The second Cargo build reuses this target. Preserve an independent
    # copy of the original backend even if Cargo overwrites its output.
    paired=1
    cp "$out/librustc_codegen_cranelift.so" "$plugin"
else
    ln "$out/librustc_codegen_cranelift.so" "$plugin"
fi
# The running compiler needs its seed runtime. Never expose the seed
# rlibs to target code compiled by the fork's different rustc ABI.
cp "$sysroot/lib/rustlib/$host/lib"/libstd-*.so "$root/lib/"
shopt -s nullglob
for path in "$out"/build/*/*/out/lib*.{rmeta,so} "$out"/deps/lib*.{rmeta,so}; do
    [[ $path == */librustc_codegen_*so ]] && continue
    ln "$path" "$work/compiler-lib/"
done
shopt -u nullglob
ln "$work/compiler-lib"/librustc_driver*.so "$root/lib/"
"$tools/smoke-ohm-host.sh" --driver-only "$root"
LD_LIBRARY_PATH="$root/lib:$lib/lib" "$root/bin/rustc" -vV >"$plugin.rustc-version"
python3 "$tools/stage-ohm-plugin.py" --verify "$root" "$out"
"$tools/build-ohm-sysroot.sh" "$root" "$sysroot" "$work/ohm-std"
for path in "$work/ohm-std/lib/rustlib/$host/lib/"*; do
    ln "$path" "$lib/lib/"
done
ln "$work/ohm-std/rustle-sysroot.json" "$root/"
python3 "$tools/prepare-ohm-build-std.py" "$root"
LD_LIBRARY_PATH="$root/lib:$lib/lib" RUSTC_BOOTSTRAP=1 \
    python3 "$tools/verify-sysroot.py" "$root" --mode host --rustc "$root/bin/rustc" --backend "$plugin"
"$tools/smoke-ohm-host.sh" "$root"
python3 "$tools/smoke-ohm-plugin.py" "$root" "$out/librustc_codegen_rustle.so"
mkdir "$root/lib/rustle"
rustle="$root/lib/rustle/librustc_codegen_rustle.so"
ln "$out/librustc_codegen_rustle.so" "$rustle"
# Keep independent Cargo and benchmark probes available if rustdoc fails.
# Every failed probe still fails the full build.
status=0
probe_failure() {
    printf 'Ohm probe failed [%s]\n' "$1" >&2
    status=1
}
RUSTLE_HOST_SEED="$sysroot" RUSTLE_OHM_PRIVATE="$work/compiler-lib" \
    "$tools/build-ohm-rustdoc.sh" "$work/docs" "$root" "$sysroot/bin/cargo" || probe_failure rustdoc
RUSTLE_HOST_SEED="$sysroot" RUSTLE_OHM_PRIVATE="$work/compiler-lib" \
    "$tools/build-ohm-cli.sh" "$root" "$rustle" "$sysroot/bin/cargo" || { probe_failure cli; exit 1; }
edits=()
if [[ -n ${RUSTLE_STAGED_OHM_CARGO:-} ]]; then
    edits=(--fork)
    # The seed Cargo must finish building the private compiler crates.
    # Exercise its public command before switching the fresh installation.
    "$tools/test-ohm-cargo.sh" "$root" "$rustle" "$root/bin/cargo" --cli
    candidate="$root/bin/.ohm-cargo"
    [[ -x $RUSTLE_STAGED_OHM_CARGO && ! -L $RUSTLE_STAGED_OHM_CARGO ]]
    install -m 755 "$RUSTLE_STAGED_OHM_CARGO" "$candidate"
    deps=$(LD_LIBRARY_PATH="$root/lib:$lib/lib" ldd "$candidate")
    if rustle_unexpected_libraries <<<"$deps"; then
        echo "Unexpected Ohm Cargo dependency" >&2
        exit 1
    fi
    version=$(LD_LIBRARY_PATH="$root/lib:$lib/lib" "$candidate" --version)
    [[ $version == *"(ohm-"* ]] || { echo "Expected Ohm Cargo" >&2; exit 1; }
    cmp -s "$root/bin/cargo" "$sysroot/bin/cargo" || exit 1
    mv -T "$candidate" "$root/bin/cargo"
fi
python3 "$tools/test-ohm-resident.py" "$root" || probe_failure resident
"$tools/test-ohm-cargo.sh" "$root" "$rustle" "$root/bin/cargo" --cli || probe_failure cargo
python3 "$tools/test-ohm-instrumentation.py" "$root" || probe_failure instrumentation
# These probes must run with the freshly installed compiler and its own
# backend. Keep compiler diagnostics and fixture paths in the private build.
probes="$work/backend-probes"
mkdir -m 700 "$probes"
ohm_probe() {
    local name=$1
    shift
    if (cd "$probes" && export LD_LIBRARY_PATH="$root/lib:$lib/lib" RUSTC_BOOTSTRAP=1 LC_ALL=C && "$@") \
            >"$probes/$name.log" 2>&1; then
        printf 'Ohm probe passed [%s]\n' "$name"
    else
        # Keep compiler diagnostics private. Only expose stable error codes.
        LC_ALL=C grep -Eo '^error\[E[0-9]{4}\]' "$probes/$name.log" | sort | uniq -c || true
        probe_failure "$name"
    fi
}
ohm_direct() {
    local fixture=$1 level=$2
    shift 2
    "$root/bin/rustc" "-Zcodegen-backend=$plugin" --edition=2024 "-Copt-level=$level" \
        -Clinker=gcc "${linker_features[@]}" -Clink-arg=-fuse-ld=bfd "$@" \
        "$tools/test-$fixture.rs" -o "$fixture-$level" && "./$fixture-$level"
}
for level in 0 3; do
    ohm_probe "direct-fixed-$level" ohm_direct direct-fixed "$level" --cfg rustle_wide
    ohm_probe "direct-frexp-$level" ohm_direct direct-frexp "$level" --cfg rustle_wide
    ohm_probe "generic-floats-$level" ohm_direct generic-floats "$level"
    ohm_probe "funnel-shifts-$level" ohm_direct funnel-shifts "$level"
    ohm_probe "core-apis-$level" ohm_direct core-apis "$level"
    ohm_probe "collections-apis-$level" ohm_direct collections-apis "$level"
    ohm_probe "direct-cmp-$level" ohm_direct direct-cmp "$level"
done
ohm_probe large-uninit "$root/bin/rustc" "-Zcodegen-backend=$plugin" --edition=2024 \
    -O --crate-type=lib --emit=obj "$tools/test-big-uninit.rs" -o big-uninit.o
if [[ ${GITHUB_REF:-} == refs/heads/ci/ohm-host-full-gates-* || ${RUSTLE_OHM_GATES:-} == 1 ]]; then
    ohm_probe library-gates python3 "$tools/library-inventory.py" "$root" --backend "$plugin" \
        --expect 22416ffc34a96c9822ba73b3869900f28f39c413d6378ec73dbc0104d027119f
    ohm_probe compiler-gates python3 "$tools/compiler-inventory.py" --ohm-source "$src" \
        --probe ohm --mode candidate --compiler "$root/bin/rustc" --backend "$plugin"
fi
# Compare every test name and status with the pinned Ohm LLVM control.
# The candidate host never runs the control compiler.
ohm_probe library-guides python3 "$tools/compare-library-guides.py" "$root/bin/rustc" "$plugin" \
    --expect cac753207792989a37ffb2513ce047d2575105817da2fe70a297878d0739a2da
ohm_probe autodiff python3 "$tools/test-autodiff.py" "$root/bin/rustc" "$plugin" \
    "$src/tests/run-make/autodiff/type-trees"
if [[ $host == aarch64-unknown-linux-gnu ]]; then
    ohm_probe arm64-native python3 "$tools/test-aarch64-native.py" "$root/bin/rustc" "$plugin"
else
    ohm_probe xray python3 "$tools/xray-test.py" "$root/bin/rustc" "$plugin"
    ohm_probe cpu-models python3 - "$tools/test-cpu-cfg.py" "$root/bin/rustc" "$plugin" <<'PY'
import os
import runpy
import sys

_, script, rustc, backend = sys.argv
runpy.run_path(script)["check_models"]([rustc, f"-Zcodegen-backend={backend}"], dict(os.environ))
PY
fi
python3 "$tools/test-ohm-build-std.py" "$root" "${edits[@]}" || probe_failure build-std
python3 "$tools/test-ohm-cargo-edits.py" "$root" "$sysroot/bin/cargo" "${edits[@]}" || probe_failure edits
if [[ -n ${RUSTLE_STAGE0_CLIF:-} &&
      ( ${GITHUB_ACTIONS:-} == true || $paired == 1 || ${RUSTLE_OHM_SERDE:-} == 1 ) ]]; then
    perf_args=()
    if (( paired )); then
        python3 "$tools/../tests/test_bench_ohm.py"
        # Same Cargo graph, rustc_driver, Rustle plugin, target libraries
        # and application profile. Tune only the backend's own hot crates.
        tune=()
        for crate in "${hot[@]}"; do
            tune+=(--config "profile.dev.package.$crate.opt-level=2")
        done
        start=$SECONDS
        rustle_with_gnu_tools "$host" env RUSTC_WORKSPACE_WRAPPER="$work/link-driver" \
            "$sysroot/bin/cargo" build -Zembed-metadata=no --offline "${args[@]}" "${tune[@]}" \
            -j "${JOBS:-3}" -p rustc-main -p rustc_codegen_cranelift -p rustc_codegen_rustle \
            --message-format=json-render-diagnostics >"$work/tuned.jsonl"
        python3 - "$work/tuned.jsonl" "${hot[@]}" -- "${driver_hot[@]}" <<'PY'
import json
import sys

split = sys.argv.index("--")
required = {name.replace("-", "_") for name in sys.argv[2:split]}
driver = set(sys.argv[split + 1:])
unchanged = {"rustc_driver", "rustc_codegen_rustle"}
with open(sys.argv[1]) as records:
    for event in map(json.loads, records):
        if event["reason"] != "compiler-artifact":
            continue
        name = event["target"]["name"]
        if name in required and not event["fresh"] and event["profile"]["opt_level"] == "2":
            required.remove(name)
        if name in unchanged and event["fresh"]:
            unchanged.remove(name)
        if name in driver and event["fresh"] and event["profile"]["opt_level"] == "2":
            driver.remove(name)
if required or unchanged or driver:
    raise SystemExit("Unexpected Ohm backend profile or rebuilt driver")
PY
        echo "Rebuilt tuned Ohm Cranelift in $((SECONDS - start)) seconds"
        tuned="$out/librustc_codegen_cranelift.so"
        if cmp -s "$tuned" "$plugin"; then
            echo "Expected a distinct optimized Ohm backend" >&2
            exit 1
        fi
        LD_LIBRARY_PATH="$root/lib:$lib/lib" RUSTC_BOOTSTRAP=1 \
            "$root/bin/rustc" "-Zcodegen-backend=$tuned" -vV >"$tuned.rustc-version"
        cmp -s "$plugin.rustc-version" "$tuned.rustc-version" || {
            echo "Unexpected tuned Ohm compiler version" >&2
            exit 1
        }
        perf_args=(--tuned "$tuned" --profile)
        if (( all_driver )); then
            perf_args+=(--all-driver)
        elif (( ${#driver_hot[@]} )); then
            perf_args+=(--optimized-driver)
        fi
    fi
    if [[ ${GITHUB_REF:-} == refs/heads/ci/ohm-host-full-dynamic-* || ${GITHUB_REF:-} == refs/heads/ci/ohm-host-full-language-* || ${RUSTLE_OHM_DYNAMIC:-} == 1 ]]; then
        (( paired )) || python3 "$tools/../tests/test_bench_ohm.py"
        perf_args+=(--prefer-dynamic)
        (( paired )) || perf_args+=(--profile)
    fi
    python3 "$tools/bench-ohm-host.py" "$root" "$rustle" "$sysroot" "${perf_args[@]}" || probe_failure benchmark
    python3 "$tools/test-ohm-shlex.py" "$root" "$sysroot" || probe_failure shlex
    if [[ ${GITHUB_REF:-} == refs/heads/ci/ohm-host-full-language-* ]]; then
        archive="$work/rustc-nightly-src.tar.xz"
        curl -fsSL --connect-timeout 20 --speed-limit 1024 --speed-time 45 --max-time 1200 \
            --retry 3 --retry-max-time 1800 \
            https://static.rust-lang.org/dist/2026-11-13/rustc-nightly-src.tar.xz -o "$archive"
        python3 "$tools/test-rust-run-pass.py" "$archive" --auxiliary \
            --ohm "$root" --control-host "$sysroot" || probe_failure language
    fi
    if [[ ${GITHUB_REF:-} == refs/heads/ci/ohm-host-full-serde-* || ${RUSTLE_OHM_SERDE:-} == 1 ]]; then
        python3 "$tools/../tests/test_ohm_derives.py"
        python3 "$tools/verify-cranelift.py" --ohm "$root" --control-host "$sysroot" \
            --compare --fetch --package serde_json || probe_failure serde_json
    fi
    if [[ ${GITHUB_REF:-} == refs/heads/ci/ohm-host-full-macros-* ]]; then
        for package in quote proc-macro2 darling rustversion async-trait; do
            python3 "$tools/verify-cranelift.py" --ohm "$root" --control-host "$sysroot" \
                --compare --fetch --package "$package" || probe_failure "$package"
        done
    fi
    if [[ ${GITHUB_REF:-} == refs/heads/ci/ohm-host-full-crates-* ]]; then
        # The comparison compiler must stay outside isolated seed builds.
        python3 "$tools/../tests/test_bench_ohm.py"
        python3 "$tools/bench-ohm-host.py" "$root" "$rustle" "$sysroot" --package semver ||
            probe_failure semver
        for package in shlex cfg-if autocfg rustc-demangle rustfilt clru aho-corasick memchr thiserror anyhow tempfile; do
            python3 "$tools/verify-cranelift.py" --ohm "$root" --control-host "$sysroot" \
                --compare --fetch --package "$package" || probe_failure "$package"
        done
    fi
else
    python3 "$tools/test-ohm-shlex.py" "$root" || probe_failure shlex
fi
exit "$status"
