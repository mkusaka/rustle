"""Generate EVEX register operations with per-intrinsic mask and control positions."""
import json


def forms():
    # Argument order follows stdarch. Vectors are loaded in order into
    # registers 0..2, independent of where the immediates are declared.
    # The last element specifies the register holding the result.
    table = {}
    for bits, reg in ((128, "xmm"), (256, "ymm"), (512, "zmm")):
        sae = "s" if bits == 512 else ""
        rounding = "r" if bits == 512 else ""
        half = "ymm" if bits == 512 else "xmm"
        table[f"mask.vcvtps2ph.{bits}"] = (
            "vivk", f"vcvtps2ph {half}1{{k1}}, {reg}0@round, @imm", 1)
        for size in ("ps", "pd"):
            name = f"{size}.{bits}"
            table[f"fpclass.{name}"] = ("vi", f"vfpclass{size} k2, {reg}0, @imm", "mask")
            table[f"mask.cmp.{name}"] = (
                "vvik" + sae, f"vcmp{size} k2{{k1}}, {reg}0, {reg}1@round, @imm", "mask")
            for op in ("reduce", "rndscale", "getmant"):
                table[f"mask.{op}.{name}"] = (
                    "vivk" + sae, f"v{op}{size} {reg}1{{k1}}, {reg}0@round, @imm", 1)
            table[f"mask.range.{name}"] = (
                "vvivk" + sae, f"vrange{size} {reg}2{{k1}}, {reg}0, {reg}1@round, @imm", 2)
            table[f"mask.scalef.{name}"] = (
                "vvvk" + rounding, f"vscalef{size} {reg}2{{k1}}, {reg}0, {reg}1@round", 2)
            for mode, zero in (("mask", ""), ("maskz", "{z}")):
                table[f"{mode}.fixupimm.{name}"] = (
                    "vvvik" + sae, f"vfixupimm{size} {reg}0{{k1}}{zero}, {reg}1, {reg}2@round, @imm", 0)
    table["mask.vcvtph2ps.512"] = ("vvks", "vcvtph2ps zmm1{k1}, ymm0@round", 1)
    for size, typ in (("ss", "f32"), ("sd", "f64")):
        table[f"mask.fpclass.{size}"] = ("vik", f"vfpclass{size} k2{{k1}}, xmm0, @imm", "mask")
        table[f"mask.cmp.{size}"] = ("vviks", f"vcmp{size} k2{{k1}}, xmm0, xmm1@round, @imm", "mask")
        table[f"vcomi.{size}"] = ("vvis", f"vcmp{size} k2, xmm0, xmm1@round, @imm", "mask")
        table[f"vfmadd.{typ}"] = ("vvvr", f"vfmadd213{size} xmm0, xmm1, xmm2@round", 0)
        for op in ("add", "sub", "mul", "div", "min", "max", "scalef", "sqrt", "getexp"):
            suffix = ".round" if op in ("add", "sub", "mul", "div", "min", "max") else ""
            control = "s" if op in ("min", "max", "getexp") else "r"
            table[f"mask.{op}.{size}{suffix}"] = (
                "vvvk" + control, f"v{op}{size} xmm2{{k1}}, xmm0, xmm1@round", 2)
        for op in ("rcp14", "rsqrt14"):
            table[f"{op}.{size}"] = ("vvvk", f"v{op}{size} xmm2{{k1}}, xmm0, xmm1", 2)
        for op in ("reduce", "rndscale", "getmant", "range"):
            table[f"mask.{op}.{size}"] = (
                "vvivks" if op == "getmant" else "vvvkis",
                f"v{op}{size} xmm2{{k1}}, xmm0, xmm1@round, @imm", 2)
        for mode, zero in (("mask", ""), ("maskz", "{z}")):
            table[f"{mode}.fixupimm.{size}"] = (
                "vvviks", f"vfixupimm{size} xmm0{{k1}}{zero}, xmm1, xmm2@round, @imm", 0)
        for int_type in ("si", "usi"):
            for bits, reg in ((32, "eax"), (64, "rax")):
                suffix = "" if bits == 32 else "64"
                table[f"vcvt{size}2{int_type}{bits}"] = (
                    "vr", f"vcvt{size}2{int_type} {reg}, xmm0@round", "int")
                table[f"cvtt{size}2{int_type}{suffix}"] = (
                    "vs", f"vcvtt{size}2{int_type} {reg}, xmm0@round", "int")
                if size == "sd" and bits == 32:
                    continue
                name = f"cvtsi2{size}{bits}" if int_type == "si" else f"cvtusi{suffix}2{size}"
                src = "edi" if bits == 32 else "rdi"
                table[name] = ("vgr", f"vcvt{int_type}2{size} xmm0, xmm0, {src}@round", 0)
    table["mask.cvtss2sd.round"] = ("vvvks", "vcvtss2sd xmm2{k1}, xmm0, xmm1@round", 2)
    table["mask.cvtsd2ss.round"] = ("vvvkr", "vcvtsd2ss xmm2{k1}, xmm0, xmm1@round", 2)
    return table


def fp16_forms():
    table = {}
    extra = {}
    for bits, reg in ((128, "xmm"), (256, "ymm"), (512, "zmm")):
        sae = "s" if bits == 512 else ""
        rounding = "r" if bits == 512 else ""
        half = "ymm" if bits == 512 else "xmm"
        # The lane mask on a full 512-bit FP16 vector uses 32 bits.
        extra[f"avx512.vpshufbitqmb.{bits}"] = (
            "vv", f"vpshufbitqmb k2, {reg}0, {reg}1", f"mask{bits // 8}")
        table[f"fpclass.ph.{bits}"] = ("vi", f"vfpclassph k2, {reg}0, @imm", f"mask{bits // 16}")
        table[f"mask.cmp.ph.{bits}"] = (
            "vvik" + sae, f"vcmpph k2{{k1}}, {reg}0, {reg}1@round, @imm", f"mask{bits // 16}")
        for op in ("reduce", "rndscale", "getmant"):
            table[f"mask.{op}.ph.{bits}"] = (
                "vivk" + sae, f"v{op}ph {reg}1{{k1}}, {reg}0@round, @imm", 1)
        table[f"mask.scalef.ph.{bits}"] = (
            "vvvk" + rounding, f"vscalefph {reg}2{{k1}}, {reg}0, {reg}1@round", 2)
        for op in ("getexp", "rcp", "rsqrt"):
            table[f"mask.{op}.ph.{bits}"] = (
                "vvk" + (sae if op == "getexp" else ""), f"v{op}ph {reg}1{{k1}}, {reg}0@round", 1)
        for op in ("min", "max"):
            table[f"{op}.ph.{bits}"] = ("vv" + sae, f"v{op}ph {reg}0, {reg}0, {reg}1@round", 0)
        for op in ("vfmul", "vfcmul", "vfmadd", "vfcmadd"):
            for mode, zero in (("mask", ""), ("maskz", "{z}")):
                if zero and op.endswith("mul"):
                    continue
                table[f"{mode}.{op}.cph.{bits}"] = (
                    "vvvk" + rounding, f"{op}cph {reg}2{{k1}}{zero}, {reg}0, {reg}1@round", 2)
                if bits == 128:
                    table[f"{mode}.{op}.csh"] = (
                        "vvvkr", f"{op}csh xmm2{{k1}}{zero}, xmm0, xmm1@round", 2)
        for prefix, modifier in (("s", ""), ("u", "u")):
            for width, src, dest in ((16, "w", reg), (32, "dq", half), (64, "qq", "xmm")):
                n = bits // width
                if n < 8:
                    table[f"mask.vcvt{modifier}{src}2ph.{bits}"] = (
                        "vvk", f"vcvt{modifier}{src}2ph {dest}1{{k1}}, {reg}0", 1)
                else:
                    extra[f"avx512.{prefix}itofp.round.v{n}f16.v{n}i{width}"] = (
                        "vr", f"vcvt{modifier}{src}2ph {dest}0, {reg}0@round", 0)
                for convert in ("vcvt", "vcvtt"):
                    op = f"{convert}ph2{modifier}{src}"
                    table[f"mask.{op}.{bits}"] = (
                        "vvk" + (rounding if convert == "vcvt" else sae),
                        f"{op} {reg}1{{k1}}, {dest}0@round", 1)
        for op, src, dst, control in (("vcvtps2phx", reg, half, rounding),
                                       ("vcvtpd2ph", reg, "xmm", rounding),
                                       ("vcvtph2psx", half, reg, sae),
                                       ("vcvtph2pd", "xmm", reg, sae)):
            table[f"mask.{op}.{bits}"] = ("vvk" + control, f"{op} {dst}1{{k1}}, {src}0@round", 1)

    for op in ("add", "sub", "mul", "div"):
        table[f"{op}.ph.512"] = ("vvr", f"v{op}ph zmm0, zmm0, zmm1@round", 0)
    table["sqrt.ph.512"] = ("vr", "vsqrtph zmm0, zmm0@round", 0)
    table["vfmadd.ph.512"] = ("vvvr", "vfmadd213ph zmm0, zmm1, zmm2@round", 0)
    table["vfmaddsub.ph.512"] = ("vvvr", "vfmaddsub213ph zmm0, zmm1, zmm2@round", 0)
    table["vfmadd.f16"] = ("vvvr", "vfmadd213sh xmm0, xmm1, xmm2@round", 0)
    table["mask.fpclass.sh"] = ("vik", "vfpclasssh k2{k1}, xmm0, @imm", "mask")
    table["mask.cmp.sh"] = ("vviks", "vcmpsh k2{k1}, xmm0, xmm1@round, @imm", "mask")
    table["vcomi.sh"] = ("vvis", "vcmpsh k2, xmm0, xmm1@round, @imm", "mask")
    for op in ("add", "sub", "mul", "div", "min", "max", "scalef", "sqrt", "getexp", "rcp", "rsqrt"):
        suffix = ".round" if op in ("add", "sub", "mul", "div", "min", "max") else ""
        control = "s" if op in ("min", "max", "getexp") else "r"
        if op in ("rcp", "rsqrt"):
            control = ""
        table[f"mask.{op}.sh{suffix}"] = ("vvvk" + control, f"v{op}sh xmm2{{k1}}, xmm0, xmm1@round", 2)
    for op in ("reduce", "rndscale", "getmant"):
        table[f"mask.{op}.sh"] = (
            "vvivks" if op == "getmant" else "vvvkis", f"v{op}sh xmm2{{k1}}, xmm0, xmm1@round, @imm", 2)
    for int_type in ("si", "usi"):
        for bits, reg in ((32, "eax"), (64, "rax")):
            suffix = "" if bits == 32 else "64"
            for op, control in (("vcvt", "r"), ("vcvtt", "s")):
                table[f"{op}sh2{int_type}{bits}"] = ("v" + control, f"{op}sh2{int_type} {reg}, xmm0@round", "int")
            src = "edi" if bits == 32 else "rdi"
            table[f"vcvt{int_type}{suffix}2sh"] = ("vgr", f"vcvt{int_type}2sh xmm0, xmm0, {src}@round", 0)
    for op, control in (("vcvtss2sh", "r"), ("vcvtsd2sh", "r"), ("vcvtsh2ss", "s"), ("vcvtsh2sd", "s")):
        table[f"mask.{op}.round"] = ("vvvk" + control, f"{op} xmm2{{k1}}, xmm0, xmm1@round", 2)
    extra.update({f"avx512fp16.{key}": value for key, value in table.items()})
    return extra


def generate(source):
    arms = []
    cases = {f"avx512.{key}": value for key, value in forms().items()}
    cases.update(fp16_forms())
    for name, (roles, code, result) in cases.items():
        symbol = f'"llvm.x86.{name}"'
        if symbol in source:
            raise SystemExit("Unexpected EVEX intrinsic, check compiler revision")
        if result == "mask64":
            code += "\nkmovq rax, k2"
        elif result == "mask32":
            code += "\nkmovd eax, k2"
        elif isinstance(result, str) and result.startswith("mask"):
            code += "\nkmovw eax, k2"
        dest = result if isinstance(result, int) else -1
        arms.append(f'        {symbol} => Some(("{roles}", {json.dumps(code)}, {dest})),')
    return """
    let evex = match intrinsic {
""" + "\n".join(arms) + r"""
        _ => None,
    };
    if let Some((roles, template, result)) = evex {
        use X86InlineAsmReg as Reg;
        let input = |r, value| CInlineAsmOperand::In {
            reg: InlineAsmRegOrRegClass::Reg(InlineAsmReg::X86(r)), value,
        };
        let slot = CPlace::new_stack_slot(fx, ret.layout());
        let mut operands = vec![input(Reg::cx, slot.to_ptr().get_addr(fx))];
        let mut asm = String::new();
        let mut vectors = 0;
        let mut suffix = "";
        let mut imm = String::new();
        assert_eq!(roles.len(), args.len(), "unexpected argument count for {intrinsic}");
        for (role, arg) in roles.bytes().zip(args) {
            if matches!(role, b'i' | b's' | b'r') {
                let Some(n) = control(fx, &arg.node) else {
                    fx.tcx.dcx().span_fatal(span, "EVEX instruction requires a constant control");
                };
                match (role, n) {
                    // Only the 512-bit form has SAE. stdarch puts NO_EXC
                    // in bit 3, which the hardware immediate ignores.
                    (b'i', _) if intrinsic == "llvm.x86.avx512.mask.vcvtps2ph.512" && n & 8 != 0 => {
                        suffix = ", {sae}";
                        imm = (n & 7).to_string();
                    }
                    (b'i', _) => imm = n.to_string(),
                    (_, 4) => {}
                    // SAE has no rounding direction. stdarch also accepts the
                    // no-exception bit combined with current direction (12).
                    (b's', 8 | 12) => suffix = ", {sae}",
                    (b'r', 8..=11) => suffix = [", {rn-sae}", ", {rd-sae}", ", {ru-sae}", ", {rz-sae}"][usize::from(n-8)],
                    _ => fx.tcx.dcx().span_fatal(span, "invalid EVEX rounding mode"),
                }
                continue;
            }
            let value = codegen_operand(fx, &arg.node);
            match role {
                b'k' | b'g' => {
                    operands.push(input(Reg::di, value.load_scalar(fx)));
                    if role == b'k' {
                        asm.push_str(if value.layout().size.bytes() == 4 {
                            "kmovd k1, edi\n"
                        } else {
                            "kmovw k1, edi\n"
                        });
                    }
                }
                b'v' => {
                    let (reg, addr) = [(Reg::ax, "rax"), (Reg::dx, "rdx"), (Reg::si, "rsi")][vectors];
                    let load = match value.layout().size.bytes() {
                        2 => "vmovsh xmm",
                        4 => "vmovss xmm",
                        8 => "vmovsd xmm",
                        16 => "vmovups xmm",
                        32 => "vmovups ymm",
                        64 => "vmovups zmm",
                        _ => bug!("unexpected vector size for {intrinsic}"),
                    };
                    operands.push(input(reg, value.force_stack(fx).0.get_addr(fx)));
                    asm.push_str(&format!("{load}{vectors}, [{addr}]\n"));
                    vectors += 1;
                }
                _ => unreachable!(),
            }
        }
        asm.push_str(&template.replace("@round", suffix).replace("@imm", &imm));
        let store = match (result, ret.layout().size.bytes()) {
            (-1, 1) => "mov [rcx], al".to_owned(),
            (-1, 2) => "mov [rcx], ax".to_owned(),
            (-1, 4) => "mov [rcx], eax".to_owned(),
            (-1, 8) => "mov [rcx], rax".to_owned(),
            (n, 2) => format!("vmovsh [rcx], xmm{n}"),
            (n, 4) => format!("vmovss [rcx], xmm{n}"),
            (n, 8) => format!("vmovsd [rcx], xmm{n}"),
            (n, 16) => format!("vmovups [rcx], xmm{n}"),
            (n, 32) => format!("vmovups [rcx], ymm{n}"),
            (n, 64) => format!("vmovups [rcx], zmm{n}"),
            _ => bug!("unexpected result size for {intrinsic}"),
        };
        asm.push_str(&format!("\n{store}"));
        codegen_inline_asm_inner(
            fx, &[InlineAsmTemplatePiece::String(asm.into())], &operands, InlineAsmOptions::NOSTACK,
        );
        let data = slot.to_cvalue(fx);
        ret.write_cvalue(fx, data);
        let ret_block = fx.get_block(target.expect("EVEX instructions return"));
        fx.bcx.ins().jump(ret_block, &[]);
        return;
    }
"""
