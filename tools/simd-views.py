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
