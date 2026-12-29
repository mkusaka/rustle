"""Recognize pure SIMD view conversions before setting up a full Rust ABI call."""
from pathlib import Path
import sys

path = Path(sys.argv[1]) / "src/abi/mod.rs"
source = path.read_text()
anchor = "    let extra_args = &args[fn_sig.inputs().skip_binder().len()..];"
if source.count(anchor) != 1 or "rustle_simd_view" in source:
    raise SystemExit("Unexpected Rust call dispatcher, check compiler revision")
source = source.replace(anchor, """    if !tail && fn_sig.abi() == ExternAbi::Rust
        && ret_place.layout().ty.is_simd()
        && let (Some(callee), Some(dest), [arg]) = (instance, target, args)
        && rustle_simd_view(fx, callee, &arg.node, ret_place)
    {
        let cont = fx.get_block(dest);
        fx.bcx.ins().jump(cont, &[]);
        return;
    }

""" + anchor)
path.write_text(source + "\n" + Path(__file__).with_suffix(".rs").read_text())

# A vector, array or ordinary Rust aggregate copy can otherwise spill through
# many scalar temporaries or an external memcpy call. As with the view fold,
# all reads precede the first store. Use exact sizes and unaligned accesses.
path = path.parent.parent / "value_and_place.rs"
source = path.read_text()
anchor = "                        let from_addr = from_ptr.get_addr(fx);"
if source.count(anchor) != 1:
    raise SystemExit("Unexpected aggregate copy dispatcher")
source = source.replace(anchor, """                        let bytes = dst_layout.size.bytes();
                        if (16..=128).contains(&bytes) && bytes.is_multiple_of(8)
                            && fx.tcx.sess.target.arch == rustc_target::spec::Arch::X86_64
                            && fx.tcx.sess.target.os == rustc_target::spec::Os::Linux
                            && fx.pointer_type == types::I64
                            && matches!(fx.tcx.sess.opts.optimize,
                                rustc_session::config::OptLevel::More | rustc_session::config::OptLevel::Aggressive)
                            && !fx.tcx.sess.opts.cg.no_prepopulate_passes
                        {
                            let mut chunks = smallvec::SmallVec::<[(i64, Value); 8]>::new();
                            for offset in (0..bytes).step_by(16) {
                                let ty = if bytes - offset == 8 { types::I64 } else { types::I8X16 };
                                let offset = offset.cast_signed();
                                let value = from_ptr.offset_i64(fx, offset).load(fx, ty, flags);
                                chunks.push((offset, value));
                            }
                            for (offset, value) in chunks {
                                to_ptr.offset_i64(fx, offset).store(fx, value, flags);
                            }
                            return;
                        }

""" + anchor)
path.write_text(source)

# A dynamically aligned slot reserves size + align bytes. Rounding
# (base + align) down preserves even the already-aligned case.
path = path.parent / "common.rs"
source = path.read_text()
anchor = """            let misalign_offset = self.bcx.ins().band_imm_u(base_ptr, i64::from(align - 1));
            let align = self.bcx.ins().iconst(self.pointer_type, i64::from(align));
            let realign_offset = self.bcx.ins().isub(align, misalign_offset);
            Pointer::new(self.bcx.ins().iadd(base_ptr, realign_offset))"""
if source.count(anchor) != 1:
    raise SystemExit("Unexpected stack realignment")
path.write_text(source.replace(anchor, """            let upper = self.bcx.ins().iadd_imm_u(base_ptr, i64::from(align));
            Pointer::new(self.bcx.ins().band_imm_u(upper, -i64::from(align)))"""))

# MIR CopyNonOverlapping is a separate path from aggregate assignment.
# stdarch uses it for unaligned vector loads and stores. Check the exact
# byte count before emitting any memory access, including for ZSTs.
path = path.parent / "base.rs"
source = path.read_text()
anchor = """                let count = codegen_operand(fx, count).load_scalar(fx);

                let bytes = if elem_size != 1 {"""
if source.count(anchor) != 1:
    raise SystemExit("Unexpected nonoverlapping copy lowering")
path.write_text(source.replace(anchor, """                if fx.tcx.sess.target.arch == rustc_target::spec::Arch::X86_64
                    && fx.tcx.sess.target.os == rustc_target::spec::Os::Linux
                    && fx.pointer_type == types::I64
                    && matches!(fx.tcx.sess.opts.optimize,
                        rustc_session::config::OptLevel::More | rustc_session::config::OptLevel::Aggressive)
                    && !fx.tcx.sess.opts.cg.no_prepopulate_passes
                    && let Some(constant) = count.constant()
                    && let Some(n) = crate::constant::eval_mir_constant(fx, constant).0.try_to_scalar_int()
                    && let Ok(n) = u64::try_from(n.to_uint(n.size()))
                    && let Some(bytes @ 0..=64) = n.checked_mul(elem_size)
                {
                    // The MIR intrinsic guarantees disjoint regions, not
                    // SIMD alignment. Never round up a tail or touch zero bytes.
                    let mut remaining = bytes as i32;
                    let mut offset = 0i32;
                    for (width, ty) in [(16, types::I8X16), (8, types::I64), (4, types::I32),
                                        (2, types::I16), (1, types::I8)] {
                        while remaining >= width {
                            let value = fx.bcx.ins().load(ty, MemFlagsData::new(), src, offset);
                            fx.bcx.ins().store(MemFlagsData::new(), value, dst, offset);
                            offset += width;
                            remaining -= width;
                        }
                    }
                    return;
                }

""" + anchor))

# A call may assign the shuffle back to one of its own input locals.
# Preserve both inputs until every output lane has been selected.
path = Path(sys.argv[1]) / "src/intrinsics/simd.rs"
source = path.read_text()
narrow = 'u16::try_from(idx).expect("try_from u32")'
indices = '.collect::<Vec<u16>>()'
check = '                assert!(u64::from(idx) < total_len, "idx {} out of range 0..{}", idx, total_len);'
start = "            for (out_idx, in_idx) in indexes.into_iter().enumerate() {"
end = """                let out_lane = ret.place_lane(fx, u64::try_from(out_idx).unwrap());
                out_lane.write_cvalue(fx, in_lane);
            }"""
if (source.count(narrow) != 1 or source.count(indices) != 1
        or any(source.count(s) != 2 for s in (check, start, end))):
    raise SystemExit("Unexpected SIMD shuffle lowering, check compiler revision")
# Keep the full u32 until after the bounds check, including malformed masks.
source = source.replace(narrow, 'u32::try_from(idx).expect("four-byte shuffle index")')
source = source.replace(indices, '.collect::<Vec<u32>>()')
source = source.replace(check, """                if u64::from(idx) >= total_len {
                    fx.tcx.dcx().span_fatal(
                        span, format!("SIMD shuffle index {idx} out of range 0..{total_len}"),
                    );
                }""")
source = source.replace(start, "            let result = CPlace::new_stack_slot(fx, ret.layout());\n" + start)
source = source.replace(end, end.replace("ret.place_lane", "result.place_lane") + """
            let result = result.to_cvalue(fx);
            ret.write_cvalue(fx, result);""")
path.write_text(source)
