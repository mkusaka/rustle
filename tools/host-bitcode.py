"""Diagnose explicit LLVM bitcode requests while rustc has the parsed CLI."""
from pathlib import Path
import sys

path = Path(sys.argv[1]) / "rustc_session/src/config.rs"
text = path.read_text()
anchor = "    let mut cg = CodegenOptions::build(early_dcx, matches, &mut collected_options);"
if text.count(anchor) != 1:
    raise SystemExit("Unexpected rustc codegen option parser")
# Preserve rustc's implicit default, the final parsed value for repeated
# -C flags and getopts' expansion of @argfiles.
path.write_text(text.replace(anchor, anchor + """
    if cg.embed_bitcode && matches.opt_strs_pos("C").iter().any(|(_, option)| {
        matches!(option.split('=').next(), Some("embed-bitcode" | "embed_bitcode"))
    }) {
        early_dcx.early_fatal("-Cembed-bitcode=yes is not supported by the Rustle host");
    }
"""))
