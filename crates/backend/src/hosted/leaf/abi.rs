//! Translate rustc's ABI into the integer register sequence used by Quick.
//! Pair components are ordered by memory offset, not declaration order.
use super::{Encoder, tag};
use rustc_abi::{BackendRepr, CanonAbi};
use rustc_middle::mir::{Body, Place, ProjectionElem};
use rustc_middle::ty::{self, Ty, TyCtxt};
use rustc_target::callconv::PassMode;

const POINTER: u32 = 9;
const UNIT: u32 = 10;

pub(super) enum Slot {
    Scalar(u32),
    Fields(Vec<u32>),
    Reference {
        base: u32,
        mutable: bool,
        scalar: Option<u32>,
        fields: Vec<(u32, u32)>,
    },
}

pub(super) enum Location {
    Register(u32),
    Memory { base: u32, offset: u32, tag: u32 },
}

fn fields<'tcx>(tcx: TyCtxt<'tcx>, ty: Ty<'tcx>) -> Option<Vec<(u32, u32)>> {
    let env = ty::TypingEnv::fully_monomorphized();
    let types: Vec<_> = match ty.kind() {
        ty::Tuple(ts) if ts.len() <= 16 => ts.iter().collect(),
        ty::Adt(def, args)
            if def.is_struct()
                && def.non_enum_variant().fields.len() <= 16
                && !def.repr().packed()
                && !def.has_dtor(tcx) =>
        {
            def.non_enum_variant()
                .fields
                .iter()
                .map(|f| tcx.normalize_erasing_regions(env, f.ty(tcx, *args)))
                .collect()
        }
        _ => return None,
    };
    if types.is_empty() {
        return None;
    }
    let layout = tcx.layout_of(env.as_query_input(ty)).ok()?;
    types
        .into_iter()
        .enumerate()
        .map(|(i, t)| {
            Some((
                u32::try_from(layout.fields.offset(i).bytes()).ok()?,
                tag(t)?,
            ))
        })
        .collect()
}

impl<'tcx> Encoder<'tcx> {
    pub(super) fn create(
        tcx: TyCtxt<'tcx>,
        instance: ty::Instance<'tcx>,
        body: &Body<'tcx>,
    ) -> Option<Self> {
        let env = ty::TypingEnv::fully_monomorphized();
        let abi = tcx
            .fn_abi_of_instance(env.as_query_input((instance, ty::List::empty())))
            .ok()?;
        if abi.conv != CanonAbi::Rust || abi.c_variadic || abi.args.len() != body.arg_count {
            return None;
        }
        let mut slots = vec![Slot::Scalar(0)];
        let mut types = Vec::new();
        let mut refs = false;
        for (local, arg) in body.args_iter().zip(abi.args.iter()) {
            let t = body.local_decls[local].ty;
            let base = types.len() as u32;
            let direct = matches!(arg.mode, PassMode::Direct(_))
                && matches!(arg.layout.backend_repr, BackendRepr::Scalar(_));
            if let Some(t) = tag(t) {
                if !direct {
                    return None;
                }
                types.push(t);
                slots.push(Slot::Scalar(base));
            } else if let ty::Ref(_, inner, m) = t.kind() {
                if !direct || arg.layout.size.bytes() != 8 {
                    return None;
                }
                let scalar = tag(*inner);
                let fields = if scalar.is_some() {
                    vec![]
                } else {
                    fields(tcx, *inner)?
                };
                refs = true;
                types.push(POINTER);
                slots.push(Slot::Reference {
                    base,
                    mutable: m.is_mut(),
                    scalar,
                    fields,
                });
            } else {
                let f = fields(tcx, t)?;
                match f.as_slice() {
                    [(0, t)] if direct => {
                        types.push(*t);
                        slots.push(Slot::Fields(vec![base]));
                    }
                    [x, y] if matches!(arg.mode, PassMode::Pair(..)) => {
                        let BackendRepr::ScalarPair { b_offset, .. } = arg.layout.backend_repr
                        else {
                            return None;
                        };
                        let (a, b, indices) = if x.0 < y.0 {
                            (x, y, vec![base, base + 1])
                        } else {
                            (y, x, vec![base + 1, base])
                        };
                        if a.0 != 0 || u64::from(b.0) != b_offset.bytes() {
                            return None;
                        }
                        types.extend([a.1, b.1]);
                        slots.push(Slot::Fields(indices));
                    }
                    _ => return None,
                }
            }
        }
        let argc = types.len() as u32;
        if argc > 6 {
            return None;
        }
        let ret = body.return_ty();
        slots[0] = match abi.ret.mode {
            PassMode::Ignore if ret.is_unit() && refs => {
                types.push(UNIT);
                Slot::Scalar(argc)
            }
            PassMode::Direct(_)
                if matches!(abi.ret.layout.backend_repr, BackendRepr::Scalar(_)) =>
            {
                if let Some(t) = tag(ret) {
                    types.push(t);
                    Slot::Scalar(argc)
                } else {
                    let f = fields(tcx, ret)?;
                    let [(0, t)] = f.as_slice() else {
                        return None;
                    };
                    types.push(*t);
                    Slot::Fields(vec![argc])
                }
            }
            _ => return None,
        };
        for local in body.local_decls.iter().skip(body.arg_count + 1) {
            slots.push(Slot::Scalar(types.len() as u32));
            types.push(tag(local.ty)?);
        }
        Some(Self {
            tcx,
            argc,
            types,
            slots,
            code: vec![],
            count: 0,
        })
    }

    pub(super) fn location(&self, p: &Place<'tcx>, write: bool) -> Option<Location> {
        let slot = &self.slots[p.local.as_usize()];
        let mut projection = p.projection.iter();
        let result = match slot {
            Slot::Scalar(r) => Location::Register(*r),
            Slot::Fields(fields) => {
                let field = match projection.next() {
                    Some(ProjectionElem::Field(i, _)) => i.as_usize(),
                    None if fields.len() == 1 => 0,
                    _ => return None,
                };
                Location::Register(*fields.get(field)?)
            }
            Slot::Reference {
                base,
                mutable,
                scalar,
                fields,
            } => {
                if write && !mutable || !matches!(projection.next(), Some(ProjectionElem::Deref)) {
                    return None;
                }
                let (offset, tag) = match scalar {
                    Some(t) => (0, *t),
                    None => {
                        let ProjectionElem::Field(i, _) = projection.next()? else {
                            return None;
                        };
                        *fields.get(i.as_usize())?
                    }
                };
                Location::Memory {
                    base: *base,
                    offset,
                    tag,
                }
            }
        };
        projection.next().is_none().then_some(result)
    }
}
