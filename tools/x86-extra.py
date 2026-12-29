"""Stage x86-64 tile, shared-read, key locker and extended-state instructions."""
from pathlib import Path
import sys

file = Path(sys.argv[1]) / "src/intrinsics/llvm_x86.rs"
src = file.read_text()
anchor = '        "llvm.x86.sse2.pause"'
if src.count(anchor) != 1:
    raise SystemExit("unexpected x86 intrinsic dispatch")
arms = "".join(Path(__file__).with_name(name).read_text()
               for name in ("amx.rs", "amx-internal.rs", "x86-kl.rs", "x86-maskmov.rs", "x86-blend.rs"))
src = src.replace(anchor, arms + r'''
        "llvm.x86.movrsqi" | "llvm.x86.movrshi" | "llvm.x86.movrssi"
        | "llvm.x86.movrsdi" | "llvm.x86.prefetchrs" => {
            intrinsic_args!(fx, args => (addr); intrinsic);
            // GNU as before MOVRS support still accepts the exact encodings.
            // The address is always in RAX and loads write DL/DX/EDX/RDX.
            let mut ops = vec![CInlineAsmOperand::In {
                reg: InlineAsmRegOrRegClass::Reg(InlineAsmReg::X86(X86InlineAsmReg::ax)),
                value: addr.load_scalar(fx),
            }];
            let bytes = match intrinsic {
                "llvm.x86.movrsqi" => ".byte 0x0f,0x38,0x8a,0x10",
                "llvm.x86.movrshi" => ".byte 0x66,0x0f,0x38,0x8b,0x10",
                "llvm.x86.movrssi" => ".byte 0x0f,0x38,0x8b,0x10",
                "llvm.x86.movrsdi" => ".byte 0x48,0x0f,0x38,0x8b,0x10",
                "llvm.x86.prefetchrs" => ".byte 0x0f,0x18,0x20", // prefetchrst2 [rax]
                _ => unreachable!(),
            };
            if intrinsic != "llvm.x86.prefetchrs" {
                ops.push(CInlineAsmOperand::Out {
                    reg: InlineAsmRegOrRegClass::Reg(InlineAsmReg::X86(X86InlineAsmReg::dx)),
                    late: true, place: Some(ret),
                });
            }
            codegen_inline_asm_inner(
                fx, &[InlineAsmTemplatePiece::String(bytes.into())],
                &ops, InlineAsmOptions::NOSTACK,
            );
        }
''' + anchor)
start = '        "llvm.x86.xsave" | "llvm.x86.xsave64"'
op = 'format!("{op} [rcx]").into()'
if src.count(start) != 1 or src.count(op, src.index(start)) < 1:
    raise SystemExit("unexpected XSAVE lowering")
pre, tail = src.split(start)
tail = tail.replace('            // Keep supervisor-only forms on the unsupported path.\n', '')
tail = tail.replace(op, 'if op == "xsetbv" { "xsetbv".into() } else { ' + op + ' }', 1)
file.write_text(pre + start + '''
        | "llvm.x86.xsaves" | "llvm.x86.xsaves64"
        | "llvm.x86.xrstors" | "llvm.x86.xrstors64"
        | "llvm.x86.xsetbv"''' + tail)

# The x86 carry/borrow input is a flag. ADC/SBB treat every nonzero byte
# as one, while the upstream helper adds or subtracts its full value.
src = file.read_text()
carry = "    let cb_in_as_int = fx.bcx.ins().uextend(clif_ty, cb_in);"
if src.count(carry) != 1:
    raise SystemExit("unexpected carry/borrow lowering")
src = src.replace(carry, "    let cb_in = fx.bcx.ins().icmp_imm_u(IntCC::NotEqual, cb_in, 0);\n" + carry)

# LDDQU and byte-scaled gathers do not promise natural source alignment.
load = """            // FIXME correctly handle unalignedness
            let val = CValue::by_ref(Pointer::new(ptr.load_scalar(fx)), ret.layout());
            ret.write_cvalue(fx, val);"""
gather = "load(lane_clif_ty, MemFlagsData::trusted(), lane_ptr, 0)"
if src.count(load) != 1 or src.count(gather) != 1:
    raise SystemExit("unexpected x86 unaligned load lowering")
src = src.replace(gather, "load(lane_clif_ty, MemFlagsData::new(), lane_ptr, 0)")
src = src.replace(load, """            let addr = ptr.load_scalar(fx);
            // Read the exact 16 or 32 bytes before writing the destination.
            // A typed vector copy would assume 16- or 32-byte source alignment.
            let tmp = CPlace::new_stack_slot(fx, ret.layout());
            for offset in (0..ret.layout().size.bytes()).step_by(8) {
                let word = fx.bcx.ins().load(types::I64, MemFlagsData::new(), addr, offset as i32);
                tmp.to_ptr().offset_i64(fx, offset.cast_signed())
                    .store(fx, word, MemFlagsData::trusted());
            }
            let value = tmp.to_cvalue(fx);
            ret.write_cvalue(fx, value);""")

# Keep the x86 intrinsic and the generic core hint on a common lowering.
end = '        // Used by is_x86_feature_detected!();'
bit_or = '                        mir::Rvalue::BinaryOp(mir::BinOp::BitOr, pair)'
if src.count(end) != 1 or src.count(bit_or) != 1:
    raise SystemExit("unexpected spin or prefetch lowering")
src = src.replace(bit_or, '''
                        // _mm_prefetch passes (STRATEGY >> 2) & 1 and STRATEGY & 3.
                        // Fold the shift only for a constant 3-bit strategy. Reading
                        // an arbitrary value via get() could discard its high bits.
                        mir::Rvalue::BinaryOp(mir::BinOp::Shr, pair) if get(&pair.1)? == 2 => {
                            let n = crate::constant::eval_mir_constant(fx, pair.0.constant()?).0.try_to_scalar_int()?;
                            let strategy = n.to_uint(n.size());
                            if strategy > 7 { return None; }
                            strategy as u8 >> 2
                        }
                        mir::Rvalue::BinaryOp(mir::BinOp::BitAnd, pair) => get(&pair.0)? & get(&pair.1)?,
''' + bit_or)
src = src[:src.index(anchor)] + '''        "llvm.x86.sse2.pause" | "llvm.x86.avx.vzeroupper" => {
            let op = if intrinsic == "llvm.x86.sse2.pause" { "pause" } else { "vzeroupper" };
            codegen_inline_asm_inner(
                fx, &[InlineAsmTemplatePiece::String(op.into())],
                &[], InlineAsmOptions::NOSTACK,
            );
        }
        // The prefetch crate and older coresimd use the unmangled name.
        "llvm.prefetch" | "llvm.prefetch.p0" => {
            let tcx = fx.tcx;
            let invalid = || -> ! {
                tcx.dcx().span_fatal(span, format!("invalid signature for {intrinsic}"))
            };
            let [address, intent, locality, cache] = args else { invalid() };
            let ptr_ty = fx.monomorphize(address.node.ty(fx.mir, fx.tcx));
            if !ptr_ty.is_any_ptr() || fx.layout_of(ptr_ty).size.bytes() != 8
                || !ret.layout().ty.is_unit() || target.is_none()
                || ![intent, locality, cache].iter().all(|arg| {
                    let ty = fx.monomorphize(arg.node.ty(fx.mir, fx.tcx));
                    ty == fx.tcx.types.i32 || ty == fx.tcx.types.u32
                })
            {
                invalid();
            }
            if control(fx, &cache.node) == Some(1)
                && let Some(locality) = control(fx, &locality.node)
            {
                let ptr = codegen_operand(fx, &address.node).load_scalar(fx);
                let write = control(fx, &intent.node) == Some(1);
                prefetch_data(fx, ptr, u32::from(locality), write);
            }
        }

''' + src[src.index(end):]
file.write_text(src + "\n" + Path(__file__).with_name("x86-hints.rs").read_text())
generic = file.with_name("llvm.rs")
src = generic.read_text()
anchor = 'if intrinsic.starts_with("llvm.x86") {'
if src.count(anchor) != 1:
    raise SystemExit("unexpected generic LLVM intrinsic dispatcher")
generic.write_text(src.replace(anchor, '''if intrinsic.starts_with("llvm.x86")
        || (matches!(intrinsic, "llvm.prefetch" | "llvm.prefetch.p0") && rustle_x64(fx))
    {'''))
dispatch = file.with_name("mod.rs")
src = dispatch.read_text()
anchor = "        sym::rotate_left => {"
if src.count(anchor) != 1 or "sym::prefetch_read_data" in src:
    raise SystemExit("unexpected core prefetch dispatch")
dispatch.write_text(src.replace(anchor, '''        sym::prefetch_read_data | sym::prefetch_write_data if rustle_x64(fx) => {
            intrinsic_args!(fx, args => (addr); intrinsic);
            if let ty::ConstKind::Value(locality) = generic_args[1].expect_const().kind() {
                let ptr = addr.load_scalar(fx);
                llvm_x86::prefetch_data(
                    fx, ptr, locality.to_leaf().to_u32(), intrinsic == sym::prefetch_write_data,
                );
            }
        }
''' + anchor))
