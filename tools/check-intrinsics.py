#!/usr/bin/env python3
"""Make missing LLVM intrinsic emulation a compile error in staged cg_clif."""
import argparse
import os
from pathlib import Path
import re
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
    end = '        "llvm.x86.sse.cmp.ps"'
    replace(text[text.index(start):text.index(end)], """
        "llvm.x86.sse.min.ps" | "llvm.x86.sse.max.ps"
        | "llvm.x86.sse2.min.pd" | "llvm.x86.sse2.max.pd"
        | "llvm.x86.sse.min.ss" | "llvm.x86.sse.max.ss"
        | "llvm.x86.sse2.min.sd" | "llvm.x86.sse2.max.sd"
        | "llvm.x86.avx.min.ps.256" | "llvm.x86.avx.max.ps.256"
        | "llvm.x86.avx.min.pd.256" | "llvm.x86.avx.max.pd.256" => {
            intrinsic_args!(fx, args => (a, b); intrinsic);
            let (lanes, ty) = a.layout().ty.simd_size_and_type(fx.tcx);
            let layout = fx.layout_of(ty);
            let scalar = intrinsic.ends_with(".ss") || intrinsic.ends_with(".sd");
            let cc = if intrinsic.contains(".min.") { FloatCC::LessThan } else { FloatCC::GreaterThan };
            for i in 0..lanes {
                let x = a.value_lane(fx, i).load_scalar(fx);
                let result = if !scalar || i == 0 {
                    let y = b.value_lane(fx, i).load_scalar(fx);
                    let take_x = fx.bcx.ins().fcmp(cc, x, y);
                    fx.bcx.ins().select(take_x, x, y)
                } else {
                    x
                };
                ret.place_lane(fx, i).write_cvalue(fx, CValue::by_val(result, layout));
            }
        }
""")

    # The packed AVX forms and scalar intrinsics can pass the predicate
    # through a MIR temporary (IMM5 as i8) even though stdarch uses const
    # generics. Keep direct comparisons for constant operands.
    start = '        "llvm.x86.sse.cmp.ps"'
    end = '        "llvm.x86.ssse3.pshuf.b.128"'
    replace(text[text.index(start):text.index(end)], """
        "llvm.x86.sse.cmp.ps" | "llvm.x86.sse2.cmp.pd"
        | "llvm.x86.sse.cmp.ss" | "llvm.x86.sse2.cmp.sd"
        | "llvm.x86.avx.cmp.ps.256" | "llvm.x86.avx.cmp.pd.256" => {
            intrinsic_args!(fx, args => (a, b, control); intrinsic);
            let (lanes, ty) = a.layout().ty.simd_size_and_type(fx.tcx);
            let layout = fx.layout_of(ty);
            let scalar = intrinsic.ends_with(".ss") || intrinsic.ends_with(".sd");
            // Bit 4 selects the signaling variant, with identical result
            // masks under Rust's default masked floating-point exceptions.
            let immediate = args[2].node.constant().and_then(|c| {
                crate::constant::eval_mir_constant(fx, c).0.try_to_bits(Size::from_bytes(1))
            }).map(|n| n & 15);
            let control = control.load_scalar(fx);
            let control = fx.bcx.ins().band_imm_u(control, 15);
            for i in 0..lanes {
                let x = a.value_lane(fx, i).load_scalar(fx);
                if scalar && i != 0 {
                    ret.place_lane(fx, i).write_cvalue(fx, CValue::by_val(x, layout));
                    continue;
                }
                let y = b.value_lane(fx, i).load_scalar(fx);
                let test = match immediate {
                    Some(11) => fx.bcx.ins().iconst(types::I8, 0),
                    Some(15) => fx.bcx.ins().iconst(types::I8, 1),
                    Some(n) => {
                        let cc = match n {
                            0 => FloatCC::Equal,
                            1 => FloatCC::LessThan,
                            2 => FloatCC::LessThanOrEqual,
                            3 => FloatCC::Unordered,
                            4 => FloatCC::NotEqual,
                            5 => FloatCC::UnorderedOrGreaterThanOrEqual,
                            6 => FloatCC::UnorderedOrGreaterThan,
                            7 => FloatCC::Ordered,
                            8 => FloatCC::UnorderedOrEqual,
                            9 => FloatCC::UnorderedOrLessThan,
                            10 => FloatCC::UnorderedOrLessThanOrEqual,
                            12 => FloatCC::OrderedNotEqual,
                            13 => FloatCC::GreaterThanOrEqual,
                            14 => FloatCC::GreaterThan,
                            _ => unreachable!(),
                        };
                        fx.bcx.ins().fcmp(cc, x, y)
                    }
                    None => {
                        // In each truth table bit n gives predicate n's
                        // result for the indicated ordering.
                        let less = fx.bcx.ins().iconst(types::I16, 0x9696);
                        let equal = fx.bcx.ins().iconst(types::I16, 0xa5a5);
                        let greater = fx.bcx.ins().iconst(types::I16, 0xf0f0);
                        let unordered = fx.bcx.ins().iconst(types::I16, 0x8778);
                        let lt = fx.bcx.ins().fcmp(FloatCC::LessThan, x, y);
                        let eq = fx.bcx.ins().fcmp(FloatCC::Equal, x, y);
                        let gt = fx.bcx.ins().fcmp(FloatCC::GreaterThan, x, y);
                        let row = fx.bcx.ins().select(gt, greater, unordered);
                        let row = fx.bcx.ins().select(eq, equal, row);
                        let row = fx.bcx.ins().select(lt, less, row);
                        let shifted = fx.bcx.ins().ushr(row, control);
                        let bit = fx.bcx.ins().band_imm_u(shifted, 1);
                        fx.bcx.ins().ireduce(types::I8, bit)
                    }
                };
                let result = bool_to_zero_or_max_uint(fx, ty, test);
                ret.place_lane(fx, i).write_cvalue(fx, CValue::by_val(result, layout));
            }
        }
""")

    anchor = '        "llvm.x86.avx.ptestz.256" => {'
    replace(anchor, """
        "llvm.x86.sse41.ptestnzc" | "llvm.x86.avx.ptestnzc.256"
        | "llvm.x86.avx.vtestz.ps.256" | "llvm.x86.avx.vtestz.pd.256"
        | "llvm.x86.avx.vtestc.ps.256" | "llvm.x86.avx.vtestc.pd.256"
        | "llvm.x86.avx.vtestnzc.ps" | "llvm.x86.avx.vtestnzc.pd"
        | "llvm.x86.avx.vtestnzc.ps.256" | "llvm.x86.avx.vtestnzc.pd.256" => {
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
            let result = if intrinsic.contains("testz.") {
                fx.bcx.ins().icmp_imm_u(IntCC::Equal, ones, 0)
            } else if intrinsic.contains("testc.") {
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


def patch(root):
    mulhi(root)
    simd(root)
    updates = {}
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
    for path, text in updates.items():
        path.write_text(text)


def verify(compiler, backend):
    with tempfile.TemporaryDirectory() as folder:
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
            output = Path(folder) / "probe.o"
            result = subprocess.run(
                [compiler.resolve(strict=True), f"-Zcodegen-backend={backend.resolve(strict=True)}",
                 "--emit=obj", "-o", output, "-"],
                env=dict(os.environ, RUSTC_BOOTSTRAP="1"), cwd=folder,
                capture_output=True, text=True, input=source)
            message = f"error: unsupported {arch}llvm intrinsic {name}"
            if (result.returncode != 1 or output.exists() or message not in result.stderr
                    or "internal compiler error" in result.stderr):
                raise SystemExit(f"Expected a compile error and no object for {name}")


        binary = Path(folder) / "simd"
        subprocess.run(
            [compiler.resolve(strict=True), f"-Zcodegen-backend={backend.resolve(strict=True)}",
             "--edition=2024", "-Clinker=gcc", "-Clinker-features=-lld", "-Clink-arg=-fuse-ld=bfd",
             Path(__file__).resolve().with_name("test-simd.rs"), "-o", binary],
            env=dict(os.environ, RUSTC_BOOTSTRAP="1"), cwd=folder, check=True)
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
