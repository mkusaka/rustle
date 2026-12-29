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

        _ if matches!(intrinsic.rsplit_once('.'), Some((
            "llvm.vector.reduce.fadd" | "llvm.vector.reduce.fmul"
            | "llvm.vector.reduce.fmin" | "llvm.vector.reduce.fmax"
            | "llvm.vector.reduce.fminimum" | "llvm.vector.reduce.fmaximum"
            | "llvm.vector.reduce.fminimumnum" | "llvm.vector.reduce.fmaximumnum", _
        ))) => {
            let tcx = fx.tcx;
            let invalid = || -> ! {
                tcx.dcx().span_fatal(span, format!("invalid signature for {intrinsic}"))
            };
            let (opcode, suffix) = intrinsic.rsplit_once('.').unwrap();
            let arithmetic = matches!(opcode, "llvm.vector.reduce.fadd" | "llvm.vector.reduce.fmul");
            let (init, vector) = match args {
                [init, vector] if arithmetic => (Some(init), vector),
                [vector] if !arithmetic => (None, vector),
                _ => invalid(),
            };
            let ty = fx.monomorphize(vector.node.ty(fx.mir, tcx));
            if !ty.is_simd() { invalid(); }
            let (lanes, element) = ty.simd_size_and_type(tcx);
            let width = ret.layout().size.bits();
            if lanes == 0 || !element.is_floating_point() || element != ret.layout().ty
                || suffix != format!("v{lanes}f{width}")
                || init.is_some_and(|arg| fx.monomorphize(arg.node.ty(fx.mir, tcx)) != element)
            {
                invalid();
            }

            // Without reassociation flags, start with the explicit accumulator
            // and round each arithmetic operation to the original lane type.
            let init = init.map(|arg| codegen_operand(fx, &arg.node).load_scalar(fx));
            let vector = codegen_operand(fx, &vector.node);
            simd_reduce(fx, vector, init, ret, &|fx, _, a, b| {
                if arithmetic {
                    let add = opcode == "llvm.vector.reduce.fadd";
                    if width == 128 {
                        let op = if add { mir::BinOp::Add } else { mir::BinOp::Mul };
                        return codegen_f16_f128::codegen_f128_binop(fx, op, a, b);
                    }
                    return codegen_f16_f128::maybe_with_f16_to_f32_pair(fx, a, b, |fx, x, y| {
                        if add { fx.bcx.ins().fadd(x, y) } else { fx.bcx.ins().fmul(x, y) }
                    });
                }
                // Legacy fmin/fmax skip a lone quiet NaN. Minimum/maximum
                // propagate it. MinimumNumber/maximumNumber also skip sNaNs.
                let operation = match opcode {
                    "llvm.vector.reduce.fmin" => "llvm.minnum",
                    "llvm.vector.reduce.fmax" => "llvm.maxnum",
                    "llvm.vector.reduce.fminimum" => "llvm.minimum",
                    "llvm.vector.reduce.fmaximum" => "llvm.maximum",
                    "llvm.vector.reduce.fminimumnum" => "llvm.minimumnum",
                    "llvm.vector.reduce.fmaximumnum" => "llvm.maximumnum",
                    _ => unreachable!(),
                };
                rustle_float_lane(fx, operation, a, Some(b))
            });
        }

