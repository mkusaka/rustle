"""Elide intermediates when lowering large optimized memory fills."""
from pathlib import Path
import sys

path = Path(sys.argv[1]) / "src/base.rs"
text = path.read_text()
anchor = "    // Verify function\n"
if text.count(anchor) != 1:
    raise SystemExit("Unexpected Cranelift verification point")
path.write_text(text.replace(anchor, """    #[allow(rustc::bad_opt_access)]
    if matches!(tcx.sess.opts.optimize, rustc_session::config::OptLevel::More | rustc_session::config::OptLevel::Aggressive)
        && !tcx.sess.opts.cg.no_prepopulate_passes
        && tcx.sess.opts.debuginfo == rustc_session::config::DebugInfo::None
        && matches!(tcx.sess.opts.target_triple.to_string().as_str(),
            "x86_64-unknown-linux-gnu" | "aarch64-unknown-linux-gnu" | "aarch64-unknown-linux-musl"
            | "riscv64gc-unknown-linux-gnu" | "riscv64gc-unknown-linux-musl")
    {
        rustle_forward_fills(&mut func);
    }

""" + anchor) + "\n" + Path(__file__).with_suffix(".rs").read_text())
