"""Reject target requirements that Cranelift cannot honor in generated code."""
from pathlib import Path
import sys

src = Path(sys.argv[1]) / "src"


def after(path, anchor, code):
    file = src / path
    text = file.read_text()
    if text.count(anchor) != 1:
        raise SystemExit("Unexpected cross-target ABI staging anchor in " + path)
    file.write_text(text.replace(anchor, anchor + code))


after("lib.rs", "    fn target_config(&self, sess: &EarlySession) -> TargetConfig {", """
        if sess.target.env == Env::Sgx && !rustle_platform_probe(sess) {
            sess.dcx().fatal("Rustle cannot provide the required SGX LVI hardening");
        }""")
after("lib.rs", "        let target_features = match sess.target.arch {", """
            Arch::X86_64 if rustle_softfloat(sess) => {
                vec![sym::fxsr, Symbol::intern("x87"), Symbol::intern("soft-float")]
            }
            Arch::S390x if rustle_softfloat(sess) => vec![Symbol::intern("soft-float")],
            Arch::AArch64 if rustle_softfloat(sess) => vec![],""")
after("lib.rs", "use rustc_target::spec::{Arch, CfgAbi, Env, Os};", """

// LP64D has native single and double precision, but no mandatory Zfh.
// Use integer rounding or correctly typed helpers for scalar half results.
fn rustle_scalar_math(sess: &EarlySession, half: bool) -> bool {
    rustle_scalar_softfloat(sess)
        || (half && sess.target.arch == Arch::RiscV64
            && sess.target.llvm_abiname == rustc_target::spec::LlvmAbi::Lp64d)
}

fn rustle_scalar_softfloat(sess: &EarlySession) -> bool {
    rustle_softfloat(sess) && (sess.target.arch == Arch::RiscV64 || matches!(
        sess.opts.target_triple.to_string().as_str(),
        "aarch64-unknown-none-softfloat" | "aarch64v8r-unknown-none-softfloat"
    ))
}

fn rustle_softfloat(sess: &EarlySession) -> bool {
    if sess.target.arch == Arch::RiscV64 {
        return sess.target.llvm_abiname == rustc_target::spec::LlvmAbi::Lp64;
    }
    matches!(sess.target.arch, Arch::X86_64 | Arch::AArch64 | Arch::S390x)
        && sess.target.rustc_abi == Some(rustc_target::spec::RustcAbi::Softfloat)
}
""")

# A Rust definition of an x86-64 Windows C ABI helper returning u128
# uses a 16-byte vector cast. Give synthesized compiler-builtins calls
# the identical CLIF type, including when both share a codegen unit.
abi = src / "abi/mod.rs"
text = abi.read_text()
# On Windows ARM64, the helpers use ordinary consecutive x-registers
# for 128-bit integer arguments and results. Keep the Windows calling
# convention itself, but skip the x86-style by-reference/vector rewrite.
for old, new in (
    ("if self.tcx.sess.target.is_like_windows || self.tcx.sess.target.arch == Arch::S390x {",
     "if indirect_i128 || self.tcx.sess.target.arch == Arch::S390x {"),
    ("if ret_single_i128 && self.tcx.sess.target.is_like_windows {",
     "if ret_single_i128 && indirect_i128 {"),
):
    if text.count(old) != 1:
        raise SystemExit("Unexpected Windows i128 libcall adjustment")
    text = text.replace(old, new)
marker = "        let indirect_f128 = self.tcx.sess.target.arch == Arch::S390x"
if text.count(marker) != 1:
    raise SystemExit("Unexpected Windows f128 libcall adjustment")
text = text.replace(marker, """        let indirect_i128 = self.tcx.sess.target.is_like_windows
            && self.tcx.sess.target.arch != Arch::AArch64;
""" + marker)
anchor = "            returns[0].value_type = types::I64X2;"
if text.count(anchor) != 1:
    raise SystemExit("Unexpected Windows i128 libcall return lowering")
abi.write_text(text.replace(anchor, """            returns[0].value_type = if self.tcx.sess.target.arch == Arch::X86_64 {
                types::I8X16
            } else {
                types::I64X2
            };"""))

# Check Rust types before a soft-float ABI can erase their identity via
# integer casts. Check lowered aggregate signatures at both ends of calls.
after("abi/mod.rs", "    let call_conv = conv_to_call_conv(tcx.sess, fn_abi.conv, default_call_conv);", """
    if crate::rustle_softfloat(tcx.sess)
        && let Some(arg) = fn_abi.args.iter().chain(std::iter::once(&fn_abi.ret)).find(|arg| {
            let ty = arg.layout.ty;
            // BE8 soft-float permits the raw bits of a bfloat16 widening
            // result. A floating-point argument would require handling
            // mixed GPR and stack slot accounting before the SSA rewrite.
            let scalar_bits = (crate::rustle_be8_soft(tcx.sess)
                    && std::ptr::eq(*arg, &fn_abi.ret)
                    && matches!(ty.kind(), ty::Float(ty::FloatTy::F32)))
                || crate::rustle_scalar_softfloat(tcx.sess)
                && matches!(ty.kind(), ty::Float(ty::FloatTy::F16 | ty::FloatTy::F32 | ty::FloatTy::F64 | ty::FloatTy::F128));
            // Rust passes SIMD values indirectly on these integer-only
            // targets. RV64 C can also cast a small vector to XLEN words.
            // Keep rejecting actual vector registers and vector-valued SSA.
            let memory_vector = crate::rustle_scalar_softfloat(tcx.sess) && ty.is_simd()
                && (matches!(fn_abi.conv, CanonAbi::Rust)
                    && matches!(arg.mode, PassMode::Indirect { .. })
                    || tcx.sess.target.arch == Arch::RiscV64 && fn_abi.conv == CanonAbi::C
                    && matches!(arg.mode, PassMode::Cast { .. } | PassMode::Indirect { .. }));
            !scalar_bits && (matches!(ty.kind(), ty::Float(_)) || ty.is_simd() && !memory_vector)
        })
    {
        tcx.dcx().fatal(format!("Rustle cannot lower floating-point or SIMD soft-float signatures: {}", arg.layout.ty));
    }""")
after("abi/mod.rs", "    let returns = if adapted_register(&fn_abi.ret) { vec![] } else { returns };", """
    if crate::rustle_softfloat(tcx.sess)
        && params.iter().chain(&returns).any(|p| {
            let scalar_bits = (crate::rustle_be8_soft(tcx.sess) && p.value_type == types::F32)
                || crate::rustle_scalar_softfloat(tcx.sess)
                && matches!(p.value_type, types::F16 | types::F32 | types::F64 | types::F128);
            !scalar_bits && (p.value_type.is_float() || p.value_type.is_vector())
        })
    {
        tcx.dcx().fatal("Rustle cannot pass soft-float aggregates in floating-point or SIMD registers");
    }""")

# Integer signatures can still have floating-point intermediates.
after("base.rs", "    fx.bcx.seal_all_blocks();", """
    if crate::rustle_softfloat(tcx.sess) {
        let dfg = &fx.bcx.func.dfg;
        if dfg.values().any(|v| {
            let ty = dfg.value_type(v);
            let scalar_bits = (crate::rustle_be8_soft(tcx.sess) && ty == types::F32)
                || crate::rustle_scalar_softfloat(tcx.sess)
                && matches!(ty, types::F16 | types::F32 | types::F64 | types::F128);
            !scalar_bits && (ty.is_float() || ty.is_vector())
        }) {
            tcx.dcx().fatal("Rustle cannot emit floating-point or SIMD values on a soft-float target");
        }
    }""")

after("base.rs", "    *pool = fx.constants_cx.finalize(fx.tcx, &mut *fx.module);", """
    if crate::rustle_scalar_softfloat(tcx.sess) || crate::rustle_be8_soft(tcx.sess) {
        rustle_lower_softfloat(tcx, &mut func, &symbol_name);
    }""")
with (src / "base.rs").open("a") as out:
    out.write("\n" + Path(__file__).with_name("scalar-softfloat.rs").read_text())

# On s390x a direct near call emits BRASL with a PLT relocation. A far
# call embeds the absolute address inline, which cannot be linked as PIC.
# Clone the reference so a separate func_addr keeps its original binding.
after("base.rs", "    fx.bcx.seal_all_blocks();", """
    if tcx.sess.target.arch == rustc_target::spec::Arch::S390x
        && tcx.sess.target.os == rustc_target::spec::Os::Linux
    {
        use cranelift_codegen::ir::InstructionData as Data;
        let f = &mut fx.bcx.func.stencil;
        for block in f.layout.blocks() {
            for inst in f.layout.block_insts(block) {
                let (Data::Call { func_ref, .. } | Data::TryCall { func_ref, .. })
                    = &mut f.dfg.insts[inst] else { continue };
                if !f.dfg.ext_funcs[*func_ref].colocated {
                    let mut direct = f.dfg.ext_funcs[*func_ref].clone();
                    direct.colocated = true;
                    *func_ref = f.dfg.ext_funcs.push(direct);
                }
            }
        }
    }""")

# Use scalar FCVT instead of compiler-runtime calls on hard-float ARM64.
for source, destination in ((16, 32), (16, 64), (32, 16), (64, 16)):
    operation = "fpromote" if source == 16 else "fdemote"
    signature = f"fn f{source}_to_f{destination}(fx: &mut FunctionCx<'_, '_, '_>, value: Value) -> Value {{"
    after("codegen_f16_f128.rs", signature, f"""
    if crate::rustle_aarch64_fp_abi(fx.tcx.sess) {{
        return fx.bcx.ins().{operation}(types::F{destination}, value);
    }}""")

# The plugin is compiled for the host, while compiler-builtins uses the
# target's comparison result width. AArch64 returns a C int even on LP64.
quad = src / "codegen_f16_f128.rs"
text = quad.read_text()
anchor = "            let (name, int_cc) = match cc {"
if "use crate::compiler_builtins::CMP_RESULT_TY;" in text:
    if text.count(anchor) != 1 or text.count("CMP_RESULT_TY") != 3:
        raise SystemExit("Unexpected f128 comparison lowering")
    head, tail = text.split(anchor)
    quad.write_text(head + """            let cmp_result_ty = match fx.tcx.sess.target.arch {
                Arch::AArch64 => types::I32,
                // On an ARM64 compiler host CMP_RESULT_TY is I32, even
                // when the target builtins return a signed machine word.
                Arch::X86_64 | Arch::RiscV64 | Arch::S390x => fx.pointer_type,
                _ => CMP_RESULT_TY,
            };
""" + anchor + tail.replace("CMP_RESULT_TY", "cmp_result_ty"))

# The freestanding AArch64 targets have no libm. Scalar Rust round,
# simd_round and direct round intrinsics all reach this libcall site.
after("abi/mod.rs", "        // FIXME any way to reuse the abi adjustment code in rustc_target?", """
        if matches!(name, "roundevenf" | "roundeven") && crate::rustle_aarch64_fp_abi(self.tcx.sess) {
            return Cow::Owned(vec![self.bcx.ins().nearest(args[0])]);
        }
        if matches!(name, "roundf" | "round") && crate::rustle_aarch64_fp_abi(self.tcx.sess) {
            let x = args[0];
            let (zero, half, one) = if name == "roundf" {
                (self.bcx.ins().f32const(0.0), self.bcx.ins().f32const(0.5), self.bcx.ins().f32const(1.0))
            } else {
                (self.bcx.ins().f64const(0.0), self.bcx.ins().f64const(0.5), self.bcx.ins().f64const(1.0))
            };
            // Both subtraction and the final signed increment are exact.
            // Adding 0.5 first would round the predecessor of 0.5 to 1.
            // Mask integral and unordered operands before subtraction so
            // infinities never produce inf - inf.
            let whole = self.bcx.ins().trunc(x);
            let fractional = self.bcx.ins().fcmp(FloatCC::OrderedNotEqual, x, whole);
            let a = self.bcx.ins().select(fractional, x, zero);
            let b = self.bcx.ins().select(fractional, whole, zero);
            let tail = self.bcx.ins().fsub(a, b);
            let tail = self.bcx.ins().fabs(tail);
            let away = self.bcx.ins().fcmp(FloatCC::GreaterThanOrEqual, tail, half);
            let step = self.bcx.ins().select(away, one, zero);
            let step = self.bcx.ins().fcopysign(step, x);
            return Cow::Owned(vec![self.bcx.ins().fadd(whole, step)]);
        }""")

# Keep the sign operations bitwise. Promoting a signaling NaN to a
# wider floating-point type can change its payload before copysign.
after("intrinsics/mod.rs", "    let (name, arg_count, ty, clif_ty) = match intrinsic {", """
        sym::copysignf16 | sym::copysignf128 if crate::rustle_aarch64_fp_abi(fx.tcx.sess) => {
            intrinsic_args!(fx, args => (x, y); intrinsic);
            let x = x.load_scalar(fx);
            let y = y.load_scalar(fx);
            let val = llvm::rustle_float_lane(fx, "llvm.copysign", x, Some(y));
            ret.write_cvalue(fx, CValue::by_val(val, ret.layout()));
            return true;
        }""")

# Ohm uses width-specific intrinsic symbols for these operations.
# Its generic fabs already handles half and quad, while exp/log/sin/cos
# share the newer compiler's generic dispatch below.
legacy_half = "sym::fmaf16 =>" in (src / "intrinsics/mod.rs").read_text()
if legacy_half:
    after("intrinsics/mod.rs", "    let (name, arg_count, ty, clif_ty) = match intrinsic {", """
        sym::sqrtf16 | sym::floorf16 | sym::ceilf16 | sym::truncf16
        | sym::roundf16 | sym::round_ties_even_f16 if crate::rustle_aarch64_fp_abi(fx.tcx.sess) => {
            intrinsic_args!(fx, args => (x); intrinsic);
            let x = x.load_scalar(fx);
            let op = match intrinsic {
                sym::sqrtf16 => "llvm.sqrt",
                sym::floorf16 => "llvm.floor",
                sym::ceilf16 => "llvm.ceil",
                sym::truncf16 => "llvm.trunc",
                sym::roundf16 => "llvm.round",
                sym::round_ties_even_f16 => "llvm.roundeven",
                _ => unreachable!(),
            };
            let value = llvm::rustle_float_lane(fx, op, x, None);
            ret.write_cvalue(fx, CValue::by_val(value, ret.layout()));
            return true;
        }
        sym::powf16 if crate::rustle_aarch64_fp_abi(fx.tcx.sess) || crate::rustle_scalar_math(fx.tcx.sess, true) => {
            intrinsic_args!(fx, args => (x, y); intrinsic);
            let x = x.load_scalar(fx);
            let y = y.load_scalar(fx);
            let value = llvm::rustle_float_lane(fx, "llvm.pow", x, Some(y));
            ret.write_cvalue(fx, CValue::by_val(value, ret.layout()));
            return true;
        }
        sym::fmuladdf128 if crate::rustle_aarch64_fp_abi(fx.tcx.sess) => {
            intrinsic_args!(fx, args => (x, y, z); intrinsic);
            let x = x.load_scalar(fx);
            let y = y.load_scalar(fx);
            let z = z.load_scalar(fx);
            let product = codegen_f16_f128::codegen_f128_binop(fx, BinOp::Mul, x, y);
            let value = codegen_f16_f128::codegen_f128_binop(fx, BinOp::Add, product, z);
            ret.write_cvalue(fx, CValue::by_val(value, ret.layout()));
            return true;
        }
        sym::fmaf16 | sym::fmuladdf16 if crate::rustle_aarch64_fp_abi(fx.tcx.sess) => {
            intrinsic_args!(fx, args => (x, y, z); intrinsic);
            let x = x.load_scalar(fx);
            let y = y.load_scalar(fx);
            let z = z.load_scalar(fx);
            let value = codegen_f16_f128::fma_f16(fx, x, y, z);
            ret.write_cvalue(fx, CValue::by_val(value, ret.layout()));
            return true;
        }""")
else:
    # Generic fma has a fallback body even for widths already lowered by
    # Cranelift. Collecting the unused f32/f64 dispatch functions during
    # a MinGW compiler-builtins build introduces forbidden dependencies on
    # core's external math declarations. Register a complete lowering for
    # this intrinsic only. rustc still honors -Zforce-intrinsic-fallback.
    lib = src / "lib.rs"
    text = lib.read_text()
    anchor = "replaced_intrinsics: vec![],"
    if text.count(anchor) != 1:
        raise SystemExit("Unexpected Cranelift intrinsic replacement list")
    lib.write_text(text.replace(anchor,
        "replaced_intrinsics: if rustle_mingw_fma(sess) { vec![sym::fma] } else { vec![] },") + """

fn rustle_mingw_fma(sess: &EarlySession) -> bool {
    sess.target.arch == Arch::X86_64 && sess.target.os == Os::Windows
        && sess.target.env == Env::Gnu && sess.target.cfg_abi != CfgAbi::Llvm
}
""")
    # Core's fallback bodies are unavailable in freestanding no_core crates.
    # Keep fabs bitwise, and use the direct half FMA helper to avoid rounding
    # the multiply or narrowing an intermediate result through binary32.
    after("intrinsics/mod.rs", "                (sym::fabs, F32 | F64) => Codegen(fx.bcx.ins().fabs(x)),", """
                (sym::fabs, F16 | F128) if crate::rustle_aarch64_fp_abi(fx.tcx.sess) => {
                    Codegen(llvm::rustle_float_lane(fx, "llvm.fabs", x, None))
                }
                (sym::sqrt | sym::floor | sym::ceil | sym::trunc | sym::round | sym::round_ties_even, F16)
                    if crate::rustle_aarch64_fp_abi(fx.tcx.sess) => {
                    Codegen(codegen_f16_f128::maybe_with_f16_to_f32(fx, x, |fx, value| {
                        match intrinsic {
                            sym::sqrt => fx.bcx.ins().sqrt(value),
                            sym::floor => fx.bcx.ins().floor(value),
                            sym::ceil => fx.bcx.ins().ceil(value),
                            sym::trunc => fx.bcx.ins().trunc(value),
                            sym::round_ties_even => fx.bcx.ins().nearest(value),
                            sym::round => {
                                let param = AbiParam::new(types::F32);
                                fx.lib_call("roundf", vec![param], vec![param], &[value])[0]
                            }
                            _ => unreachable!(),
                        }
                    }))
                }""")
    after("intrinsics/mod.rs", "                (sym::fma, F128) => Fallback(\"fmaf128\"),", """
                // Match core's existing half-precision fallback symbol.
                // This does not advertise a reliable MinGW f16 ABI.
                (sym::fma, F16) if crate::rustle_mingw_fma(fx.tcx.sess) => Fallback("fmaf16"),
                // fmuladd permits two roundings. Do not use this path for fma.
                (sym::fmuladd, F128) if crate::rustle_aarch64_fp_abi(fx.tcx.sess) => {
                    let product = codegen_f16_f128::codegen_f128_binop(fx, BinOp::Mul, x, y);
                    Codegen(codegen_f16_f128::codegen_f128_binop(fx, BinOp::Add, product, z))
                }
                (sym::fma | sym::fmuladd, F16) if crate::rustle_aarch64_fp_abi(fx.tcx.sess) => {
                    Codegen(codegen_f16_f128::fma_f16(fx, x, y, z))
                }""")

# Match the half-precision libm ABI used for direct scalar intrinsics.
# In no_core crates a declared Rust intrinsic can lack a fallback body.
after("intrinsics/mod.rs", '                (sym::exp, F32) => Fallback("expf"),', """
                (sym::exp | sym::exp2 | sym::log | sym::log2 | sym::log10 | sym::sin | sym::cos, F16)
                    if crate::rustle_aarch64_fp_abi(fx.tcx.sess) || crate::rustle_scalar_math(fx.tcx.sess, true) => {
                    let op = match intrinsic {
                        sym::exp => "llvm.exp",
                        sym::exp2 => "llvm.exp2",
                        sym::log => "llvm.log",
                        sym::log2 => "llvm.log2",
                        sym::log10 => "llvm.log10",
                        sym::sin => "llvm.sin",
                        sym::cos => "llvm.cos",
                        _ => unreachable!(),
                    };
                    Codegen(llvm::rustle_float_lane(fx, op, x, None))
                }""")
if not legacy_half:
    after("intrinsics/mod.rs", '                (sym::powf, F32) => Fallback("powf"),', """
                (sym::powf, F16) if crate::rustle_aarch64_fp_abi(fx.tcx.sess) || crate::rustle_scalar_math(fx.tcx.sess, true) => {
                    Codegen(llvm::rustle_float_lane(fx, "llvm.pow", x, Some(y)))
                }""")
    path = src / "intrinsics/mod.rs"
    code = path.read_text()
    anchor = "        sym::powf => {"
    if code.count(anchor) != 1:
        raise SystemExit("Unexpected generic powf dispatch")
    code = code.replace(anchor, """
        // A freestanding declaration has no core fallback body. Preserve
        // core's own implementation whenever that body is available.
        _ if intrinsic.as_str() == "powi"
            && fx.tcx.intrinsic(instance.def_id()).is_some_and(|i| i.must_be_overridden) =>
        {
            llvm::rustle_integer_exponent(fx, "powi", args, ret, source_info.span);
        }
""" + anchor)
    anchor = 'Codegen(_) => span_bug!(source_info.span, "`powf` is always lowered to a libcall"),'
    if code.count(anchor) != 1:
        raise SystemExit("Unexpected powf result dispatch")
    path.write_text(code.replace(anchor, "Codegen(value) => value,"))

# AArch64 and RV64 Linux musl provide binary128 math through long double.
# Leave operations supplied by compiler-builtins (e.g. sqrtf128 and
# roundevenf128) untouched. This only changes compiler-generated libcalls.
after("abi/mod.rs", "        // FIXME any way to reuse the abi adjustment code in rustc_target?", """
        let target = &self.tcx.sess.target;
        let name = if matches!(target.arch, Arch::AArch64 | Arch::RiscV64)
            && target.os == rustc_target::spec::Os::Linux
            && target.env == rustc_target::spec::Env::Musl
        {
            match name {
                "acosf128" => "acosl",
                "asinf128" => "asinl",
                "atanf128" => "atanl",
                "atan2f128" => "atan2l",
                "cosf128" => "cosl",
                "coshf128" => "coshl",
                "expf128" => "expl",
                "exp2f128" => "exp2l",
                "exp10f128" => "exp10l",
                "ldexpf128" => "ldexpl",
                "logf128" => "logl",
                "log2f128" => "log2l",
                "log10f128" => "log10l",
                "nearbyintf128" => "nearbyintl",
                "powf128" => "powl",
                "sinf128" => "sinl",
                "sinhf128" => "sinhl",
                "tanf128" => "tanl",
                "tanhf128" => "tanhl",
                _ => name,
            }
        } else {
            name
        };""")

# The backend normally calls libc for bulk operations. Avoid recursive
# libcalls while compiling compiler-builtins, including array repeats,
# aggregate moves and ABI padding in generated argument slots.
def arm_memory_call(path, spaces, callee, args, op, fast=""):
    file = src / path
    text = file.read_text()
    pad = " " * spaces
    call = f"fx.bcx.{callee}(fx.target_config, {args});"
    anchor = "\n" + pad + call
    if text.count(anchor) != 1:
        raise SystemExit(f"Unexpected {callee} lowering in {path}: {args}")
    replacement = f"""
{pad}{fast}if crate::intrinsics::rustle_arm_builtin(fx) {{
{pad}    crate::intrinsics::rustle_arm_memory_bytes(
{pad}        fx, crate::intrinsics::RustleMemory::{op}, {args},
{pad}    );
{pad}}} else {{
{pad}    {call}
{pad}}}"""
    file.write_text(text.replace(anchor, replacement))


after("base.rs", "                let src = codegen_operand(fx, src).load_scalar(fx);", """
                if crate::intrinsics::rustle_arm_memory_target(fx)
                    && let Some(c) = count.constant()
                    && let Some(n) = crate::constant::eval_mir_constant(fx, c).0.try_to_target_usize(fx.tcx)
                    && let Some(size @ 0..=32) = n.checked_mul(elem_size)
                {
                    crate::intrinsics::rustle_arm_small_copy(fx, dst, src, size);
                    return;
                }""")
arm_memory_call("base.rs", 16, "call_memcpy", "dst, src, bytes", "Copy")
arm_memory_call("intrinsics/mod.rs", 12, "call_memmove", "dst, src, byte_amount", "Move", """if rustle_arm_memory_target(fx)
                && let Some(c) = args[2].node.constant()
                && let Some(n) = crate::constant::eval_mir_constant(fx, c).0.try_to_target_usize(fx.tcx)
                && let Some(size @ 0..=32) = n.checked_mul(elem_size)
            {
                rustle_arm_small_copy(fx, dst, src, size);
            } else """)
arm_memory_call("base.rs", 28, "call_memset", "addr, val, times", "Fill")
arm_memory_call("intrinsics/mod.rs", 16, "call_memset", "dst_ptr, val, count", "Fill")
arm_memory_call("abi/mod.rs", 12, "call_memset", "addr, zero, bytes", "Fill")
arm_memory_call("abi/mod.rs", 20, "call_memset", "addr, zero, size", "Fill")

# Packed scalar fields on little-endian strict-alignment ARM64.
after("pointer.rs", """        ty: Type,
        flags: MemFlagsData,
    ) -> Value {""", """
        if Self::rustle_strict_scalar(fx, ty, flags) {
            return self.rustle_scalar_transfer(fx, ty, flags, None).unwrap();
        }""")
after("pointer.rs", "    pub(crate) fn store(self, fx: &mut FunctionCx<'_, '_, '_>, value: Value, flags: MemFlagsData) {", """
        let ty = fx.bcx.func.dfg.value_type(value);
        if Self::rustle_strict_scalar(fx, ty, flags) {
            self.rustle_scalar_transfer(fx, ty, flags, Some(value));
            return;
        }""")
# An unaligned SIMD mask permits arbitrary byte addresses. Check inside
# the existing enabled-lane branch: disabled lanes need not be mapped.
path = src / "intrinsics/simd.rs"
text = path.read_text()
for call, replacement in (
    ("fx.bcx.ins().store(memflags, val_lane, ptr_val, Offset32::new(offset));", """
                if Pointer::rustle_strict_scalar(fx, lane_clif_ty, memflags) {
                    Pointer::new(ptr_val).offset_i64(fx, i64::from(offset)).store(fx, val_lane, memflags);
                } else {
                    fx.bcx.ins().store(memflags, val_lane, ptr_val, Offset32::new(offset));
                }"""),
    ("let res = fx.bcx.ins().load(lane_clif_ty, memflags, ptr_val, Offset32::new(offset));", """
                let res = if Pointer::rustle_strict_scalar(fx, lane_clif_ty, memflags) {
                    Pointer::new(ptr_val).offset_i64(fx, i64::from(offset)).load(fx, lane_clif_ty, memflags)
                } else {
                    fx.bcx.ins().load(lane_clif_ty, memflags, ptr_val, Offset32::new(offset))
                };"""),
):
    anchor = "\n                " + call
    if text.count(anchor) != 1:
        raise SystemExit(f"Unexpected SIMD masked transfer in {path}: {call}")
    text = text.replace(anchor, replacement)
path.write_text(text)

# raw_eq compares the bytes of T. For example, &[u8; 16] is only
# byte-aligned even when its comparison uses an i128 load.
path = src / "intrinsics/mod.rs"
text = path.read_text()
for operand in ("lhs_ref", "rhs_ref"):
    anchor = f"fx.bcx.ins().load(clty, flags, {operand}, 0)"
    if text.count(anchor) != 1:
        raise SystemExit(f"Unexpected raw_eq lowering for {operand}")
    text = text.replace(anchor, f"Pointer::new({operand}).load(fx, clty, flags)")
path.write_text(text)

# Aggregate copies lower directly to CLIF, bypassing Pointer::load/store.
after("value_and_place.rs", """                        let src_layout = from.1;
                        let size = dst_layout.size.bytes();""", """
                        if crate::intrinsics::rustle_arm_builtin(fx) {
                            let bytes = fx.bcx.ins().iconst(fx.pointer_type, size.cast_signed());
                            crate::intrinsics::rustle_arm_memory_bytes(
                                fx, crate::intrinsics::RustleMemory::Move, to_addr, from_addr, bytes,
                            );
                            return;
                        }
                        if (2..=32).contains(&size)
                            && Pointer::rustle_strict_scalar(fx, types::I64, flags)
                        {
                            Pointer::rustle_strict_copy(fx, from_addr, to_addr, size, flags);
                            return;
                        }""")
with (src / "pointer.rs").open("a") as out:
    out.write("\n" + Path(__file__).with_name("aarch64-strict.rs").read_text())

# BE8 uses little-endian instructions but big-endian native data accesses.
# Strict alignment also needs byte-only memory access checks after lowering.
after("lib.rs", "use rustc_target::spec::{Arch, CfgAbi, Env, Os};", """
fn rustle_be8(sess: &rustc_session::Session) -> bool {
    sess.target.arch == Arch::AArch64 && matches!(sess.opts.target_triple.to_string().as_str(),
        "aarch64_be-unknown-linux-gnu" | "aarch64_be-unknown-linux-musl"
        | "aarch64_be-unknown-netbsd" | "aarch64_be-unknown-none-softfloat"
        | "aarch64_be-unknown-hermit")
}

fn rustle_be8_soft(sess: &rustc_session::Session) -> bool {
    rustle_softfloat(sess) && rustle_be8(sess)
}

fn rustle_be8_strict(sess: &rustc_session::Session) -> bool {
    matches!(sess.opts.target_triple.to_string().as_str(),
        "aarch64_be-unknown-none-softfloat" | "aarch64_be-unknown-hermit")
}
""")
after("lib.rs", "    let target_tuple = crate::target_tuple(sess);", """
    if rustle_be8(sess) && (jit || sess.panic_strategy().unwinds()
        || sess.opts.cg.target_cpu.is_some()
        || (!sess.opts.cg.target_feature.is_empty()
            && !(rustle_outline_runtime(sess)
                && matches!(sess.opts.cg.target_feature.as_str(), "+outline-atomics" | "-outline-atomics"))))
    {
        sess.dcx().fatal("big-endian AArch64 requires AOT, default CPU, panic=abort and only supported outline-atomics toggles");
    }""")
# Check both direct and indirect calls before the general ABI shims.
after("abi/mod.rs", """fn rustle_stack_signature<'tcx>(
    tcx: TyCtxt<'tcx>,
    abi: &FnAbi<'tcx, Ty<'tcx>>,
    params: &mut Vec<AbiParam>,
) {""", """
    if crate::rustle_be8(tcx.sess)
        && (abi.c_variadic || !matches!(abi.conv, CanonAbi::C | CanonAbi::Rust)
            || abi.args.iter().chain(std::iter::once(&abi.ret)).any(|arg| match arg.mode {
                PassMode::Ignore => false,
                PassMode::Direct(_) if matches!(arg.layout.backend_repr,
                    rustc_abi::BackendRepr::Scalar(s)
                        if s.primitive() == rustc_abi::Primitive::Float(rustc_abi::Float::F16B)) => false,
                PassMode::Direct(_) if matches!(arg.layout.ty.kind(), ty::Float(ty::FloatTy::F16)) =>
                    crate::rustle_be8_strict(tcx.sess),
                PassMode::Direct(_) if matches!(arg.layout.ty.kind(), ty::Float(ty::FloatTy::F32)) => false,
                PassMode::Direct(_) if matches!(arg.layout.ty.kind(),
                    ty::Float(ty::FloatTy::F64)) => crate::rustle_be8_strict(tcx.sess),
                PassMode::Direct(_) => arg.layout.size.bytes() > 8 || !matches!(arg.layout.ty.kind(),
                    ty::Bool | ty::Char | ty::Int(_) | ty::Uint(_)
                    | ty::Ref(..) | ty::RawPtr(..) | ty::FnPtr(..)),
                PassMode::Cast { ref cast, pad_i32_count: 0 }
                    if rustle_be8_scalar_cast(tcx, arg.layout, cast).is_some() => false,
                PassMode::Cast { ref cast, pad_i32_count: 0 }
                    if abi.conv == CanonAbi::C && !crate::rustle_be8_strict(tcx.sess)
                        && matches!(arg.layout.ty.kind(), ty::Adt(def, _)
                            if def.is_struct() && def.repr().c() && def.repr().pack.is_none())
                        && cast.prefix.is_empty() && cast.rest_offset.is_none()
                        && cast.rest.unit.kind == rustc_abi::RegKind::Float
                        && matches!(cast.rest.unit.size.bytes(), 2 | 4 | 8)
                        && cast.rest.total == arg.layout.size
                        && arg.layout.align.bytes() == cast.rest.unit.size.bytes()
                        && (1..=4).contains(&arg.layout.fields.count()) =>
                {
                    let cx = FullyMonomorphizedLayoutCx(tcx);
                    let width = cast.rest.unit.size.bytes();
                    (0..arg.layout.fields.count()).any(|i| {
                        let field = arg.layout.field(&cx, i);
                        !matches!(field.ty.kind(), ty::Float(ty::FloatTy::F16 | ty::FloatTy::F32 | ty::FloatTy::F64))
                            || field.size.bytes() != width
                            || arg.layout.fields.offset(i).bytes() != i as u64 * width
                    })
                }
                // One or two native words transfer in memory order.
                // Do not transfer uninitialized padding between fields.
                PassMode::Cast { ref cast, pad_i32_count: 0 }
                    if abi.conv == CanonAbi::C && !crate::rustle_be8_strict(tcx.sess)
                        && matches!(arg.layout.ty.kind(), ty::Adt(def, _)
                            if def.is_struct() && def.repr().c() && def.repr().pack.is_none())
                        && matches!(arg.layout.size.bytes(), 1..=16) && arg.layout.align.bytes() <= 8
                        && cast.prefix.is_empty() && cast.rest_offset.is_none()
                        && cast.rest.unit.kind == rustc_abi::RegKind::Integer
                        && cast.rest.unit.size.bytes() == 8 && cast.rest.total == arg.layout.size =>
                {
                    let cx = FullyMonomorphizedLayoutCx(tcx);
                    let mut size = 0;
                    let complete = (0..arg.layout.fields.count()).all(|i| {
                        let field = arg.layout.field(&cx, i);
                        let contiguous = arg.layout.fields.offset(i).bytes() == size;
                        size += field.size.bytes();
                        contiguous && field.ty.is_integral() && field.size.bytes() <= 8
                    });
                    !complete || size != arg.layout.size.bytes()
                }
                _ => true,
            }))
    {
        tcx.dcx().fatal("unsupported big-endian AArch64 ABI");
    }""")
# Native CLIF loads and stores become architectural LDR/STR instructions.
# Do not accept explicit overrides, multi-register values or inline tables
# whose embedded data is still serialized in little-endian byte order.
after("base.rs", "    fx.bcx.seal_all_blocks();", """
    if crate::rustle_be8(tcx.sess) {
        use cranelift_codegen::ir::Opcode;
        let strict = crate::rustle_be8_strict(tcx.sess);
        let func = &fx.bcx.func;
        let dfg = &func.dfg;
        let scalar = |ty: cranelift_codegen::ir::Type| {
            // Strict targets may pass raw FP bits in registers. The
            // F64 carrier keeps spilled H/S values right-justified.
            // Ordinary pointer accesses remain byte-only below.
            (ty.is_int() && ty.bytes() <= 8) || matches!(ty, types::F16 | types::F32 | types::F64)
        };
        if dfg.values().any(|v| !scalar(dfg.value_type(v)))
            || dfg.signatures.values().any(|s| (s.returns.len() > 1
                && (strict || (!crate::abi::rustle_be8_hfa(&s.returns)
                    && (s.returns.len() != 2 || s.returns.iter().any(|p| p.value_type != types::I64)))))
                || s.params.iter().filter(|p| p.value_type.is_float()).skip(8)
                    .any(|p| p.value_type != types::F64)
                || s.params.iter().filter(|p| p.value_type.is_int()).skip(8)
                    .any(|p| p.value_type != types::I64)
                || s.params.iter().chain(&s.returns).any(|p| !scalar(p.value_type)))
        {
            tcx.dcx().fatal("big-endian AArch64 requires supported scalar values up to 64 bits");
        }
        for block in func.layout.blocks() {
            for inst in func.layout.block_insts(block) {
                let data = &dfg.insts[inst];
                // CLIF does not track the proven alignment of every Rust
                // place. Spills and GOT entries are naturally aligned, but
                // ordinary loads/stores might refer to packed fields.
                let op = data.opcode();
                if strict && (op.can_load() || op.can_store()) {
                    // A scalar wrapper can materialize in an explicit
                    // CLIF stack slot even for a register-only identity
                    // function. Prove alignment and bounds from the actual
                    // slot and both immediate offsets. Never assume that a
                    // pointer parameter or packed field is aligned.
                    let safe = || -> Option<()> {
                        if !matches!(op, Opcode::Load | Opcode::Store) {
                            return None;
                        }
                        let bytes = dfg.ctrl_typevar(inst).bytes();
                        if bytes == 1 {
                            return Some(());
                        }
                        let base = *dfg.inst_args(inst).last()?;
                        let def = dfg.value_def(dfg.resolve_aliases(base)).inst()?;
                        let addr = &dfg.insts[def];
                        if addr.opcode() != Opcode::StackAddr {
                            return None;
                        }
                        let slot = &func.sized_stack_slots[addr.stack_slot()?];
                        let off = addr.load_store_offset()?.checked_add(data.load_store_offset()?)?;
                        let off = u32::try_from(off).ok()?;
                        (u32::from(slot.align_shift) >= bytes.trailing_zeros()
                            && off % bytes == 0 && off.checked_add(bytes)? <= slot.size).then_some(())
                    };
                    if safe().is_none() {
                        tcx.dcx().fatal(format!(
                            "strict-alignment big-endian AArch64 requires byte accesses or aligned stack slots: {op:?} in {}", fx.symbol_name
                        ));
                    }
                }
                // Bitcast uses the LoadNoOffset instruction format but
                // never accesses memory. A native scalar bitcast only
                // moves bits between the GPR and FP register banks.
                let explicit = data.memflags_data(dfg).and_then(|flags| flags.explicit_endianness());
                let native_bits = op == Opcode::Bitcast
                    && explicit == Some(cranelift_codegen::ir::Endianness::Big);
                if matches!(op, Opcode::BrTable | Opcode::TlsValue)
                    || (explicit.is_some() && !native_bits)
                {
                    tcx.dcx().fatal("big-endian AArch64 requires native-endian memory without jump tables or TLS");
                }
            }
        }
    }""")
after("inline_asm.rs", "    let destination = targets.first().copied();", """
    if crate::rustle_be8(fx.tcx.sess) {
        fx.tcx.dcx().fatal("big-endian AArch64 assembly is unsupported");
    }""")
after("global_asm.rs", "    let is_x86 = matches!(tcx.sess.asm_arch.unwrap(), InlineAsmArch::X86 | InlineAsmArch::X86_64);", """
    if crate::rustle_be8(tcx.sess) {
        tcx.dcx().fatal("big-endian AArch64 assembly is unsupported");
    }""")

# CLIF's AArch64 scalar popcnt uses AdvSIMD CNT even for integer-only
# signatures. Count bits with GPRs on targets without a floating-point ABI.
for name, arg in [("mod", "val"), ("llvm", "value"), ("simd", "lane")]:
    path = src / f"intrinsics/{name}.rs"
    code = path.read_text()
    call = f"fx.bcx.ins().popcnt({arg})"
    if code.count(call) != 1:
        raise SystemExit(f"Unexpected population count lowering in {name}")
    path.write_text(code.replace(call, f"crate::intrinsics::rustle_popcnt(fx, {arg})"))

after("intrinsics/mod.rs", "use crate::prelude::*;", """

fn rustle_popcnt(fx: &mut FunctionCx<'_, '_, '_>, value: Value) -> Value {
    if fx.tcx.sess.target.arch != rustc_target::spec::Arch::AArch64
        || !crate::rustle_softfloat(fx.tcx.sess)
    {
        return fx.bcx.ins().popcnt(value);
    }
    let ty = fx.bcx.func.dfg.value_type(value);
    if ty == types::I128 {
        let (lo, hi) = fx.bcx.ins().isplit(value);
        let lo = rustle_popcnt(fx, lo);
        let hi = rustle_popcnt(fx, hi);
        let count = fx.bcx.ins().iadd(lo, hi);
        return clif_intcast(fx, count, ty, false);
    }
    let mut word = clif_intcast(fx, value, types::I64, false);
    // Accumulate two-bit, four-bit and finally byte-sized counts. A
    // multiply sums all eight counts into the most significant byte.
    let half = fx.bcx.ins().ushr_imm_u(word, 1);
    let half = fx.bcx.ins().band_imm_u(half, 0x5555_5555_5555_5555i64);
    word = fx.bcx.ins().isub(word, half);
    let lower = fx.bcx.ins().band_imm_u(word, 0x3333_3333_3333_3333i64);
    let upper = fx.bcx.ins().ushr_imm_u(word, 2);
    let upper = fx.bcx.ins().band_imm_u(upper, 0x3333_3333_3333_3333i64);
    word = fx.bcx.ins().iadd(lower, upper);
    let upper = fx.bcx.ins().ushr_imm_u(word, 4);
    word = fx.bcx.ins().iadd(word, upper);
    word = fx.bcx.ins().band_imm_u(word, 0x0f0f_0f0f_0f0f_0f0fi64);
    let ones = fx.bcx.ins().iconst(types::I64, 0x0101_0101_0101_0101i64);
    let sum = fx.bcx.ins().imul(word, ones);
    let count = fx.bcx.ins().ushr_imm_u(sum, 56);
    clif_intcast(fx, count, ty, false)
}
""")

# BE8 aggregates are left-justified in their last x register or stack slot,
# unlike narrow scalar arguments. A full i64 load from the existing padded
# scratch copy places live bytes at the high end. Decode with a matching
# full-word store into the incoming slot, then use only the type's layout.
mode = src / "abi/pass_mode.rs"
code = mode.read_text()
# A scalable vector in a direct argument or return slot requires the
# AAPCS64 SVE register convention. A fixed-width NEON register would
# silently discard the high lanes on machines with a larger VL.
if not legacy_half:
    # AArch64 SVE has up to 2048 data bits per vector, hence at most 32
    # bytes per predicate and 256 per data vector. Never infer size from the
    # minimum Rust layout. Only private, dedicated stack slots are accepted.
    after("value_and_place.rs", "        assert!(layout.is_sized());", """
        if fx.tcx.sess.target.arch == rustc_target::spec::Arch::AArch64
            && let Some(size) = Pointer::rustle_sve_size(layout.backend_repr)
        {
            return CPlace::for_ptr(fx.create_stack_slot(size, 16), layout);
        }""")
    with (src / "pointer.rs").open("a") as out:
        out.write("""
impl Pointer {
    pub(crate) fn rustle_sve_size(repr: BackendRepr) -> Option<u32> {
        match repr {
            BackendRepr::SimdScalableVector { element, number_of_vectors, .. }
                if number_of_vectors.0 == 1 => Some(if element.is_bool() { 32 } else { 256 }),
            _ => None,
        }
    }

    pub(crate) fn rustle_sve_address(
        self,
        fx: &mut FunctionCx<'_, '_, '_>,
        repr: BackendRepr,
    ) -> Value {
        if let Some(size) = Self::rustle_sve_size(repr)
            && let PointerBase::Stack(slot) = self.base
            && self.offset == Offset32::new(0)
            && fx.bcx.func.sized_stack_slots[slot].size == size
        {
            return self.get_addr(fx);
        }
        fx.tcx.dcx().fatal("Rustle requires a private stack slot for an SVE vector")
    }
}
""")
    after("value_and_place.rs", "                    CValueInner::ByRef(from_ptr, None) => {", """
                        if fx.tcx.sess.target.arch == rustc_target::spec::Arch::AArch64
                            && let Some(size) = Pointer::rustle_sve_size(dst_layout.backend_repr)
                        {
                            if Pointer::rustle_sve_size(from.layout().backend_repr) != Some(size) {
                                fx.tcx.dcx().fatal("Rustle does not support mismatched SVE spills");
                            }
                            let src = from_ptr.rustle_sve_address(fx, from.layout().backend_repr);
                            let dst = to_ptr.rustle_sve_address(fx, dst_layout.backend_repr);
                            let flags = MemFlagsData::trusted();
                            for offset in (0..size as i32).step_by(8) {
                                let word = fx.bcx.ins().load(types::I64, flags, src, offset);
                                fx.bcx.ins().store(flags, word, dst, offset);
                            }
                            return;
                        }""")
    names = ["rdffr.z", "wrffr", "pfirst.nxv16i1"]
    names.extend(f"{op}.z.nxv16i1" for op in ("and", "bic", "eor", "nand", "nor", "orn", "orr"))
    names.extend(f"ptest.{op}.nxv16i1" for op in ("any", "first", "last"))
    names.extend(f"{op}.nxv16i1" for op in ("brka", "brkb", "brka.z", "brkb.z", "brkn.z", "brkpa.z", "brkpb.z"))
    for lanes in (16, 8, 4, 2):
        shape = f"nxv{lanes}i1"
        names.append(f"dup.x.{shape}")
        names.extend(f"{op}.n{bits}.{shape}" for op in ("sqincp", "sqdecp", "uqincp", "uqdecp")
                     for bits in (32, 64))
        names.extend(f"{op}.{shape}" for op in ("ptrue", "cntp", "pnext", "zip1", "zip2", "uzp1", "uzp2", "trn1", "trn2"))
        if lanes < 16:
            names.extend(f"convert.{direction}.svbool.{shape}" for direction in ("to", "from"))
        names.extend(f"while{condition}.{shape}.i{bits}" for condition in ("lo", "ls", "lt", "le")
                     for bits in (32, 64))
    patterns = "\n        | ".join(f'"llvm.aarch64.sve.{name}"' for name in names)
    arm = src / "intrinsics/llvm_aarch64.rs"
    text = arm.read_text()
    anchor = '        "llvm.aarch64.isb" => {'
    if text.count(anchor) != 1:
        raise SystemExit("Unexpected SVE predicate dispatcher")
    # stdarch uses the generic reverse intrinsic for data and byte masks.
    reverse = [f'"llvm.vector.reverse.nxv{128 // bits}i{bits}"' for bits in (8, 16, 32, 64)]
    reverse += [f'"llvm.vector.reverse.nxv{128 // bits}f{bits}"' for bits in (32, 64)]
    mask_reverse = '"llvm.vector.reverse.nxv16i1"'
    llvm = src / "intrinsics/llvm.rs"
    generic = llvm.read_text()
    entry = '    if intrinsic.starts_with("llvm.aarch64") {'
    if generic.count(entry) != 1:
        raise SystemExit("Unexpected AArch64 intrinsic dispatcher")
    test = " | ".join(reverse + [mask_reverse])
    generic = generic.replace(entry, f"""    if intrinsic.starts_with("llvm.aarch64")
        || (fx.tcx.sess.target.arch == rustc_target::spec::Arch::AArch64
            && matches!(intrinsic, {test}))
    {{""")
    llvm.write_text(generic)
    patterns += "\n        | " + mask_reverse
    patterns += "".join(f'\n        | "llvm.aarch64.sve.rev.b{bits}"' for bits in (16, 32, 64))
    body = Path(__file__).with_name("sve-predicates.rs").read_text()
    array_ops = ("ld1", "st1", "dup.x", "add", "sub", "mul", "and", "orr", "eor",
                 "lsl", "lsr", "asr", "bic",
                 "smax", "umax", "smin", "umin", "index", "mla", "mls", "mad", "msb",
                 "zip1", "zip2", "uzp1", "uzp2", "trn1", "trn2", "tbl", "splice", "ext",
                 "sqadd.x", "uqadd.x", "sqsub.x", "uqsub.x", "sabd", "uabd", "smulh", "umulh",
                 "abs", "neg", "cnt", "clz", "cls", "not", "rbit",
                 "cmpeq", "cmpne", "cmpge", "cmpgt", "cmphs", "cmphi",
                 "saddv", "uaddv", "smaxv", "sminv", "umaxv", "uminv", "orv", "eorv", "andv")
    data = "\n        | ".join(f'"llvm.aarch64.sve.{op}.nxv{128 // bits}i{bits}"'
                              for op in array_ops for bits in (8, 16, 32, 64))
    fp_ops = ("ld1", "st1", "dup.x", "fadd", "fsub", "fmul", "fdiv",
              "fmin", "fmax", "fminnm", "fmaxnm", "fabs", "fneg", "fsqrt",
              "fmla", "fmls", "fmad", "fmsb", "fnmla", "fnmls", "fnmad", "fnmsb",
              "fcmpeq", "fcmpne", "fcmpge", "fcmpgt", "fcmpuo")
    data += "".join(f'\n        | "llvm.aarch64.sve.{op}.nxv{128 // bits}f{bits}"'
                    for op in fp_ops for bits in (32, 64))
    data += "".join(f'\n        | "llvm.aarch64.sve.{op}.nxv{128 // bits}i{bits}"'
                    for op in ("compact", "sdiv", "udiv", "sdivr", "udivr") for bits in (32, 64))
    data += "".join("\n        | " + name for name in reverse)
    data += "".join(f'\n        | "llvm.aarch64.sve.{op}.nxv{128 // bits}i{bits}"'
                    for op in ("sqincp", "uqincp", "sqdecp", "uqdecp") for bits in (16, 32, 64))
    arrays = Path(__file__).with_name("sve-array.rs").read_text()
    arm.write_text(text.replace(anchor, "        " + patterns + body + "        " + data + arrays + anchor))
    # stdarch's svsel_b uses the generic simd_select intrinsic.
    simd = src / "intrinsics/simd.rs"
    text = simd.read_text()
    anchor = "        sym::simd_select => {"
    if text.count(anchor) != 1:
        raise SystemExit("Unexpected SVE predicate selection dispatcher")
    simd.write_text(text.replace(anchor, """        sym::simd_select if fx.tcx.sess.target.arch == rustc_target::spec::Arch::AArch64
            && fx.pointer_type == types::I64
            && matches!(ret.layout().backend_repr, BackendRepr::SimdScalableVector { .. }) =>
        {
            intrinsic_args!(fx, args => (mask, a, b); intrinsic);
            let mut inputs = Vec::new();
            for value in [mask, a, b] {
                let Some((ptr, None)) = value.try_to_ptr() else {
                    fx.tcx.dcx().fatal("Rustle requires an addressable SVE predicate");
                };
                inputs.push(ptr.rustle_sve_address(fx, value.layout().backend_repr));
            }
            let Some(ptr) = ret.try_to_ptr() else {
                fx.tcx.dcx().fatal("Rustle requires an addressable SVE result");
            };
            inputs.push(ptr.rustle_sve_address(fx, ret.layout().backend_repr));
            let BackendRepr::SimdScalableVector { element, count, .. } = ret.layout().backend_repr else { unreachable!() };
            // Load all inputs before writing the result, including in-place selections.
            let words = if element.is_bool() {
                [0x8580_0000, 0x8580_0021, 0x8580_0042, 0x2502_4230, 0xe580_0060]
            } else {
                let size: u32 = match count.as_u32() {
                    16 => 0, 8 => 1, 4 => 2, 2 => 3,
                    _ => fx.tcx.dcx().fatal("Rustle requires a full SVE data vector"),
                };
                [0x8580_0000, 0x8580_4020, 0x8580_4041, 0x0521_c000 | (size << 22), 0xe580_4060]
            };
            let _ = super::llvm_aarch64::rustle_arm_system_leaf(fx, &words, &inputs, 0);
        }
""" + anchor))

    anchor = "PassMode::Direct(attrs) => match self.layout.backend_repr {"
    if code.count(anchor) != 2:
        raise SystemExit("Unexpected scalable-vector argument or return lowering")
    code = code.replace(anchor, anchor + """
                BackendRepr::SimdScalableVector { .. }
                    if tcx.sess.target.arch == rustc_target::spec::Arch::AArch64 =>
                {
                    tcx.dcx().fatal(format!(
                        "Rustle does not support the AArch64 scalable-vector ABI for `{}`",
                        self.layout.ty
                    ));
                }""")
for anchor, replacement, expected in (
    ("fn cast_target_to_abi_params(cast: &CastTarget)",
     "fn cast_target_to_abi_params(cast: &CastTarget, be8: bool)", 1),
    ("cast_target_to_abi_params(cast).into_iter()",
     "cast_target_to_abi_params(cast, crate::rustle_be8(tcx.sess)).into_iter()", 2),
    ("cast_target_to_abi_params(cast);",
     "cast_target_to_abi_params(cast, crate::rustle_be8(fx.tcx.sess));", 2),
    ("    if rem_bytes != 0 {", """    if rem_bytes != 0 {
        let rem_bytes = if be8 && cast.rest.unit.size.bytes() == 8 { 8 } else { rem_bytes };""", 1),
):
    if code.count(anchor) != expected:
        raise SystemExit("Unexpected aggregate word lowering")
    code = code.replace(anchor, replacement)
# AAPCS64 soft-float classifies a scalar as a single equally sized
# integer cast. Keep it in SSA instead of round-tripping through an
# untyped stack slot that would violate the strict byte-access checks.
code += """
pub(super) fn rustle_be8_scalar_cast<'tcx>(
    tcx: TyCtxt<'tcx>,
    layout: TyAndLayout<'tcx>,
    cast: &CastTarget,
) -> Option<Type> {
    if !crate::rustle_be8_soft(tcx.sess)
        || !cast.prefix.is_empty() || cast.rest_offset.is_some()
        || cast.rest.unit.kind != RegKind::Integer
        || cast.rest.unit.size != layout.size || cast.rest.total != layout.size
    {
        return None;
    }
    let rustc_abi::BackendRepr::Scalar(s) = layout.backend_repr else { return None };
    match s.primitive() {
        rustc_abi::Primitive::Float(rustc_abi::Float::F16B) => Some(types::I16),
        rustc_abi::Primitive::Float(rustc_abi::Float::F32) => Some(types::F32),
        _ => None,
    }
}
"""
for name, body in (
    ("params", """    if let Some(ty) = rustle_be8_scalar_cast(fx.tcx, arg.layout(), cast) {
        let bits = arg.load_scalar(fx);
        return smallvec![if ty == types::F32 {
            fx.bcx.ins().bitcast(types::I32, MemFlagsData::new(), bits)
        } else { bits }];
    }
"""),
    ("abi_params", """    if let Some(ty) = rustle_be8_scalar_cast(fx.tcx, layout, cast) {
        let bits = block_params[0];
        let value = if ty == types::F32 {
            fx.bcx.ins().bitcast(types::F32, MemFlagsData::new(), bits)
        } else { bits };
        return CValue::by_val(value, layout);
    }
"""),
):
    anchor = f"    let {name} = cast_target_to_abi_params(cast, crate::rustle_be8(fx.tcx.sess));"
    if code.count(anchor) != 1:
        raise SystemExit("Unexpected BE8 scalar pass mode")
    code = code.replace(anchor, body + anchor)

# RV64 LP64D uses Cast for C scalar floating-point parameters and
# results even when the sole register already has the Rust value type.
# Keep these in SSA. Integer carriers, including varargs and exhausted
# FP register banks, and all aggregates still use the normal cast path.
code += """
fn rustle_rv64_scalar_fp<'tcx>(
    tcx: TyCtxt<'tcx>,
    layout: TyAndLayout<'tcx>,
    params: &[(Size, AbiParam)],
) -> bool {
    if tcx.sess.target.arch != rustc_target::spec::Arch::RiscV64
        || crate::rustle_softfloat(tcx.sess)
    {
        return false;
    }
    let ty = match layout.ty.kind() {
        ty::Float(ty::FloatTy::F32) => types::F32,
        ty::Float(ty::FloatTy::F64) => types::F64,
        _ => return false,
    };
    params == [(Size::ZERO, AbiParam::new(ty))]
}
"""
for name, body in (
    ("params", """
    if rustle_rv64_scalar_fp(fx.tcx, arg.layout(), &params) {
        return smallvec![arg.load_scalar(fx)];
    }"""),
    ("abi_params", """
    if rustle_rv64_scalar_fp(fx.tcx, layout, &abi_params) {
        return CValue::by_val(block_params[0], layout);
    }"""),
):
    anchor = f"    let {name} = cast_target_to_abi_params(cast, crate::rustle_be8(fx.tcx.sess));"
    code = code.replace(anchor, anchor + body)
mode.write_text(code)

# Rust's scalar LP64 helpers use the same integer register ABI as the
# post-pass above. Preserve nominal float types until that pass runs.
def softfloat_before(file, anchor, code):
    path = src / file
    text = path.read_text()
    if text.count(anchor) != 1:
        raise SystemExit(f"Unexpected soft-float arithmetic anchor in {file}")
    path.write_text(text.replace(anchor, code + anchor))


softfloat_before("num.rs", "        BinOp::Add => fx.bcx.ins().fadd(lhs, rhs),", """
        BinOp::Add | BinOp::Sub | BinOp::Mul | BinOp::Div
            if crate::rustle_scalar_softfloat(fx.tcx.sess) =>
        {
            let ty = fx.bcx.func.dfg.value_type(lhs);
            let name = match bin_op {
                BinOp::Add => ("__addsf3", "__adddf3"),
                BinOp::Sub => ("__subsf3", "__subdf3"),
                BinOp::Mul => ("__mulsf3", "__muldf3"),
                BinOp::Div => ("__divsf3", "__divdf3"),
                _ => unreachable!(),
            };
            fx.lib_call(if ty == types::F32 { name.0 } else { name.1 },
                vec![AbiParam::new(ty); 2], vec![AbiParam::new(ty)], &[lhs, rhs])[0]
        }
""")
softfloat_before("codegen_f16_f128.rs", "        types::F32 | types::F64 => fx.bcx.ins().fcmp(cc, lhs, rhs),", """
        types::F32 | types::F64
            if crate::rustle_scalar_softfloat(fx.tcx.sess) =>
        {
            // The comparison result is a C int on ARM64 and isize on RV64. Ordered
            // greater predicates use a negative result for unordered inputs.
            let (single, double, predicate) = match cc {
                FloatCC::Equal => ("__eqsf2", "__eqdf2", IntCC::Equal),
                FloatCC::NotEqual => ("__nesf2", "__nedf2", IntCC::NotEqual),
                FloatCC::LessThan => ("__ltsf2", "__ltdf2", IntCC::SignedLessThan),
                FloatCC::LessThanOrEqual => ("__lesf2", "__ledf2", IntCC::SignedLessThanOrEqual),
                FloatCC::GreaterThan => ("__gtsf2", "__gtdf2", IntCC::SignedGreaterThan),
                FloatCC::GreaterThanOrEqual => ("__gesf2", "__gedf2", IntCC::SignedGreaterThanOrEqual),
                _ => fx.tcx.dcx().fatal("unsupported scalar soft-float comparison"),
            };
            let name = if ty == types::F32 { single } else { double };
            let ret = if fx.tcx.sess.target.arch == Arch::AArch64 { types::I32 } else { types::I64 };
            let result = fx.lib_call(name, vec![AbiParam::new(ty); 2],
                vec![AbiParam::new(ret)], &[lhs, rhs])[0];
            let zero = fx.bcx.ins().iconst(ret, 0);
            fx.bcx.ins().icmp(predicate, result, zero)
        }
""")
softfloat_before("base.rs", "                                ty::Float(_) => CValue::by_val(fx.bcx.ins().fneg(val), layout),", """
                                ty::Float(_) if crate::rustle_scalar_softfloat(fx.tcx.sess) =>
                                {
                                    let ty = fx.bcx.func.dfg.value_type(val);
                                    let bits = codegen_bitcast(fx, ty.as_int(), val);
                                    let mask = if ty == types::F32 { i64::from(i32::MIN) } else { i64::MIN };
                                    let sign = fx.bcx.ins().iconst(ty.as_int(), mask);
                                    let neg = fx.bcx.ins().bxor(bits, sign);
                                    CValue::by_val(codegen_bitcast(fx, ty, neg), layout)
                                }
""")

softfloat_before("cast.rs", "    if from_ty.is_int() && to_ty.is_int() {", """
    if crate::rustle_scalar_softfloat(fx.tcx.sess) && from_ty != to_ty {
        if matches!(from_ty, types::F32 | types::F64) && to_ty.is_int() {
            return rustle_soft_to_int(fx, from, to_ty, to_signed);
        }
        let conversion = match (from_ty, to_ty) {
            (types::F32, types::F64) => Some(("__extendsfdf2", from_ty, from)),
            (types::F64, types::F32) => Some(("__truncdfsf2", from_ty, from)),
            (t, types::F32 | types::F64) if t.is_int() && t.bits() <= 64 => {
                let name = match (from_signed, to_ty) {
                    (true, types::F32) => "__floatdisf",
                    (true, _) => "__floatdidf",
                    (false, types::F32) => "__floatundisf",
                    (false, _) => "__floatundidf",
                };
                Some((name, types::I64, clif_intcast(fx, from, types::I64, from_signed)))
            }
            _ => None,
        };
        if let Some((name, ty, value)) = conversion {
            return fx.lib_call(name, vec![AbiParam::new(ty)], vec![AbiParam::new(to_ty)], &[value])[0];
        }
    }
""")
with (src / "cast.rs").open("a") as out:
    out.write("\n" + Path(__file__).with_name("softfloat-cast.rs").read_text())

after("codegen_f16_f128.rs", "fn f16_to_f64(fx: &mut FunctionCx<'_, '_, '_>, value: Value) -> Value {", """
    if crate::rustle_scalar_softfloat(fx.tcx.sess) {
        return fx.lib_call("__extendhfdf2", vec![AbiParam::new(types::F16)],
            vec![AbiParam::new(types::F64)], &[value])[0];
    }""")
after("codegen_f16_f128.rs", "            let rhs = f16_to_f32(fx, rhs);", """
            if crate::rustle_scalar_softfloat(fx.tcx.sess) {
                return fcmp(fx, cc, lhs, rhs);
            }""")

# Sign changes must preserve signed zero and signaling NaN payloads.
after("intrinsics/mod.rs", "    let (name, arg_count, ty, clif_ty) = match intrinsic {", """
        sym::copysignf16 | sym::copysignf32 | sym::copysignf64 | sym::copysignf128
            if crate::rustle_scalar_math(fx.tcx.sess, ret.layout().ty == fx.tcx.types.f16) =>
        {
            intrinsic_args!(fx, args => (x, y); intrinsic);
            let x = x.load_scalar(fx);
            let y = y.load_scalar(fx);
            let val = llvm::rustle_float_lane(fx, "llvm.copysign", x, Some(y));
            ret.write_cvalue(fx, CValue::by_val(val, ret.layout()));
            return true;
        }""")
softfloat_before("intrinsics/mod.rs", "                (sym::fabs, F32 | F64) => Codegen(fx.bcx.ins().fabs(x)),", """
                (sym::fabs, _) if crate::rustle_scalar_math(fx.tcx.sess, ret.layout().ty == fx.tcx.types.f16) => {
                    Codegen(llvm::rustle_float_lane(fx, "llvm.fabs", x, None))
                }
""")

# Ohm 1.100 uses separate intrinsics for each width.
legacy_round = "sym::floorf32 =>" in (src / "intrinsics/mod.rs").read_text()
for symbol, mode in (("floor", "Floor"), ("ceil", "Ceil"), ("trunc", "Trunc"),
                     ("round", "Round"), ("round_ties_even", "TiesEven")):
    if legacy_round:
        stem = symbol + ("_" if symbol == "round_ties_even" else "")
        after("intrinsics/mod.rs", "    let (name, arg_count, ty, clif_ty) = match intrinsic {", f"""
        sym::{stem}f16 | sym::{stem}f32 | sym::{stem}f64 | sym::{stem}f128
            if crate::rustle_scalar_math(fx.tcx.sess, ret.layout().ty == fx.tcx.types.f16) =>
        {{
            intrinsic_args!(fx, args => (x); intrinsic);
            let x = x.load_scalar(fx);
            let val = rustle_soft_round(fx, SoftRound::{mode}, x);
            ret.write_cvalue(fx, CValue::by_val(val, ret.layout()));
            return true;
        }}""")
    else:
        softfloat_before("intrinsics/mod.rs", "                (sym::fabs, F32 | F64) => Codegen(fx.bcx.ins().fabs(x)),", f"""
                (sym::{symbol}, F16 | F32 | F64 | F128) if crate::rustle_scalar_math(fx.tcx.sess, ret.layout().ty == fx.tcx.types.f16) => {{
                    Codegen(rustle_soft_round(fx, SoftRound::{mode}, x))
                }}
""")
with (src / "intrinsics/mod.rs").open("a") as out:
    out.write("\n" + Path(__file__).with_name("softfloat-round.rs").read_text())

softfloat_before("intrinsics/simd.rs", "        sym::simd_as | sym::simd_cast => {", """
        // Never produce FP or SIMD instructions on integer-only targets.
        // Binary128 has its own scalar lowering above.
        sym::simd_add | sym::simd_sub | sym::simd_mul | sym::simd_div | sym::simd_rem
        | sym::simd_reduce_add_ordered | sym::simd_reduce_add_unordered
        | sym::simd_reduce_mul_ordered | sym::simd_reduce_mul_unordered
        | sym::simd_neg | sym::simd_fabs | sym::simd_fma | sym::simd_relaxed_fma
        | sym::simd_fsqrt | sym::simd_ceil | sym::simd_floor | sym::simd_trunc
        | sym::simd_round | sym::simd_round_ties_even
            if crate::rustle_scalar_softfloat(fx.tcx.sess)
                && generic_args.type_at(0).is_simd()
                && [fx.tcx.types.f16, fx.tcx.types.f32, fx.tcx.types.f64]
                    .contains(&generic_args.type_at(0).simd_size_and_type(fx.tcx).1) =>
        {
            match intrinsic {
                sym::simd_add | sym::simd_sub | sym::simd_mul | sym::simd_div | sym::simd_rem => {
                    intrinsic_args!(fx, args => (a, b); intrinsic);
                    let op = match intrinsic {
                        sym::simd_add => BinOp::Add,
                        sym::simd_sub => BinOp::Sub,
                        sym::simd_mul => BinOp::Mul,
                        sym::simd_div => BinOp::Div,
                        _ => BinOp::Rem,
                    };
                    simd_pair_for_each_lane_typed(fx, a, b, ret, &|fx, x, y| {
                        crate::num::codegen_float_binop(fx, op, x, y)
                    });
                }
                sym::simd_reduce_add_ordered | sym::simd_reduce_add_unordered
                | sym::simd_reduce_mul_ordered | sym::simd_reduce_mul_unordered => {
                    let a = codegen_operand(fx, &args[0].node);
                    let acc = args.get(1).map(|arg| codegen_operand(fx, &arg.node).load_scalar(fx));
                    let op = match intrinsic {
                        sym::simd_reduce_add_ordered | sym::simd_reduce_add_unordered => BinOp::Add,
                        _ => BinOp::Mul,
                    };
                    simd_reduce(fx, a, acc, ret, &|fx, ty, x, y| {
                        let layout = fx.layout_of(ty);
                        let x = CValue::by_val(x, layout);
                        let y = CValue::by_val(y, layout);
                        crate::num::codegen_float_binop(fx, op, x, y).load_scalar(fx)
                    });
                }
                sym::simd_fma | sym::simd_relaxed_fma => {
                    intrinsic_args!(fx, args => (a, b, c); intrinsic);
                    simd_trio_for_each_lane(fx, a, b, c, ret, &|fx, _, _, x, y, z| {
                        llvm::rustle_math_call(fx, "fma", &[x, y, z])
                    });
                }
                _ => {
                    intrinsic_args!(fx, args => (a); intrinsic);
                    simd_for_each_lane(fx, a, ret, &|fx, _, _, x| {
                        let ty = fx.bcx.func.dfg.value_type(x);
                        match intrinsic {
                            sym::simd_neg => {
                                let bits = codegen_bitcast(fx, ty.as_int(), x);
                                let sign = fx.bcx.ins().iconst(ty.as_int(), 1i64 << (ty.bits() - 1));
                                let neg = fx.bcx.ins().bxor(bits, sign);
                                codegen_bitcast(fx, ty, neg)
                            }
                            sym::simd_fabs => llvm::rustle_float_lane(fx, "llvm.fabs", x, None),
                            sym::simd_fsqrt => llvm::rustle_math_call(fx, "sqrt", &[x]),
                            sym::simd_ceil => rustle_soft_round(fx, SoftRound::Ceil, x),
                            sym::simd_floor => rustle_soft_round(fx, SoftRound::Floor, x),
                            sym::simd_trunc => rustle_soft_round(fx, SoftRound::Trunc, x),
                            sym::simd_round => rustle_soft_round(fx, SoftRound::Round, x),
                            sym::simd_round_ties_even => rustle_soft_round(fx, SoftRound::TiesEven, x),
                            _ => unreachable!(),
                        }
                    });
                }
            }
        }
""")

# Call the correctly sized compiler-builtins entry point directly. Widening
# an f16 fused operation through f32 can introduce double rounding.
for operation, arity, libm in (("sqrt", 1, "sqrt"), ("fma", 3, "fma"),
                               ("minimum", 2, "fminimum"), ("maximum", 2, "fmaximum"),
                               ("minimum_number_nsz_", 2, "fminimum_num"),
                               ("maximum_number_nsz_", 2, "fmaximum_num")):
    symbols = [operation, "fmuladd"] if operation == "fma" else [operation]
    if arity == 2 or legacy_round:
        symbols = [f"{op}f{width}" for op in symbols for width in (16, 32, 64, 128)]
    pattern = " | ".join(f"sym::{symbol}" for symbol in symbols)
    after("intrinsics/mod.rs", "    let (name, arg_count, ty, clif_ty) = match intrinsic {", f"""
        {pattern} if crate::rustle_scalar_math(fx.tcx.sess, ret.layout().ty == fx.tcx.types.f16) => {{
            assert_eq!(args.len(), {arity});
            let values: Vec<_> = args.iter().map(|arg| {{
                codegen_operand(fx, &arg.node).load_scalar(fx)
            }}).collect();
            let value = llvm::rustle_math_call(fx, "{libm}", &values);
            ret.write_cvalue(fx, CValue::by_val(value, ret.layout()));
            return true;
        }}""")

# AAPCS soft-float casts scalar FP arguments and results at the C boundary.
# RV64 LP64 uses FloatBits for half, single and double parameters only.
# A runtime helper and its Rust definition can occur in the same CGU when
# rebuilding compiler-builtins. Declare the symbol with its physical ABI,
# preserving nominal SSA types until rustle_lower_softfloat runs.
path = src / "abi/mod.rs"
code = path.read_text()
anchor = """        let func_id = declare_import_function(self.tcx, self.module, name, &sig);
        let func_ref = self.module.declare_func_in_func(func_id, self.bcx.func);"""
if code.count(anchor) != 1:
    raise SystemExit("Unexpected runtime call ABI")
path.write_text(code.replace(anchor, """        let soft = crate::rustle_scalar_softfloat(self.tcx.sess);
        let mut physical;
        let declaration = if soft {
            physical = sig.clone();
            if self.tcx.sess.target.arch == Arch::AArch64 {
                for arg in physical.params.iter_mut().chain(&mut physical.returns) {
                    if arg.value_type.is_float() {
                        arg.value_type = arg.value_type.as_int();
                    }
                }
            } else {
                for arg in &mut physical.params {
                    if matches!(arg.value_type, types::F16 | types::F32 | types::F64) {
                        arg.value_type = arg.value_type.as_int();
                    }
                }
            }
            &physical
        } else {
            &sig
        };
        let func_id = declare_import_function(self.tcx, self.module, name, declaration);
        let func_ref = self.module.declare_func_in_func(func_id, self.bcx.func);
        if soft {
            let sig_ref = self.bcx.func.dfg.ext_funcs[func_ref].signature;
            self.bcx.func.dfg.signatures[sig_ref] = sig;
        }"""))
