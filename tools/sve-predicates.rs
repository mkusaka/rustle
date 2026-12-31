 if fx.pointer_type == types::I64 => {
            // Only x registers cross a helper boundary. Predicate spills
            // use STR/LDR P, so the runtime VL determines the access size.
            let size: u32 = if intrinsic.contains("nxv2i1") { 3 }
                else if intrinsic.contains("nxv4i1") { 2 }
                else if intrinsic.contains("nxv8i1") { 1 } else { 0 };
            let size = size << 22;
            let pred = |fx: &mut FunctionCx<'_, '_, 'tcx>, index: usize| {
                let input = codegen_operand(fx, &args[index].node);
                let Some((ptr, None)) = input.try_to_ptr() else {
                    fx.tcx.dcx().fatal("Rustle requires an addressable SVE predicate");
                };
                ptr.rustle_sve_address(fx, input.layout().backend_repr)
            };
            let output = |fx: &mut FunctionCx<'_, '_, 'tcx>| {
                let Some(ptr) = ret.try_to_ptr() else {
                    fx.tcx.dcx().fatal("Rustle requires an addressable SVE result");
                };
                ptr.rustle_sve_address(fx, ret.layout().backend_repr)
            };
            let op = if intrinsic.starts_with("llvm.vector.reverse.") {
                "rev"
            } else {
                intrinsic.split('.').nth(3).unwrap()
            };
            let inputs = match op {
                "and" | "bic" | "eor" | "nand" | "nor" | "orn" | "orr" => 3,
                "brka" | "brkb" if intrinsic.contains(".z.") => 2,
                "brka" | "brkb" | "brkn" | "brkpa" | "brkpb" => 3,
                "ptrue" | "convert" | "wrffr" | "rdffr" | "dup" | "rev" => 1,
                _ => 2,
            };
            if args.len() != inputs {
                bug_on_incorrect_arg_count(intrinsic);
            }
            match op {
                "rev" => {
                    let src = pred(fx, 0);
                    let dst = output(fx);
                    let element: u32 = match intrinsic.rsplit('.').next().unwrap() {
                        "nxv16i1" => 0, "b16" => 1, "b32" => 2, "b64" => 3,
                        _ => unreachable!(),
                    };
                    let words = [0x8580_0000, 0x0534_4000 | (element << 22), 0xe580_0020];
                    let _ = rustle_arm_system_leaf(fx, &words, &[src, dst], 0);
                }
                "ptrue" => {
                    let pattern = args[0].node.constant()
                        .and_then(|c| crate::constant::eval_mir_constant(fx, c).0.try_to_scalar_int())
                        .map(|v| v.to_uint(v.size()));
                    let Some(pattern @ (0..=13 | 29..=31)) = pattern else {
                        fx.tcx.dcx().span_fatal(args[0].span, "expected a constant SVE predicate pattern");
                    };
                    let dst = output(fx);
                    let word = 0x2518_e000 | size | ((pattern as u32) << 5);
                    let _ = rustle_arm_system_leaf(fx, &[word, 0xe580_0000], &[dst], 0);
                }
                "and" | "bic" | "eor" | "nand" | "nor" | "orn" | "orr" => {
                    let pg = pred(fx, 0);
                    let a = pred(fx, 1);
                    let b = pred(fx, 2);
                    let dst = output(fx);
                    // op p0.b, p0/z, p1.b, p2.b
                    let word = match op {
                        "and" => 0x2502_4020,
                        "bic" => 0x2502_4030,
                        "eor" => 0x2502_4220,
                        "nand" => 0x2582_4230,
                        "nor" => 0x2582_4220,
                        "orn" => 0x2582_4030,
                        "orr" => 0x2582_4020,
                        _ => unreachable!(),
                    };
                    let words = [0x8580_0000, 0x8580_0021, 0x8580_0042, word, 0xe580_0060];
                    let _ = rustle_arm_system_leaf(fx, &words, &[pg, a, b, dst], 0);
                }
                "ptest" => {
                    let pg = pred(fx, 0);
                    let a = pred(fx, 1);
                    // Keep PTEST and CSET together to preserve NZCV.
                    let cset = match intrinsic.split('.').nth(4) {
                        Some("any") => 0x1a9f_07e0,   // ne
                        Some("first") => 0x1a9f_57e0, // mi
                        Some("last") => 0x1a9f_27e0,  // cc
                        _ => unreachable!(),
                    };
                    let words = [0x8580_0000, 0x8580_0021, 0x2550_c020, cset];
                    let result = rustle_arm_system_leaf(fx, &words, &[pg, a], 1)[0];
                    let result = fx.bcx.ins().ireduce(types::I8, result);
                    ret.write_cvalue(fx, CValue::by_val(result, ret.layout()));
                }
                "pfirst" | "pnext" => {
                    let pg = pred(fx, 0);
                    let a = pred(fx, 1);
                    let dst = output(fx);
                    // Both instructions update the second predicate in place.
                    let word = if op == "pfirst" { 0x2558_c001 } else { 0x2519_c401 | size };
                    let words = [0x8580_0000, 0x8580_0021, word, 0xe580_0041];
                    let _ = rustle_arm_system_leaf(fx, &words, &[pg, a, dst], 0);
                }
                "zip1" | "zip2" | "uzp1" | "uzp2" | "trn1" | "trn2" => {
                    let a = pred(fx, 0);
                    let b = pred(fx, 1);
                    let dst = output(fx);
                    let word = match op {
                        "zip1" => 0x0521_4000,
                        "zip2" => 0x0521_4400,
                        "uzp1" => 0x0521_4800,
                        "uzp2" => 0x0521_4c00,
                        "trn1" => 0x0521_5000,
                        "trn2" => 0x0521_5400,
                        _ => unreachable!(),
                    } | size;
                    let words = [0x8580_0000, 0x8580_0021, word, 0xe580_0040];
                    let _ = rustle_arm_system_leaf(fx, &words, &[a, b, dst], 0);
                }
                "dup" => {
                    let flag = codegen_operand(fx, &args[0].node).load_scalar(fx);
                    let flag = fx.bcx.ins().uextend(types::I64, flag);
                    let dst = output(fx);
                    // PFalse, skip PTrue on a zero argument, store P0.
                    let words = [0x2518_e400, 0x3400_0040, 0x2518_e3e0 | size, 0xe580_0020];
                    let _ = rustle_arm_system_leaf(fx, &words, &[flag, dst], 0);
                }
                "sqincp" | "sqdecp" | "uqincp" | "uqdecp" => {
                    let narrow = intrinsic.contains(".n32.");
                    let arg = codegen_operand(fx, &args[0].node).load_scalar(fx);
                    let arg = if narrow { fx.bcx.ins().uextend(types::I64, arg) } else { arg };
                    let pg = pred(fx, 1);
                    let opcode = match op {
                        "sqincp" => 0x2528_8800,
                        "uqincp" => 0x2529_8800,
                        "sqdecp" => 0x252a_8800,
                        "uqdecp" => 0x252b_8800,
                        _ => unreachable!(),
                    } | size | (u32::from(!narrow) << 10);
                    let result = rustle_arm_system_leaf(fx, &[0x8580_0020, opcode], &[arg, pg], 1)[0];
                    let result = if narrow { fx.bcx.ins().ireduce(types::I32, result) } else { result };
                    ret.write_cvalue(fx, CValue::by_val(result, ret.layout()));
                }
                "brka" | "brkb" if inputs == 2 => {
                    let pg = pred(fx, 0);
                    let a = pred(fx, 1);
                    let dst = output(fx);
                    let word = if op == "brka" { 0x2510_4020 } else { 0x2590_4020 };
                    let words = [0x8580_0000, 0x8580_0021, word, 0xe580_0040];
                    let _ = rustle_arm_system_leaf(fx, &words, &[pg, a, dst], 0);
                }
                "brka" | "brkb" | "brkn" | "brkpa" | "brkpb" => {
                    // Merging BRKA/BRKB take (inactive, pg, op). The
                    // propagation variants take (pg, op1, op2).
                    let a = pred(fx, 0);
                    let b = pred(fx, 1);
                    let c = pred(fx, 2);
                    let dst = output(fx);
                    let word = match op {
                        "brka" => 0x2510_4450,
                        "brkb" => 0x2590_4450,
                        "brkn" => 0x2518_4022,
                        "brkpa" => 0x2502_c020,
                        "brkpb" => 0x2502_c030,
                        _ => unreachable!(),
                    };
                    let store = if op == "brkn" { 0xe580_0062 } else { 0xe580_0060 };
                    let words = [0x8580_0000, 0x8580_0021, 0x8580_0042, word, store];
                    let _ = rustle_arm_system_leaf(fx, &words, &[a, b, c, dst], 0);
                }
                "cntp" => {
                    let a = pred(fx, 0);
                    let b = pred(fx, 1);
                    let code = [0x8580_0000, 0x8580_0021, 0x2520_8020 | size];
                    let count = rustle_arm_system_leaf(fx, &code, &[a, b], 1)[0];
                    ret.write_cvalue(fx, CValue::by_val(count, ret.layout()));
                }
                "convert" => {
                    // A narrower predicate has bits only at multiples of
                    // its element width. Clear all unused bits in svbool.
                    let src = pred(fx, 0);
                    let dst = output(fx);
                    let code = [0x8580_0000, 0x2518_e3e1 | size, 0x2501_4400, 0xe580_0020];
                    let _ = rustle_arm_system_leaf(fx, &code, &[src, dst], 0);
                }
                "wrffr" => {
                    let src = pred(fx, 0);
                    let _ = rustle_arm_system_leaf(fx, &[0x8580_0000, 0x2528_9000], &[src], 0);
                }
                "rdffr" => {
                    let src = pred(fx, 0);
                    let dst = output(fx);
                    let code = [0x8580_0000, 0x2518_f000, 0xe580_0020];
                    let _ = rustle_arm_system_leaf(fx, &code, &[src, dst], 0);
                }
                _ => {
                    let wide = intrinsic.ends_with(".i64");
                    let operand = |fx: &mut FunctionCx<'_, '_, 'tcx>, i: usize| {
                        let v = codegen_operand(fx, &args[i].node).load_scalar(fx);
                        if wide { v } else { fx.bcx.ins().uextend(types::I64, v) }
                    };
                    let a = operand(fx, 0);
                    let b = operand(fx, 1);
                    let dst = output(fx);
                    let word = match op {
                        "whilelo" => 0x2521_0c00,
                        "whilels" => 0x2521_0c10,
                        "whilelt" => 0x2521_0400,
                        "whilele" => 0x2521_0410,
                        _ => unreachable!(),
                    } | size | (u32::from(wide) << 12);
                    let _ = rustle_arm_system_leaf(fx, &[word, 0xe580_0040], &[a, b, dst], 0);
                }
            }
        }
