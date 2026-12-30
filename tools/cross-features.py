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


insert("            } else if sess.target.arch == Arch::RiscV64 {", """            } else if sess.target.arch == Arch::AArch64 {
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

fn rustle_aarch64_features(sess: &EarlySession, defaults: &[Symbol]) -> UnordSet<Symbol> {
    // Restrict the pinned compiler's CPU defaults to supported operations.
    // rustc expands architectural revisions and applies ordered user toggles.
    let explicit = sess.opts.cg.target_cpu.as_deref().filter(|&name| name != "native");
    let selected = explicit.unwrap_or(sess.target.cpu.as_ref());
    let preset = include_str!("aarch64-presets.txt").lines().find_map(|line| {
        let (names, flags) = line.split_once(": ")?;
        names.split_ascii_whitespace().any(|cpu| cpu == selected).then_some(flags)
    });
    if explicit.is_some() && (preset.is_none() || rustle_softfloat(sess)) {
        sess.dcx().fatal(format!("unsupported AArch64 target CPU {selected}"));
    }
    let cpu = preset.filter(|_| !rustle_softfloat(sess)).unwrap_or("");
    let features = rustc_codegen_ssa::target_features::internal_target_features::<0>(
        sess,
        |_| Default::default(),
        |name| {
            (explicit.is_none() && defaults.contains(&Symbol::intern(name)))
                || cpu.split_ascii_whitespace().any(|flag| flag == name)
                || sess.target.features.split(',').any(|flag| match flag {
                    "+v8r" => matches!(name, "crc" | "lse"),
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
    // The backend provides dedicated lowering for these intrinsics in
    // llvm_aarch64.rs. Do not advertise whole CPU revisions or SVE.
    ["neon", "aes", "sha2", "sha3", "crc", "rdm"].into_iter()
        .chain(RUSTLE_AARCH64_FLAGS.iter().map(|&(rust, _)| rust))
        .map(Symbol::intern)
        .filter(|sym| features.contains(sym))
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
arm.write_text(text.replace(anchor, cases + anchor))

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
