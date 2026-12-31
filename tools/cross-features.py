"""Select AArch64 ISA flags and keep unsupported extensions out of cfg."""
from pathlib import Path
import sys

lib = Path(sys.argv[1]) / "src/lib.rs"
text = lib.read_text()
lib.with_name("aarch64-presets.txt").write_bytes(
    Path(__file__).with_name("aarch64-presets.txt").read_bytes()
)


def insert(anchor, addition):
    global text
    if text.count(anchor) != 1:
        raise SystemExit("Unexpected AArch64 feature staging anchor")
    text = text.replace(anchor, addition + anchor)


for table in ("arm-cfg.txt", "x86-cfg.txt", "platform-cfg.txt"):
    lib.with_name(table).write_bytes(Path(__file__).with_name(table).read_bytes())

insert("            } else if sess.target.arch == Arch::RiscV64 {", """            } else if matches!(sess.target.arch, Arch::Arm | Arch::X86)
                || (rustle_platform_probe(sess) && !matches!(sess.target.arch,
                    Arch::AArch64 | Arch::RiscV64 | Arch::X86_64 | Arch::S390x))
            {
                // Cargo asks about every workspace platform, even when no
                // selected package emits code there. Describe the built-in
                // default CPU without relaxing the Cranelift ISA check.
                let triple = sess.opts.target_triple.to_string();
                let table = match sess.target.arch {
                    Arch::X86 => include_str!("x86-cfg.txt"),
                    Arch::Arm => include_str!("arm-cfg.txt"),
                    _ => include_str!("platform-cfg.txt"),
                };
                let defaults = table.lines().find_map(|line| {
                    let (names, flags) = line.split_once(':')?;
                    names.split_ascii_whitespace().any(|t| t == triple).then_some(flags)
                }).unwrap_or("");
                // Internal ABI features such as PowerPC hard-float and
                // i686 UEFI soft-float are absent from public cfg output.
                // Unrecognized Xtensa CPUs lack even the exception feature
                // implied by the windowed ABI. Preserve rustc's diagnostic.
                let abi = sess.target.abi_required_features();
                let known = sess.target.arch != Arch::Xtensa || !defaults.is_empty();
                rustc_codegen_ssa::target_features::internal_target_features::<0>(
                    sess,
                    |_| Default::default(),
                    |name| (known && abi.required.contains(&name))
                        || defaults.split_ascii_whitespace().any(|flag| flag == name),
                )
            } else if sess.target.arch == Arch::AArch64 {
                rustle_aarch64_features(sess, &target_features)
""")
insert("    match isa_builder.finish(flags) {", """
    if sess.target.arch == Arch::AArch64 {
        for &(rust, flag) in RUSTLE_AARCH64_FLAGS {
            let enabled = sess.internal_target_features.contains(&Symbol::intern(rust));
            isa_builder.set(flag, if enabled { "true" } else { "false" }).unwrap();
        }
    }
""")

text += """

// Both pinned Cranelift arm64 backends expose these ISA settings.
const RUSTLE_AARCH64_FLAGS: &[(&str, &str)] = &[
    ("lse", "has_lse"), ("fp16", "has_fp16"),
    ("dotprod", "has_dotprod"), ("i8mm", "has_i8mm"),
];

const RUSTLE_AARCH64_INTRINSICS: &[&str] = &[
    "neon", "aes", "sha2", "sha3", "crc", "rdm",
    "fcma", "fhm", "frintts", "jsconv", "faminmax", "bf16", "lut", "fp8", "rand", "mte",
];

fn rustle_outline_runtime(sess: &EarlySession) -> bool {
    matches!(sess.opts.target_triple.to_string().as_str(),
        "aarch64-unknown-linux-gnu" | "aarch64-unknown-linux-musl"
        | "aarch64-linux-android" | "aarch64-oe-linux-gnu" | "aarch64-unknown-fuchsia"
        | "aarch64-unknown-freebsd" | "aarch64-unknown-openbsd"
        | "aarch64_be-unknown-linux-gnu" | "aarch64_be-unknown-linux-musl"
        | "aarch64-pc-windows-gnullvm" | "aarch64-pc-windows-msvc")
}

fn rustle_aarch64_features(sess: &EarlySession, defaults: &[Symbol]) -> UnordSet<Symbol> {
    // Restrict the pinned compiler's CPU defaults to supported operations.
    // rustc expands architectural revisions and applies ordered user toggles.
    let explicit = sess.opts.cg.target_cpu.as_deref().filter(|&name| name != "native");
    let selected = explicit.unwrap_or(sess.target.cpu.as_ref());
    // Read-only target discovery also describes architecture revisions
    // that Cranelift has no whole-CPU switch for. Use the target's baseline
    // CPU, never an unvalidated -Ctarget-cpu or -Ctarget-feature request.
    let platform = rustle_platform_probe(sess)
        && explicit.is_none() && sess.opts.cg.target_feature.is_empty();
    // S4 uses the same ARMv8.3-A defaults as A12. It is accepted by
    // rustc for arm64_32 but omitted from the list of CPU names.
    let alias = if platform && selected == "apple-s4" { "apple-a12" } else { selected };
    let preset = include_str!("aarch64-presets.txt").lines().find_map(|line| {
        let (names, flags) = line.split_once(": ")?;
        names.split_ascii_whitespace().any(|cpu| cpu == alias).then_some(flags)
    });
    if explicit.is_some() && (preset.is_none() || rustle_softfloat(sess)) {
        sess.dcx().fatal(format!("unsupported AArch64 target CPU {selected}"));
    }
    let cpu = preset.filter(|_| !rustle_softfloat(sess)).unwrap_or("");
    let revision: &[&str] = match alias {
        "apple-a7" => &["pmuv3"],
        "apple-a12" => &["pmuv3", "v8.3a"],
        "apple-m1" => &["pmuv3", "v8.4a", "dpb2", "flagm2", "lse2", "rcpc2", "sb", "ssbs"],
        _ => &[],
    };
    let features = rustc_codegen_ssa::target_features::internal_target_features::<0>(
        sess,
        |_| Default::default(),
        |name| {
            (explicit.is_none() && defaults.contains(&Symbol::intern(name)))
                || (platform && revision.contains(&name))
                || cpu.split_ascii_whitespace().any(|flag| flag == name)
                || sess.target.features.split(',').any(|flag| match flag {
                    "+v8r" => matches!(name, "crc" | "lse")
                        || (platform && matches!(name, "dit" | "dpb" | "flagm" | "paca" | "pacg"
                            | "pan" | "ras" | "rcpc" | "rcpc2")),
                    "+v8.3a" if name == "fcma" => true,
                    "+crypto" => matches!(name, "aes" | "sha2"),
                    _ => flag.strip_prefix('+') == Some(name),
                })
        },
    );
    let abi = sess.target.abi_required_features();
    for &name in abi.required {
        if !features.contains(&Symbol::intern(name)) {
            sess.dcx().fatal(format!("Rustle AArch64 ABI requires feature {name}"));
        }
    }
    for &name in abi.incompatible {
        if features.contains(&Symbol::intern(name)) {
            sess.dcx().fatal(format!("Rustle AArch64 ABI forbids feature {name}"));
        }
    }
    if platform && (sess.target.pointer_width == 32 || !revision.is_empty()
        || sess.target.features.split(',').any(|f| matches!(f, "+v8.1a" | "+v8.3a" | "+v8r")))
    {
        return features;
    }
    // The backend provides dedicated lowering for these intrinsics in
    // llvm_aarch64.rs. Do not advertise whole CPU revisions or SVE.
    RUSTLE_AARCH64_INTRINSICS.iter().copied()
        .chain(RUSTLE_AARCH64_FLAGS.iter().map(|&(rust, _)| rust))
        .map(Symbol::intern)
        .filter(|sym| features.contains(sym))
        // Respect the target specification and ordered + / - overrides.
        // compiler-builtins uses this cfg to include the dispatch helpers.
        .chain((rustle_outline_runtime(sess) && features.contains(&Symbol::intern("outline-atomics")))
            .then(|| Symbol::intern("outline-atomics")))
        // rustc requires these ABI features to be enabled together.
        .chain(features.contains(&sym::neon).then(|| Symbol::intern("fp-armv8")))
        .collect()
}
"""
lib.write_text(text)

# LLVM names here identify rustc intrinsics. The expansion emits only CLIF.
arm = lib.parent / "intrinsics/llvm_aarch64.rs"
anchor = '        "llvm.aarch64.isb" => {'
text = arm.read_text()
if text.count(anchor) != 1:
    raise SystemExit("Unexpected AArch64 intrinsic dispatcher")
names = [f'"llvm.aarch64.neon.{op}.{shape}"'
         for op in ("sqrdmulh", "sqrdmlah", "sqrdmlsh")
         for shape in ("v4i16", "v8i16", "v2i32", "v4i32")]
cases = "        " + "\n        | ".join(names) + """ => {
            let (acc, x, y) = if intrinsic.contains(".sqrdmulh.") {
                intrinsic_args!(fx, args => (x, y); intrinsic);
                (None, x, y)
            } else {
                intrinsic_args!(fx, args => (a, x, y); intrinsic);
                (Some(a), x, y)
            };
            let (count, lane) = ret.layout().ty.simd_size_and_type(fx.tcx);
            let layout = fx.layout_of(lane);
            let narrow = fx.clif_type(lane).unwrap();
            let (wide, shift) = if narrow == types::I16 { (types::I32, 15) } else { (types::I64, 31) };
            for i in 0..count {
                let lhs = x.value_lane(fx, i).load_scalar(fx);
                let rhs = y.value_lane(fx, i).load_scalar(fx);
                let lhs = fx.bcx.ins().sextend(wide, lhs);
                let rhs = fx.bcx.ins().sextend(wide, rhs);
                let mut v = fx.bcx.ins().imul(lhs, rhs);
                // Negate before rounding for subtraction. Saturate only
                // after accumulation, even for MIN times MIN.
                if intrinsic.contains(".sqrdmlsh.") {
                    v = fx.bcx.ins().ineg(v);
                }
                let bias = fx.bcx.ins().iconst(wide, 1i64 << (shift - 1));
                v = fx.bcx.ins().iadd(v, bias);
                v = fx.bcx.ins().sshr_imm_u(v, shift);
                if let Some(a) = acc {
                    let addend = a.value_lane(fx, i).load_scalar(fx);
                    let addend = fx.bcx.ins().sextend(wide, addend);
                    v = fx.bcx.ins().iadd(v, addend);
                }
                let min = fx.bcx.ins().iconst(wide, -(1i64 << shift));
                let max = fx.bcx.ins().iconst(wide, (1i64 << shift) - 1);
                v = fx.bcx.ins().smax(v, min);
                v = fx.bcx.ins().smin(v, max);
                let result = fx.bcx.ins().ireduce(narrow, v);
                ret.place_lane(fx, i).write_cvalue(fx, CValue::by_val(result, layout));
            }
        }

"""
cases += """        "llvm.aarch64.rndr" | "llvm.aarch64.rndrrs" => {
            if !args.is_empty() {
                bug_on_incorrect_arg_count(intrinsic);
            }
            // Read the condition flags before any other generated code can
            // change them. Z=1 signals failure and the value is then zero.
            let read = if intrinsic == "llvm.aarch64.rndr" { 0xd53b_2400 } else { 0xd53b_2420 };
            let values = rustle_arm_system_leaf(fx, &[read, 0x1a9f_17e1], &[], 2); // cset w1, eq
            let bits = ret.place_field(fx, FieldIdx::from_usize(0));
            let status = ret.place_field(fx, FieldIdx::from_usize(1));
            bits.write_cvalue(fx, CValue::by_val(values[0], bits.layout()));
            let failed = fx.bcx.ins().ireduce(types::I8, values[1]);
            status.write_cvalue(fx, CValue::by_val(failed, status.layout()));
        }
        "llvm.aarch64.irg" | "llvm.aarch64.gmi" | "llvm.aarch64.addg"
        | "llvm.aarch64.subp" | "llvm.aarch64.ldg" | "llvm.aarch64.stg"
            if fx.pointer_type == types::I64 =>
        {
            if args.len() != 2 {
                bug_on_incorrect_arg_count(intrinsic);
            }
            let first = codegen_operand(fx, &args[0].node).load_scalar(fx);
            let mut inputs = vec![first];
            let word = if intrinsic == "llvm.aarch64.addg" {
                let offset = args[1].node.constant()
                    .and_then(|c| crate::constant::eval_mir_constant(fx, c).0.try_to_scalar_int())
                    .map(|s| s.to_uint(s.size()));
                let Some(offset @ 0..=15) = offset else {
                    fx.tcx.dcx().span_fatal(args[1].span, "AArch64 ADDG requires a constant tag offset in 0..=15");
                };
                0x9180_0000 | ((offset as u32) << 10) // addg x0, x0, #0, #offset
            } else {
                inputs.push(codegen_operand(fx, &args[1].node).load_scalar(fx));
                match intrinsic {
                    "llvm.aarch64.irg"  => 0x9ac1_1000, // irg x0, x0, x1
                    "llvm.aarch64.gmi"  => 0x9ac1_1400, // gmi x0, x0, x1
                    "llvm.aarch64.subp" => 0x9ac1_0000, // subp x0, x0, x1
                    "llvm.aarch64.ldg"  => 0xd960_0020, // ldg x0, [x1]
                    "llvm.aarch64.stg"  => 0xd920_0820, // stg x0, [x1]
                    _ => unreachable!(),
                }
            };
            let returns = usize::from(intrinsic != "llvm.aarch64.stg");
            let values = rustle_arm_system_leaf(fx, &[word], &inputs, returns);
            if returns != 0 {
                ret.write_cvalue(fx, CValue::by_val(values[0], ret.layout()));
            }
        }
"""
arm.write_text(text.replace(anchor, cases + anchor) + """
// Execute the hardware operation even if the result is discarded. The
// AArch64 calling convention supplies the inputs and results in x0/x1.
pub(super) fn rustle_arm_system_leaf(
    fx: &mut FunctionCx<'_, '_, '_>,
    words: &[u32],
    args: &[Value],
    outputs: usize,
) -> Vec<Value> {
    let sig = Signature {
        params: vec![AbiParam::new(types::I64); args.len()],
        returns: vec![AbiParam::new(types::I64); outputs],
        call_conv: fx.target_config.default_call_conv,
    };
    let mut bytes = 0xd503_245f_u32.to_le_bytes().to_vec(); // bti c
    for word in words {
        bytes.extend_from_slice(&word.to_le_bytes());
    }
    bytes.extend_from_slice(&0xd65f_03c0_u32.to_le_bytes()); // ret
    let id = fx.module.declare_anonymous_function(&sig).unwrap();
    fx.module.define_function_bytes(id, 4, &bytes, &[]).unwrap();
    let callee = fx.module.declare_func_in_func(id, fx.bcx.func);
    let call = fx.bcx.ins().call(callee, args);
    fx.bcx.inst_results(call).to_vec()
}
""")

text = arm.read_text()
start = text.index('        /*\n        _ if intrinsic.starts_with("llvm.aarch64.neon.sshl.v")')
end = text.index('        "llvm.aarch64.crc32b"', start)
names = [f'"llvm.aarch64.neon.{op}.{shape}"'
         for op in ("sshl", "ushl", "srshl", "urshl", "sqshl", "uqshl", "sqrshl", "uqrshl", "sqshlu")
         for shape in ("v8i8", "v16i8", "v4i16", "v8i16", "v2i32", "v4i32", "v1i64", "v2i64")]
cases = "        " + "\n        | ".join(names) + """ => {
            intrinsic_args!(fx, args => (a, b); intrinsic);
            let op = intrinsic.split('.').nth(3).unwrap();
            simd_pair_for_each_lane(fx, a, b, ret, &|fx, _, _, x, shift| {
                neon_shift(fx, op, x, shift)
            });
        }

"""
arm.write_text(text[:start] + cases + text[end:] +
               Path(__file__).with_name("neon-shift.rs").read_text())

text = arm.read_text()
names = [f'"llvm.aarch64.neon.{sign}{op}.{shape}"'
         for sign in ("s", "u") for op in ("abd", "hadd", "hsub", "rhadd")
         for shape in ("v8i8", "v16i8", "v4i16", "v8i16", "v2i32", "v4i32")]
cases = "        " + "\n        | ".join(names) + """ => {
            intrinsic_args!(fx, args => (a, b); intrinsic);
            let op = intrinsic.split('.').nth(3).unwrap();
            simd_pair_for_each_lane(fx, a, b, ret, &|fx, _, _, x, y| {
                let narrow = fx.bcx.func.dfg.value_type(x);
                let wide = match narrow {
                    types::I8 => types::I16,
                    types::I16 => types::I32,
                    types::I32 => types::I64,
                    _ => unreachable!(),
                };
                let (x, y) = if op.starts_with('s') {
                    (fx.bcx.ins().sextend(wide, x), fx.bcx.ins().sextend(wide, y))
                } else {
                    (fx.bcx.ins().uextend(wide, x), fx.bcx.ins().uextend(wide, y))
                };
                let v = if op.ends_with("abd") {
                    let diff = fx.bcx.ins().isub(x, y);
                    fx.bcx.ins().iabs(diff)
                } else {
                    // A widened subtraction can be negative for unsigned
                    // inputs. Shift before narrowing to keep the borrow.
                    let mut v = if op.ends_with("sub") {
                        fx.bcx.ins().isub(x, y)
                    } else {
                        fx.bcx.ins().iadd(x, y)
                    };
                    if op.ends_with("rhadd") {
                        let one = fx.bcx.ins().iconst(wide, 1);
                        v = fx.bcx.ins().iadd(v, one);
                    }
                    fx.bcx.ins().sshr_imm_u(v, 1)
                };
                fx.bcx.ins().ireduce(narrow, v)
            });
        }

"""
arm.write_text(text.replace(anchor, cases + anchor))

text = arm.read_text()
names = [f'"llvm.aarch64.neon.{op}.{shape}"'
         for op in ("rshrn", "sqshrn", "uqshrn", "sqshrun", "sqrshrn", "uqrshrn", "sqrshrun",
                    "sqxtn", "uqxtn", "sqxtun")
         for shape in ("v8i8", "v4i16", "v2i32")]
names += ['"llvm.aarch64.neon.sqshrn.i32"', '"llvm.aarch64.neon.uqshrn.i32"']
cases = "        " + "\n        | ".join(names) + """ => {
            let op = intrinsic.split('.').nth(3).unwrap();
            let (a, shift) = if op.contains("xt") {
                intrinsic_args!(fx, args => (a); intrinsic);
                (a, fx.bcx.ins().iconst(types::I32, 0))
            } else {
                intrinsic_args!(fx, args => (a, count); intrinsic);
                (a, count.load_scalar(fx))
            };
            let narrow = |fx: &mut FunctionCx<'_, '_, '_>, x: Value| {
                let wide = fx.bcx.func.dfg.value_type(x);
                let ty = match wide {
                    types::I16 => types::I8,
                    types::I32 => types::I16,
                    types::I64 => types::I32,
                    _ => unreachable!(),
                };
                let bits = ty.bits();
                let mut v = if op.starts_with('s') {
                    fx.bcx.ins().sshr(x, shift)
                } else {
                    fx.bcx.ins().ushr(x, shift)
                };
                if op.contains("rshr") {
                    // Add the last discarded bit after shifting. Adding a
                    // bias to the original input can overflow even at i64.
                    let one = fx.bcx.ins().iconst(types::I32, 1);
                    let prev = fx.bcx.ins().isub(shift, one);
                    let discarded = fx.bcx.ins().ushr(x, prev);
                    let one = fx.bcx.ins().iconst(wide, 1);
                    let carry = fx.bcx.ins().band(discarded, one);
                    v = fx.bcx.ins().iadd(v, carry);
                }
                if op.contains('q') {
                    let signed = op.starts_with('s') && !op.ends_with("un");
                    let low = if signed { -(1i64 << (bits - 1)) } else { 0 };
                    let min = fx.bcx.ins().iconst(wide, low);
                    let max = fx.bcx.ins().iconst(wide, low + (1i64 << bits) - 1);
                    if op.starts_with('s') {
                        v = fx.bcx.ins().smax(v, min);
                        v = fx.bcx.ins().smin(v, max);
                    } else {
                        v = fx.bcx.ins().umin(v, max);
                    }
                }
                fx.bcx.ins().ireduce(ty, v)
            };
            if intrinsic.ends_with(".i32") {
                let x = a.load_scalar(fx);
                let v = narrow(fx, x);
                ret.write_cvalue(fx, CValue::by_val(v, ret.layout()));
            } else {
                simd_for_each_lane(fx, a, ret, &|fx, _, _, x| narrow(fx, x));
            }
        }

"""
arm.write_text(text.replace(anchor, cases + anchor))

text = arm.read_text()
names = [f'"llvm.aarch64.neon.{op}.{shape}"'
         for op in ("raddhn", "rsubhn")
         for shape in ("v8i8", "v4i16", "v2i32")]
cases = "        " + "\n        | ".join(names) + """ => {
            intrinsic_args!(fx, args => (a, b); intrinsic);
            simd_pair_for_each_lane(fx, a, b, ret, &|fx, _, ty, x, y| {
                let narrow = fx.clif_type(ty).unwrap();
                let bits = i64::from(narrow.bits());
                let wide = fx.bcx.func.dfg.value_type(x);
                let bias = fx.bcx.ins().iconst(wide, 1i64 << (bits - 1));
                // These operations deliberately wrap at twice the result width.
                let v = if intrinsic.contains(".raddhn.") {
                    fx.bcx.ins().iadd(x, y)
                } else {
                    fx.bcx.ins().isub(x, y)
                };
                let v = fx.bcx.ins().iadd(v, bias);
                let v = fx.bcx.ins().ushr_imm_u(v, bits);
                fx.bcx.ins().ireduce(narrow, v)
            });
        }

"""
arm.write_text(text.replace(anchor, cases + anchor))

text = arm.read_text()
names = [f'"llvm.aarch64.neon.{op}.{shape}"'
         for op in ("sqabs", "sqneg", "suqadd", "usqadd")
         for shape in ("v8i8", "v16i8", "v4i16", "v8i16", "v2i32", "v4i32", "v1i64", "v2i64",
                       "i32", "i64")
         if op != "sqneg" or shape.startswith("v")]
cases = "        " + "\n        | ".join(names) + """ => {
            let op = intrinsic.split('.').nth(3).unwrap();
            let (a, b) = if op.ends_with("add") {
                intrinsic_args!(fx, args => (a, b); intrinsic);
                (a, b)
            } else {
                intrinsic_args!(fx, args => (a); intrinsic);
                (a, a)
            };
            let apply = |fx: &mut FunctionCx<'_, '_, '_>, x: Value, y: Value| {
                let ty = fx.bcx.func.dfg.value_type(x);
                let sign = 1i64 << (ty.bits() - 1);
                let max = fx.bcx.ins().iconst(ty, sign.wrapping_sub(1));
                if op == "suqadd" {
                    // Unsigned headroom is exact even for MIN + UINT_MAX.
                    let room = fx.bcx.ins().isub(max, x);
                    let delta = fx.bcx.ins().umin(room, y);
                    fx.bcx.ins().iadd(x, delta)
                } else if op == "usqadd" {
                    let zero = fx.bcx.ins().iconst(ty, 0);
                    let negative = fx.bcx.ins().icmp(IntCC::SignedLessThan, y, zero);
                    let sum = fx.bcx.ins().iadd(x, y);
                    let carry = fx.bcx.ins().icmp(IntCC::UnsignedLessThan, sum, x);
                    let clipped = fx.bcx.ins().bxor(negative, carry);
                    let mask = fx.bcx.ins().iconst(ty, -1);
                    let limit = fx.bcx.ins().select(negative, zero, mask);
                    fx.bcx.ins().select(clipped, limit, sum)
                } else {
                    let min = fx.bcx.ins().iconst(ty, sign);
                    let overflow = fx.bcx.ins().icmp(IntCC::Equal, x, min);
                    let raw = if op == "sqneg" {
                        fx.bcx.ins().ineg(x)
                    } else {
                        fx.bcx.ins().iabs(x)
                    };
                    fx.bcx.ins().select(overflow, max, raw)
                }
            };
            if ret.layout().ty.is_simd() {
                simd_pair_for_each_lane(fx, a, b, ret, &|fx, _, _, x, y| apply(fx, x, y));
            } else {
                let x = a.load_scalar(fx);
                let y = b.load_scalar(fx);
                let v = apply(fx, x, y);
                ret.write_cvalue(fx, CValue::by_val(v, ret.layout()));
            }
        }

"""
arm.write_text(text.replace(anchor, cases + anchor))

text = arm.read_text()
start = text.index('        "llvm.aarch64.neon.uaddlv.i32.v16i8" => {')
end = text.index('        _ if intrinsic.starts_with("llvm.aarch64.neon.faddv.f32.v")', start)
names = [f'"llvm.aarch64.neon.{sign}addlv.i{max(32, 2*bits)}.v{size//bits}i{bits}"'
         for sign in "su" for bits in (8, 16, 32) for size in (64, 128)]
cases = "        " + "\n        | ".join(names) + """ => {
            intrinsic_args!(fx, args => (v); intrinsic);
            let (count, _) = v.layout().ty.simd_size_and_type(fx.tcx);
            let ty = fx.clif_type(ret.layout().ty).unwrap();
            let mut sum = fx.bcx.ins().iconst(ty, 0);
            for i in 0..count {
                let lane = v.value_lane(fx, i).load_scalar(fx);
                let value = if intrinsic.contains(".saddlv.") {
                    fx.bcx.ins().sextend(ty, lane)
                } else {
                    fx.bcx.ins().uextend(ty, lane)
                };
                sum = fx.bcx.ins().iadd(sum, value);
            }
            // The byte forms write a halfword in the SIMD register. The
            // scalar i32 result reads that halfword with the upper bits clear.
            if intrinsic.ends_with("i8") {
                let mask = fx.bcx.ins().iconst(ty, 65535);
                sum = fx.bcx.ins().band(sum, mask);
            }
            ret.write_cvalue(fx, CValue::by_val(sum, ret.layout()));
        }

"""
names = [f'"llvm.aarch64.neon.{sign}{op}.v{n}i32.v{n*4}i8"'
         for sign in ("s", "u", "us") for op in ("dot", "mmla")
         for n in ((2, 4) if op == "dot" else (4,))]
cases += "        " + "\n        | ".join(names) + """ => {
            intrinsic_args!(fx, args => (acc, a, b); intrinsic);
            let op = intrinsic.split('.').nth(3).unwrap();
            let (count, lane) = ret.layout().ty.simd_size_and_type(fx.tcx);
            let layout = fx.layout_of(lane);
            for i in 0..count {
                let mut v = acc.value_lane(fx, i).load_scalar(fx);
                // MMLA multiplies two rows by two columns stored contiguously.
                let (row, col, n) = if op.ends_with("mmla") {
                    ((i / 2) * 8, (i % 2) * 8, 8)
                } else {
                    (i * 4, i * 4, 4)
                };
                for j in 0..n {
                    let x = a.value_lane(fx, row + j).load_scalar(fx);
                    let y = b.value_lane(fx, col + j).load_scalar(fx);
                    let x = if op.starts_with('s') {
                        fx.bcx.ins().sextend(types::I32, x)
                    } else {
                        fx.bcx.ins().uextend(types::I32, x)
                    };
                    let y = if op.starts_with('s') || op.starts_with("us") {
                        fx.bcx.ins().sextend(types::I32, y)
                    } else {
                        fx.bcx.ins().uextend(types::I32, y)
                    };
                    let product = fx.bcx.ins().imul(x, y);
                    v = fx.bcx.ins().iadd(v, product);
                }
                ret.place_lane(fx, i).write_cvalue(fx, CValue::by_val(v, layout));
            }
        }

"""
arm.write_text(text[:start] + cases + text[end:])

text = arm.read_text()
start = text.index('        // FIXME generalize vector types\n        "llvm.aarch64.neon.tbl1.v8i8"')
end = text.index('        "llvm.aarch64.neon.sshl.v8i8"', start)
names = [f'"llvm.aarch64.neon.{op}{tables}.v{n}i8"'
         for op in ("tbl", "tbx") for tables in range(1, 5) for n in (8, 16)]
cases = "        " + "\n        | ".join(names) + """ => {
            let op = intrinsic.split('.').nth(3).unwrap();
            let extend = op.starts_with("tbx");
            let banks = usize::from(op.as_bytes()[3] - b'0');
            if args.len() != banks + 1 + usize::from(extend) {
                crate::intrinsics::bug_on_incorrect_arg_count(intrinsic);
            }
            let mut operands = args.iter().map(|arg| codegen_operand(fx, &arg.node));
            let fallback = extend.then(|| operands.next().unwrap());
            let idx = operands.next_back().unwrap();
            let tables: Vec<_> = operands.collect();
            let (count, ty) = ret.layout().ty.simd_size_and_type(fx.tcx);
            let layout = fx.layout_of(ty);
            let mask = fx.bcx.ins().iconst(types::I8, 15);
            for i in 0..count {
                let index = idx.value_lane(fx, i).load_scalar(fx);
                // Limit the address before loading any table. Out-of-range
                // indices select zero (TBL) or the original lane (TBX).
                let offset = fx.bcx.ins().band(index, mask);
                let bank = fx.bcx.ins().ushr_imm_u(index, 4);
                let mut result = if let Some(v) = fallback {
                    v.value_lane(fx, i).load_scalar(fx)
                } else {
                    fx.bcx.ins().iconst(types::I8, 0)
                };
                for (j, table) in tables.iter().enumerate() {
                    let byte = table.value_lane_dyn(fx, offset).load_scalar(fx);
                    let active = fx.bcx.ins().icmp_imm_u(IntCC::Equal, bank, j as i64);
                    result = fx.bcx.ins().select(active, byte, result);
                }
                ret.place_lane(fx, i).write_cvalue(fx, CValue::by_val(result, layout));
            }
        }

"""
arm.write_text(text[:start] + cases + text[end:])

text = arm.read_text()
names = [f'"llvm.aarch64.neon.vsli.v{size//bits}i{bits}"'
         for bits in (8, 16, 32, 64) for size in (64, 128)]
cases = "        " + "\n        | ".join(names) + """ => {
            intrinsic_args!(fx, args => (a, b, amount); intrinsic);
            let shift = amount.load_scalar(fx);
            simd_pair_for_each_lane(fx, a, b, ret, &|fx, _, _, x, y| {
                let ty = fx.bcx.func.dfg.value_type(x);
                let ones = fx.bcx.ins().iconst(ty, -1);
                let high = fx.bcx.ins().ishl(ones, shift);
                let low = fx.bcx.ins().band_not(x, high);
                let insert = fx.bcx.ins().ishl(y, shift);
                fx.bcx.ins().bor(low, insert)
            });
        }

        "llvm.aarch64.neon.sqdmulls.scalar"
        | "llvm.aarch64.neon.sqdmull.v4i32"
        | "llvm.aarch64.neon.sqdmull.v2i64" => {
            intrinsic_args!(fx, args => (a, b); intrinsic);
            let double = |fx: &mut FunctionCx<'_, '_, '_>, x: Value, y: Value| {
                let wide = if fx.bcx.func.dfg.value_type(x) == types::I16 {
                    types::I32
                } else {
                    types::I64
                };
                let lhs = fx.bcx.ins().sextend(wide, x);
                let rhs = fx.bcx.ins().sextend(wide, y);
                let product = fx.bcx.ins().imul(lhs, rhs);
                let value = fx.bcx.ins().iadd(product, product);
                // Only MIN * MIN overflows when doubled. No negative
                // product can give the signed minimum of the wide type.
                let min = fx.bcx.ins().iconst(wide, if wide == types::I32 { i64::from(i32::MIN) } else { i64::MIN });
                let max = fx.bcx.ins().bnot(min);
                let overflow = fx.bcx.ins().icmp(IntCC::Equal, value, min);
                fx.bcx.ins().select(overflow, max, value)
            };
            if intrinsic.ends_with(".scalar") {
                let x = a.load_scalar(fx);
                let y = b.load_scalar(fx);
                let v = double(fx, x, y);
                ret.write_cvalue(fx, CValue::by_val(v, ret.layout()));
            } else {
                simd_pair_for_each_lane(fx, a, b, ret, &|fx, _, _, x, y| double(fx, x, y));
            }
        }

"""
arm.write_text(text.replace(anchor, cases + anchor))

text = arm.read_text()
start = text.index('        "llvm.aarch64.neon.fcvtns.v4i32.v4f32" => {')
end = text.index('        "llvm.aarch64.neon.frecpe.v4f32" => {', start)
shapes = ("i32.f32", "i64.f64", "v2i32.v2f32", "v4i32.v4f32", "v1i64.v1f64", "v2i64.v2f64")
names = [f'"llvm.aarch64.neon.fcvt{mode}{sign}.{shape}"'
         for mode in "amnp" for sign in "su" for shape in shapes]
cases = "        " + "\n        | ".join(names) + """ => {
            intrinsic_args!(fx, args => (a); intrinsic);
            let op = intrinsic.split('.').nth(3).unwrap();
            let convert = |fx: &mut FunctionCx<'_, '_, '_>, x: Value| {
                let single = fx.bcx.func.dfg.value_type(x) == types::F32;
                let int = if single { types::I32 } else { types::I64 };
                let rounded = match op.as_bytes()[4] {
                    b'm' => fx.bcx.ins().floor(x),
                    b'p' => fx.bcx.ins().ceil(x),
                    b'n' => fx.bcx.ins().nearest(x),
                    b'a' => {
                        // Do not add 0.5 before rounding. That would turn
                        // the predecessor of 0.5 into a false tie.
                        let abs = fx.bcx.ins().fabs(x);
                        let floor = fx.bcx.ins().floor(abs);
                        let ceil = fx.bcx.ins().ceil(abs);
                        let frac = fx.bcx.ins().fsub(abs, floor);
                        let half = if single {
                            fx.bcx.ins().f32const(0.5)
                        } else {
                            fx.bcx.ins().f64const(0.5)
                        };
                        let up = fx.bcx.ins().fcmp(FloatCC::GreaterThanOrEqual, frac, half);
                        let mag = fx.bcx.ins().select(up, ceil, floor);
                        fx.bcx.ins().fcopysign(mag, x)
                    }
                    _ => unreachable!(),
                };
                if op.ends_with('s') {
                    fx.bcx.ins().fcvt_to_sint_sat(int, rounded)
                } else {
                    fx.bcx.ins().fcvt_to_uint_sat(int, rounded)
                }
            };
            if ret.layout().ty.is_simd() {
                simd_for_each_lane(fx, a, ret, &|fx, _, _, x| convert(fx, x));
            } else {
                let x = a.load_scalar(fx);
                let v = convert(fx, x);
                ret.write_cvalue(fx, CValue::by_val(v, ret.layout()));
            }
        }

"""
arm.write_text(text[:start] + cases + text[end:])

text = arm.read_text()
names = [f'"llvm.aarch64.neon.{op}.{shape}"'
         for op in ("facge", "facgt") for shape in shapes]
names += [f'"llvm.aarch64.neon.fabd.{shape.split(".")[1]}"'
          for shape in shapes if shape.startswith("v")]
cases = "        " + "\n        | ".join(names) + """ => {
            intrinsic_args!(fx, args => (a, b); intrinsic);
            let op = intrinsic.split('.').nth(3).unwrap();
            let absolute = |fx: &mut FunctionCx<'_, '_, '_>, x: Value, y: Value| {
                if op == "fabd" {
                    let diff = fx.bcx.ins().fsub(x, y);
                    return fx.bcx.ins().fabs(diff);
                }
                let lhs = fx.bcx.ins().fabs(x);
                let rhs = fx.bcx.ins().fabs(y);
                let cc = if op == "facge" { FloatCC::GreaterThanOrEqual } else { FloatCC::GreaterThan };
                let cmp = fx.bcx.ins().fcmp(cc, lhs, rhs);
                let int = if fx.bcx.func.dfg.value_type(x) == types::F32 { types::I32 } else { types::I64 };
                let bit = fx.bcx.ins().uextend(int, cmp);
                fx.bcx.ins().ineg(bit)
            };
            if ret.layout().ty.is_simd() {
                simd_pair_for_each_lane(fx, a, b, ret, &|fx, _, _, x, y| absolute(fx, x, y));
            } else {
                let x = a.load_scalar(fx);
                let y = b.load_scalar(fx);
                let v = absolute(fx, x, y);
                ret.write_cvalue(fx, CValue::by_val(v, ret.layout()));
            }
        }

"""
arm.write_text(text.replace(anchor, cases + anchor))

text = arm.read_text()
start = text.index('        "llvm.aarch64.neon.ld1x4.v16i8.p0" => {')
end = text.index('        _ if intrinsic.starts_with("llvm.aarch64.neon.abs.v")', start)
ops = [pattern.format(n) for n in (2, 3, 4) for pattern in
       ("ld1x{}", "st1x{}", "ld{}", "st{}", "ld{}r", "ld{}lane", "st{}lane")]
patterns = " | ".join(f'"{op}"' for op in ops)
cases = """        _ if intrinsic.starts_with("llvm.aarch64.neon.")
            && matches!(intrinsic.split('.').nth(3), Some(PATTERNS)) => {
            let op = intrinsic.split('.').nth(3).unwrap();
            let load = op.starts_with("ld");
            let replicate = op.ends_with('r');
            let single = op.ends_with("lane");
            let sequential = op.contains('x');
            let n = usize::from(op.as_bytes()[if sequential { 4 } else { 2 }] - b'0');
            let inputs = if !load || single { n } else { 0 };
            if args.len() != inputs + usize::from(single) + 1 {
                bug_on_incorrect_arg_count(intrinsic);
            }
            let vectors: Vec<_> = args[..inputs].iter().map(|a| codegen_operand(fx, &a.node)).collect();
            let ptr = codegen_operand(fx, &args.last().unwrap().node).load_scalar(fx);
            let vector = if load { ret.layout().field(&*fx, 0) } else { vectors[0].layout() };
            let (lanes, ty) = vector.ty.simd_size_and_type(fx.tcx);
            let width = fx.layout_of(ty).size.bytes();
            // Move raw bits, including signaling NaNs and half precision values.
            let raw = match width {
                1 => fx.tcx.types.u8,
                2 => fx.tcx.types.u16,
                4 => fx.tcx.types.u32,
                8 => fx.tcx.types.u64,
                _ => fx.tcx.dcx().fatal("unsupported NEON memory element width"),
            };
            let layout = fx.layout_of(raw);
            let clif = fx.clif_type(raw).unwrap();
            // At O0 the const generic is still a MIR local widened from i32
            // to i64. Use that operand directly for the lane selection.
            let index = single.then(|| codegen_operand(fx, &args[n].node).load_scalar(fx));
            // Read all operands before writing any result. In particular an
            // in-place deinterleave can overlap later source addresses.
            // The address operand may be less aligned than an element.
            // Route all external transfers through the same strict-alignment
            // checks used for scalar fields, without changing lane order.
            let memory = Pointer::new(ptr);
            let mut pending = Vec::new();
            for j in 0..n {
                let scalar = if replicate || (single && load) {
                    Some(memory.offset_i64(fx, (j as u64 * width) as i64)
                        .load(fx, clif, MemFlagsData::new()))
                } else { None };
                if let Some(idx) = index {
                    let mut chosen = None;
                    for i in 0..lanes {
                        let old = vectors[j].value_typed_lane(fx, raw, i).load_scalar(fx);
                        let at_lane = fx.bcx.ins().icmp_imm_u(IntCC::Equal, idx, i as i64);
                        if let Some(value) = scalar {
                            let result = fx.bcx.ins().select(at_lane, value, old);
                            pending.push((j, i, 0, result));
                        } else {
                            chosen = Some(fx.bcx.ins().select(at_lane, old, chosen.unwrap_or(old)));
                        }
                    }
                    if let Some(value) = chosen {
                        pending.push((j, 0, (j as u64 * width) as i32, value));
                    }
                    continue;
                }
                for i in 0..lanes {
                    let slot = if sequential { j as u64 * lanes + i } else { i * n as u64 + j as u64 };
                    let offset = (slot * width) as i32;
                    let val = if load {
                        scalar.unwrap_or_else(|| memory.offset_i64(fx, i64::from(offset))
                            .load(fx, clif, MemFlagsData::new()))
                    } else {
                        vectors[j].value_typed_lane(fx, raw, i).load_scalar(fx)
                    };
                    pending.push((j, i, offset, val));
                }
            }
            for (j, i, offset, val) in pending {
                if load {
                    let field = ret.place_field(fx, FieldIdx::from_usize(j));
                    field.place_typed_lane(fx, raw, i).write_cvalue(fx, CValue::by_val(val, layout));
                } else {
                    memory.offset_i64(fx, i64::from(offset)).store(fx, val, MemFlagsData::new());
                }
            }
        }

""".replace("PATTERNS", patterns)
arm.write_text(text[:start] + cases + text[end:])

# Use the target operation for estimates, NaN propagation, signed zero,
# and reduction order. A scalar approximation can change all four.
text = arm.read_text()
anchor = '        "llvm.aarch64.isb" => {'
if text.count(anchor) != 1:
    raise SystemExit("Unexpected AArch64 floating-point dispatcher")
instructions = {1: {}, 2: {}, 3: {}}
# PMUL keeps the low byte in each input lane. PMULL widens the result.
for lanes, size in ((8, "d"), (16, "q")):
    asm = f"pmul v0.{lanes}b, v0.{lanes}b, v1.{lanes}b"
    instructions[2][f"pmul.v{lanes}i8"] = (size, asm, size)

for shape, size, reg in (("f16", "h", "h0"), ("v4f16", "d", "v0.4h"), ("v8f16", "q", "v0.8h"),
                         ("f32", "s", "s0"), ("f64", "d", "d0"), ("v1f64", "d", "d0"),
                         ("v2f32", "d", "v0.2s"), ("v4f32", "q", "v0.4s"), ("v2f64", "q", "v0.2d")):
    scalar = not shape.startswith("v")
    vector = reg.startswith("v")
    unary = ["frecpe", "frsqrte"]
    binary = ["fmulx", "frecps", "frsqrts"]
    if shape.endswith("f16"):
        if vector:
            binary.append("fabd")
        cmp_ty = "i32" if scalar else shape.replace("f", "i")
        for op in ("facge", "facgt"):
            asm = f"{op} {reg}, {reg}, {reg.replace('0', '1')}"
            instructions[2][f"{op}.{cmp_ty}.{shape}"] = (size, asm, "s" if scalar else size)
        for mode in ("a", "m", "n", "p"):
            for sign in ("s", "u"):
                op = f"fcvt{mode}{sign}"
                integer = shape.replace("f", "i")
                instructions[1][f"{op}.{integer}.{shape}"] = (size, f"{op} {reg}, {reg}", size)
                if scalar:
                    for bits, gpr, dest in ((32, "w2", "s"), (64, "x2", "d")):
                        asm = f"{op} {gpr}, h0\nfmov {dest}0, {gpr}"
                        instructions[1][f"{op}.i{bits}.f16"] = (size, asm, dest)
    if scalar:
        unary.append("frecpx")
    if not scalar or shape == "f16":
        binary.extend(["fminnm", "fmaxnm", "fmin", "fmax"])
    if vector:
        binary.extend(["fminnmp", "fmaxnmp", "fminp", "fmaxp", "faddp"])
        # FEAT_FAMINMAX has only vector forms. Preserve the architecture's
        # NaN propagation, signed-zero handling, and floating-point flags.
        binary.extend(["famin", "famax"])
        # FP8 FSCALE reads signed integer powers from the second vector.
        asm = f"fscale {reg}, {reg}, {reg.replace('0', '1')}"
        instructions[2][f"fp8.fscale.{shape}"] = (size, asm, size)
    for op in unary:
        if (op, shape) != ("frecpe", "v4f32"):
            instructions[1][f"{op}.{shape}"] = (size, f"{op} {reg}, {reg}", size)
    for op in binary:
        if (op, shape) != ("frecps", "v4f32"):
            instructions[2][f"{op}.{shape}"] = (size, f"{op} {reg}, {reg}, {reg.replace('0', '1')}", size)
    if vector:
        for op in ("fadd", "fmax", "fmin", "fmaxnm", "fminnm"):
            dest = "d" if shape == "v2f64" else "s"
            if shape.endswith("f16"):
                if op == "fadd":
                    continue
                dest = "h"
                asm = f"{op}v h0, {reg}"
            elif shape == "v4f32" and op == "fadd":
                asm = "faddp v0.4s, v0.4s, v0.4s\nfaddp s0, v0.2s"
            elif shape == "v4f32":
                asm = f"{op}v s0, v0.4s"
            else:
                asm = f"{op}p {dest}0, {reg}"
            instructions[1][f"{op}v.{shape[-3:]}.{shape}"] = (size, asm, dest)
        if shape.endswith("f32"):
            for op in ("urecpe", "ursqrte"):
                instructions[1][f"{op}.{shape.replace('f', 'i')}"] = (size, f"{op} {reg}, {reg}", size)

    if vector:
        for angle in (90, 270):
            asm = f"fcadd {reg}, {reg}, {reg.replace('0', '1')}, #{angle}"
            instructions[2][f"vcadd.rot{angle}.{shape}"] = (size, asm, size)
        for angle in (0, 90, 180, 270):
            asm = f"fcmla {reg}, {reg.replace('0', '1')}, {reg.replace('0', '2')}, #{angle}"
            instructions[3][f"vcmla.rot{angle}.{shape}"] = (size, asm, size)
        if not shape.endswith("f16"):
            for op in ("frint32x", "frint32z", "frint64x", "frint64z"):
                instructions[1][f"{op}.{shape}"] = (size, f"{op} {reg}, {reg}", size)
        else:
            lanes = 2 if size == "d" else 4
            for op in ("fmlal", "fmlal2", "fmlsl", "fmlsl2"):
                asm = f"{op} v0.{lanes}s, v1.{lanes}h, v2.{lanes}h"
                instructions[3][f"{op}.v{lanes}f32.{shape}"] = (size, asm, size)
instructions[1]["fcvtxn.v2f32.v2f64"] = ("q", "fcvtxn v0.2s, v0.2d", "d")

# Scalar NEON instructions use the same lane width as their Rust
# signatures, including the low-byte shift count and saturating result.
instructions[1]["abs.i64"] = ("d", "abs d0, d0", "d")
for sign in ("s", "u"):
    instructions[1][f"scalar.{sign}qxtn.i32.i64"] = ("d", f"{sign}qxtn s0, d0", "s")
    for bits, size in ((32, "s"), (64, "d")):
        for op in ("qadd", "qsub", "qrshl", "qshl", "rshl"):
            if bits == 32 and op in ("qshl", "rshl"):
                continue
            asm = f"{sign}{op} {size}0, {size}0, {size}1"
            instructions[2][f"{sign}{op}.i{bits}"] = (size, asm, size)

# Scalar FJCVTZS and FRINT live directly under llvm.aarch64.
instructions[1]["fjcvtzs"] = ("d", "fjcvtzs w2, d0\nfmov s0, w2", "s")
for op in ("frint32x", "frint32z", "frint64x", "frint64z"):
    instructions[1][f"{op}.f64"] = ("d", f"{op} d0, d0", "d")
# Fixed-point conversions take an immediate fraction width. Use the
# architectural operation to retain single rounding and saturation.
fixed = {}
for sign in ("s", "u"):
    def conversion(fp, integer, float_reg, int_reg, float_mem, int_mem, bits):
        fixed[f"vcvtfp2fx{sign}.{integer}.{fp}"] = (
            float_mem, f"fcvtz{sign} {int_reg}, {float_reg}", int_mem, bits)
        fixed[f"vcvtfx{sign}2fp.{fp}.{integer}"] = (
            int_mem, f"{sign}cvtf {float_reg}, {int_reg}", float_mem, bits)

    for width, letter in ((16, "h"), (32, "s"), (64, "d")):
        for total, size in ((64, "d"), (128, "q")):
            lanes = total // width
            reg = "d0" if lanes == 1 else f"v0.{lanes}{letter}"
            conversion(f"v{lanes}f{width}", f"v{lanes}i{width}", reg, reg, size, size, width)
        # Pinned stdarch uses i32/i64 overloads with f16. Its LLVM
        # backend converts in an H register and stores the zero-extended
        # lane. A GP destination would change both saturation and sign.
        for bits, size in ((32, "s"), (64, "d")):
            if width in (16, bits):
                reg = letter + "0"
                conversion(f"f{width}", f"i{bits}", reg, reg, letter, size, width)

# LUTI2/4 consume an immediate selecting a group of packed indices.
# Keep each input width so a 64-bit table or index never loads 16 bytes.
lookup = {2: {}, 3: {}}
for suffix, index_size, groups in (("lane", "d", 1), ("laneq", "q", 2)):
    for table_size, lanes in (("d", 8), ("q", 16)):
        sizes = table_size + index_size
        lookup[2][f"vluti2.{suffix}.v16i8.v{lanes}i8"] = (
            sizes, "luti2 v0.16b, {{v0.16b}}, v1[{lane}]", "q", 2 * groups)
        lookup[2][f"vluti2.{suffix}.v8i16.v{lanes // 2}i16"] = (
            sizes, "luti2 v0.8h, {{v0.8h}}, v1[{lane}]", "q", 4 * groups)
    lookup[2][f"vluti4q.{suffix}.v16i8"] = (
        "q" + index_size, "luti4 v0.16b, {{v0.16b}}, v1[{lane}]", "q", groups)
    lookup[3][f"vluti4q.{suffix}.x2.v8i16"] = (
        "qq" + index_size, "luti4 v0.8h, {{v0.8h, v1.8h}}, v2[{lane}]", "q", 2 * groups)

arms = []
for count, mapping in [*instructions.items(), (1, fixed), *lookup.items()]:
    is_lookup = mapping is lookup.get(count)
    patterns = []
    bodies = []
    for name, (size, instruction, dest, *limit) in mapping.items():
        namespace = "aarch64" if name == "fjcvtzs" or (name.startswith("frint") and name.endswith(".f64")) else "aarch64.neon"
        pattern = f'"llvm.{namespace}.{name}"'
        patterns.append(pattern)
        if mapping is fixed:
            template = f"ldr {size}0, [x0]\\n{instruction}, #{{scale}}\\nstr {dest}0, [x1]"
            bodies.append(f'                {pattern} if scale <= {limit[0]} => format!("{template}"),')
            continue
        if is_lookup:
            loads = "".join(f"ldr {reg}{i}, [x{i}]\\n" for i, reg in enumerate(size))
            template = f"{loads}{instruction}\\nstr {dest}0, [x{count}]"
            bodies.append(f'                {pattern} if lane < {limit[0]} => format!("{template}"),')
            continue
        loads = "".join(f"ldr {size}{i}, [x{i}]\n" for i in range(count))
        template = (loads + instruction + f"\nstr {dest}0, [x{count}]").replace("\n", "\\n")
        bodies.append(f'                {pattern} => "{template}",')
    inputs = ["a", "b", "c"][:count]
    arms.append("        " + "\n        | ".join(patterns) + " => {")
    if is_lookup:
        arms.append(f"            intrinsic_args!(fx, args => ({', '.join(inputs)}, _lane); intrinsic);")
        arms.append("""            let Some(lane) = crate::constant::mir_operand_get_const_val(fx, &args.last().unwrap().node) else {
                fx.tcx.dcx().fatal("expected a constant LUT index")
            };
            let lane = lane.to_u32();""")
        fallback = 'fx.tcx.dcx().fatal("LUT index out of range")'
    elif mapping is fixed:
        arms.append("""            intrinsic_args!(fx, args => (a, _scale); intrinsic);
            let Some(scale) = crate::constant::mir_operand_get_const_val(fx, &args[1].node) else {
                fx.tcx.dcx().fatal("expected a constant fixed-point scale")
            };
            let scale = scale.to_u32();
            if scale == 0 {
                fx.tcx.dcx().fatal("fixed-point scale must be positive");
            }""")
        fallback = 'fx.tcx.dcx().fatal("fixed-point scale exceeds integer width")'
    else:
        arms.append(f"            intrinsic_args!(fx, args => ({', '.join(inputs)}); intrinsic);")
        fallback = "unreachable!()"
    arms.append("            let asm = match intrinsic {")
    arms.extend(bodies)
    arms.append(f"                _ => {fallback},")
    arms.append("""            };
            let result = CPlace::new_stack_slot(fx, ret.layout());""")
    for name in inputs:
        arms.append(f"            let {name} = {name}.force_stack(fx).0.get_addr(fx);")
    arms.append("""            let out = result.to_ptr().get_addr(fx);
            codegen_inline_asm_inner(
                fx,
                &[InlineAsmTemplatePiece::String(asm.into())],
                &[""")
    for i, value in enumerate(inputs + ["out"]):
        arms.append(f"""                    CInlineAsmOperand::In {{
                        reg: InlineAsmRegOrRegClass::Reg(InlineAsmReg::AArch64(AArch64InlineAsmReg::x{i})),
                        value: {value},
                    }},""")
    arms.append("""                ],
                InlineAsmOptions::NOSTACK,
            );
            let value = result.to_cvalue(fx);
            ret.write_cvalue_transmute(fx, value);
        }
""")
arm.write_text(text.replace(anchor, "\n".join(arms) + anchor))

# A CLIF memory fence cannot synchronize instruction fetch (ISB) and
# does not preserve the scope or completion requirements of DMB/DSB.
text = arm.read_text()
anchor = """        "llvm.aarch64.isb" => {
            fx.bcx.ins().fence();
        }"""
if text.count(anchor) != 1:
    raise SystemExit("Unexpected AArch64 barrier dispatcher")
arm.write_text(text.replace(anchor, """        "llvm.aarch64.dmb" | "llvm.aarch64.dsb" | "llvm.aarch64.isb" | "llvm.aarch64.hint" => {
            if args.len() != 1 {
                bug_on_incorrect_arg_count(intrinsic);
            }
            let imm = args[0].node.constant()
                .and_then(|c| crate::constant::eval_mir_constant(fx, c).0.try_to_scalar_int())
                .map(|v| v.to_uint(v.size()));
            let word = match (intrinsic, imm) {
                ("llvm.aarch64.isb", Some(15)) => 0xd503_3fdf,
                ("llvm.aarch64.dmb" | "llvm.aarch64.dsb", Some(scope @ 1..=15))
                    if scope & 3 != 0 =>
                {
                    let base = if intrinsic == "llvm.aarch64.dmb" { 0xd503_30bf } else { 0xd503_309f };
                    base | ((scope as u32) << 8)
                }
                // Only the six stdarch hints are safe in a private leaf.
                // Other HINT encodings can change the link register.
                ("llvm.aarch64.hint", Some(op @ 0..=5)) => 0xd503_201f | ((op as u32) << 5),
                _ => fx.tcx.dcx().span_fatal(args[0].span, format!("unsupported immediate for {intrinsic}")),
            };
            let _ = rustle_arm_system_leaf(fx, &[word], &[], 0);
        }"""))

# These SVE instructions use only scalar registers. Do not enable SVE in
# target_feature cfg or accept any scalable-vector signatures here.
scalar_counts = {}
for size, suffix in enumerate("bhwd"):
    scalar_counts["cnt" + suffix] = 0x0420e000 | (size << 22)
    for op, bits in (("sqinc", 0), ("uqinc", 0x400), ("sqdec", 0x800), ("uqdec", 0xc00)):
        for width, wide in (("n32", 0), ("n64", 1 << 20)):
            scalar_counts[op + suffix + "." + width] = 0x0420f000 | (size << 22) | wide | bits
names = " | ".join(f'"llvm.aarch64.sve.{name}"' for name in scalar_counts)
codes = "\n".join(f'                "llvm.aarch64.sve.{name}" => 0x{word:08x}u32,'
                  for name, word in scalar_counts.items())
text = arm.read_text()
anchor = '        "llvm.aarch64.dmb" | "llvm.aarch64.dsb"'
if text.count(anchor) != 1:
    raise SystemExit("Unexpected AArch64 scalar SVE dispatcher")
arm.write_text(text.replace(anchor, """        "llvm.aarch64.sve.setffr" => {
            if !args.is_empty() {
                bug_on_incorrect_arg_count(intrinsic);
            }
            // SETFFR writes the first-fault register and has no vector operands.
            let _ = rustle_arm_system_leaf(fx, &[0x252c_9000], &[], 0);
        }
        NAMES => {
            let mut word = match intrinsic {
CODES
                _ => unreachable!(),
            };
            let count = intrinsic.starts_with("llvm.aarch64.sve.cnt");
            if args.len() != if count { 1 } else { 3 } {
                bug_on_incorrect_arg_count(intrinsic);
            }
            let index = usize::from(!count);
            let pattern = args[index].node.constant()
                .and_then(|c| crate::constant::eval_mir_constant(fx, c).0.try_to_scalar_int())
                .map(|v| v.to_uint(v.size()));
            let Some(pattern @ (0..=13 | 29..=31)) = pattern else {
                fx.tcx.dcx().span_fatal(args[index].span, "expected a constant SVE count pattern");
            };
            word |= (pattern as u32) << 5;
            let mut operands = Vec::new();
            let narrow = intrinsic.ends_with(".n32");
            if !count {
                let factor = args[2].node.constant()
                    .and_then(|c| crate::constant::eval_mir_constant(fx, c).0.try_to_scalar_int())
                    .map(|v| v.to_uint(v.size()));
                let Some(factor @ 1..=16) = factor else {
                    fx.tcx.dcx().span_fatal(args[2].span, "expected a constant SVE multiplier in 1..=16");
                };
                word |= ((factor - 1) as u32) << 16;
                let value = codegen_operand(fx, &args[0].node).load_scalar(fx);
                // The n32 encoding reads W0 and ignores the upper bits.
                operands.push(if narrow { fx.bcx.ins().uextend(types::I64, value) } else { value });
            }
            let value = rustle_arm_system_leaf(fx, &[word], &operands, 1)[0];
            let value = if narrow { fx.bcx.ins().ireduce(types::I32, value) } else { value };
            ret.write_cvalue(fx, CValue::by_val(value, ret.layout()));
        }
""".replace("NAMES", names).replace("CODES", codes) + anchor))
