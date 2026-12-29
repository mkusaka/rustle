"""Keep optimization-only definitions out of AOT objects and preserve weak TLS cells."""
from pathlib import Path
import sys

src = Path(sys.argv[1]) / "src"


def replace(file, anchor, new):
    path = src / file
    text = path.read_text()
    if text.count(anchor) != 1:
        raise SystemExit(f"Unexpected linkage anchor in {file}")
    path.write_text(text.replace(anchor, new))


# Keep upstream MIR available for inlining. Any surviving reference must
# resolve outside the CGU, so omit the body before Cranelift predeclaration.
replace("driver/aot.rs", "    let mono_items = cgu.items_in_deterministic_order(tcx);", """
    let mut mono_items = cgu.items_in_deterministic_order(tcx);
    mono_items.retain(|(item, data)| match data.linkage {
        RLinkage::AvailableExternally => false,
        RLinkage::ExternalWeak => tcx.dcx().span_fatal(
            tcx.def_span(item.def_id()),
            "extern_weak requires a foreign declaration. Use weak for a definition.",
        ),
        _ => true,
    });""")

# For extern { #[thread_local] #[linkage] static ... } the nullable
# pointer cell belongs in TLS. Its initializer is an ordinary absolute
# reference to an optional symbol, which may be absent at runtime.
replace("constant.rs", """        let data_id = match module.declare_data(
            symbol_name,
            linkage,
            false,
            attrs.flags.contains(CodegenFnAttrFlags::THREAD_LOCAL),
        ) {""", """        let data_id = match module.declare_data(symbol_name, linkage, false, false) {""")
replace("constant.rs",
        "        let ref_data_id = module.declare_data(&ref_name, Linkage::Local, false, false).unwrap();",
        """        let tls = attrs.flags.contains(CodegenFnAttrFlags::THREAD_LOCAL);
        let ref_data_id = module.declare_data(&ref_name, Linkage::Local, false, tls).unwrap();""")
