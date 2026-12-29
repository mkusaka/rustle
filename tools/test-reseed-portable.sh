#!/usr/bin/env bash
# Exercise the dispatcher and publication rules without fetching Rust sources.
set -euo pipefail
tools=$(realpath -e "$(dirname "$0")")
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
cp "$tools"/{reseed-portable,host-seed}.sh "$work/"
cd "$work"
mkdir 'seed host'
export EXPECTED_SEED="$PWD/seed host"
export RUSTLE_HOST_SEED=bad RUSTLE_REBUILD_CARGO=0 RUSTLE_REBUILD_HOST_STD=0
export RUSTLE_BOOTSTRAP_SYSROOT=bad RUSTLE_BOOTSTRAP_CLIF=bad
export RUSTC=bad CARGO_BUILD_TARGET=bad HOST_CC=clang RUSTC_WRAPPER=bad
cat >bootstrap-host.sh <<'HOST'
#!/usr/bin/env bash
set -euo pipefail
[[ $RUSTLE_HOST_SEED == "$EXPECTED_SEED" && $RUSTLE_REBUILD_CARGO == 1 && $RUSTLE_REBUILD_HOST_STD == 1 ]]
[[ ! -v RUSTC && ! -v CARGO_BUILD_TARGET && ! -v RUSTC_WRAPPER ]]
if [[ $MODE == success ]]; then
    printf 'int rustle_symbol(void){return 42;}' | gcc -x c -c - -o 'test object.o'
    ar cr 'test archive.a' 'test object.o'
    ranlib 'test archive.a'
    LD_DEBUG=libs nm --defined-only 'test archive.a' >symbols 2>plugins
    grep -q ' T rustle_symbol' symbols
    grep -q 'calling init: .*liblto_plugin.so' plugins
    if grep -Eq 'calling init: .*(LLVMgold|libLLVM|libdep[.]so)' plugins; then exit 1; fi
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
echo portable >>calls
mkdir "$2"
case $MODE in
    product-fail) exit 12 ;;
    fallback) rustup show || true ;;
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
run host-fail 11 'seed host' 'output pair'
[[ $(cat calls) == host && ! -e 'output pair' ]]
run product-fail 12 'seed host' 'output pair'
[[ $(cat calls) == $'host\nportable' && ! -e 'output pair' ]]
run fallback 1 'seed host' 'output pair'
grep -Fq 'attempted to use the default toolchain' log
[[ ! -e 'output pair' ]]
run race 1 'seed host' 'output pair'
rmdir 'output pair'
run success 0 'seed host' 'output pair'
[[ $(cat calls) == $'host\nportable' && -x 'output pair/host/bin/cargo' && -d 'output pair/portable' ]]
run existing 2 'seed host' 'output pair'
[[ ! -s calls ]]
echo 'Portable reseed control flow passed.'
