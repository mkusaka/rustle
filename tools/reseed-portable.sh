#!/usr/bin/env bash
# Rebuild a complete host and target product without selecting a nightly.
set -euo pipefail
if (( $# != 2 )) || [[ ( ! -d $1 && ! -f $1 ) || -z $2 || -e $2 || -L $2 ]]; then
    echo 'Usage: tools/reseed-portable.sh SEED_DIRECTORY NEW_DIRECTORY' >&2
    echo '   or: RUSTLE_SEED_SHA256=... tools/reseed-portable.sh SEED.tar.xz NEW_DIRECTORY' >&2
    exit 2
fi
tools=$(realpath -e "$(dirname "$0")")
source "$tools/host-seed.sh"
seed=$(realpath -e -- "$1")
seed_archive=0
if [[ -f $seed ]]; then
    seed_archive=1
    if [[ ! ${RUSTLE_SEED_SHA256:-} =~ ^[[:xdigit:]]{64}$ ]]; then
        echo 'An archived seed requires a trusted RUSTLE_SEED_SHA256 digest' >&2
        exit 2
    fi
elif [[ -v RUSTLE_SEED_SHA256 ]]; then
    echo 'RUSTLE_SEED_SHA256 requires an archived seed' >&2
    exit 2
fi
out=$(realpath -m -- "$2")
if [[ $out == "$seed"/* || -e $out || -L $out ]]; then
    echo 'Choose a fresh destination outside the seed' >&2
    exit 2
fi
mkdir -p "$(dirname "$out")"
work=$(mktemp -d "$(dirname "$out")/.reseed.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
mkdir "$work/pair"
python3 "$tools/audit-native.py" --guard-path "$work/guard"
unset CARGO RUSTC RUSTDOC RUSTC_WRAPPER RUSTC_WORKSPACE_WRAPPER RUSTUP_TOOLCHAIN \
      CARGO_BUILD_TARGET CARGO_BUILD_RUSTC CARGO_BUILD_RUSTDOC CARGO_BUILD_RUSTC_WRAPPER \
      CARGO_BUILD_RUSTC_WORKSPACE_WRAPPER RUSTLE_BOOTSTRAP_SYSROOT RUSTLE_BOOTSTRAP_CLIF \
      LD_LIBRARY_PATH RUSTLE_STAGE0_CLIF RUSTLE_STAGE0_CODEGEN
# GNU BFD tools can dlopen every installed plugin (including LLVMgold)
# even for an ordinary ELF file. Select GCC's plugin explicitly. Use
# absolute binutils paths because gcc-nm may look up nm on PATH again.
# This probe precedes both PATH interposition and loader tracing.
if [[ -e $work/guard/gcc ]]; then
    echo 'Expected GNU gcc for the portable rebuild' >&2
    exit 1
fi
plugin=$(gcc -print-file-name=liblto_plugin.so)
[[ $plugin == /* && -f $plugin ]] || { echo 'Missing GCC linker plugin' >&2; exit 1; }
for name in nm ar ranlib; do
    if [[ -e $work/guard/$name ]]; then
        echo "Expected GNU binutils for the portable rebuild" >&2
        exit 1
    fi
    tool=$(realpath -e "$(type -P "$name")")
    printf '#!/usr/bin/env bash\nexec %q --plugin=%q "$@"\n' "$tool" "$plugin" >"$work/guard/$name"
    chmod +x "$work/guard/$name"
done
export PATH="$work/guard:$PATH"
audit=${RUSTLE_AUDIT_RESEED:-1}
case $audit in
    0) ;;
    1)
        mkdir "$work/trace"
        export LD_DEBUG=libs LD_DEBUG_OUTPUT="$work/trace/loader"
        ;;
    *) echo 'Expected RUSTLE_AUDIT_RESEED=0 or 1' >&2; exit 2 ;;
esac
if (( seed_archive )); then
    # Hash and extract the same private snapshot. Neither archive members
    # nor seed executables are consulted until its digest matches.
    cp -- "$seed" "$work/seed.tar.xz"
    if ! (cd "$work" && printf '%s  seed.tar.xz\n' "$RUSTLE_SEED_SHA256" | sha256sum -c --status); then
        echo 'Host seed archive checksum mismatch' >&2
        exit 1
    fi
    unset RUSTLE_SEED_SHA256
    seed="$work/seed"
    mkdir "$seed"
    python3 - "$work/seed.tar.xz" "$seed" <<'PYTHON'
import lzma
import sys
import tarfile

try:
    with tarfile.open(sys.argv[1], "r:xz") as archive:
        archive.extractall(sys.argv[2], filter="data")
except (OSError, ValueError, EOFError, lzma.LZMAError, tarfile.TarError):
    raise SystemExit("Cannot unpack host seed archive") from None
PYTHON
    rm -- "$work/seed.tar.xz"
    python3 "$tools/audit-native.py" --host "$seed"
fi
host="$work/pair/host"
RUSTLE_HOST_SEED="$seed" RUSTLE_REBUILD_HOST_STD=1 RUSTLE_REBUILD_CARGO=1 \
    "$tools/bootstrap-host.sh" "$host"
PATH="$host/bin:$PATH" rustle_with_gnu_tools x86_64-unknown-linux-gnu \
    "$tools/build-portable.sh" "$host" "$work/pair/portable"
if [[ -e $work/guard/llvm-called ]]; then
    echo 'A build step attempted to use an LLVM tool' >&2
    exit 1
fi
if [[ -e $work/guard/called ]]; then
    echo 'A build step attempted to use the default toolchain' >&2
    exit 1
fi
if [[ $audit == 1 ]]; then
    unset LD_DEBUG LD_DEBUG_OUTPUT
    python3 - "$tools/verify-cranelift.py" "$work/trace" <<'PYTHON'
from pathlib import Path
import runpy
import sys

try:
    runpy.run_path(sys.argv[1])["audit_loader"](Path(sys.argv[2]), True, rebuilding=True)
except RuntimeError as error:
    raise SystemExit(str(error)) from None
except OSError:
    raise SystemExit("Could not inspect the host rebuild loader traces") from None
print("Staged host and portable product passed the loader audit.")
PYTHON
fi
# Keep an incomplete pair private, and never replace a concurrent build.
mv -nT "$work/pair" "$out"
if [[ -e $work/pair ]]; then
    echo 'Destination appeared while building' >&2
    exit 1
fi
echo 'Rebuild complete. Use tools/activate-portable.sh with the host and portable subdirectories.'
