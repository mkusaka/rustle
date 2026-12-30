#!/usr/bin/env bash
# Exercise an installed Ohm compiler without a seed, rustup or Cargo.
set -euo pipefail
fail() { printf '%s\n' "$1" >&2; exit 1; }
driver_only=0
if [[ ${1:-} == --driver-only ]]; then driver_only=1; shift; fi
[[ $# == 1 && -d $1 ]] || fail 'Usage: tools/smoke-ohm-host.sh [--driver-only] HOST'
tools=$(realpath -e "$(dirname "$0")")
source "$tools/host-seed.sh"
root=$(realpath -e "$1")
triple=$(rustle_host_triple)
target="$root/lib/rustlib/$triple"
rustc="$root/bin/rustc"
plugins=("$target"/codegen-backends/*.so)
[[ -x $rustc && ${#plugins[@]} == 1 && -f ${plugins[0]} ]] || fail 'Expected rustc and a single backend'
case ${plugins[0]##*/} in
    librustc_codegen_cranelift.so|librustc_codegen_cranelift-1.100.0-dev.so) ;;
    *) fail 'Unexpected Ohm backend filename' ;;
esac
unset LD_PRELOAD LD_AUDIT RUSTC_OVERRIDE_VERSION_STRING RUSTC_LOG RUSTFLAGS OHM_SOURCE
export LD_LIBRARY_PATH="$root/lib:$target/lib" RUSTC_BOOTSTRAP=1 LC_ALL=C
export PATH=/usr/bin:/bin
work=$(realpath -e "$(mktemp -d)")
trap 'rm -rf -- "$work"' EXIT
cd "$work"

check_runtime() {
    ldd "$1" >deps 2>&1 || fail 'Cannot inspect dynamic dependencies'
    if rustle_unexpected_libraries deps; then fail 'LLVM or missing runtime library'; fi
}
for file in "$rustc" "${plugins[0]}"; do
    check_runtime "$file"
    grep -Fq "=> $root/lib/librustc_driver" deps || fail 'Expected the staged compiler driver'
    grep -Fq "=> $root/lib/libstd-" deps || fail 'Expected the staged host standard library'
done
"$rustc" -vV >version 2>log || fail 'Ohm driver could not load its default backend'
for line in 'rustc 1.100.0-dev (0b3807717 2026-12-13) (ohm-1.100.0-18)' \
    'binary: rustc' 'commit-hash: 0b38077174b1df40ae83c6f02897361f5af1d321' \
    "host: $triple" 'release: 1.100.0-dev'; do
    grep -Fxq "$line" version || fail 'Unexpected Ohm version identity'
done
grep -Eq '^Cranelift version: 0\.135\.0 .*\(rustle-gnu-as-v1\)' version || fail 'Expected staged Cranelift'
if grep -q '^LLVM version:' version || "$rustc" -Zcodegen-backend=llvm -vV >log 2>&1; then
    fail 'LLVM backend unexpectedly available'
fi
[[ $("$rustc" --print sysroot 2>log) == "$root" ]] || fail 'Unexpected compiler sysroot'

if (( driver_only )); then
    # Target core is not built yet. Use the marker traits from Ohm's
    # tests/auxiliary/minicore.rs and let a C caller verify the native ABI.
    cat >answer.rs <<'RS'
#![feature(no_core, lang_items)]
#![allow(internal_features)]
#![no_core]
#[lang = "pointee_sized"] pub trait PointeeSized {}
#[lang = "meta_sized"] pub trait MetaSized: PointeeSized {}
#[lang = "sized"] pub trait Sized: MetaSized {}
#[lang = "destruct"] pub trait Destruct: PointeeSized {}
#[lang = "copy"] pub trait Copy: Sized {}
impl Copy for i32 {}
#[unsafe(no_mangle)]
pub extern "C" fn answer() -> i32 { 42 }
RS
    "$rustc" --edition=2024 --crate-type=lib --emit=obj=answer.o -Cpanic=abort answer.rs \
        >log 2>&1 || fail 'Ohm no_core code generation failed'
    cat >main.c <<'C'
extern int answer(void);
int main(void) { return answer() == 42 ? 0 : 1; }
C
    gcc -fuse-ld=bfd main.c answer.o -o probe >log 2>&1 || fail 'Ohm native object link failed'
else
    OHM_RUSTC="$rustc" python3 "$tools/../tests/test_ohm_relink.py" OhmRelink.test_relink_markers >log 2>&1 ||
        fail 'Ohm rlib dep-info classification failed'
    grep -Fxq OK log || fail 'Ohm relink marker tests did not run'
    cat >main.rs <<'RS'
#[cfg(target_arch = "aarch64")]
core::arch::global_asm!(".global answer", "answer:", "mov w0, #42", "ret");
#[cfg(target_arch = "x86_64")]
core::arch::global_asm!(".global answer", "answer:", "mov eax, 42", "ret");
unsafe extern "C" { fn answer() -> i32; }
fn main() {
    let value = std::thread::spawn(|| unsafe { answer() }).join().unwrap();
    assert_eq!(value, 42);
}
RS
    "$rustc" --edition=2024 -Cpanic=unwind main.rs -o probe >log 2>&1 || fail 'Ohm std link failed'
fi
check_runtime ./probe
env -i PATH=/usr/bin:/bin ./probe >log 2>&1 || fail 'Ohm native probe failed'
if (( driver_only )); then
    echo 'Ohm driver and no_core object passed. Target std and relink markers require the full smoke test.'
else
    echo 'Ohm driver, relink markers and native std program passed.'
fi
