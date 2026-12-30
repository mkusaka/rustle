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
(modules / "reductions.rs").write_text(Path(__file__).with_name("autodiff-reductions.rs").read_text())
(modules / "arrays.rs").write_text(Path(__file__).with_name("autodiff-arrays.rs").read_text())
(modules / "stores.rs").write_text(Path(__file__).with_name("autodiff-stores.rs").read_text())
(modules / "hessian.rs").write_text(Path(__file__).with_name("autodiff-hessian.rs").read_text())
(modules / "loops.rs").write_text(Path(__file__).with_name("autodiff-loop.rs").read_text())
(modules / "counters.rs").write_text(Path(__file__).with_name("autodiff-counters.rs").read_text())

# Use the normal assert panic ABI and unwind machinery for checked updates.
base = path.parent.parent / "base.rs"
lowering = base.read_text()
panic = "\nfn codegen_panic_inner<'tcx>("
if lowering.count(panic) != 1:
    raise SystemExit("Unexpected Cranelift panic lowering")
# The two pinned compilers expose LangItem through different crates.
# Reuse the import used by the backend's own bounds checks.
base.write_text(lowering.replace(panic, """
pub(crate) const RUSTLE_BOUNDS_PANIC: LangItem = LangItem::PanicBoundsCheck;
pub(crate) const RUSTLE_ALIGNMENT_PANIC: LangItem = LangItem::PanicMisalignedPointerDereference;
pub(crate) const RUSTLE_NULL_PANIC: LangItem = LangItem::PanicNullPointerDereference;
pub(crate) fn codegen_panic_inner<'tcx>("""))
path.write_text(source.replace(anchor, """        sym::autodiff if rustle_autodiff_enabled(&fx.tcx.sess.opts.unstable_opts.autodiff) =>
        {
            let [source, derivative, tuple] = args else {
                fx.tcx.dcx().span_fatal(source_info.span, "expected three autodiff arguments");
            };
            let tuple = codegen_operand(fx, &tuple.node);
            autodiff::differentiate(fx, &source.node, &derivative.node, tuple, ret, source_info.span);
        }

""" + anchor) + """
mod autodiff;

// Rustle has neither Enzyme type trees nor a separate post-AD LLVM
// optimizer. Each modifier may occur once alongside Enable, whether
// rustc parsed one comma list or several -Zautodiff options.
pub(crate) fn rustle_autodiff_enabled(flags: &[rustc_session::config::AutoDiff]) -> bool {
    use rustc_session::config::AutoDiff::{Enable, NoPostopt, NoTT};
    let (mut enabled, mut no_postopt, mut no_tt) = (false, false, false);
    for flag in flags {
        let seen = match flag {
            Enable => &mut enabled,
            NoPostopt => &mut no_postopt,
            NoTT => &mut no_tt,
            _ => return false,
        };
        if *seen { return false; }
        *seen = true;
    }
    enabled
}
""")
