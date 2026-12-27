//! Group adjacent indirect argument records only after the first draw
//! has checked handles, established pipeline state and paid any barriers.
use super::{describe, Active, Handle, Object, Op, Record, Result, H};

#[derive(Default)]
pub(super) struct Spans {
    pub draws: u64,
    pub calls: u64,
    scalar_until: usize,
}

/// Maximal dense prefix. The first nonmatching record must be dispatched
/// normally, in particular even a redundant state setter is a boundary.
fn dense_len(records: &[Record], indexed: bool) -> usize {
    let first = &records[0];
    let (field, stride) = super::indirect_layout(indexed);
    let mut offset = first.args[field];
    for (i, r) in records.iter().enumerate().skip(1) {
        if r.op != first.op
            || r.slot != first.slot
            || r.a != first.a
            || r.b != first.b
            || (indexed && r.args[..2] != first.args[..2])
            || offset.checked_add(stride) != Some(r.args[field])
        {
            return i;
        }
        offset = r.args[field];
    }
    records.len()
}

impl Spans {
    pub(super) fn after_scalar(
        &mut self,
        q: &Handle,
        active: &mut Active,
        records: &[Record],
        i: usize,
    ) -> Result<usize> {
        if i < self.scalar_until {
            return Ok(i + 1);
        }
        let indexed = records[i].op == Op::DrawIndexedIndirect as u32;
        let n = dense_len(&records[i..], indexed);
        let done = self.after_head(q, active, &records[i], i, n)?;
        // If the backend declined part of this run, skip rescanning it
        // when processing the remaining draws one at a time.
        self.scalar_until = i + n;
        Ok(i + done)
    }

    /// Return the consumed prefix including the checked first draw.
    /// Both packed ranges and ordinary arrays use identical Vulkan checks.
    pub(super) fn after_head(
        &mut self,
        q: &Handle,
        active: &mut Active,
        r: &Record,
        ordinal: usize,
        n: usize,
    ) -> Result<usize> {
        let mut next = 1;
        let Active::R(encoder) = active else {
            return Ok(next);
        };
        if n < 3 {
            return Ok(next);
        }
        let buffer = |h: H| match q.peer(h)? {
            Object::Buffer(b, ..) => Ok(b),
            _ => Err("expected Buffer".to_string()),
        };
        let primitive = r.slot.try_into().map_err(describe)?;
        let indexed = r.op == Op::DrawIndexedIndirect as u32;
        let (indices, args) = if indexed {
            let indices = rt::IndexBuffer {
                buffer: buffer(r.a)?,
                offset: r.args[1],
                index_type: r.n(0)?.try_into().map_err(describe)?,
            };
            (Some(indices), buffer(r.b)?)
        } else {
            (None, buffer(r.a)?)
        };
        let (field, step) = super::indirect_layout(indexed);
        while n - next >= 2 {
            // The ordinary scan and packed-run validator both checked
            // every offset through the last element for overflow.
            let offset = r.args[field] + step * next as u64;
            let count = encoder
                .try_indirect_range(
                    primitive,
                    indices,
                    args,
                    offset,
                    u32::try_from(n - next).unwrap_or(u32::MAX),
                )
                .map_err(|e| format!("command {} (opcode {}): {e:?}", ordinal + next, r.op))?;
            if count == 0 {
                break;
            }
            next += count as usize;
            self.draws += u64::from(count);
            self.calls += 1;
        }
        Ok(next)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::ptr;

    fn row(indexed: bool, offset: u64) -> Record {
        let mut r = Record {
            op: if indexed {
                Op::DrawIndexedIndirect
            } else {
                Op::DrawIndirect
            } as u32,
            slot: 3,
            a: ptr::dangling(),
            b: ptr::null(),
            args: [0; 12],
            floats: [0.0; 6],
            data: ptr::null(),
            len: 0,
        };
        r.args[if indexed { 2 } else { 0 }] = offset;
        r
    }

    #[test]
    fn runs_stop_at_state_or_address_changes() {
        for indexed in [true, false] {
            let step = if indexed { 20 } else { 16 };
            let prefix = |last| dense_len(&[row(indexed, 0), row(indexed, step), last], indexed);
            let tail = || row(indexed, 2 * step);
            assert_eq!(prefix(tail()), 3);
            assert_eq!(prefix(row(indexed, 0)), 2);
            assert_eq!(prefix(row(indexed, step)), 2);
            assert_eq!(prefix(row(indexed, 2 * step + 4)), 2);
            assert_eq!(prefix(row(!indexed, 2 * step)), 2);
            assert_eq!(
                prefix(Record {
                    op: Op::UseRender as u32,
                    ..tail()
                }),
                2
            );
            assert_eq!(prefix(Record { slot: 2, ..tail() }), 2);
            assert_eq!(
                prefix(Record {
                    a: ptr::null(),
                    ..tail()
                }),
                2
            );
            assert_eq!(
                prefix(Record {
                    b: ptr::dangling(),
                    ..tail()
                }),
                2
            );
            if indexed {
                for field in [0, 1] {
                    let mut changed = tail();
                    changed.args[field] = 1;
                    assert_eq!(prefix(changed), 2);
                }
            }
            assert_eq!(
                dense_len(
                    &[row(indexed, u64::MAX - step + 1), row(indexed, 0)],
                    indexed
                ),
                1
            );
        }
    }
}
