#!/usr/bin/env bash
# Exercise the dispatcher and publication rules without fetching Rust sources.
set -euo pipefail
trap 'echo "Portable reseed regression failed at line $LINENO" >&2' ERR
tools=$(realpath -e "$(dirname "$0")")
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
cp "$tools"/{reseed-portable,host-seed,test-ohm-seed}.sh "$tools/ohm-diagnostics.py" "$work/"
mkdir "$work/tools"
cp "$tools"/{verify-cranelift,bench-crate,audit-native,bootstrap-rattle}.py "$work/tools/"
ln -s tools/verify-cranelift.py "$work/verify-cranelift.py"
ln -s tools/audit-native.py "$work/audit-native.py"
mkdir "$work/fallback-tools"
printf '#!/bin/sh\n: > unexpected-compiler\n' >"$work/fallback-tools/clang-91"
chmod +x "$work/fallback-tools/clang-91"
export PATH="$work/fallback-tools:$PATH"
unset RUSTLE_AUDIT_RESEED RUSTLE_SEED_SHA256
cd "$work"
source ./host-seed.sh
rustle_unexpected_libraries <<<"LLVMgold-18.so"
if rustle_unexpected_libraries <<<"liblto_plugin.so"; then exit 1; fi
mkdir 'seed host'
export EXPECTED_SEED="$PWD/seed host"
export RUSTLE_STAGE0_CODEGEN=nightly RUSTLE_HOST_SEED=bad RUSTLE_REBUILD_CARGO=0 RUSTLE_REBUILD_HOST_STD=0
export RUSTLE_BOOTSTRAP_SYSROOT=bad RUSTLE_BOOTSTRAP_CLIF=bad
export RUSTC=bad CARGO_BUILD_TARGET=bad HOST_CC=clang RUSTC_WRAPPER=bad
cat >bootstrap-host.sh <<'HOST'
#!/usr/bin/env bash
set -euo pipefail
if [[ $EXPECTED_SEED == archived ]]; then
    [[ $RUSTLE_HOST_SEED == "$PWD"/.reseed.*/seed && -x $RUSTLE_HOST_SEED/bin/rustc ]]
    [[ ! -v RUSTLE_SEED_SHA256 ]]
else
    [[ $RUSTLE_HOST_SEED == "$EXPECTED_SEED" ]]
fi
[[ $RUSTLE_REBUILD_CARGO == 1 && $RUSTLE_REBUILD_HOST_STD == 1 ]]
[[ ! -v RUSTLE_STAGE0_CODEGEN && ! -v RUSTC && ! -v CARGO_BUILD_TARGET && ! -v RUSTC_WRAPPER ]]
if [[ $MODE == success || $MODE == llvm || $MODE == race || $MODE == host-only || $MODE == split ]]; then
    # Miniature ELF fixtures exercise the real glibc loader and audit.
    mkdir -p fixtures
    for lib in librustc_driver librustc_codegen_cranelift libLLVM; do
        echo 'int probe(void){return 0;}' | gcc -fPIC -shared -xc - -o "fixtures/$lib.so"
    done
    libs=(fixtures/librustc_driver.so fixtures/librustc_codegen_cranelift.so)
    if [[ $MODE == llvm ]]; then libs+=(fixtures/libLLVM.so); fi
    echo 'int main(void){return 0;}' | gcc -xc - -x none -Wl,--no-as-needed "${libs[@]}" -o fixtures/rustc
    for tool in rustdoc cargo; do cp fixtures/rustc "fixtures/$tool"; done
    for tool in rustdoc cargo rustc; do "fixtures/$tool"; done
fi
if [[ $MODE == success ]]; then
    printf 'int rustle_symbol(void){return 42;}' | gcc -x c -c - -o 'test object.o'
    unset LD_DEBUG_OUTPUT
    LD_DEBUG=libs ar crs 'test archive.a' 'test object.o' 2>ar.log
    LD_DEBUG=libs ranlib 'test archive.a' 2>ranlib.log
    LD_DEBUG=libs nm --defined-only 'test archive.a' >symbols 2>nm.log
    grep -q ' T rustle_symbol' symbols
    for log in ar.log ranlib.log nm.log; do
        grep -q 'calling init: .*liblto_plugin.so' "$log"
        if grep -Eq 'calling init: .*(LLVMgold|libLLVM|libdep[.]so)' "$log"; then exit 1; fi
    done
fi
echo host >>calls
if [[ $MODE == host-fail ]]; then exit 11; fi
mkdir -p "$1/bin"
printf '#!/bin/sh\necho rebuilt\n' >"$1/bin/cargo"
chmod +x "$1/bin/cargo"
HOST
cat >build-portable.sh <<'PRODUCT'
#!/usr/bin/env bash
set -euo pipefail
[[ ! -v RUSTLE_BOOTSTRAP_SYSROOT && ! -v RUSTLE_BOOTSTRAP_CLIF ]]
[[ $HOST_CC == gcc && $(command -v cargo) == "$1/bin/cargo" && $(cargo) == rebuilt ]]
case $MODE in
    success|llvm|race)
        fixtures/cargo
        fixtures/rustc
        ;;
    split)
        # Cargo loads both libraries while this rustc loads neither.
        fixtures/cargo
        "$EXPECTED_SEED/bin/rustc"
        ;;
esac
echo portable >>calls
mkdir "$2"
case $MODE in
    product-fail) exit 12 ;;
    fallback) rustup show || true ;;
    hidden-llvm) env -u LD_DEBUG -u LD_DEBUG_OUTPUT clang-91 --version || true ;;
    race) mkdir 'output pair' ;;
esac
PRODUCT
chmod +x bootstrap-host.sh build-portable.sh
run() {
    local mode=$1 expected=$2 status=0
    shift 2
    : >calls
    MODE=$mode ./reseed-portable.sh "$@" >log 2>&1 || status=$?
    if (( status != expected )); then
        echo "Unexpected status $status in $mode" >&2
        exit 1
    fi
    if compgen -G '.reseed.*' >/dev/null; then exit 1; fi
}
run missing 2
run nested 2 'seed host' 'seed host/out'
[[ ! -s calls && ! -e 'seed host/out' ]]
# A directory seed must meet the same native input checks as an archive.
run incomplete-seed 1 'seed host' 'output pair'
grep -q 'missing-executable' log
[[ ! -s calls && ! -e 'output pair' ]]
mkdir fixtures
gcc -x c -c -o fixtures/seed.o - <<<'int main(void){return 0;}'
gcc fixtures/seed.o -o fixtures/rustc
for tool in rustdoc cargo; do cp fixtures/rustc "fixtures/$tool"; done
for lib in librustc_driver librustc_codegen_cranelift; do
    gcc -shared fixtures/seed.o -o "fixtures/$lib.so"
done
gcc-ar crs 'test archive.a' fixtures/seed.o
seed='seed host'
lib="$seed/lib/rustlib/x86_64-unknown-linux-gnu"
mkdir -p "$seed/bin" "$lib/codegen-backends" "$lib/lib"
cp fixtures/{rustc,cargo,rustdoc} "$seed/bin/"
cp fixtures/librustc_driver.so "$seed/lib/"
cp fixtures/librustc_codegen_cranelift.so "$lib/codegen-backends/"
cp 'test archive.a' "$lib/lib/libstd-test.rlib"
printf 'BC\300\336' >"$seed/lib/unexpected.o"
RUSTLE_AUDIT_RESEED=0 run bitcode 1 "$seed" 'output pair'
grep -Fq 'raw-bitcode=1' log
[[ ! -s calls && ! -e 'output pair' ]]
rm "$seed/lib/unexpected.o"
run host-fail 11 'seed host' 'output pair'
[[ $(cat calls) == host && ! -e 'output pair' ]]
run product-fail 12 'seed host' 'output pair'
[[ $(cat calls) == $'host\nportable' && ! -e 'output pair' ]]
run fallback 1 'seed host' 'output pair'
grep -Fq 'attempted to use the default toolchain' log
[[ ! -e 'output pair' ]]
run hidden-llvm 1 'seed host' 'output pair'
grep -Fq 'attempted to use an LLVM tool' log
[[ ! -e 'output pair' && ! -e unexpected-compiler ]]
run incomplete 1 'seed host' 'output pair'
grep -Fq 'missing host loader observation' log
test ! -e 'output pair'
for mode in host-only split; do
    run "$mode" 1 'seed host' 'output pair'
    grep -Fq 'missing product loader observation' log
    test ! -e 'output pair'
done
run llvm 1 'seed host' 'output pair'
grep -Fq 'compiler subprocess used LLVM, Clang or LLD (libLLVM)' log
test ! -e 'output pair'
RUSTLE_AUDIT_RESEED=0 run unchecked 0 'seed host' unchecked
test -x unchecked/host/bin/cargo
run race 1 'seed host' 'output pair'
rmdir 'output pair'
run success 0 'seed host' 'output pair'
[[ $(cat calls) == $'host\nportable' && -x 'output pair/host/bin/cargo' && -d 'output pair/portable' ]]
grep -Fq 'passed the loader audit' log
run existing 2 'seed host' 'output pair'
[[ ! -s calls ]]
# A transferred seed must pass both the caller's pinned digest and the
# native artifact checks before bootstrap-host.sh gets control.
tar -cJf 'seed host.tar.xz' -C "$seed" .
digest=$(sha256sum 'seed host.tar.xz')
digest=${digest%% *}
run missing-digest 2 'seed host.tar.xz' rebuilt
grep -Fq 'requires a trusted RUSTLE_SEED_SHA256' log
RUSTLE_SEED_SHA256="$digest" run directory-digest 2 "$seed" rebuilt
grep -Fq 'requires an archived seed' log
export EXPECTED_SEED=archived
RUSTLE_SEED_SHA256=$(printf '%064d' 0) run checksum 1 'seed host.tar.xz' rebuilt
grep -Fq 'Host seed archive checksum mismatch' log
[[ ! -s calls && ! -e rebuilt ]]
printf 'invalid xz' >invalid.tar.xz
bad=$(sha256sum invalid.tar.xz)
RUSTLE_SEED_SHA256=${bad%% *} run invalid-archive 1 invalid.tar.xz rebuilt
grep -Fq 'Cannot unpack host seed archive' log
[[ ! -s calls && ! -e rebuilt ]]
cp fixtures/libLLVM.so "$seed/lib/"
tar -cJf invalid.tar.xz -C "$seed" .
bad=$(sha256sum invalid.tar.xz)
RUSTLE_SEED_SHA256=${bad%% *} run llvm-seed 1 invalid.tar.xz rebuilt
grep -Fq 'llvm-library=1' log
[[ ! -s calls && ! -e rebuilt ]]
RUSTLE_SEED_SHA256="$digest" run success 0 'seed host.tar.xz' rebuilt
[[ $(cat calls) == $'host\nportable' && -x rebuilt/host/bin/cargo && -d rebuilt/portable ]]
grep -Fq 'passed the loader audit' log
# The isolated Ohm builder must see only the extracted seed. Deliberately
# stop after entering the stub so this fixture needs no compiler checkout.
mkdir ohm
cat >check-ohm-build.sh <<'STUB'
#!/usr/bin/env bash
set -euo pipefail
[[ $1 == --driver && -x $RUSTLE_HOST_SEED/bin/rustc && ! -v RUSTLE_SEED_SHA256 ]]
[[ $RUSTLE_HOST_SEED == "$PWD/seed" && ! -v RUSTLE_STAGE0_CODEGEN ]]
for tool in nm ar ranlib; do
    [[ $(command -v "$tool") == "$PWD/guard/$tool" ]]
    "$tool" --version >/dev/null
done
touch "$2/entered"
echo 'private build diagnostic'
exit 9
STUB
chmod +x check-ohm-build.sh
if RUSTLE_SEED_SHA256=$(printf '%064d' 0) ./test-ohm-seed.sh ohm 'seed host.tar.xz' driver >log 2>&1; then exit 1; fi
grep -Fq 'Host seed archive checksum mismatch' log
[[ ! -e ohm/entered ]]
if RUSTLE_SEED_SHA256="${bad%% *}" ./test-ohm-seed.sh ohm invalid.tar.xz driver >log 2>&1; then exit 1; fi
grep -Fq 'llvm-library=1' log
[[ ! -e ohm/entered ]]
if RUSTLE_SEED_SHA256="$digest" ./test-ohm-seed.sh ohm 'seed host.tar.xz' driver >log 2>&1; then exit 1; fi
[[ -e ohm/entered && ! -e driver ]]
grep -Fq 'Isolated Ohm driver build or verification failed' log
if grep -Fq 'private build diagnostic' log; then exit 1; fi
# Run the separate Rattle bootstrap dispatcher against miniature stages.
# A late dlopen is invisible to ldd. A swallowed fallback with tracing
# disabled must still leave the guard marker in the private build tree.
cat >tools/build-verified.sh <<'BUILD'
#!/usr/bin/env bash
set -euo pipefail
[[ -z ${CARGO:-}${RUSTC:-}${RUSTUP_TOOLCHAIN:-}${HOST_CC:-}${CARGO_HOME:-} ]]
[[ $HOME == "$TMPDIR/home" && $JOBS == 2 ]]
antt "$1"
"$RUSTLE_RATTLE" >"$2"
BUILD
cat >tools/build-mir-adapter.sh <<'BUILD'
#!/usr/bin/env bash
set -euo pipefail
[[ -f $TMPDIR/verified ]]
echo "private adapter diagnostic" >&2
if [[ -e $1/fallback ]]; then
    unset LD_DEBUG LD_DEBUG_OUTPUT
    cargo --version || true
fi
"$RUSTLE_RATTLE" >"$2"
BUILD
chmod +x tools/build-{verified,mir-adapter}.sh
mkdir 'rattle source'
gcc -x c - -o fixtures/antt -ldl <<'C'
#include <dlfcn.h>
#include <unistd.h>
int main(void) {
    if (access("rattle source/late-load", F_OK)) return 0;
    return !dlopen("fixtures/libLLVM.so", RTLD_NOW);
}
C
for kind in clean fallback late-load; do
    stage="$PWD/stage $kind"
    mkdir -p "$stage"/{bin,antt-x86_64-linux,rattle-x86_64-linux}
    ln -s "$(type -P bash)" "$stage/bin/bash"
    cp fixtures/antt "$stage/antt-x86_64-linux/antt"
    cp /bin/true "$stage/rattle-x86_64-linux/rattle"
    touch "rattle source/$kind"
    status=0
    JOBS=2 RUSTUP_TOOLCHAIN=bad CARGO=bad CARGO_HOME=bad python3 -I tools/bootstrap-rattle.py \
        "$stage" 'rattle source' >log 2>&1 || status=$?
    rm "rattle source/$kind"
    case $kind in
        clean) [[ $status == 0 && -f "$stage/rustle-mir-adapter" ]] ;;
        fallback) [[ $status == 1 ]]; grep -q 'Unexpected compiler fallback' log ;;
        late-load) [[ $status == 1 ]]; grep -q 'Unexpected LLVM library' log ;;
    esac
    if grep -Fq 'private adapter diagnostic' log || grep -Fq "$PWD" log; then exit 1; fi
done
echo 'Portable reseed control flow passed.'
