#!/usr/bin/env python3
"""Backport 1.101 Result, formatting, SyncView, CStr and NonZero APIs to staged Ohm core."""

import argparse
from pathlib import Path
import re


def stabilize(source, feature, issue, count):
    old = f'#[unstable(feature = "{feature}", issue = "{issue}")]'
    if source.count(old) != count:
        raise SystemExit(f"Unexpected Ohm gates for {feature}")
    source = source.replace(old, f'#[stable(feature = "{feature}", since = "1.101.0")]')
    return re.sub(rf"^ */// (?:# )?#!\[feature\({feature}\)\]\n(?: *///\n)?", "", source, flags=re.M)


def sync_and_ffi(library):
    updates = {}
    for path, count in (("core/src/sync/mod.rs", 1), ("core/src/sync/sync_view.rs", 28),
                        ("std/src/sync/mod.rs", 1)):
        file = library / path
        source = stabilize(file.read_text(), "exclusive_wrapper", 98407, count)
        if path.endswith("sync_view.rs"):
            # Only these six inherent methods are const-stable. Trait impls
            # retain the independent gates for const conversion, cloning, etc.
            gate = '#[rustc_const_unstable(feature = "exclusive_wrapper", issue = "98407")]'
            stable = '#[rustc_const_stable(feature = "exclusive_wrapper", since = "1.101.0")]'
            inner = "    #[must_use]\n    #[inline]\n    pub const fn into_inner(self) -> T {"
            if source.count(gate) != 6 or source.count(inner) != 1:
                raise SystemExit("Unexpected Ohm SyncView const gates")
            source = source.replace(gate, stable).replace(
                inner, "    #[rustc_allow_const_fn_unstable(const_precise_live_drops)]\n" + inner)
        updates[file] = source
    for path, count in (("core/src/ffi/c_str.rs", 4), ("std/src/ffi/c_str.rs", 1)):
        file = library / path
        updates[file] = stabilize(file.read_text(), "cstr_display", 139984, count)
    std = library / "std/src/lib.rs"
    source = std.read_text()
    for feature in ("exclusive_wrapper", "cstr_display"):
        gate = f"#![feature({feature})]\n"
        if source.count(gate) != 1:
            raise SystemExit(f"Unexpected Ohm std feature {feature}")
        source = source.replace(gate, "")
    updates[std] = source
    return updates


def stage(library):
    core = library / "core/src"
    result = core / "result.rs"
    builders = core / "fmt/builders.rs"
    buffer = core / "fmt/num_buffer.rs"
    nonzero = core / "num/nonzero.rs"
    # into_ok and into_err retain their separate const_convert gate.
    methods = stabilize(result.read_text(), "unwrap_infallible", 61695, 2)
    helpers = stabilize(builders.read_text(), "debug_closure_helpers", 117729, 6)
    # Stabilization also replaced the public type parameter with impl FnOnce.
    helpers, count = re.subn(
        r"pub fn ((?:field|entry|key|value)_with)<F>\(&mut self, (name: &str, )?(\w+): F\)"
        r" -> &mut Self\n    where\n        F: FnOnce\(&mut fmt::Formatter<'_>\) -> fmt::Result,\n    \{",
        r"pub fn \1(&mut self, \2\3: impl FnOnce(&mut fmt::Formatter<'_>) -> fmt::Result) -> &mut Self {",
        helpers,
    )
    if count != 6:
        raise SystemExit("Unexpected Ohm debug builder signatures")
    numbers = buffer.read_text()
    if numbers.count("impl<T: NumBufferTrait> NumBuffer<T> {") != 1 or "Default for NumBuffer" in numbers:
        raise SystemExit("Unexpected Ohm numeric buffer")
    numbers += '''
#[stable(feature = "num_buffer_default", since = "1.101.0")]
impl<T: NumBufferTrait> Default for NumBuffer<T> {
    fn default() -> Self {
        Self::new()
    }
}
'''
    conversions = nonzero.read_text()
    imports = "use super::{IntErrorKind, ParseIntError};"
    if (conversions.count(imports) != 1 or "more_from_nonzero" in conversions
            or "NonZeroCharInner(char)" not in conversions):
        raise SystemExit("Unexpected Ohm NonZero conversion definitions")
    conversions = conversions.replace(imports, "use super::{IntErrorKind, ParseIntError, TryFromIntError};")
    conversions += "\n" + Path(__file__).with_name("ohm-nonzero.rs").read_text()

    updates = sync_and_ffi(library)
    for crate in ("alloc", "std"):
        path = library / crate / "src/lib.rs"
        gate = "#![feature(unwrap_infallible)]\n"
        text = updates.get(path, path.read_text())
        if text.count(gate) != 1:
            raise SystemExit(f"Unexpected Ohm {crate} unwrap_infallible gate")
        updates[path] = text.replace(gate, "")
    updates.update({result: methods, builders: helpers, buffer: numbers, nonzero: conversions})
    for path, source in updates.items():
        path.write_text(source)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("library", type=Path)
    stage(parser.parse_args().library)
