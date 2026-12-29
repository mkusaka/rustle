#!/usr/bin/env bash
# Rebuild a complete host and target product without selecting a nightly.
set -euo pipefail
if (( $# != 2 )) || [[ ! -d $1 || -z $2 || -e $2 || -L $2 ]]; then
    echo 'Usage: tools/reseed-portable.sh SEED NEW_DIRECTORY' >&2
    exit 2
fi
tools=$(realpath -e "$(dirname "$0")")
source "$tools/host-seed.sh"
seed=$(realpath -e -- "$1")
out=$(realpath -m -- "$2")
if [[ $out == "$seed"/* || -e $out || -L $out ]]; then
    echo 'Choose a fresh destination outside the seed' >&2
    exit 2
fi
mkdir -p "$(dirname "$out")"
work=$(mktemp -d "$(dirname "$out")/.reseed.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
mkdir "$work/pair" "$work/guard"
# Fail even when a caller ignores a failed lookup of a default toolchain.
for name in rustup cargo rustc rustdoc; do
    cat >"$work/guard/$name" <<'GUARD'
#!/usr/bin/env bash
echo "Unexpected default toolchain command: ${0##*/}" >&2
touch "${0%/*}/called"
exit 99
GUARD
    chmod +x "$work/guard/$name"
done
unset CARGO RUSTC RUSTDOC RUSTC_WRAPPER RUSTC_WORKSPACE_WRAPPER RUSTUP_TOOLCHAIN \
      CARGO_BUILD_TARGET CARGO_BUILD_RUSTC CARGO_BUILD_RUSTDOC CARGO_BUILD_RUSTC_WRAPPER \
      CARGO_BUILD_RUSTC_WORKSPACE_WRAPPER RUSTLE_BOOTSTRAP_SYSROOT RUSTLE_BOOTSTRAP_CLIF \
      LD_LIBRARY_PATH RUSTLE_STAGE0_CLIF RUSTLE_STAGE0_CODEGEN
# GNU BFD tools can dlopen every installed plugin (including LLVMgold)
# even for an ordinary ELF file. Select GCC's plugin explicitly. Use
# absolute binutils paths because gcc-nm may look up nm on PATH again.
plugin=$(gcc -print-file-name=liblto_plugin.so)
[[ $plugin == /* && -f $plugin ]] || { echo 'Missing GCC linker plugin' >&2; exit 1; }
for name in nm ar ranlib; do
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
host="$work/pair/host"
RUSTLE_HOST_SEED="$seed" RUSTLE_REBUILD_HOST_STD=1 RUSTLE_REBUILD_CARGO=1 \
    "$tools/bootstrap-host.sh" "$host"
PATH="$host/bin:$PATH" rustle_with_gnu_tools x86_64-unknown-linux-gnu \
    "$tools/build-portable.sh" "$host" "$work/pair/portable"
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
