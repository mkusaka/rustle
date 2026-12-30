"""Lower recursive become to a back edge and cross-function become to CLIF return_call."""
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
                if !same_instance {
                    crate::abi::codegen_terminator_call(
                        fx, mir::SourceInfo { span: *fn_span, ..source_info }, func, args,
                        mir::Place::from(mir::RETURN_PLACE), None, mir::UnwindAction::Continue, true,
                    );
                    continue;
                }
                if fx.fn_abi.c_variadic || fx.mir.spread_arg.is_some()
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
anchor = "    fx.bcx.seal_all_blocks();"
if text.count(anchor) != 1:
    raise SystemExit("unexpected function finalization")
text = text.replace(anchor, anchor + "\n    crate::abi::rustle_tail_exits(&mut fx);")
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


replace("""CanonAbi::RustPreserveNone | CanonAbi::RustTail => {
            sess.dcx().fatal(format!("call conv {c:?} is LLVM-specific"))
        }""", """CanonAbi::RustTail => CallConv::Tail,
        CanonAbi::RustPreserveNone
            if sess.opts.target_triple.to_string() == "aarch64-unknown-linux-gnu" =>
            CallConv::RustlePreserveNone,
        // rustc_abi::ExternAbi::RustPreserveNone explicitly permits the
        // conservative convention when preserve-none is unavailable.
        CanonAbi::RustPreserveNone => default_call_conv,""")
replace("    unwind: UnwindAction,\n) {\n    let func = codegen_operand(fx, func);",
        """    unwind: UnwindAction,
    tail: bool,
) {
    let func = codegen_operand(fx, func);""")
anchor = "        if is_call_from_compiler_builtins_to_upstream_monomorphization(fx.tcx, instance) {"
replace(anchor, """        // rustc collects tracked tail targets through their reification
        // shim. Calling it directly would add an unplanned location slot.
        let instance = if tail && instance.def.requires_caller_location(fx.tcx) {
            if let Some(hir_id) = source_info.scope.lint_root(&fx.mir.source_scopes) {
                fx.tcx.emit_node_lint(
                    rustc_lint_defs::builtin::TAIL_CALL_TRACK_CALLER,
                    hir_id,
                    rustc_errors::DiagDecorator(|d| {
                        let _ = d.primary_message(
                            "tail calling a function marked with `#[track_caller]` has no special effect",
                        ).span(source_info.span);
                    }),
                );
            }
            ty::Instance::resolve_for_fn_ptr(
                fx.tcx, fx.typing_env(), def_id, fn_args.no_bound_vars().unwrap(),
            ).unwrap()
        } else {
            instance
        };
""" + anchor)
anchor = "    self::returning::codegen_with_call_return_arg(fx, &fn_abi.ret, ret_place, |fx, return_ptr| {"
replace(anchor, """    if tail {
        rustle_tail_transfer(fx, source_info, fn_abi, func_ref, first_arg_override, args);
        return;
    }

""" + anchor)
path.write_text(text + "\n" + Path(__file__).with_name("tail-transfer.rs").read_text())

# Tail calls may appear in a monomorphization imported from a crate
# with a different feature set. Configure the x64 ISA for every CGU.
path = path.parent.parent / "lib.rs"
text = path.read_text()
replace("extern crate rustc_log;", "extern crate rustc_lint_defs;\nextern crate rustc_log;")
replace("let preserve_frame_pointer = frame_ptr !=", """// x64 return_call restores the caller stack via the frame pointer.
    let preserve_frame_pointer = sess.target.arch == rustc_target::spec::Arch::X86_64
        || frame_ptr !=""")
path.write_text(text)
