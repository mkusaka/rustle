#!/usr/bin/env bash
# Compare configured and explicit targets in the same workspace and cache.
set -euo pipefail
target=${PROBE_TARGET:?}
arch=${PROBE_ARCH:?}
host=$(uname -m)
repo=${RUSTLE_ROOT:?}
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
cd "$work"
mkdir src
cat > Cargo.toml <<'TOML'
[package]
name = "multi_target"
edition = "2024"
version = "0.1.0"
[workspace]
TOML
cat > src/main.rs <<'RUST'
fn main() { println!("{}", std::env::consts::ARCH); }
RUST
for cli in "$repo/crates/cli/target/debug/cargo-rustle" "$repo/bin/rustle-cli.py"; do
    export CARGO_TARGET_DIR="$work/$(basename "$cli")"
    "$cli" rustle build --offline --target host-tuple --target="$target"
    for triple in "$host-unknown-linux-gnu" "$target"; do
        test -x "$CARGO_TARGET_DIR"/rustle/*/"$triple"/debug/multi_target
    done
    CARGO_BUILD_TARGET=host-tuple "$cli" rustle run --offline --target "$target" >stdout
    grep -Fx "$arch" stdout
    CARGO_BUILD_TARGET="$target" "$cli" rustle run --offline >stdout
    grep -Fx "$arch" stdout
    "$cli" rustle run --offline --config "build.target='$target'" >stdout
    grep -Fx "$arch" stdout
    mkdir -p .cargo
    printf "[build]\ntarget = '%s'\n" "$target" >.cargo/config.toml
    "$cli" rustle run --offline >stdout
    grep -Fx "$arch" stdout
    # The host must win when requested, even with a project cross default.
    RUSTLE_CLIF_ONLY=1 "$cli" rustle run --offline --target=host-tuple >stdout
    grep -Fx "$host" stdout
    CARGO_BUILD_TARGET=host-tuple RUSTLE_CLIF_ONLY=1 "$cli" rustle run --offline >stdout
    grep -Fx "$host" stdout
    RUSTLE_CLIF_ONLY=1 "$cli" rustle run --offline --config "build.target='host-tuple'" >stdout
    grep -Fx "$host" stdout
    rm .cargo/config.toml
    # The same target set must reuse one isolated report/cache directory,
    # regardless of argument order or the source of the target settings.
    test "$(find "$CARGO_TARGET_DIR/rustle" -mindepth 1 -maxdepth 1 -type d | wc -l)" -eq 3
    printf "build.target = ['%s']\n" "$target" >.cargo/cross.toml
    printf "include = ['cross.toml']\nbuild.target = ['host-tuple']\n" >.cargo/config.toml
    "$cli" rustle build --offline
    rm .cargo/config.toml
    "$cli" rustle build --offline --config "build.target=['$target', 'host-tuple', ]"
    test "$(find "$CARGO_TARGET_DIR/rustle" -mindepth 1 -maxdepth 1 -type d | wc -l)" -eq 3
done

if [[ $arch == aarch64 ]]; then
    # Exercise the exact absolute GNU driver path with a threaded static binary.
    cat > src/main.rs <<'RUST'
fn main() {
    let sum = std::thread::spawn(|| (1..=10).sum::<i32>()).join().unwrap();
    println!("{} {} {}", std::env::consts::ARCH, cfg!(target_feature = "crt-static"), sum);
}
RUST
    linker=$(command -v aarch64-linux-gnu-gcc)
    for cli in "$repo/crates/cli/target/debug/cargo-rustle" "$repo/bin/rustle-cli.py"; do
        export CARGO_TARGET_DIR="$work/static-$(basename "$cli")"
        "$cli" rustle run --offline --target "$target" --config "target.$target.linker='$linker'" \
            --config "target.$target.rustflags=['-Ctarget-feature=+crt-static']" >stdout
        grep -Fx 'aarch64 true 55' stdout
        readelf -l "$CARGO_TARGET_DIR"/rustle/*/"$target"/debug/multi_target >segments
        if grep -q 'INTERP' segments; then
            echo 'unexpected interpreter in static AArch64 binary' >&2
            exit 1
        fi
    done
fi

# A target proc macro must coexist with the host library used for expansion.
mkdir -p generator/src
cat >> Cargo.toml <<'TOML'
[dependencies]
generator = { path = "generator" }
TOML
cat > generator/Cargo.toml <<'TOML'
[package]
name = "generator"
version = "0.1.0"
edition = "2024"
[lib]
proc-macro = true
TOML
cat > generator/src/lib.rs <<'RUST'
#[proc_macro]
pub fn source(_: proc_macro::TokenStream) -> proc_macro::TokenStream {
    format!("{:?}", std::env::consts::ARCH).parse().unwrap()
}
RUST
cat > src/main.rs <<'RUST'
fn main() { println!("{} {}", generator::source!(), std::env::consts::ARCH); }
RUST
for cli in "$repo/crates/cli/target/debug/cargo-rustle" "$repo/bin/rustle-cli.py"; do
    export CARGO_TARGET_DIR="$work/$(basename "$cli")"
    "$cli" rustle run --offline --target "$target" --config unstable.dual-proc-macros=true >stdout
    grep -Fx "$host $arch" stdout
    for profile in debug "$target/debug"; do
        find "$CARGO_TARGET_DIR"/rustle/*/"$profile" -name 'libgenerator-*.so' -print -quit | grep -q .
    done
done
