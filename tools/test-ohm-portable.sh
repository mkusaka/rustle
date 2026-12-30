#!/usr/bin/env bash
# Use the installed Ohm distribution in a private rustup home.
set -euo pipefail
fixtures=$(cd "$(dirname "$0")/.." && pwd -P)
repo=$(realpath -e "${RUSTLE_TEST_INSTALL:-$fixtures}")
host=$(realpath -e "${1:-$repo/target/host}")
product=$(realpath -e "${2:-$repo/target/portable}")
ohm_cargo=$(rustup which --toolchain ohm cargo)
ohm=$(realpath -e "$(dirname "$ohm_cargo")/..")
tmp=$(mktemp -d)
tmp=$(realpath -e "$tmp")
bundle=
cleanup() {
    if [[ $bundle == "$repo"/target/toolchains/rustle.* && -L $bundle/repo ]]; then
        rm -rf -- "$bundle"
    fi
    rm -rf -- "$tmp"
}
trap cleanup EXIT
export RUSTUP_HOME="$tmp/home" CARGO_HOME="$tmp/cargo" CARGO_TARGET_DIR="$tmp/target"
export CARGO_BUILD_BUILD_DIR="$tmp/target" CARGO_NET_OFFLINE=true
export CARGO_PROFILE_DEV_DEBUG=0 RUSTLE_TRACE=1
unset RUSTUP_TOOLCHAIN RUSTUP_TOOLCHAIN_SOURCE CARGO RUSTFLAGS CARGO_ENCODED_RUSTFLAGS
mkdir -p "$tmp/automatic" "$tmp/logs" "$RUSTUP_HOME" "$CARGO_HOME"
cd "$tmp"
rustup toolchain link ohm "$ohm"
"$repo/tools/link-toolchain.sh" "$host" "$product"
bundle=$(realpath -e "$RUSTUP_HOME/toolchains/rustle")
# Exercise Ohm's real frontend separately from the LLVM-free Cargo route.
# Ohm's own process may load LLVM even when it only emits text MIR.
for use_python in 0 1; do
(
    mkdir -p "bridge-$use_python/src" "bridge-$use_python/helper/src"
    cd "bridge-$use_python"
    cp "$fixtures/examples/ohm/Cargo.toml" .
    cp "$fixtures/examples/ohm/src/main.rs" src/
    printf '\n[build-dependencies]\nhelper={path="helper"}\n' >> Cargo.toml
    printf '\n#[cfg(not(host_ready))]\ncompile_error!("missing build script");\n' >> src/main.rs
    printf '[package]\nname="helper"\nversion="0.1.0"\nedition="2021"\n' > helper/Cargo.toml
    printf 'pub fn ready() -> bool { true }\n' > helper/src/lib.rs
    cat >build.rs <<'RS'
fn main() {
    assert!(helper::ready());
    println!("cargo:rustc-check-cfg=cfg(host_ready)");
    println!("cargo:rustc-cfg=host_ready");
}
RS
    unset RUSTC RUSTDOC RUSTLE_TOOLCHAIN RUSTLE_SYSROOT RUSTLE_OHM_HOST_TOOLCHAIN
    export RUSTLE_ENGINE=direct RUSTLE_OHM_MIR=1 RUSTLE_ROOT="$repo"
    export RUSTLE_MIR_ADAPTER="$repo/target/tools/rustle-mir-adapter"
    export RUSTLE_PYTHON="$use_python" PATH="$repo/bin:$PATH"
    # The installed prefix has no checkout-local crates/cli/target tree.
    if [[ $use_python == 0 ]]; then
        export PATH="$product:$PATH"
        [[ $(command -v cargo-rustle) == "$product/cargo-rustle" ]]
    fi
    if cargo +ohm rustle build --offline >stdout 2>reject.log; then
        echo 'Ohm MIR accepted an implicit host compiler' >&2
        exit 1
    fi
    grep -Fq 'RUSTLE_OHM_HOST_TOOLCHAIN' reject.log
    export RUSTLE_OHM_HOST_TOOLCHAIN=rustle
    status=0
    cargo +ohm rustle run --offline >stdout 2>bridge.log || status=$?
    if [[ $status != 42 ]] || ! grep -Fq 'Ohm build dependency using registered Cranelift host' bridge.log; then
        echo 'Ohm MIR with Cranelift build dependencies failed' >&2
        exit 1
    fi
)
done
# Check reactivation with an existing bundle. Neither stale command
# proxies nor a compiler pointing at the Ohm host may shadow Rustle.
(source "$repo/tools/activate-ohm.sh" rustle)
for tool in cargo rustup; do
    ln -s "$host/bin/cargo" "$bundle/compilers/$tool"
    if (source "$repo/tools/activate-ohm.sh" rustle) 2>stale.log; then
        echo "Accepted a conflicting $tool executable" >&2
        exit 1
    fi
    grep -Fq "Unexpected $tool executable" stale.log
    rm "$bundle/compilers/$tool"
done
ln -sfn "$ohm/bin/rustc" "$bundle/compilers/rustc"
if (source "$repo/tools/activate-ohm.sh" rustle) 2>stale.log; then
    echo 'Accepted a mismatched compiler link' >&2
    exit 1
fi
grep -Fq 'Expected Rustle rustc' stale.log
rm "$bundle/compilers/rustc"
# A registered checkout also supports Ohm without shell activation.
printf 'Hello\n' | PATH="$repo/bin:$PATH" LD_DEBUG=libs LD_DEBUG_OUTPUT="$tmp/automatic/loader" \
    CARGO_BUILD_BUILD_DIR="$tmp/plain" cargo +ohm rustle run --offline --locked \
    --target-dir "$tmp/plain" --manifest-path "$fixtures/examples/hosted/Cargo.toml" -- 32 \
    >plain.stdout 2>plain.log
grep -Fxq 'hELLO' plain.stdout
# rustup can prepend compiler proxies even without an installed plugin.
mkdir -p "$CARGO_HOME/bin"
cat >"$CARGO_HOME/bin/rustc" <<'SH'
#!/bin/sh
: > "${0%/*}/called"
exit 98
SH
chmod +x "$CARGO_HOME/bin/rustc"
ln -s rustc "$CARGO_HOME/bin/rustdoc"
(
    source "$repo/tools/activate-ohm.sh" rustle
    [[ :$PATH: == *":$CARGO_HOME/bin:"* ]]
    for compiler in rustc rustdoc; do
        rustup run ohm sh -c 'exec "$1" -vV' sh "$compiler" 2>proxy.log |
            grep -F "Cranelift version:" >/dev/null
    done
)
# Cargo can also prefer a stale plugin from its home over the product.
ln -s rustc "$CARGO_HOME/bin/cargo-rustle"
source "$repo/tools/activate-ohm.sh" rustle
[[ $CARGO_HOME == "$tmp/cargo" && $(command -v cargo-rustle) -ef "$product/cargo-rustle" ]]
cargo +ohm -V | grep -q '(ohm-'
run_ohm() {
    LD_DEBUG=libs LD_DEBUG_OUTPUT="$tmp/logs/loader" cargo +ohm rustle "$@"
}
source "$fixtures/tools/check-shared-std.sh"
rustle_check_shared_std run_ohm "$product" "$tmp"
printf 'Hello\n' | run_ohm run --offline --locked \
    --manifest-path "$fixtures/examples/hosted/Cargo.toml" -- 32 >stdout 2>run.log
grep -Fxq 'hELLO' stdout
for example in hosted features; do
    run_ohm test --offline --locked --manifest-path "$fixtures/examples/$example/Cargo.toml" \
        >"$example.stdout" 2>"$example.log"
    grep -Fq '1 passed; 0 failed' "$example.stdout"
    grep -Fq 'rustle-clif: rustdoc' "$example.log"
done
grep -Fq 'rustle-clif: host' features.log
grep -Fq 'tests::host_tools_and_assembly ... ok' features.stdout
logs=(plain.log run.log hosted.log features.log)
if [[ -f $host/lib/rustlib/rustle-clippy.json ]]; then
    run_ohm clippy --offline --locked --lib --manifest-path "$fixtures/examples/hosted/Cargo.toml" \
        >clippy.stdout 2>clippy.log
fi
if command -v cargo-nextest >/dev/null; then
    # Nextest invokes a separate Cargo metadata command before compilation.
    # Exercise this path without passing any Ohm overrides from the shell.
    unset CARGO_UNSTABLE_OHM_DEFAULTS
    run_ohm nextest run --offline --locked --lib --manifest-path "$fixtures/examples/hosted/Cargo.toml" \
        >nextest.stdout 2>nextest.log
    grep -Fq '2 passed' nextest.log
    logs+=(nextest.log)
fi
# Keep source edits, logs and Cargo products outside one another's trees.
mkdir -p watch/src
cp "$fixtures/examples/hosted"/{Cargo.toml,Cargo.lock} watch/
cp "$fixtures/examples/hosted/src/lib.rs" watch/src/
# Probe the PATH that Cargo actually passes to a build script. Calling
# env!("RUSTC") here would miss a fallback through rustup's Ohm proxy.
cat >watch/build.rs <<'RS'
fn main() {
    for tool in ["rustc", "rustdoc"] {
        let version = std::process::Command::new(tool).arg("-vV").output().unwrap();
        assert!(version.status.success());
        assert!(String::from_utf8(version.stdout).unwrap().contains("Cranelift version:"));
    }
}
RS
LD_DEBUG=libs LD_DEBUG_OUTPUT="$tmp/logs/loader" python3 - <<'PYTHON'
import os
from pathlib import Path
import signal
import subprocess
import time

source = Path("watch/src/main.rs")
source.write_text('fn main() { println!("observed 42"); }')
with Path("watch.log").open("w") as log:
    watcher = subprocess.Popen(
        ["cargo", "+ohm", "rustle", "watch", "--run", "--offline", "--locked"],
        cwd="watch", stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
    )

    def expect(marker):
        deadline = time.monotonic() + 180
        while watcher.poll() is None and time.monotonic() < deadline:
            if marker in Path("watch.log").read_text(errors="replace").splitlines():
                return
            time.sleep(0.1)
        raise SystemExit(f"Ohm watch did not print {marker!r}")

    try:
        expect("observed 42")
        source.write_text('fn main() { println!("observed 43"); }')
        expect("observed 43")
    finally:
        if watcher.poll() is None:
            os.killpg(watcher.pid, signal.SIGTERM)
        watcher.wait(timeout=15)
PYTHON
logs+=(watch.log)
if [[ -e "$tmp/cargo/bin/called" ]]; then
    echo "Ohm selected a stale compiler or plugin from Cargo home" >&2
    exit 1
fi
for log in "${logs[@]}"; do
    grep -Fq '"backend":"cranelift"' "$log"
    grep -Fq '"llvm":false' "$log"
    grep -Fq '"llvm_items":0' "$log"
done
# The explicit selector must not mask missing observations on the automatic route.
python3 "$repo/tools/audit-registered.py" "$tmp/automatic" "$tmp/logs"
echo 'Ohm Cargo, Rustle code generation, tests and loader checks passed.'
