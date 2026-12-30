"""Apply standalone host defaults and diagnose LLVM bitcode requests before codegen."""
from pathlib import Path
import sys

path = Path(sys.argv[1]) / "rustc_session/src/config.rs"
text = path.read_text()
anchor = "    let mut cg = CodegenOptions::build(early_dcx, matches, &mut collected_options);"
if text.count(anchor) != 1:
    raise SystemExit("Unexpected rustc codegen option parser")
# Preserve rustc's implicit default, the final parsed value for repeated
# -C flags and getopts' expansion of @argfiles.
text = text.replace(anchor, anchor + """
    if cg.embed_bitcode && matches.opt_strs_pos("C").iter().any(|(_, option)| {
        matches!(option.split('=').next(), Some("embed-bitcode" | "embed_bitcode"))
    }) {
        early_dcx.early_fatal("-Cembed-bitcode=yes is not supported by the Rustle host");
    }
""")


# Cargo's compiler wrapper passes these options explicitly. Build scripts
# invoking bare rustc must not fall through to host cc/ld aliases either.
target = "    let target_triple = parse_target_triple(early_dcx, matches);"
if text.count(target) != 1:
    raise SystemExit("Unexpected rustc target parser")
path.write_text(text.replace(target, target + """
    if matches!(&target_triple, TargetTuple::TargetTuple(t) if
        (cfg!(target_arch = "x86_64") && t == "x86_64-unknown-linux-gnu")
        || (cfg!(target_arch = "aarch64") && t == "aarch64-unknown-linux-gnu"))
        && cg.linker.is_none()
        && cg.linker_flavor.is_none()
        && !cg.linker_features.enabled.contains(LinkerFeatures::LLD)
    {
        cg.linker = Some("gcc".into());
        cg.link_args.insert(0, "-fuse-ld=bfd".into());
    }
"""))
