//! Closed MIR subset without calls, drops, panics or allocations.
mod abi;
use abi::{Location, Slot};
use rustc_attr_ir::Linkage;
use rustc_hir::def::DefKind;
use rustc_middle::mir::{
    BinOp, Body, CastKind, Operand, Rvalue, StatementKind, TerminatorKind, UnOp,
};
use rustc_middle::mono::{MonoItem, MonoItemData, Visibility};
use rustc_middle::ty::{self, IntTy, Ty, TyCtxt, UintTy};

fn tag(ty: Ty<'_>) -> Option<u32> {
    Some(match ty.kind() {
        ty::Bool => 0,
        ty::Uint(UintTy::U8) => 1,
        ty::Uint(UintTy::U16) => 2,
        ty::Char | ty::Uint(UintTy::U32) => 3,
        ty::Uint(UintTy::U64 | UintTy::Usize) => 4,
        ty::Int(IntTy::I8) => 5,
        ty::Int(IntTy::I16) => 6,
        ty::Int(IntTy::I32) => 7,
        ty::Int(IntTy::I64 | IntTy::Isize) => 8,
        _ => return None,
    })
}

struct Encoder<'tcx> {
    tcx: TyCtxt<'tcx>,
    argc: u32,
    types: Vec<u32>,
    slots: Vec<Slot>,
    code: Vec<u32>,
    count: u32,
}
impl<'tcx> Encoder<'tcx> {
    fn temp(&mut self, tag: u32) -> u32 {
        let id = self.types.len() as u32;
        self.types.push(tag);
        id
    }
    fn operand(&mut self, op: &Operand<'tcx>) -> Option<u32> {
        match op {
            Operand::Copy(p) | Operand::Move(p) => match self.location(p, false)? {
                Location::Register(r) => Some(r),
                Location::Memory { base, offset, tag } => {
                    let id = self.temp(tag);
                    self.code.extend([22, id, base, offset]);
                    self.count += 1;
                    Some(id)
                }
            },
            Operand::Constant(c) => {
                let bits = c
                    .const_
                    .try_eval_bits(self.tcx, ty::TypingEnv::fully_monomorphized())?;
                let id = self.types.len() as u32;
                self.types.push(tag(c.const_.ty())?);
                self.code.extend([0, id, bits as u32, (bits >> 32) as u32]);
                self.count += 1;
                Some(id)
            }
            _ => None,
        }
    }
    fn encode(mut self, body: &Body<'tcx>) -> Option<Vec<u32>> {
        for block in body.basic_blocks.iter() {
            let start = self.code.len();
            let before = self.count;
            self.code.push(0);
            for s in &block.statements {
                let pair = match &s.kind {
                    StatementKind::StorageLive(_)
                    | StatementKind::StorageDead(_)
                    | StatementKind::Nop => continue,
                    StatementKind::Assign(pair) => pair,
                    _ => return None,
                };
                let loc = self.location(&pair.0, true)?;
                let dst = match loc {
                    Location::Register(r) => r,
                    Location::Memory { tag, .. } => self.temp(tag),
                };
                // A unit return has no ABI register or payload.
                if matches!(&pair.1, Rvalue::Use(Operand::Constant(c), _) if c.const_.ty().is_unit())
                {
                    continue;
                }
                match &pair.1 {
                    Rvalue::Use(x, ..) | Rvalue::UnaryOp(UnOp::Not, x) => {
                        let src = self.operand(x)?;
                        let op = if matches!(pair.1, Rvalue::Use(..)) {
                            1
                        } else {
                            2
                        };
                        self.code.extend([op, dst, src]);
                    }
                    Rvalue::UnaryOp(UnOp::Neg, x) => {
                        // Checked negation has a separate Assert terminator and
                        // is excluded by the control-flow check below.
                        let src = self.operand(x)?;
                        let width = self.types[src as usize];
                        if !(5..=8).contains(&width) {
                            return None;
                        }
                        let zero = self.temp(width);
                        self.code.extend([0, zero, 0, 0]);
                        self.count += 1;
                        self.code.extend([4, dst, zero, src]);
                    }
                    Rvalue::Aggregate(_, ops)
                        if ops.len() == 1
                            && matches!(self.slots[pair.0.local.as_usize()], Slot::Fields(_)) =>
                    {
                        let src = self.operand(ops.iter().next()?)?;
                        self.code.extend([1, dst, src]);
                    }
                    Rvalue::Cast(CastKind::IntToInt, operand, _) => {
                        let src = self.operand(operand)?;
                        self.code.extend([24, dst, src]);
                    }
                    Rvalue::BinaryOp(op, args) => {
                        let opcode = match op {
                            // Unchecked MIR requires that the result fits.
                            // Wrapping arithmetic agrees for all defined inputs.
                            BinOp::Add | BinOp::AddUnchecked => 3,
                            BinOp::Sub | BinOp::SubUnchecked => 4,
                            BinOp::BitAnd => 5,
                            BinOp::BitOr => 6,
                            BinOp::BitXor => 7,
                            BinOp::Eq => 8,
                            BinOp::Ne => 9,
                            BinOp::Lt => 10,
                            BinOp::Le => 11,
                            BinOp::Gt => 12,
                            BinOp::Ge => 13,
                            BinOp::Mul | BinOp::MulUnchecked => 20,
                            BinOp::Shl | BinOp::ShlUnchecked => 25,
                            BinOp::Shr | BinOp::ShrUnchecked => 26,
                            _ => return None,
                        };
                        let left = self.operand(&args.0)?;
                        let mut right = self.operand(&args.1)?;
                        if matches!(opcode, 25 | 26) {
                            // Rust masks by the LHS width. Quick strict shifts
                            // require an in-range count even for mixed types.
                            let mask = match self.types[left as usize] {
                                1 | 5 => 7,
                                2 | 6 => 15,
                                3 | 7 => 31,
                                4 | 8 => 63,
                                _ => return None,
                            };
                            let limit = self.temp(3);
                            let count = self.temp(3);
                            let masked = self.temp(3);
                            self.code.extend([0, limit, mask, 0]);
                            self.code.extend([24, count, right]);
                            self.code.extend([5, masked, count, limit]);
                            self.count += 3;
                            right = masked;
                        }
                        self.code.extend([opcode, dst, left, right]);
                    }
                    _ => return None,
                }
                self.count += 1;
                if let Location::Memory { base, offset, .. } = loc {
                    self.code.extend([23, dst, base, offset]);
                    self.count += 1;
                }
            }
            match &block.terminator().kind {
                TerminatorKind::Return => self.code.push(14),
                _ if body.basic_blocks.len() == 1 => return None,
                TerminatorKind::Goto { target, .. } => self.code.extend([15, target.as_u32()]),
                TerminatorKind::SwitchInt { discr, targets } => {
                    let id = self.operand(discr)?;
                    if targets.iter().count() > 32 {
                        return None;
                    }
                    self.code.extend([16, id, targets.iter().count() as u32]);
                    for (val, bb) in targets.iter() {
                        self.code
                            .extend([val as u32, (val >> 32) as u32, bb.as_u32()]);
                    }
                    self.code.push(targets.otherwise().as_u32());
                }
                _ => return None,
            }
            self.code[start] = self.count - before;
            if self.types.len() > 64 || self.count > 128 {
                return None;
            }
        }
        let mut words = vec![self.types.len() as u32, self.argc];
        words.extend(self.types);
        words.push(body.basic_blocks.len() as u32);
        words.extend(self.code);
        Some(words)
    }
}

pub struct Leaf {
    pub name: String,
    pub hidden: bool,
    pub words: Vec<u32>,
}
pub fn lower<'tcx>(tcx: TyCtxt<'tcx>, item: MonoItem<'tcx>, data: MonoItemData) -> Option<Leaf> {
    let MonoItem::Fn(instance) = item else {
        return None;
    };
    let ty::InstanceKind::Item(id) = instance.def else {
        return None;
    };
    if !id.is_local()
        || !instance.args.is_empty()
        || data.inlined
        || !matches!(tcx.def_kind(id), DefKind::Fn | DefKind::AssocFn)
        || !matches!(data.linkage, Linkage::Internal | Linkage::External)
        || data.visibility == Visibility::Protected
        || tcx.entry_fn(()).is_some_and(|e| e.0 == id)
    {
        return None;
    }
    let attrs = tcx.codegen_instance_attrs(instance.def);
    if tcx.fn_sig(id).instantiate_identity().skip_binder().abi() != rustc_abi::ExternAbi::Rust
        || attrs.link_section.is_some()
        || attrs.alignment.is_some()
        || attrs.patchable_function_entry.is_some()
        || attrs.instrument_fn.is_some()
        || !attrs.foreign_item_symbol_aliases.is_empty()
        || !attrs.target_features.is_empty()
        || attrs.symbol_name.is_some()
        || attrs.linkage.is_some()
    {
        return None;
    }
    let name = item.symbol_name(tcx).name;
    if !name.starts_with("_R") || !name.bytes().all(|c| c.is_ascii_alphanumeric() || c == b'_') {
        return None;
    }
    let body = tcx.optimized_mir(id);
    // Reject non-leaves before requesting ABI layouts for each monomorphized item.
    if body.arg_count > 6
        || body.local_decls.len() > 64
        || body.basic_blocks.len() > 32
        || body.basic_blocks.iter().any(|bb| {
            !matches!(
                bb.terminator().kind,
                TerminatorKind::Return
                    | TerminatorKind::Goto { .. }
                    | TerminatorKind::SwitchInt { .. }
            )
        })
    {
        return None;
    }
    let words = Encoder::create(tcx, instance, body)?.encode(body)?;
    Some(Leaf {
        // Most local functions fail the MIR or ABI checks. Retain an
        // owned symbol only for functions we actually send to Quick.
        name: name.to_owned(),
        hidden: data.visibility == Visibility::Hidden || data.linkage == Linkage::Internal,
        words,
    })
}
