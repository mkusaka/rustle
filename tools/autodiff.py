"""Install the direct MIR scalar transform before the rejection arm."""
from pathlib import Path
import sys

path = Path(sys.argv[1]) / "src/intrinsics/mod.rs"
source = path.read_text()
anchor = "        sym::offload | sym::autodiff => {"
if source.count(anchor) != 1:
    raise SystemExit("Unexpected Cranelift autodiff dispatcher")

helper = Path(__file__).with_suffix(".rs").read_text()
if "extern crate rustc_attr_ir;" not in (path.parent.parent / "lib.rs").read_text():
    helper = helper.replace("use rustc_attr_ir::find_attr;", "use rustc_hir::find_attr;")
(path.parent / "autodiff.rs").write_text(helper)
modules = path.parent / "autodiff"
modules.mkdir(exist_ok=True)
(modules / "loops.rs").write_text(Path(__file__).with_name("autodiff-loop.rs").read_text())
path.write_text(source.replace(anchor, """        sym::autodiff if matches!(fx.tcx.sess.opts.unstable_opts.autodiff.as_slice(),
            [rustc_session::config::AutoDiff::Enable]) =>
        {
            let [source, derivative, tuple] = args else {
                fx.tcx.dcx().span_fatal(source_info.span, "expected three autodiff arguments");
            };
            let tuple = codegen_operand(fx, &tuple.node);
            autodiff::differentiate(fx, &source.node, &derivative.node, tuple, ret, source_info.span);
        }

""" + anchor) + "\nmod autodiff;\n")
