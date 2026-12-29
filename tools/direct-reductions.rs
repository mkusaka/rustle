        _ if matches!(intrinsic.rsplit_once('.'), Some((
            "llvm.vector.reduce.add" | "llvm.vector.reduce.mul"
            | "llvm.vector.reduce.and" | "llvm.vector.reduce.or" | "llvm.vector.reduce.xor"
            | "llvm.vector.reduce.smin" | "llvm.vector.reduce.smax"
            | "llvm.vector.reduce.umin" | "llvm.vector.reduce.umax", _
        ))) => {
            let tcx = fx.tcx;
            let invalid = || -> ! {
                tcx.dcx().span_fatal(span, format!("invalid signature for {intrinsic}"))
            };
            let [input] = args else { invalid() };
            let ty = fx.monomorphize(input.node.ty(fx.mir, tcx));
            if !ty.is_simd() || !ret.layout().ty.is_integral() {
                invalid();
            }
            let (lanes, element) = ty.simd_size_and_type(tcx);
            let (opcode, suffix) = intrinsic.rsplit_once('.').unwrap();
            let width = ret.layout().size.bits();
            if lanes == 0 || !element.is_integral() || fx.layout_of(element).size.bits() != width
                || suffix != format!("v{lanes}i{width}")
            {
                invalid();
            }
            // Use the declared lane count, not any ABI padding. Integer
            // arithmetic wraps at lane width. The opcode chooses signedness
            // independently of the Rust input and result types.
            let input = codegen_operand(fx, &input.node);
            let mut acc = input.value_lane(fx, 0).load_scalar(fx);
            for i in 1..lanes {
                let x = input.value_lane(fx, i).load_scalar(fx);
                acc = match opcode {
                    "llvm.vector.reduce.add" => fx.bcx.ins().iadd(acc, x),
                    "llvm.vector.reduce.mul" => fx.bcx.ins().imul(acc, x),
                    "llvm.vector.reduce.and" => fx.bcx.ins().band(acc, x),
                    "llvm.vector.reduce.or" => fx.bcx.ins().bor(acc, x),
                    "llvm.vector.reduce.xor" => fx.bcx.ins().bxor(acc, x),
                    _ => {
                        let cond = match opcode {
                            "llvm.vector.reduce.smin" => IntCC::SignedLessThan,
                            "llvm.vector.reduce.smax" => IntCC::SignedGreaterThan,
                            "llvm.vector.reduce.umin" => IntCC::UnsignedLessThan,
                            "llvm.vector.reduce.umax" => IntCC::UnsignedGreaterThan,
                            _ => unreachable!(),
                        };
                        let keep = fx.bcx.ins().icmp(cond, acc, x);
                        fx.bcx.ins().select(keep, acc, x)
                    }
                };
            }
            ret.write_cvalue(fx, CValue::by_val(acc, ret.layout()));
        }

