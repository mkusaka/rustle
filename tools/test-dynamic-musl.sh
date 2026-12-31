#!/usr/bin/env bash
# Requires a GNU musl cross driver and a matching QEMU runtime sysroot.
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd -P)
export RUSTLE_ROOT="$repo" RUSTLE_TRACE=1
export RUSTLE_CLIF_BACKEND
RUSTLE_CLIF_BACKEND=$(realpath -e "${1:?expected a Cranelift plugin path}")
export RUSTLE_BACKEND=${RUSTLE_BACKEND:-"$repo/crates/backend/target/debug/librustc_codegen_rustle.so"}
export RUSTLE_ENGINE=cranelift RUSTLE_CLIF_ONLY=1
case ${2:-aarch64} in
    aarch64)
        arch=aarch64
        machine=AArch64
        target=aarch64-unknown-linux-musl
        export CARGO_TARGET_AARCH64_UNKNOWN_LINUX_MUSL_RUNNER=${CARGO_TARGET_AARCH64_UNKNOWN_LINUX_MUSL_RUNNER:-qemu-aarch64} ;;
    riscv64)
        arch=riscv64
        machine=RISC-V
        target=riscv64gc-unknown-linux-musl
        export CARGO_TARGET_RISCV64GC_UNKNOWN_LINUX_MUSL_RUNNER=${CARGO_TARGET_RISCV64GC_UNKNOWN_LINUX_MUSL_RUNNER:-qemu-riscv64} ;;
    *) echo "expected aarch64 or riscv64" >&2; exit 2 ;;
esac
export RUSTFLAGS="-Clinker=$arch-linux-musl-gcc -Clink-self-contained=no -Ctarget-feature=-crt-static"
unset CARGO_ENCODED_RUSTFLAGS
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
cd "$work"
mkdir -p src dynamic/src
cat >Cargo.toml <<'EOF'
[workspace]
[package]
name="dynamic_musl_app"
version="0.1.0"
edition="2024"
[profile.dev]
panic="abort"
[profile.release]
panic="abort"
[target.'cfg(not(target_feature="crt-static"))'.dependencies]
dynamic={path="dynamic"}
EOF
cat >dynamic/Cargo.toml <<'EOF'
[package]
name="dynamic"
version="0.1.0"
edition="2024"
EOF
cat >dynamic/src/lib.rs <<'EOF'
pub fn answer() -> i32 { 42 }
EOF
cat >build.rs <<'EOF'
fn main() {
    assert!(!std::env::var("CARGO_CFG_TARGET_FEATURE").unwrap().split(',').any(|x|x=="crt-static"));
}
EOF
cat >src/main.rs <<'EOF'
#[cfg(target_feature = "crt-static")]
compile_error!("expected dynamic target");
fn main() {
    assert_eq!(std::thread::spawn(dynamic::answer).join().unwrap(),42);
    println!("musl dynamic thread passed");
}
EOF

for cli in "${RUSTLE_TEST_CLI:-$repo/crates/cli/target/debug/cargo-rustle}" "$repo/bin/rustle-cli.py"; do
    export CARGO_TARGET_DIR="$work/$(basename "$cli")"
    config="target.$target.rustflags=['-Clinker=$arch-linux-musl-gcc','-Clink-self-contained=no','-Ctarget-feature=-crt-static']"
    env -u RUSTFLAGS "$cli" rustle check --offline --target "$target" --config "$config"
    "$cli" rustle run --offline --target "$target" >stdout
    grep -Fxq 'musl dynamic thread passed' stdout
    binary=("$CARGO_TARGET_DIR"/rustle/*/"$target"/debug/dynamic_musl_app)
    LC_ALL=C readelf -Whld "${binary[@]}" >elf
    grep -Eq "Machine: +$machine" elf
    grep -Fq "/lib/ld-musl-$arch.so.1" elf
    grep -Fq 'Shared library: [libc.so]' elf
done
