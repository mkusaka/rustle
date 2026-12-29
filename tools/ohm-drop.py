"""Backport rust-lang/rust#164809 to the staged Ohm compiler."""
from pathlib import Path
import sys


def patch(compiler):
    path = compiler / "rustc_mir_transform/src/elaborate_drop.rs"
    source = path.read_text()
    # The ranges are already in array index order. The drop ladder
    # constructs its blocks backwards, so reversing the inputs as well
    # drops remaining elements last-to-first after a partial move.
    before = """                let fields = drop_ranges
                    .iter()
                    .rev()
                    .map(|p| {
                        let (project, path) = match p {"""
    if source.count(before) != 1:
        raise SystemExit("Unexpected Ohm array drop elaboration")
    path.write_text(source.replace(before, before.replace("                    .rev()\n", "")))


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: ohm-drop.py COMPILER")
    patch(Path(sys.argv[1]))
