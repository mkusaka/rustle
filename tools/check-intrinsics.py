#!/usr/bin/env python3
"""Make missing LLVM intrinsic emulation a compile error in staged cg_clif."""
import argparse
import os
from pathlib import Path
import re
import runpy
import subprocess
import tempfile


def mulhi(root):
    path = root / "src/intrinsics/llvm_x86.rs"
    text = path.read_text()
    anchor = '        "llvm.x86.sse2.pause"'
    if text.count(anchor) != 1 or '"llvm.x86.sse2.pmulhu.w"' in text:
        raise SystemExit("Unexpected x86 mulhi implementation, check compiler revision")
    code = """
        "llvm.x86.sse2.pmulhu.w" | "llvm.x86.sse2.pmulh.w"
        | "llvm.x86.avx2.pmulhu.w" | "llvm.x86.avx2.pmulh.w"
        | "llvm.x86.avx512.pmulhu.w.512" | "llvm.x86.avx512.pmulh.w.512" => {
            intrinsic_args!(fx, args => (a, b); intrinsic);
            let unsigned = intrinsic.contains(".pmulhu.");
            simd_pair_for_each_lane(fx, a, b, ret, &|fx, _, _, x, y| {
                let (x, y) = if unsigned {
                    (fx.bcx.ins().uextend(types::I32, x), fx.bcx.ins().uextend(types::I32, y))
                } else {
                    (fx.bcx.ins().sextend(types::I32, x), fx.bcx.ins().sextend(types::I32, y))
                };
                let product = fx.bcx.ins().imul(x, y);
                let upper = fx.bcx.ins().ushr_imm_u(product, 16);
                fx.bcx.ins().ireduce(types::I16, upper)
            });
        }
"""
    path.write_text(text.replace(anchor, code + anchor))


def simd(root):
    path = root / "src/intrinsics/llvm_x86.rs"
    text = path.read_text()

    def replace(old, new):
        nonlocal text
        if text.count(old) != 1:
            raise SystemExit(f"Unexpected x86 SIMD implementation at {old}, check compiler revision")
        text = text.replace(old, new)

    anchor = '        "llvm.x86.sse2.pause"'
    # The 128/256-bit intrinsics are shared by functions with different
    # target features. Do not silently emit EVEX in an AVX-VNNI function.
    vnni = []
    for kind in ("b", "w"):
        for signs in ("ss", "su", "us", "uu"):
            isa = "avx512" if (kind, signs) in (("b", "us"), ("w", "ss")) else "avx2"
            for saturation in ("", "s"):
                for bits in (128, 256):
                    vnni.append(f'"llvm.x86.{isa}.vpdp{kind}{signs}d{saturation}.{bits}"')
    replace(anchor, "        " + "\n        | ".join(vnni) + r""" => {
            intrinsic_args!(fx, args => (src, a, b); intrinsic);
            let name = intrinsic.split('.').nth(3).unwrap().as_bytes();
            let group = if name[4] == b'b' { 4 } else { 2 };
            let signed_a = name[5] == b's';
            let signed_b = name[6] == b's';
            let saturate = name.ends_with(b"ds");
            let (lanes, _) = ret.layout().ty.simd_size_and_type(fx.tcx);
            let layout = fx.layout_of(fx.tcx.types.i32);
            // Widen before multiplying. In particular, two unsigned word
            // products plus the accumulator need more than 32 bits.
            let extend = |fx: &mut FunctionCx<'_, '_, '_>, x, signed| {
                if signed { fx.bcx.ins().sextend(types::I64, x) }
                else { fx.bcx.ins().uextend(types::I64, x) }
            };
            for lane in 0..lanes {
                let acc = src.value_lane(fx, lane).load_scalar(fx);
                let mut sum = extend(fx, acc, true);
                for i in 0..group {
                    let idx = group * lane + i;
                    let x = a.value_lane(fx, idx).load_scalar(fx);
                    let y = b.value_lane(fx, idx).load_scalar(fx);
                    let x = extend(fx, x, signed_a);
                    let y = extend(fx, y, signed_b);
                    let product = fx.bcx.ins().imul(x, y);
                    sum = fx.bcx.ins().iadd(sum, product);
                }
                if saturate {
                    let min = fx.bcx.ins().iconst(types::I64, i64::from(i32::MIN));
                    let max = fx.bcx.ins().iconst(types::I64, i64::from(i32::MAX));
                    sum = fx.bcx.ins().smax(sum, min);
                    sum = fx.bcx.ins().smin(sum, max);
                }
                let value = fx.bcx.ins().ireduce(types::I32, sum);
                ret.place_lane(fx, lane).write_cvalue(fx, CValue::by_val(value, layout));
            }
        }
""" + anchor)

    # The existing implementations already iterate the input lane count.
    replace('"llvm.x86.sse2.pavg.w" => {',
            '"llvm.x86.sse2.pavg.w" | "llvm.x86.avx2.pavg.b" | "llvm.x86.avx2.pavg.w" => {')
    replace('"llvm.x86.ssse3.pmul.hr.sw.128" => {',
            '"llvm.x86.ssse3.pmul.hr.sw.128" | "llvm.x86.avx2.pmul.hr.sw" => {')
    replace('"llvm.x86.avx2.permd" => {',
            '"llvm.x86.avx2.permd" | "llvm.x86.avx2.permps" => {')
    # VPERMD and VPERMPS use only the low three bits of each selector.
    index = "let index = idx.value_typed_lane(fx, fx.tcx.types.u32, j).load_scalar(fx);"
    replace(index, index + "\n                let index = fx.bcx.ins().band_imm_u(index, 7);")

    shared = [f'"llvm.x86.{isa}.{op}.{size}"'
              for isa in ("sse2", "avx2")
              for op in ("psll", "psrl", "psra")
              for size in ("wd" if op == "psra" else "wdq")]
    variable = [f'"llvm.x86.avx2.{op}.{size}{suffix}"'
                for suffix in ("", ".256")
                for op in ("psllv", "psrlv", "psrav")
                for size in ("d" if op == "psrav" else "dq")]
    start = '        "llvm.x86.sse2.psra.w" => {'
    end = '        "llvm.x86.sse2.psad.bw"'
    if any(name in text for name in shared + variable if name not in start):
        raise SystemExit("Unexpected x86 shift implementation, check compiler revision")
    code = """
        "llvm.x86.ssse3.psign.b.128" | "llvm.x86.ssse3.psign.w.128" | "llvm.x86.ssse3.psign.d.128"
        | "llvm.x86.avx2.psign.b" | "llvm.x86.avx2.psign.w" | "llvm.x86.avx2.psign.d" => {
            intrinsic_args!(fx, args => (a, b); intrinsic);
            simd_pair_for_each_lane(fx, a, b, ret, &|fx, _, _, x, sign| {
                let negative = fx.bcx.ins().icmp_imm_s(IntCC::SignedLessThan, sign, 0);
                let zero = fx.bcx.ins().icmp_imm_u(IntCC::Equal, sign, 0);
                let negated = fx.bcx.ins().ineg(x);
                let signed = fx.bcx.ins().select(negative, negated, x);
                fx.bcx.ins().select(zero, sign, signed)
            });
        }
        """ + "\n        | ".join(shared + variable) + """ => {
            intrinsic_args!(fx, args => (a, count); intrinsic);
            let shift = |fx: &mut FunctionCx<'_, '_, '_>, lane: Value, count: Value| {
                let ty = fx.bcx.func.dfg.value_type(lane);
                let count_ty = fx.bcx.func.dfg.value_type(count);
                let max = fx.bcx.ins().iconst(count_ty, i64::from(ty.bits() - 1));
                // CLIF masks counts. x86 instead fills with sign bits or zero.
                if intrinsic.contains(".psra") {
                    let saturated = fx.bcx.ins().umin(count, max);
                    return fx.bcx.ins().sshr(lane, saturated);
                }
                let large = fx.bcx.ins().icmp(IntCC::UnsignedGreaterThan, count, max);
                let shifted = if intrinsic.contains(".psll") {
                    fx.bcx.ins().ishl(lane, count)
                } else {
                    fx.bcx.ins().ushr(lane, count)
                };
                let zero = fx.bcx.ins().iconst(ty, 0);
                fx.bcx.ins().select(large, zero, shifted)
            };
            if intrinsic.contains("v.") { // psllv, psrlv and psrav
                simd_pair_for_each_lane(fx, a, count, ret, &|fx, _, _, x, c| shift(fx, x, c));
            } else {
                // Packed shifts read a single count from the low 64 bits.
                let c = count.force_stack(fx).0.load(fx, types::I64, MemFlagsData::trusted());
                simd_for_each_lane(fx, a, ret, &|fx, _, _, x| shift(fx, x, c));
            }
        }
"""
    replace(text[text.index(start):text.index(end)], code)
    # MIN/MAX choose the second operand on ties (including signed zero)
    # and unordered comparisons, unlike CLIF's fmin/fmax.
    start = '        "llvm.x86.sse.max.ps" => {'
    end = '        "llvm.x86.ssse3.pshuf.b.128"'
    replace(text[text.index(start):text.index(end)], "")

    entry = "\n    match intrinsic {"
    replace(entry, r"""
    // Unoptimized stdarch passes a temporary assigned IMM8 as i8.
    // Read only a unique constant definition. Truncate the unsigned
    // control to its low byte even when bit 7 is set.
    fn control<'tcx>(
        fx: &FunctionCx<'_, '_, 'tcx>, operand: &mir::Operand<'tcx>,
    ) -> Option<u8> {
        fn read<'tcx>(
            fx: &FunctionCx<'_, '_, 'tcx>, operand: &mir::Operand<'tcx>, depth: u8,
        ) -> Option<u8> {
            if let Some(c) = operand.constant() {
                let n = crate::constant::eval_mir_constant(fx, c).0.try_to_scalar_int()?;
                return Some(n.to_uint(n.size()) as u8);
            }
            let place = operand.place()?;
            if depth == 0 || !place.projection.is_empty() || place.local.index() <= fx.mir.arg_count {
                return None;
            }
            let mut value = None;
            for block in fx.mir.basic_blocks.iter() {
                for stmt in &block.statements {
                    let mir::StatementKind::Assign(assign) = &stmt.kind else { continue };
                    if let mir::Rvalue::Ref(_, _, borrowed) | mir::Rvalue::RawPtr(_, borrowed) = &assign.1
                        && borrowed.local == place.local
                    {
                        return None;
                    }
                    if assign.0 != place { continue; }
                    if value.is_some() { return None; }
                    let get = |op| read(fx, op, depth - 1);
                    value = Some(match &assign.1 {
                        mir::Rvalue::Cast(mir::CastKind::IntToInt, src, _)
                        | mir::Rvalue::Use(src, _) => get(src)?,
                        // The stdarch GETMANT wrappers combine two const
                        // parameters as SIGN << 2 | NORM in unoptimized MIR.
                        mir::Rvalue::BinaryOp(mir::BinOp::Shl, pair) if get(&pair.1)? == 2 => get(&pair.0)? << 2,
                        mir::Rvalue::BinaryOp(mir::BinOp::BitOr, pair) => get(&pair.0)? | get(&pair.1)?,
                        _ => return None,
                    });
                }
                match &block.terminator().kind {
                    mir::TerminatorKind::Call { destination, .. } if *destination == place => return None,
                    mir::TerminatorKind::InlineAsm { .. } => return None,
                    _ => {}
                }
            }
            value
        }
        read(fx, operand, 2)
    }
""" + entry)

    # Keep hardware rounding, NaN, signed zero, invalid-conversion sentinels
    # and approximate reciprocal behavior. Wide values use stack addresses:
    # Cranelift does not expose an ordinary 256-bit register here.
    operations = {
        "sse.movmsk.ps": "movmskps eax, xmm0",
        "sse2.movmsk.pd": "movmskpd eax, xmm0",
        "sse2.pmovmskb.128": "pmovmskb eax, xmm0",
        "avx.movmsk.ps.256": "vmovmskps eax, ymm0",
        "avx.movmsk.pd.256": "vmovmskpd eax, ymm0",
        "avx2.pmovmskb": "vpmovmskb eax, ymm0",
        "sse41.insertps": "insertps xmm0, xmm1",
        "sse41.dppd": "dppd xmm0, xmm1",
        "sse41.dpps": "dpps xmm0, xmm1",
        "avx.dp.ps.256": "vdpps ymm0, ymm0, ymm1",
        # Scalar conversions leave the other lanes of the first input intact.
        "sse.cvtsi2ss": "cvtsi2ss xmm0, edx",
        "sse.cvtsi642ss": "cvtsi2ss xmm0, rdx",
        "sse2.cvtsi2sd": "cvtsi2sd xmm0, edx",
        "sse2.cvtsi642sd": "cvtsi2sd xmm0, rdx",
        "sse2.cvtss2sd": "cvtss2sd xmm0, xmm1",
        "sse2.cvtsd2ss": "cvtsd2ss xmm0, xmm1",
        # These multiplies widen only the even dwords to full qword products.
        "sse2.pmulu.dq": "pmuludq xmm0, xmm1",
        "sse41.pmuldq": "pmuldq xmm0, xmm1",
        "avx2.pmulu.dq": "vpmuludq ymm0, ymm0, ymm1",
        "avx2.pmul.dq": "vpmuldq ymm0, ymm0, ymm1",
        # Packed conversions may change register width. In particular
        # VCVTPD2PS consumes all four doubles but produces only an XMM.
        "sse2.cvtdq2ps": "cvtdq2ps xmm0, xmm0",
        "sse2.cvtdq2pd": "cvtdq2pd xmm0, xmm0",
        "sse2.cvtps2pd": "cvtps2pd xmm0, xmm0",
        "sse2.cvtpd2ps": "cvtpd2ps xmm0, xmm0",
        "avx.cvtdq2.ps.256": "vcvtdq2ps ymm0, ymm0",
        "avx.cvtdq2.pd.256": "vcvtdq2pd ymm0, xmm0",
        "avx.cvt.ps2.pd.256": "vcvtps2pd ymm0, xmm0",
        "avx.cvt.pd2.ps.256": "vcvtpd2ps xmm0, ymm0",
    }
    for size in ("ss", "sd", "ps", "pd"):
        src = "xmm1" if size.startswith("s") else "xmm0"
        operations[f"sse41.round.{size}"] = f"round{size} xmm0, {src}"
    for size in ("ps", "pd"):
        operations[f"avx.round.{size}.256"] = f"vround{size} ymm0, ymm0"
    for op in ("rcp", "rsqrt"):
        for size in ("ss", "ps"):
            operations[f"sse.{op}.{size}"] = f"{op}{size} xmm0, xmm0"
        operations[f"avx.{op}.ps.256"] = f"v{op}ps ymm0, ymm0"
    for op in ("cvt", "cvtt"):
        operations[f"sse2.{op}pd2dq"] = f"{op}pd2dq xmm0, xmm0"
        for size, reg in (("ps", "ymm0"), ("pd", "xmm0")):
            operations[f"avx.{op}.{size}2dq.256"] = f"v{op}{size}2dq {reg}, ymm0"
        for prefix, size in (("sse", "ss"), ("sse2", "sd")):
            for suffix, reg in (("", "eax"), ("64", "rax")):
                operations[f"{prefix}.{op}{size}2si{suffix}"] = f"{op}{size}2si {reg}, xmm0"
    # The AVX-512 permute intrinsics pass the table before the selector.
    # VPERMT2 reads table A from the destination, unlike VPERMI2.
    for bits, reg in ((128, "xmm"), (256, "ymm"), (512, "zmm")):
        a, b, c = (reg + str(i) for i in range(3))

        def add(name, op):
            operations[f"avx512.{name}.{bits}"] = op

        for size in ("d", "q"):
            add(f"conflict.{size}", f"vpconflict{size} {a}, {a}")
        for size, suffix in (("qi", "b"), ("hi", "w"), ("d", "d"), ("q", "q"),
                             ("ps", "ps"), ("pd", "pd")):
            add(f"vpermi2var.{size}", f"vpermt2{suffix} {a}, {b}, {c}")
        for size, suffix in (("qi", "b"), ("hi", "w"), ("si", "d"), ("di", "q"),
                             ("sf", "ps"), ("df", "pd")):
            if bits == 512 or size in ("hi", "qi") or (bits == 256 and size in ("di", "df")):
                add(f"permvar.{size}", f"vperm{suffix} {a}, {b}, {a}")
        for shift in ("psll", "psrl", "psra"):
            for size in "wdq":
                if bits == 512 or (size == "q" and shift == "psra"):
                    add(f"{shift}.{size}", f"v{shift}{size} {a}, {a}, xmm1")
                if bits == 512 or size == "w" or (size == "q" and shift == "psra"):
                    add(f"{shift}v.{size}", f"v{shift}v{size} {a}, {a}, {b}")
        add("dbpsadbw", f"vdbpsadbw {a}, {a}, {b}")
        add("pmultishift.qb", f"vpmultishiftqb {a}, {a}, {b}")
        if bits == 512:
            for name in ("pmul.hr.sw", "pmaddw.d", "pmaddubs.w", "packssdw", "packsswb",
                         "packusdw", "packuswb", "pshuf.b", "psad.bw", "pavg.b", "pavg.w"):
                add(name, f"v{name.replace('.', '')} {a}, {a}, {b}")
            for size in ("ps", "pd"):
                add(f"vpermilvar.{size}", f"vpermil{size} {a}, {a}, {b}")
    controls = {}
    for op in ("rcp", "rsqrt"):
        for suffix in ("ss", "ps"):
            controls[f"sse.{op}.{suffix}"] = 'Packed("sse", 1, 4, 32, true)'
        controls[f"avx.{op}.ps.256"] = 'Packed("avx", 1, 8, 32, true)'
    # These "immediate" spellings also accept dynamic i32 counts.
    # The low 64 bits of XMM1 must contain the zero-extended count.
    for width, feature in ((128, "sse2"), (256, "avx2")):
        for suffix, bits in (("w", 16), ("d", 32), ("q", 64)):
            for shift in ("psll", "psrl", "psra"):
                if shift == "psra" and bits == 64:
                    continue
                name = f"{feature}.{shift}i.{suffix}"
                if width == 128:
                    operations[name] = f"movd xmm1, edx; {shift}{suffix} xmm0, xmm1"
                else:
                    operations[name] = f"vmovd xmm1, edx; v{shift}{suffix} ymm0, ymm0, xmm1"
                controls[name] = f'Shift("{feature}", {width // bits}, {bits})'
    # Generic comparisons lose the distinction between quiet and signaling NaNs.
    for size in ("ss", "sd", "ps", "pd"):
        isa = "sse" if size.endswith("s") else "sse2"
        bits = 32 if isa == "sse" else 64
        for op in ("min", "max"):
            controls[f"{isa}.{op}.{size}"] = f'Packed("{isa}", 2, {128 // bits}, {bits}, true)'
            operations[f"{isa}.{op}.{size}"] = f"{op}{size} xmm0, xmm1"
            if size.startswith("p"):
                operations[f"avx.{op}.{size}.256"] = f"v{op}{size} ymm0, ymm0, ymm1"
                controls[f"avx.{op}.{size}.256"] = f'Packed("avx", 2, {256 // bits}, {bits}, true)'
        name = f"{isa}.cmp.{size}"
        operations[name] = f"cmp{size}"
        controls[name] = "Compare"
        if size.startswith("p"):
            name = f"avx.cmp.{size}.256"
            operations[name] = f"vcmp{size} ymm0, ymm0, ymm1"
            controls[name] = "Byte"
            continue

        # COMI raises invalid on quiet NaNs, UCOMI only on signaling NaNs.
        # Both set ZF, PF and CF on unordered operands. Account for PF when
        # producing Rust's integer result (only != is true for unordered).
        for op, test in (
            ("eq", "sete al; setnp dl; and al, dl"),
            ("lt", "setb al; setnp dl; and al, dl"),
            ("le", "setbe al; setnp dl; and al, dl"),
            ("gt", "seta al"),
            ("ge", "setae al"),
            ("neq", "setne al; setp dl; or al, dl"),
        ):
            for kind in ("comi", "ucomi"):
                operations[f"{isa}.{kind}{op}.{size}"] = (
                    f"{kind}{size} xmm0, xmm1; {test}; movzx eax, al")

    # EVEX instructions encode a rounding override or suppression of
    # exceptions in the prefix, not as a trailing immediate byte.
    for size in ("ps", "pd"):
        for op in ("add", "sub", "mul", "div", "min", "max", "sqrt", "vfmadd", "vfmaddsub"):
            name = f"avx512.{op}.{size}.512"
            if op.startswith("vfm"):
                instruction = f"{op}213{size} zmm0, zmm1, zmm2"
            elif op == "sqrt":
                instruction = f"vsqrt{size} zmm0, zmm0"
            else:
                instruction = f"v{op}{size} zmm0, zmm0, zmm1"
            operations[name] = instruction
            controls[name] = "Sae" if op in ("min", "max") else "Round"
    for prefix, modifier in (("s", ""), ("u", "u")):
        for n, bits, to, dst, src in (
                (16, 32, 32, "zmm", "zmm"),
                (2, 64, 64, "xmm", "xmm"), (4, 64, 64, "ymm", "ymm"),
                (8, 64, 64, "zmm", "zmm"), (4, 64, 32, "xmm", "ymm"),
                (8, 64, 32, "ymm", "zmm")):
            name = f"avx512.{prefix}itofp.round.v{n}f{to}.v{n}i{bits}"
            op = ("dq" if bits == 32 else "qq") + ("2ps" if to == 32 else "2pd")
            operations[name] = f"vcvt{modifier}{op} {dst}0, {src}0"
            controls[name] = "Round" if src == "zmm" else "Current"
    for bits, reg in ((128, "xmm"), (256, "ymm"), (512, "zmm")):
        for name in ("vpdpwssd", "vpdpwssds", "vpdpbusd", "vpdpbusds", "vpmadd52l.uq", "vpmadd52h.uq"):
            if bits != 512 and name.startswith("vpdp"):
                continue
            operations[f"avx512.{name}.{bits}"] = f"{name.replace('.', '')} {reg}0, {reg}1, {reg}2"
    for bits, reg, half in ((128, "xmm", None), (256, "ymm", "xmm"), (512, "zmm", "ymm")):
        for size in ("d", "q"):
            name = f"avx512.pternlog.{size}.{bits}"
            operations[name] = f"vpternlog{size} {reg}0, {reg}1, {reg}2"
            controls[name] = "Byte"
        for op in ("cvtne2ps2bf16", "dpbf16ps"):
            src = 0 if op == "cvtne2ps2bf16" else 1
            operations[f"avx512bf16.{op}.{bits}"] = f"v{op} {reg}0, {reg}{src}, {reg}{src+1}"
        if half:
            operations[f"avx512bf16.cvtneps2bf16.{bits}"] = f"vcvtneps2bf16 {half}0, {reg}0"
    for bits, reg in ((128, "xmm"), (256, "ymm"), (512, "zmm")):
        for op in ("vgf2p8mulb", "vgf2p8affineqb", "vgf2p8affineinvqb"):
            name = f"{op}.{bits}"
            # The 128-bit stdarch entry requires GFNI but not AVX.
            operations[name] = (f"{op[1:]} xmm0, xmm1" if bits == 128 else
                                f"{op} {reg}0, {reg}0, {reg}1")
            if "affine" in op:
                controls[name] = "Byte"
        if bits > 128:
            for op in ("aesenc", "aesenclast", "aesdec", "aesdeclast"):
                operations[f"aesni.{op}.{bits}"] = f"v{op} {reg}0, {reg}0, {reg}1"
    # Masked register operations use the old destination (argument 1)
    # to preserve disabled lanes, including the tail of a compression.
    for bits, reg in ((128, "xmm"), (256, "ymm"), (512, "zmm")):
        for width in ("ps", "pd", "d", "q", "w", "b"):
            prefix = "v" if width.startswith("p") else "vp"
            for op in ("compress", "expand"):
                name = f"avx512.mask.{op}.{width}.{bits}"
                operations[name] = f"{prefix}{op}{width} {reg}1{{k1}}, {reg}0"
                controls[name] = "Mask"
        for size in ("ps", "pd"):
            for op in ("rcp14", "rsqrt14"):
                name = f"avx512.{op}.{size}.{bits}"
                operations[name] = f"v{op}{size} {reg}1{{k1}}, {reg}0"
                controls[name] = "Mask"
    name = "avx512bf16.mask.cvtneps2bf16.128"
    operations[name] = "vcvtneps2bf16 xmm1{k1}, xmm0"
    controls[name] = "Mask"
    for bits, reg in ((128, "xmm"), (256, "ymm"), (512, "zmm")):
        for width in ("ps", "pd", "d", "q", "w", "b"):
            prefix = "v" if width.startswith("p") else "vp"
            name = f"avx512.mask.compress.store.{width}.{bits}"
            operations[name] = f"{prefix}compress{width} [rax]{{k1}}, {reg}1"
            controls[name] = "Store"
            name = f"avx512.mask.expand.load.{width}.{bits}"
            operations[name] = f"{prefix}expand{width} {reg}1{{k1}}, [rax]"
            controls[name] = "Load"
        for width in ("dw", "db", "qw", "qb", "qd", "wb"):
            for op in ("pmov", "pmovs", "pmovus"):
                if width == "wb" and (op == "pmov" or bits != 512):
                    continue
                name = f"avx512.mask.{op}.{width}.mem.{bits}"
                operations[name] = f"v{op}{width} [rax]{{k1}}, {reg}1"
                controls[name] = "Store"
    for bits, reg in ((128, "xmm"), (256, "ymm"), (512, "zmm")):
        half = "ymm" if bits == 512 else "xmm"
        for width in ("dw", "db", "qw", "qb", "qd", "wb"):
            target = half if width in ("dw", "qd") else "xmm"
            for op in ("pmov", "pmovs", "pmovus"):
                if width == "wb" and (bits != 128 or op == "pmov"):
                    continue
                # Most truncating moves use ordinary SIMD casts. stdarch
                # needs these intrinsics only for results below 128 bits.
                if op == "pmov" and (width in ("dw", "qd") and bits >= 256
                                     or width in ("db", "qw") and bits == 512):
                    continue
                name = f"avx512.mask.{op}.{width}.{bits}"
                operations[name] = f"v{op}{width} {target}1{{k1}}, {reg}0"
                controls[name] = "Mask"
        for width in ("ps", "pd"):
            name = f"avx512.mask.getexp.{width}.{bits}"
            operations[name] = f"vgetexp{width} {reg}1{{k1}}, {reg}0"
            controls[name] = "MaskSae" if bits == 512 else "Mask"
            for trunc in ("cvt", "cvtt"):
                for dest in ("dq", "udq", "qq", "uqq"):
                    if dest == "dq" and bits != 512 and (width == "ps" or bits == 256):
                        continue
                    source = half if width == "ps" and dest.endswith("qq") else reg
                    target = half if width == "pd" and dest.endswith("dq") else reg
                    name = f"avx512.mask.{trunc}{width}2{dest}.{bits}"
                    operations[name] = f"v{trunc}{width}2{dest} {target}1{{k1}}, {source}0"
                    mode = "MaskSae" if trunc == "cvtt" else "MaskRound"
                    controls[name] = mode if bits == 512 else "Mask"
    for op, src, dst, mode in (
            ("cvtpd2ps", "xmm", "xmm", "Mask"),
            ("cvtpd2ps.512", "zmm", "ymm", "MaskRound"),
            ("cvtps2pd.512", "ymm", "zmm", "MaskSae"),
            ("cvtqq2ps.128", "xmm", "xmm", "Mask"),
            ("cvtuqq2ps.128", "xmm", "xmm", "Mask")):
        name = f"avx512.mask.{op}"
        operations[name] = f"v{op.split('.')[0]} {dst}1{{k1}}, {src}0"
        controls[name] = mode
    operations.update({
        "vsha512msg1": "vsha512msg1 ymm0, xmm1",
        "vsha512msg2": "vsha512msg2 ymm0, ymm1",
        "vsha512rnds2": "vsha512rnds2 ymm0, ymm1, xmm2",
        "vsm3msg1": "vsm3msg1 xmm0, xmm1, xmm2",
        "vsm3msg2": "vsm3msg2 xmm0, xmm1, xmm2",
        "vsm3rnds2": "vsm3rnds2 xmm0, xmm1, xmm2",
    })
    controls["vsm3rnds2"] = "Byte"
    for op in ("vsm4key4", "vsm4rnds4"):
        for bits, reg in ((128, "xmm"), (256, "ymm")):
            operations[f"{op}{bits}"] = f"{op} {reg}0, {reg}0, {reg}1"
    # The legacy scalar forms retain the first input's high lanes.
    # SQRTSD has one vector operand here, unlike stdarch's _mm_sqrt_sd.
    for feature, scalar, packed, bits in (("sse", "ss", "ps", 32), ("sse2", "sd", "pd", 64)):
        for op in ("add", "sub", "mul", "div"):
            name = f"{feature}.{op}.{scalar}"
            operations[name] = f"{op}{scalar} xmm0, xmm1"
            controls[name] = f'Packed("{feature}", 2, {128 // bits}, {bits}, true)'
        for suffix in (scalar, packed):
            name = f"{feature}.sqrt.{suffix}"
            operations[name] = f"sqrt{suffix} xmm0, xmm0"
            controls[name] = f'Packed("{feature}", 1, {128 // bits}, {bits}, true)'
        name = f"avx.sqrt.{packed}.256"
        operations[name] = f"vsqrt{packed} ymm0, ymm0"
        controls[name] = f'Packed("avx", 1, {256 // bits}, {bits}, true)'

    # Older stdarch bindings use direct packed arithmetic intrinsics.
    # Keep the ISA and exact lane shape beside each fixed-width instruction.
    # The SSSE3 names without .128 refer to MMX, not XMM registers.
    for width, fp, integer in ((128, "sse3", "ssse3"), (256, "avx", "avx2")):
        def packed_binary(feature, suffix, mnemonic, bits, floating):
            name = f"{feature.replace('.', '')}.{suffix}"
            if width == 128:
                operations[name] = f"{mnemonic} xmm0, xmm1"
            else:
                operations[name] = f"v{mnemonic} ymm0, ymm0, ymm1"
            controls[name] = f'Packed("{feature}", 2, {width // bits}, {bits}, {floating})'

        for op in ("padds", "paddus", "psubs", "psubus"):
            isa = "sse2" if width == 128 else "avx2"
            for suffix, bits in (("b", 8), ("w", 16)):
                packed_binary(isa, f"{op}.{suffix}", op + suffix, bits, "false")

        # SSE4.1 fills the signedness/width combinations missing in SSE2.
        # Its older LLVM names omit the dot before the lane width.
        for op in ("pmin", "pmax"):
            for sign in ("s", "u"):
                for suffix, bits in (("b", 8), ("w", 16), ("d", 32)):
                    mnemonic = op + sign + suffix
                    if width == 128 and sign + suffix not in ("ub", "sw"):
                        packed_binary("sse4.1", mnemonic, mnemonic, bits, "false")
                    else:
                        isa = "sse2" if width == 128 else "avx2"
                        packed_binary(isa, f"{op}{sign}.{suffix}", mnemonic, bits, "false")

        for op in ("hadd", "hsub", "addsub"):
            for suffix, bits in (("ps", 32), ("pd", 64)):
                name = f"{op}.{suffix}" + (".256" if width == 256 else "")
                packed_binary(fp, name, op + suffix, bits, "true")
        # VFMADDSUB213 computes (a * b) - c on even lanes and
        # (a * b) + c on odd lanes, rounding once for either result.
        reg = "xmm" if width == 128 else "ymm"
        for suffix, bits in (("ps", 32), ("pd", 64)):
            name = f"fma.vfmaddsub.{suffix}" + (".256" if width == 256 else "")
            operations[name] = f"vfmaddsub213{suffix} {reg}0, {reg}1, {reg}2"
            controls[name] = f'Packed("fma", 3, {width // bits}, {bits}, true)'

        for op in ("phadd", "phsub"):
            for suffix, bits in (("w", 16), ("sw", 16), ("d", 32)):
                name = f"{op}.{suffix}" + (".128" if width == 128 else "")
                packed_binary(integer, name, op + suffix, bits, "false")
    if any(f'"llvm.x86.{name}"' in text for name in operations):
        raise SystemExit("Unexpected hardware SIMD lowering, check compiler revision")
    arms = []
    for name, op in operations.items():
        byte = (name in ("sse41.insertps", "sse41.dpps", "sse41.dppd", "avx.dp.ps.256")
                or name.startswith(("sse41.round.", "avx.round.", "avx512.dbpsadbw.")))
        mode = controls.get(name, "Byte" if byte else "Plain")
        arms.append(f'        "llvm.x86.{name}" => ("{op}", Mode::{mode}),')
    replace(entry, r"""
    #[derive(Clone, Copy)]
    enum Mode {
        Plain, Mask, MaskRound, MaskSae, Load, Store, Byte, Compare, Current, Sae, Round,
        // Feature, argument count, lanes, lane bits, floating point.
        Packed(&'static str, usize, u64, u64, bool),
        Shift(&'static str, u64, u64),
    }
    let (op, mode) = match intrinsic {
""" + "\n".join(arms) + r"""
        _ => ("", Mode::Plain),
    };
    if !op.is_empty() {
        use X86InlineAsmReg as Reg;
        // Direct llvm-intrinsic declarations have no stdarch signature
        // guarantee. Validate the shapes before emitting fixed-width loads.
        let int32 = |ty| ty == fx.tcx.types.i32 || ty == fx.tcx.types.u32;
        let floats = |ty: Ty<'tcx>| ty.is_simd() &&
            ty.simd_size_and_type(fx.tcx) == (4, fx.tcx.types.f32);
        let doubles = |ty: Ty<'tcx>| ty.is_simd() &&
            ty.simd_size_and_type(fx.tcx) == (2, fx.tcx.types.f64);
        let wide_floats = |ty: Ty<'tcx>| ty.is_simd() &&
            ty.simd_size_and_type(fx.tcx) == (8, fx.tcx.types.f32);
        let wide_doubles = |ty: Ty<'tcx>| ty.is_simd() &&
            ty.simd_size_and_type(fx.tcx) == (4, fx.tcx.types.f64);
        let dwords = |ty: Ty<'tcx>, lanes| ty.is_simd() && {
            let (len, elem) = ty.simd_size_and_type(fx.tcx);
            len == lanes && int32(elem)
        };
        let qwords = |ty: Ty<'tcx>, lanes| ty.is_simd() && {
            let (len, elem) = ty.simd_size_and_type(fx.tcx);
            len == lanes && (elem == fx.tcx.types.i64 || elem == fx.tcx.types.u64)
        };
        let bytes = |ty: Ty<'tcx>, lanes| ty.is_simd() && {
            let (len, elem) = ty.simd_size_and_type(fx.tcx);
            len == lanes && (elem == fx.tcx.types.i8 || elem == fx.tcx.types.u8)
        };
        let scalar_int = match intrinsic {
            "llvm.x86.sse.cvtsi2ss" | "llvm.x86.sse2.cvtsi2sd" => 32,
            "llvm.x86.sse.cvtsi642ss" | "llvm.x86.sse2.cvtsi642sd" => 64,
            _ => 0,
        };
        let arg = |i: usize| fx.monomorphize(args[i].node.ty(fx.mir, fx.tcx));
        let result = ret.layout().ty;
        let byte = |ty| ty == fx.tcx.types.i8 || ty == fx.tcx.types.u8;
        let valid = match intrinsic {
            "llvm.x86.sse.cmp.ss" | "llvm.x86.sse.cmp.ps" | "llvm.x86.sse41.dpps" =>
                args.len() == 3 && floats(arg(0)) && floats(arg(1)) && byte(arg(2)) && floats(result),
            "llvm.x86.sse2.cmp.sd" | "llvm.x86.sse2.cmp.pd" | "llvm.x86.sse41.dppd" =>
                args.len() == 3 && doubles(arg(0)) && doubles(arg(1)) && byte(arg(2)) && doubles(result),
            "llvm.x86.avx.cmp.ps.256" | "llvm.x86.avx.dp.ps.256" =>
                args.len() == 3 && wide_floats(arg(0)) && wide_floats(arg(1))
                    && byte(arg(2)) && wide_floats(result),
            "llvm.x86.avx.cmp.pd.256" =>
                args.len() == 3 && wide_doubles(arg(0)) && wide_doubles(arg(1))
                    && byte(arg(2)) && wide_doubles(result),
            name if name.starts_with("llvm.x86.sse.comi") || name.starts_with("llvm.x86.sse.ucomi") =>
                args.len() == 2 && floats(arg(0)) && floats(arg(1)) && int32(result),
            name if name.starts_with("llvm.x86.sse2.comi") || name.starts_with("llvm.x86.sse2.ucomi") =>
                args.len() == 2 && doubles(arg(0)) && doubles(arg(1)) && int32(result),
            "llvm.x86.sse.movmsk.ps" =>
                args.len() == 1 && floats(arg(0)) && int32(result),
            "llvm.x86.sse2.movmsk.pd" =>
                args.len() == 1 && doubles(arg(0)) && int32(result),
            "llvm.x86.sse2.pmovmskb.128" =>
                args.len() == 1 && bytes(arg(0), 16) && int32(result),
            "llvm.x86.avx.movmsk.ps.256" =>
                args.len() == 1 && wide_floats(arg(0)) && int32(result),
            "llvm.x86.avx.movmsk.pd.256" =>
                args.len() == 1 && wide_doubles(arg(0)) && int32(result),
            _ if scalar_int != 0 => {
                args.len() == 2 && (if intrinsic.ends_with("ss") {
                    floats(arg(0)) && floats(result)
                } else {
                    doubles(arg(0)) && doubles(result)
                })
                    && (if scalar_int == 32 { int32(arg(1)) } else {
                        arg(1) == fx.tcx.types.i64 || arg(1) == fx.tcx.types.u64
                    })
            }
            "llvm.x86.sse2.cvtss2sd" =>
                args.len() == 2 && doubles(arg(0)) && floats(arg(1)) && doubles(result),
            "llvm.x86.sse2.cvtsd2ss" =>
                args.len() == 2 && floats(arg(0)) && doubles(arg(1)) && floats(result),
            "llvm.x86.sse41.round.ss" =>
                args.len() == 3 && floats(arg(0)) && floats(arg(1)) && int32(arg(2)) && floats(result),
            "llvm.x86.sse41.round.sd" =>
                args.len() == 3 && doubles(arg(0)) && doubles(arg(1)) && int32(arg(2)) && doubles(result),
            "llvm.x86.sse41.round.ps" =>
                args.len() == 2 && floats(arg(0)) && int32(arg(1)) && floats(result),
            "llvm.x86.sse41.round.pd" =>
                args.len() == 2 && doubles(arg(0)) && int32(arg(1)) && doubles(result),
            "llvm.x86.avx.round.ps.256" =>
                args.len() == 2 && wide_floats(arg(0)) && int32(arg(1)) && wide_floats(result),
            "llvm.x86.avx.round.pd.256" =>
                args.len() == 2 && wide_doubles(arg(0)) && int32(arg(1)) && wide_doubles(result),
            "llvm.x86.sse2.pmulu.dq" | "llvm.x86.sse41.pmuldq" =>
                args.len() == 2 && dwords(arg(0), 4) && dwords(arg(1), 4) && qwords(result, 2),
            "llvm.x86.avx2.pmulu.dq" | "llvm.x86.avx2.pmul.dq" =>
                args.len() == 2 && dwords(arg(0), 8) && dwords(arg(1), 8) && qwords(result, 4),
            "llvm.x86.sse2.cvtdq2ps" =>
                args.len() == 1 && dwords(arg(0), 4) && floats(result),
            "llvm.x86.sse2.cvtdq2pd" =>
                args.len() == 1 && dwords(arg(0), 4) && doubles(result),
            "llvm.x86.sse2.cvtps2pd" =>
                args.len() == 1 && floats(arg(0)) && doubles(result),
            "llvm.x86.sse2.cvtpd2ps" =>
                args.len() == 1 && doubles(arg(0)) && floats(result),
            "llvm.x86.avx.cvtdq2.ps.256" =>
                args.len() == 1 && dwords(arg(0), 8) && wide_floats(result),
            "llvm.x86.avx.cvtdq2.pd.256" =>
                args.len() == 1 && dwords(arg(0), 4) && wide_doubles(result),
            "llvm.x86.avx.cvt.ps2.pd.256" =>
                args.len() == 1 && floats(arg(0)) && wide_doubles(result),
            "llvm.x86.avx.cvt.pd2.ps.256" =>
                args.len() == 1 && wide_doubles(arg(0)) && floats(result),
            "llvm.x86.avx2.pmovmskb" =>
                args.len() == 1 && bytes(arg(0), 32) && int32(result),
            _ => match mode {
                Mode::Shift(_, lanes, bits) => {
                    let fits = |ty: Ty<'tcx>| ty.is_simd() && {
                        let (n, elem) = ty.simd_size_and_type(fx.tcx);
                        n == lanes && elem.is_integral() && fx.layout_of(elem).size.bits() == bits
                    };
                    args.len() == 2 && fits(arg(0)) && int32(arg(1)) && fits(result)
                }
                Mode::Packed(_, arity, lanes, bits, floating) => {
                    let fits = |ty: Ty<'tcx>| ty.is_simd() && {
                        let (n, elem) = ty.simd_size_and_type(fx.tcx);
                        n == lanes && fx.layout_of(elem).size.bits() == bits
                            && if floating { elem.is_floating_point() } else { elem.is_integral() }
                    };
                    args.len() == arity && (0..arity).all(|i| fits(arg(i))) && fits(result)
                }
                _ => true,
            },
        };
        if !valid {
            fx.tcx.dcx().span_fatal(span, format!("invalid signature for {intrinsic}"));
        }
        // Honor both crate flags and the enclosing function's features.
        let required = match intrinsic {
            "llvm.x86.sse41.pmuldq" | "llvm.x86.sse41.dpps" | "llvm.x86.sse41.dppd"
            | "llvm.x86.sse41.round.ss" | "llvm.x86.sse41.round.sd"
            | "llvm.x86.sse41.round.ps" | "llvm.x86.sse41.round.pd" => Some("sse4.1"),
            "llvm.x86.avx.cmp.ps.256" | "llvm.x86.avx.cmp.pd.256" | "llvm.x86.avx.dp.ps.256"
            | "llvm.x86.avx.round.ps.256" | "llvm.x86.avx.round.pd.256"
            | "llvm.x86.avx.movmsk.ps.256" | "llvm.x86.avx.movmsk.pd.256"
            | "llvm.x86.avx.cvtdq2.ps.256" | "llvm.x86.avx.cvtdq2.pd.256"
            | "llvm.x86.avx.cvt.ps2.pd.256" | "llvm.x86.avx.cvt.pd2.ps.256" => Some("avx"),
            "llvm.x86.avx2.pmovmskb" | "llvm.x86.avx2.pmulu.dq"
            | "llvm.x86.avx2.pmul.dq" => Some("avx2"),
            _ => match mode {
                Mode::Packed(feature, ..) | Mode::Shift(feature, ..) => Some(feature),
                _ => None,
            },
        };
        if let Some(feature) = required
            && !fx.tcx.asm_target_features(fx.instance.def_id()).contains(&Symbol::intern(feature))
        {
            fx.tcx.dcx().span_fatal(span, format!("{intrinsic} requires target feature {feature}"));
        }
        let memory = matches!(mode, Mode::Store | Mode::Load);
        let masked = memory || matches!(mode, Mode::Mask | Mode::MaskSae | Mode::MaskRound);
        let mut prefix = "";
        let (args, suffix) = if memory || matches!(mode, Mode::Plain | Mode::Mask | Mode::Packed(..) | Mode::Shift(..)) {
            (args, String::new())
        } else {
            let (imm, args) = args.split_last().unwrap();
            let Some(byte) = control(fx, &imm.node) else {
                fx.tcx.dcx().span_fatal(span, "SIMD instruction requires a constant control");
            };
            let suffix = match (mode, byte) {
                // Only predicates 8..31 require AVX. Keep SSE and SSE2
                // wrappers usable on the baseline CPU.
                (Mode::Compare, n @ 0..=7) => format!(" xmm0, xmm1, {n}"),
                (Mode::Compare, n) => {
                    if !fx.tcx.asm_target_features(fx.instance.def_id()).contains(&Symbol::intern("avx")) {
                        fx.tcx.dcx().span_fatal(span, format!("{intrinsic} predicate {n} requires target feature avx"));
                    }
                    prefix = "v";
                    format!(" xmm0, xmm0, xmm1, {n}")
                }
                (Mode::Byte, n) => format!(", {n}"),
                (_, 4) => String::new(),
                (Mode::Sae | Mode::MaskSae, 8) => ", {sae}".to_owned(),
                (Mode::Round | Mode::MaskRound, 8..=11) => {
                    let direction = ["rn", "rd", "ru", "rz"][usize::from(byte - 8)];
                    format!(", {{{direction}-sae}}")
                }
                _ => fx.tcx.dcx().span_fatal(span, "invalid SIMD rounding mode"),
            };
            (args, suffix)
        };
        let slot = (!matches!(mode, Mode::Store)).then(|| CPlace::new_stack_slot(fx, ret.layout()));
        let input = |r, value| CInlineAsmOperand::In {
            reg: InlineAsmRegOrRegClass::Reg(InlineAsmReg::X86(r)), value,
        };
        let mut operands = Vec::new();
        if let Some(slot) = slot {
            operands.push(input(Reg::cx, slot.to_ptr().get_addr(fx)));
        }
        let wide = intrinsic.ends_with(".256");
        let mut asm = String::new();
        for (i, arg) in args.iter().enumerate() {
            let (reg, addr) = [(Reg::ax, "rax"), (Reg::dx, "rdx"), (Reg::si, "rsi")][i];
            let value = codegen_operand(fx, &arg.node);
            if i == 1 && (matches!(mode, Mode::Shift(..)) || scalar_int != 0) {
                // Preserve the entire register input, including dynamic
                // shift counts above 255 and signed 64-bit conversion inputs.
                operands.push(input(reg, value.load_scalar(fx)));
                continue;
            }
            if memory && i == 0 {
                // Do not eagerly load the full vector. Only enabled lanes
                // may be accessible, and a zero mask must not touch memory.
                operands.push(input(reg, value.load_scalar(fx)));
                continue;
            }
            if masked && i == 2 {
                // Low mask bits map to low lanes. KMOVW only needs AVX512F,
                // while wider masks accompany byte and word instructions.
                let mask = value.load_scalar(fx);
                let move_mask = match value.layout().size.bytes() {
                    1 | 2 => "kmovw k1, esi",
                    4 => "kmovd k1, esi",
                    8 => "kmovq k1, rsi",
                    _ => bug!("unexpected mask size for {intrinsic}"),
                };
                operands.push(input(reg, mask));
                asm.push_str(&format!("{move_mask}\n"));
                continue;
            }
            // A packed shift can use a 128-bit count with a 512-bit vector.
            let load = match value.layout().size.bytes() {
                16 => "movups xmm",
                32 => "vmovups ymm",
                64 => "vmovups zmm",
                _ => bug!("unexpected argument size for {intrinsic}"),
            };
            operands.push(input(reg, value.force_stack(fx).0.get_addr(fx)));
            asm.push_str(&format!("{load}{i}, [{addr}]\n"));
        }
        let store = match ret.layout().size.bytes() {
            0 if slot.is_none() => "",
            4 => "mov [rcx], eax",
            8 => "mov [rcx], rax",
            16 if masked => "vmovups [rcx], xmm1",
            32 if masked => "vmovups [rcx], ymm1",
            64 if masked => "vmovups [rcx], zmm1",
            16 if wide => "vmovups [rcx], xmm0",
            16 => "movups [rcx], xmm0",
            32 => "vmovups [rcx], ymm0",
            64 => "vmovups [rcx], zmm0",
            _ => bug!("unexpected result size for {intrinsic}"),
        };
        asm.push_str(&format!("{prefix}{op}{suffix}\n{store}"));
        codegen_inline_asm_inner(
            fx, &[InlineAsmTemplatePiece::String(asm.into())], &operands, InlineAsmOptions::NOSTACK,
        );
        if let Some(slot) = slot {
            let result = slot.to_cvalue(fx);
            ret.write_cvalue(fx, result);
        }
        let dest = target.expect("SIMD instructions return");
        let ret_block = fx.get_block(dest);
        fx.bcx.ins().jump(ret_block, &[]);
        return;
    }
""" + entry)

    anchor = '        "llvm.x86.rdtsc" => {'
    replace(anchor, r"""
        "llvm.x86.bmi.bextr.32" | "llvm.x86.bmi.bextr.64"
        | "llvm.x86.bmi.bzhi.32" | "llvm.x86.bmi.bzhi.64"
        | "llvm.x86.bmi.pdep.32" | "llvm.x86.bmi.pdep.64"
        | "llvm.x86.bmi.pext.32" | "llvm.x86.bmi.pext.64" => {
            intrinsic_args!(fx, args => (x, y); intrinsic);
            let x = x.load_scalar(fx);
            let y = y.load_scalar(fx);
            let op = intrinsic.split('.').nth(3).unwrap();
            let regs = if intrinsic.ends_with(".32") { "eax, eax, edx" } else { "rax, rax, rdx" };
            let reg = |r| InlineAsmRegOrRegClass::Reg(InlineAsmReg::X86(r));
            codegen_inline_asm_inner(
                fx, &[InlineAsmTemplatePiece::String(format!("{op} {regs}").into())],
                &[
                    CInlineAsmOperand::InOut {
                        reg: reg(X86InlineAsmReg::ax), _late: true,
                        in_value: x, out_place: Some(ret),
                    },
                    CInlineAsmOperand::In { reg: reg(X86InlineAsmReg::dx), value: y },
                ],
                InlineAsmOptions::NOSTACK | InlineAsmOptions::PURE | InlineAsmOptions::NOMEM,
            );
        }
        // AVX-NE-CONVERT ignores MXCSR. Use integer operations to avoid
        // exceptions, changes to the rounding mode or flushing FP16 inputs.
        "llvm.x86.vbcstnebf162ps128" | "llvm.x86.vbcstnebf162ps256"
        | "llvm.x86.vbcstnesh2ps128" | "llvm.x86.vbcstnesh2ps256"
        | "llvm.x86.vcvtneebf162ps128" | "llvm.x86.vcvtneebf162ps256"
        | "llvm.x86.vcvtneobf162ps128" | "llvm.x86.vcvtneobf162ps256"
        | "llvm.x86.vcvtneeph2ps128" | "llvm.x86.vcvtneeph2ps256"
        | "llvm.x86.vcvtneoph2ps128" | "llvm.x86.vcvtneoph2ps256" => {
            intrinsic_args!(fx, args => (ptr); intrinsic);
            let base = ptr.load_scalar(fx);
            let (lanes, _) = ret.layout().ty.simd_size_and_type(fx.tcx);
            let layout = fx.layout_of(fx.tcx.types.f32);
            let broadcast = intrinsic.contains("vbcst");
            let odd = intrinsic.contains("vcvtneo");
            // Finish all loads before writing a possibly aliased result.
            let inputs: Vec<_> = (0..if broadcast { 1 } else { lanes }).map(|i| {
                let offset = 4 * i + if odd { 2 } else { 0 };
                fx.bcx.ins().load(types::I16, MemFlagsData::new(), base, offset as i32)
            }).collect();
            for i in 0..lanes {
                let word = inputs[if broadcast { 0 } else { i as usize }];
                let x = fx.bcx.ins().uextend(types::I32, word);
                let high = fx.bcx.ins().ishl_imm_u(x, 16);
                let sign = fx.bcx.ins().band_imm_u(high, 0x8000_0000_i64);
                let mag = fx.bcx.ins().band_imm_u(x, 0x7fff);
                let bits = if intrinsic.contains("bf16") {
                    let tiny = fx.bcx.ins().icmp_imm_u(IntCC::UnsignedLessThan, mag, 128);
                    fx.bcx.ins().select(tiny, sign, high)
                } else {
                    let shifted = fx.bcx.ins().ishl_imm_u(mag, 13);
                    let normal = fx.bcx.ins().iadd_imm_u(shifted, 112 << 23);
                    let inf = fx.bcx.ins().iconst(types::I32, 0x7f80_0000);
                    let nan = fx.bcx.ins().bor_imm_u(shifted, 0x7fc0_0000);
                    let is_nan = fx.bcx.ins().icmp_imm_u(IntCC::UnsignedGreaterThan, mag, 0x7c00);
                    let special = fx.bcx.ins().select(is_nan, nan, inf);
                    let finite = fx.bcx.ins().icmp_imm_u(IntCC::UnsignedLessThan, mag, 0x7c00);
                    let value = fx.bcx.ins().select(finite, normal, special);
                    // For subnormal mantissa m, the magnitude is m * 2^-24.
                    // Shift its leading one into bit 23, adding one to the
                    // provisional exponent when the two fields are summed.
                    let zeros = fx.bcx.ins().clz(mag);
                    let bias = fx.bcx.ins().iconst(types::I32, 133);
                    let exponent = fx.bcx.ins().isub(bias, zeros);
                    let scale = fx.bcx.ins().ishl_imm_u(exponent, 23);
                    let eight = fx.bcx.ins().iconst(types::I32, 8);
                    let count = fx.bcx.ins().isub(zeros, eight);
                    let fraction = fx.bcx.ins().ishl(mag, count);
                    let tiny = fx.bcx.ins().iadd(scale, fraction);
                    let is_zero = fx.bcx.ins().icmp_imm_u(IntCC::Equal, mag, 0);
                    let tiny = fx.bcx.ins().select(is_zero, mag, tiny);
                    let subnormal = fx.bcx.ins().icmp_imm_u(IntCC::UnsignedLessThan, mag, 1024);
                    let abs = fx.bcx.ins().select(subnormal, tiny, value);
                    fx.bcx.ins().bor(sign, abs)
                };
                let value = fx.bcx.ins().bitcast(types::F32, MemFlagsData::new(), bits);
                ret.place_lane(fx, i).write_cvalue(fx, CValue::by_val(value, layout));
            }
        }
        "llvm.x86.vcvtneps2bf16128" | "llvm.x86.vcvtneps2bf16256" => {
            intrinsic_args!(fx, args => (a); intrinsic);
            let (lanes, _) = a.layout().ty.simd_size_and_type(fx.tcx);
            let layout = fx.layout_of(fx.tcx.types.u16);
            for i in 0..8 {
                let word = if i >= lanes {
                    fx.bcx.ins().iconst(types::I16, 0)
                } else {
                    let x = a.value_typed_lane(fx, fx.tcx.types.u32, i).load_scalar(fx);
                    let mag = fx.bcx.ins().band_imm_u(x, 0x7fff_ffff);
                    let top = fx.bcx.ins().ushr_imm_u(x, 16);
                    let sign = fx.bcx.ins().band_imm_u(top, 0x8000);
                    let tiny = fx.bcx.ins().icmp_imm_u(IntCC::UnsignedLessThan, mag, 0x0080_0000);
                    let nan = fx.bcx.ins().icmp_imm_u(IntCC::UnsignedGreaterThan, mag, 0x7f80_0000);
                    let quiet = fx.bcx.ins().bor_imm_u(top, 0x0040);
                    let odd = fx.bcx.ins().band_imm_u(top, 1);
                    let bias = fx.bcx.ins().iadd_imm_u(odd, 0x7fff);
                    let sum = fx.bcx.ins().iadd(x, bias);
                    let rounded = fx.bcx.ins().ushr_imm_u(sum, 16);
                    let value = fx.bcx.ins().select(nan, quiet, rounded);
                    let value = fx.bcx.ins().select(tiny, sign, value);
                    fx.bcx.ins().ireduce(types::I16, value)
                };
                ret.place_lane(fx, i).write_cvalue(fx, CValue::by_val(word, layout));
            }
        }
        "llvm.x86.avx512.vp2intersect.d.128" | "llvm.x86.avx512.vp2intersect.d.256"
        | "llvm.x86.avx512.vp2intersect.d.512" | "llvm.x86.avx512.vp2intersect.q.128"
        | "llvm.x86.avx512.vp2intersect.q.256" | "llvm.x86.avx512.vp2intersect.q.512" => {
            intrinsic_args!(fx, args => (a, b); intrinsic);
            let (lanes, _) = a.layout().ty.simd_size_and_type(fx.tcx);
            let ty = if lanes > 8 { types::I16 } else { types::I8 };
            let zero = fx.bcx.ins().iconst(ty, 0);
            let mut left = zero;
            let mut right = zero;
            // Each input lane gets one bit if any opposite lane matches.
            // In particular duplicates on either side all contribute.
            let ys: Vec<_> = (0..lanes).map(|j| b.value_lane(fx, j).load_scalar(fx)).collect();
            for i in 0..lanes {
                let x = a.value_lane(fx, i).load_scalar(fx);
                let mut found = zero;
                for (j, &y) in ys.iter().enumerate() {
                    let equal = fx.bcx.ins().icmp(IntCC::Equal, x, y);
                    let bit = fx.bcx.ins().iconst(ty, 1 << j);
                    let hit = fx.bcx.ins().select(equal, bit, zero);
                    found = fx.bcx.ins().bor(found, hit);
                }
                right = fx.bcx.ins().bor(right, found);
                let any = fx.bcx.ins().icmp_imm_u(IntCC::NotEqual, found, 0);
                let bit = fx.bcx.ins().iconst(ty, 1 << i);
                let hit = fx.bcx.ins().select(any, bit, zero);
                left = fx.bcx.ins().bor(left, hit);
            }
            for (i, value) in [left, right].into_iter().enumerate() {
                let dst = ret.place_field(fx, FieldIdx::new(i));
                dst.write_cvalue(fx, CValue::by_val(value, dst.layout()));
            }
        }
        "llvm.x86.tbm.bextri.u32" | "llvm.x86.tbm.bextri.u64" => {
            intrinsic_args!(fx, args => (a, ctrl); intrinsic);
            let x = a.load_scalar(fx);
            let control = ctrl.load_scalar(fx);
            let ty = fx.bcx.func.dfg.value_type(x);
            let start = fx.bcx.ins().band_imm_u(control, 255);
            let upper = fx.bcx.ins().ushr_imm_u(control, 8);
            let len = fx.bcx.ins().band_imm_u(upper, 255);
            let width = fx.bcx.ins().iconst(ty, i64::from(ty.bits()));
            let all = fx.bcx.ins().iconst(ty, -1);
            let zero = fx.bcx.ins().iconst(ty, 0);
            let high = fx.bcx.ins().ishl(all, len);
            let short = fx.bcx.ins().bnot(high);
            let full = fx.bcx.ins().icmp(IntCC::UnsignedGreaterThanOrEqual, len, width);
            let mask = fx.bcx.ins().select(full, all, short);
            let shifted = fx.bcx.ins().ushr(x, start);
            let value = fx.bcx.ins().band(shifted, mask);
            let outside = fx.bcx.ins().icmp(IntCC::UnsignedGreaterThanOrEqual, start, width);
            let result = fx.bcx.ins().select(outside, zero, value);
            ret.write_cvalue(fx, CValue::by_val(result, ret.layout()));
        }
        "llvm.x86.sse4a.extrq" | "llvm.x86.sse4a.extrqi"
        | "llvm.x86.sse4a.insertq" | "llvm.x86.sse4a.insertqi" => {
            let insert = intrinsic.contains(".insertq");
            let a = codegen_operand(fx, &args[0].node);
            let x = a.value_lane(fx, 0).load_scalar(fx);
            let (len, idx) = if intrinsic.ends_with('i') {
                let n = args.len();
                let len = codegen_operand(fx, &args[n - 2].node).load_scalar(fx);
                let idx = codegen_operand(fx, &args[n - 1].node).load_scalar(fx);
                (len, idx)
            } else {
                let b = codegen_operand(fx, &args[1].node);
                let ctrl = if insert {
                    b.value_lane(fx, 1).load_scalar(fx)
                } else {
                    b.force_stack(fx).0.load(fx, types::I64, MemFlagsData::trusted())
                };
                (ctrl, fx.bcx.ins().ushr_imm_u(ctrl, 8))
            };
            // Shifts of i64 use the low six bits of the count. A zero
            // length denotes 64 bits, so the right shift must be zero.
            let shift = fx.bcx.ins().ineg(len);
            let all = fx.bcx.ins().iconst(types::I64, -1);
            let mask = fx.bcx.ins().ushr(all, shift);
            let result = if insert {
                let b = codegen_operand(fx, &args[1].node);
                let y = b.value_lane(fx, 0).load_scalar(fx);
                let mask = fx.bcx.ins().ishl(mask, idx);
                let keep = fx.bcx.ins().band_not(x, mask);
                let data = fx.bcx.ins().ishl(y, idx);
                let bits = fx.bcx.ins().band(data, mask);
                fx.bcx.ins().bor(keep, bits)
            } else {
                let shifted = fx.bcx.ins().ushr(x, idx);
                fx.bcx.ins().band(shifted, mask)
            };
            let layout = fx.layout_of(fx.tcx.types.i64);
            let zero = fx.bcx.ins().iconst(types::I64, 0);
            ret.place_lane(fx, 0).write_cvalue(fx, CValue::by_val(result, layout));
            ret.place_lane(fx, 1).write_cvalue(fx, CValue::by_val(zero, layout));
        }
        "llvm.x86.rdrand.16" | "llvm.x86.rdrand.32" | "llvm.x86.rdrand.64"
        | "llvm.x86.rdseed.16" | "llvm.x86.rdseed.32" | "llvm.x86.rdseed.64" => {
            // Hardware exposes independent data and success results. Consume
            // CF immediately, including for an unsuccessful RDSEED attempt.
            let data = ret.place_field(fx, FieldIdx::new(0));
            let flag = ret.place_field(fx, FieldIdx::new(1));
            let op = intrinsic.split('.').nth(2).unwrap();
            let reg = match data.layout().size.bytes() {
                2 => "ax",
                4 => "eax",
                8 => "rax",
                _ => bug!("unexpected result size for {intrinsic}"),
            };
            let asm = format!("{op} {reg}\nsetc cl\nmovzx ecx, cl");
            let out = |r, place| CInlineAsmOperand::Out {
                reg: InlineAsmRegOrRegClass::Reg(InlineAsmReg::X86(r)), late: true, place: Some(place),
            };
            codegen_inline_asm_inner(
                fx, &[InlineAsmTemplatePiece::String(asm.into())],
                &[out(X86InlineAsmReg::ax, data), out(X86InlineAsmReg::cx, flag)],
                InlineAsmOptions::NOSTACK | InlineAsmOptions::NOMEM,
            );
        }
        "llvm.x86.rdtscp" => {
            let tsc = ret.place_field(fx, FieldIdx::new(0));
            let aux = ret.place_field(fx, FieldIdx::new(1));
            let out = |r, place| CInlineAsmOperand::Out {
                reg: InlineAsmRegOrRegClass::Reg(InlineAsmReg::X86(r)), late: true, place: Some(place),
            };
            codegen_inline_asm_inner(
                fx, &[InlineAsmTemplatePiece::String("rdtscp\nshl rdx, 32\nor rax, rdx".into())],
                &[out(X86InlineAsmReg::ax, tsc), out(X86InlineAsmReg::cx, aux)],
                InlineAsmOptions::NOSTACK,
            );
        }
        "llvm.x86.xbegin" | "llvm.x86.xtest" => {
            // Aborting restores the machine state at XBEGIN, including the
            // wrapper's stack and return address. Both paths return EAX.
            let asm = if intrinsic == "llvm.x86.xbegin" {
                "mov eax, -1\nxbegin 2f\n2:"
            } else {
                "xtest\nsetnz al\nmovzx eax, al"
            };
            codegen_inline_asm_inner(
                fx, &[InlineAsmTemplatePiece::String(asm.to_owned().into())],
                &[CInlineAsmOperand::Out {
                    reg: InlineAsmRegOrRegClass::Reg(InlineAsmReg::X86(X86InlineAsmReg::ax)),
                    late: true, place: Some(ret),
                }],
                InlineAsmOptions::NOSTACK,
            );
        }
        "llvm.x86.xabort" => {
            let Some(byte) = control(fx, &args[0].node) else {
                fx.tcx.dcx().span_fatal(span, "XABORT requires a constant control");
            };
            codegen_inline_asm_inner(
                fx, &[InlineAsmTemplatePiece::String(format!("xabort {byte}").into())],
                &[], InlineAsmOptions::NOSTACK,
            );
        }
        "llvm.x86.sse.sfence" | "llvm.x86.sse2.lfence" | "llvm.x86.sse2.mfence"
        | "llvm.x86.avx.vzeroall" | "llvm.x86.xend" => {
            let op = intrinsic.rsplit('.').next().unwrap();
            codegen_inline_asm_inner(
                fx, &[InlineAsmTemplatePiece::String(op.to_owned().into())], &[], InlineAsmOptions::NOSTACK,
            );
        }
        "llvm.x86.sse.ldmxcsr" | "llvm.x86.sse.stmxcsr" | "llvm.x86.sse2.clflush"
        | "llvm.x86.clflushopt"
        | "llvm.x86.fxsave" | "llvm.x86.fxsave64"
        | "llvm.x86.fxrstor" | "llvm.x86.fxrstor64" => {
            intrinsic_args!(fx, args => (addr); intrinsic);
            let value = addr.load_scalar(fx);
            let op = intrinsic.rsplit('.').next().unwrap();
            codegen_inline_asm_inner(
                fx, &[InlineAsmTemplatePiece::String(format!("{op} [rax]").into())],
                &[CInlineAsmOperand::In {
                    reg: InlineAsmRegOrRegClass::Reg(InlineAsmReg::X86(X86InlineAsmReg::ax)), value,
                }],
                InlineAsmOptions::NOSTACK,
            );
        }
        "llvm.x86.xsave" | "llvm.x86.xsave64"
        | "llvm.x86.xsavec" | "llvm.x86.xsavec64"
        | "llvm.x86.xsaveopt" | "llvm.x86.xsaveopt64"
        | "llvm.x86.xrstor" | "llvm.x86.xrstor64" => {
            // stdarch passes the user state mask in high, low order.
            // Keep supervisor-only forms on the unsupported path.
            intrinsic_args!(fx, args => (addr, high, low); intrinsic);
            let input = |r, value| CInlineAsmOperand::In {
                reg: InlineAsmRegOrRegClass::Reg(InlineAsmReg::X86(r)), value,
            };
            let operands = [
                input(X86InlineAsmReg::cx, addr.load_scalar(fx)),
                input(X86InlineAsmReg::dx, high.load_scalar(fx)),
                input(X86InlineAsmReg::ax, low.load_scalar(fx)),
            ];
            let op = intrinsic.rsplit('.').next().unwrap();
            codegen_inline_asm_inner(
                fx, &[InlineAsmTemplatePiece::String(format!("{op} [rcx]").into())],
                &operands, InlineAsmOptions::NOSTACK,
            );
        }
        "llvm.x86.sse2.maskmov.dqu" => {
            intrinsic_args!(fx, args => (data, mask, addr); intrinsic);
            let input = |r, value| CInlineAsmOperand::In {
                reg: InlineAsmRegOrRegClass::Reg(InlineAsmReg::X86(r)), value,
            };
            let operands = [
                input(X86InlineAsmReg::xmm0, data.load_scalar(fx)),
                input(X86InlineAsmReg::xmm1, mask.load_scalar(fx)),
                input(X86InlineAsmReg::di, addr.load_scalar(fx)),
            ];
            codegen_inline_asm_inner(
                fx, &[InlineAsmTemplatePiece::String("maskmovdqu xmm0, xmm1".into())],
                &operands, InlineAsmOptions::NOSTACK,
            );
        }
""" + anchor)

    # Gather/scatter names distinguish index width from element width.
    # With 64-bit indices and 32-bit elements, a 256-bit index has only
    # four usable lanes even though the intrinsic name says div8.
    indexed = {}
    for bits, reg in ((128, "xmm"), (256, "ymm"), (512, "zmm")):
        for index, ix, iw in (("d", "si", 32), ("q", "di", 64)):
            for elem, short, ty, width in (("ps", "ps", "sf", 32), ("pd", "pd", "df", 64),
                                            ("d", "pi", "si", 32), ("q", "pq", "di", 64)):
                half = "ymm" if bits == 512 else "xmm"
                idx = half if iw < width else reg
                data = half if iw > width else reg
                prefix = "v" if elem.startswith("p") else "vp"
                for op in ("gather", "scatter"):
                    if bits == 512:
                        name = f"{op}.{index}{short}.512"
                    else:
                        three = "3" if op == "gather" else ""
                        name = f"{op}{three}{ix}v{bits // width}.{ty}"
                    indexed[f"avx512.{name}"] = (f"{prefix}{op}{index}{elem}", data, idx)
    arms = []
    for name, (op, data, idx) in indexed.items():
        if f'"llvm.x86.{name}"' in text:
            raise SystemExit("Unexpected indexed SIMD lowering, check compiler revision")
        arms.append(f'        "llvm.x86.{name}" => Some(("{op}", "{data}", "{idx}")),')
    replace(entry, r"""
    let indexed = match intrinsic {
""" + "\n".join(arms) + r"""
        _ => None,
    };
    if let Some((op, data, idx)) = indexed {
        use X86InlineAsmReg as Reg;
        let [a, b, indices, d, scale] = args else {
            bug!("wrong number of arguments for {intrinsic}");
        };
        let gather = intrinsic.starts_with("llvm.x86.avx512.gather");
        let (base, mask, src) = if gather { (b, d, a) } else { (a, b, d) };
        let Some(scale @ (1 | 2 | 4 | 8)) = control(fx, &scale.node) else {
            fx.tcx.dcx().span_fatal(span, "indexed SIMD instruction requires scale 1, 2, 4, or 8");
        };
        let input = |r, value| CInlineAsmOperand::In {
            reg: InlineAsmRegOrRegClass::Reg(InlineAsmReg::X86(r)), value,
        };
        let src = codegen_operand(fx, &src.node);
        let indices = codegen_operand(fx, &indices.node);
        let mut operands = vec![
            input(Reg::ax, src.force_stack(fx).0.get_addr(fx)),
            input(Reg::dx, indices.force_stack(fx).0.get_addr(fx)),
            input(Reg::di, codegen_operand(fx, &base.node).load_scalar(fx)),
            input(Reg::cx, codegen_operand(fx, &mask.node).load_scalar(fx)),
        ];
        // Use the hardware mask for fault suppression on inactive lanes.
        // The opmask is scratch because gather and scatter clear it.
        let mut asm = format!(
            "vmovups {data}0, [rax]\nvmovups {idx}1, [rdx]\nkmovw k1, ecx\n"
        );
        let address = format!("[rdi + {idx}1 * {scale}]");
        let out = if gather {
            let slot = CPlace::new_stack_slot(fx, ret.layout());
            operands.push(input(Reg::si, slot.to_ptr().get_addr(fx)));
            asm.push_str(&format!("{op} {data}0{{k1}}, {address}\nvmovups [rsi], {data}0"));
            Some(slot)
        } else {
            asm.push_str(&format!("{op} {address}{{k1}}, {data}0"));
            None
        };
        codegen_inline_asm_inner(
            fx, &[InlineAsmTemplatePiece::String(asm.into())], &operands, InlineAsmOptions::NOSTACK,
        );
        if let Some(slot) = out {
            let result = slot.to_cvalue(fx);
            ret.write_cvalue(fx, result);
        }
        let ret_block = fx.get_block(target.expect("indexed SIMD instructions return"));
        fx.bcx.ins().jump(ret_block, &[]);
        return;
    }
""" + entry)

    evex = runpy.run_path(str(Path(__file__).with_name("x86-evex.py")))
    replace(entry, evex["generate"](text) + entry)

    # PCMPxSTRI returns an index in ECX. The five flag variants use the
    # same instruction and must consume EFLAGS before leaving the wrapper.
    start = '        "llvm.x86.sse42.pcmpestri128"'
    end = '        "llvm.x86.pclmulqdq"'
    strings = [f'"llvm.x86.sse42.pcmp{length}str{result}128"'
               for length in ("e", "i")
               for result in ("m", "i", "ia", "ic", "io", "is", "iz")]
    original = text[text.index(start):text.index(end)]
    if text.count('"llvm.x86.sse42.pcmp') != 2 or '"llvm.x86.sse42.pcmpestrm128"' not in original:
        raise SystemExit("Unexpected SSE4.2 string implementation, check compiler revision")
    replace(original, "        " + "\n        | ".join(strings) + r""" => {
            let explicit = intrinsic.contains(".pcmpestr");
            let (a, b, lengths, imm) = match args {
                [a, la, b, lb, imm] if explicit => (a, b, Some((la, lb)), imm),
                [a, b, imm] if !explicit => (a, b, None, imm),
                _ => bug!("wrong number of arguments for {intrinsic}"),
            };
            let Some(imm) = control(fx, &imm.node) else {
                fx.tcx.dcx().span_fatal(span, "SSE4.2 string comparison requires a constant control");
            };
            let a = codegen_operand(fx, &a.node).load_scalar(fx);
            let b = codegen_operand(fx, &b.node).load_scalar(fx);
            let mask = intrinsic.ends_with("strm128");
            let prefix = if explicit { "pcmpestr" } else { "pcmpistr" };
            let suffix = if mask { "m" } else { "i" };
            let mut asm = format!("{prefix}{suffix} xmm0, xmm1, {imm}");
            let reg = |r| InlineAsmRegOrRegClass::Reg(InlineAsmReg::X86(r));
            use X86InlineAsmReg as Reg;
            let mut operands = vec![
                if mask {
                    CInlineAsmOperand::InOut {
                        reg: reg(Reg::xmm0), _late: true, in_value: a, out_place: Some(ret),
                    }
                } else {
                    CInlineAsmOperand::In { reg: reg(Reg::xmm0), value: a }
                },
                CInlineAsmOperand::In { reg: reg(Reg::xmm1), value: b },
            ];
            if let Some((la, lb)) = lengths {
                for (r, length) in [(Reg::ax, la), (Reg::dx, lb)] {
                    let value = codegen_operand(fx, &length.node).load_scalar(fx);
                    operands.push(CInlineAsmOperand::In { reg: reg(r), value });
                }
            }
            if !mask {
                if !intrinsic.ends_with("stri128") {
                    // The intrinsic suffix encodes the condition code:
                    // A = !CF && !ZF, C = CF, O = OF, S = SF, Z = ZF.
                    let cc = intrinsic.strip_suffix("128").unwrap().chars().last().unwrap();
                    asm.push_str(&format!("\nset{cc} cl\nmovzx ecx, cl"));
                }
                operands.push(CInlineAsmOperand::Out {
                    reg: reg(Reg::cx), late: true, place: Some(ret),
                });
            }
            codegen_inline_asm_inner(
                fx, &[InlineAsmTemplatePiece::String(asm.into())], &operands,
                InlineAsmOptions::NOSTACK | InlineAsmOptions::PURE | InlineAsmOptions::NOMEM,
            );
        }

""")

    anchor = '        "llvm.x86.vcvtps2ph.128" => {'
    if '"llvm.x86.vcvtps2ph.256"' in text:
        raise SystemExit("Unexpected x86 F16C implementation, check compiler revision")
    replace(anchor, r"""
        // These intrinsics require an immediate. Do not infer one by
        // scanning assignments: a local may have multiple reaching values.
        "llvm.x86.vcvtps2ph.128" | "llvm.x86.vcvtps2ph.256"
            if args.get(1).and_then(|arg| arg.node.constant()).is_none() =>
        {
            fx.tcx.dcx().span_fatal(span, "F16C conversion requires a constant rounding mode");
        }
        "llvm.x86.vcvtps2ph.256" => {
            intrinsic_args!(fx, args => (a, _rounding); intrinsic);
            let Some(rounding) = crate::constant::mir_operand_get_const_val(fx, &args[1].node) else {
                fx.tcx.dcx().span_fatal(span, "_mm256_cvtps_ph requires a constant rounding mode");
            };
            let rounding = rounding.to_u32();
            // CLIF cannot load a 256-bit vector as one scalar. Pass its
            // address through the asm wrapper and use a single F16C
            // conversion, including MXCSR rounding for immediate 4.
            let ptr = a.force_stack(fx).0.get_addr(fx);
            let asm = format!("vmovups ymm0, [rax]\nvcvtps2ph xmm0, ymm0, {rounding}");
            codegen_inline_asm_inner(
                fx,
                &[InlineAsmTemplatePiece::String(asm.into())],
                &[
                    CInlineAsmOperand::In {
                        reg: InlineAsmRegOrRegClass::Reg(InlineAsmReg::X86(X86InlineAsmReg::ax)),
                        value: ptr,
                    },
                    CInlineAsmOperand::Out {
                        reg: InlineAsmRegOrRegClass::Reg(InlineAsmReg::X86(X86InlineAsmReg::xmm0)),
                        late: true,
                        place: Some(ret),
                    },
                ],
                InlineAsmOptions::NOSTACK | InlineAsmOptions::READONLY,
            );
        }
""" + anchor)

    anchor = '        "llvm.x86.avx.ptestz.256" => {'
    replace(anchor, """
        "llvm.x86.sse41.ptestz" | "llvm.x86.sse41.ptestc" | "llvm.x86.sse41.ptestnzc"
        | "llvm.x86.avx.ptestc.256" | "llvm.x86.avx.ptestnzc.256"
        | "llvm.x86.avx.vtestz.ps" | "llvm.x86.avx.vtestz.pd"
        | "llvm.x86.avx.vtestc.ps" | "llvm.x86.avx.vtestc.pd"
        | "llvm.x86.avx.vtestz.ps.256" | "llvm.x86.avx.vtestz.pd.256"
        | "llvm.x86.avx.vtestc.ps.256" | "llvm.x86.avx.vtestc.pd.256"
        | "llvm.x86.avx.vtestnzc.ps" | "llvm.x86.avx.vtestnzc.pd"
        | "llvm.x86.avx.vtestnzc.ps.256" | "llvm.x86.avx.vtestnzc.pd.256" => {
            let valid = |op: &Spanned<mir::Operand<'tcx>>| {
                let ty = fx.monomorphize(op.node.ty(fx.mir, fx.tcx));
                if !ty.is_simd() { return false; }
                let (lanes, element) = ty.simd_size_and_type(fx.tcx);
                let pairs = if intrinsic.ends_with(".256") { 4 } else { 2 };
                if intrinsic.contains(".ps") {
                    lanes == 2 * pairs && element == fx.tcx.types.f32
                } else if intrinsic.contains(".pd") {
                    lanes == pairs && element == fx.tcx.types.f64
                } else {
                    lanes == pairs && (element == fx.tcx.types.i64 || element == fx.tcx.types.u64)
                }
            };
            let result = ret.layout().ty;
            if args.len() != 2 || !args.iter().all(valid)
                || (result != fx.tcx.types.i32 && result != fx.tcx.types.u32)
            {
                fx.tcx.dcx().span_fatal(span, format!("invalid signature for {intrinsic}"));
            }
            intrinsic_args!(fx, args => (a, b); intrinsic);
            let (lanes, _) = a.layout().ty.simd_size_and_type(fx.tcx);
            let (ty, bits) = if intrinsic.contains(".ps") {
                (fx.tcx.types.u32, types::I32)
            } else {
                (fx.tcx.types.u64, types::I64)
            };
            let mut ones = fx.bcx.ins().iconst(bits, 0);
            let mut zeros = ones;
            for i in 0..lanes {
                let x = a.value_typed_lane(fx, ty, i).load_scalar(fx);
                let mut mask = b.value_typed_lane(fx, ty, i).load_scalar(fx);
                // VTEST checks sign bits only, PTEST checks every bit.
                if intrinsic.contains(".vtest") {
                    let sign = fx.bcx.ins().iconst(bits, 1i64 << (bits.bits() - 1));
                    mask = fx.bcx.ins().band(mask, sign);
                }
                let yes = fx.bcx.ins().band(mask, x);
                let no = fx.bcx.ins().band_not(mask, x);
                ones = fx.bcx.ins().bor(ones, yes);
                zeros = fx.bcx.ins().bor(zeros, no);
            }
            let result = if intrinsic.contains(".ptestz") || intrinsic.contains(".vtestz") {
                fx.bcx.ins().icmp_imm_u(IntCC::Equal, ones, 0)
            } else if intrinsic.contains(".ptestc") || intrinsic.contains(".vtestc") {
                fx.bcx.ins().icmp_imm_u(IntCC::Equal, zeros, 0)
            } else {
                let some_set = fx.bcx.ins().icmp_imm_u(IntCC::NotEqual, ones, 0);
                let some_clear = fx.bcx.ins().icmp_imm_u(IntCC::NotEqual, zeros, 0);
                fx.bcx.ins().band(some_set, some_clear)
            };
            let result = fx.bcx.ins().uextend(types::I32, result);
            ret.write_cvalue(fx, CValue::by_val(result, ret.layout()));
        }

        "llvm.x86.avx.vpermilvar.ps" | "llvm.x86.avx.vpermilvar.ps.256"
        | "llvm.x86.avx.vpermilvar.pd" | "llvm.x86.avx.vpermilvar.pd.256" => {
            intrinsic_args!(fx, args => (a, idx); intrinsic);
            let (lanes, _) = a.layout().ty.simd_size_and_type(fx.tcx);
            let double = intrinsic.contains(".pd");
            let width = if double { 2 } else { 4 };
            for i in 0..lanes {
                // Each permutation stays within a 128-bit half. For doubles
                // bit 1 selects the source, and bit 0 is ignored.
                let index = idx.value_lane(fx, i).load_scalar(fx);
                let index = fx.bcx.ins().band_imm_u(index, 3);
                let index = if double { fx.bcx.ins().ushr_imm_u(index, 1) } else { index };
                let index = fx.bcx.ins().iadd_imm_u(index, (i / width * width) as i64);
                let value = a.value_lane_dyn(fx, index);
                ret.place_lane(fx, i).write_cvalue(fx, value);
            }
        }

        "llvm.x86.sse41.phminposuw" => {
            intrinsic_args!(fx, args => (a); intrinsic);
            let zero = fx.bcx.ins().iconst(types::I16, 0);
            let mut min = a.value_lane(fx, 0).load_scalar(fx);
            let mut pos = zero;
            for i in 1..8 {
                let x = a.value_lane(fx, i).load_scalar(fx);
                let smaller = fx.bcx.ins().icmp(IntCC::UnsignedLessThan, x, min);
                let index = fx.bcx.ins().iconst(types::I16, i as i64);
                pos = fx.bcx.ins().select(smaller, index, pos);
                min = fx.bcx.ins().select(smaller, x, min);
            }
            let layout = fx.layout_of(fx.tcx.types.u16);
            for i in 0..8 {
                let value = match i { 0 => min, 1 => pos, _ => zero };
                ret.place_lane(fx, i).write_cvalue(fx, CValue::by_val(value, layout));
            }
        }

        "llvm.x86.sse41.mpsadbw" | "llvm.x86.avx2.mpsadbw" => {
            intrinsic_args!(fx, args => (a, b, control); intrinsic);
            let control = control.load_scalar(fx);
            let (lanes, ty) = ret.layout().ty.simd_size_and_type(fx.tcx);
            let layout = fx.layout_of(ty);
            for half in 0..lanes / 8 {
                // Each half uses three control bits. Slide a four-byte
                // window across A and compare against a fixed block of B.
                let sel = if half == 0 { control } else { fx.bcx.ins().ushr_imm_u(control, 3) };
                let start_a = fx.bcx.ins().band_imm_u(sel, 4);
                let start_b = fx.bcx.ins().band_imm_u(sel, 3);
                let start_b = fx.bcx.ins().imul_imm_u(start_b, 4);
                for i in 0..8 {
                    let mut sum = fx.bcx.ins().iconst(types::I16, 0);
                    for j in 0..4 {
                        let offset = half * 16 + j;
                        let ix = fx.bcx.ins().iadd_imm_u(start_a, (offset + i) as i64);
                        let iy = fx.bcx.ins().iadd_imm_u(start_b, offset as i64);
                        let x = a.value_lane_dyn(fx, ix).load_scalar(fx);
                        let y = b.value_lane_dyn(fx, iy).load_scalar(fx);
                        let x = fx.bcx.ins().uextend(types::I16, x);
                        let y = fx.bcx.ins().uextend(types::I16, y);
                        let diff = fx.bcx.ins().isub(x, y);
                        let abs = fx.bcx.ins().iabs(diff);
                        sum = fx.bcx.ins().iadd(sum, abs);
                    }
                    ret.place_lane(fx, half * 8 + i).write_cvalue(fx, CValue::by_val(sum, layout));
                }
            }
        }
""" + anchor)
    path.write_text(text)


def patch_x86(root):
    mulhi(root)
    simd(root)


def patch(root):
    patch_x86(root)
    driver = root / "src/driver/aot.rs"
    original = driver.read_text()
    names = "        cranelift_module::default_libcall_names(),"
    if original.count(names) != 1:
        raise SystemExit("Unexpected AOT libcall dispatcher")
    driver.write_text(original.replace(names, """        {
            let defaults = cranelift_module::default_libcall_names();
            if tcx.sess.opts.target_triple.to_string() == "x86_64-unknown-linux-gnu" {
                // CLIF nearest promises ties-to-even. On baseline x86 the
                // default nearbyint functions instead read the rounding mode.
                Box::new(move |call| match call {
                    cranelift_codegen::ir::LibCall::NearestF32 => "roundevenf".to_owned(),
                    cranelift_codegen::ir::LibCall::NearestF64 => "roundeven".to_owned(),
                    _ => defaults(call),
                })
            } else {
                defaults
            }
        },"""))
    generic = root / "src/intrinsics/simd.rs"
    source = generic.read_text()
    # The generic SIMD path widens f16 to f32. Keep its conversion and
    # the separate binary128 implementation, replacing only these libcalls.
    for width, suffix in (("F32", "f"), ("F64", "")):
        arm = f'(sym::simd_round_ties_even, types::{width}) => "rint{suffix}",'
        if source.count(arm) != 1:
            raise SystemExit(f"Unexpected SIMD {width} rounding dispatch")
        source = source.replace(arm, arm.replace('"rint', '"roundeven'))
    start = "        sym::simd_select_bitmask => {"
    end = "        sym::simd_saturating_add | sym::simd_saturating_sub => {"
    if (source.count(start) != 1 or source.count(end) != 1
            or "sym::simd_funnel_shl" in source or "sym::simd_carryless_mul" in source):
        raise SystemExit("Unexpected generic SIMD lowering, check compiler revision")
    arms = Path(__file__).with_name("simd-generic.rs").read_text()
    first = "        sym::simd_as | sym::simd_cast => {"
    if source.count(first) != 1:
        raise SystemExit("Unexpected generic SIMD dispatcher, check compiler revision")
    source = source.replace(first, Path(__file__).with_name("simd-extended.rs").read_text() + first)
    updates = {generic: source[:source.index(start)] + arms + source[source.index(end):]}
    # Same-width casts are identities, including for signaling NaNs. The
    # f16/f128 conversion helper only accepts distinct float widths.
    casts = root / "src/cast.rs"
    source = casts.read_text()
    guard = """    if matches!(from_ty, types::F16 | types::F128)
        || matches!(to_ty, types::F16 | types::F128) && from_ty != to_ty"""
    if source.count(guard) != 1:
        raise SystemExit("Unexpected extended float cast guard, check compiler revision")
    updates[casts] = source.replace(guard, """    if from_ty != to_ty
        && (matches!(from_ty, types::F16 | types::F128)
            || matches!(to_ty, types::F16 | types::F128))""")
    # libgcc float-to-i128 helpers need not saturate out-of-range inputs.
    call = """            fx.lib_call(
                &name,
                vec![AbiParam::new(from_ty)],
                vec![AbiParam::new(types::I128)],
                &[from],
            )[0]"""
    if updates[casts].count(call) != 1:
        raise SystemExit("Unexpected i128 float conversion helper")
    updates[casts] = updates[casts].replace(call, """            use cranelift_codegen::ir::immediates::{Ieee32, Ieee64};
            // Use exact power-of-two bounds. Every finite positive f32
            // fits in u128, so the upper threshold there is infinity.
            let (zero, upper) = match from_ty {
                types::F32 => {
                    let bound = if to_signed {
                        Ieee32::pow2(127)
                    } else {
                        Ieee32::with_float(f32::INFINITY)
                    };
                    (fx.bcx.ins().f32const(Ieee32::with_bits(0)), fx.bcx.ins().f32const(bound))
                }
                types::F64 => {
                    let bound = Ieee64::pow2(if to_signed { 127 } else { 128 });
                    (fx.bcx.ins().f64const(Ieee64::with_bits(0)), fx.bcx.ins().f64const(bound))
                }
                _ => unreachable!(),
            };
            let lower = if to_signed { fx.bcx.ins().fneg(upper) } else { zero };
            let above_min = fx.bcx.ins().fcmp(FloatCC::GreaterThan, from, lower);
            let below_max = fx.bcx.ins().fcmp(FloatCC::LessThan, from, upper);
            let in_range = fx.bcx.ins().band(above_min, below_max);
            let safe = fx.bcx.ins().select(in_range, from, zero);
            let converted = fx.lib_call(
                &name,
                vec![AbiParam::new(from_ty)],
                vec![AbiParam::new(types::I128)],
                &[safe],
            )[0];
            let (min, max) = type_min_max_value(&mut fx.bcx, types::I128, to_signed);
            let bottom = fx.bcx.ins().select(above_min, converted, min);
            // The common NaN check below selects zero for unordered input.
            fx.bcx.ins().select(below_max, bottom, max)""")
    dispatch = root / "src/intrinsics/mod.rs"
    source = dispatch.read_text()
    # rintf128 obeys the process rounding mode. Rust's scalar method
    # requires ties to even, just like the binary128 SIMD lowering.
    rounding_arms = (
        '(sym::round_ties_even, F128) => Fallback("rintf128"),',
        'sym::round_ties_even_f128 => ("rintf128", 1, fx.tcx.types.f128, types::F128),',
    )
    if sum(source.count(arm) for arm in rounding_arms) != 1:
        raise SystemExit("Unexpected scalar binary128 rounding dispatch")
    for arm in rounding_arms:
        source = source.replace(arm, arm.replace('"rintf128"', '"roundevenf128"'))
    anchor = "    scalar_to_clif_type(tcx, element).by(count.as_u32()).unwrap()"
    if source.count(anchor) != 1:
        raise SystemExit("Unexpected SIMD ABI layout helper, check compiler revision")
    updates[dispatch] = source.replace(anchor, """    // Direct arguments and returns include repr(simd) tail padding.
    // Cranelift requires a power-of-two lane count in register types.
    let ty = scalar_to_clif_type(tcx, element);
    let lanes = count.as_u32().next_power_of_two();
    debug_assert_eq!(u64::from(lanes * ty.bytes()), layout.size.bytes());
    // CLIF represents a one-lane vector as a scalar. AArch64 GNU/Linux
    // uses a separate ABI carrier for direct integer vector calls.
    // repr(C) records wrapping it use rustc's separate Cast classification.
    ty.by(lanes).unwrap()""")
    values = root / "src/value_and_place.rs"
    source = values.read_text()
    anchor = """BackendRepr::SimdVector { element, count } => {
                        scalar_to_clif_type(fx.tcx, element).by(count.as_u32()).unwrap()
                    }"""
    if source.count(anchor) != 1:
        raise SystemExit("Unexpected SIMD scalar load, check compiler revision")
    updates[values] = source.replace(
        anchor, "BackendRepr::SimdVector { .. } => crate::intrinsics::clif_vector_type(fx.tcx, layout),")
    for suffix, arch in (("", ""), ("_x86", "x86 "), ("_aarch64", "AArch64 ")):
        path = root / "src" / "intrinsics" / f"llvm{suffix}.rs"
        # Preserve the existing block terminator. rustc discards the result
        # when the diagnostic context reports an error at the end of codegen.
        pattern = (r'\.warn\(format!\(\s*"unsupported ' + arch +
                   r'llvm intrinsic \{\}; replacing with trap",\s*intrinsic\s*\)\);')
        replacement = '.err(format!("unsupported ' + arch + 'llvm intrinsic {}", intrinsic));'
        source = path.read_text()
        patched, count = re.subn(pattern, replacement, source)
        if count != 1 or "replacing with trap" in patched:
            raise SystemExit(f"Unexpected intrinsic fallback in {path.name}, check compiler revision")
        updates[path] = patched

    # The pinned vector ctlz arm assumes one argument. Both zero counts
    # take a second i1 immarg indicating whether zero inputs are poison.
    path = root / "src/intrinsics/llvm.rs"
    source = updates[path]
    anchor = '        "llvm.prefetch.p0" => {'
    if source.count(anchor) != 1 or "llvm.vector.reduce." in source:
        raise SystemExit("Unexpected vector reduction dispatch, check compiler revision")
    source = source.replace(anchor, Path(__file__).with_name("direct-reductions.rs").read_text() + anchor)
    start = '        _ if intrinsic.starts_with("llvm.ctlz.v") => {'
    if (source.count("llvm.fptosi.") != 1 or "llvm.fptoui." in source
            or '"llvm.fptosi.sat.v4i32.v4f32" => {' not in source):
        raise SystemExit("Unexpected saturating float conversion dispatch")
    new_ops = ("cttz", "abs", "bitreverse", "bswap", "smin", "smax", "umin", "umax",
               "sdiv.fix", "udiv.fix", "smul.fix", "umul.fix", "sadd.sat", "ssub.sat", "uadd.sat", "usub.sat", "fshl", "fshr")
    if (source.count(start) != 1 or ".with.overflow." in source
            or source.count("llvm.ctpop.v") != 1 or any(f"llvm.{op}." in source for op in new_ops)):
        raise SystemExit("Unexpected integer dispatch, check compiler revision")
    # Neither pinned vector arm supports f16 or f128 on x86. Replace
    # them alongside the scalar forms and general saturating casts.
    if source.count("llvm.fma.") != 1 or 'intrinsic.starts_with("llvm.fma.v")' not in source:
        raise SystemExit("Unexpected fused multiply-add dispatch, check compiler revision")
    rounding = '        _ if intrinsic.starts_with("llvm.roundeven.v") => {'
    fallback = '        _ => {\n            fx.tcx'
    if source.count(rounding) != 1 or source.count(fallback) != 1:
        raise SystemExit("Unexpected roundeven dispatch, check compiler revision")
    float_ops = ("fabs", "copysign", "minnum", "maxnum", "minimum", "maximum",
                 "minimumnum", "maximumnum", "floor", "ceil", "trunc", "round", "roundeven",
                 "rint", "nearbyint", "sqrt", "sin", "cos", "exp", "exp2", "log", "log2", "log10",
                 "tan", "asin", "acos", "atan", "atan2", "sinh", "cosh", "tanh", "exp10", "fmuladd",
                 "pow", "powi", "ldexp", "frexp", "is.fpclass", "convert.to.fp16", "convert.from.fp16")
    if any(f"llvm.{op}." in source for op in float_ops if op != "roundeven"):
        raise SystemExit("Unexpected floating point dispatch, check compiler revision")
    updates[path] = source[:source.index(start)] + r'''
        _ if intrinsic.starts_with("llvm.fptosi.sat.") || intrinsic.starts_with("llvm.fptoui.sat.") => {
            rustle_saturating_float_cast(fx, intrinsic, args, ret, span);
        }

        "llvm.convert.to.fp16.f32" | "llvm.convert.to.fp16.f64" | "llvm.convert.to.fp16.f128"
        | "llvm.convert.from.fp16.f32" | "llvm.convert.from.fp16.f64" | "llvm.convert.from.fp16.f128" => {
            rustle_convert_fp16(fx, intrinsic, args, ret, span);
        }

        "llvm.is.fpclass.f16" | "llvm.is.fpclass.f32" | "llvm.is.fpclass.f64" | "llvm.is.fpclass.f128" => {
            rustle_fpclass(fx, intrinsic, args, ret, span);
        }

        _ if intrinsic.starts_with("llvm.frexp.") => {
            rustle_frexp(fx, intrinsic, args, ret, span);
        }

        _ if intrinsic.starts_with("llvm.powi.") || intrinsic.starts_with("llvm.ldexp.") => {
            rustle_integer_exponent(fx, intrinsic, args, ret, span);
        }

        _ if matches!(intrinsic.rsplit_once('.'), Some((
            "llvm.fabs" | "llvm.copysign" | "llvm.minnum" | "llvm.maxnum"
            | "llvm.minimum" | "llvm.maximum" | "llvm.minimumnum" | "llvm.maximumnum"
            | "llvm.floor" | "llvm.ceil" | "llvm.trunc" | "llvm.round" | "llvm.roundeven"
            | "llvm.canonicalize" | "llvm.rint" | "llvm.nearbyint" | "llvm.sqrt" | "llvm.fma"
            | "llvm.fmuladd" | "llvm.tan" | "llvm.asin" | "llvm.acos" | "llvm.atan" | "llvm.atan2"
            | "llvm.sinh" | "llvm.cosh" | "llvm.tanh" | "llvm.exp10"
            | "llvm.sin" | "llvm.cos" | "llvm.exp" | "llvm.exp2"
            | "llvm.log" | "llvm.log2" | "llvm.log10" | "llvm.pow", _
        ))) => {
            rustle_direct_float(fx, intrinsic, args, ret, span);
        }

        _ if intrinsic.starts_with("llvm.scmp.") || intrinsic.starts_with("llvm.ucmp.") => {
            rustle_direct_integer(fx, intrinsic, args, ret, span);
        }

        _ if matches!(intrinsic.rsplit_once('.'), Some((
            "llvm.ctlz" | "llvm.cttz" | "llvm.ctpop" | "llvm.abs" | "llvm.bswap" | "llvm.bitreverse"
            | "llvm.smin" | "llvm.smax" | "llvm.umin" | "llvm.umax" | "llvm.fshl" | "llvm.fshr"
            | "llvm.sshl.sat" | "llvm.ushl.sat"
            | "llvm.sdiv.fix" | "llvm.udiv.fix" | "llvm.sdiv.fix.sat" | "llvm.udiv.fix.sat"
            | "llvm.smul.fix" | "llvm.umul.fix" | "llvm.smul.fix.sat" | "llvm.umul.fix.sat"
            | "llvm.sadd.sat" | "llvm.uadd.sat" | "llvm.ssub.sat" | "llvm.usub.sat"
            | "llvm.sadd.with.overflow" | "llvm.uadd.with.overflow"
            | "llvm.ssub.with.overflow" | "llvm.usub.with.overflow"
            | "llvm.smul.with.overflow" | "llvm.umul.with.overflow", _
        ))) => {
            rustle_direct_integer(fx, intrinsic, args, ret, span);
        }

''' + source[source.index(fallback):]
    for helper in ("direct-integers.rs", "direct-floats.rs"):
        updates[path] += "\n" + Path(__file__).with_name(helper).read_text()
    for path, text in updates.items():
        path.write_text(text)


def verify(compiler, backend):
    cmd = [compiler.resolve(strict=True), f"-Zcodegen-backend={backend.resolve(strict=True)}"]
    env = dict(os.environ, RUSTC_BOOTSTRAP="1")
    with tempfile.TemporaryDirectory() as folder:
        def reject(name, source, message, flags=("-Zmir-opt-level=0",)):
            output = Path(folder) / "probe.o"
            result = subprocess.run(
                [*cmd, "--edition=2024", *flags, "--emit=obj", "-o", output, "-"],
                env=env, cwd=folder, capture_output=True, text=True, input=source)
            if (result.returncode != 1 or output.exists() or message not in result.stderr
                    or "internal compiler error" in result.stderr or "panicked at" in result.stderr):
                raise SystemExit(f"Expected a compile error and no object for {name}")

        for suffix, signature, arguments in (
            ("fadd.v4f32", "(x: F) -> f32", "F([0.; 4])"),
            ("fmul.v4f32", "(a: f64, x: F) -> f32", "1., F([0.; 4])"),
            ("fminimum.v2f64", "(x: F) -> f32", "F([0.; 4])"),
            ("fmax.v4f32", "(x: W) -> f32", "w"),
            ("add.v4i32", "(x: u32) -> u32", "1"),
            ("umax.v2i64", "(x: W) -> u64", "w"),
            ("smin.v4i32", "(x: W) -> i64", "w"),
            ("xor.v4i32", "(x: W, y: W) -> u32", "w, W([1; 4])"),
        ):
            name = "llvm.vector.reduce." + suffix
            source = f'''
#![feature(link_llvm_intrinsics, simd_ffi, repr_simd)]
#![allow(internal_features, improper_ctypes, unused_variables)]
#[repr(simd)] struct F([f32; 4]);
#[repr(simd)] struct W([u32; 4]);
unsafe extern "llvm-intrinsic" {{
    #[link_name = "{name}"] fn bad{signature};
}}
fn main() {{
    let w = W([0; 4]);
    unsafe {{ std::hint::black_box(bad({arguments})); }}
}}
'''
            reject(name, source, f"error: invalid signature for {name}")

        for prefix, arch in (("", ""), ("x86.", "x86 "), ("aarch64.", "AArch64 ")):
            name = f"llvm.{prefix}rustle.missing"
            source = f'''
#![feature(link_llvm_intrinsics)]
#![allow(internal_features)]
unsafe extern "llvm-intrinsic" {{
    #[link_name = "{name}"] fn missing();
}}
fn main() {{ unsafe {{ missing() }} }}
'''
            reject(name, source, f"error: unsupported {arch}llvm intrinsic {name}")
            if prefix == "x86.":
                reject(name, source, f"error: unsupported {arch}llvm intrinsic {name}",
                       ("-Copt-level=3",))

        for signature, arguments in (
            ("(x: u32) -> u32", "1"),
            ("(x: u32, poison: bool) -> u64", "1, false"),
            ("(x: u32, poison: bool) -> u32", "1, std::hint::black_box(false)"),
        ):
            name = "llvm.ctlz.i32"
            source = f'''
#![feature(link_llvm_intrinsics)]
#![allow(internal_features)]
unsafe extern "llvm-intrinsic" {{
    #[link_name = "{name}"] fn count{signature};
}}
fn main() {{ unsafe {{ std::hint::black_box(count({arguments})); }} }}
'''
            reject(name, source, f"error: invalid signature for {name}")

        for name, signature, arguments in (
            ("llvm.udiv.fix.i8", "(x: i8, y: i8, scale: i32) -> i8", "1, 2, std::hint::black_box(1)"),
            ("llvm.sdiv.fix.sat.i8", "(x: i8, y: i8, scale: u8) -> i8", "1, 2, 1"),
            ("llvm.smul.fix.i8", "(x: i8, y: i8, scale: i32) -> i8", "1, 2, 9"),
            ("llvm.scmp.i8.i32", "(x: i32, y: i32) -> i16", "1, 2"),
            ("llvm.scmp.i8.i32", "(x: i32, y: i16) -> i8", "1, 2"),
            ("llvm.ucmp.v2i8.i32", "(x: u32, y: u32) -> i8", "1, 2"),
            ("llvm.scmp.i32", "(x: i32, y: i32) -> i32", "1, 2"),
            ("llvm.sadd.with.overflow.i32", "(x: i32, y: i32) -> i32", "1, 2"),
            ("llvm.umul.with.overflow.i32", "(x: u32, y: u32) -> (u32, u8)", "1, 2"),
            ("llvm.smul.with.overflow.i32", "(x: i32, y: i32) -> (i64, bool)", "1, 2"),
            ("llvm.usub.with.overflow.i32", "(x: u32, y: u16) -> (u32, bool)", "1, 2"),
            ("llvm.fptosi.sat.i32.f64", "(x: f32) -> i32", "1."),
            ("llvm.fptoui.sat.i16.f32", "(x: f32) -> u32", "1."),
            ("llvm.fptosi.sat.i32.f32", "(x: i32) -> i32", "1"),
            ("llvm.fptoui.sat.i32.f32", "(x: f32) -> f32", "1."),
            ("llvm.fptosi.sat.v4i32.v4f32", "(x: f32) -> i32", "1."),
            ("llvm.prefetch", "(p: u64, rw: i32, loc: i32, cache: i32)", "0, 0, 3, 1"),
            ("llvm.prefetch.p0", "(p: *const i8, rw: i32, loc: i32)", "std::ptr::null(), 0, 3"),
            ("llvm.prefetch", "(p: *mut i8, rw: i64, loc: i32, cache: i32)", "std::ptr::null_mut(), 0, 3, 1"),
            ("llvm.convert.to.fp16.f32", "(x: f64) -> u16", "1."),
            ("llvm.convert.to.fp16.f64", "(x: f64) -> u32", "1."),
            ("llvm.convert.from.fp16.f32", "(x: u32) -> f32", "1"),
            ("llvm.convert.from.fp16.f64", "(x: u16) -> f32", "1"),
            ("llvm.canonicalize.f32", "(x: f64) -> f64", "1."),
            ("llvm.canonicalize.v2f64", "(x: f64) -> f64", "1."),
            ("llvm.canonicalize.f64", "(x: f64, y: f64) -> f64", "1., 2."),
            ("llvm.is.fpclass.f32", "(x: f32) -> bool", "1."),
            ("llvm.is.fpclass.f64", "(x: f32, mask: i32) -> bool", "1., 1"),
            ("llvm.is.fpclass.f32", "(x: f32, mask: i64) -> bool", "1., 1"),
            ("llvm.is.fpclass.f32", "(x: f32, mask: u32) -> u8", "1., 1"),
            ("llvm.atan2.f32", "(x: f32) -> f32", "1."),
            ("llvm.acos.f32", "(x: f32, y: f32) -> f32", "1., 2."),
            ("llvm.exp10.v2f64", "(x: f64) -> f64", "1."),
            ("llvm.fmuladd.f64", "(x: f64, y: f64) -> f64", "1., 2."),
            ("llvm.fma.f64", "(x: f64, y: f64) -> f64", "1., 2."),
            ("llvm.fma.f32", "(x: f32, y: f32, z: f64) -> f32", "1., 2., 3."),
            ("llvm.pow.f32", "(x: f32, y: f64) -> f32", "1., 2."),
            ("llvm.powi.f32.i32", "(x: f32, y: f32) -> f32", "1., 2."),
            ("llvm.ldexp.f64.i32", "(x: f64, y: i64) -> f64", "1., 2"),
            ("llvm.frexp.f32.i32", "(x: f32) -> f32", "1."),
            ("llvm.frexp.f32.i32", "(x: f32) -> (f32, i64)", "1."),
            ("llvm.frexp.f64.i32", "(x: f32) -> (f32, i32)", "1."),
            ("llvm.sin.v4f32", "(x: f32) -> f32", "1."),
            ("llvm.log2.f64", "(x: f32) -> f64", "1."),
            ("llvm.exp2.f32", "(x: f32, y: f32) -> f32", "1., 2."),
            ("llvm.sqrt.f32", "(x: f32) -> f64", "1."),
            ("llvm.roundeven.v4f32", "(x: f32) -> f32", "1."),
            ("llvm.floor.f64", "(x: f64, y: f64) -> f64", "1., 2."),
            ("llvm.fabs.f32", "(x: f32, y: f32) -> f32", "1., 2."),
            ("llvm.copysign.f32", "(x: f32, y: i32) -> f32", "1., 2"),
            ("llvm.minimum.v4f32", "(x: f32, y: f32) -> f32", "1., 2."),
            ("llvm.maxnum.f64", "(x: f64, y: f64) -> f32", "1., 2."),
            ("llvm.fshl.i32", "(a: u32, b: u32) -> u32", "1, 2"),
            ("llvm.fshr.i64", "(a: u64, b: u64, s: u32) -> u64", "1, 2, 3"),
            ("llvm.bswap.i8", "(x: u8) -> u8", "1"),
            ("llvm.bitreverse.i32", "(x: u32, y: bool) -> u32", "1, false"),
            ("llvm.ctpop.v4i32", "(x: u32) -> u32", "1"),
            ("llvm.abs.i32", "(x: i32) -> i32", "1"),
            ("llvm.smin.i32", "(x: i32, y: i16) -> i32", "1, 2"),
            ("llvm.sadd.sat.i32", "(x: u32, y: u16) -> u32", "1, 2"),
            ("llvm.usub.sat.v4i32", "(x: u32, y: u32) -> u32", "1, 2"),
            ("llvm.uadd.sat.i32", "(x: u32, y: u32) -> f32", "1, 2"),
        ):
            source = f'''
#![feature(link_llvm_intrinsics)]
#![allow(internal_features)]
unsafe extern "llvm-intrinsic" {{
    #[link_name = "{name}"] fn op{signature};
}}
fn main() {{ unsafe {{ std::hint::black_box(op({arguments})); }} }}
'''
            reject(name, source, f"error: invalid signature for {name}")

        for ty in ("f16", "f32", "f64", "f128"):
            name = f"llvm.is.fpclass.{ty}"
            for mask, message in (
                ("std::hint::black_box(1)", f"{name} requires a constant i32 class mask"),
                ("1024", f"unsupported bits in {name} class mask"),
                ("-1", f"unsupported bits in {name} class mask"),
            ):
                source = f'''
#![feature(f16, f128, link_llvm_intrinsics)]
#![allow(internal_features, improper_ctypes)]
unsafe extern "llvm-intrinsic" {{
    #[link_name = "{name}"] fn classify(x: {ty}, mask: i32) -> bool;
}}
fn main() {{ unsafe {{ std::hint::black_box(classify(1., {mask})); }} }}
'''
                reject(name, source, f"error: {message}")

        # Malformed direct declarations must fail before code generation
        # can read a full XMM or YMM register from a smaller argument or result.
        for suffix, signature, arguments in (
            ("sse.movmsk.ps", "(x: f32) -> i32", "0.0"),
            ("sse.movmsk.ps", "(x: F) -> u8", "f"),
            ("sse2.movmsk.pd", "(x: F) -> i32", "f"),
            ("sse41.ptestz", "(x: W, y: W) -> i32", "w, W([0; 4])"),
            ("avx.vtestc.pd", "(x: F, y: F) -> i32", "f, F([0.0; 4])"),
            ("avx.ptestc.256", "(x: W) -> i32", "w"),
            ("sse2.pmovmskb.128", "(x: W) -> i32", "w"),
            ("sse.cmp.ss", "(x: F, y: F, predicate: i32) -> F", "f, F([0.; 4]), 1"),
            ("sse2.cmp.pd", "(x: F, y: F, predicate: i8) -> F", "f, F([0.; 4]), 1"),
            ("sse.comieq.ss", "(x: F, y: F) -> F", "f, F([0.; 4])"),
            ("sse2.ucomilt.sd", "(x: F, y: F) -> i32", "f, F([0.; 4])"),
            ("sse41.dpps", "(x: F, y: F) -> F", "f, F([0.; 4])"),
            ("avx.min.pd.256", "(x: F, y: F) -> F", "f, F([0.; 4])"),
            ("sse.rsqrt.ps", "(x: W) -> F", "w"),
            ("sse2.pmulu.dq", "(x: W, y: W) -> W", "w, W([0; 4])"),
            ("avx2.pmul.dq", "(x: W, y: W) -> W", "w, W([0; 4])"),
            ("sse2.padds.w", "(x: W, y: W) -> W", "w, W([0; 4])"),
            ("sse41.pmaxud", "(x: W, y: W) -> F", "w, W([0; 4])"),
            ("avx2.pminu.d", "(x: W, y: W) -> W", "w, W([0; 4])"),
            ("sse.add.ss", "(x: F) -> F", "f"),
            ("sse.div.ss", "(x: F, y: W) -> F", "f, w"),
            ("sse2.mul.sd", "(x: F, y: F) -> F", "f, F([1.; 4])"),
            ("sse2.sqrt.sd", "(x: F, y: F) -> F", "f, F([1.; 4])"),
            ("sse.sqrt.ps", "(x: F) -> W", "f"),
            ("avx.sqrt.ps.256", "(x: F) -> F", "f"),
            ("sse.cvtsi2ss", "(x: F, n: i64) -> F", "f, 1"),
            ("sse.cvtsi642ss", "(x: F, n: i32) -> F", "f, 1"),
            ("sse2.cvtsi2sd", "(x: F, n: i32) -> F", "f, 1"),
            ("sse2.cvtss2sd", "(x: F, y: F) -> F", "f, F([0.; 4])"),
            ("sse2.cvtsd2ss", "(x: F, y: F) -> F", "f, F([0.; 4])"),
            ("sse41.round.ss", "(x: F, n: i32) -> F", "f, 1"),
            ("sse41.round.ps", "(x: F, n: i8) -> F", "f, 1"),
            ("avx.round.ps.256", "(x: F, n: i32) -> F", "f, 1"),
            ("sse2.cvtdq2ps", "(x: F) -> F", "f"),
            ("sse2.cvtpd2ps", "(x: F) -> F", "f"),
            ("sse2.cvtps2pd", "(x: F) -> F", "f"),
            ("avx.cvtdq2.ps.256", "(x: W) -> F", "w"),
            ("avx.cvt.pd2.ps.256", "(x: F) -> F", "f"),
            ("avx.movmsk.ps.256", "(x: F) -> i32", "f"),
            ("avx.movmsk.pd.256", "(x: F) -> i32", "f"),
            ("avx2.pmovmskb", "(x: W) -> i32", "w"),
            ("fma.vfmaddsub.ps", "(x: F, y: F) -> F", "f, F([0.; 4])"),
            ("fma.vfmaddsub.ps", "(x: F, y: F, z: W) -> F", "f, F([0.; 4]), w"),
            ("fma.vfmaddsub.ps.256", "(x: F, y: F, z: F) -> F", "f, F([0.; 4]), F([0.; 4])"),
            ("sse3.addsub.ps", "(x: F, y: W) -> F", "f, w"),
            ("avx.hadd.ps.256", "(x: F, y: F) -> F", "f, F([0.; 4])"),
            ("ssse3.phsub.sw.128", "(x: W, y: W) -> W", "w, W([0; 4])"),
            ("avx2.phadd.d", "(x: W, y: W) -> W", "w, W([0; 4])"),
            ("sse3.hadd.pd", "(x: F, y: W) -> F", "f, w"),
            ("sse3.hsub.ps", "(x: F, y: W) -> F", "f, w"),
            ("sse3.hsub.pd", "(x: F, y: W) -> F", "f, w"),
            ("sse3.hadd.ps", "(x: F) -> F", "f"),
            ("sse3.hadd.ps", "(x: F, y: W) -> F", "f, w"),
            ("avx2.pslli.d", "(x: W, n: i32) -> W", "w, 1"),
            ("avx2.psrai.w", "(x: W, n: i32) -> W", "w, 1"),
            ("avx2.psrli.q", "(x: W, n: i32) -> W", "w, 1"),
            ("sse2.pslli.w", "(x: W, n: i32) -> W", "w, 3"),
            ("sse2.psrli.q", "(x: W, n: i32) -> W", "w, 3"),
            ("sse2.psrli.d", "(x: W, n: i8) -> W", "w, 3"),
            ("sse2.psrai.d", "(x: W, n: i32) -> F", "w, 3"),
            ("sse2.pslli.d", "(x: W, n: i8) -> W", "w, 3"),
            ("sse2.pslli.d", "(x: W, n: i32) -> F", "w, 3"),
        ):
            name = "llvm.x86." + suffix
            source = f'''
#![feature(link_llvm_intrinsics, simd_ffi, repr_simd)]
#![allow(internal_features, improper_ctypes, unused_variables)]
#[repr(simd)] struct F([f32; 4]);
#[repr(simd)] struct W([u32; 4]);
unsafe extern "llvm-intrinsic" {{
    #[link_name = "{name}"] fn bad{signature};
}}
fn main() {{
    let f = F([0.0; 4]);
    let w = W([0; 4]);
    unsafe {{ std::hint::black_box(bad({arguments})); }}
}}
'''
            reject(name, source, f"error: invalid signature for {name}")

        # Inspect the three AVX masks even on a baseline runner. The
        # direct runtime tests separately compare each result to stdarch.
        for suffix, lanes, feature, opcode in (
            ("avx.movmsk.ps.256", "f32; 8", "avx", "c5 fc 50 c0"),
            ("avx.movmsk.pd.256", "f64; 4", "avx", "c5 fd 50 c0"),
            ("avx2.pmovmskb", "i8; 32", "avx2", "c5 fd d7 c0"),
        ):
            name = "llvm.x86." + suffix
            source = f'''
#![feature(link_llvm_intrinsics, simd_ffi, repr_simd)]
#![allow(internal_features, improper_ctypes)]
#[repr(simd)] pub struct V([{lanes}]);
unsafe extern "llvm-intrinsic" {{
    #[link_name = "{name}"] fn mask(a: V) -> i32;
}}
#[unsafe(no_mangle)]
pub fn probe(a: V) -> i32 {{ unsafe {{ mask(a) }} }}
'''
            baseline = ("--crate-type=lib", "-Ctarget-cpu=x86-64", "-Ccodegen-units=1")
            reject(name, source, f"error: {name} requires target feature {feature}",
                   (*baseline, f"-Ctarget-feature=-{feature}"))
            local = source.replace("pub fn probe", f'#[target_feature(enable="{feature}")] pub fn probe')
            for level, flags, code in ((0, f"-{feature}", local), (3, f"+{feature}", source)):
                subprocess.run([*cmd, "--edition=2024", *baseline, f"-Copt-level={level}",
                                f"-Ctarget-feature={flags}", "--emit=obj", "-o", "mask.o", "-"],
                               env=env, cwd=folder, input=code, text=True, check=True)
                asm = subprocess.check_output(["objdump", "-d", "mask.o"], cwd=folder, text=True)
                if opcode not in asm:
                    raise SystemExit(f"Missing native {name} instruction at O{level}")

        # Dynamic counts stay 32-bit even for the legacy "immediate" names.
        name = "llvm.x86.avx2.pslli.d"
        source = '''
#![feature(link_llvm_intrinsics, repr_simd, simd_ffi)]
#![allow(internal_features, improper_ctypes)]
#[repr(simd)] pub struct V([i32; 8]);
unsafe extern "llvm-intrinsic" {
    #[link_name="llvm.x86.avx2.pslli.d"] fn shift(x: V, n: i32) -> V;
}
#[unsafe(no_mangle)]
pub fn probe(x: V, n: i32) -> V { unsafe { shift(x, n) } }
'''
        flags = ("--crate-type=lib", "-Ctarget-cpu=x86-64", "-Ctarget-feature=-avx2")
        reject(name, source, f"error: {name} requires target feature avx2", flags)
        code = source.replace("pub fn probe", '#[target_feature(enable="avx2")] pub fn probe')
        subprocess.run([*cmd, "--edition=2024", *flags, "--emit=obj", "-o", "shift.o", "-"],
                       env=env, cwd=folder, input=code, text=True, check=True)
        asm = subprocess.check_output(["objdump", "-d", "-M", "intel", "shift.o"], cwd=folder, text=True)
        if "vpslld ymm0,ymm0,xmm1" not in " ".join(asm.split()):
            raise SystemExit("Missing dynamic AVX2 shift")

        # The same 128-bit name supports legacy and AVX-only predicates.
        # Check the boundary with crate-wide AVX disabled.
        for suffix, lanes in (("sse.cmp.ss", "f32; 4"), ("sse.cmp.ps", "f32; 4"),
                              ("sse2.cmp.sd", "f64; 2"), ("sse2.cmp.pd", "f64; 2")):
            name = f"llvm.x86.{suffix}"
            source = f'''
#![feature(link_llvm_intrinsics, repr_simd, simd_ffi)]
#![allow(internal_features, improper_ctypes)]
#[repr(simd)] pub struct F([{lanes}]);
unsafe extern "llvm-intrinsic" {{
    #[link_name = "{name}"] fn compare(a: F, b: F, predicate: i8) -> F;
}}
#[unsafe(no_mangle)]
pub fn probe(a: F, b: F) -> F {{ unsafe {{ compare(a, b, 8) }} }}
'''
            flags = ("--crate-type=lib", "-Ctarget-cpu=x86-64", "-Ctarget-feature=-avx")
            reject(name, source, f"error: {name} predicate 8 requires target feature avx", flags)
            for avx in (False, True):
                code = (source.replace("pub fn probe", '#[target_feature(enable="avx")] pub fn probe')
                        if avx else source.replace("compare(a, b, 8)", "compare(a, b, 7)"))
                subprocess.run([*cmd, "--edition=2024", *flags, "--emit=obj", "-o", "cmp.o", "-"],
                               env=env, cwd=folder, input=code, text=True, check=True)
                asm = subprocess.check_output(["objdump", "-d", "cmp.o"], cwd=folder, text=True)
                if ("vcmp" in asm) != avx or "cmp" not in asm.split("<probe>:")[-1]:
                    raise SystemExit(f"Wrong instruction set for {name} (avx={avx})")

        # ROUNDSS/SD copy high lanes from a separate first operand.
        for suffix, lanes, feature in (
            ("sse41.round.ss", "f32; 4", "sse4.1"),
            ("sse41.round.sd", "f64; 2", "sse4.1"),
            ("sse41.round.ps", "f32; 4", "sse4.1"),
            ("sse41.round.pd", "f64; 2", "sse4.1"),
            ("avx.round.ps.256", "f32; 8", "avx"),
            ("avx.round.pd.256", "f64; 4", "avx"),
        ):
            name = f"llvm.x86.{suffix}"
            scalar = suffix.endswith((".ss", ".sd"))
            params, values = ("a: F, b: F", "a, b") if scalar else ("a: F", "a")
            source = f'''
#![feature(link_llvm_intrinsics, simd_ffi, repr_simd)]
#![allow(internal_features, improper_ctypes)]
#[repr(simd)] pub struct F([{lanes}]);
unsafe extern "llvm-intrinsic" {{
    #[link_name = "{name}"] fn round({params}, mode: i32) -> F;
}}
#[unsafe(no_mangle)]
pub fn probe({params}, _mode: i32) -> F {{ unsafe {{ round({values}, 8) }} }}
'''
            flags = ("--crate-type=lib", "-Ctarget-cpu=x86-64")
            reject(name, source, f"error: {name} requires target feature {feature}",
                   (*flags, f"-Ctarget-feature=-{feature}"))
            reject(name, source.replace(", 8)", ", _mode)"), "error: SIMD instruction requires a constant control",
                   (*flags, f"-Ctarget-feature=+{feature}"))

        # Check exact source/destination register widths even without AVX.
        for suffix, src, dst, expected in (
            ("sse.sqrt.ss", "f32; 4", "f32; 4", "sqrtss xmm0,xmm0"),
            ("sse.sqrt.ps", "f32; 4", "f32; 4", "sqrtps xmm0,xmm0"),
            ("sse2.sqrt.sd", "f64; 2", "f64; 2", "sqrtsd xmm0,xmm0"),
            ("sse2.sqrt.pd", "f64; 2", "f64; 2", "sqrtpd xmm0,xmm0"),
            ("avx.sqrt.ps.256", "f32; 8", "f32; 8", "vsqrtps ymm0,ymm0"),
            ("avx.sqrt.pd.256", "f64; 4", "f64; 4", "vsqrtpd ymm0,ymm0"),
            ("sse2.cvtdq2ps", "i32; 4", "f32; 4", "cvtdq2ps xmm0,xmm0"),
            ("sse2.cvtdq2pd", "i32; 4", "f64; 2", "cvtdq2pd xmm0,xmm0"),
            ("sse2.cvtps2pd", "f32; 4", "f64; 2", "cvtps2pd xmm0,xmm0"),
            ("sse2.cvtpd2ps", "f64; 2", "f32; 4", "cvtpd2ps xmm0,xmm0"),
            ("avx.cvtdq2.ps.256", "i32; 8", "f32; 8", "vcvtdq2ps ymm0,ymm0"),
            ("avx.cvtdq2.pd.256", "i32; 4", "f64; 4", "vcvtdq2pd ymm0,xmm0"),
            ("avx.cvt.ps2.pd.256", "f32; 4", "f64; 4", "vcvtps2pd ymm0,xmm0"),
            ("avx.cvt.pd2.ps.256", "f64; 4", "f32; 4", "vcvtpd2ps xmm0,ymm0"),
        ):
            name = f"llvm.x86.{suffix}"
            source = f'''
#![feature(link_llvm_intrinsics, simd_ffi, repr_simd)]
#![allow(internal_features, improper_ctypes)]
#[repr(simd)] pub struct Input([{src}]);
#[repr(simd)] pub struct Output([{dst}]);
unsafe extern "llvm-intrinsic" {{
    #[link_name = "{name}"] fn unary(a: Input) -> Output;
}}
#[unsafe(no_mangle)]
pub fn probe(a: Input) -> Output {{ unsafe {{ unary(a) }} }}
'''
            flags = ["--crate-type=lib", "-Copt-level=3", "-Ctarget-cpu=x86-64"]
            if suffix.startswith("avx."):
                reject(name, source, f"error: {name} requires target feature avx", (*flags, "-Ctarget-feature=-avx"))
                flags.append("-Ctarget-feature=+avx")
            subprocess.run([*cmd, "--edition=2024", *flags, "--emit=obj", "-o", "unary.o", "-"],
                           env=env, cwd=folder, input=source, text=True, check=True)
            asm = subprocess.check_output(["objdump", "-d", "-M", "intel", "unary.o"], cwd=folder, text=True)
            mnemonic, registers = expected.split()
            if not any(mnemonic in line.split() and registers in "".join(line.split())
                       for line in asm.splitlines()):
                raise SystemExit(f"Missing {expected} for {name}")

        # Compile on every host. Runtime tests guard execution with CPUID.
        for feature, suffix, lanes in (
            ("sse4.1", "pminud", "u32; 4"), ("avx2", "paddus.b", "u8; 32"),
            ("sse3", "hadd.ps", "f32; 4"), ("sse3", "hadd.pd", "f64; 2"),
            ("sse3", "hsub.ps", "f32; 4"), ("sse3", "hsub.pd", "f64; 2"),
            ("sse3", "addsub.ps", "f32; 4"), ("avx", "hadd.ps.256", "f32; 8"),
            ("ssse3", "phsub.sw.128", "i16; 8"), ("avx2", "phadd.d", "i32; 8"),
            ("fma", "vfmaddsub.ps", "f32; 4"), ("fma", "vfmaddsub.pd", "f64; 2"),
            ("fma", "vfmaddsub.ps.256", "f32; 8"), ("fma", "vfmaddsub.pd.256", "f64; 4"),
        ):
            name = f"llvm.x86.{feature.replace('.', '')}.{suffix}"
            params, values = ("a: F, b: F, c: F", "a, b, c") if feature == "fma" else ("a: F, b: F", "a, b")
            source = f'''
#![feature(link_llvm_intrinsics, simd_ffi, repr_simd)]
#![allow(internal_features, improper_ctypes)]
#[repr(simd)] pub struct F([{lanes}]);
unsafe extern "llvm-intrinsic" {{
    #[link_name = "{name}"] fn operation({params}) -> F;
}}
#[unsafe(no_mangle)]
pub fn probe({params}) -> F {{ unsafe {{ operation({values}) }} }}
'''
            release = ("--crate-type=lib", "-Copt-level=3", "-Ctarget-cpu=x86-64")
            reject(name, source, f"error: {name} requires target feature {feature}",
                   (*release, f"-Ctarget-feature=-{feature}"))
            for flags, code in (
                (f"+{feature}", source),
                (f"-{feature}", source.replace("pub fn probe", f'#[target_feature(enable="{feature}")] pub fn probe')),
            ):
                subprocess.run([*cmd, "--edition=2024", *release, f"-Ctarget-feature={flags}",
                                "--emit=obj", "-o", "horizontal.o", "-"],
                               env=env, cwd=folder, input=code, text=True, check=True)
                if feature == "fma":
                    asm = subprocess.check_output(["objdump", "-d", "horizontal.o"], cwd=folder, text=True)
                    mnemonic = "vfmaddsub213" + suffix.split(".")[1]
                    reg = "%ymm" if suffix.endswith(".256") else "%xmm"
                    if not any(mnemonic in line and reg in line for line in asm.splitlines()):
                        raise SystemExit(f"Missing {mnemonic} {reg} for {name}")

        # Both assignments must reach the intrinsic. Choosing the last
        # constant in MIR would silently change the other branch's result.
        for width in (128, 256):
            name = f"llvm.x86.vcvtps2ph.{width}"
            source = f'''
#![feature(link_llvm_intrinsics, simd_ffi, repr_simd)]
#![allow(internal_features, improper_ctypes)]
use std::arch::x86_64::*;
#[repr(simd)]
struct Half([i16; 8]);
unsafe extern "llvm-intrinsic" {{
    #[link_name = "{name}"] fn convert(x: __m{width}, mode: i32) -> Half;
}}
#[target_feature(enable = "f16c")]
unsafe fn probe(x: __m{width}, up: bool) -> Half {{
    let mode = if up {{ 2 }} else {{ 1 }};
    unsafe {{ convert(x, mode) }}
}}
fn main() {{
    unsafe {{ std::hint::black_box(probe(std::mem::zeroed(), std::hint::black_box(true))); }}
}}
'''
            reject(name, source, "error: F16C conversion requires a constant rounding mode")

        # A branch-merged byte is not the IMM8 as i8 cast used by stdarch.
        name = "llvm.x86.sse42.pcmpistri128"
        source = f'''
#![feature(link_llvm_intrinsics, simd_ffi, repr_simd)]
#![allow(internal_features, improper_ctypes)]
#[repr(simd)]
struct Bytes([i8; 16]);
unsafe extern "llvm-intrinsic" {{
    #[link_name = "{name}"] fn search(a: Bytes, b: Bytes, mode: i8) -> i32;
}}
fn main() {{
    let mode = if std::hint::black_box(true) {{ 0 }} else {{ 1 }};
    unsafe {{ std::hint::black_box(search(Bytes([1; 16]), Bytes([2; 16]), mode)); }}
}}
'''
        reject(name, source, "error: SSE4.2 string comparison requires a constant control")

        name = "llvm.x86.xabort"
        source = f'''
#![feature(link_llvm_intrinsics)]
#![allow(internal_features)]
unsafe extern "llvm-intrinsic" {{
    #[link_name = "{name}"] fn abort(code: i8);
}}
fn main() {{
    let code = if std::hint::black_box(true) {{ 3 }} else {{ 7 }};
    unsafe {{ abort(code) }}
}}
'''
        reject(name, source, "error: XABORT requires a constant control")

        # The default floating-point environment masks accidental rint
        # calls. Inspect each width separately, including widened f16.
        def check_rounding(label, suffix, source, *flags):
            obj = Path(folder) / f"{label}-round.o"
            subprocess.run([*cmd, *flags, "--edition=2024", "--crate-type=lib", "-Ccodegen-units=1",
                            "--emit=obj", "-o", obj, "-"],
                           input=source, text=True, env=env, cwd=folder, check=True)
            output = subprocess.check_output(["gcc-nm", "--undefined-only", obj],
                                             env=env, cwd=folder, text=True)
            symbols = {name.partition("@")[0] for name in output.split()}
            if f"roundeven{suffix}" not in symbols or symbols & {f"rint{suffix}", f"nearbyint{suffix}"}:
                raise SystemExit(f"Expected mode-independent {label} rounding")

        # On SSE4.1 and newer, nearest can lower to a single instruction.
        # Force the baseline fallback while inspecting scalar libcall names.
        for lane, suffix in (("f32", "f"), ("f64", "")):
            check_rounding(f"scalar-{lane}", suffix, f"""
#[unsafe(no_mangle)]
pub fn nearest(x: {lane}) -> {lane} {{ x.round_ties_even() }}
""", "-Ctarget-cpu=x86-64", "-Ctarget-feature=-sse4.1")
        # Test the CLIF fallback independently of the host Rust sysroot.
        # A C caller sets the rounding mode, then calls the emitted operations.
        rounding = Path(__file__).resolve().with_name("test-rounding.c")
        for level in (0, 3):
            obj = Path(folder) / f"ties-{level}.o"
            exe = Path(folder) / f"ties-{level}"
            subprocess.run([*cmd, "--edition=2024", "--crate-type=lib", "-Ccodegen-units=1",
                            "-Ctarget-cpu=x86-64", "-Ctarget-feature=-sse4.1", "-Cpanic=abort",
                            f"-Copt-level={level}", "--emit=obj", "-o", obj, "-"],
                           input="""#![no_std]
#![feature(link_llvm_intrinsics)]
#![allow(internal_features)]
unsafe extern "llvm-intrinsic" {
    #[link_name = "llvm.roundeven.f32"] fn even32(x: f32) -> f32;
    #[link_name = "llvm.roundeven.f64"] fn even64(x: f64) -> f64;
    #[link_name = "llvm.nearbyint.f32"] fn nearby32(x: f32) -> f32;
    #[link_name = "llvm.nearbyint.f64"] fn nearby64(x: f64) -> f64;
}
#[unsafe(no_mangle)]
pub extern "C" fn ties32(x: f32) -> f32 { unsafe { even32(x) } }
#[unsafe(no_mangle)]
pub extern "C" fn ties64(x: f64) -> f64 { unsafe { even64(x) } }
#[unsafe(no_mangle)]
pub extern "C" fn ambient32(x: f32) -> f32 { unsafe { nearby32(x) } }
#[unsafe(no_mangle)]
pub extern "C" fn ambient64(x: f64) -> f64 { unsafe { nearby64(x) } }
""", text=True, env=env, cwd=folder, check=True)
            subprocess.run(["gcc", "-std=c11", "-fuse-ld=bfd", "-frounding-math",
                            rounding, obj, "-lm", "-o", exe], env=env, cwd=folder, check=True)
            if subprocess.run([exe], env=env, cwd=folder, timeout=10).returncode:
                raise SystemExit(f"Incorrect roundeven or nearbyint at opt-level {level}")

        check_rounding("scalar-f128", "f128", """#![feature(f128)]
#[unsafe(no_mangle)]
pub fn nearest(x: f128) -> f128 { x.round_ties_even() }
""")
        for lane, suffix in (("f16", "f"), ("f32", "f"), ("f64", "")):
            check_rounding(f"simd-{lane}", suffix, f"""#![feature(portable_simd, f16)]
use std::simd::{{Simd, StdFloat}};
#[unsafe(no_mangle)]
pub fn nearest(x: [{lane}; 4]) -> [{lane}; 4] {{
    Simd::from_array(x).round_ties_even().to_array()
}}
""")

        direct = ("direct-reductions", "x86-direct", "x86-arithmetic", "x86-shift", "x86-packed", "direct-floats", "direct-frexp", "direct-casts", "direct-overflow", "direct-shifts", "direct-cmp", "direct-fixed",
                  "generic-floats", "funnel-shifts", "core-apis", "collections-apis")
        for test in (*direct, "simd", "vnni", "x86-bits", "neconvert",
                     "x86-hardware", "simd-generic", "simd-extended"):
            binary = Path(folder) / test
            for level in ((0, 3) if test in direct else (0,)):
                subprocess.run(
                    [*cmd, "--edition=2024", f"-Copt-level={level}", "-Clinker=gcc",
                     "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd",
                     *(["--cfg", "rustle_wide"] if test in ("direct-fixed", "direct-frexp") else []),
                     Path(__file__).resolve().with_name(f"test-{test}.rs"), "-o", binary],
                    env=env, cwd=folder, check=True)
                subprocess.run([binary], cwd=folder, check=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("source", type=Path, nargs="?", help="staged rustc_codegen_cranelift directory")
    action.add_argument("--verify", type=Path, nargs=2, metavar=("RUSTC", "BACKEND"),
                        help="test SIMD and rejection of unknown intrinsics")
    args = parser.parse_args()
    if args.verify:
        verify(*args.verify)
    else:
        patch(args.source)
