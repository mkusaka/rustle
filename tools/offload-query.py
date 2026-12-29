"""Lower the OpenMP device query and host-only test launches."""
from pathlib import Path
import sys

path = Path(sys.argv[1]) / "src/intrinsics/mod.rs"
source = path.read_text()
anchor = "        sym::return_address => {"
if source.count(anchor) != 1:
    raise SystemExit("Unexpected Cranelift intrinsic dispatcher")

(path.parent / "offload.rs").write_text(Path(__file__).with_suffix(".rs").read_text())
path.write_text(source.replace(anchor, """        sym::offload_get_num_devices => {
            // Like an explicit extern C declaration, this requires the caller
            // to link an OpenMP runtime only when the query is used.
            let returns = vec![AbiParam::new(types::I32)];
            let count = fx.lib_call("omp_get_num_devices", vec![], returns, &[])[0];
            ret.write_cvalue(fx, CValue::by_val(count, ret.layout()));
        }

        sym::offload if matches!(fx.tcx.sess.opts.unstable_opts.offload.as_slice(),
            [rustc_session::config::Offload::Test | rustc_session::config::Offload::Host(_)]) =>
        {
            if !ret.layout().ty.is_unit() {
                fx.tcx.dcx().span_fatal(source_info.span, "offload requires a unit result");
            }
            intrinsic_args!(fx, args => (kernel, teams, threads, cache, device, tuple); intrinsic);
            offload::launch(fx, kernel, teams, threads, cache, device, tuple, source_info.span);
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
path.write_text(path.read_text() + "\nmod offload;\n")
