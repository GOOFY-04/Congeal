//! Replay a sealed list onto ONE runtime command buffer. Before commit the whole
//! recording can still be discarded. In particular, never read back the result
//! of a private-buffer blit just to feed the following compute encoder.
use crate::{
    describe, ffi,
    objects::{get, pack, Handle, Object, H},
    Result,
};
use std::{ffi::c_void, ptr};
include!(concat!(env!("OUT_DIR"), "/ops.rs"));

#[repr(C)]
#[derive(Clone, Copy)]
pub struct Record {
    op: u32,
    slot: u32,
    a: H,
    b: H,
    args: [u64; 12],
    floats: [f64; 6],
    data: *const u8,
    len: usize,
}
impl Record {
    fn n(&self, i: usize) -> Result<u32> {
        self.args[i]
            .try_into()
            .map_err(|_| "Metal argument exceeds 32 bits".into())
    }
    fn triple(&self, i: usize) -> Result<[u32; 3]> {
        Ok([self.n(i)?, self.n(i + 1)?, self.n(i + 2)?])
    }
    fn place(&self, i: usize) -> Result<rt::TexturePlace> {
        Ok(rt::TexturePlace {
            origin: self.triple(i)?,
            level: self.n(i + 3)?,
            slice: self.n(i + 4)?,
        })
    }
    fn blit_option(&self) -> Result<rt::BlitOption> {
        match self.args[11] {
            0 => Ok(rt::BlitOption::None),
            1 => Ok(rt::BlitOption::DepthFromDepthStencil),
            2 => Ok(rt::BlitOption::StencilFromDepthStencil),
            _ => Err("invalid depth/stencil blit option".into()),
        }
    }
    fn layout(&self) -> rt::BufferLayout {
        rt::BufferLayout {
            offset: self.args[0],
            bytes_per_row: self.args[1],
            bytes_per_image: self.args[2],
        }
    }
    // Each face occupies three words. Keep the full 32-bit masks and validate
    // the four enum bytes before constructing the backend descriptor.
    fn stencil(&self, at: usize) -> Result<rt::StencilDescriptor> {
        let [compare, fail, depth, pass] = self.n(at)?.to_le_bytes();
        let mut d = rt::StencilDescriptor::default();
        d.stencil_compare_function = u32::from(compare).try_into().map_err(describe)?;
        d.stencil_failure_operation = u32::from(fail).try_into().map_err(describe)?;
        d.depth_failure_operation = u32::from(depth).try_into().map_err(describe)?;
        d.depth_stencil_pass_operation = u32::from(pass).try_into().map_err(describe)?;
        d.read_mask = self.n(at + 1)?;
        d.write_mask = self.n(at + 2)?;
        Ok(d)
    }
    // Darwin arm64 and the x64 SDK both pass arrays of 64-bit components.
    // Inline payloads can be byte-aligned, so decode without typed casts.
    fn raster_array<const N: usize, T>(&self, make: impl Fn([u64; N]) -> T) -> Result<Vec<T>> {
        let stride = 8 * N;
        if self.len % stride != 0 || !(1..=16).contains(&(self.len / stride)) {
            return Err("invalid viewport or scissor array length".into());
        }
        Ok(self
            .bytes()?
            .chunks_exact(stride)
            .map(|row| {
                make(std::array::from_fn(|i| {
                    u64::from_le_bytes(row[i * 8..][..8].try_into().unwrap())
                }))
            })
            .collect())
    }
    fn bytes(&self) -> Result<&[u8]> {
        if self.data.is_null() || !(1..=4096).contains(&self.len) {
            return Err("invalid inline argument length".into());
        }
        Ok(unsafe { std::slice::from_raw_parts(self.data, self.len) })
    }
}

enum Active {
    None,
    B(rt::BlitCommandEncoder),
    C(rt::ComputeCommandEncoder),
    R(rt::RenderCommandEncoder),
}
impl Active {
    fn idle(&self) -> Result<()> {
        if matches!(self, Active::None) {
            Ok(())
        } else {
            Err("unclosed encoder".into())
        }
    }
    fn end(&mut self) -> Result<()> {
        match std::mem::replace(self, Active::None) {
            Active::None => return Err("no encoder to end".into()),
            Active::B(e) => e.end_encoding(),
            Active::C(e) => e.end_encoding(),
            Active::R(e) => e.end_encoding(),
        }
        Ok(())
    }
}
fn store_action(value: u64, has_target: bool) -> Result<rt::StoreAction> {
    use rt::StoreAction::*;
    match (value, has_target) {
        (0, false) => Ok(DontCare),
        (1, false) => Ok(Store),
        (2, true) => Ok(MultisampleResolve),
        (3, true) => Ok(StoreAndMultisampleResolve),
        (0 | 1, true) => Err("unexpected resolve texture".into()),
        (2 | 3, false) => Err("missing resolve texture".into()),
        _ => Err("invalid store action".into()),
    }
}

fn record(
    q: &Handle,
    cb: &rt::CommandBuffer,
    active: &mut Active,
    r: &Record,
    attachments: &[Record],
) -> Result<()> {
    use Op::*;
    let op = opcode(r.op)?;
    let a = r.args;
    let f = r.floats;
    let i = r.slot;
    macro_rules! resource {
        ($kind:ident,$key:expr) => {
            match q.peer($key)? {
                Object::$kind(value, ..) => value,
                _ => return Err(concat!("expected ", stringify!($kind)).into()),
            }
        };
    }
    macro_rules! maybe {
        ($kind:ident) => {
            if r.a.is_null() {
                None
            } else {
                Some(resource!($kind, r.a))
            }
        };
    }
    match op {
        End => return active.end(),
        Blit => {
            active.idle()?;
            *active = Active::B(cb.blit_command_encoder().map_err(describe)?);
            return Ok(());
        }
        Compute | ComputeConcurrent => {
            active.idle()?;
            let mode = if matches!(op, ComputeConcurrent) {
                rt::DispatchType::Concurrent
            } else {
                rt::DispatchType::Serial
            };
            *active = Active::C(cb.compute_command_encoder(mode).map_err(describe)?);
            return Ok(());
        }
        Render => {
            active.idle()?;
            let mut pass = rt::RenderPassDescriptor::default();
            for item in attachments
                .iter()
                .filter(|x| x.op == RenderVisibilityBuffer as u32)
            {
                if pass.visibility_result_buffer.is_some() {
                    return Err("duplicate visibility buffer".into());
                }
                pass.visibility_result_buffer = Some(resource!(Buffer, item.a).clone());
            }
            let mut extents = attachments
                .iter()
                .filter(|x| x.op == RenderExtent as u32 || x.op == RenderLayeredExtent as u32);
            if let Some(size) = extents.next() {
                if extents.next().is_some() {
                    return Err("duplicate render extent".into());
                }
                pass.render_target_width = size.n(0)?;
                pass.render_target_height = size.n(1)?;
                pass.default_raster_sample_count = size.n(3)?;
                // A separate opcode prevents older bridges silently rendering one layer.
                if size.op == RenderLayeredExtent as u32 {
                    let layers = size.n(2)?;
                    if layers < 2 {
                        return Err("invalid layered render length".into());
                    }
                    pass.render_target_array_length = layers;
                }
            }
            let mut resolves = [None; 10];
            for item in attachments.iter().filter(|x| x.op == RenderResolve as u32) {
                // rm_record range-checks the slot before accepting a prefix.
                if resolves[item.slot as usize].replace(item).is_some() {
                    return Err("duplicate resolve slot".into());
                }
            }
            let extra_colors = attachments.iter().filter(|x| x.op == RenderColor as u32);
            let no_targets = r.a.is_null() && r.b.is_null() && extra_colors.clone().next().is_none();
            if no_targets
                && (pass.render_target_width == 0
                    || pass.render_target_height == 0
                    || !matches!(pass.default_raster_sample_count, 1 | 2 | 4 | 8 | 16 | 32 | 64))
            {
                return Err("render pass requires attachments or a valid area and sample count".into());
            }
            let first = (!r.a.is_null()).then_some((0, r));
            for (slot, color) in first
                .into_iter()
                .chain(extra_colors.map(|c| (c.slot as usize, c)))
            {
                let c = pass
                    .color_attachments
                    .get_mut(slot)
                    .ok_or("invalid color slot")?;
                if c.texture.is_some() {
                    return Err("duplicate color slot".into());
                }
                let texture = resource!(Texture, color.a);
                c.texture = Some(texture.clone());
                c.load_action = match color.args[0] {
                    0 => rt::LoadAction::DontCare,
                    1 => rt::LoadAction::Load,
                    2 => rt::LoadAction::Clear,
                    _ => return Err("invalid load action".into()),
                };
                let target = resolves[slot].take();
                c.store_action = store_action(color.args[1], target.is_some())?;
                if let Some(into) = target {
                    if into.args[2] != 0 {
                        return Err("invalid color resolve filter".into());
                    }
                    c.resolve_texture = Some(resource!(Texture, into.a).clone());
                    c.resolve_level = into.n(0)?;
                    c.resolve_slice = into.n(1)?;
                }
                let rgba = color.floats;
                c.clear_color = rt::ClearColor::new(rgba[0], rgba[1], rgba[2], rgba[3]);
                c.level = color.n(2)?;
                // The color record holds one array slice or one 3D depth plane.
                if texture.descriptor().texture_type == rt::TextureType::Type3D {
                    c.depth_plane = color.n(11)?;
                } else {
                    c.slice = color.n(11)?;
                }
            }
            if !r.b.is_null() {
                let z = &mut pass.depth_attachment;
                z.texture = Some(resource!(Texture, r.b).clone());
                // Render has an implicit color slot 0. Use its reserved slot field
                // for the shared depth/stencil subresource without growing Record.
                z.level = r.slot & 0xffff;
                z.slice = r.slot >> 16;
                z.load_action = match a[3] {
                    0 => rt::LoadAction::DontCare,
                    1 => rt::LoadAction::Load,
                    2 => rt::LoadAction::Clear,
                    _ => return Err("invalid depth load action".into()),
                };
                let target = resolves[8].take();
                z.store_action = store_action(a[4], target.is_some())?;
                if let Some(into) = target {
                    z.resolve_texture = Some(resource!(Texture, into.a).clone());
                    z.resolve_level = into.n(0)?;
                    z.resolve_slice = into.n(1)?;
                    z.depth_resolve_filter = match into.args[2] {
                        0 => rt::MultisampleDepthResolveFilter::Sample0,
                        1 => rt::MultisampleDepthResolveFilter::Min,
                        2 => rt::MultisampleDepthResolveFilter::Max,
                        _ => return Err("invalid depth resolve filter".into()),
                    };
                }
                z.clear_depth = f[4];
                if a[7] != 0 {
                    let stencil = &mut pass.stencil_attachment;
                    stencil.texture = z.texture.clone();
                    stencil.level = z.level;
                    stencil.slice = z.slice;
                    stencil.load_action = match a[8] {
                        0 => rt::LoadAction::DontCare,
                        1 => rt::LoadAction::Load,
                        2 => rt::LoadAction::Clear,
                        _ => return Err("invalid stencil load action".into()),
                    };
                    let target = resolves[9].take();
                    stencil.store_action = store_action(a[9], target.is_some())?;
                    if let Some(into) = target {
                        if into.args[2] != 0 {
                            return Err("only sample zero stencil resolve is available".into());
                        }
                        stencil.resolve_texture = Some(resource!(Texture, into.a).clone());
                        stencil.resolve_level = into.n(0)?;
                        stencil.resolve_slice = into.n(1)?;
                    }
                    stencil.clear_stencil = r.n(10)?;
                }
            }
            if resolves.iter().any(Option::is_some) {
                return Err("resolve without a matching attachment".into());
            }
            let mut encoder = cb.render_command_encoder(&pass).map_err(describe)?;
            if !r.b.is_null() {
                let mut tests = rt::DepthStencilDescriptor::default();
                tests.depth_compare_function = r.n(5)?.try_into().map_err(describe)?;
                tests.depth_write_enabled = a[6] != 0;
                let state = q.ctx.dev.new_depth_stencil_state(&tests);
                encoder
                    .set_depth_stencil_state(Some(&state))
                    .map_err(describe)?;
            }
            *active = Active::R(encoder);
            return Ok(());
        }
        WaitEvent | SignalEvent => {
            active.idle()?;
            let event = match q.peer(r.a)? {
                Object::Event(event) => event,
                Object::SharedEvent(event) => event.as_event(),
                _ => return Err("expected a Metal event".into()),
            };
            return if matches!(op, WaitEvent) {
                cb.encode_wait_for_event(event, a[0])
            } else {
                cb.encode_signal_event(event, a[0])
            }
            .map_err(describe);
        }
        _ => {}
    }
    match active {
        Active::None => return Err("missing encoder".into()),
        Active::B(b) => match op {
            CopyBuffer => b.copy_from_buffer_to_buffer(
                resource!(Buffer, r.a),
                a[0],
                resource!(Buffer, r.b),
                a[1],
                a[2],
            ),
            Fill => b.fill_buffer(
                resource!(Buffer, r.a),
                a[0]..a[0].checked_add(a[1]).ok_or("fill range overflow")?,
                i.try_into().map_err(describe)?,
            ),
            CopyTexture => b.copy_from_texture(
                resource!(Texture, r.a),
                r.place(0)?,
                // The original two-dimensional record left slot at zero.
                [r.n(10)?, r.n(11)?, i.max(1)],
                resource!(Texture, r.b),
                r.place(5)?,
            ),
            Upload => b.copy_from_buffer_with_options(
                resource!(Buffer, r.a),
                r.layout(),
                r.triple(3)?,
                resource!(Texture, r.b),
                r.place(6)?,
                r.blit_option()?,
            ),
            Download => b.copy_from_texture_to_buffer_with_options(
                resource!(Texture, r.a),
                r.place(6)?,
                r.triple(3)?,
                resource!(Buffer, r.b),
                r.layout(),
                r.blit_option()?,
            ),
            GenerateMipmaps => b.generate_mipmaps(resource!(Texture, r.a)),
            SynchronizeResource | SynchronizeTexture => {
                let Object::Texture(texture, Some(managed)) = q.peer(r.a)? else {
                    return Err("synchronization requires a managed texture".into());
                };
                return if matches!(op, SynchronizeResource) {
                    b.synchronize_resource(rt::Resource::Texture(texture)).map_err(describe)
                } else {
                    managed.synchronize(b, texture, r.n(0)?, r.n(1)?)
                };
            }
            WaitFence => b.wait_for_fence(resource!(Fence, r.a)),
            SignalFence => b.update_fence(resource!(Fence, r.a)),
            _ => return Err("wrong command in blit encoder".into()),
        },
        Active::C(c) => match op {
            UseCompute => c.set_compute_pipeline_state(resource!(Compute, r.a)),
            ComputeBuffer => c.set_buffer(maybe!(Buffer), a[0], i),
            ComputeOffset => c.set_buffer_offset(a[0], i),
            ComputeBytes => c.set_bytes(r.bytes()?, i),
            ComputeTexture => c.set_texture(maybe!(Texture), i),
            ComputeSampler => c.set_sampler_state(maybe!(Sampler), i),
            ThreadgroupBytes => c.set_threadgroup_memory_length(r.n(0)?, i),
            // The runtime raises StageUnfilled before recording any dispatch.
            // Retry only that make with identical bindings and dimensions.
            Threads | Groups => {
                let grid = r.triple(0)?;
                let local = r.triple(3)?;
                return crate::stages::retry(&q.ctx.dev, || match op {
                    Threads => c.dispatch_threads(grid, local),
                    _ => c.dispatch_threadgroups(grid, local),
                });
            }
            Indirect => {
                let resource = resource!(Buffer, r.a);
                let size = r.triple(1)?;
                return crate::stages::retry(&q.ctx.dev, || {
                    c.dispatch_threadgroups_with_indirect_buffer(resource, a[0], size)
                });
            }
            MemoryBarrier => {
                c.memory_barrier();
                Ok(())
            }
            WaitFence => c.wait_for_fence(resource!(Fence, r.a)),
            SignalFence => c.update_fence(resource!(Fence, r.a)),
            _ => return Err("wrong command in compute encoder".into()),
        },
        Active::R(g) => match op {
            NextRenderChild => g.next_parallel_child(),
            VisibilityMode => {
                let mode = match i {
                    0 => rt::VisibilityResultMode::Disabled,
                    1 => rt::VisibilityResultMode::Boolean,
                    2 => rt::VisibilityResultMode::Counting,
                    _ => return Err("invalid visibility mode".into()),
                };
                g.set_visibility_result_mode(mode, a[0])
            }
            WaitFence | SignalFence => {
                // The runtime orders the entire pass. Accept the vertex and
                // fragment stages supported by this front end.
                if !(1..=3).contains(&a[0]) {
                    return Err("invalid render fence stages".into());
                }
                let fence = resource!(Fence, r.a);
                if matches!(op, WaitFence) {
                    g.wait_for_fence(fence)
                } else {
                    g.update_fence(fence)
                }
            }
            DepthState | DepthStencil => {
                if !r.a.is_null() && !matches!(q.peer(r.a)?, Object::Device) {
                    return Err("invalid depth state device".into());
                }
                let mut desc = rt::DepthStencilDescriptor::default();
                desc.depth_compare_function = r.n(0)?.try_into().map_err(describe)?;
                desc.depth_write_enabled = a[1] != 0;
                if matches!(op, DepthStencil) {
                    desc.front_face_stencil = r.stencil(2)?;
                    desc.back_face_stencil = r.stencil(5)?;
                }
                let state = q.ctx.dev.new_depth_stencil_state(&desc);
                g.set_depth_stencil_state(Some(&state))
            }
            BlendColor => {
                g.set_blend_color(f[0] as f32, f[1] as f32, f[2] as f32, f[3] as f32);
                Ok(())
            }
            TriangleFill => g.set_triangle_fill_mode(i.try_into().map_err(describe)?),
            DepthClip => g.set_depth_clip_mode(i.try_into().map_err(describe)?),
            RenderBarrier => {
                // The runtime synchronizes the entire render encoder, covering
                // any subset of buffers, textures and render targets.
                if !(1..=7).contains(&a[0]) || !(1..=3).contains(&a[1]) || !(1..=3).contains(&a[2]) {
                    return Err("invalid render barrier scope or stages".into());
                }
                g.memory_barrier()
            }
            StencilReference => {
                g.set_stencil_front_back_reference_value(r.n(0)?, r.n(1)?);
                Ok(())
            }
            DepthBias => {
                g.set_depth_bias(f[0] as f32, f[1] as f32, f[2] as f32);
                Ok(())
            }
            UseRender => g.set_render_pipeline_state(resource!(Render, r.a)),
            VertexBuffer => g.set_vertex_buffer(maybe!(Buffer), a[0], i),
            VertexBufferStride => {
                g.set_vertex_buffer_with_attribute_stride(maybe!(Buffer), a[0], a[1], i)
            }
            VertexOffsetStride => g.set_vertex_buffer_offset_with_attribute_stride(a[0], a[1], i),
            VertexBytesStride => g.set_vertex_bytes_with_attribute_stride(r.bytes()?, a[1], i),
            FragmentBuffer => g.set_fragment_buffer(maybe!(Buffer), a[0], i),
            VertexOffset => g.set_vertex_buffer_offset(a[0], i),
            FragmentOffset => g.set_fragment_buffer_offset(a[0], i),
            VertexTexture => g.set_vertex_texture(maybe!(Texture), i),
            FragmentTexture => g.set_fragment_texture(maybe!(Texture), i),
            VertexSampler => g.set_vertex_sampler_state(maybe!(Sampler), i),
            FragmentSampler => g.set_fragment_sampler_state(maybe!(Sampler), i),
            VertexBytes => g.set_vertex_bytes(r.bytes()?, i),
            FragmentBytes => g.set_fragment_bytes(r.bytes()?, i),
            Viewports => {
                let views = r.raster_array(|bits: [u64; 6]| {
                    let [origin_x, origin_y, width, height, znear, zfar] = bits.map(f64::from_bits);
                    rt::Viewport { origin_x, origin_y, width, height, znear, zfar }
                })?;
                g.set_viewports(&views)
            }
            Scissors => {
                let rects = r.raster_array(|[x, y, width, height]| rt::ScissorRect {
                    x, y, width, height,
                })?;
                g.set_scissor_rects(&rects)
            }
            Viewport => g.set_viewport(rt::Viewport {
                origin_x: f[0],
                origin_y: f[1],
                width: f[2],
                height: f[3],
                znear: f[4],
                zfar: f[5],
            }),
            Scissor => {
                g.set_scissor_rect(rt::ScissorRect {
                    x: a[0],
                    y: a[1],
                    width: a[2],
                    height: a[3],
                });
                Ok(())
            }
            Cull => {
                g.set_cull_mode(i.try_into().map_err(describe)?);
                Ok(())
            }
            Winding => {
                g.set_front_facing_winding(i.try_into().map_err(describe)?);
                Ok(())
            }
            Draw => g.draw_primitives(
                i.try_into().map_err(describe)?,
                r.n(0)?,
                r.n(1)?,
                r.n(2)?,
                r.n(3)?,
            ),
            DrawIndirect => g.draw_primitives_indirect(
                i.try_into().map_err(describe)?,
                resource!(Buffer, r.a),
                a[0],
            ),
            DrawIndexedIndirect => g.draw_indexed_primitives_indirect(
                i.try_into().map_err(describe)?,
                rt::IndexBuffer {
                    buffer: resource!(Buffer, r.a),
                    offset: a[1],
                    index_type: r.n(0)?.try_into().map_err(describe)?,
                },
                resource!(Buffer, r.b),
                a[2],
            ),
            DrawIndexed => g.draw_indexed_primitives(
                i.try_into().map_err(describe)?,
                r.n(0)?,
                rt::IndexBuffer {
                    buffer: resource!(Buffer, r.a),
                    offset: a[2],
                    index_type: r.n(1)?.try_into().map_err(describe)?,
                },
                r.n(3)?,
                r.n(4)? as i32,
                r.n(5)?,
            ),
            _ => return Err("wrong command in render encoder".into()),
        },
    }
    .map_err(describe)
}

#[cfg(feature = "multi-draw")]
mod ranges;

#[no_mangle]
pub unsafe extern "C" fn rm_record(queue: H, records: *const Record, count: usize) -> *mut Handle {
    rm_record_profiled(queue, records, count, ptr::null_mut())
}

#[no_mangle]
pub unsafe extern "C" fn rm_record_profiled(
    queue: H,
    records: *const Record,
    count: usize,
    profile: *mut [u64; 2],
) -> *mut Handle {
    record_impl(queue, records, count, ptr::null(), profile)
}

/// Each length includes its head record. Only ordinary indirect draws may
/// repeat. The caller owns all handles, the record array and the parallel
/// length array until this synchronous call returns.
#[no_mangle]
pub unsafe extern "C" fn rm_record_runs(
    queue: H,
    records: *const Record,
    count: usize,
    lengths: *const u32,
    profile: *mut [u64; 2],
) -> *mut Handle {
    if count != 0 && lengths.is_null() {
        return ffi(ptr::null_mut(), || Err("missing run lengths".into()));
    }
    record_impl(queue, records, count, lengths, profile)
}

fn indirect_layout(indexed: bool) -> (usize, u64) {
    if indexed {
        (2, 20)
    } else {
        (0, 16)
    }
}

const MAX_RUN_RECORDS: usize = 65536;

fn validate_runs(records: &[Record], lengths: &[u32]) -> Result<()> {
    let mut ordinal = 0usize;
    for (r, &n) in records.iter().zip(lengths) {
        if n == 0 || n as usize > MAX_RUN_RECORDS - ordinal {
            return Err(format!("command {ordinal}: invalid run length"));
        }
        if n > 1 {
            let indexed = r.op == Op::DrawIndexedIndirect as u32;
            if !indexed && r.op != Op::DrawIndirect as u32 {
                return Err(format!("command {ordinal}: only indirect draws can repeat"));
            }
            let (field, step) = indirect_layout(indexed);
            let first = r.args[field];
            if first.checked_add(u64::from(n - 1) * step).is_none() {
                let bad = ordinal + ((u64::MAX - first) / step + 1) as usize;
                return Err(format!("command {bad}: indirect offset overflow"));
            }
        }
        ordinal += n as usize;
    }
    Ok(())
}

#[cfg(test)]
mod run_tests {
    use super::*;

    fn row(op: Op) -> Record {
        Record {
            op: op as u32,
            slot: 0,
            a: ptr::null(),
            b: ptr::null(),
            args: [0; 12],
            floats: [0.0; 6],
            data: ptr::null(),
            len: 0,
        }
    }

    #[test]
    fn limit_is_on_logical_commands_and_only_draws_repeat() {
        let clear = row(Op::Render);
        let draw = row(Op::DrawIndexedIndirect);
        assert!(validate_runs(&[clear, draw], &[1, 65535]).is_ok());
        for counts in [[1, 65536], [1, 0], [2, 1], [0, 7], [1, u32::MAX]] {
            assert!(validate_runs(&[clear, draw], &counts).is_err());
        }
    }

    #[test]
    fn offset_overflow_identifies_first_bad_draw_in_the_full_stream() {
        for (op, field, step) in [(Op::DrawIndirect, 0, 16), (Op::DrawIndexedIndirect, 2, 20)] {
            let mut head = row(op);
            head.args[field] = u64::MAX - 4 * step;
            let records = [row(op), row(Op::End), head];
            assert!(validate_runs(&records, &[100, 1, 5]).is_ok());
            assert_eq!(
                validate_runs(&records, &[100, 1, 6]).unwrap_err(),
                "command 106: indirect offset overflow"
            );
        }
    }
}

unsafe fn record_impl(
    queue: H,
    records: *const Record,
    count: usize,
    lengths: *const u32,
    profile: *mut [u64; 2],
) -> *mut Handle {
    ffi(ptr::null_mut(), || {
        #[cfg(feature = "multi-draw")]
        let mut spans = ranges::Spans::default();
        let q = get(queue)?;
        let Object::Queue(queue) = &q.obj else {
            return Err("queue required".into());
        };
        let cb = queue.command_buffer().map_err(describe)?;
        #[cfg(feature = "gpu-profile")]
        if GPU_PROFILE.get() && !cb.enable_gpu_trace().map_err(describe)? {
            return Err("could not enable GPU timestamps".into());
        }
        let mut active = Active::None;
        if count != 0 {
            if records.is_null() || count > isize::MAX as usize / std::mem::size_of::<Record>() {
                return Err("invalid record array".into());
            }
            if !lengths.is_null() && count > MAX_RUN_RECORDS {
                return Err("too many run records".into());
            }
            let records = std::slice::from_raw_parts(records, count);
            let runs = if lengths.is_null() {
                None
            } else {
                let lengths = std::slice::from_raw_parts(lengths, count);
                validate_runs(records, lengths)?;
                Some(lengths)
            };
            let mut extra = 0;
            let mut begin = 0;
            let mut next = 0;
            while next < records.len() {
                let i = next;
                next += 1;
                let r = &records[i];
                let ordinal = i + extra;
                let repeated = runs.map_or(1, |ns| ns[i] as usize);
                // Seven extra colors, ten resolves, one area and one visibility buffer.
                const MAX_PREFIX: usize = 19;
                if r.op == Op::RenderVisibilityBuffer as u32 {
                    active.idle()?;
                    if i - begin >= MAX_PREFIX || r.a.is_null() {
                        return Err(format!("command {ordinal}: invalid visibility buffer"));
                    }
                    continue;
                }
                if r.op == Op::RenderExtent as u32 || r.op == Op::RenderLayeredExtent as u32 {
                    active.idle()?;
                    if i - begin >= MAX_PREFIX {
                        return Err(format!("command {ordinal}: invalid render extent prefix"));
                    }
                    continue;
                }
                if r.op == Op::RenderResolve as u32 {
                    active.idle()?;
                    if r.slot > 9 || r.a.is_null() || i - begin >= MAX_PREFIX {
                        return Err(format!("command {ordinal}: invalid resolve attachment"));
                    }
                    continue;
                }
                if r.op == Op::RenderColor as u32 {
                    active.idle()?;
                    if !(1..=7).contains(&r.slot) || r.a.is_null() || i - begin >= MAX_PREFIX {
                        return Err(format!("command {ordinal}: invalid extra color attachment"));
                    }
                    continue;
                }
                if begin != i && r.op != Op::Render as u32 {
                    return Err(format!(
                        "command {ordinal}: expected Render after attachment records"
                    ));
                }
                record(q, &cb, &mut active, r, &records[begin..i])
                    .map_err(|e| format!("command {ordinal} (opcode {}): {e}", r.op))?;
                #[cfg(feature = "multi-draw")]
                let repeated = if r.op == Op::DrawIndexedIndirect as u32
                    || r.op == Op::DrawIndirect as u32
                {
                    let indexed = r.op == Op::DrawIndexedIndirect as u32;
                    let (physical, logical) =
                        ranges::dense_prefix(&records[i..], runs.map(|ns| &ns[i..]), indexed);
                    next = i + physical;
                    logical
                } else {
                    repeated
                };
                if repeated > 1 {
                    #[cfg(feature = "multi-draw")]
                    let first = spans.after_head(q, &mut active, r, ordinal, repeated)?;
                    #[cfg(not(feature = "multi-draw"))]
                    let first = 1;
                    let (field, step) = indirect_layout(r.op == Op::DrawIndexedIndirect as u32);
                    let mut copy = *r;
                    for j in first..repeated {
                        copy.args[field] = r.args[field] + step * j as u64;
                        record(q, &cb, &mut active, &copy, &[]).map_err(|e| {
                            format!("command {} (opcode {}): {e}", ordinal + j, r.op)
                        })?;
                    }
                    extra += repeated - (next - i);
                }
                begin = next;
            }
            if begin != records.len() {
                return Err("missing Render after attachment records".into());
            }
        }
        active.idle()?;
        if !profile.is_null() {
            #[cfg(feature = "multi-draw")]
            let result = [spans.draws, spans.calls];
            #[cfg(not(feature = "multi-draw"))]
            let result = [0; 2];
            profile.write(result);
        }
        Ok(pack(&q.ctx, Object::Command(cb)))
    })
}

type Done = unsafe extern "C" fn(*mut c_void);
#[cfg(feature = "gpu-profile")]
thread_local! {
    static GPU_PROFILE: std::cell::Cell<bool> = const { std::cell::Cell::new(false) };
}

/// Diagnostic builds only. Apply to recordings made on the calling thread.
#[cfg(feature = "gpu-profile")]
#[no_mangle]
pub extern "C" fn rm_gpu_profile(enabled: bool) {
    GPU_PROFILE.set(enabled)
}

/// Rows are (kind, content, nanoseconds). Negative means data unavailable.
#[cfg(feature = "gpu-profile")]
#[no_mangle]
pub unsafe extern "C" fn rm_gpu_trace(h: H, out: *mut [u64; 3], capacity: usize) -> i32 {
    ffi(-1, || {
        let Object::Command(c) = &get(h)?.obj else {
            return Err("command buffer required".into());
        };
        let rows = c.gpu_trace().ok_or("missing GPU timestamps")?;
        if out.is_null() || capacity < rows.len() {
            return Err("missing or short GPU profile output".into());
        }
        ptr::copy_nonoverlapping(rows.as_ptr(), out, rows.len());
        Ok(rows.len() as i32)
    })
}

#[no_mangle]
pub unsafe extern "C" fn rm_commit(h: H, callback: Done, user: *mut c_void) -> bool {
    commit(h, Some((callback, user as usize)))
}

/// Queue the same work without attaching a host notification. The caller
/// still owns the command and observes completion through rm_wait/status.
#[no_mangle]
pub unsafe extern "C" fn rm_commit_unobserved(h: H) -> bool {
    commit(h, None)
}

unsafe fn commit(h: H, notify: Option<(Done, usize)>) -> bool {
    ffi(false, || {
        let Object::Command(c) = &get(h)?.obj else {
            return Err("command buffer required".into());
        };
        if let Some((callback, arg)) = notify {
            c.add_completed_handler(move |_| callback(arg as *mut c_void))
                .map_err(describe)?;
        }
        c.commit().map_err(describe)?;
        Ok(true)
    })
}
#[no_mangle]
pub unsafe extern "C" fn rm_status(h: H) -> u32 {
    ffi(5, || {
        use rt::CommandBufferStatus::*;
        let Object::Command(c) = &get(h)?.obj else {
            return Err("command buffer required".into());
        };
        Ok(match c.status() {
            NotEnqueued => 0,
            Enqueued => 1,
            Committed => 2,
            Scheduled => 3,
            Completed => 4,
            Error => 5,
        })
    })
}
#[no_mangle]
pub unsafe extern "C" fn rm_command_times(h: H, out: *mut [u64; 4]) -> bool {
    ffi(false, || {
        let Object::Command(c) = &get(h)?.obj else {
            return Err("command buffer required".into());
        };
        // These are nanoseconds on the runtime's host clock. Read the end
        // before the start so a concurrent completion cannot yield (0, end).
        let gpu_end = c.gpu_end_time();
        let gpu_start = if gpu_end == 0 { 0 } else { c.gpu_start_time() };
        let kernel_end = c.kernel_end_time();
        let kernel_start = if kernel_end == 0 {
            0
        } else {
            c.kernel_start_time()
        };
        *out.as_mut().ok_or("missing command times")? =
            [kernel_start, kernel_end, gpu_start, gpu_end];
        Ok(true)
    })
}
#[no_mangle]
pub unsafe extern "C" fn rm_wait(h: H, scheduled: bool) -> bool {
    ffi(false, || {
        let Object::Command(c) = &get(h)?.obj else {
            return Err("command buffer required".into());
        };
        if scheduled {
            c.wait_until_scheduled()
        } else {
            c.wait_until_completed()
        }
        .map_err(describe)?;
        if let Some(e) = c.error() {
            return Err(describe(e));
        }
        Ok(true)
    })
}
