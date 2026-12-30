"""Use Ohm's conservative SSA input query for the default CLIF rlib path."""
import hashlib
from pathlib import Path
import sys


def stage(root):
    # Pin both sides of the contract. SSA must still reject custom codegen
    # inputs, global asm and inline asm in instantiated MIR.
    driver = root / "rustc_driver_impl/src/lib.rs"
    ssa = root / "rustc_codegen_ssa/src/base.rs"
    for source, digest in (
        (driver, "7ed1c3dbd3bb01c39afe712b02a76d75a4470533f76d57c90a7fc55f58d5c603"),
        (ssa, "c610389d5464729dd0be7e4b6a689d42d462dfc34c9c09322c16fcbbfdc34c4b"),
    ):
        if hashlib.sha256(source.read_bytes()).hexdigest() != digest:
            raise SystemExit("Expected Ohm 1.100.0-18 relink input providers")
    text = driver.read_text()
    anchor = '                        && codegen_backend.name() == "llvm"'
    if text.count(anchor) != 1:
        raise SystemExit("Unexpected Ohm relink input guard")
    driver.write_text(text.replace(anchor, """                        && (codegen_backend.name() == "llvm"
                            // A plain rlib has no final native link. Keep Rebuild
                            // for other outputs, explicit plugins, host-dependent
                            // flags and archives with native library inputs.
                            || (codegen_backend.name() == "cranelift"
                                && sess.opts.unstable_opts.codegen_backend.is_none()
                                && matches!(&sess.opts.target_triple, TargetTuple::TargetTuple(t)
                                    if t == env!("CFG_COMPILER_HOST_TRIPLE"))
                                && matches!(tcx.crate_types(), [CrateType::Rlib])
                                && sess.opts.cg.target_cpu.as_deref() != Some("native")
                                && sess.opts.unstable_opts.tune_cpu.as_deref() != Some("native")
                                && sess.opts.cg.profile_use.is_none()
                                && sess.opts.cg.profile_sample_use.is_none()
                                && sess.opts.unstable_opts.sanitizer_dataflow_abilist.is_empty()
                                && tcx.native_libraries(LOCAL_CRATE).is_empty()))"""))


if __name__ == "__main__":
    stage(Path(sys.argv[1]))
