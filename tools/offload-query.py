"""Lower the OpenMP device query and diagnose unavailable compiler transforms."""
from pathlib import Path
import sys

path = Path(sys.argv[1]) / "src/intrinsics/mod.rs"
source = path.read_text()
anchor = "        sym::return_address => {"
if source.count(anchor) != 1:
    raise SystemExit("Unexpected Cranelift intrinsic dispatcher")

path.write_text(source.replace(anchor, """        sym::offload_get_num_devices => {
            // Like an explicit extern C declaration, this requires the caller
            // to link an OpenMP runtime only when the query is used.
            let returns = vec![AbiParam::new(types::I32)];
            let count = fx.lib_call("omp_get_num_devices", vec![], returns, &[])[0];
            ret.write_cvalue(fx, CValue::by_val(count, ret.layout()));
        }

        sym::offload | sym::autodiff => {
            // Direct core::intrinsics calls can reach codegen even when
            // the corresponding -Z flags are absent.
            fx.tcx.dcx().span_fatal(
                source_info.span,
                format!("Cranelift does not support the {intrinsic} intrinsic"),
            );
        }

""" + anchor))
