#!/usr/bin/env bash
# Tested with the Rattle Foundation Preview 4 compiler and the source tree
# from anthropics/rattle at 3237c1496bb7566637d2bacf51c67d8c984d4e56.
# Run tools/build-verified.sh first to generate that checkout's tables.
set -euo pipefail
if (( $# != 2 )); then
    echo "usage: RUSTLE_RATTLE=rattle $0 RATTLE_SOURCE OUTPUT" >&2
    exit 2
fi
compiler=$(type -P "${RUSTLE_RATTLE:-rattle}") || { echo "missing Rattle compiler" >&2; exit 1; }
compiler=$(realpath "$compiler")
adapter=$(realpath "$(dirname "$0")/mir-adapter.rt")
output=$(realpath -m "$2")
cd "$1"
# shellcheck source=/dev/null
source bootstrap/steps.sh
tmp=$(mktemp -d build/rustle.XXXXXXXX)
trap 'rm -rf -- "$tmp"' EXIT
# Only the unproved adapter uses smaller relink reserves. Rattle emits a
# replacement image when edits exhaust the space available for patches.
case ${RUSTLE_FULL_RESERVE:-0} in
    0)
        cp -RL compiler/limits/src "$tmp/limits"
        resize_reserve() {
            local decl="pub const $1: $2 =" lib="$tmp/limits/lib.rt"
            if [[ $(grep -Fxc "$decl $3;" "$lib") != 1 ]]; then
                echo "unexpected Rattle $1, check compiler version or set RUSTLE_FULL_RESERVE=1" >&2
                exit 1
            fi
            sed -i "s/^$decl $3;\$/$decl $4;/" "$lib"
        }
        resize_reserve SPARE_CODE_BYTES usize '4 << 20' '64 << 10'
        resize_reserve SPARE_DATA_BYTES usize '1 << 20' '16 << 10'
        resize_reserve SPARE_POINTERS usize 8192 128
        resize_reserve SPARE_SYMBOLS u64 8192 128
        ;;
    1) ;;
    *) echo "RUSTLE_FULL_RESERVE must be 0 or 1" >&2; exit 2 ;;
esac
# Record exact frame boundaries in the disposable Quick source tree.
# Return points move with cold blocks and jump relaxation, just like
# references. This changes neither the generated code nor its relocations.
flat="$tmp/flat"
cp -RL compiler/backend/codegen/quick/src "$flat"
sed -i '
    /^    whole: Vec<u8>,$/a\
    rustle_returns: Table<Point>,\
    pub rustle_offsets: Table<u32>,\
    pub rustle_body: u32,
    /^            whole: Vec::new(),$/a\
            rustle_returns: Table::new(),\
            rustle_offsets: Table::new(),\
            rustle_body: 0,
    /^        self.rare.clear();$/a\
        self.rustle_returns.clear();\
        self.rustle_offsets.clear();
    /^        let relocations = finish::relocations/i\
        for index in 0..self.rustle_returns.len() {\
            let pc = outline::moved(&laid.starts, &self.jumps, self.rustle_returns.item(index));\
            self.rustle_offsets.push(finish::offset(&self.routes.jumps, pc));\
        }
' "$flat/encode.rt"
cat >> "$flat/encode.rt" <<'RT'

impl Encoder {
    pub fn rustle_enter(&mut self) {
        self.rustle_body = self.bytes.len() as u32;
    }

    pub fn rustle_leave(&mut self) {
        let pc = self.here();
        self.rustle_returns.push(pc);
    }
}
RT
sed -i -e 's/^    starts: Table<Point>,/    pub starts: Table<Point>,/' \
       -e 's/^fn moved(/pub fn moved(/' "$flat/encode/outline.rt"
sed -i 's/^fn offset(/pub fn offset(/' "$flat/encode/finish.rt"
sed -i '/^        frame::prologue(self);$/a\        self.out.rustle_enter();' "$flat/emit.rt"
sed -i '/^    move_rsp(e.out, ADD, e.frame.size);$/i\    e.out.rustle_leave();' "$flat/emit/frame.rt"
cat >> "$flat/lib.rt" <<'RT'

impl Backend {
    pub fn rustle_body(&self) -> u32 { self.encoder.rustle_body }
    pub fn rustle_returns(&self) -> u32 { self.encoder.rustle_offsets.len() }
    pub fn rustle_pc(&self, i: u32) -> u32 { self.encoder.rustle_offsets.item(i) }
}
RT
for marker in 'self.rustle_offsets.push(' 'self.rustle_returns.clear();' \
              'self.out.rustle_enter();' 'e.out.rustle_leave();'; do
    if [[ $(grep -Fh "$marker" "$flat/encode.rt" "$flat/emit.rt" "$flat/emit/frame.rt" | wc -l) != 1 ]]; then
        echo "unexpected Quick frame layout, check the pinned Rattle source" >&2
        exit 1
    fi
done

inputs=()
patched_quick=0
for crate in $({ crates compiler/cli/verified; crates compiler/backend/build/objects; } | awk '!seen[$0]++'); do
    [[ $crate != compiler/cli/verified ]] || continue
    file=$(root "$crate")
    [[ -f $file ]] || { echo "missing $crate, run build-verified.sh first" >&2; exit 1; }
    if [[ $crate == compiler/limits && -d $tmp/limits ]]; then
        [[ $file == compiler/limits/src/lib.rt ]] || { echo "unexpected limits root" >&2; exit 1; }
        file="$tmp/limits/lib.rt"
    fi
    # This target's Bazel label ends in :flat. Match the resolved root
    # instead of assuming its directory is the full crate label.
    if [[ $file == compiler/backend/codegen/quick/src/lib.rt ]]; then
        file="$flat/lib.rt"
        patched_quick=1
    fi
    spec="$(name "$crate")=$file"
    for dep in $(dependencies "$crate"); do
        spec+=",$(name "$dep")"
    done
    inputs+=("$spec")
done
if [[ $patched_quick != 1 ]]; then
    echo "missing Quick crate in Rattle build graph" >&2
    exit 1
fi
cp "$adapter" "$tmp/main.rt"
cp "$(dirname "$adapter")/hosted.rt" "$tmp/hosted.rt"
inputs+=("rustle_adapter=$tmp/main.rt,core,std,base,cli,codegen,limits,mir,backend,pool,objects,mir_library,link,o3_worker,flat,layout,x64_backend")
"$compiler" build --unproved --threads "${JOBS:-2}" \
    --library-crates core,os,access,heap,global,alloc,std \
    --crate-name rustle_adapter --output "$output" "${inputs[@]}"
