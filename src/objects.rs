use crate::{describe, ffi, Result};
use rt::{IndexClass, MemoryClass};
use std::{
    ffi::{c_char, CStr, CString},
    ptr,
    sync::{Arc, Mutex},
};
use translator::{metal, pipeline as pipe};

/// Keep indices live for as long as their object can be reached from a GPU submission.
struct Pool(Mutex<Vec<u32>>);
impl Pool {
    fn new(dev: &rt::Device, class: IndexClass) -> Result<Arc<Self>> {
        let r = class.range();
        dev.grant_indices(class, r.start, r.end - r.start)
            .map_err(describe)?;
        Ok(Arc::new(Self(Mutex::new(r.rev().collect()))))
    }
    fn take(self: &Arc<Self>, n: usize) -> Option<Lease> {
        let mut ids = self.0.lock().unwrap_or_else(|p| p.into_inner());
        if n > ids.len() {
            return None;
        }
        let start = ids.len() - n;
        Some(Lease {
            pool: self.clone(),
            ids: ids.split_off(start),
        })
    }
}
struct Lease {
    pool: Arc<Pool>,
    ids: Vec<u32>,
}
impl Drop for Lease {
    fn drop(&mut self) {
        self.pool
            .0
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .append(&mut self.ids)
    }
}

pub(crate) struct Context {
    pub dev: rt::Device,
    #[cfg(windows)]
    pub instance: rt::Instance,
    name: CString,
    device_type: u32,
    vendor_id: u32,
    device_id: u32,
    compute_limits: [u32; 5],
    cube_and_quad: bool,
    bc_textures: bool,
    simd32_compute: bool,
    samplers: Arc<Pool>,
    textures: Arc<Pool>,
}
impl Context {
    fn new(index: i32) -> Result<Self> {
        let api = rt::Instance::new(&[
            #[cfg(windows)]
            ash::khr::win32_surface::NAME,
        ]).map_err(describe)?;
        let mut failures = Vec::new();
        for (i, gpu) in api
            .physical_devices()
            .map_err(describe)?
            .into_iter()
            .enumerate()
        {
            if index >= 0 && index as usize != i {
                continue;
            }
            let props = unsafe { api.raw().1.get_physical_device_properties(gpu.raw()) };
            let name = unsafe { CStr::from_ptr(props.device_name.as_ptr()) }.to_owned();
            // VK_PHYSICAL_DEVICE_TYPE_CPU
            if props.device_type.as_raw() == 4 {
                failures.push(format!("{name:?}: CPU device excluded"));
                continue;
            }
            let mut options = rt::DeviceOptions::default();
            options.stage_memory_ceiling = crate::stages::STAGE_BYTES;
            options.pipeline_cache_dir = std::env::var_os("RM_PIPELINE_CACHE")
                .filter(|s| !s.is_empty())
                .map(Into::into);
            let dev = match rt::Device::new(&gpu, options) {
                Ok(d) => d,
                Err(e) => {
                    failures.push(format!("{name:?}: {e:?}"));
                    continue;
                }
            };
            // An opt-in guest family profile needs cube arrays and quad
            // permutations in both fragment and compute shaders. Check the
            // selected device (the runtime also requires imageCubeArray).
            let mut subgroup = ash::vk::PhysicalDeviceSubgroupProperties::default();
            let mut sizes = ash::vk::PhysicalDeviceSubgroupSizeControlProperties::default();
            let mut extended = ash::vk::PhysicalDeviceProperties2::default()
                .push_next(&mut subgroup)
                .push_next(&mut sizes);
            unsafe { api.raw().1.get_physical_device_properties2(gpu.raw(), &mut extended) };
            let mut v12 = ash::vk::PhysicalDeviceVulkan12Features::default();
            let mut v13 = ash::vk::PhysicalDeviceVulkan13Features::default();
            let mut full = ash::vk::PhysicalDeviceFeatures2::default()
                .push_next(&mut v12)
                .push_next(&mut v13);
            unsafe { api.raw().1.get_physical_device_features2(gpu.raw(), &mut full) };
            let features = full.features;
            // Only expose the opt-in reduction profile on fixed-width hardware.
            // A default width of 32 alone does not guarantee that every compiled
            // kernel uses 32 lanes. Do not claim matrix or bfloat support.
            use ash::vk::SubgroupFeatureFlags as Ops;
            let simd32_compute = subgroup.subgroup_size == 32
                && sizes.min_subgroup_size == 32
                && sizes.max_subgroup_size == 32
                && subgroup.supported_stages.contains(ash::vk::ShaderStageFlags::COMPUTE)
                && subgroup.supported_operations.contains(
                    Ops::BASIC | Ops::VOTE | Ops::ARITHMETIC | Ops::BALLOT | Ops::SHUFFLE | Ops::SHUFFLE_RELATIVE,
                )
                && v12.shader_subgroup_extended_types != 0
                && v12.shader_float16 != 0
                && v12.shader_int8 != 0
                && v13.compute_full_subgroups != 0
                && v13.subgroup_size_control != 0;
            let cube_and_quad = features.image_cube_array != 0
                && props.limits.max_image_dimension_cube >= 8192
                && props.limits.max_image_array_layers >= 2048
                && subgroup.supported_stages.contains(
                    ash::vk::ShaderStageFlags::COMPUTE | ash::vk::ShaderStageFlags::FRAGMENT,
                )
                && subgroup.supported_operations.contains(ash::vk::SubgroupFeatureFlags::QUAD);
            return Ok(Self {
                cube_and_quad,
                bc_textures: features.texture_compression_bc != 0,
                simd32_compute,
                device_type: props.device_type.as_raw() as u32,
                vendor_id: props.vendor_id,
                device_id: props.device_id,
                compute_limits: [
                    props.limits.max_compute_work_group_size[0],
                    props.limits.max_compute_work_group_size[1],
                    props.limits.max_compute_work_group_size[2],
                    props.limits.max_compute_shared_memory_size,
                    props.limits.max_compute_work_group_invocations,
                ],
                samplers: Pool::new(&dev, IndexClass::Sampler)?,
                textures: Pool::new(&dev, IndexClass::Texture)?,
                dev,
                #[cfg(windows)]
                instance: api,
                name,
            });
        }
        Err(format!(
            "No compatible Vulkan GPU (index {index}): {}",
            failures.join(", ")
        ))
    }
}
pub(crate) enum Object {
    Device,
    Queue(rt::CommandQueue),
    Library(rt::Library),
    Function(Box<rt::FunctionDescriptor>),
    Buffer(rt::Buffer, rt::Block),
    Heap(rt::Block, u64, bool),
    Texture(rt::Texture, Option<Box<crate::managed::Managed>>),
    Sampler(rt::SamplerState),
    Compute(rt::ComputePipelineState),
    Render(rt::RenderPipelineState),
    Command(rt::CommandBuffer),
    Fence(rt::Fence),
    Event(rt::Event),
    SharedEvent(rt::SharedEvent),
}
pub struct Handle {
    pub(crate) obj: Object,
    _heap: Option<rt::Block>,
    _lease: Option<Lease>,
    pub(crate) ctx: Arc<Context>,
}
pub(crate) type H = *const Handle;
pub(crate) fn pack(ctx: &Arc<Context>, obj: Object) -> *mut Handle {
    with_lease(ctx, obj, None)
}
fn with_lease(ctx: &Arc<Context>, obj: Object, lease: Option<Lease>) -> *mut Handle {
    Box::into_raw(Box::new(Handle {
        obj,
        ctx: ctx.clone(),
        _heap: None,
        _lease: lease,
    }))
}
pub(crate) unsafe fn get<'a>(p: H) -> Result<&'a Handle> {
    p.as_ref().ok_or_else(|| "missing Metal object".into())
}
impl Handle {
    pub(crate) fn peer(&self, p: H) -> Result<&Object> {
        let h = unsafe { get(p)? };
        if !Arc::ptr_eq(&h.ctx, &self.ctx) {
            return Err("objects belong to different devices".into());
        }
        Ok(&h.obj)
    }
    pub(crate) fn stage(&self, p: H) -> Result<rt::StageSource> {
        let Object::Function(f) = self.peer(p)? else {
            return Err("function required".into());
        };
        Ok(rt::StageSource::Function((**f).clone()))
    }
}

#[no_mangle]
pub extern "C" fn rm_device(index: i32) -> *mut Handle {
    ffi(ptr::null_mut(), || {
        Ok(pack(&Arc::new(Context::new(index)?), Object::Device))
    })
}
#[no_mangle]
pub unsafe extern "C" fn rm_name(h: H) -> *const c_char {
    ffi(ptr::null(), || Ok(get(h)?.ctx.name.as_ptr()))
}
#[no_mangle]
pub unsafe extern "C" fn rm_device_type(h: H) -> u32 {
    ffi(0, || Ok(get(h)?.ctx.device_type))
}
#[no_mangle]
pub unsafe extern "C" fn rm_device_vendor_id(h: H) -> u32 {
    ffi(0, || Ok(get(h)?.ctx.vendor_id))
}
#[no_mangle]
pub unsafe extern "C" fn rm_device_product_id(h: H) -> u32 {
    ffi(0, || Ok(get(h)?.ctx.device_id))
}
#[no_mangle]
pub unsafe extern "C" fn rm_supports_texture_sample_count(h: H, count: u32) -> bool {
    ffi(false, || Ok(get(h)?.ctx.dev.supports_texture_sample_count(count)))
}
#[no_mangle]
pub unsafe extern "C" fn rm_device_bc_textures(h: H) -> bool {
    ffi(false, || Ok(get(h)?.ctx.bc_textures))
}
#[no_mangle]
pub unsafe extern "C" fn rm_device_cube_and_quad(h: H) -> bool {
    ffi(false, || Ok(get(h)?.ctx.cube_and_quad))
}
#[no_mangle]
pub unsafe extern "C" fn rm_device_mac_graphics(h: H) -> bool {
    ffi(false, || {
        let ctx = &get(h)?.ctx;
        // The pinned runtime enables this extension only when the associated
        // fragmentShaderBarycentric feature is supported and enabled too.
        Ok(ctx.cube_and_quad
            && ctx.dev.argument_buffers_support() == translator::metal::ArgumentBuffersTier::Tier2
            && ctx.dev.extensions().iter().any(|name| {
                name.as_c_str() == ash::khr::fragment_shader_barycentric::NAME
            }))
    })
}
#[no_mangle]
pub unsafe extern "C" fn rm_device_simd32_compute(h: H) -> bool {
    ffi(false, || Ok(get(h)?.ctx.simd32_compute))
}
#[no_mangle]
pub unsafe extern "C" fn rm_device_compute_limit(h: H, which: u32) -> u32 {
    ffi(0, || {
        get(h)?.ctx.compute_limits.get(which as usize).copied()
            .ok_or_else(|| "unknown device compute limit".into())
    })
}
#[no_mangle]
pub unsafe extern "C" fn rm_object(h: H, kind: u32, n: u32) -> *mut Handle {
    ffi(ptr::null_mut(), || {
        let h = get(h)?;
        let d = &h.ctx.dev;
        let obj = match kind {
            1 => Object::Queue(d.new_command_queue(n).map_err(describe)?),
            2 => Object::Fence(d.new_fence()),
            3 => Object::Event(d.new_event().map_err(describe)?),
            4 => Object::SharedEvent(d.new_shared_event().map_err(describe)?),
            _ => return Err("unknown object kind".into()),
        };
        Ok(pack(&h.ctx, obj))
    })
}
unsafe fn shared_event<'a>(h: H) -> Result<&'a rt::SharedEvent> {
    match &get(h)?.obj {
        Object::SharedEvent(event) => Ok(event),
        _ => Err("expected a shared event".into()),
    }
}
#[no_mangle]
pub unsafe extern "C" fn rm_shared_event_value(h: H, value: *mut u64) -> bool {
    ffi(false, || {
        let out = value.as_mut().ok_or("missing shared event value")?;
        *out = shared_event(h)?.signaled_value();
        Ok(true)
    })
}
#[no_mangle]
pub unsafe extern "C" fn rm_shared_event_signal(h: H, value: u64) -> bool {
    ffi(false, || {
        shared_event(h)?.set_signaled_value(value);
        Ok(true)
    })
}
#[no_mangle]
pub unsafe extern "C" fn rm_shared_event_wait(h: H, value: u64, timeout_ms: u64) -> i32 {
    ffi(-1, || {
        let timeout = std::time::Duration::from_millis(timeout_ms);
        let reached = shared_event(h)?
            .wait_until_signaled_value(value, timeout)
            .map_err(describe)?;
        Ok(i32::from(reached))
    })
}
#[no_mangle]
pub unsafe extern "C" fn rm_buffer(
    h: H,
    len: u64,
    storage: u32,
    initial: *const u8,
) -> *mut Handle {
    ffi(ptr::null_mut(), || {
        let h = get(h)?;
        let class = match storage {
            0 => MemoryClass::Shared,
            2 if initial.is_null() => MemoryClass::Private,
            _ => return Err("use Shared or upload to Private through a blit encoder".into()),
        };
        if len == 0 || len > rt::MAX_BUFFER_LENGTH || len > isize::MAX as u64 {
            return Err("invalid buffer length".into());
        }
        let block = h.ctx.dev.take_block(class, len).map_err(describe)?;
        let b = h
            .ctx
            .dev
            .new_buffer(block.id, 0, len, initial.is_null().then_some(0))
            .map_err(describe)?;
        if !initial.is_null() {
            let dst = b.contents().ok_or("buffer is not CPU-visible")?;
            ptr::copy_nonoverlapping(initial, dst.as_ptr(), len as usize)
        }
        Ok(pack(&h.ctx, Object::Buffer(b, block)))
    })
}
#[no_mangle]
pub unsafe extern "C" fn rm_buffer_device_local(h: H) -> bool {
    ffi(false, || match &get(h)?.obj {
        Object::Buffer(_, block) => Ok(block.device_local),
        _ => Err("buffer required".into()),
    })
}
#[no_mangle]
pub unsafe extern "C" fn rm_device_unified_memory(h: H) -> bool {
    ffi(false, || Ok(get(h)?.ctx.dev.has_unified_memory()))
}
#[no_mangle]
pub unsafe extern "C" fn rm_contents(h: H) -> *mut u8 {
    ffi(ptr::null_mut(), || match &get(h)?.obj {
        Object::Buffer(b, block) => {
            // The claim must stay live with its view until the last recorded use retires.
            debug_assert_eq!(b.block(), block.id);
            Ok(b.contents().map_or(ptr::null_mut(), |p| p.as_ptr()))
        }
        _ => Err("buffer required".into()),
    })
}
#[no_mangle]
pub unsafe extern "C" fn rm_library(h: H, input: *const u8, size: usize, kind: u32) -> *mut Handle {
    ffi(ptr::null_mut(), || {
        let h = get(h)?;
        if input.is_null() || size == 0 || size > isize::MAX as usize {
            return Err("empty or invalid shader library".into());
        }
        let data = std::slice::from_raw_parts(input, size);
        let binary;
        let bytes = match kind {
            0 => data,
            1 | 2 => {
                binary = crate::compiler::compile(data, kind == 1)?;
                &binary
            }
            _ => return Err("unknown library input".into()),
        };
        Ok(pack(
            &h.ctx,
            Object::Library(rt::Library::parse(bytes).map_err(describe)?),
        ))
    })
}
#[no_mangle]
pub unsafe extern "C" fn rm_function(h: H, name: *const c_char) -> *mut Handle {
    ffi(ptr::null_mut(), || {
        let h = get(h)?;
        let Object::Library(lib) = &h.obj else {
            return Err("library required".into());
        };
        if name.is_null() {
            return Err("null function name".into());
        }
        Ok(pack(
            &h.ctx,
            Object::Function(Box::new(rt::FunctionDescriptor::new(
                lib.function(CStr::from_ptr(name).to_str().map_err(describe)?)
                    .map_err(describe)?,
            ))),
        ))
    })
}

// RMGraphics and RMColorAttachment share these first eight uint32_t fields.
#[repr(C)]
struct ColorSettings {
    pixel: u32,
    blend: u32,
    src_rgb: u32,
    dst_rgb: u32,
    op_rgb: u32,
    src_a: u32,
    dst_a: u32,
    op_a: u32,
}
#[repr(C)]
pub struct ColorAttachment {
    settings: ColorSettings,
    mask: u32,
}
#[repr(C)]
pub struct Graphics {
    color: ColorSettings,
    attr: [[u32; 3]; 31],
    layout: [[u32; 3]; 31],
}
const _: () = assert!(std::mem::size_of::<ColorAttachment>() == 36);
const _: () = assert!(std::mem::size_of::<Graphics>() == 776);
impl ColorSettings {
    fn descriptor(&self, mask: u32) -> Result<Option<rt::ColorAttachmentDescriptor>> {
        use metal::ColorWriteMask as Mask;
        if mask > 15 {
            return Err("invalid color write mask".into());
        }
        // Preserve absent slots so fragment output indices remain stable.
        if self.pixel == 0 {
            return Ok(None);
        }
        let mut c = rt::ColorAttachmentDescriptor::new(
            rt::PixelFormat::try_from(self.pixel).map_err(describe)?,
        );
        c.blending_enabled = self.blend != 0;
        c.source_rgb_blend_factor = self.src_rgb.try_into().map_err(describe)?;
        c.destination_rgb_blend_factor = self.dst_rgb.try_into().map_err(describe)?;
        c.rgb_blend_operation = self.op_rgb.try_into().map_err(describe)?;
        c.source_alpha_blend_factor = self.src_a.try_into().map_err(describe)?;
        c.destination_alpha_blend_factor = self.dst_a.try_into().map_err(describe)?;
        c.alpha_blend_operation = self.op_a.try_into().map_err(describe)?;
        // MTLColorWriteMask orders red through alpha from bit 3 to 0.
        c.write_mask = Mask::NONE;
        for (bit, component) in [
            (8, Mask::RED), (4, Mask::GREEN), (2, Mask::BLUE), (1, Mask::ALPHA),
        ] {
            if mask & bit != 0 {
                c.write_mask = c.write_mask.union(component);
            }
        }
        Ok(Some(c))
    }
}
impl Graphics {
    /// Reflection must see the same specialized functions and vertex layouts as compilation.
    pub(crate) fn render_stages(
        &self,
        device: &Handle,
        vertex: H,
        fragment: H,
    ) -> Result<rt::RenderPipelineDescriptor> {
        let mut desc = rt::RenderPipelineDescriptor::new(device.stage(vertex)?);
        if !fragment.is_null() {
            desc.fragment = Some(device.stage(fragment)?);
        }
        let mut v = rt::VertexDescriptor::new();
        for (i, &[format, off, binding]) in self.attr.iter().enumerate() {
            if format != 0 {
                v.attributes.insert(
                    i as u32,
                    pipe::VertexAttributeDescriptor::new(
                        metal::VertexFormat::try_from(format).map_err(describe)?,
                        off,
                        binding,
                    ),
                );
            }
        }
        for (i, &[stride, step, rate]) in self.layout.iter().enumerate() {
            if stride != 0 {
                let mut l =
                    pipe::VertexBufferLayoutDescriptor::new((stride != u32::MAX).then_some(stride));
                l.step_function = step.try_into().map_err(describe)?;
                l.step_rate = rate;
                v.layouts.insert(i as u32, l);
            }
        }
        if !v.attributes.is_empty() || !v.layouts.is_empty() {
            desc.vertex_descriptor = Some(v);
        }
        Ok(desc)
    }
}

#[no_mangle]
pub unsafe extern "C" fn rm_pipeline(
    h: H,
    first: H,
    fragment: H,
    graphics: *const Graphics,
) -> *mut Handle {
    rm_pipeline_depth(h, first, fragment, graphics, 0)
}
#[no_mangle]
pub unsafe extern "C" fn rm_pipeline_depth(
    h: H, first: H, fragment: H, graphics: *const Graphics, depth: u32,
) -> *mut Handle {
    rm_pipeline_attachments(h, first, fragment, graphics, depth, 0)
}
#[no_mangle]
pub unsafe extern "C" fn rm_pipeline_attachments(
    h: H, first: H, fragment: H, graphics: *const Graphics, depth: u32, stencil: u32,
) -> *mut Handle {
    rm_pipeline_raster(h, first, fragment, graphics, depth, stencil, 1, 0)
}

// Keep RMGraphics and the original entry points ABI-compatible. The new
// options describe the pipeline. Texture and pass validation is separate.
#[no_mangle]
pub unsafe extern "C" fn rm_pipeline_raster(
    h: H, first: H, fragment: H, graphics: *const Graphics, depth: u32, stencil: u32,
    samples: u32, flags: u32,
) -> *mut Handle {
    rm_pipeline_color_mask(h, first, fragment, graphics, depth, stencil, samples, flags, 15)
}

#[no_mangle]
pub unsafe extern "C" fn rm_pipeline_color_mask(
    h: H, first: H, fragment: H, graphics: *const Graphics, depth: u32, stencil: u32,
    samples: u32, flags: u32, mask: u32,
) -> *mut Handle {
    pipeline(h, first, fragment, graphics, depth, stencil, samples, flags, mask, None, None)
}

// colors points to all eight slots, including slot 0. Only the vertex layout
// is taken from graphics when the attachment array is supplied.
#[no_mangle]
pub unsafe extern "C" fn rm_pipeline_mrt(
    h: H, first: H, fragment: H, graphics: *const Graphics, depth: u32, stencil: u32,
    samples: u32, flags: u32, colors: *const ColorAttachment,
) -> *mut Handle {
    if graphics.is_null() || colors.is_null() {
        return ffi(ptr::null_mut(), || Err("missing MRT pipeline descriptor".into()));
    }
    let slots = &*colors.cast::<[ColorAttachment; 8]>();
    pipeline(h, first, fragment, graphics, depth, stencil, samples, flags, 15, Some(slots), None)
}

#[derive(Clone, Copy)]
struct ComputeOptions {
    maximum: u32,
    multiple: bool,
    required: [u32; 3],
}

#[no_mangle]
pub unsafe extern "C" fn rm_pipeline_compute(
    h: H, kernel: H, maximum: u32, multiple: bool, x: u32, y: u32, z: u32,
) -> *mut Handle {
    let options = ComputeOptions { maximum, multiple, required: [x, y, z] };
    pipeline(h, kernel, ptr::null(), ptr::null(), 0, 0, 1, 0, 15, None, Some(options))
}

unsafe fn pipeline(
    h: H, first: H, fragment: H, graphics: *const Graphics, depth: u32, stencil: u32,
    samples: u32, flags: u32, mask: u32, colors: Option<&[ColorAttachment; 8]>,
    compute: Option<ComputeOptions>,
) -> *mut Handle {
    ffi(ptr::null_mut(), || {
        if mask > 15 || (graphics.is_null() && mask != 15) {
            return Err("invalid color write mask".into());
        }
        if flags & !15 != 0 || !matches!(samples, 1 | 2 | 4 | 8 | 16 | 32 | 64) {
            return Err("invalid raster pipeline options".into());
        }
        if graphics.is_null() && (flags != 0 || samples != 1) {
            return Err("raster options on compute pipeline".into());
        }
        let h = get(h)?;
        let mut lease = None;
        let mut give = |samplers: &[rt::NumberedSampler]| -> std::result::Result<Vec<u32>, rt::Error> {
            // A stage cache miss can require another make with the same sampler slots.
            drop(lease.take());
            let Some(slots) = h.ctx.samplers.take(samplers.len()) else {
                // An empty result for a nonempty request is a typed SamplerIds refusal.
                return Ok(Vec::new());
            };
            let ids = slots.ids.clone();
            lease = Some(slots);
            Ok(ids)
        };
        let obj = if let Some(g) = graphics.as_ref() {
            let mut desc = g.render_stages(h, first, fragment)?;
            desc.raster_sample_count = samples;
            desc.rasterization_enabled = flags & 1 == 0;
            desc.alpha_to_coverage = flags & 2 != 0;
            desc.alpha_to_one = flags & 4 != 0;
            desc.support_indirect_command_buffers = flags & 8 != 0;
            if let Some(colors) = colors {
                for (out, slot) in desc.color_attachments.iter_mut().zip(colors) {
                    *out = slot.settings.descriptor(slot.mask)?;
                }
            } else {
                desc.color_attachments[0] = g.color.descriptor(mask)?;
            }
            // A fragment function may write exclusively to buffers or storage images.
            if depth == 0 && desc.rasterization_enabled && fragment.is_null()
                && desc.color_attachments.iter().all(Option::is_none)
            {
                return Err("render pipeline requires attachments or a fragment function".into());
            }
            if depth != 0 {
                desc.depth_format = Some(depth.try_into().map_err(describe)?);
            }
            if stencil != 0 {
                desc.stencil_format = Some(stencil.try_into().map_err(describe)?);
            }
            let state = h
                .ctx
                .dev
                .new_render_pipeline_state(&desc, give)
                .map_err(describe)?;
            state.finish_pipeline().map_err(describe)?;
            Object::Render(state)
        } else {
            let mut desc = rt::ComputePipelineDescriptor::new(h.stage(first)?);
            if let Some(options) = compute {
                desc.max_total_threads_per_threadgroup = (options.maximum != 0).then_some(options.maximum);
                desc.threadgroup_size_is_multiple_of_execution_width = options.multiple;
                let required = options.required;
                if required != [0; 3] {
                    if required.contains(&0) || required.into_iter().try_fold(1u32, u32::checked_mul).is_none() {
                        return Err("invalid required threadgroup size".into());
                    }
                    desc.required_threads_per_threadgroup = Some(required);
                }
            }
            // The bridge expands CPU-encoded indirect commands into direct
            // dispatches. The native pipeline never consumes an ICB.
            let state = crate::stages::retry(&h.ctx.dev, || {
                h.ctx.dev.new_compute_pipeline_state(&desc, &mut give)
            })?;
            state.finish_pipeline().map_err(describe)?;
            Object::Compute(state)
        };
        Ok(with_lease(&h.ctx, obj, lease))
    })
}
#[no_mangle]
pub unsafe extern "C" fn rm_compute_limit(h: H, kind: u32) -> u32 {
    ffi(0, || {
        let Object::Compute(p) = &get(h)?.obj else {
            return Err("compute pipeline required".into());
        };
        Ok(match kind {
            0 => p.thread_execution_width(),
            1 => p.max_total_threads_per_threadgroup(),
            2 => p.static_threadgroup_memory_length(),
            3..=5 => p.required_threads_per_threadgroup()[(kind - 3) as usize],
            _ => return Err("invalid compute property".into()),
        })
    })
}
#[no_mangle]
pub unsafe extern "C" fn rm_texture(
    h: H,
    pixel: u32,
    width: u32,
    height: u32,
    usage: u32,
    storage: u32,
    levels: u32,
) -> *mut Handle {
    rm_texture_layers(h, pixel, width, height, usage, storage, levels, 0)
}
fn texture_desc(
    pixel: u32, width: u32, height: u32, usage: u32, storage: u32, levels: u32, layers: u32, kind: u32,
    samples: u32,
) -> Result<rt::TextureDescriptor> {
    if matches!(kind, 4 | 8) {
        if !matches!(samples, 2 | 4 | 8 | 16 | 32 | 64) || storage != 2 || levels != 1
            || layers == 0 || (kind == 4 && layers != 1)
        {
            return Err("multisample textures require private storage, one mip and valid samples and layers".into());
        }
    } else if samples != 1 {
        return Err("multiple samples require a multisample texture type".into());
    }
    let mut desc = rt::TextureDescriptor::new(
        kind.try_into().map_err(describe)?,
        pixel.try_into().map_err(describe)?,
        width,
        height,
    );
    if usage & !0x37 != 0 {
        return Err("unsupported texture usage".into());
    }
    desc.usage = usage.try_into().map_err(describe)?;
    desc.storage_mode = match storage {
        0 => rt::StorageMode::Shared,
        1 => rt::StorageMode::Managed,
        2 => rt::StorageMode::Private,
        _ => return Err("unsupported storage mode".into()),
    };
    desc.sample_count = samples;
    desc.mipmap_level_count = levels;
    desc.array_length = layers.max(1);
    Ok(desc)
}
#[no_mangle]
pub unsafe extern "C" fn rm_texture_requirements(
    h: H, pixel: u32, width: u32, height: u32, usage: u32, storage: u32, levels: u32, layers: u32,
    kind: u32, out: *mut [u64; 2],
) -> bool {
    rm_texture_requirements_with_samples(h, pixel, width, height, usage, storage, levels, layers, kind, 1, out)
}
#[no_mangle]
pub unsafe extern "C" fn rm_texture_requirements_with_samples(
    h: H, pixel: u32, width: u32, height: u32, usage: u32, storage: u32, levels: u32, layers: u32,
    kind: u32, samples: u32, out: *mut [u64; 2],
) -> bool {
    rm_texture_requirements_with_depth(h, pixel, width, height, usage, storage, levels, layers, kind, samples, 1, out)
}

fn with_depth(mut desc: rt::TextureDescriptor, kind: u32, layers: u32, depth: u32) -> Result<rt::TextureDescriptor> {
    if kind == 7 {
        if layers != 1 || !(1..=2048).contains(&depth) {
            return Err("invalid or unsupported volume texture".into());
        }
    } else if depth != 1 {
        return Err("non-volume texture requires depth one".into());
    }
    desc.depth = depth;
    Ok(desc)
}

#[no_mangle]
pub unsafe extern "C" fn rm_texture_requirements_with_depth(
    h: H, pixel: u32, width: u32, height: u32, usage: u32, storage: u32, levels: u32, layers: u32,
    kind: u32, samples: u32, depth: u32, out: *mut [u64; 2],
) -> bool {
    ffi(false, || {
        let desc = texture_desc(pixel, width, height, usage, storage, levels, layers, kind, samples)?;
        let desc = with_depth(desc, kind, layers, depth)?;
        let req = get(h)?.ctx.dev.heap_texture_size_and_align(&desc).map_err(describe)?;
        *out.as_mut().ok_or("missing size and alignment")? = [req.size, req.align];
        Ok(true)
    })
}
#[no_mangle]
pub unsafe extern "C" fn rm_buffer_requirements(h: H, n: u64, options: u64, out: *mut [u64; 2]) -> bool {
    ffi(false, || {
        let req = get(h)?.ctx.dev.heap_buffer_size_and_align(n, options);
        *out.as_mut().ok_or("missing size and alignment")? = [req.size, req.align];
        Ok(true)
    })
}
#[no_mangle]
pub unsafe extern "C" fn rm_private_heap(h: H, len: u64) -> *mut Handle {
    make_heap(h, len, MemoryClass::Private)
}
#[no_mangle]
pub unsafe extern "C" fn rm_shared_heap(h: H, len: u64) -> *mut Handle {
    make_heap(h, len, MemoryClass::Shared)
}
unsafe fn make_heap(h: H, len: u64, class: MemoryClass) -> *mut Handle {
    ffi(ptr::null_mut(), || {
        let h = get(h)?;
        if len == 0 || len > rt::MAX_BUFFER_LENGTH {
            return Err("invalid heap length".into());
        }
        let shared = matches!(class, MemoryClass::Shared);
        let block = h.ctx.dev.take_block(class, len).map_err(describe)?;
        Ok(pack(&h.ctx, Object::Heap(block, len, shared)))
    })
}
fn heap_range(h: &Handle) -> Result<(&rt::Block, rt::HeapRange, u32)> {
    let Object::Heap(block, len, shared) = &h.obj else { return Err("expected heap".into()) };
    Ok((block, rt::HeapRange { block: block.id, offset: 0, len: *len }, if *shared { 0 } else { 2 }))
}
#[no_mangle]
pub unsafe extern "C" fn rm_heap_buffer(h: H, offset: u64, len: u64) -> *mut Handle {
    ffi(ptr::null_mut(), || {
        let h = get(h)?;
        let (block, range, _) = heap_range(h)?;
        let b = h.ctx.dev.new_heap_buffer(range, offset, len).map_err(describe)?;
        Ok(pack(&h.ctx, Object::Buffer(b, block.clone())))
    })
}
// Mirror the runtime's shader reachability for both images and their views.
// Empty usage means unknown. A depth-only attachment needs no descriptor index.
fn texture_lease(ctx: &Context, pixel: rt::PixelFormat, usage: rt::TextureUsage) -> Result<Option<Lease>> {
    use rt::TextureUsage as U;
    let reached = usage.is_empty()
        || usage.intersects(U::SHADER_READ | U::SHADER_WRITE | U::BLOCK_WRITES_ONLY)
        || (usage.contains(U::RENDER_TARGET) && !metal::format::is_depth_stencil(pixel));
    if reached {
        Ok(Some(ctx.textures.take(1).ok_or("texture indices exhausted")?))
    } else {
        Ok(None)
    }
}

#[no_mangle]
pub unsafe extern "C" fn rm_heap_texture(
    h: H, offset: u64, pixel: u32, width: u32, height: u32, usage: u32, levels: u32, layers: u32,
    kind: u32,
) -> *mut Handle {
    rm_heap_texture_with_samples(h, offset, pixel, width, height, usage, levels, layers, kind, 1)
}
#[no_mangle]
pub unsafe extern "C" fn rm_heap_texture_with_samples(
    h: H, offset: u64, pixel: u32, width: u32, height: u32, usage: u32, levels: u32, layers: u32,
    kind: u32, samples: u32,
) -> *mut Handle {
    rm_heap_texture_with_depth(h, offset, pixel, width, height, usage, levels, layers, kind, samples, 1)
}
#[no_mangle]
pub unsafe extern "C" fn rm_heap_texture_with_depth(
    h: H, offset: u64, pixel: u32, width: u32, height: u32, usage: u32, levels: u32, layers: u32,
    kind: u32, samples: u32, depth: u32,
) -> *mut Handle {
    ffi(ptr::null_mut(), || {
        let h = get(h)?;
        let (block, range, storage) = heap_range(h)?;
        let desc = texture_desc(pixel, width, height, usage, storage, levels, layers, kind, samples)?;
        let desc = with_depth(desc, kind, layers, depth)?;
        let lease = texture_lease(&h.ctx, desc.pixel_format, desc.usage)?;
        let index = lease.as_ref().map(|l| l.ids[0]);
        let t = h.ctx.dev.new_heap_texture(&desc, index, range, offset).map_err(describe)?;
        let handle = with_lease(&h.ctx, Object::Texture(t, None), lease);
        (*handle)._heap = Some(block.clone());
        Ok(handle)
    })
}
#[no_mangle]
pub unsafe extern "C" fn rm_texture_layers(
    h: H, pixel: u32, width: u32, height: u32, usage: u32, storage: u32, levels: u32, layers: u32,
) -> *mut Handle {
    rm_texture_typed(h, pixel, width, height, usage, storage, levels, layers,
                     if layers == 0 { 2 } else { 3 })
}
#[no_mangle]
pub unsafe extern "C" fn rm_texture_typed(
    h: H, pixel: u32, width: u32, height: u32, usage: u32, storage: u32, levels: u32, layers: u32,
    kind: u32,
) -> *mut Handle {
    rm_texture_with_samples(h, pixel, width, height, usage, storage, levels, layers, kind, 1)
}
#[no_mangle]
pub unsafe extern "C" fn rm_texture_with_samples(
    h: H, pixel: u32, width: u32, height: u32, usage: u32, storage: u32, levels: u32, layers: u32,
    kind: u32, samples: u32,
) -> *mut Handle {
    rm_texture_with_depth(h, pixel, width, height, usage, storage, levels, layers, kind, samples, 1)
}
#[no_mangle]
pub unsafe extern "C" fn rm_texture_with_depth(
    h: H, pixel: u32, width: u32, height: u32, usage: u32, storage: u32, levels: u32, layers: u32,
    kind: u32, samples: u32, depth: u32,
) -> *mut Handle {
    rm_texture_swizzle(h, pixel, width, height, usage, storage, levels, layers, kind, samples, depth, 0x05040302)
}

fn swizzle_channels(packed: u32) -> Result<rt::TextureSwizzleChannels> {
    let [r, g, b, a] = packed.to_le_bytes();
    let channel = |value: u8| rt::TextureSwizzle::try_from(u32::from(value)).map_err(describe);
    Ok(rt::TextureSwizzleChannels::new(channel(r)?, channel(g)?, channel(b)?, channel(a)?))
}

#[no_mangle]
pub unsafe extern "C" fn rm_texture_swizzle(
    h: H, pixel: u32, width: u32, height: u32, usage: u32, storage: u32, levels: u32, layers: u32,
    kind: u32, samples: u32, depth: u32, packed: u32,
) -> *mut Handle {
    ffi(ptr::null_mut(), || {
        let h = get(h)?;
        let desc = texture_desc(pixel, width, height, usage, storage, levels, layers, kind, samples)?;
        let mut desc = with_depth(desc, kind, layers, depth)?;
        desc.swizzle = swizzle_channels(packed)?;
        let lease = texture_lease(&h.ctx, desc.pixel_format, desc.usage)?;
        let index = lease.as_ref().map(|l| l.ids[0]);
        let (t, managed) = if desc.storage_mode == rt::StorageMode::Managed {
            let (texture, managed) = crate::managed::Managed::create(&h.ctx.dev, &desc, index)?;
            (texture, Some(managed))
        } else {
            (h.ctx.dev.new_texture(&desc, index).map_err(describe)?, None)
        };
        Ok(with_lease(&h.ctx, Object::Texture(t, managed), lease))
    })
}
#[no_mangle]
pub unsafe extern "C" fn rm_linear_texture_alignment(h: H, pixel: u32) -> u64 {
    ffi(0, || {
        get(h)?.ctx.dev.minimum_linear_texture_alignment(pixel.try_into().map_err(describe)?)
            .map_err(describe)
    })
}
#[no_mangle]
pub unsafe extern "C" fn rm_texel_buffer_alignment(h: H, pixel: u32) -> u64 {
    ffi(0, || {
        get(h)?.ctx.dev.minimum_texture_buffer_alignment(pixel.try_into().map_err(describe)?)
            .map_err(describe)
    })
}
#[no_mangle]
pub unsafe extern "C" fn rm_buffer_texture(
    h: H, pixel: u32, width: u32, height: u32, usage: u32, offset: u64, pitch: u64,
) -> *mut Handle {
    rm_buffer_texture_typed(h, pixel, width, height, usage, offset, pitch, 2)
}
#[no_mangle]
pub unsafe extern "C" fn rm_buffer_texture_typed(
    h: H, pixel: u32, width: u32, height: u32, usage: u32, offset: u64, pitch: u64, kind: u32,
) -> *mut Handle {
    ffi(ptr::null_mut(), || {
        let h = get(h)?;
        let Object::Buffer(buffer, block) = &h.obj else {
            return Err("expected texture backing buffer".into());
        };
        if !matches!(kind, 2 | 9) || (kind == 9 && height != 1) {
            return Err("invalid buffer-backed texture type or height".into());
        }
        // The runtime derives the storage class from the actual buffer and
        // handles linear images or an ordered copy when the pitch differs.
        let desc = texture_desc(pixel, width, height, usage, 0, 1, 1, kind, 1)?;
        let lease = texture_lease(&h.ctx, desc.pixel_format, desc.usage)?;
        let index = lease.as_ref().map(|l| l.ids[0]);
        let t = buffer.new_texture(&desc, index, offset, pitch).map_err(describe)?;
        let result = with_lease(&h.ctx, Object::Texture(t, None), lease);
        (*result)._heap = Some(block.clone());
        Ok(result)
    })
}
#[no_mangle]
pub unsafe extern "C" fn rm_texture_view(
    h: H, pixel: u32, kind: u32, base_level: u32, level_count: u32, base_slice: u32, slice_count: u32,
) -> *mut Handle {
    texture_view(h, pixel, kind, base_level, level_count, base_slice, slice_count, None)
}
#[no_mangle]
pub unsafe extern "C" fn rm_texture_view_swizzle(
    h: H, pixel: u32, kind: u32, base_level: u32, level_count: u32, base_slice: u32, slice_count: u32,
    channels: u32,
) -> *mut Handle {
    texture_view(h, pixel, kind, base_level, level_count, base_slice, slice_count, Some(channels))
}
unsafe fn texture_view(
    h: H, pixel: u32, kind: u32, base_level: u32, level_count: u32, base_slice: u32, slice_count: u32,
    channels: Option<u32>,
) -> *mut Handle {
    ffi(ptr::null_mut(), || {
        let h = get(h)?;
        let Object::Texture(parent, managed) = &h.obj else {
            return Err("texture view requires a texture".into());
        };
        let levels = base_level..base_level.checked_add(level_count).ok_or("level range overflow")?;
        let slices = base_slice..base_slice.checked_add(slice_count).ok_or("slice range overflow")?;
        let pixel = pixel.try_into().map_err(describe)?;
        let kind = kind.try_into().map_err(describe)?;
        let lease = texture_lease(&h.ctx, pixel, parent.descriptor().usage)?;
        let index = lease.as_ref().map(|l| l.ids[0]);
        let t = if let Some(packed) = channels {
            let swizzle = swizzle_channels(packed)?;
            parent.new_texture_view_with_swizzle(pixel, kind, levels, slices, swizzle, index)
        } else {
            parent.new_texture_view(pixel, kind, levels, slices, index)
        }.map_err(describe)?;
        let managed = managed.as_ref()
            .map(|m| m.view(base_level, level_count, base_slice, slice_count))
            .transpose()?;
        let handle = with_lease(&h.ctx, Object::Texture(t, managed), lease);
        // Heap allocations must also survive the destruction of the parent's C handle.
        (*handle)._heap = h._heap.clone();
        Ok(handle)
    })
}
#[no_mangle]
pub unsafe extern "C" fn rm_region(
    h: H,
    write: bool,
    level: u32,
    x: u32,
    y: u32,
    w: u32,
    height: u32,
    pitch: u64,
    data: *mut u8,
    len: usize,
) -> bool {
    rm_region_slice(h, write, level, x, y, w, height, pitch, data, len, 0)
}
#[no_mangle]
pub unsafe extern "C" fn rm_region_slice(
    h: H, write: bool, level: u32, x: u32, y: u32, w: u32, height: u32, pitch: u64,
    data: *mut u8, len: usize, slice: u32,
) -> bool {
    rm_region_volume(h, write, level, x, y, w, height, pitch, data, len, slice, 0, 1, 0)
}
#[no_mangle]
pub unsafe extern "C" fn rm_region_volume(
    h: H, write: bool, level: u32, x: u32, y: u32, w: u32, height: u32, pitch: u64,
    data: *mut u8, len: usize, slice: u32, z: u32, depth: u32, image_pitch: u64,
) -> bool {
    ffi(false, || {
        let Object::Texture(t, _) = &get(h)?.obj else {
            return Err("texture required".into());
        };
        if data.is_null() || len == 0 || len > isize::MAX as usize {
            return Err("invalid host texture range".into());
        }
        let r = rt::Region {
            origin: [x, y, z],
            size: [w, height, depth],
        };
        if write {
            t.replace_region(r, level, slice, rt::HostBytes::from_raw(data, len), pitch, image_pitch)
        } else {
            t.get_bytes(
                std::slice::from_raw_parts_mut(data, len),
                pitch,
                image_pitch,
                r,
                level,
                slice,
            )
        }
        .map_err(describe)?;
        Ok(true)
    })
}
/// Address in the selected Vulkan device's GPU address space.
#[no_mangle]
pub unsafe extern "C" fn rm_buffer_gpu_address(h: H) -> u64 {
    ffi(0, || match &get(h)?.obj {
        Object::Buffer(buffer, _) => Ok(buffer.gpu_address()),
        _ => Err("buffer required".into()),
    })
}

#[no_mangle]
pub unsafe extern "C" fn rm_texture_gpu_id(h: H) -> u64 {
    ffi(0, || match &get(h)?.obj {
        Object::Texture(texture, _) => Ok(texture.gpu_resource_id().to_bits()),
        _ => Err("texture required".into()),
    })
}

/// The Vulkan sampler index and sampler word, never a host pointer.
#[no_mangle]
pub unsafe extern "C" fn rm_sampler_gpu_id(h: H) -> u64 {
    ffi(0, || {
        let Object::Sampler(sampler) = &get(h)?.obj else {
            return Err("sampler required".into());
        };
        Ok(sampler.gpu_resource_id().to_bits())
    })
}

#[no_mangle]
pub unsafe extern "C" fn rm_sampler(
    h: H,
    min: u32,
    mag: u32,
    mip: u32,
    s: u32,
    t: u32,
) -> *mut Handle {
    rm_sampler_compare(h, min, mag, mip, s, t, 0)
}
#[no_mangle]
pub unsafe extern "C" fn rm_sampler_compare(
    h: H, min: u32, mag: u32, mip: u32, s: u32, t: u32, compare: u32,
) -> *mut Handle {
    rm_sampler_ex(h, min, mag, mip, s, t, 0, compare, 1, 1, 0.0, f32::MAX, 0)
}
#[no_mangle]
pub unsafe extern "C" fn rm_sampler_ex(
    h: H, min: u32, mag: u32, mip: u32, s: u32, t: u32, r: u32, compare: u32,
    anisotropy: u32, normalized: u32, lod_min: f32, lod_max: f32, border: u32,
) -> *mut Handle {
    ffi(ptr::null_mut(), || {
        let h = get(h)?;
        let mut desc = rt::SamplerDescriptor::new();
        desc.min_filter = min.try_into().map_err(describe)?;
        desc.mag_filter = mag.try_into().map_err(describe)?;
        desc.mip_filter = mip.try_into().map_err(describe)?;
        desc.s_address_mode = s.try_into().map_err(describe)?;
        desc.t_address_mode = t.try_into().map_err(describe)?;
        desc.r_address_mode = r.try_into().map_err(describe)?;
        if !(1..=16).contains(&anisotropy) {
            return Err("invalid sampler anisotropy".into());
        }
        desc.max_anisotropy = anisotropy;
        if !lod_min.is_finite() || !lod_max.is_finite() || lod_min > lod_max {
            return Err("invalid sampler LOD range".into());
        }
        desc.normalized_coordinates = normalized != 0;
        desc.lod_min_clamp = lod_min;
        desc.lod_max_clamp = lod_max;
        desc.border_color = border.try_into().map_err(describe)?;
        desc.compare_function = compare.try_into().map_err(describe)?;
        let lease = h.ctx.samplers.take(1).ok_or("sampler indices exhausted")?;
        let state = h
            .ctx
            .dev
            .new_sampler_state(&desc, lease.ids[0])
            .map_err(describe)?;
        Ok(with_lease(&h.ctx, Object::Sampler(state), Some(lease)))
    })
}
