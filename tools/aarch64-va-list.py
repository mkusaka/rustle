"""Lower ELF, Windows and Darwin AArch64 VaList definitions and scalar va_arg reads."""
from pathlib import Path
import sys

root = Path(sys.argv[1]) / "src"


def inject(file, old, new):
    path = root / file
    text = path.read_text()
    if text.count(old) != 1:
        raise SystemExit("Unexpected AArch64 va_list anchor in " + file)
    path.write_text(text.replace(old, new))


# core::ffi uses the AAPCS64 stack/register-save layout on AArch64 ELF.
with (root / "lib.rs").open("a") as out:
    out.write("""
fn rustle_elf_aapcs64(target: &rustc_target::spec::Target) -> bool {
    target.arch == Arch::AArch64 && target.binary_format == rustc_target::spec::BinaryFormat::Elf
}
""")

# The AArch64 emitter does not support a zero-byte StructArgument. Its
# linkage frame puts x29 and x30 immediately below the incoming SP.
anchor = "    let preserve_frame_pointer = sess.target.arch == rustc_target::spec::Arch::X86_64"
inject("lib.rs", anchor, anchor + """
        || (sess.target.arch == Arch::AArch64 && (rustle_elf_aapcs64(&sess.target) || sess.target.is_like_darwin || sess.target.is_like_windows))""")

anchor = "fn prepare_va_list(fx: &mut FunctionCx<'_, '_, '_>) -> (usize, usize, bool) {"
inject("abi/mod.rs", anchor, anchor + """
    if fx.tcx.sess.target.arch == Arch::AArch64 && fx.fn_abi.conv == CanonAbi::C
        && fx.pointer_type == types::I64 && fx.tcx.sess.target.endian == rustc_abi::Endian::Little
        && (!crate::rustle_softfloat(fx.tcx.sess) || crate::rustle_scalar_softfloat(fx.tcx.sess))
        && (fx.tcx.sess.target.is_like_darwin || fx.tcx.sess.target.is_like_windows
            || crate::rustle_elf_aapcs64(&fx.tcx.sess.target))
    {
        if fx.tcx.sess.target.is_like_windows {
            // Count flattened GPR slots after float bitcasts and any
            // whole-record fillers. The indirect return lives in x8.
            // Scalar binary128 and short vector parameters share v0..v7,
            // independently of the integer save area. A spill before x7
            // is used would interrupt the sequence consumed by va_arg.
            let params = &fx.bcx.func.signature.params;
            let simd = params.iter().filter(|p| rustle_windows_simd_slot(p.value_type)).count();
            if simd != 0 && fx.fn_abi.args.iter().any(|arg| !rustle_va_supported(fx.tcx, arg, true)) {
                fx.tcx.dcx().span_fatal(fx.mir.span, "unsupported Windows ARM64 fixed parameter");
            }
            let words = rustle_windows_va_slots(params).unwrap_or_else(|| {
                fx.tcx.dcx().span_fatal(fx.mir.span, "unsupported Windows ARM64 fixed parameter")
            });
            let gp = words.min(8);
            if gp < 8 {
                fx.bcx.func.rustle_winarm64_va = true;
                fx.bcx.func.signature.params.extend((gp..8).map(|_| AbiParam::new(types::I64)));
            }
            return (gp, words - gp, false);
        }
        let (gp, fp, _) = rustle_aarch64_va_layout(fx);
        if !fx.tcx.sess.target.is_like_darwin {
            let sig = &mut fx.bcx.func.signature;
            sig.params.extend((gp..8).map(|_| AbiParam::new(types::I64)));
            sig.params.extend((fp..8).map(|_| AbiParam::new(types::I64X2)));
        }
        return (gp, fp, false);
    }""")
anchor = "    // SysV's save area contains six 8-byte GPR slots and eight 16-byte"
inject("abi/mod.rs", anchor, """
    if fx.tcx.sess.target.arch == Arch::AArch64 {
        let base = place.to_ptr().get_addr(fx);
        let flags = MemFlagsData::trusted();
        let frame = fx.bcx.ins().get_frame_pointer(types::I64);
        if fx.tcx.sess.target.is_like_windows {
            assert_eq!(place.layout().size.bytes(), 8);
            // With unused registers, the emitter reserves 64 bytes
            // between the saved FP/LR and first incoming stack argument.
            // Otherwise fp counts fixed parameters spilled in 8-byte slots.
            let offset = if gp < 8 { gp } else { fp };
            let cursor = fx.bcx.ins().iadd_imm_u(frame, 16 + (offset as i64) * 8);
            for i in 0..8 - gp {
                fx.bcx.ins().store(flags, params.next().unwrap(), cursor, (i * 8) as i32);
            }
            fx.bcx.ins().store(flags, cursor, base, 0);
            return;
        }
        let (_, _, stack) = rustle_aarch64_va_layout(fx);
        let cursor = fx.bcx.ins().iadd_imm_u(frame, 16 + stack);
        fx.bcx.ins().store(flags, cursor, base, 0);
        if fx.tcx.sess.target.is_like_darwin {
            assert_eq!(place.layout().size.bytes(), 8);
            return;
        }
        assert_eq!(place.layout().size.bytes(), 32);
        let area = fx.create_stack_slot(192, 16).get_addr(fx);
        for offset in (gp..8).map(|i| 8 * i).chain((fp..8).map(|i| 64 + 16 * i)) {
            fx.bcx.ins().store(flags, params.next().unwrap(), area, offset as i32);
        }
        for (i, used, end, size) in [(0, gp, 64, 8), (1, fp, 192, 16)] {
            let top = fx.bcx.ins().iadd_imm_u(area, end);
            let offs = fx.bcx.ins().iconst(types::I32, (used as i64 - 8) * size);
            fx.bcx.ins().store(flags, top, base, 8 + i * 8);
            fx.bcx.ins().store(flags, offs, base, 24 + i * 4);
        }
        return;
    }
""" + anchor)

with (root / "abi/mod.rs").open("a") as out:
    out.write("""

fn rustle_windows_simd_slot(ty: Type) -> bool {
    // Called after FloatBits has moved singles and doubles to GPRs.
    // Remaining F32 or F64 values are SIMD carriers.
    matches!(ty, types::F32 | types::F64 | types::F128 | types::F16X2)
        || (ty.is_vector() && matches!(ty.bytes(), 8 | 16))
}

// A spilled SIMD argument is safe once all integer slots are occupied:
// the unnamed suffix then starts on the stack, after the last named slot.
// Count the lowered signature so that bitcasts and whole-record
// fillers match those used by the caller. SkipV consumes a SIMD
// register, SkipWord consumes a GPR, and the indirect result uses x8.
// Receivers pass the fixed prefix to locate the first unnamed argument.
// Callers only check whether a spill precedes exhaustion of the GPRs.
fn rustle_windows_va_slots(params: &[AbiParam]) -> Option<usize> {
    let mut words = 0usize;
    let mut simd = 0;
    for p in params {
        if p.purpose == ArgumentPurpose::StructReturn {
            continue;
        }
        match p.value_type {
            types::I8 | types::I16 | types::I32 | types::I64 => words += 1,
            types::I128 => words = words.next_multiple_of(2) + 2,
            ty if rustle_windows_simd_slot(ty) => {
                simd += 1;
                if simd > 8 {
                    if words < 8 {
                        return None;
                    }
                    let n = if ty.bytes() == 16 { 2 } else { 1 };
                    words = words.next_multiple_of(n) + n;
                }
            }
            _ => return None,
        }
    }
    Some(words)
}

fn rustle_va_supported<'tcx>(
    tcx: TyCtxt<'tcx>,
    arg: &rustc_target::callconv::ArgAbi<'tcx, Ty<'tcx>>,
    fixed: bool,
) -> bool {
    // Padded byte triples use three independent integer slots on
    // AArch64. They do not count against the Windows SIMD bank.
    if tcx.sess.target.is_like_windows && x64_lanes(tcx, arg) == Some(3) {
        return fixed;
    }
    let apple_unnamed = !fixed && tcx.sess.target.is_like_darwin;
    let allow_vector = fixed || aarch64_elf_varargs(tcx);
    let allow_wide = (allow_vector || apple_unnamed) && !tcx.sess.target.is_like_windows;
    match arg.mode {
        PassMode::Direct(_) => arg.get_abi_param(tcx).iter().all(|p| {
            let ty = p.value_type;
            if !fixed && tcx.sess.target.is_like_darwin && ty == types::F128 {
                return matches!(arg.layout.backend_repr, BackendRepr::Scalar(_))
                    || binary128_lanes(arg.layout) == Some(1);
            }
            if tcx.sess.target.is_like_windows && ty == types::F128 {
                // A one-lane binary128 SIMD argument occupies a Q register
                // just like scalar binary128. Both must be named and fit.
                return fixed && (matches!(arg.layout.backend_repr, BackendRepr::Scalar(_))
                    || binary128_lanes(arg.layout) == Some(1))
                    && crate::rustle_aarch64_fp_abi(tcx.sess);
            }
            // Integer lanes narrower than a D register already use
            // the ordinary register packing of aarch64_lane.
            if tcx.sess.target.is_like_windows && ty == types::F64
                && aarch64_lane(tcx, arg).is_some()
            {
                return fixed;
            }
            let vector = ty.is_vector() || (tcx.sess.target.is_like_windows
                && matches!(arg.layout.backend_repr, BackendRepr::SimdVector { .. }));
            !vector || ((allow_vector || apple_unnamed)
                && (matches!(ty.bytes(), 8 | 16)
                    || (fixed && matches!(ty, types::F32 | types::F16X2)))
                && arg.layout.size.bytes() == u64::from(ty.bytes())
                && arg.layout.align.bytes() == u64::from(ty.bytes())
                && crate::rustle_aarch64_fp_abi(tcx.sess))
        }),
        PassMode::Ignore => true,
        PassMode::Cast { .. } | PassMode::Indirect { .. } => {
            let params = arg.get_abi_param(tcx);
            (params.len() <= 2 && params.iter().all(|p| p.value_type.is_int()))
                || (apple_unnamed && aarch64_darwin_record(tcx, arg, &params))
                || (allow_vector && matches!(arg.mode, PassMode::Cast { .. })
                    && (aarch64_quad_hfa(tcx, arg, &params, fixed) || aarch64_hva(tcx, arg, &params, fixed)))
                || (matches!(arg.mode, PassMode::Cast { .. })
                    && (aarch64_hfa_params(&params)
                        || (!tcx.sess.target.is_like_windows
                            && aarch64_half_hfa(tcx, arg, &params, fixed)))
                    && (arg.layout.align.bytes() <= 8
                        || (allow_wide && aarch64_aligned_record(tcx, arg, &params))))
        }
        _ => false,
    }
}

fn rustle_aarch64_va_layout(fx: &FunctionCx<'_, '_, '_>) -> (usize, usize, i64) {
    // AAPCS64 soft-float has no vector save bank. Counting it as
    // exhausted sets vr_offs to zero and avoids saving any Q registers.
    let soft = crate::rustle_scalar_softfloat(fx.tcx.sess);
    let (mut gp, mut fp, mut stack) = (0, if soft { 8 } else { 0 }, 0u64);
    for arg in fx.fn_abi.args.iter() {
        if !rustle_va_supported(fx.tcx, arg, true) {
            fx.tcx.dcx().span_fatal(fx.mir.span, "unsupported AArch64 variadic fixed argument");
        }
        let params = arg.get_abi_param(fx.tcx);
        let word = matches!(&arg.mode, PassMode::Cast { cast, .. }
            if cast.prefix.is_empty() && cast.rest.unit.size.bytes() == 8);
        if !soft && matches!(arg.mode, PassMode::Cast { .. })
            && params.first().is_some_and(|p| p.value_type.is_float() || p.value_type.is_vector())
        {
            // An HFA or HVA occupies consecutive vector registers or one contiguous
            // stack record. A failed register allocation exhausts the bank.
            if fp + params.len() <= 8 {
                fp += params.len();
            } else {
                fp = 8;
                let size = arg.layout.size.bytes();
                // ELF quad and 128-bit vector records start on a 16-byte
                // boundary even after an odd number of spilled integers.
                let width = u64::from(params[0].value_type.bytes());
                if fx.tcx.sess.target.is_like_darwin || width == 16 {
                    stack = stack.next_multiple_of(width) + size;
                } else {
                    stack += size.next_multiple_of(8);
                }
            }
            continue;
        }
        if params.len() == 2 && gp == 7 {
            gp = 8;
        }
        for arg in params {
            let ty = arg.value_type;
            if ty == types::I128 || (soft && ty == types::F128) {
                if !fx.tcx.sess.target.is_like_darwin {
                    gp += gp % 2;
                }
                if gp <= 6 {
                    gp += 2;
                } else {
                    gp = 8;
                    stack = stack.next_multiple_of(16) + 16;
                }
                continue;
            }
            let bank = match ty {
                ty if soft && ty.is_float() => &mut gp,
                types::F32 | types::F64 => &mut fp,
                ty if ty.is_vector() => &mut fp,
                types::F16 | types::F128 if crate::rustle_aarch64_fp_abi(fx.tcx.sess) => &mut fp,
                types::F16 | types::F128 if !fx.tcx.sess.target.is_like_darwin => &mut fp,
                types::I8 | types::I16 | types::I32 | types::I64 => &mut gp,
                _ => fx.tcx.dcx().span_fatal(fx.mir.span, "unsupported AArch64 variadic fixed type"),
            };
            if *bank < 8 {
                *bank += 1;
            } else {
                let width = u64::from(ty.bytes());
                let bytes = if fx.tcx.sess.target.is_like_darwin && !word { width } else { width.max(8) };
                stack = stack.next_multiple_of(bytes) + bytes;
            }
        }
    }
    (gp, fp, stack.next_multiple_of(8) as i64)
}
""")

path = root / "intrinsics/mod.rs"
old = path.read_text().split("        sym::va_arg => {", 1)[1].split("\n        }", 1)[0]
start, old_impl = old.split("            if fx.tcx.sess.target.arch != Arch::X86_64", 1)
inject("intrinsics/mod.rs", old, start + """
            let spec = &fx.tcx.sess.target;
            let soft = crate::rustle_scalar_softfloat(fx.tcx.sess);
            if matches!(spec.arch, Arch::AArch64 | Arch::RiscV64) && fx.pointer_type == types::I64
                && spec.endian == rustc_abi::Endian::Little && (!crate::rustle_softfloat(fx.tcx.sess) || soft)
                && (crate::rustle_elf_aapcs64(spec) || spec.is_like_darwin || spec.is_like_windows || spec.arch == Arch::RiscV64) {
                let ty = match ty {
                    Some(t @ (types::I32 | types::I64 | types::I128 | types::F64)) => t,
                    // LP64D and Darwin read unnamed quads from the same
                    // aligned slots as u128. ELF also uses the FP save area.
                    Some(types::F128) if spec.arch == Arch::RiscV64 || spec.is_like_darwin
                        || crate::rustle_elf_aapcs64(spec) => types::F128,
                    _ => fx.tcx.dcx().span_fatal(source_info.span, "unsupported AArch64 or RV64 va_arg type"),
                };
                let base = ap.load_scalar(fx);
                let flags = MemFlagsData::trusted();
                let stack = fx.bcx.ins().load(types::I64, flags, base, 0);
                let wide = ty.bytes() == 16;
                let aligned = if wide {
                    let rounded = fx.bcx.ins().iadd_imm_u(stack, 15);
                    fx.bcx.ins().band_imm_u(rounded, -16i64)
                } else { stack };
                let next = fx.bcx.ins().iadd_imm_u(aligned, if wide { 16 } else { 8 });
                let (address, next) = if crate::rustle_elf_aapcs64(spec) {
                    // Soft-float doubles consume one general-purpose slot.
                    // Quad values occupy an aligned pair just like u128.
                    let (top, field, stride) = if !soft && ty.is_float() { (16, 28, 16) } else { (8, 24, 8) };
                    let cursor = fx.bcx.ins().load(types::I32, flags, base, field);
                    let cursor = if ty == types::I128 || (soft && wide) {
                        let rounded = fx.bcx.ins().iadd_imm_u(cursor, 15);
                        fx.bcx.ins().band_imm_u(rounded, -16i64)
                    } else { cursor };
                    let stride = if wide { 16 } else { stride };
                    let limit = fx.bcx.ins().load(types::I64, flags, base, top);
                    let in_reg = fx.bcx.ins().icmp_imm_s(IntCC::SignedLessThan, cursor, 0);
                    let offset = fx.bcx.ins().sextend(types::I64, cursor);
                    let reg = fx.bcx.ins().iadd(limit, offset);
                    let advanced = fx.bcx.ins().iadd_imm_u(cursor, stride);
                    let advanced = fx.bcx.ins().select(in_reg, advanced, cursor);
                    fx.bcx.ins().store(flags, advanced, base, field);
                    (fx.bcx.ins().select(in_reg, reg, aligned), fx.bcx.ins().select(in_reg, stack, next))
                } else {
                    (aligned, next)
                };
                let value = fx.bcx.ins().load(ty, MemFlagsData::new().with_notrap(), address, 0);
                fx.bcx.ins().store(flags, next, base, 0);
                ret.write_cvalue(fx, CValue::by_val(value, ret.layout()));
            } else {
                if fx.tcx.sess.target.arch != Arch::X86_64""" + old_impl.replace("\n", "\n    ") + """
            }""")
