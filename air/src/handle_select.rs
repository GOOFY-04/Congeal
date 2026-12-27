// SPDX-License-Identifier: LGPL-3.0-or-later
//! Promote a conditional read of a spilled Metal resource and a by-value
//! descriptor array element. The storage is not a Vulkan pointer. Read the
//! array's handle index and select it or the saved handle, then let forward
//! delete the now unused store and alloca. No texture access is speculated.
use super::pieces::int;
use super::rewrite::{apply, filled, scoped, BodyEdit};
use crate::abi::{AbiHandle, AbiInt, EntryPoint, ParamRole};
use crate::budget::Meter;
use crate::error::Error;
use crate::ir::{
    AddrSpace, Body, CastOp, FastMath, Idx, InstId, InstKind as K, ModuleParts, Type, TypeId, Value,
};

#[derive(Clone, Copy, Default)]
struct Uses {
    count: u32,
    store: Option<InstId>,
    cast: Option<InstId>,
}

struct Context<'a> {
    body: &'a Body,
    parts: &'a ModuleParts,
    ep: &'a EntryPoint,
    static_samplers: &'a [crate::abi::StaticSampler],
    params: &'a [TypeId],
    uses: &'a [Uses],
}

include!(concat!(env!("CARGO_MANIFEST_DIR"), "/src/handle_joins.rs"));

struct Choice {
    select: InstId,
    projector: Option<InstId>,
    output: InstId,
    array: Value,
    handle: Value,
    ty: TypeId,
    swap: bool,
    condition: Value,
}

impl Context<'_> {
    fn resource(&self, value: Value) -> Option<(AbiHandle, u32, TypeId)> {
        // Only a sampler identified by AIR metadata is an eligible global.
        if let Value::Const(c) = value {
            let ty = self.parts.consts.ty(c)?;
            if self.pointer(ty)? != AddrSpace::Constant {
                return None;
            }
            let (global, path) = super::const_loads::field_address(self.body, self.parts, value)?;
            return (path.is_empty() && self.static_samplers.iter().any(|s| s.global == global))
                .then_some((AbiHandle::Sampler, 1, ty));
        }
        let Value::Arg(id) = value else { return None };
        let p = self.ep.params.get(id.index())?;
        if p.param != id.raw() || p.predicate.is_some() {
            return None;
        }
        let count = match p.role {
            ParamRole::Texture(x) => x.location.count,
            ParamRole::Sampler { location } => location.count,
            _ => return None,
        };
        let AbiInt::Const(n) = count else { return None };
        Some((p.role.handle()?, n, *self.params.get(id.index())?))
    }

    fn pointer(&self, ty: TypeId) -> Option<AddrSpace> {
        match self.parts.types.get(ty)? {
            Type::Ptr { space } => Some(*space),
            _ => None,
        }
    }

    // The only speculative load allowed is a by-value resource array. The
    // existing HandleArray strategy computes a clamped integer slot for it,
    // without accessing an image, sampler or any guest-addressable memory.
    fn array_class(&self, mut v: Value) -> Option<AbiHandle> {
        for _ in 0..5 {
            match v {
                Value::Arg(_) => {
                    let (class, count, ty) = self.resource(v)?;
                    return (count != 0 && self.pointer(ty)? == AddrSpace::Thread).then_some(class);
                }
                Value::Inst(id) => match &self.body.insts.get(id)?.kind {
                    K::Gep { base, .. } => v = *base,
                    _ => return None,
                },
                _ => return None,
            }
        }
        None
    }

    // Some AIR producers copy a pointer through a single i64 before using
    // the resource. A second integer use would make its bit pattern visible.
    fn handle_read(&self, load: InstId) -> Option<(InstId, TypeId)> {
        let read = self.body.insts.get(load)?;
        let output = if matches!(self.parts.types.get(read.ty)?, Type::Int(64)) {
            let u = self.uses.get(load.index())?;
            if u.count != 1 {
                return None;
            }
            u.cast?
        } else {
            load
        };
        let ty = self.body.insts.get(output)?.ty;
        let space = self.pointer(ty)?;
        (matches!(space, AddrSpace::Device | AddrSpace::Constant)
            && self.parts.data_layout.pointer(space.raw()).size_bits == 64)
            .then_some((output, ty))
    }

    fn choice(&self, load: InstId) -> Option<Choice> {
        let inst = |id| self.body.insts.get(id);
        let uses = |id: InstId| self.uses.get(id.index());
        let read = inst(load)?;
        let K::Load {
            ptr: Value::Inst(addr),
            volatile: false,
            atomic: None,
            range: None,
            speculative: false,
            align,
        } = read.kind
        else {
            return None;
        };
        if align?.bytes() < 8 || uses(addr)?.count != 1 {
            return None;
        }

        // Typed-pointer AIR may project the sole field of the resource
        // wrapper after selecting the two thread addresses.
        let (select, projector) = match &inst(addr)?.kind {
            K::Gep {
                base: Value::Inst(id),
                indices,
                ..
            } if indices.len() <= 4 && indices.iter().all(|v| int(self.parts, *v) == Some(0)) => {
                (*id, Some(addr))
            }
            _ => (addr, None),
        };
        self.selected(load, select, projector)
    }

    fn selected(&self, load: InstId, select: InstId, projector: Option<InstId>) -> Option<Choice> {
        let inst = |id| self.body.insts.get(id);
        let uses = |id: InstId| self.uses.get(id.index());
        let (output, handle_ty) = self.handle_read(load)?;
        let K::Select { c, t, f, .. } = inst(select)?.kind else {
            return None;
        };
        if uses(select)?.count != 1 || self.pointer(inst(select)?.ty)? != AddrSpace::Thread {
            return None;
        }
        let (slot, array, swap) = match (t, f) {
            (Value::Inst(i), v) if matches!(inst(i)?.kind, K::Alloca { .. }) => (i, v, false),
            (v, Value::Inst(i)) if matches!(inst(i)?.kind, K::Alloca { .. }) => (i, v, true),
            _ => return None,
        };
        let K::Alloca { ty, count, .. } = inst(slot)?.kind else {
            return None;
        };
        let slot_uses = uses(slot)?;
        if slot_uses.count != 2 || int(self.parts, count) != Some(1) {
            return None;
        }
        let store = slot_uses.store?;
        let K::Store {
            val: handle,
            ptr: Value::Inst(dst),
            volatile: false,
            atomic: None,
            ..
        } = inst(store)?.kind
        else {
            return None;
        };
        if dst != slot || store >= select {
            return None;
        }
        let (class, 1, scalar_ty) = self.resource(handle)? else {
            return None;
        };
        if ty != scalar_ty || ty != handle_ty || class != self.array_class(array)? {
            return None;
        }
        // The alloca and store must dominate the select. For an entry
        // store that is automatic. For later stores insist on the same block.
        let blocks = self.body.blocks.values();
        let blocks = blocks.as_slice();
        if store >= blocks.first()?.end
            && blocks.get(blocks.partition_point(|b| b.end <= store))?.end <= select
        {
            return None;
        }
        Some(Choice {
            select,
            projector,
            output,
            array,
            handle,
            ty,
            swap,
            condition: c,
        })
    }
}

pub(super) fn promote(
    body: Body,
    parts: &ModuleParts,
    ep: &EntryPoint,
    static_samplers: &[crate::abi::StaticSampler],
    params: &[TypeId],
    m: &mut Meter,
) -> Result<Body, Error> {
    if !ep
        .params
        .iter()
        .any(|p| matches!(p.role, ParamRole::Texture(_) | ParamRole::Sampler { .. }))
    {
        return Ok(body);
    }
    let body = promote_joins(body, parts, ep, static_samplers, params, m)?;
    if !body
        .insts
        .iter()
        .any(|(_, i)| matches!(i.kind, K::Alloca { .. }))
    {
        return Ok(body);
    }
    let replacement = scoped(m, |m, held| {
        let uses = count_uses(&body, m, held)?;
        let cx = Context {
            body: &body,
            parts,
            ep,
            static_samplers,
            params,
            uses: &uses,
        };
        let mut edit = None;
        for (id, i) in body.insts.iter() {
            m.tick(1)?;
            let Some(x) = cx.choice(id) else { continue };
            if edit.is_none() {
                edit = Some(BodyEdit::keep_all(&body, m, held)?);
            }
            let Some(e) = edit.as_mut() else { continue };
            // Reuse the select instruction's slot for a plain array load,
            // and the original read's slot for a value select. Both array
            // address and condition already dominate the original select.
            let mut load = i.kind.clone();
            if let K::Load { ptr, .. } = &mut load {
                *ptr = x.array;
            }
            e.rewrite.insert(x.select, load);
            e.retype.insert(x.select, x.ty);
            let item = Value::Inst(x.select);
            let (t, f) = if x.swap {
                (item, x.handle)
            } else {
                (x.handle, item)
            };
            e.rewrite.insert(
                x.output,
                K::Select {
                    c: x.condition,
                    t,
                    f,
                    fmf: FastMath::NONE,
                },
            );
            if let Some(gep) = x.projector {
                e.delete(gep);
            }
            if x.output != id {
                e.delete(id);
            }
        }
        edit.map(|e| apply(&body, &e, &|c| c, m)).transpose()
    })?;
    if let Some(b) = replacement {
        body.release(m);
        Ok(b)
    } else {
        Ok(body)
    }
}
