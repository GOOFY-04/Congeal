// SPDX-License-Identifier: LGPL-3.0-or-later
//! Read a dynamic field of a small private resource table as a choice of SSA
//! values. Only commit if single-store forwarding removes all candidate reads.
//! No speculative memory access, including reads of uninitialized entries.
use super::const_loads::member_type;
use super::pieces::int;
use super::rewrite::{filled, invariant, scoped};
use crate::abi::{EntryPoint, ParamRole};
use crate::budget::Meter;
use crate::error::Error;
use crate::ir::{
    AddrSpace, Block, Body, CastOp, Const, Constant, FastMath, Idx, Inst, InstId, InstKind as K,
    IntPredicate, ModuleParts, Type, TypeId, Value,
};

fn ty_of(body: &Body, params: &[TypeId], v: Value) -> Option<TypeId> {
    match v {
        Value::Inst(i) => Some(body.insts.get(i)?.ty),
        Value::Arg(a) => params.get(a.index()).copied(),
        _ => None,
    }
}

/// Called inside the pinned front end's single-owner check, before it checks
/// the exact read type, covered bytes and dominance. Handle bits are never
/// interpreted arithmetically, or exposed to an integer consumer.
pub(super) fn stored(
    body: &Body,
    parts: &ModuleParts,
    params: &[TypeId],
    val: Value,
    ty: TypeId,
) -> Value {
    let Value::Inst(id) = val else { return val };
    let Some(inst) = body.insts.get(id) else {
        return val;
    };
    let Some(Type::Ptr {
        space: space @ (AddrSpace::Device | AddrSpace::Constant),
    }) = parts.types.get(ty)
    else {
        return val;
    };
    match &inst.kind {
        K::Cast {
            op: CastOp::PtrToInt,
            v,
        } if ty_of(body, params, *v) == Some(ty)
            && matches!(parts.types.get(inst.ty), Some(Type::Int(64)))
            && parts.data_layout.pointer(space.raw()).size_bits == 64
            && !parts.data_layout.non_integral.contains(&space.raw()) =>
        {
            *v
        }
        // Scalar replacement of a field copied through a register aggregate.
        K::ExtractValue { agg, indices } if inst.ty == ty && indices.len() <= 8 => {
            let mut a = *agg;
            for _ in 0..64 {
                let Value::Inst(i) = a else { break };
                let Some(K::InsertValue {
                    agg: prev,
                    val: v,
                    indices: path,
                }) = body.insts.get(i).map(|x| &x.kind)
                else {
                    break;
                };
                if path == indices && ty_of(body, params, *v) == Some(ty) {
                    return *v;
                }
                if path.starts_with(indices) || indices.starts_with(path) {
                    break;
                }
                a = *prev;
            }
            val
        }
        _ => val,
    }
}

#[derive(Clone, Copy)]
struct Read {
    gep: InstId,
    position: usize,
    index: Value,
    ty: TypeId,
    len: usize,
}

fn table(
    body: &Body,
    parts: &ModuleParts,
    params: &[TypeId],
    uses: &[u32],
    inst: &Inst,
) -> Option<Read> {
    let K::Load {
        ptr: Value::Inst(gep),
        volatile: false,
        atomic: None,
        range: None,
        speculative: false,
        ..
    } = inst.kind
    else {
        return None;
    };
    if !matches!(
        parts.types.get(inst.ty),
        Some(Type::Ptr {
            space: AddrSpace::Device | AddrSpace::Constant
        })
    ) || *uses.get(gep.index())? != 1
    {
        return None;
    }
    let K::Gep {
        src_ty,
        base: Value::Inst(root),
        indices,
        inbounds: true,
    } = &body.insts.get(gep)?.kind
    else {
        return None;
    };
    let K::Alloca { ty, count, .. } = body.insts.get(*root)?.kind else {
        return None;
    };
    if ty != *src_ty
        || int(parts, count) != Some(1)
        || indices.len() > 12
        || int(parts, *indices.first()?) != Some(0)
    {
        return None;
    }
    let mut field = ty;
    let mut read = None;
    for (position, &index) in indices.iter().enumerate().skip(1) {
        if let Some(k) = int(parts, index) {
            field = member_type(&parts.types, field, &[k])?;
        } else {
            let Type::Array { elem, len } = parts.types.get(field)? else {
                return None;
            };
            if read.is_some() || !(1..=32).contains(len) {
                return None;
            }
            let ty = ty_of(body, params, index)?;
            if !matches!(parts.types.get(ty), Some(Type::Int(32 | 64))) {
                return None;
            }
            read = Some(Read {
                gep,
                position,
                index,
                ty,
                len: *len as usize,
            });
            field = *elem;
        }
    }
    if !matches!(
        parts.types.get(field),
        Some(Type::Ptr { .. } | Type::Int(64))
    ) {
        return None;
    }
    read
}

fn id(n: usize) -> Result<InstId, Error> {
    InstId::from_index(n).ok_or_else(|| invariant("resource table instruction count"))
}

pub(super) fn promote(
    body: Body,
    parts: &mut ModuleParts,
    ep: &EntryPoint,
    params: &[TypeId],
    m: &mut Meter,
) -> Result<(Body, bool), Error> {
    if !ep
        .params
        .iter()
        .any(|p| matches!(p.role, ParamRole::Texture(_) | ParamRole::Sampler { .. }))
        || !body
            .insts
            .iter()
            .any(|(_, i)| matches!(i.kind, K::Alloca { .. }))
    {
        return Ok((body, false));
    }
    let trial = scoped(m, |m, held| {
        let n = body.insts.len();
        let mut uses = filled(m, held, n, 0u32)?;
        for (_, inst) in body.insts.iter() {
            m.tick(1)?;
            inst.kind.for_each_value(|v| {
                if let Value::Inst(i) = v {
                    if let Some(u) = uses.get_mut(i.index()) {
                        *u = u.saturating_add(1)
                    }
                }
            });
        }
        let mut reads = filled(m, held, n, None)?;
        let mut drop_gep = filled(m, held, n, false)?;
        let mut extra = 0;
        for (i, inst) in body.insts.iter() {
            m.tick(1)?;
            if let Some(r) = table(&body, parts, params, &uses, inst) {
                extra += 4 * r.len - 4;
                if extra > 4096 {
                    return Ok(None);
                }
                if let Some(s) = reads.get_mut(i.index()) {
                    *s = Some(r)
                }
                if let Some(s) = drop_gep.get_mut(r.gep.index()) {
                    *s = true
                }
            }
        }
        if !drop_gep.contains(&true) {
            return Ok(None);
        }
        let mut renamed = filled(m, held, n, None)?;
        let mut next = 0;
        for (pos, slot) in renamed.iter_mut().enumerate() {
            if drop_gep.get(pos) == Some(&true) {
                continue;
            }
            next += reads
                .get(pos)
                .copied()
                .flatten()
                .map_or(1, |r| 4 * r.len - 2);
            *slot = Some(id(next - 1)?);
        }
        let mut out = Body::with_capacity(next, body.blocks.len(), m)?;
        let map = |v: Value| match v {
            Value::Inst(i) => renamed.get(i.index()).copied().flatten().map(Value::Inst),
            other => Some(other),
        };
        let remap = |mut k: K| -> Result<K, Error> {
            let mut valid = true;
            k.for_each_value_mut(|v| {
                if let Some(x) = map(*v) {
                    *v = x
                } else {
                    valid = false
                }
            });
            if !valid {
                return Err(invariant("resource table reference"));
            }
            Ok(k)
        };
        let boolean = parts.types.intern(Type::Int(1), m)?;
        for (_, block) in body.blocks.iter() {
            let start = id(out.insts.len())?;
            for i in block.inst_ids() {
                m.tick(1)?;
                if drop_gep.get(i.index()) == Some(&true) {
                    continue;
                }
                let inst = body
                    .insts
                    .get(i)
                    .ok_or_else(|| invariant("resource read"))?;
                let Some(r) = reads.get(i.index()).copied().flatten() else {
                    out.push_inst(
                        Inst {
                            ty: inst.ty,
                            kind: remap(inst.kind.clone())?,
                        },
                        m,
                    )?;
                    continue;
                };
                let gep = body
                    .insts
                    .get(r.gep)
                    .ok_or_else(|| invariant("table address"))?;
                let index = map(r.index).ok_or_else(|| invariant("table index"))?;
                let mut chosen = None;
                for k in (0..r.len).rev() {
                    m.tick(4)?;
                    let at = Value::Const(parts.consts.intern(
                        Constant {
                            ty: r.ty,
                            value: Const::Int(k as u64),
                        },
                        m,
                    )?);
                    let mut addr = remap(gep.kind.clone())?;
                    if let K::Gep { indices, .. } = &mut addr {
                        *indices
                            .get_mut(r.position)
                            .ok_or_else(|| invariant("table subscript"))? = at;
                    }
                    let ptr = out.push_inst(
                        Inst {
                            ty: gep.ty,
                            kind: addr,
                        },
                        m,
                    )?;
                    let mut load = inst.clone();
                    if let K::Load { ptr: p, .. } = &mut load.kind {
                        *p = Value::Inst(ptr)
                    }
                    let value = Value::Inst(out.push_inst(load, m)?);
                    chosen = Some(if let Some(f) = chosen {
                        let c = out.push_inst(
                            Inst {
                                ty: boolean,
                                kind: K::ICmp {
                                    pred: IntPredicate::Eq,
                                    a: index,
                                    b: at,
                                },
                            },
                            m,
                        )?;
                        Value::Inst(out.push_inst(
                            Inst {
                                ty: inst.ty,
                                kind: K::Select {
                                    c: Value::Inst(c),
                                    t: value,
                                    f,
                                    fmf: FastMath::NONE,
                                },
                            },
                            m,
                        )?)
                    } else {
                        value
                    });
                }
            }
            out.blocks.push(
                Block {
                    start,
                    end: id(out.insts.len())?,
                    name: block.name,
                },
                m,
            )?;
        }
        // Each candidate has a direct GEP of an alloca. Forwarding never
        // retargets such addresses. Reject the whole trial if any such
        // pointer load remains, including unrelated private tables.
        let (out, changed) = super::forward::forward(out, parts, params, m)?;
        if !changed
            || out.insts.iter().any(|(_, x)| {
                if let K::Load {
                    ptr: Value::Inst(p),
                    ..
                } = x.kind
                {
                    if let Some(K::Gep {
                        base: Value::Inst(root),
                        ..
                    }) = out.insts.get(p).map(|x| &x.kind)
                    {
                        return matches!(
                            out.insts.get(*root).map(|x| &x.kind),
                            Some(K::Alloca { .. })
                        ) && matches!(parts.types.get(x.ty), Some(Type::Ptr { .. }));
                    }
                }
                false
            })
        {
            out.release(m);
            return Ok(None);
        }
        Ok(Some(out))
    })?;
    if let Some(out) = trial {
        body.release(m);
        Ok((out, true))
    } else {
        Ok((body, false))
    }
}
