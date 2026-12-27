// SPDX-License-Identifier: LGPL-3.0-or-later
// Included in canon::handle_select. A thread-pointer PHI can join resource
// arrays with different origins. Join the loaded handles instead. No CFG
// edge is split and no memory access is moved onto an untaken path.
use super::rewrite::invariant;
use crate::ir::{Block, BlockId, Inst};

fn count_uses(body: &Body, m: &mut Meter, held: &mut usize) -> Result<Vec<Uses>, Error> {
    let mut uses = filled(m, held, body.insts.len(), Uses::default())?;
    for (id, i) in body.insts.iter() {
        m.tick(1)?;
        i.kind.for_each_value(|v| {
            if let Value::Inst(x) = v {
                if let Some(u) = uses.get_mut(x.index()) {
                    u.count = u.count.saturating_add(1);
                    match i.kind {
                        K::Store { ptr, .. } if ptr == v => u.store = Some(id),
                        K::Cast {
                            op: CastOp::IntToPtr,
                            ..
                        } => u.cast = Some(id),
                        _ => {}
                    }
                }
            }
        });
    }
    Ok(uses)
}

impl Context<'_> {
    // A scalar alloca is only ever stored once and used once by the PHI.
    // The store dominates the incoming edge. It will be removed by forward.
    fn saved(&self, slot: InstId, pred: BlockId, ty: TypeId) -> Option<(AbiHandle, Value)> {
        let K::Alloca {
            ty: element, count, ..
        } = self.body.insts.get(slot)?.kind
        else {
            return None;
        };
        let u = self.uses.get(slot.index())?;
        if u.count != 2 || element != ty || int(self.parts, count) != Some(1) {
            return None;
        }
        let store = u.store?;
        let K::Store {
            ptr,
            val,
            volatile: false,
            atomic: None,
            ..
        } = self.body.insts.get(store)?.kind
        else {
            return None;
        };
        let b = self.body.blocks.get(pred)?;
        if ptr != Value::Inst(slot)
            || (store >= self.body.blocks.get(BlockId::new(0))?.end
                && !(b.start <= store && store < b.end))
        {
            return None;
        }
        let (class, 1, scalar) = self.resource(val)? else {
            return None;
        };
        (ty == scalar).then_some((class, val))
    }

    fn join(&self, load: InstId, ty: TypeId) -> Option<(InstId, Option<InstId>, [Value; 2])> {
        let inst = |i| self.body.insts.get(i);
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
        let space = self.pointer(ty)?;
        if align?.bytes() < 8 || self.uses.get(addr.index())?.count != 1 {
            return None;
        }
        let (phi, projector) = match &inst(addr)?.kind {
            K::Gep {
                base: Value::Inst(id),
                indices,
                ..
            } if indices.len() <= 4 && indices.iter().all(|v| int(self.parts, *v) == Some(0)) => {
                (*id, Some(addr))
            }
            _ => (addr, None),
        };
        let K::Phi { incoming, .. } = &inst(phi)?.kind else {
            return None;
        };
        if incoming.len() != 2
            || self.pointer(inst(phi)?.ty)? != AddrSpace::Thread
            || self.uses.get(phi.index())?.count != 1
        {
            return None;
        }
        let blocks = self.body.blocks.values();
        let b = blocks.as_slice().partition_point(|b| b.end <= phi);
        let dest = BlockId::from_index(b)?;
        if load >= self.body.blocks.get(dest)?.end {
            return None;
        }
        let mut class = None;
        let mut values = [Value::Inst(phi); 2];
        for ((v, pred), dst) in incoming.iter().zip(&mut values) {
            let Value::Inst(id) = *v else { return None };
            let (kind, val) = if let Some(saved) = self.saved(id, *pred, ty) {
                saved
            } else {
                // Only read a descriptor array on a dedicated incoming edge.
                // A nested select is handled by the ordinary select pass.
                let term = self.body.blocks.get(*pred)?.inst_ids().next_back()?;
                if *pred >= dest || !matches!(inst(term)?.kind, K::Br { dest:d, .. } if d==dest) {
                    return None;
                }
                let resource = if matches!(inst(id)?.kind, K::Select { .. }) {
                    let inner = self.selected(load, id, None)?;
                    self.resource(inner.handle)?.0
                } else {
                    self.array_class(*v)?
                };
                (resource, *v)
            };
            if !matches!(
                (kind, space),
                (AbiHandle::Texture(_), AddrSpace::Device)
                    | (AbiHandle::Sampler, AddrSpace::Constant)
            ) || class.replace(kind).is_some_and(|old| old != kind)
            {
                return None;
            }
            *dst = val;
        }
        Some((phi, projector, values))
    }
}

fn promote_joins(
    body: Body,
    parts: &ModuleParts,
    ep: &EntryPoint,
    static_samplers: &[crate::abi::StaticSampler],
    params: &[TypeId],
    m: &mut Meter,
) -> Result<Body, Error> {
    if !body.insts.iter().any(|(_, i)| {
        matches!(
            i.kind,
            K::Phi { .. }
                | K::Select {
                    t: Value::Arg(_),
                    f: Value::Arg(_),
                    ..
                }
        ) && matches!(
            parts.types.get(i.ty),
            Some(Type::Ptr {
                space: AddrSpace::Thread
            })
        )
    }) {
        return Ok(body);
    }
    let new_body = scoped(m, |m, held| {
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
        // When the same index is used in both arms, the compiler may select
        // array bases before indexing. Only split a single-use projection
        // of identically sized by-value descriptor arrays. Both loads then
        // represent slot arithmetic, never speculative image reads.
        let array_choice = |read: &Inst, ty_out: TypeId| {
            let K::Load {
                ptr: Value::Inst(addr),
                volatile: false,
                atomic: None,
                range: None,
                speculative: false,
                align: Some(align),
            } = read.kind
            else {
                return None;
            };
            if align.bytes() < 8 || uses.get(addr.index())?.count != 1 {
                return None;
            }
            let gep = body.insts.get(addr)?;
            let K::Gep {
                base: Value::Inst(sel),
                src_ty,
                indices,
                ..
            } = &gep.kind
            else {
                return None;
            };
            if uses.get(sel.index())?.count != 1 || cx.pointer(gep.ty)? != AddrSpace::Thread {
                return None;
            }
            let select = body.insts.get(*sel)?;
            let K::Select {
                c,
                t: t @ Value::Arg(_),
                f: f @ Value::Arg(_),
                ..
            } = select.kind
            else {
                return None;
            };
            let (class, n, ty) = cx.resource(t)?;
            if n == 0
                || cx.resource(f)? != (class, n, ty)
                || ty != select.ty
                || cx.pointer(ty)? != AddrSpace::Thread
            {
                return None;
            }
            let space = cx.pointer(ty_out)?;
            if !matches!(
                (class, space),
                (AbiHandle::Texture(_), AddrSpace::Device)
                    | (AbiHandle::Sampler, AddrSpace::Constant)
            ) || parts.data_layout.pointer(space.raw()).size_bits != 64
            {
                return None;
            }
            let Type::Array { elem, len } = parts.types.get(*src_ty)? else {
                return None;
            };
            if *len != u64::from(n) {
                return None;
            }
            match indices.as_ref() {
                [zero, _] if int(parts, *zero) == Some(0) && *elem == ty_out => {}
                [zero, _, field]
                    if int(parts, *zero) == Some(0)
                        && int(parts, *field) == Some(0)
                        && matches!(parts.types.get(*elem)?,Type::Struct{fields,..} if fields.as_ref()==[ty_out]) =>
                    {}
                _ => return None,
            }
            Some((*sel, addr, c, [t, f]))
        };
        // Temporary ids beyond the body are resolved after laying out the
        // new blocks, including forward references from unrelated PHIs.
        let mut inserts = std::collections::BTreeMap::<InstId, Vec<(InstId, Inst)>>::new();
        let mut next = body.insts.len();
        let mut insert =
            |at: InstId, inst: Inst, m: &mut Meter, held: &mut usize| -> Result<Value, Error> {
                let id = InstId::from_index(next).ok_or_else(|| invariant("join ids"))?;
                next += 1;
                let list = inserts.entry(at).or_default();
                m.reserve(list, 1)?;
                let bytes = inst.kind.heap_bytes();
                m.charge(bytes)?;
                *held += std::mem::size_of::<(InstId, Inst)>() + bytes;
                list.push((id, inst));
                Ok(Value::Inst(id))
            };
        for (load, read) in body.insts.iter() {
            m.tick(1)?;
            if !matches!(read.kind, K::Load { .. }) {
                continue;
            }
            let Some((output, ty)) = cx.handle_read(load) else {
                continue;
            };
            if let Some((sel, addr, c, mut arms)) = array_choice(read, ty) {
                if edit.is_none() {
                    edit = Some(BodyEdit::keep_all(&body, m, held)?);
                }
                let Some(e) = edit.as_mut() else { continue };
                for arm in &mut arms {
                    let mut gep = body
                        .insts
                        .get(addr)
                        .ok_or_else(|| invariant("array address"))?
                        .clone();
                    if let K::Gep { base, .. } = &mut gep.kind {
                        *base = *arm;
                    }
                    let pointer = insert(load, gep, m, held)?;
                    let mut value = read.clone();
                    value.ty = ty;
                    if let K::Load { ptr, .. } = &mut value.kind {
                        *ptr = pointer;
                    }
                    *arm = insert(load, value, m, held)?;
                }
                let [t, f] = arms;
                e.delete(sel);
                e.delete(addr);
                e.retype.insert(load, ty);
                if output != load {
                    e.replace(output, Value::Inst(load));
                }
                e.rewrite.insert(
                    load,
                    K::Select {
                        c,
                        t,
                        f,
                        fmf: FastMath::NONE,
                    },
                );
                continue;
            }
            let Some((phi, projector, values)) = cx.join(load, ty) else {
                continue;
            };
            if edit.is_none() {
                edit = Some(BodyEdit::keep_all(&body, m, held)?);
            }
            let Some(e) = edit.as_mut() else { continue };
            let mut replacement = body
                .insts
                .get(phi)
                .ok_or_else(|| invariant("missing phi"))?
                .kind
                .clone();
            let K::Phi { incoming, .. } = &mut replacement else {
                return Err(invariant("missing phi"));
            };
            for ((operand, pred), v) in incoming.iter_mut().zip(values) {
                if matches!(v, Value::Arg(_) | Value::Const(_)) {
                    *operand = v;
                    continue;
                }
                let mut new = read.clone();
                new.ty = ty;
                if let K::Load { ptr, .. } = &mut new.kind {
                    *ptr = v;
                }
                let term = body
                    .blocks
                    .get(*pred)
                    .and_then(|b| b.inst_ids().next_back())
                    .ok_or_else(|| invariant("join predecessor"))?;
                *operand = insert(term, new, m, held)?;
            }
            e.rewrite.insert(phi, replacement);
            e.retype.insert(phi, ty);
            if let Some(p) = projector {
                e.delete(p);
            }
            if output != load {
                e.delete(load);
            }
            e.replace(output, Value::Inst(phi));
        }
        let Some(edit) = edit else { return Ok(None) };
        let mut remap = filled(m, held, next, None)?;
        let mut out = Body::with_capacity(next, body.blocks.len(), m)?;
        let mut push =
            |out: &mut Body, id: InstId, inst: Inst, m: &mut Meter| -> Result<(), Error> {
                let new = out.push_inst(inst, m)?;
                *remap
                    .get_mut(id.index())
                    .ok_or_else(|| invariant("join index"))? = Some(new);
                Ok(())
            };
        for (_, block) in body.blocks.iter() {
            let start =
                InstId::from_index(out.insts.len()).ok_or_else(|| invariant("join start"))?;
            for id in block.inst_ids() {
                m.tick(1)?;
                let old = body
                    .insts
                    .get(id)
                    .ok_or_else(|| invariant("join instruction"))?;
                if let Some(list) = inserts.remove(&id) {
                    for (i, x) in list {
                        push(&mut out, i, x, m)?;
                    }
                }
                if edit.delete.get(id.index()) == Some(&true)
                    || matches!(edit.replace.get(id.index()), Some(Some(_)))
                {
                    continue;
                }
                let ty = edit.retype.get(&id).copied().unwrap_or(old.ty);
                let kind = edit.rewrite.get(&id).unwrap_or(&old.kind).clone();
                push(&mut out, id, Inst { ty, kind }, m)?;
            }
            let end = InstId::from_index(out.insts.len()).ok_or_else(|| invariant("join end"))?;
            out.blocks.push(
                Block {
                    start,
                    end,
                    name: block.name,
                },
                m,
            )?;
        }
        for i in out.insts.values_mut() {
            m.tick(1)?;
            let mut valid = true;
            i.kind.for_each_value_mut(|v| {
                if let Value::Inst(id) = v {
                    if let Some(Some(Value::Inst(phi))) = edit.replace.get(id.index()) {
                        *id = *phi;
                    }
                    if let Some(Some(new)) = remap.get(id.index()) {
                        *id = *new;
                    } else {
                        valid = false;
                    }
                }
            });
            if !valid {
                return Err(invariant("join operand"));
            }
        }
        Ok(Some(out))
    })?;
    if let Some(b) = new_body {
        body.release(m);
        Ok(b)
    } else {
        Ok(body)
    }
}
