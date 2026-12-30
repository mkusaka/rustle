"""Lower scalar and integer-class aggregate AArch64 C variadic calls using the selected platform PCS."""
from pathlib import Path
import sys

path = Path(sys.argv[1]) / "src/abi/mod.rs"
text = path.read_text()
start = "        if fx.tcx.sess.target.is_like_darwin && fx.tcx.sess.target.arch == Arch::AArch64 {"
end = "        rustle_stack_signature(fx.tcx, fn_abi, &mut abi_params);"
if text.count(start) != 1 or text.count(end) != 1:
    raise SystemExit("Unexpected AArch64 variadic call setup")
head, rest = text.split(start)
_, tail = rest.split(end)
path.write_text(head + """
        if fx.tcx.sess.target.arch == Arch::AArch64 && fn_abi.c_variadic {
            let target_spec = &fx.tcx.sess.target;
            let apple = target_spec.is_like_darwin;
            let windows = target_spec.is_like_windows;
            if apple || windows || target_spec.os == rustc_target::spec::Os::Linux {
                if target_spec.pointer_width != 64 || target_spec.endian != rustc_abi::Endian::Little {
                    fx.tcx.dcx().span_fatal(source_info.span, "unsupported AArch64 variadic data layout");
                }
                // AAPCS64 uses the usual separate GPR and FP banks. Windows
                // passes even named floating-point parameters in GPRs. Darwin
                // passes only the unnamed parameters on the stack.
                let mut fixed_arg_count = fixed_arg_count;
                if let Some(index) = aarch64_x7_pad(fx.tcx, fn_abi) {
                    // Signature and value adjustments share the x7 filler.
                    fixed_arg_count += usize::from(index < fixed_arg_count);
                }
                rustle_stack_signature(fx.tcx, fn_abi, &mut abi_params);
                if fn_abi.args.iter().any(|a| !rustle_va_integer_or_scalar(fx.tcx, a))
                    || abi_params.iter().any(|p| !matches!(p.value_type,
                        types::I8 | types::I16 | types::I32 | types::I64 | types::I128 | types::F32 | types::F64))
                {
                    fx.tcx.dcx().span_fatal(source_info.span,
                        "Rustle AArch64 variadic calls require scalars or integer-class aggregates");
                }
                assert_eq!(abi_params.len(), call_args.len());
                for (i, param) in abi_params.iter_mut().enumerate() {
                    let unnamed = i >= fixed_arg_count;
                    let ty = param.value_type;
                    if (windows || (apple && unnamed)) && ty.is_float() {
                        let bits = if ty == types::F32 { types::I32 } else { types::I64 };
                        call_args[i] = codegen_bitcast(fx, bits, call_args[i]);
                        *param = AbiParam::new(bits);
                    }
                    // Darwin's unnamed scalars occupy whole eight-byte slots,
                    // unlike its tightly packed named stack parameters.
                    if apple && unnamed && param.value_type.bytes() < 8 {
                        call_args[i] = fx.bcx.ins().uextend(types::I64, call_args[i]);
                        *param = AbiParam::new(types::I64);
                    }
                }
                if apple && abi_params.len() > fixed_arg_count {
                    let gp = abi_params[usize::from(has_return_arg)..fixed_arg_count]
                        .iter().filter(|param| param.value_type.is_int())
                        .map(|p| if p.value_type == types::I128 { 2 } else { 1 }).sum::<usize>();
                    for _ in gp..8 {
                        abi_params.insert(fixed_arg_count, AbiParam::new(types::I64));
                        call_args.insert(fixed_arg_count, fx.bcx.ins().iconst(types::I64, 0));
                    }
                }
                // Never mutate the declaration of a symbol called with more
                // than one set of trailing types in the same function.
                let mut sig = fx.bcx.func.dfg.signatures[sig_ref].clone();
                sig.params = abi_params;
                let signature = fx.bcx.import_signature(sig);
                return match target {
                    CallTarget::Direct(id) => {
                        let mut function = fx.bcx.func.dfg.ext_funcs[id].clone();
                        function.signature = signature;
                        CallTarget::Direct(fx.bcx.import_function(function))
                    }
                    CallTarget::Indirect(_, address) => CallTarget::Indirect(signature, address),
                };
            }
        }

""" + end + tail)
