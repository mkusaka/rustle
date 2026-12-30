#!/usr/bin/env bash
# Exercise the host bootstrap path without building a second compiler.
set -euo pipefail
[[ $# == 1 ]] || { echo "Usage: tools/test-host-seed.sh HOST" >&2; exit 2; }
seed=$(realpath -e "$1")
tools=$(realpath "$(dirname "$0")")
source "$tools/host-seed.sh"
triple=$(rustle_host_triple)
hash=8eb778d04094d3af4b26580cab327e0413eb1e02
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
cd "$work"
unset RUSTFLAGS CARGO_ENCODED_RUSTFLAGS RUSTC_WORKSPACE_WRAPPER RUSTDOC
export CARGO_HOME="$work/cargo" CARGO_TARGET_DIR="$work/target" CARGO_BUILD_BUILD_DIR="$work/target"
export CARGO_INCREMENTAL=0 CARGO_PROFILE_DEV_DEBUG=0
mkdir reject
for program in cargo rustc rustup rustdoc; do
    printf '#!/bin/sh\nexit 99\n' >"reject/$program"
    chmod +x "reject/$program"
done
export PATH="$work/reject:$PATH"
# Reach the archive check through the actual entry point without downloading
# or rebuilding the compiler. None of the default toolchain commands may run.
touch invalid-archive
expect_bootstrap_error() {
    local rebuild=$1 host_seed=$2 diagnostic=$3
    if RUSTLE_HOST_ARCHIVE="$work/invalid-archive" RUSTLE_HOST_SEED="$host_seed" \
        RUSTLE_REBUILD_HOST_STD="$rebuild" "$tools/bootstrap-host.sh" "$work/dest" 2>bootstrap.log; then
        echo "Unexpected bootstrap success with RUSTLE_REBUILD_HOST_STD=$rebuild" >&2
        exit 1
    fi
    grep -Fq "$diagnostic" bootstrap.log
    test ! -e dest
}
RUSTLE_REBUILD_CARGO=invalid expect_bootstrap_error 0 "$seed" 'Expected RUSTLE_REBUILD_CARGO=0 or 1'
RUSTLE_REBUILD_CARGO=1 expect_bootstrap_error 1 "$seed" 'Host source archive checksum mismatch'
expect_bootstrap_error 0 "$seed" 'Host source archive checksum mismatch'
expect_bootstrap_error 1 "$seed" 'Host source archive checksum mismatch'
RUSTLE_STAGE0_CODEGEN=nightly expect_bootstrap_error 1 "" 'Rebuilding host std requires Cranelift'
RUSTLE_STAGE0_CODEGEN=nightly expect_bootstrap_error 0 "$seed" 'Nightly codegen conflicts'
RUSTLE_STAGE0_CODEGEN=invalid expect_bootstrap_error 0 "" 'Expected RUSTLE_STAGE0_CODEGEN'
expect_bootstrap_error 2 "$seed" 'Expected RUSTLE_REBUILD_HOST_STD=0 or 1'
# A standalone sysroot build must isolate native dependencies even without
# the portable builder. Stop at Cargo after checking its environment.
(
    host="$work/standalone"
    src="$host/lib/rustlib/src/rust/library"
    mkdir -p "$host/bin" "$src"/{sysroot,vendor,core/src/cmp,portable-simd/crates/core_simd/src/vendor}
    touch "$src/sysroot/Cargo.toml" "$src/portable-simd/crates/core_simd/src/vendor/x86.rs"
    echo 'is_bytewise_comparable!(bool, char, super::Ordering, crate::ascii::Char);' >"$src/core/src/cmp/bytewise.rs"
    mkdir -p "$src/compiler-builtins/compiler-builtins/src"
    cp "$seed/lib/rustlib/src/rust/library/compiler-builtins/compiler-builtins/src/aarch64_outline_atomics.rs" \
        "$src/compiler-builtins/compiler-builtins/src/"
    cat >"$host/bin/rustc" <<'SH'
#!/usr/bin/env bash
if [[ $1 == --print ]]; then dirname "$(dirname "$0")"; else echo 'Cranelift version: probe'; fi
SH
    cat >"$host/bin/cargo" <<'SH'
#!/usr/bin/env bash
set -euo pipefail
[[ $1 == build && $RUSTC_WRAPPER == */clif-rustc ]]
target_cc=CC_$(uname -m)_unknown_linux_gnu
[[ $HOST_CC == gcc && ${!target_cc} == gcc && $TARGET_AR == gcc-ar ]]
[[ $LD == ld.bfd && -z $LDFLAGS && -z $CFLAGS ]]
exit 73
SH
    chmod +x "$host/bin/"{rustc,cargo}
    backend="$host/librustc_codegen_cranelift.so"
    touch "$backend"
    "$host/bin/rustc" -vV >"$backend.rustc-version"
    status=0
    export "CC_${triple//-/_}=clang"
    HOST_CC=clang TARGET_AR=llvm-ar LD=ld.lld \
        CFLAGS=-flto LDFLAGS=-fuse-ld=lld RUSTLE_STD_RUSTC="$host/bin/rustc" \
        RUSTLE_CLIF_BACKEND="$backend" "$tools/build-sysroot.sh" "$work/standalone-std" || status=$?
    [[ $status == 73 && ! -e "$work/standalone-std" ]]
)
# Exercise the portable builder with an offline workspace and default
# rustup proxies unavailable. Keep the full sysroot build in its own job.
(
    mkdir -p portable/tools portable/crates/backend/src/bin
    cp "$tools"/{build-portable.sh,host-seed.sh,clif-rustc,audit-native.py,stage-build-std.py} portable/tools/
    cd portable
    ln -s backend crates/cli
    cat >crates/backend/Cargo.toml <<'TOML'
[package]
name = "portable-probe"
version = "0.0.0"
edition = "2024"
[features]
resident = []
[lib]
name = "rustc_codegen_rustle"
crate-type = ["dylib"]
TOML
    touch crates/backend/src/lib.rs
    for bin in cargo-rustle rustle-rustc; do
        echo 'fn main() {}' >"crates/backend/src/bin/$bin.rs"
    done
    cat >crates/backend/build.rs <<'RS'
fn main() {
    for tool in ["rustc".into(), "rustdoc".into(), std::env::var_os("RUSTDOC").unwrap()] {
        let output = std::process::Command::new(tool).arg("-vV").output().unwrap();
        assert!(output.status.success());
        assert!(String::from_utf8(output.stdout).unwrap().contains("Cranelift version:"));
    }
    assert_eq!(std::env::var("HOST_CC").unwrap(), "gcc");
    assert_eq!(std::env::var("AR").unwrap(), "gcc-ar");
}
RS
    cat >tools/build-sysroot.sh <<'SH'
#!/usr/bin/env bash
set -eu
[[ $(command -v rustc) == "$RUSTLE_STD_RUSTC" && $(command -v rustdoc) == "$RUSTDOC" ]]
[[ $RUSTLE_CLIF_BACKEND == "$RUSTLE_BUILD_CLIF" && $TARGET_CC == gcc && -z $CFLAGS ]]
[[ $1 == --shared-std ]]
lib=$2/lib/rustlib/$(uname -m)-unknown-linux-gnu/lib
mkdir -p "$lib"
echo "int probe(void){return 42;}" | gcc -x c -c - -o probe.o
gcc-ar crs "$lib/libstd-probe.rlib" probe.o
SH
    # The fixture builds empty binaries. Check Clippy dispatch and staging here.
    # The real portable build runs the lint and loader checks.
    cat >tools/test-host-clippy.py <<'PY'
from pathlib import Path
import sys

host, product = map(Path, sys.argv[1:])
assert (host / "lib/rustlib/rustle-clippy.json").is_file()
assert (product / "cargo-rustle").is_file()
assert (product / "librustc_codegen_rustle.so").is_file()
assert (product / "sysroot/lib/rustlib/src/rust/library/Cargo.lock").is_file()
(product / "clippy-tested").touch()
PY
    chmod +x tools/build-sysroot.sh
    export CARGO_NET_OFFLINE=true
    cat >crates/backend/Cargo.lock <<'LOCK'
version = 4

[[package]]
name = "portable-probe"
version = "0.0.0"
LOCK
    unset RUSTLE_BOOTSTRAP_SYSROOT RUSTLE_BOOTSTRAP_CLIF
    HOST_CC=clang TARGET_CC=clang AR=llvm-ar CFLAGS=-flto CARGO_BUILD_RUSTFLAGS=-Cembed-bitcode=yes \
        RUSTDOC=reject CARGO_BUILD_RUSTDOC=reject RUSTC_WORKSPACE_WRAPPER=reject \
        tools/build-portable.sh "$seed" product
    if [[ -f $seed/lib/rustlib/rustle-clippy.json ]]; then
        test -f product/clippy-tested
    else
        test ! -e product/clippy-tested
    fi
    test -f product/sysroot/lib/rustlib/src/rust/library/Cargo.lock
    grep -Fq 'path = "vendor/' product/sysroot/lib/rustlib/src/rust/library/Cargo.toml
)
# The private compiler that builds rustdoc is the only incomplete host.
mkdir -p pending/bin
ln -s "$seed/lib" pending/lib
ln -s "$seed/bin/rustc" "$seed/bin/cargo" pending/bin/
if (rustle_use_host_seed "$work/pending" "$hash") 2>missing.log; then
    echo "Accepted a seed without rustdoc" >&2
    exit 1
fi
grep -Fq 'Expected an executable seed rustdoc' missing.log
(
    rustle_use_host_seed "$work/pending" "$hash" --building-rustdoc
    [[ $(command -v rustdoc) == "$RUSTDOC" ]]
    if rustdoc -vV 2>pending.log; then exit 1; fi
    grep -Fq 'Rustdoc is not yet staged' pending.log
)
ln -s "$seed/bin/rustc" pending/bin/rustdoc
if (rustle_use_host_seed "$work/pending" "$hash") 2>wrong.log; then
    echo "Accepted a mismatched rustdoc" >&2
    exit 1
fi
grep -Fq 'Expected the pinned Cranelift host rustdoc' wrong.log
export RUSTDOC=reject CARGO_BUILD_RUSTDOC=reject RUSTDOCFLAGS=--invalid
export CARGO_ENCODED_RUSTDOCFLAGS=--invalid CARGO_BUILD_RUSTDOCFLAGS=--invalid
rustle_use_host_seed "$seed" "$hash"
[[ $RUSTDOC == "$seed/bin/rustdoc" && $(command -v rustdoc) == "$RUSTDOC" ]]
[[ ! -v CARGO_BUILD_RUSTDOC && ! -v RUSTDOCFLAGS && ! -v CARGO_BUILD_RUSTDOCFLAGS ]]
[[ -z $CARGO_ENCODED_RUSTDOCFLAGS ]]
if (rustle_use_host_seed "$seed" invalid) 2>/dev/null; then
    echo "Accepted a mismatched compiler" >&2
    exit 1
fi
(
    export HOST_CC=clang "CXX_${triple//-/_}=clang++" AR=llvm-ar HOST_RANLIB=llvm-ranlib
    export NM=llvm-nm HOST_LD=ld.lld TARGET_AS=clang ASFLAGS=-flto NMFLAGS=--plugin
    export CFLAGS=-flto HOST_CXXFLAGS=-flto LDFLAGS=-fuse-ld=lld RUSTC_WORKSPACE_WRAPPER=reject
    CFG_VER_DESCRIPTION="Rustle Cranelift" rustle_with_gnu_tools "$triple" python3 - "$triple" <<'PY'
import os
import sys
from subprocess import run

triple = sys.argv[1]
env = os.environ
assert env["CFG_VER_DESCRIPTION"] == "Rustle Cranelift"
assert env["RUSTC_WRAPPER"].endswith("/host-seed.sh") and env["RUSTLE_BUILD_CLIF"]
assert not env["RUSTC_WORKSPACE_WRAPPER"]
tools = dict(CC="gcc", CXX="g++", AR="gcc-ar", RANLIB="gcc-ranlib", NM="gcc-nm", AS="as", LD="ld.bfd")
for name in [*tools, "CFLAGS", "CXXFLAGS", "CPPFLAGS", "LDFLAGS", "ARFLAGS", "RANLIBFLAGS", "ASFLAGS", "NMFLAGS"]:
    for key in (name, "HOST_" + name, "TARGET_" + name, name + "_" + triple, name + "_" + triple.replace("-", "_")):
        assert env[key] == tools.get(name, ""), key
run([env["CC_" + triple], "-xc", "-c", "-", "-o", "native.o"], check=True,
    input=b"int answer(void) { return 42; }")
run([env["AR"], "rc", "native.a", "native.o"], check=True)
run([env["HOST_RANLIB"], "native.a"], check=True)
run([env["NM"], "native.a"], check=True, capture_output=True)
run([env["CXX"], "-fuse-ld=bfd", "-xc++", "-", "-xnone", "native.a", "-o", "native"], check=True,
    input=b'extern "C" int answer(); int main() { return answer() != 42; }')
run(["./native"], check=True)
PY
    [[ $HOST_CC == clang && $AR == llvm-ar && $CFLAGS == -flto && $RUSTC_WORKSPACE_WRAPPER == reject ]]
    [[ $NM == llvm-nm && $HOST_LD == ld.lld && $TARGET_AS == clang ]]
    # Restore only the compiler's own workspace wrapper for the driver build.
    cargo=(rustle_with_gnu_tools "$triple" env RUSTC_WORKSPACE_WRAPPER="$work/link-driver")
    RUSTC_BOOTSTRAP=rustc_macros "${cargo[@]}" bash -eu -c '
        [[ $RUSTC_WORKSPACE_WRAPPER == "$PWD/link-driver" && $RUSTC_BOOTSTRAP == rustc_macros ]]
        [[ $HOST_CC == gcc && $AR == gcc-ar && -z $CFLAGS && -z $LDFLAGS ]]
    '
)
python3 "$tools/test-stage-sysroot.py" "$triple"
lib="copy/lib/rustlib/$triple/lib"
mkdir -p "$lib"
rustle_copy_host_std "$seed/lib/rustlib/$triple/lib" "$lib"
if compgen -G "$lib/*.a" || compgen -G "$lib/librustc_driver*"; then
    echo "Seed leaked sanitizer archives or compiler metadata" >&2
    exit 1
fi
echo 'fn main() { assert!(std::panic::catch_unwind(||panic!()).is_err()); }' >check.rs
# Mirror Cargo prepending a dependency directory before the compiler's
# own driver, then check what reaches the workspace wrapper.
cat >check-loader <<'SH'
#!/usr/bin/env bash
set -eu
[[ ${LD_LIBRARY_PATH%%:*} == "$SEED/lib" ]]
[[ :$LD_LIBRARY_PATH: == *":$PWD/dependency:"* ]]
exec "$@"
SH
chmod +x check-loader
mkdir dependency
SEED="$seed" LD_LIBRARY_PATH="$work/dependency:$LD_LIBRARY_PATH" \
    "$RUSTC_WRAPPER" "$work/check-loader" "$RUSTC" --sysroot="$work/copy" check.rs -o check
./check 2>caught.log
"$RUSTC_WRAPPER" "$RUSTC" --sysroot="$work/copy" -Cprefer-dynamic check.rs -o dynamic
(
    # The seed has the same libstd soname. Only expose the copied library.
    export LD_LIBRARY_PATH="$work/$lib"
    ldd ./dynamic >dynamic.deps
    grep -Fq "=> $work/$lib/libstd-" dynamic.deps
    if rustle_unexpected_libraries dynamic.deps; then
        echo "Unexpected runtime dependency in copied std probe" >&2
        exit 1
    fi
    ./dynamic 2>dynamic.log
)

# A generic instance can be reachable through repeated calls, a static or
# global assembly. Graph traversal must retain every root exactly once.
cat >edges.rs <<'RS'
#[inline(never)]
fn widen<T: Into<u64>>(x: T) -> u64 { x.into() }
static TABLE: [fn(u8) -> u64; 3] = [widen::<u8>; 3];
core::arch::global_asm!(
    ".pushsection .data.rel.ro",
    ".quad {func}", ".quad {func}",
    ".popsection",
    func = sym widen::<u16>
);
fn main() {
    assert_eq!(TABLE[0](5) + TABLE[1](7) + widen(5u8) + widen(7u8), 24);
}
RS
"$RUSTC_WRAPPER" "$RUSTC" --edition=2024 -Zprint-mono-items=yes edges.rs -o edges >items
./edges
for ty in u8 u16; do
    test "$(grep -c "^MONO_ITEM fn widen::<$ty> " items)" = 1
done
cat >bad.rs <<'RS'
fn check<const N: usize>() { const { assert!(N > 0, "invalid generic instance") } }
fn main() { check::<0>(); }
RS
if "$RUSTC_WRAPPER" "$RUSTC" --edition=2024 bad.rs -o bad >bad.log 2>&1; then
    echo "Expected post-monomorphization const evaluation to fail" >&2
    exit 1
fi
grep -Fq 'error[E0080]' bad.log
grep -Fq 'invalid generic instance' bad.log

# Shift DefIds ahead of a cached inline asm body, then change its operands.
# Keep input paths, crate identity and consumed source positions stable.
cat >assembly.in <<'RS'
#![feature(rustc_attrs)]
#![allow(dead_code, internal_features)]
/* spare item */
extern "C" fn first(x: usize) -> usize { x + 1 }
extern "C" fn other(x: usize) -> usize { x + 2 }
static VALUE: usize = 41;
static EXTRA: usize = 53;
#[rustc_clean(cfg = "remap", loaded_from_disk = "rustle_asm_symbols")]
#[inline(never)]
fn invoke() -> usize {
    unsafe {
        let function: extern "C" fn(usize) -> usize;
        let address: *const usize;
        #[cfg(target_arch = "x86_64")]
        core::arch::asm!(
            "lea {f}, [rip + {callee}]",
            "lea {a}, [rip + {data}]",
            f = out(reg) function,
            a = out(reg) address,
            callee = sym first,
            data = sym VALUE,
        );
        #[cfg(target_arch = "aarch64")]
        core::arch::asm!(
            "adrp {f}, {callee}",
            "add {f}, {f}, :lo12:{callee}",
            "adrp {a}, {data}",
            "add {a}, {a}, :lo12:{data}",
            f = out(reg) function,
            a = out(reg) address,
            callee = sym first,
            data = sym VALUE,
        );
        function(*address)
    }
}
fn main() { println!("{}", invoke()); }
RS
for step in cold remap edit; do
    cp assembly.in assembly.rs
    expected=42
    if [[ $step != cold ]]; then
        sed -i 's@/\* spare item \*/@fn inserted() {}@' assembly.rs
    fi
    if [[ $step == edit ]]; then
        sed -i 's/sym first/sym other/; s/sym VALUE/sym EXTRA/' assembly.rs
        expected=55
    fi
    "$RUSTC_WRAPPER" "$RUSTC" --edition=2024 -Ccodegen-units=1 \
        -Cincremental=assembly-cache -Zincremental-verify-ich=yes -Zquery-dep-graph \
        --cfg "$step" assembly.rs -o assembly
    test "$(./assembly)" = "$expected"
done

# Each root pair reaches the same recursive inline graph. Keep one copy
# per destination CGU, including when two modules require the whole graph.
cat >graph.rs <<'RS'
mod shared {
    #[inline] pub fn even(n: u32) -> bool { n == 0 || odd(n - 1) }
    #[inline] pub fn odd(n: u32) -> bool { n != 0 && even(n - 1) }
}
macro_rules! roots {
    ($module:ident) => {
        mod $module {
            #[inline(never)] pub fn left(n: u32) -> bool { super::shared::even(n) }
            #[inline(never)] pub fn right(n: u32) -> bool { super::shared::odd(n) }
        }
    };
}
roots!(a);
roots!(b);
fn main() {
    let n = std::hint::black_box(42);
    assert!(a::left(n) && !a::right(n) && b::left(n) && !b::right(n));
}
RS
"$RUSTC_WRAPPER" "$RUSTC" --edition=2024 -Copt-level=2 -Zinline-mir=no \
    -Ccodegen-units=8 -Cincremental=graph-cache -Zprint-mono-items=yes graph.rs -o graph >items
./graph
for name in even odd; do
    test "$(grep "^MONO_ITEM fn shared::$name " items | grep -oF '[Internal]' | wc -l)" = 2
done

# Check the private driver ABI and Cargo's host proc-macro path together.
mkdir -p src macros/src
cat >Cargo.toml <<'TOML'
[package]
name = "seed-check"
version = "0.0.0"
edition = "2024"
[dependencies]
macros = {path="macros"}
TOML
cat >macros/Cargo.toml <<'TOML'
[package]
name = "macros"
version = "0.0.0"
edition = "2024"
[lib]
proc-macro = true
TOML
cat >macros/src/lib.rs <<'RS'
extern crate proc_macro;
#[proc_macro]
pub fn answer(_: proc_macro::TokenStream) -> proc_macro::TokenStream {
    "42usize".parse().unwrap()
}
RS
cat >src/main.rs <<'RS'
#![feature(rustc_private)]
extern crate rustc_driver;
fn main() -> std::process::ExitCode {
    assert_eq!(macros::answer!(), 42);
    rustc_driver::main()
}
RS
cargo build --offline -j1
cargo doc --offline --no-deps -j1
test -s "$CARGO_TARGET_DIR/doc/seed_check/index.html"
probe="$CARGO_TARGET_DIR/debug/seed-check"
ldd "$probe" >deps
grep -q 'librustc_driver' deps
if rustle_unexpected_libraries deps; then
    echo "Unexpected runtime dependency in driver probe" >&2
    exit 1
fi
"$probe" --sysroot="$seed" -vV | grep '^Cranelift version:'
cat >doc.rs <<'RS'
//! ```
//! assert_eq!(40 + 2, 42);
//! assert!(std::panic::catch_unwind(|| panic!()).is_err());
//! ```
RS
cat >builder <<'SH'
#!/usr/bin/env bash
set -eu
touch "$PROBE.called"
exec "$RUSTC_WRAPPER" "$PROBE" --sysroot="$SEED" "$@"
SH
chmod +x builder
PROBE="$probe" SEED="$seed" rustdoc -Zunstable-options --edition=2024 \
    --test doc.rs --test-builder "$work/builder"
test -f "$probe.called"
