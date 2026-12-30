"""Lower scalar and aggregate AArch64 C variadic calls using the selected platform PCS."""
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
            if apple || windows || crate::rustle_elf_aapcs64(target_spec) {
                if target_spec.pointer_width != 64 || target_spec.endian != rustc_abi::Endian::Little {
                    fx.tcx.dcx().span_fatal(source_info.span, "unsupported AArch64 variadic data layout");
                }
                // AAPCS64 uses the usual separate GPR and FP banks. Windows
                // passes named singles and doubles in GPRs. Darwin
                // passes only the unnamed parameters on the stack.
                // Each synthetic Darwin register filler inserted before
                // the original boundary is part of the fixed prefix.
                let fixed_arg_count = if apple {
                    fixed_arg_count + rustle_stack_fixes(fx.tcx, fn_abi).0.into_iter()
                        .filter(|&(index, fix)| index < fixed_arg_count
                            && matches!(fix, RustleStackFix::SkipWord | RustleStackFix::SkipV))
                        .count()
                } else { fixed_arg_count };
                rustle_stack_signature(fx.tcx, fn_abi, &mut abi_params);
                if fn_abi.args.iter().enumerate().any(|(i, a)| {
                    !rustle_va_supported(fx.tcx, a, i < fn_abi.fixed_count as usize)
                })
                    || (windows && abi_params.iter().filter(|p| rustle_windows_simd_slot(p.value_type)).count() > 8
                        && rustle_windows_va_slots(&abi_params).is_none())
                    || abi_params.iter().enumerate().any(|(i, p)| !(matches!(p.value_type,
                        types::I8 | types::I16 | types::I32 | types::I64 | types::I128 | types::F32 | types::F64)
                        // The Windows check above also validates spill order.
                        || (windows && rustle_windows_simd_slot(p.value_type))
                        // Darwin passes an unnamed quad in an aligned
                        // integer stack slot, like an unnamed u128.
                        || (apple && (p.value_type == types::F128 || p.value_type.is_vector()
                            || (i < fixed_arg_count && p.value_type == types::F16))
                            && crate::rustle_aarch64_fp_abi(fx.tcx.sess))
                        // rustle_va_supported already checked that vector
                        // carriers come from a supported short vector or HVA.
                        || (!apple && !windows && (matches!(p.value_type, types::F16 | types::F128)
                            || p.value_type.is_vector()))))
                {
                    fx.tcx.dcx().span_fatal(source_info.span,
                        "unsupported AArch64 variadic argument class");
                }
                assert_eq!(abi_params.len(), call_args.len());
                for (i, param) in abi_params.iter_mut().enumerate() {
                    let unnamed = i >= fixed_arg_count;
                    let ty = param.value_type;
                    if apple && unnamed && (ty.is_float() || ty.is_vector()) {
                        let bits = match ty.bytes() {
                            4 => types::I32,
                            8 => types::I64,
                            16 => types::I128,
                            _ => unreachable!("unsupported Darwin variadic carrier"),
                        };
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
                return rustle_variadic_target(fx, target, sig_ref, abi_params);
            }
        }

""" + end + tail)
