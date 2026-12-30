"""Patch the exact Cranelift emitter selected by the locked Cargo graph."""
import json
from pathlib import Path
import re
import shutil
import sys

metadata = json.load(sys.stdin)
workspace = Path(metadata["workspace_root"])
package, = (p for p in metadata["packages"] if p["name"] == "cranelift-codegen")
if package["version"] not in ("0.135.0", "0.137.0", "0.137.5") or package["source"] != "registry+https://github.com/rust-lang/crates.io-index":
    raise SystemExit("Unrecognized Cranelift source")
# Keep the registry cache immutable. A sibling avoids adding a workspace member.
root = workspace.parent / "rustle-codegen-emitter"
shutil.copytree(Path(package["manifest_path"]).parent, root)
lock = workspace / "Cargo.lock"
text, n = re.subn(
    r'(\[\[package\]\]\nname = "cranelift-codegen"\nversion = "[^"]+"\n)'
    r'source = "[^"]+"\nchecksum = "[0-9a-f]{64}"\n', r'\1', lock.read_text())
if n != 1:
    raise SystemExit("Unexpected Cranelift lock entry")
lock.write_text(text)
with (workspace / "Cargo.toml").open("a") as manifest:
    manifest.write('\n[patch.crates-io.cranelift-codegen]\npath = "../rustle-codegen-emitter"\n')


def replace(path, anchor, new):
    p = root / "src" / path
    text = p.read_text()
    if text.count(anchor) != 1:
        raise SystemExit(f"Unexpected {path} anchor {anchor!r}")
    p.write_text(text.replace(anchor, new))


# AArch64 scalar FCVT supports binary16 operands with the base FP ISA.
# FP16 arithmetic is a separate feature. Convert doubles directly to
# half to avoid rounding twice at binary16 midpoints.
replace("isa/aarch64/inst.isle", "    (Cvt32To64)", """    (Cvt16To32)
    (Cvt16To64)
    (CvtTo16)
    (Cvt32To64)""")
anchor = "(rule (lower (fpromote $F64 x))"
replace("isa/aarch64/lower.isle", anchor, """(rule (lower (fpromote $F32 x @ (value_type $F16)))
      (fpu_rr (FPUOp1.Cvt16To32) x (ScalarSize.Size16)))
(rule (lower (fpromote $F64 x @ (value_type $F16)))
      (fpu_rr (FPUOp1.Cvt16To64) x (ScalarSize.Size16)))
(rule (lower (fdemote $F16 x @ (value_type $F32)))
      (fpu_rr (FPUOp1.CvtTo16) x (ScalarSize.Size32)))
(rule (lower (fdemote $F16 x @ (value_type $F64)))
      (fpu_rr (FPUOp1.CvtTo16) x (ScalarSize.Size64)))
(rule (lower (fpromote $F64 x @ (value_type $F32)))""")
f = "isa/aarch64/inst/mod.rs"
anchor = 'FPUOp1::Cvt32To64 | FPUOp1::Cvt64To32 => "fcvt",'
replace(f, anchor, """FPUOp1::Cvt16To32 | FPUOp1::Cvt16To64 | FPUOp1::CvtTo16
                    | """ + anchor)
anchor = "FPUOp1::Cvt32To64 => ScalarSize::Size64,"
replace(f, anchor, """FPUOp1::CvtTo16 => ScalarSize::Size16,
                    FPUOp1::Cvt16To32 => ScalarSize::Size32,
                    FPUOp1::Cvt16To64 | """ + anchor)
# The common FpuRR encoder supplies the source ftype in bits 23:22.
anchor = "                    FPUOp1::Cvt32To64 => {"
replace("isa/aarch64/inst/emit.rs", anchor, """                    FPUOp1::Cvt16To32 => 0b000_11110_00_1_000100_10000,
                    FPUOp1::Cvt16To64 => 0b000_11110_00_1_000101_10000,
                    FPUOp1::CvtTo16 => 0b000_11110_00_1_000111_10000,
""" + anchor)


if package["version"] != "0.135.0":
    # AArch64 and x64 can clamp an out-of-range br_table index to a final
    # entry holding the default destination. Classify that successor before
    # edge splitting so both the block and any trampoline get BTI/ENDBR.
    f = "machinst/blockorder.rs"
    replace(f, "visit_block_succs(f, block, |_, succ, from_table| {",
            "visit_block_succs(f, block, |inst, succ, from_table| {")
    replace(f, "if from_table {",
            "if from_table || f.dfg.insts[inst].opcode() == Opcode::BrTable {")


# During unwinding the runtime jumps indirectly to a catch handler.
# Classify handlers before critical edge splitting, preserving the direct
# normal return. All three pinned exception tables put that return last.
replace("inst_predicates.rs", """                for dest in exdata.all_branches() {
                    visit(inst, dest.block(pool), false);
                }""", """                // The unwinder reaches handlers by an indirect jump. Keep
                // the final normal continuation as a direct successor.
                let (normal, catches) = exdata.all_branches().split_last().unwrap();
                for dest in catches {
                    visit(inst, dest.block(pool), true);
                }
                visit(inst, normal.block(pool), false);""")


# RV64 gen_sp_reg_adjust materializes a large frame size across several
# MachInsts. An intervening branch-island veneer uses x31 (t6) for AUIPC
# and JALR. Keep the adjustment in x30 (t5), also reserved by regalloc,
# until the final add to sp. This applies to prologues and epilogues.
anchor = """let tmp = writable_spilltmp_reg();
            insts.extend(Inst::load_constant_u64(tmp, amount as i64 as u64));"""
replace("isa/riscv64/abi.rs", anchor, anchor.replace("spilltmp_reg()", "spilltmp_reg2()"))


# Ohm's Cranelift 0.135 has i128 CLIF CAS but lacks the AArch64 instruction.
# Pin pairs like 0.137, boxing the inputs to preserve the 32-byte Inst size.
if package["version"] == "0.135.0":
    f = "isa/aarch64/inst.isle"
    anchor = "       ;; Similar to AtomicRMWLoop, a compare-and-swap operation implemented using a load-linked"
    replace(f, anchor, """       (RustlePairCas (lo WritableReg) (hi WritableReg)
                      (inputs BoxRustlePairRegs) (flags MemFlagsData))

""" + anchor)
    anchor = "(type BoxReturnCallInfo (primitive BoxReturnCallInfo))"
    replace(f, anchor, anchor + """
(type BoxRustlePairRegs (primitive BoxRustlePairRegs))
(decl rustle_pair_regs (Reg Reg Reg Reg Reg) BoxRustlePairRegs)
(extern constructor rustle_pair_regs rustle_pair_regs)

(decl rustle_pair_cas (Reg ValueRegs ValueRegs MemFlagsData) ValueRegs)
(rule (rustle_pair_cas addr old new flags)
      (let ((lo WritableReg (temp_writable_reg $I64))
            (hi WritableReg (temp_writable_reg $I64))
            (args BoxRustlePairRegs (rustle_pair_regs (value_regs_get old 0) (value_regs_get old 1)
                                                     (value_regs_get new 0) (value_regs_get new 1) addr))
            (_ Unit (emit (MInst.RustlePairCas lo hi args flags))))
           (value_regs lo hi)))
""")
    anchor = ";;;; Rules for `AtomicCAS` ;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;;"
    replace("isa/aarch64/lower.isle", anchor, anchor + """
(rule 2 (lower (atomic_cas $I128 (little_or_native_endian flags) addr old new))
      (rustle_pair_cas addr old new flags))
""")
    anchor = "impl Context for IsleContext<'_, '_, MInst, AArch64Backend> {"
    replace("isa/aarch64/lower/isle.rs", anchor, """type BoxRustlePairRegs = Box<[Reg; 5]>;

""" + anchor + """
    fn rustle_pair_regs(&mut self, a: Reg, b: Reg, c: Reg, d: Reg, addr: Reg) -> BoxRustlePairRegs {
        Box::new([a, b, c, d, addr])
    }
""")
    f = "isa/aarch64/inst/mod.rs"
    anchor = "\n        Inst::AtomicCASLoop {"
    replace(f, anchor, """
        Inst::RustlePairCas { lo, hi, inputs, .. } => {
            let [a, b, c, d, rn] = &mut **inputs;
            collector.reg_fixed_use(a, xreg(24));
            collector.reg_fixed_use(b, xreg(25));
            collector.reg_fixed_def(lo, xreg(24));
            collector.reg_fixed_def(hi, xreg(25));
            collector.reg_fixed_use(c, xreg(26));
            collector.reg_fixed_use(d, xreg(27));
            collector.reg_fixed_use(rn, xreg(28));
        }""" + anchor)
    anchor = "            &Inst::AtomicCASLoop {"
    replace(f, anchor, """            Inst::RustlePairCas { lo, hi, inputs, .. } => {
                format!("atomic_cas_128 {lo:?}, {hi:?}, {inputs:?}")
            }
""" + anchor)
    anchor = "            &Inst::AtomicCASLoop { ty, flags, .. } => {"
    replace("isa/aarch64/inst/emit.rs", anchor, """            Inst::RustlePairCas { lo, hi, inputs, flags } => {
                let [rs_lo, rs_hi, rt_lo, rt_hi, rn] = **inputs;
                debug_assert_eq!([lo.to_reg(), hi.to_reg()], [rs_lo, rs_hi]);
                debug_assert_eq!([rs_lo, rs_hi, rt_lo, rt_hi, rn],
                    [xreg(24), xreg(25), xreg(26), xreg(27), xreg(28)]);
                if let Some(code) = flags.trap_code() {
                    sink.add_trap(code);
                }
                sink.put4(0x4878ff9a); // caspal x24, x25, x26, x27, [x28]
            }
""" + anchor)
    caspal = "sink.put4(0x4878ff9a); // caspal x24, x25, x26, x27, [x28]"
else:
    replace("isa/aarch64/lower.isle", "(rule lse_atomic_cas_i128 2 (lower (and (use_lse)",
            "(rule lse_atomic_cas_i128 2 (lower (and")
    caspal = "sink.put4(enc_casp(rd_lo, rt_lo, rn));"

# Both emitters use the same constraints. The ARMv8 exclusive loop takes
# 44 bytes, within Inst::worst_case_size on all three pinned versions.
anchor = "            collector.reg_fixed_use(rn, xreg(28));"
replace("isa/aarch64/inst/mod.rs", anchor, anchor + """
            // x16/x17 are reserved scratch registers. Reserve the STXP status too.
            collector.reg_clobbers(regalloc2::PRegSet::empty().with(regs::xreg_preg(15)));""")
replace("isa/aarch64/inst/emit.rs", "                " + caspal, """
                if emit_info.isa_flags.has_lse() {
                    """ + caspal + """
                } else {
                    // Keep the expected pair in x24:x25 until the exclusive
                    // store succeeds. Even a mismatch must validate the load.
                    debug_assert_eq!(rs_lo, xreg(24));
                    debug_assert_eq!(rt_lo, xreg(26));
                    debug_assert_eq!(rn, xreg(28));
                    sink.put4(0xc87fc790); // retry: ldaxp x16, x17, [x28]
                    sink.put4(0xeb18021f); // cmp x16, x24
                    sink.put4(0xfa590220); // ccmp x17, x25, #0, eq
                    sink.put4(0x54000081); // b.ne mismatch
                    if let Some(code) = flags.trap_code() {
                        sink.add_trap(code);
                    }
                    sink.put4(0xc82fef9a); // stlxp w15, x26, x27, [x28]
                    sink.put4(0x35ffff6f); // cbnz w15, retry
                    sink.put4(0x14000005); // b done
                    if let Some(code) = flags.trap_code() {
                        sink.add_trap(code);
                    }
                    sink.put4(0xc82fc790); // mismatch: stlxp w15, x16, x17, [x28]
                    sink.put4(0x35ffff0f); // cbnz w15, retry
                    sink.put4(0xaa1003f8); // mov x24, x16
                    sink.put4(0xaa1103f9); // mov x25, x17
                }""")


# Part of the stencil so reusing a compiler context cannot leak the previous
# function's choice. Preserve the VersionMarker as the first field.
f = "ir/function.rs"
replace(f, "    pub version_marker: VersionMarker,", """    pub version_marker: VersionMarker,
    /// Reserve space for ELF local-dynamic TLS addressing before layout.
    pub rustle_local_dynamic: bool,
    /// Permit a SystemV return_call only between matching AAPCS64 or RV64 signatures.
    pub rustle_sibling_tail: bool,
    /// Contiguous Windows ARM64 variadic register homes.
    pub rustle_winarm64_va: bool,
    /// Optional machine-instruction threshold and ignore-loops switch.
    pub rustle_xray_filter: Option<(usize, bool)>,
    /// Emit aligned XRay v2 return and tail-transfer sleds.
    pub rustle_xray_exit: bool,
    /// Optional x86-64 external return thunk.
    pub rustle_return: Option<UserExternalNameRef>,
    /// Optional x86-64 indirect thunk and CS prefix.
    pub rustle_indirect: Option<(UserExternalNameRef, bool)>,""")
replace(f, "                signature: sig,", "                rustle_local_dynamic: false,\n                rustle_sibling_tail: false,\n                rustle_winarm64_va: false,\n                rustle_xray_filter: None,\n                rustle_xray_exit: false,\n                rustle_return: None,\n                rustle_indirect: None,\n                signature: sig,")
replace(f, "        self.signature.clear(CallConv::Fast);", """        self.rustle_local_dynamic = false;
        self.rustle_sibling_tail = false;
        self.rustle_winarm64_va = false;
        self.rustle_xray_filter = None;
        self.rustle_xray_exit = false;
        self.rustle_return = None;
        self.rustle_indirect = None;
        self.signature.clear(CallConv::Fast);""")
# Windows ARM64 passes a va_list as a pointer. Reserve the eight GPR
# homes immediately below the caller's SP, above the saved FP/LR pair.
# Keep the frame size visible to incoming stack references, tail returns
# and both unwind formats. This flag only applies to variadic definitions.
f = "machinst/abi.rs"
replace(f, "    ir_sig: ir::Signature,", """    ir_sig: ir::Signature,
    rustle_sibling_tail: bool,
    rustle_winarm64_va: bool,""")
replace(f, "            ir_sig: ensure_struct_return_ptr_is_returned(&f.signature),", """
            ir_sig: ensure_struct_return_ptr_is_returned(&f.signature),
            rustle_sibling_tail: f.rustle_sibling_tail,
            rustle_winarm64_va: f.rustle_winarm64_va,""")
anchor = "        if Self::frame_layout_exceeds_limit(&frame_layout, M::maximum_frame_size()) {"
replace(f, anchor, """        let mut frame_layout = frame_layout;
        if self.rustle_winarm64_va {
            assert_eq!(frame_layout.setup_area_size, 16);
            frame_layout.setup_area_size += 64;
        }
""" + anchor)
# AAPCS64 and RV64 sibling transfers keep the argument registers, the caller's stack footprint and
# the SystemV return path. Never enable arbitrary SystemV tail calls.
replace("verifier/mod.rs", "        if !cc.supports_tail_calls() {", """
        let sibling = self.func.rustle_sibling_tail
            && matches!(cc, CallConv::SystemV | CallConv::RustlePreserveNone)
            && signature == &self.func.signature
            && self.isa.is_none_or(|isa| matches!(isa.triple().architecture,
                target_lexicon::Architecture::Aarch64(_) | target_lexicon::Architecture::Riscv64(_)));
        if !cc.supports_tail_calls() && !sibling {""")
replace("machinst/abi.rs", """            debug_assert_eq!(
                self.call_conv,
                isa::CallConv::Tail,
                "Can only do `return_call`s from within a `tail` calling convention function"
            );""", """            debug_assert!(self.call_conv == isa::CallConv::Tail
                || (self.rustle_sibling_tail
                    && matches!(self.call_conv, isa::CallConv::SystemV | isa::CallConv::RustlePreserveNone)
                    && call_conv == self.call_conv
                    && stack_arg_space == sigs[self.sig].sized_stack_arg_space));""")
# x1 is an ordinary argument in AAPCS64. x9 is caller-saved, outside the
# argument set (including x8 for sret) and untouched by the epilogue.
replace("isa/aarch64/inst/mod.rs", "            collector.reg_fixed_use(&mut info.dest, xreg(1));",
        """            // PreserveNone assigns x9 to argument 23 and never assigns x8.
            let target = if info.uses.iter().any(|arg| arg.preg == xreg(9)) {
                xreg(8)
            } else if info.uses.iter().any(|arg| arg.preg == xreg(1)) {
                xreg(9)
            } else {
                xreg(1)
            };
            collector.reg_fixed_use(&mut info.dest, target);""")

# AAPCS64 stack-size records include the linkage frame and any extra
# incoming argument space reserved by a tail call. Keep that layout
# alongside the SP-to-FP distance while the ABI still has all three sizes.
replace("machinst/buffer.rs", "    pub frame_to_fp_offset: u32,", """    pub frame_to_fp_offset: u32,
    /// Bytes above the final frame pointer reserved by the prologue.
    pub rustle_frame_header: u64,""")
replace("machinst/abi.rs", "            frame_to_fp_offset,\n            stackslots,", """            frame_to_fp_offset,
            rustle_frame_header: u64::from(self.frame_layout().setup_area_size)
                + u64::from(self.frame_layout().tail_args_size
                    .saturating_sub(self.frame_layout().incoming_args_size)),
            stackslots,""")

f = "isa/aarch64/abi.rs"
for sign in ("-", ""):
    replace(f, f"SImm7Scaled::maybe_from_i64({sign}16, types::I64).unwrap(),",
            f"SImm7Scaled::maybe_from_i64({sign}i64::from(frame_layout.setup_area_size), types::I64).unwrap(),")
f = "isa/unwind/winarm64.rs"
replace(f, """            &UnwindInst::PushFrameRegs { .. } => {
                unwind_codes.push(UnwindCode::SaveFpLrPair { stack_offset: 16 });""",
        """            &UnwindInst::PushFrameRegs { offset_upward_to_caller_sp } => {
                unwind_codes.push(UnwindCode::SaveFpLrPair {
                    stack_offset: offset_upward_to_caller_sp.try_into().unwrap(),
                });""")

# Preserve exact offsets in the compiler's own finalized metadata. No
# instruction scanning, placeholder relocations or post-layout insertion.
f = "machinst/buffer.rs"
field = """
    /// Whether the function met its XRay selection criteria.
    pub rustle_xray_selected: bool,
    /// Byte offset and XRay v2 kind for each emitted exit sled.
    pub rustle_xray: Vec<(u32, u8)>,
    /// ARM64 COFF prologue, body length and return spans.
    pub rustle_winarm64_ranges: Vec<(u32, u32)>,"""
if package["version"] == "0.135.0":
    # Before MachBufferInner the finalized form and apply_params each
    # move metadata into a new buffer.
    for anchor in ("    relocs: SmallVec<[MachReloc; 16]>,",
                   "    pub(crate) relocs: SmallVec<[FinalizedMachReloc; 16]>,"):
        replace(f, anchor, anchor + field)
    for anchor in ("            relocs: self.relocs,", "            relocs: finalized_relocs,"):
        replace(f, anchor, anchor + "\n            rustle_xray_selected: self.rustle_xray_selected,\n            rustle_xray: self.rustle_xray,\n            rustle_winarm64_ranges: self.rustle_winarm64_ranges,")
else:
    anchor = "    pub(crate) relocs: SmallVec<[MachReloc; 16]>,"
    replace(f, anchor, anchor + field)
anchor = "            relocs: SmallVec::new(),"
replace(f, anchor, anchor + "\n            rustle_xray_selected: true,\n            rustle_xray: Vec::new(),\n            rustle_winarm64_ranges: Vec::new(),")

# The backend decides after instruction selection but before emission.
f = "machinst/vcode.rs"
anchor = "    /// immutable across function compilations within the same module.\n    emit_info: I::Info,"
replace(f, anchor, anchor.replace("    emit_info:", "    pub(crate) emit_info:"))
anchor = "    pub fn num_insts(&self) -> usize {\n        self.insts.len()\n    }"
replace(f, anchor, anchor + """

    pub(crate) fn rustle_xray_insts(&self) -> &[I] {
        &self.insts
    }""")

# Capture exact ranges before CLIF appends literal pools. Offsets come
# from emission, so embedded constants cannot be mistaken for returns.
anchor = """                for inst in &self.abi.gen_prologue() {
                    do_emit(&inst, &mut disasm, &mut buffer, &mut state);
                }"""
replace(f, anchor, anchor + """
                if self.abi.call_conv() == crate::isa::CallConv::WindowsFastcall {
                    let end = buffer.cur_offset();
                    buffer.rustle_winarm64_ranges.push((end, 0));
                }""")
anchor = """                            for inst in self.abi.gen_epilogue() {
                                do_emit(&inst, &mut disasm, &mut buffer, &mut state);
                            }"""
replace(f, anchor, "                            let start = buffer.cur_offset();\n" + anchor + """
                            if !buffer.rustle_winarm64_ranges.is_empty() {
                                let end = buffer.cur_offset();
                                buffer.rustle_winarm64_ranges.push((start, end));
                            }""")
anchor = "        let func_body_len = buffer.cur_offset();"
replace(f, anchor, anchor + """
        if let Some(first) = buffer.rustle_winarm64_ranges.first_mut() {
            first.1 = func_body_len;
        }""")
f = "isa/aarch64/abi.rs"
anchor = "            // Sort registers for deterministic code output. We can do an unstable"
replace(f, anchor, """            // save_regp_x/save_fregp_x encode consecutive register pairs.
            if call_conv == isa::CallConv::WindowsFastcall && flags.unwind_info() {
                add_macho_compact_unwind_paired_regs(&mut regs);
            }
""" + anchor)
f = "isa/unwind/winarm64.rs"
anchor = "    pub fn code_words(&self) -> u8 {"
replace(f, anchor, anchor + """
        self.rustle_code_bytes().div_ceil(4).try_into().unwrap()
    }

    fn rustle_code_bytes(&self) -> u16 {""")
replace(f, "        bytes.div_ceil(4).try_into().unwrap()", "        bytes")
# The offset of each unwind event is the end of its machine instruction.
# Keep offsets through pairing so stack probes and constant loads can be
# represented by nop opcodes in partially executed prologues.
anchor = "    pub(crate) unwind_codes: Vec<UnwindCode>,"
replace(f, anchor, anchor + "\n    rustle_offsets: Vec<CodeOffset>,")
replace(f, "    for &(_, ref inst) in insts {", """    let mut rustle_offsets = Vec::new();
    for &(offset, ref inst) in insts {
        let before = unwind_codes.len();""")
anchor = """    }

    Ok(UnwindInfo { unwind_codes })"""
replace(f, anchor, """        // PushFrameRegs covers both the store and the following mov fp, sp.
        for i in 0..unwind_codes.len() - before {
            rustle_offsets.push(offset + 4 * i as u32);
        }
    }

    Ok(UnwindInfo { unwind_codes, rustle_offsets })""")
with (root / "src" / f).open("a") as output:
    output.write("\n" + Path(__file__).with_name("winarm64-xdata.rs").read_text())

f = "isa/x64/inst/mod.rs"
replace(f, "pub struct EmitInfo {", """pub struct EmitInfo {
    pub(super) rustle_local_dynamic: bool,
    pub(super) rustle_xray_exit: bool,
    pub(super) rustle_return: Option<crate::ir::UserExternalNameRef>,
    pub(super) rustle_indirect: Option<(crate::ir::UserExternalNameRef, bool)>,""")
replace(f, "Self { flags, isa_flags }", "Self { flags, isa_flags, rustle_local_dynamic: false, rustle_xray_exit: false, rustle_return: None, rustle_indirect: None }")
# A callee-pop return can require two moves and an adjustment before a sled.
replace(f, "fn worst_case_size() -> CodeOffset {\n        15", "fn worst_case_size() -> CodeOffset {\n        40")
f = "isa/x64/mod.rs"
anchor = "        let emit_info = EmitInfo::new(self.flags.clone(), self.x64_flags.clone());"
replace(f, anchor, anchor.replace("let emit_info", "let mut emit_info") + """
        emit_info.rustle_local_dynamic = func.rustle_local_dynamic;
        emit_info.rustle_xray_exit = func.rustle_xray_exit;
        emit_info.rustle_return = func.rustle_return;
        emit_info.rustle_indirect = func.rustle_indirect;""")
# AArch64 XRay v2 uses a branch over seven NOPs for all three kinds.
# Emit exit sleds before the actual branch so branch ranges, stack maps,
# debug locations and unwind data include the 32 bytes. RET plus its sled
# is 36 bytes, within Inst::worst_case_size (44).
f = "isa/aarch64/inst/emit.rs"
replace(f, "pub struct EmitInfo {", "pub struct EmitInfo {\n    pub(crate) rustle_xray_exit: bool,")
replace(f, "Self { flags, isa_flags }", "Self { flags, isa_flags, rustle_xray_exit: false }")
anchor = "impl EmitInfo {"
replace(f, anchor, anchor + """
    fn rustle_exit(&self, sink: &mut MachBuffer<Inst>, kind: u8) {
        if self.rustle_xray_exit {
            let offset = sink.cur_offset();
            sink.rustle_xray.push((offset, kind));
            sink.put4(0x14000008);
            for _ in 0..7 {
                sink.put4(0xd503201f);
            }
        }
    }
""")
anchor = "            &Inst::Ret {} => {"
replace(f, anchor, anchor + "\n                emit_info.rustle_exit(sink, 1);")
# The hint form recursively emits Ret. The combined RETAA/RETAB form does not.
anchor = "                    sink.put4(0xd65f0bff | (op2 << 9));"
replace(f, anchor, "                    emit_info.rustle_exit(sink, 1);\n" + anchor)
for call in ("ReturnCall", "ReturnCallInd"):
    anchor = ("            &Inst::" + call + " { ref info } => {\n"
              "                emit_return_call_common_sequence(sink, emit_info, state, info);")
    replace(f, anchor, anchor + "\n                emit_info.rustle_exit(sink, 2);")
# The s390x ELF ABI assigns even vector registers first, then odd.
# Preserve the existing return path, other conventions and stack fallback.
anchor = "                    ArgsOrRets::Args => get_vecreg_for_arg(next_vr),"
replace("isa/s390x/abi.rs", anchor, """                    ArgsOrRets::Args if call_conv == isa::CallConv::SystemV && next_vr < 8 => {
                        get_vecreg_for_arg([0, 2, 4, 6, 1, 3, 5, 7][next_vr])
                    }
""" + anchor)

# BE8 instructions have the same byte order as A64 little-endian code.
# Retain the BE triple for object data, ELF relocations and DWARF. The
# frontend restricts this to native-endian scalar accesses and AAPCS64.
replace("isa/aarch64/mod.rs",
        "assert!(triple.architecture == Architecture::Aarch64(Aarch64Architecture::Aarch64));",
        """assert!(matches!(triple.architecture, Architecture::Aarch64(
        Aarch64Architecture::Aarch64 | Aarch64Architecture::Aarch64be)));""")

f = "isa/aarch64/mod.rs"
anchor = "        let emit_info = EmitInfo::new(self.flags.clone(), self.isa_flags.clone());"
replace(f, anchor, anchor.replace("let emit_info", "let mut emit_info") +
        "\n        emit_info.rustle_xray_exit = func.rustle_xray_exit;")

selection = """
        // Count target instructions, never bytes or MIR statements. The
        // dominator tree belongs to the optimized graph lowered above.
        let selected = func.rustle_xray_filter.is_none_or(|(threshold, ignore_loops)| {
            if threshold == usize::MAX {
                return false; // XRay's disabled threshold sentinel.
            }
            // Args, DummyUse and Unwind describe allocation or metadata.
            // Rets represents the real epilogue return. Each RetCall
            // likewise counts once, before inserting any instrumentation.
            if threshold == 0 || (vcode.num_insts() >= threshold
                && vcode.rustle_xray_insts().iter().filter(|op| !matches!(
                    op, inst::Inst::Args { .. } | inst::Inst::DummyUse { .. }
                        | inst::Inst::Unwind { .. }
                )).nth(threshold - 1).is_some())
            {
                return true;
            }
            if ignore_loops {
                return false;
            }
            let cfg = crate::flowgraph::ControlFlowGraph::with_function(func);
            let mut loops = crate::loop_analysis::LoopAnalysis::new();
            loops.compute(func, &cfg, domtree);
            loops.loops().next().is_some()
        });
        vcode.emit_info.rustle_xray_exit &= selected;"""
for f in ("isa/x64/mod.rs", "isa/aarch64/mod.rs"):
    anchor = "        let vcode = self.compile_vcode(func, domtree, regalloc_ctx, ctrl_plane)?;"
    replace(f, anchor, anchor.replace("let vcode", "let mut vcode") + selection)
    replace(f, "        let buffer = emit_result.buffer;", """        let mut buffer = emit_result.buffer;
        buffer.rustle_xray_selected = selected;""")

# Use an actual direct jump with a relocation while the machine-code buffer
# is open. Branch layout, unwind records and debug offsets see its real size.
f = "isa/x64/inst/emit.rs"
# Local-dynamic needs 19 bytes, three more than the TLSGD linker template.
# Reserve these here so branch relaxation, unwind and debug offsets include
# them. Leave every other model's template and instruction size unchanged.
anchor = """                &ExternalName::LibCall(LibCall::ElfTlsGetAddr),
                -4,
            );
            sink.put4(0); // offset"""
replace(f, anchor, anchor + """
            if info.rustle_local_dynamic {
                sink.put1(0x90);
                sink.put1(0x90);
                sink.put1(0x90);
            }""")
anchor = "        Inst::External { inst } => {\n            let frame = state.frame_layout();"
replace(f, anchor, """        Inst::External { inst: inst @ (AsmInst::retq_zo(_) | AsmInst::retq_i(_)) }
            if info.rustle_return.is_some() || info.rustle_xray_exit => {
            if let AsmInst::retq_i(ret) = inst {
                // The Tail ABI reserves R11 as scratch. Relocate the saved
                // return address over the outgoing stack arguments, just as
                // emit_return_call_common_sequence does for a smaller callee.
                let bytes = i32::from(ret.imm16.value());
                let tmp = Writable::from_reg(regs::r11());
                asm::inst::movq_rm::new(tmp, Amode::imm_reg(0, regs::rsp())).emit(sink, info, state);
                asm::inst::movq_mr::new(Amode::imm_reg(bytes, regs::rsp()), Gpr::unwrap_new(regs::r11()))
                    .emit(sink, info, state);
                Inst::addq_mi(Writable::from_reg(regs::rsp()), bytes).emit(sink, info, state);
            }
            if info.rustle_xray_exit {
                if sink.cur_offset() % 2 != 0 { sink.put1(0x90); }
                let offset = sink.cur_offset();
                sink.rustle_xray.push((offset, 1));
                if info.rustle_return.is_some() {
                    // Keep the external jump reachable with tracing both
                    // disabled and active. Report a return, not a tail call.
                    sink.put1(0xeb);
                    sink.put1(9);
                    for _ in 0..9 { sink.put1(0x90); }
                } else {
                    sink.put1(0xc3);
                    for _ in 0..10 { sink.put1(0x90); }
                }
            }
            if let Some(thunk) = info.rustle_return {
                let name = crate::ir::ExternalName::user(thunk);
                asm::inst::jmp_d32::new(0).emit(sink, info, state);
                sink.add_reloc_at_offset(sink.cur_offset() - 4, Reloc::X86CallPLTRel4, &name, -4);
            }
        }
""" + anchor)

# Tail transfers keep the callee target and outgoing arguments live.
# Place a jump-over sled immediately before the final transfer.
for kind in ("Known", "Unknown"):
    anchor = f"        Inst::ReturnCall{kind} {{ info: call_info }} => {{"
    if kind == "Unknown":
        anchor += "\n            let callee = call_info.dest;\n"
    anchor += "\n            emit_return_call_common_sequence(sink, info, state, &call_info);"
    replace(f, anchor, anchor + """
            if info.rustle_xray_exit {
                if sink.cur_offset() % 2 != 0 { sink.put1(0x90); }
                let offset = sink.cur_offset();
                sink.rustle_xray.push((offset, 2));
                sink.put1(0xeb);
                sink.put1(9);
                for _ in 0..9 { sink.put1(0x90); }
            }""")

# Both the ordinary and tail-call ABIs reserve R11 as caller scratch.
# Leave the return PC at the actual end of CALL for try-call and stack maps.
for target, opcode, direct in (("dest", "callq_m", "callq_d"), ("callee", "jmpq_m", "jmp_d32")):
    anchor = f"            asm::inst::{opcode}::new({target}).emit(sink, info, state);"
    replace(f, anchor, f"""            if let Some((thunk, prefix)) = info.rustle_indirect {{
                let tmp = Writable::from_reg(regs::r11());
                asm::inst::movq_rm::new(tmp, {target}).emit(sink, info, state);
                if prefix {{ sink.put1(0x2e); }}
                asm::inst::{direct}::new(0).emit(sink, info, state);
                let name = crate::ir::ExternalName::user(thunk);
                sink.add_reloc_at_offset(sink.cur_offset() - 4, Reloc::X86CallPLTRel4, &name, -4);
            }} else {{
    {anchor}
            }}""")

# On this x86-64 ELF host, win64-unwind changes argument and result
# placement, but the unwinder still delivers its two System V values.
# Keep verifier payload types and physical registers in sync.
f = "isa/call_conv.rs"
anchor = "            | CallConv::Winch\n            | CallConv::PreserveAll"
replace(f, anchor, "            | CallConv::WindowsFastcall\n" + anchor)
anchor = "CallConv::Tail | CallConv::SystemV | CallConv::PreserveAll | CallConv::AppleAarch64 => {"
replace(f, anchor, "CallConv::WindowsFastcall | " + anchor)
f = "isa/x64/abi.rs"
anchor = "isa::CallConv::SystemV | isa::CallConv::Tail | isa::CallConv::PreserveAll => {"
replace(f, anchor, "isa::CallConv::WindowsFastcall | " + anchor)
# A landing pad cannot rely on the ELF unwinder preserving RSI, RDI
# or XMM6..15. SYSV_CLOBBERS also covers every normal Win64 clobber.
anchor = "            (isa::CallConv::WindowsFastcall, false) => WINDOWS_CLOBBERS,"
replace(f, anchor, anchor + "\n            (isa::CallConv::WindowsFastcall, true) => SYSV_CLOBBERS,")

# PreserveNone has its own argument register order. Keep Fast and ordinary
# AAPCS64 unchanged, including for targets using rustc's fallback convention.
f = "isa/call_conv.rs"
for anchor, extra in (
    ("    PreserveAll,\n", "    /// AArch64 Linux Rust preserve-none.\n    RustlePreserveNone,\n"),
    ("            | CallConv::PreserveAll\n", "            | CallConv::RustlePreserveNone\n"),
    ('            Self::PreserveAll => "preserve_all",\n',
     '            Self::RustlePreserveNone => "rustle_preserve_none",\n'),
    ('            "preserve_all" => Ok(Self::PreserveAll),\n',
     '            "rustle_preserve_none" => Ok(Self::RustlePreserveNone),\n'),
):
    replace(f, anchor, anchor + extra)
anchor = "CallConv::PreserveAll | CallConv::AppleAarch64 => {"
replace(f, anchor, "CallConv::RustlePreserveNone | " + anchor)
# Other backends' exhaustive matches must reject this AArch64-only variant.
path = root / "src/isa/x64/abi.rs"
anchor = "CallConv::AppleAarch64 => unreachable!()"
if path.read_text().count(anchor) != 3:
    raise SystemExit("unexpected x64 calling convention matches")
path.write_text(path.read_text().replace(anchor, "CallConv::RustlePreserveNone | " + anchor))
anchor = "            | isa::CallConv::AppleAarch64\n"
replace("isa/pulley_shared/abi.rs", anchor, anchor + "            | isa::CallConv::RustlePreserveNone\n")
anchor = "                || call_conv == isa::CallConv::AppleAarch64\n"
replace("machinst/abi.rs", anchor, anchor + "                || call_conv == isa::CallConv::RustlePreserveNone\n")

f = "isa/aarch64/abi.rs"
anchor = "            let (rcs, reg_types) = Inst::rc_for_type(&param.value_type)?;"
if package["version"] == "0.135.0":
    anchor = anchor.replace("&param.value_type", "param.value_type")
replace(f, anchor, anchor + """
            // The hidden result pointer consumes the first integer position.
            // Returns and vector arguments keep the normal AAPCS64 layout.
            if call_conv == isa::CallConv::RustlePreserveNone
                && args_or_rets == ArgsOrRets::Args && rcs[0] == RegClass::Int
            {
                const GPRS: [u8; 24] = [
                    20, 21, 22, 23, 24, 25, 26, 27, 28, 0, 1, 2,
                    3, 4, 5, 6, 7, 10, 11, 12, 13, 14, 9, 15,
                ];
                // An i128 may start in any position, even the last register.
                // Only a wholly stack-passed pair needs 16-byte alignment.
                if usize::from(next_xreg) == GPRS.len() {
                    next_stack = align_to(next_stack, param.value_type.bytes().max(8));
                }
                let mut slots = smallvec![];
                for &ty in reg_types.iter() {
                    if let Some(&num) = GPRS.get(usize::from(next_xreg)) {
                        slots.push(ABIArgSlot::Reg {
                            reg: xreg(num).to_real_reg().unwrap(), ty, extension: param.extension,
                        });
                        next_xreg += 1;
                    } else {
                        slots.push(ABIArgSlot::Stack {
                            offset: i64::from(next_stack), ty, extension: param.extension,
                        });
                        next_stack += 8;
                    }
                }
                args.push(ABIArg::Slots { slots, purpose: param.purpose });
                continue;
            }
""")
anchor = "            (isa::CallConv::Tail, true) => ALL_CLOBBERS,"
replace(f, anchor, anchor + "\n            (isa::CallConv::RustlePreserveNone, _) => ALL_CLOBBERS,")
anchor = "            | isa::CallConv::AppleAarch64 => PAYLOAD_REGS,"
replace(f, anchor, "            | isa::CallConv::RustlePreserveNone\n" + anchor)
anchor = "    // FIXME: We need to inspect whether a function is returning Z or P regs too."
replace(f, anchor, """    if call_conv == isa::CallConv::RustlePreserveNone {
        return r.class() == RegClass::Int && r.hw_enc() == 19;
    }

""" + anchor)

f = "isa/x64/abi.rs"
# Win64 epilogues must end with a contiguous ADD/POP/RET. An intervening
# MOV could cause a fallback unwind from already released save slots.
# gen_clobber_restore has already deallocated the entire fixed frame.
# Rustle enables implicit multi-return sret on x64 only for Windows.
anchor = """        // `mov %rbp, %rsp`
        insts.push(Inst::External {
            inst: asm::inst::movq_mr::new(Writable::from_reg(rsp), rbp).into(),
        });"""
replace(f, anchor, """        let frame = _frame_layout.fixed_frame_storage_size
            + _frame_layout.clobber_size + _frame_layout.outgoing_args_size;
        if !(_flags.enable_multi_ret_implicit_sret()
            && matches!(_call_conv, isa::CallConv::WindowsFastcall | isa::CallConv::SystemV)
            && frame > 0)
        {
            insts.push(Inst::External {
                inst: asm::inst::movq_mr::new(Writable::from_reg(rsp), rbp).into(),
            });
        }""")

# Outline probes on Windows x64 start after the setup area has been
# pushed. Checking it again would touch memory below the actual frame.
anchor = """                    ProbestackStrategy::Outline => {
                        if total_stacksize >= guard_size {
                            M::gen_probestack(&mut insts, total_stacksize);
                        }
                    }"""
replace("machinst/abi.rs", anchor, """                    ProbestackStrategy::Outline => {
                        let probe = if self.flags.enable_multi_ret_implicit_sret()
                            && frame_layout.function_calls != FunctionCalls::None
                        {
                            total_stacksize - frame_layout.setup_area_size
                        } else {
                            total_stacksize
                        };
                        if probe >= guard_size {
                            M::gen_probestack(&mut insts, probe);
                        }
                    }""")

# Native Windows vectorcall shares WindowsFastcall's integer positions,
# shadow space and nonvolatile registers. Only its first six positional
# scalar FP and vector arguments use a distinct direct XMM assignment.
f = "ir/extfunc.rs"
anchor = "    pub extension: ArgumentExtension,"
replace(f, anchor, anchor + """
    /// Positional XMM argument or scalarized binary128 x64 vectorcall result.
    pub rustle_vectorcall: bool,""")
for purpose in ("purpose: ArgumentPurpose::Normal,", "purpose,"):
    anchor = "            extension: ArgumentExtension::None,\n            " + purpose
    replace(f, anchor, anchor + "\n            rustle_vectorcall: false,")
f = "isa/x64/abi.rs"
# LLVM returns three integer lanes in RAX, RDX and RCX for small odd SIMD.
anchor = "            1 => Some(regs::rdx()), // The Rust ABI for i128s needs this."
replace(f, anchor, anchor + "\n            2 if flags.enable_llvm_abi_extensions() => Some(regs::rcx()),")
anchor = "            // Windows fastcall dictates that `__m128i` and `f128` parameters to"
replace(f, anchor, """            if param.rustle_vectorcall {
                match args_or_rets {
                    ArgsOrRets::Args => assert!(is_fastcall && next_param_idx < 6),
                    ArgsOrRets::Rets => assert!(
                        matches!(call_conv, CallConv::SystemV | CallConv::WindowsFastcall)
                            && param.value_type == types::F128 && next_param_idx < 4
                    ),
                }
                // Use the ordinary XMM register sequence, indexed by position.
                let reg = get_fltreg_for_arg(CallConv::SystemV, next_param_idx, next_param_idx)
                    .unwrap().to_real_reg().unwrap();
                args.push(ABIArg::reg(reg, param.value_type, param.extension, param.purpose));
                if next_param_idx >= 4 {
                    next_stack += 8;
                }
                next_param_idx += 1;
                next_vreg += 1;
                continue;
            }

""" + anchor)

# Fuchsia reserves x18 on AArch64 and gp on RV64. Keep the shadow stack
# policy on the frame so ordinary and tail epilogues agree, including
# compiler-generated helpers. Neither register is allocatable by CLIF.
f = "machinst/abi.rs"
replace(f, "    rustle_winarm64_va: bool,", """    rustle_winarm64_va: bool,
    rustle_shadow: bool,""")
replace(f, "            rustle_winarm64_va: f.rustle_winarm64_va,", """            rustle_winarm64_va: f.rustle_winarm64_va,
            rustle_shadow: isa.triple().operating_system == target_lexicon::OperatingSystem::Fuchsia,""")
replace(f, "pub struct FrameLayout {", """pub struct FrameLayout {
    /// Save and restore the link register using the Fuchsia shadow stack.
    pub rustle_shadow: bool,""")
replace(f, "        let mut frame_layout = frame_layout;", """        let mut frame_layout = frame_layout;
        frame_layout.rustle_shadow = self.rustle_shadow;""")
for arch in ("aarch64", "riscv64", "s390x", "x64", "pulley_shared"):
    path = root / "src/isa" / arch / "abi.rs"
    src = path.read_text()
    anchor = "\n        FrameLayout {\n"
    if not src.count(anchor):
        raise SystemExit("Unexpected frame constructor for " + arch)
    path.write_text(src.replace(anchor, anchor + "            rustle_shadow: false,\n"))

f = "isa/aarch64/abi.rs"
anchor = "            // stp fp (x29), lr (x30), [sp, #-16]!"
replace(f, anchor, """            if frame_layout.rustle_shadow {
                // str x30, [x18], #8
                insts.push(Inst::Word4 { data: 0xf800865e });
            }
""" + anchor)
anchor = ("        if call_conv == isa::CallConv::Tail && frame_layout.tail_args_size > 0 {"
          if package["version"] == "0.135.0" else "        let callee_pop_size = match call_conv {")
replace(f, anchor, """        if setup_frame && frame_layout.rustle_shadow {
            // ldr x30, [x18, #-8]!
            insts.push(Inst::Word4 { data: 0xf85f8e5e });
        }

""" + anchor)
f = "isa/aarch64/inst/emit.rs"
anchor = "    // Adjust SP to account for the possible over-allocation in the prologue."
replace(f, anchor, """    if setup_area_size > 0 && state.frame_layout().rustle_shadow {
        sink.put4(0xf85f8e5e);
    }

""" + anchor)

f = "isa/riscv64/abi.rs"
anchor = "            // add  sp,sp,-16    ;; alloc stack space for fp."
replace(f, anchor, """            if frame_layout.rustle_shadow {
                // addi gp,gp,8; sd ra,-8(gp)
                for word in [0x00818193_u32, 0xfe11bc23] {
                    insts.push(Inst::RawData { data: word.to_le_bytes().to_vec().into() });
                }
            }
""" + anchor)
anchor = "            insts.extend(Self::gen_sp_reg_adjust(16));"
replace(f, anchor, anchor + """
            if frame_layout.rustle_shadow {
                // ld ra,-8(gp); addi gp,gp,-8
                for word in [0xff81b083_u32, 0xff818193] {
                    insts.push(Inst::RawData { data: word.to_le_bytes().to_vec().into() });
                }
            }""")
f = "isa/riscv64/inst/emit.rs"
anchor = "            AMode::SPOffset(sp_to_fp_offset),\n            I64,\n            MemFlagsData::trusted(),\n        )\n        .emit(sink, emit_info, state);"
replace(f, anchor, anchor + """
        if state.frame_layout().rustle_shadow {
            sink.put4(0xff81b083);
            sink.put4(0xff818193);
        }""")

# RV64 TLSDESC needs one extra instruction after the four-word GD sequence.
# Reserve it before branch layout and only for targets using descriptors.
f = "isa/riscv64/inst/emit.rs"
replace(f, "pub struct EmitInfo {", "pub struct EmitInfo {\n    pub(crate) rustle_tlsdesc: bool,")
replace(f, "            shared_flag,\n            isa_flags,",
        "            shared_flag,\n            isa_flags,\n            rustle_tlsdesc: false,")
anchor = """                        ExternalName::LibCall(LibCall::ElfTlsGetAddr),
                        CallConv::SystemV,
                    )),
                }
                .emit_uncompressed(sink, emit_info, state, start_off);"""
replace(f, anchor, anchor + """
                if emit_info.rustle_tlsdesc {
                    sink.put4(0x00000013); // nop
                }""")
f = "isa/riscv64/mod.rs"
anchor = "        let emit_info = EmitInfo::new(self.flags.clone(), self.isa_flags.clone());"
replace(f, anchor, anchor.replace("let emit_info", "let mut emit_info") + """
        emit_info.rustle_tlsdesc = func.rustle_local_dynamic;""")

# Apply TLS relaxation before cranelift-object interns relocation targets.
# This avoids emitting an unused undefined __tls_get_addr symbol in every
# object. Work in a private copy just like the code emitter above.
obj, = (p for p in metadata["packages"] if p["name"] == "cranelift-object")
if obj["source"] != package["source"] or obj["version"] != package["version"]:
    raise SystemExit("Expected matching Cranelift object and codegen crates")
root = workspace.parent / "rustle-object-emitter"
shutil.copytree(Path(obj["manifest_path"]).parent, root)
text, n = re.subn(
    r'(\[\[package\]\]\nname = "cranelift-object"\nversion = "[^"]+"\n)'
    r'source = "[^"]+"\nchecksum = "[0-9a-f]{64}"\n', r'\1', lock.read_text())
if n != 1:
    raise SystemExit("Unexpected Cranelift object lock entry")
lock.write_text(text)
with (workspace / "Cargo.toml").open("a") as manifest:
    manifest.write('\n[patch.crates-io.cranelift-object]\npath = "../rustle-object-emitter"\n')

f = "backend.rs"
# Mach-O add_symbol_data/add_symbol_bss already create a TLV descriptor
# when the symbol is TLS. Keep the requested section for its template.
anchor = """            if decl.tls {
                return Err(cranelift_module::ModuleError::Backend(anyhow::anyhow!("""
replace(f, anchor, anchor.replace("if decl.tls {",
    "if decl.tls && self.object.format() != BinaryFormat::MachO {"))
anchor = """                section.to_string().into_bytes(),
                if decl.writable {"""
replace(f, anchor, """                section.to_string().into_bytes(),
                if matches!(init, Init::Zeros { .. }) && self.object.format() == BinaryFormat::MachO {
                    SectionKind::UninitializedData
                } else if decl.writable {""")
# Match the Mach-O assembler's whitespace handling before looking up
# segment names, section types and attributes. ELF/COFF names stay raw.
replace(f, "let mut parts = section.split(',');", "let mut parts = section.split(',').map(str::trim);")
replace(f, "for attr in section_attributes.split('+') {",
        """for attr in section_attributes.split('+').map(str::trim) {
                    // The assembler accepts "none" and empty attributes.
                    if matches!(attr, "" | "none") {
                        continue;
                    }""")
# Zero-fill sections start with S_ZEROFILL and must retain the more
# specific requested S_THREAD_LOCAL_ZEROFILL flag on TLS templates.
flags = "*flags" if obj["version"] == "0.135.0" else "flags.0"
anchor = f"                    assert_eq!({flags}, 0);"
replace(f, anchor, f"                    assert!(matches!(init, Init::Zeros {{ .. }}) || {flags} == 0);")

replace(f, "pub struct ObjectModule {", "pub struct ObjectModule {\n    rustle_tls: Option<RustleTls>,\n    rustle_rv64_model: Option<RustleRv64Model>,")
replace(f, "            isa: builder.isa,", "            rustle_tls: None,\n            rustle_rv64_model: None,\n            isa: builder.isa,")
# Named section selection must happen before appending bytes. The
# symbol and its relocations then agree even for split SIMD adapters.
replace(f, "pub struct ObjectModule {", """pub struct ObjectModule {
    rustle_text_functions: HashMap<String, SectionId>,
    rustle_text_sections: HashMap<String, SectionId>,""")
replace(f, "            isa: builder.isa,", """            rustle_text_functions: HashMap::new(),
            rustle_text_sections: HashMap::new(),
            isa: builder.isa,""")
anchor = "        let section = if self.per_function_section {"
replace(f, anchor, """        let section = if let Some(id) = self.rustle_text_functions.remove(&*decl_name) {
            id
        } else if self.per_function_section {""")
with (root / "src" / f).open("a") as output:
    output.write("""
impl ObjectModule {
    /// Place a defined function in its requested executable section.
    pub fn rustle_text_function(&mut self, symbol: &str, name: &str) -> anyhow::Result<()> {
        let format = self.object.format();
        let id = if let Some(&id) = self.rustle_text_sections.get(name) {
            id
        } else {
            let (segment, section, attrs) = parse_section(name, format)?;
            if section.is_empty() || (format == BinaryFormat::MachO
                && (segment.is_empty() || !matches!(name.split(',').nth(2).map(str::trim), None | Some("regular" | "coalesced"))))
            {
                return Err(anyhow!("unsupported executable section: {name}"));
            }
            let id = self.object.add_section(
                segment.as_bytes().to_vec(), section.as_bytes().to_vec(), SectionKind::Text,
            );
            if let SectionFlags::MachO { flags, .. } = self.object.section_flags_mut(id) {
                use object::macho;
                *flags = attrs | macho::S_ATTR_PURE_INSTRUCTIONS | macho::S_ATTR_SOME_INSTRUCTIONS;
            }
            self.rustle_text_sections.insert(name.to_owned(), id);
            id
        };
        self.rustle_text_functions.insert(symbol.to_owned(), id);
        Ok(())
    }
}
""")
anchor = '        info!("defining function {func_id} with bytes");'
replace(f, anchor, anchor + """
        let mut body = std::borrow::Cow::Borrowed(bytes);
        let mut relocs = match self.rustle_tls {
            Some(model) if matches!(self.isa.triple().architecture, target_lexicon::Architecture::S390x) => {
                if relocs.iter().any(rustle_is_s390_tls) {
                    rustle_relax_s390_tls(model, &self.declarations, body.to_mut(), relocs)?
                } else {
                    relocs
                }
            }
            Some(model) if matches!(self.isa.triple().architecture, target_lexicon::Architecture::Riscv64(_)) => {
                if relocs.iter().any(rustle_is_riscv_tlsgd) {
                    rustle_relax_riscv_tls(model, &self.declarations, func_id, body.to_mut(), relocs)?
                } else {
                    relocs
                }
            }
            Some(model) if relocs.iter().any(rustle_is_tlsgd) => {
                rustle_relax_tls(model, &self.declarations, body.to_mut(), relocs)?
            }
            _ => relocs,
        };
        if let Some(model) = self.rustle_rv64_model {
            if relocs.iter().any(rustle_rv64_got) {
                rustle_rv64_address_pairs(model, func_id, body.to_mut(), &mut relocs)?;
            }
        }
        let bytes = body.as_ref();""")
with (root / "src" / f).open("a") as output:
    output.write("\n" + Path(__file__).with_name("tls-object.rs").read_text())
    output.write("\n" + Path(__file__).with_name("riscv64-reloc.rs").read_text())
