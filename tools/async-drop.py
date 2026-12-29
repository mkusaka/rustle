"""Preserve the poll ABI when a synchronous generator ignores Context."""
from pathlib import Path
import sys


path = Path(sys.argv[1]) / "src/abi/mod.rs"
source = path.read_text()
anchor = '    assert_eq!(arg_abis_iter.next(), None, "ArgAbi left behind for {:?}", fx.fn_abi);'
if source.count(anchor) != 1 or "FutureDropPoll can proxy" in source:
    raise SystemExit("Unexpected Cranelift function prelude")
patch = """    // FutureDropPoll can proxy a synchronous gen block. Its MIR has
    // just self, but the external Future::poll ABI still includes cx.
    // Consume the unused parameter without adding a synthetic MIR local.
    if fx.mir.arg_count == 1
        && fx.fn_abi.args.len() == 2
        && matches!(fx.instance.def, ty::InstanceKind::Shim(ty::ShimKind::FutureDropPoll(..)))
        && matches!(fx.fn_abi.args[1].layout.ty.kind(), ty::Ref(_, _, m) if m.is_mut())
    {
        let cx = arg_abis_iter.next().unwrap();
        assert!(cvalue_for_param(fx, None, None, cx, &mut block_params_iter).is_some());
    }

"""
path.write_text(source.replace(anchor, patch + anchor))
