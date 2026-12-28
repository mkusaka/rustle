"""Lower direct recursive become expressions to a back edge in the same frame."""
from pathlib import Path
import sys

path = Path(sys.argv[1]) / "src/base.rs"
text = path.read_text()
start = text.index("            // FIXME(explicit_tail_calls):")
end = text.index("            TerminatorKind::InlineAsm", start)
if text[start:end].count("TerminatorKind::") != 1:
    raise SystemExit("unexpected tail-call lowering")
text = text[:start] + '''            TerminatorKind::TailCall { func, args, fn_span } => {
                let callee = codegen_operand(fx, func);
                let same_instance = match *callee.layout().ty.kind() {
                    ty::FnDef(def, generics) => ty::Instance::expect_resolve(
                        fx.tcx, fx.typing_env(), def, generics.no_bound_vars().unwrap(), *fn_span,
                    ) == fx.instance,
                    _ => false,
                };
                if !same_instance && fx.fn_abi.conv == rustc_abi::CanonAbi::RustTail {
                    crate::abi::codegen_terminator_call(
                        fx, mir::SourceInfo { span: *fn_span, ..source_info }, func, args,
                        mir::Place::from(mir::RETURN_PLACE), None, mir::UnwindAction::Continue, true,
                    );
                    continue;
                }
                if !same_instance || fx.fn_abi.c_variadic || fx.mir.spread_arg.is_some()
                    || args.len() != fx.mir.arg_count
                {
                    fx.tcx.dcx().span_fatal(
                        *fn_span, "Rustle requires a direct self call for explicit tail calls",
                    );
                }
                // MIR has already emitted drops for the caller. Materialize
                // every argument before overwriting any local. In particular,
                // CValue can alias an argument's stack slot even after a move.
                let mut copies = Vec::with_capacity(args.len());
                for arg in args {
                    let value = codegen_operand(fx, &arg.node);
                    let temp = CPlace::new_stack_slot(fx, value.layout());
                    temp.write_cvalue(fx, value);
                    copies.push(temp);
                }
                for (local, temp) in fx.mir.args_iter().zip(copies) {
                    let value = temp.to_cvalue(fx);
                    fx.get_local_place(local).write_cvalue(fx, value);
                }
                let entry = fx.get_block(START_BLOCK);
                fx.bcx.ins().jump(entry, &[]);
            }
''' + text[end:]
call = "                        *unwind,\n                    )"
if text.count(call) != 1:
    raise SystemExit("unexpected call lowering")
path.write_text(text.replace(call, "                        *unwind,\n                        false,\n                    )"))

path = path.parent / "abi/mod.rs"
text = path.read_text()


def replace(old, new):
    global text
    if text.count(old) != 1:
        raise SystemExit("unexpected tail ABI lowering near " + old[:60])
    text = text.replace(old, new)


replace("CanonAbi::RustPreserveNone | CanonAbi::RustTail => {", """CanonAbi::RustTail => CallConv::Tail,
        CanonAbi::RustPreserveNone => {""")
replace("    unwind: UnwindAction,\n) {\n    let func = codegen_operand(fx, func);",
        """    unwind: UnwindAction,
    tail: bool,
) {
    let func = codegen_operand(fx, func);""")
anchor = "    self::returning::codegen_with_call_return_arg(fx, &fn_abi.ret, ret_place, |fx, return_ptr| {"
replace(anchor, """    if tail {
        // The calling frame goes away before the callee executes. Never
        // pass an address into temporary argument or result storage.
        if fn_abi.conv != CanonAbi::RustTail || first_arg_override.is_some()
            || matches!(fn_abi.ret.mode, PassMode::Indirect { .. })
            || fn_abi.args.iter().any(|arg| matches!(arg.mode, PassMode::Indirect { .. }))
        {
            fx.tcx.dcx().span_fatal(source_info.span, "unsupported indirect tail ABI layout");
        }
        let values = args.into_iter().zip(fn_abi.args.iter()).flat_map(|(arg, abi)| {
            adjust_arg_for_abi(fx, arg.value, abi, arg.is_owned).into_iter()
        }).collect::<Vec<Value>>();
        match func_ref {
            CallTarget::Direct(f) => fx.bcx.ins().return_call(f, &values),
            CallTarget::Indirect(sig, f) => fx.bcx.ins().return_call_indirect(sig, f, &values),
        };
        return;
    }

""" + anchor)
path.write_text(text)

# Tail calls may appear in a monomorphization imported from a crate
# with a different feature set. Configure the x64 ISA for every CGU.
path = path.parent.parent / "lib.rs"
text = path.read_text()
replace("let preserve_frame_pointer = frame_ptr !=", """// x64 return_call restores the caller stack via the frame pointer.
    let preserve_frame_pointer = sess.target.arch == rustc_target::spec::Arch::X86_64
        || frame_ptr !=""")
path.write_text(text)
