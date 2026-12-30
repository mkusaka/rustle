#!/usr/bin/env bash
# Exercise the Rustle launchers with a native build script and a cross target.
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd -P)
plugin=$(realpath -e "${1:?expected a Cranelift plugin path}")
nightly=nightly-2026-11-13
root=$(rustc +"$nightly" --print sysroot)
case "${2:?expected x86_64, aarch64 or riscv64}" in
    x86_64) target=x86_64-unknown-linux-gnu ;;
    aarch64) target=aarch64-unknown-linux-gnu ;;
    riscv64) target=riscv64gc-unknown-linux-gnu ;;
    *) echo 'expected x86_64, aarch64 or riscv64' >&2; exit 2 ;;
esac
arch=$2
host=$(uname -m)
[[ $arch != "$host" ]] || { echo 'expected a different target architecture' >&2; exit 2; }
features=()
if [[ $host == aarch64 ]]; then
    features+=(--no-default-features)
fi
export PROBE_TARGET="$target" PROBE_ARCH="$arch"
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
export LIBRARY_PATH="$root/lib${LIBRARY_PATH:+:$LIBRARY_PATH}"
for crate in cli backend; do
    cargo +"$nightly" build --locked "${features[@]}" --manifest-path "$repo/crates/$crate/Cargo.toml"
done
export RUSTLE_ROOT="$repo" RUSTLE_CLIF_BACKEND="$plugin" RUSTLE_TRACE=1
export RUSTLE_BACKEND="$repo/crates/backend/target/debug/librustc_codegen_rustle.so"
export CARGO="$root/bin/cargo" RUSTUP_TOOLCHAIN="$nightly"
runner="CARGO_TARGET_${target^^}_RUNNER"
runner=${runner//-/_}
# Ubuntu 24.04 ARM runners ship QEMU 8.2.2. Its x86 emulator can
# segfault on /proc/self/maps (qemu-project/qemu#2168). Only replace
# the CI default. Use the same runner for Cargo, rustdoc and nextest.
if [[ $host == aarch64 && $arch == x86_64 && ${GITHUB_ACTIONS:-} == true && -z ${!runner:-} ]] &&
    [[ $(qemu-x86_64 --version) == "qemu-x86_64 version 8."* ]]; then
    deb="$work/qemu.deb"
    sha=c73711af02b97cd5e2667e735d9c06890c57165517110ca4e646c95a7083158d
    curl -fsSL --retry 3 --max-time 300 -o "$deb" \
        https://deb.debian.org/debian/pool/main/q/qemu/qemu-user_10.0.13+ds-0+deb13u1_arm64.deb
    echo "$sha  $deb" | sha256sum --status -c -
    dpkg-deb --fsys-tarfile "$deb" | tar -C "$work" -xf - ./usr/bin/qemu-x86_64
    "$work/usr/bin/qemu-x86_64" --version
    export "$runner=$work/usr/bin/qemu-x86_64 -L /usr/x86_64-linux-gnu"
fi
export "$runner=${!runner:-qemu-$arch -L /usr/$arch-linux-gnu}"
cd "$work"
mkdir src
cat > Cargo.toml <<'TOML'
[package]
name = "cross_cli"
edition = "2024"
version = "0.1.0"
[workspace]
TOML
cat > build.rs <<'RUST'
fn main() {
    assert_eq!(std::env::var("HOST").unwrap(), format!("{}-unknown-linux-gnu", std::env::consts::ARCH));
    assert_eq!(std::env::var("TARGET").unwrap(), std::env::var("PROBE_TARGET").unwrap());
    println!("cargo:rustc-env=BUILD_HOST={}", std::env::consts::ARCH);
}
RUST
cat > src/lib.rs <<'RUST'
#[cfg(target_arch = "x86_64")]
core::arch::global_asm!(".global from_asm", "from_asm:", "mov eax, 42", "ret");
/// ```
/// assert_eq!(std::env::consts::ARCH, env!("PROBE_ARCH"));
/// assert_eq!(cross_cli::sum(), 1023);
/// ```
pub fn sum() -> u64 {
    #[cfg(target_arch = "x86_64")]
    unsafe {
        unsafe extern "C" { fn from_asm() -> u32; }
        assert_eq!(from_asm(), 42);
    }
    let mut v: Vec<_> = (0..10).map(|n| 1_u64.rotate_left(n)).collect();
    v.sort_unstable();
    v.into_iter().sum()
}
RUST
cat > src/main.rs <<'RUST'
use cross_cli::sum;
fn main() {
    println!("{} {} {}", env!("BUILD_HOST"), std::env::consts::ARCH, sum());
}
#[test]
fn smoke() { assert_eq!(sum(), 1023); }
RUST
for cli in "$repo/crates/cli/target/debug/cargo-rustle" "$repo/bin/rustle-cli.py"; do
    args=(--offline --target "$target" --config "target.$target.linker='$arch-linux-gnu-gcc'")
    "$cli" rustle check "${args[@]}" --all-targets
    "$cli" rustle build "${args[@]}"
    "$cli" rustle run "${args[@]}" >stdout 2>run-log || { cat run-log >&2; exit 1; }
    grep -Fxq "$host $arch 1023" stdout
    python3 "$repo/tools/audit-cross-trace.py" run-log
    # A CLI runner must also work without the environment default.
    (
        setting=$(python3 -c 'import json,sys; print(json.dumps(sys.argv[1].split()))' "${!runner}")
        unset "$runner"
        "$cli" rustle run "${args[@]}" --config "target.$target.runner=$setting" >stdout
        grep -Fxq "$host $arch 1023" stdout
    )
    "$cli" rustle test "${args[@]}" >stdout
    test "$(grep -Fc '1 passed; 0 failed' stdout)" -eq 2
done
"$repo/tools/test-cross-targets.sh"
"$repo/tools/test-cross-tools.sh"
bash "$repo/tools/test-cross-install.sh"
"$repo/tools/test-cross-nextest.sh"
python3 "$repo/tools/test-cross-watch.py"
"$repo/tools/test-cross-build-std.sh" "$root"
