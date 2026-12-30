#!/usr/bin/env bash
# Requires the vendored rust-src tree, GCC's libtsan, and a TSan-compatible host.
set -euo pipefail
root=$(realpath "${1:?expected host sysroot}")
backend=$(realpath "${2:?expected backend plugin}")
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
cd "$work"
mkdir .cargo
library="$root/lib/rustlib/src/rust/library"
cp "$library/.cargo/config.toml" .cargo/
ln -s "$library/vendor" vendor
cat >Cargo.toml <<'TOML'
[workspace]
[package]
name = "tsan_std"
edition = "2024"
version = "0.1.0"
[[bin]]
name = "tsan_std"
path = "main.rs"
TOML
cat >main.rs <<'RUST'
use std::sync::atomic::{AtomicU64, Ordering};
fn main() {
    let x = AtomicU64::new(0);
    std::thread::scope(|s| {
        for _ in 0..4 {
            s.spawn(|| {
                for _ in 0..1000 {
                    x.fetch_add(1, Ordering::SeqCst);
                }
            });
        }
    });
    println!("{}", x.load(Ordering::Acquire));
}
RUST
cat >wrapper <<'SH'
#!/usr/bin/env bash
set -eu
compiler=$1
shift
exec "$compiler" -Zcodegen-backend="$RUSTLE_TEST_PLUGIN" -Clinker=gcc \
    -Clinker-features=-lld -Clink-arg=-fuse-ld=bfd "$@"
SH
chmod +x wrapper
target=x86_64-unknown-linux-gnu
export CARGO_PROFILE_DEV_DEBUG=0 CARGO_INCREMENTAL=0 CARGO_PROFILE_DEV_CODEGEN_UNITS=16
export RUSTC_BOOTSTRAP=1 RUSTC="$root/bin/rustc" RUSTC_WRAPPER="$work/wrapper"
export CARGO_PROFILE_DEV_PANIC=abort
unset CARGO_ENCODED_RUSTFLAGS RUSTC_WORKSPACE_WRAPPER
export RUSTFLAGS="-Cpanic=abort -Zsanitizer=thread -Zunstable-options -Crelocation-model=static -Clink-arg=-no-pie -Zexternal-clangrt -Zpre-link-arg=-Wl,--push-state,--no-as-needed,-l:libtsan.so,--pop-state"
for engine in llvm rustle; do
    export CARGO_TARGET_DIR="$work/$engine"
    if [[ $engine == llvm ]]; then
        export RUSTLE_TEST_PLUGIN=llvm
    else
        export RUSTLE_TEST_PLUGIN="$backend"
    fi
    "$root/bin/cargo" build -Zbuild-std --offline -j1 --target "$target"
    exe="$CARGO_TARGET_DIR/$target/debug/tsan_std"
    readelf -d "$exe" >dynamic
    grep NEEDED dynamic >needed
    head -1 needed | grep -q libtsan.so
    if grep -Eq 'LLVM|clang_rt' needed; then exit 1; fi
    nm -u "$exe" >imports
    grep -q __tsan_atomic64_fetch_add imports
    TSAN_OPTIONS=halt_on_error=1 "$exe" >"$engine.stdout"
    grep -Fx 4000 "$engine.stdout"
done
cmp llvm.stdout rustle.stdout
