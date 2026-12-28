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
path.write_text(text)
