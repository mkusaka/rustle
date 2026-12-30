"""Enable native source counters only for explicit runtime-free instrumentation."""
from pathlib import Path
import sys

src = Path(sys.argv[1]) / "src"


def change(name, old, new):
    file = src / name
    s = file.read_text()
    if s.count(old) != 1:
        raise SystemExit(f"Unexpected coverage anchor in {name}")
    file.write_text(s.replace(old, new))


change("lib.rs", "Cranelift version: {}", "Cranelift version: {} (rustle-cov-v1) (rustle-rv64-cov-v1)")
change("lib.rs", """if sess.opts.cg.instrument_coverage() != InstrumentCoverage::No {
            sess.dcx()
                .fatal("`-Cinstrument-coverage` is LLVM specific and not supported by Cranelift");""",
       """if sess.opts.cg.instrument_coverage() != InstrumentCoverage::No
            && (!sess.opts.unstable_opts.no_profiler_runtime
                || !matches!(sess.opts.target_triple.to_string().as_str(), "x86_64-unknown-linux-gnu" | "aarch64-unknown-linux-gnu" | "riscv64gc-unknown-linux-gnu" | "aarch64-unknown-linux-musl" | "riscv64gc-unknown-linux-musl")) {
            sess.dcx().fatal("Rustle native coverage needs -Zno-profiler-runtime on x86-64 GNU/Linux or AArch64 or RV64 Linux with GNU or musl");""")
change("base.rs", "StatementKind::Coverage { .. } => unreachable!(),",
       "StatementKind::Coverage(kind) => native_counter(fx, stmt.source_info.scope, kind),")
with (src / "base.rs").open("a") as out:
    out.write("\n" + Path(__file__).with_suffix(".rs").read_text())

anchor = "    super::predefine_mono_items(tcx, &mut module.module, &mono_items);"
change("driver/aot.rs", anchor, anchor + """
    if tcx.sess.instrument_coverage() {
        crate::base::native_missing_regions(
            tcx, &mut module.module, &mono_items, cgu.is_code_coverage_dead_code_cgu(),
        );
    }""")
