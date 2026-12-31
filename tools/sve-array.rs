 if fx.pointer_type == types::I64 => {
            // Scalable data lives in private stack slots. Only the SVE leaf
            // accesses user memory, and LD1/ST1 touch active lanes only.
            let op = if intrinsic.starts_with("llvm.vector.reverse.") {
                "rev"
            } else {
                intrinsic.split('.').nth(3).unwrap()
            };
            let expected = match op {
                "ld1" | "saddv" | "uaddv" | "smaxv" | "sminv" | "umaxv" | "uminv"
                | "orv" | "eorv" | "andv" | "index" | "sqadd" | "uqadd" | "sqsub" | "uqsub" => 2,
                "zip1" | "zip2" | "uzp1" | "uzp2" | "trn1" | "trn2" | "tbl" | "compact" => 2,
                "sqincp" | "uqincp" | "sqdecp" | "uqdecp" => 2,
                "dup" | "rev" => 1,
                "mla" | "mls" | "mad" | "msb" | "fmla" | "fmls" | "fmad" | "fmsb"
                | "fnmla" | "fnmls" | "fnmad" | "fnmsb" => 4,
                _ => 3,
            };
            if args.len() != expected {
                bug_on_incorrect_arg_count(intrinsic);
            }
            let size: u32 = match intrinsic.rsplit('.').next().unwrap() {
                "nxv16i8" => 0,
                "nxv8i16" => 1,
                "nxv4i32" | "nxv4f32" => 2,
                "nxv2i64" | "nxv2f64" => 3,
                _ => unreachable!(),
            };
            let slot = |fx: &mut FunctionCx<'_, '_, 'tcx>, i: usize| {
                let arg = codegen_operand(fx, &args[i].node);
                let Some((ptr, None)) = arg.try_to_ptr() else {
                    fx.tcx.dcx().fatal("Rustle requires an addressable SVE vector");
                };
                ptr.rustle_sve_address(fx, arg.layout().backend_repr)
            };
            let output = |fx: &mut FunctionCx<'_, '_, 'tcx>| {
                let Some(ptr) = ret.try_to_ptr() else {
                    fx.tcx.dcx().fatal("Rustle requires an addressable SVE result");
                };
                ptr.rustle_sve_address(fx, ret.layout().backend_repr)
            };
            match op {
                "ld1" => {
                    let pg = slot(fx, 0);
                    let ptr = codegen_operand(fx, &args[1].node).load_scalar(fx);
                    let dst = output(fx);
                    // ld1{b,h,w,d} z0, p0/z, [x1]
                    let words = [0x8580_0000, 0xa400_a020 | (size * 0xa0_0000), 0xe580_4040];
                    let _ = rustle_arm_system_leaf(fx, &words, &[pg, ptr, dst], 0);
                }
                "st1" => {
                    let src = slot(fx, 0);
                    let pg = slot(fx, 1);
                    let ptr = codegen_operand(fx, &args[2].node).load_scalar(fx);
                    let words = [0x8580_4000, 0x8580_0020, 0xe400_e040 | (size * 0xa0_0000)];
                    let _ = rustle_arm_system_leaf(fx, &words, &[src, pg, ptr], 0);
                }
                "dup" => {
                    let arg = codegen_operand(fx, &args[0].node).load_scalar(fx);
                    let arg = match fx.bcx.func.dfg.value_type(arg) {
                        types::F32 => codegen_bitcast(fx, types::I32, arg),
                        types::F64 => codegen_bitcast(fx, types::I64, arg),
                        _ => arg,
                    };
                    let arg = if size < 3 { fx.bcx.ins().uextend(types::I64, arg) } else { arg };
                    let dst = output(fx);
                    let words = [0x0520_3800 | (size << 22), 0xe580_4020];
                    let _ = rustle_arm_system_leaf(fx, &words, &[arg, dst], 0);
                }
                "rev" => {
                    let a = slot(fx, 0);
                    let dst = output(fx);
                    let words = [0x8580_4000, 0x0538_3800 | (size << 22), 0xe580_4020];
                    let _ = rustle_arm_system_leaf(fx, &words, &[a, dst], 0);
                }
                "sqincp" | "uqincp" | "sqdecp" | "uqdecp" => {
                    let a = slot(fx, 0);
                    let pg = slot(fx, 1);
                    let dst = output(fx);
                    let opcode = match op {
                        "sqincp" => 0x2528_8000,
                        "uqincp" => 0x2529_8000,
                        "sqdecp" => 0x252a_8000,
                        "uqdecp" => 0x252b_8000,
                        _ => unreachable!(),
                    } | (size << 22);
                    let words = [0x8580_4000, 0x8580_0020, opcode, 0xe580_4040];
                    let _ = rustle_arm_system_leaf(fx, &words, &[a, pg, dst], 0);
                }
                "mla" | "mls" | "mad" | "msb" | "fmla" | "fmls" | "fmad" | "fmsb"
                | "fnmla" | "fnmls" | "fnmad" | "fnmsb" => {
                    let pg = slot(fx, 0);
                    let a = slot(fx, 1);
                    let b = slot(fx, 2);
                    let c = slot(fx, 3);
                    let dst = output(fx);
                    // Keep the first operand in Z0 for inactive lanes.
                    // Fused instructions retain single rounding and signed zero.
                    let opcode = match op {
                        "mla" => 0x0402_4020,
                        "mls" => 0x0402_6020,
                        "mad" => 0x0401_c040,
                        "msb" => 0x0401_e040,
                        "fmla" => 0x6522_0020,
                        "fmls" => 0x6522_2020,
                        "fmad" => 0x6522_8020,
                        "fmsb" => 0x6522_a020,
                        "fnmla" => 0x6522_4020,
                        "fnmls" => 0x6522_6020,
                        "fnmad" => 0x6522_c020,
                        "fnmsb" => 0x6522_e020,
                        _ => unreachable!(),
                    } | (size << 22);
                    let words = [0x8580_0000, 0x8580_4020, 0x8580_4041, 0x8580_4062, opcode, 0xe580_4080];
                    let _ = rustle_arm_system_leaf(fx, &words, &[pg, a, b, c, dst], 0);
                }
                "index" => {
                    let scalar = |fx: &mut FunctionCx<'_, '_, 'tcx>, i: usize| {
                        let x = codegen_operand(fx, &args[i].node).load_scalar(fx);
                        if size < 3 { fx.bcx.ins().uextend(types::I64, x) } else { x }
                    };
                    let base = scalar(fx, 0);
                    let step = scalar(fx, 1);
                    let dst = output(fx);
                    let words = [0x0421_4c00 | (size << 22), 0xe580_4040];
                    let _ = rustle_arm_system_leaf(fx, &words, &[base, step, dst], 0);
                }
                "compact" => {
                    let pg = slot(fx, 0);
                    let a = slot(fx, 1);
                    let dst = output(fx);
                    let words = [0x8580_0000, 0x8580_4020, 0x0521_8000 | (size << 22), 0xe580_4040];
                    let _ = rustle_arm_system_leaf(fx, &words, &[pg, a, dst], 0);
                }
                "ext" => {
                    let lanes = args[2].node.constant()
                        .and_then(|c| crate::constant::eval_mir_constant(fx, c).0.try_to_scalar_int())
                        .map(|v| v.to_uint(v.size()));
                    let Some(lanes) = lanes.filter(|&n| n <= (255 >> size)) else {
                        fx.tcx.dcx().span_fatal(args[2].span, "expected a constant SVE extract index in range");
                    };
                    // EXT encodes a byte displacement split into imm5 and imm3.
                    let bytes = (lanes as u32) << size;
                    let opcode = 0x0520_0020 | ((bytes >> 3) << 16) | ((bytes & 7) << 10);
                    let a = slot(fx, 0);
                    let b = slot(fx, 1);
                    let dst = output(fx);
                    let words = [0x8580_4000, 0x8580_4021, opcode, 0xe580_4040];
                    let _ = rustle_arm_system_leaf(fx, &words, &[a, b, dst], 0);
                }
                "sqadd" | "uqadd" | "sqsub" | "uqsub"
                | "zip1" | "zip2" | "uzp1" | "uzp2" | "trn1" | "trn2" | "tbl" => {
                    let a = slot(fx, 0);
                    let b = slot(fx, 1);
                    let dst = output(fx);
                    let opcode = match op {
                        "zip1" => 0x0521_6000,
                        "zip2" => 0x0521_6400,
                        "uzp1" => 0x0521_6800,
                        "uzp2" => 0x0521_6c00,
                        "trn1" => 0x0521_7000,
                        "trn2" => 0x0521_7400,
                        "tbl" => 0x0521_3000,
                        "sqadd" => 0x0421_1000,
                        "uqadd" => 0x0421_1400,
                        "sqsub" => 0x0421_1800,
                        "uqsub" => 0x0421_1c00,
                        _ => unreachable!(),
                    } | (size << 22);
                    let words = [0x8580_4000, 0x8580_4021, opcode, 0xe580_4040];
                    let _ = rustle_arm_system_leaf(fx, &words, &[a, b, dst], 0);
                }
                "fabs" | "fneg" | "fsqrt" | "abs" | "neg" | "cnt" | "clz" | "cls" | "not" | "rbit" => {
                    // stdarch orders these as (inactive, governing predicate, input).
                    let inactive = slot(fx, 0);
                    let pg = slot(fx, 1);
                    let src = slot(fx, 2);
                    let dst = output(fx);
                    let opcode = match op {
                        "abs" => 0x0416_a020,
                        "neg" => 0x0417_a020,
                        "cnt" => 0x041a_a020,
                        "clz" => 0x0419_a020,
                        "cls" => 0x0418_a020,
                        "not" => 0x041e_a020,
                        "rbit" => 0x0527_8020,
                        "fabs" => 0x041c_a020,
                        "fneg" => 0x041d_a020,
                        "fsqrt" => 0x650d_a020,
                        _ => unreachable!(),
                    } | (size << 22);
                    let words = [0x8580_0000, 0x8580_4020, 0x8580_4041, opcode, 0xe580_4060];
                    let _ = rustle_arm_system_leaf(fx, &words, &[pg, inactive, src, dst], 0);
                }
                "cmpeq" | "cmpne" | "cmpge" | "cmpgt" | "cmphs" | "cmphi"
                | "fcmpeq" | "fcmpne" | "fcmpge" | "fcmpgt" | "fcmpuo" => {
                    let pg = slot(fx, 0);
                    let a = slot(fx, 1);
                    let b = slot(fx, 2);
                    let dst = output(fx);
                    // cmpCC p0, p0/z, z0, z1
                    let opcode = match op {
                        "fcmpeq" => 0x6501_6000,
                        "fcmpne" => 0x6501_6010,
                        "fcmpge" => 0x6501_4000,
                        "fcmpgt" => 0x6501_4010,
                        "fcmpuo" => 0x6501_c000,
                        "cmpeq" => 0x2401_a000,
                        "cmpne" => 0x2401_a010,
                        "cmpge" => 0x2401_8000,
                        "cmpgt" => 0x2401_8010,
                        "cmphs" => 0x2401_0000,
                        "cmphi" => 0x2401_0010,
                        _ => unreachable!(),
                    } | (size << 22);
                    let words = [0x8580_0000, 0x8580_4020, 0x8580_4041, opcode, 0xe580_0060];
                    let _ = rustle_arm_system_leaf(fx, &words, &[pg, a, b, dst], 0);
                }
                "saddv" | "uaddv" | "smaxv" | "sminv" | "umaxv" | "uminv" |
                "orv" | "eorv" | "andv" => {
                    let pg = slot(fx, 0);
                    let a = slot(fx, 1);
                    // A 64-bit sum is modular for both signed and unsigned
                    // inputs. SADDV is only defined for narrowing the lane
                    // count while widening the element size.
                    let opcode = match op {
                        "saddv" if size < 3 => 0x0400_2000,
                        "saddv" | "uaddv" => 0x0401_2000,
                        "smaxv" => 0x0408_2000,
                        "umaxv" => 0x0409_2000,
                        "sminv" => 0x040a_2000,
                        "uminv" => 0x040b_2000,
                        "orv" => 0x0418_2000,
                        "eorv" => 0x0419_2000,
                        "andv" => 0x041a_2000,
                        _ => unreachable!(),
                    } | (size << 22);
                    let words = [0x8580_0000, 0x8580_4020, opcode, 0x9e66_0000];
                    let result = rustle_arm_system_leaf(fx, &words, &[pg, a], 1)[0];
                    let ty = fx.clif_type(ret.layout().ty).unwrap();
                    let result = if ty == types::I64 { result } else { fx.bcx.ins().ireduce(ty, result) };
                    ret.write_cvalue(fx, CValue::by_val(result, ret.layout()));
                }
                _ => {
                    let pg = slot(fx, 0);
                    let a = slot(fx, 1);
                    let b = slot(fx, 2);
                    let dst = output(fx);
                    // op z0, p0/m, z0, z1 keeps inactive lanes of a.
                    let opcode = match op {
                        "fadd" => 0x6500_8020,
                        "fsub" => 0x6501_8020,
                        "fmul" => 0x6502_8020,
                        "fdiv" => 0x650d_8020,
                        "fmin" => 0x6507_8020,
                        "fmax" => 0x6506_8020,
                        "fminnm" => 0x6505_8020,
                        "fmaxnm" => 0x6504_8020,
                        "splice" => 0x052c_8020,
                        "sabd" => 0x040c_0020,
                        "uabd" => 0x040d_0020,
                        "smulh" => 0x0412_0020,
                        "umulh" => 0x0413_0020,
                        "add" => 0x0400_0020,
                        "sub" => 0x0401_0020,
                        "mul" => 0x0410_0020,
                        "and" => 0x041a_0020,
                        "bic" => 0x041b_0020,
                        "lsl" => 0x0413_8020,
                        "lsr" => 0x0411_8020,
                        "asr" => 0x0410_8020,
                        "sdiv" => 0x0414_0020,
                        "udiv" => 0x0415_0020,
                        "sdivr" => 0x0416_0020,
                        "udivr" => 0x0417_0020,
                        "orr" => 0x0418_0020,
                        "eor" => 0x0419_0020,
                        "smax" => 0x0408_0020,
                        "umax" => 0x0409_0020,
                        "smin" => 0x040a_0020,
                        "umin" => 0x040b_0020,
                        _ => unreachable!(),
                    } | (size << 22);
                    let words = [0x8580_0000, 0x8580_4020, 0x8580_4041, opcode, 0xe580_4060];
                    let _ = rustle_arm_system_leaf(fx, &words, &[pg, a, b, dst], 0);
                }
            }
        }
