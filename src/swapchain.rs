//! Win32 presentation on the device and queue that rendered the Metal texture.
use crate::objects::{get, Context, Object, H};
use crate::{describe, ffi, Result};
use ash::{khr, vk};
use std::{ptr, sync::Arc};

const TIMEOUT: u64 = 2_000_000_000;

#[derive(Default)]
struct Slot {
    command: vk::CommandBuffer,
    acquire: vk::Semaphore,
    done: vk::Fence,
    // The guest can release its drawable as soon as presentation is queued.
    source: Option<rt::Texture>,
}

#[derive(Default)]
struct Chain {
    handle: vk::SwapchainKHR,
    pool: vk::CommandPool,
    images: Vec<vk::Image>,
    // A presentation wait is consumed on reacquisition of that image. A
    // submission fence alone does not make a present semaphore reusable.
    ready: Vec<vk::Semaphore>,
    slots: Vec<Slot>,
    next: usize,
    extent: vk::Extent2D,
    format: vk::Format,
    checked_blit: Option<vk::Format>,
    mode: vk::PresentModeKHR,
}

pub struct Presenter {
    ctx: Arc<Context>,
    khr: khr::surface::Instance,
    surface: vk::SurfaceKHR,
    wsi: khr::swapchain::Device,
    chain: Chain,
    dirty: bool,
    generations: u64,
    frames: u64,
}

impl Presenter {
    unsafe fn create(ctx: Arc<Context>, hwnd: isize, instance: isize) -> Result<Box<Self>> {
        if hwnd == 0
            || instance == 0
            || !ctx
                .instance
                .extensions()
                .iter()
                .any(|e| e.as_c_str() == khr::win32_surface::NAME)
        {
            return Err("Win32 surface unavailable".into());
        }
        let (entry, vk_instance) = ctx.instance.raw();
        let platform = khr::win32_surface::Instance::new(entry, vk_instance);
        let khr = khr::surface::Instance::new(entry, vk_instance);
        let raw = ctx.dev.raw();
        let wsi = khr::swapchain::Device::new(vk_instance, raw.device);
        let info = vk::Win32SurfaceCreateInfoKHR::default()
            .hwnd(hwnd)
            .hinstance(instance);
        let surface = platform
            .create_win32_surface(&info, None)
            .map_err(describe)?;
        let (gpu, family) = (raw.physical_device, raw.queue_family_index);
        let presenter = Box::new(Self {
            ctx,
            khr,
            surface,
            wsi,
            chain: Chain::default(),
            dirty: true,
            generations: 0,
            frames: 0,
        });
        if !presenter
            .khr
            .get_physical_device_surface_support(gpu, family, surface)
            .map_err(describe)?
        {
            return Err("Metal queue cannot present to this monitor".into());
        }
        Ok(presenter)
    }

    unsafe fn clear(&mut self) -> Result<()> {
        if self.chain.handle == vk::SwapchainKHR::null() {
            return Ok(());
        }
        let device = self.ctx.dev.raw().device;
        let idle = self
            .ctx
            .dev
            .with_present_queue(|q| device.queue_wait_idle(q));
        let chain = std::mem::take(&mut self.chain);
        device.destroy_command_pool(chain.pool, None);
        for slot in chain.slots {
            device.destroy_semaphore(slot.acquire, None);
            device.destroy_fence(slot.done, None);
        }
        for sem in chain.ready {
            device.destroy_semaphore(sem, None);
        }
        self.wsi.destroy_swapchain(chain.handle, None);
        idle.map_err(describe)
    }

    unsafe fn rebuild(&mut self, format: vk::Format, width: u32, height: u32) -> Result<()> {
        self.clear()?;
        let raw = self.ctx.dev.raw();
        let gpu = raw.physical_device;
        let device = raw.device;
        let caps = self
            .khr
            .get_physical_device_surface_capabilities(gpu, self.surface)
            .map_err(describe)?;
        let formats = self
            .khr
            .get_physical_device_surface_formats(gpu, self.surface)
            .map_err(describe)?;
        let modes = self
            .khr
            .get_physical_device_surface_present_modes(gpu, self.surface)
            .map_err(describe)?;
        let mode = [
            vk::PresentModeKHR::IMMEDIATE,
            vk::PresentModeKHR::MAILBOX,
            vk::PresentModeKHR::FIFO,
        ]
        .into_iter()
        .find(|m| modes.contains(m))
        .ok_or("no usable presentation mode")?;
        let space = vk::ColorSpaceKHR::SRGB_NONLINEAR;
        if !formats.iter().any(|f| {
            f.color_space == space && (f.format == format || f.format == vk::Format::UNDEFINED)
        }) || !caps
            .supported_usage_flags
            .contains(vk::ImageUsageFlags::TRANSFER_DST)
            || !caps
                .supported_composite_alpha
                .contains(vk::CompositeAlphaFlagsKHR::OPAQUE)
        {
            return Err("surface lacks matching BGRA transfer or opaque output".into());
        }
        let extent = if caps.current_extent.width == u32::MAX {
            vk::Extent2D {
                width: width.clamp(caps.min_image_extent.width, caps.max_image_extent.width),
                height: height.clamp(caps.min_image_extent.height, caps.max_image_extent.height),
            }
        } else {
            caps.current_extent
        };
        if extent.width == 0 || extent.height == 0 {
            return Err("empty window surface".into());
        }
        let mut count = caps.min_image_count.max(3);
        if caps.max_image_count != 0 {
            count = count.min(caps.max_image_count);
        }
        let info = vk::SwapchainCreateInfoKHR::default()
            .surface(self.surface)
            .min_image_count(count)
            .image_format(format)
            .image_color_space(space)
            .image_extent(extent)
            .image_array_layers(1)
            .image_usage(vk::ImageUsageFlags::TRANSFER_DST)
            .image_sharing_mode(vk::SharingMode::EXCLUSIVE)
            .pre_transform(caps.current_transform)
            .composite_alpha(vk::CompositeAlphaFlagsKHR::OPAQUE)
            .present_mode(mode)
            .clipped(true);
        let c = &mut self.chain;
        c.handle = self.wsi.create_swapchain(&info, None).map_err(describe)?;
        c.images = self.wsi.get_swapchain_images(c.handle).map_err(describe)?;
        c.extent = extent;
        c.format = format;
        c.mode = mode;
        let pool = vk::CommandPoolCreateInfo::default()
            .queue_family_index(raw.queue_family_index)
            .flags(vk::CommandPoolCreateFlags::RESET_COMMAND_BUFFER);
        c.pool = device.create_command_pool(&pool, None).map_err(describe)?;
        let allocate = vk::CommandBufferAllocateInfo::default()
            .command_pool(c.pool)
            .level(vk::CommandBufferLevel::PRIMARY)
            .command_buffer_count(2);
        let fence = vk::FenceCreateInfo::default().flags(vk::FenceCreateFlags::SIGNALED);
        let sem = vk::SemaphoreCreateInfo::default();
        for command in device
            .allocate_command_buffers(&allocate)
            .map_err(describe)?
        {
            c.slots.push(Slot {
                command,
                ..Default::default()
            });
            let slot = c.slots.last_mut().unwrap();
            slot.acquire = device.create_semaphore(&sem, None).map_err(describe)?;
            slot.done = device.create_fence(&fence, None).map_err(describe)?;
        }
        for _ in &c.images {
            c.ready
                .push(device.create_semaphore(&sem, None).map_err(describe)?);
        }
        self.dirty = false;
        self.generations += 1;
        Ok(())
    }

    unsafe fn present(&mut self, tex: &rt::Texture, width: u32, height: u32) -> Result<()> {
        if width == 0 || height == 0 {
            return Err("cannot present a minimized window".into());
        }
        let (image, home, source_format) = tex
            .presentation_source()
            .ok_or("unsupported swapchain source")?;
        // A blit to an sRGB image encodes the linear RGB channels after
        // filtering. Keep the guest's half-float texture and alpha untouched.
        let format = display_format(source_format);
        let desc = tex.descriptor();
        let size = vk::Extent2D {
            width: desc.width,
            height: desc.height,
        };
        for _ in 0..3 {
            if self.dirty
                || self.chain.format != format
                || self.chain.extent != (vk::Extent2D { width, height })
            {
                self.rebuild(format, width, height)?;
            }
            let c = &mut self.chain;
            let blit = source_format != c.format || size != c.extent;
            if blit && c.checked_blit != Some(source_format) {
                let (_, instance) = self.ctx.instance.raw();
                let gpu = self.ctx.dev.raw().physical_device;
                let features = |fmt| {
                    instance
                        .get_physical_device_format_properties(gpu, fmt)
                        .optimal_tiling_features
                };
                use vk::FormatFeatureFlags as F;
                if !features(source_format).contains(F::BLIT_SRC | F::SAMPLED_IMAGE_FILTER_LINEAR)
                    || !features(c.format).contains(F::BLIT_DST)
                {
                    return Err("missing swapchain blit format features".into());
                }
                c.checked_blit = Some(source_format);
            }
            let slot = &mut c.slots[c.next];
            let dev = self.ctx.dev.raw().device;
            dev.wait_for_fences(&[slot.done], true, TIMEOUT)
                .map_err(describe)?;
            slot.source = None;
            let (index, suboptimal) = match self.wsi.acquire_next_image(
                c.handle,
                TIMEOUT,
                slot.acquire,
                vk::Fence::null(),
            ) {
                Err(vk::Result::ERROR_OUT_OF_DATE_KHR) => {
                    self.dirty = true;
                    continue;
                }
                other => other.map_err(describe)?,
            };
            let cmd = slot.command;
            let ready = c.ready[index as usize];
            dev.reset_command_buffer(cmd, vk::CommandBufferResetFlags::empty())
                .map_err(describe)?;
            let begin = vk::CommandBufferBeginInfo::default()
                .flags(vk::CommandBufferUsageFlags::ONE_TIME_SUBMIT);
            dev.begin_command_buffer(cmd, &begin).map_err(describe)?;
            transfer(
                dev,
                cmd,
                image,
                home,
                size,
                Destination {
                    image: c.images[index as usize],
                    extent: c.extent,
                    final_layout: vk::ImageLayout::PRESENT_SRC_KHR,
                },
                blit,
            );
            dev.end_command_buffer(cmd).map_err(describe)?;
            let waits = [vk::SemaphoreSubmitInfo::default()
                .semaphore(slot.acquire)
                .stage_mask(vk::PipelineStageFlags2::ALL_COMMANDS)];
            let commands = [vk::CommandBufferSubmitInfo::default().command_buffer(cmd)];
            let signals = [vk::SemaphoreSubmitInfo::default()
                .semaphore(ready)
                .stage_mask(vk::PipelineStageFlags2::ALL_COMMANDS)];
            let batch = vk::SubmitInfo2::default()
                .wait_semaphore_infos(&waits)
                .command_buffer_infos(&commands)
                .signal_semaphore_infos(&signals);
            let semaphores = [ready];
            let chains = [c.handle];
            let indexes = [index];
            let request = vk::PresentInfoKHR::default()
                .wait_semaphores(&semaphores)
                .swapchains(&chains)
                .image_indices(&indexes);
            dev.reset_fences(&[slot.done]).map_err(describe)?;
            slot.source = Some(tex.clone());
            // Called only after the producer has been scheduled. Acquire and
            // fence waits happen outside the runtime's submission lock.
            let result = self.ctx.dev.with_present_queue(|queue| {
                dev.queue_submit2(queue, &[batch], slot.done)?;
                self.wsi.queue_present(queue, &request)
            });
            match result {
                Ok(resize) => {
                    self.dirty = resize || suboptimal;
                    self.frames += 1;
                    c.next = (c.next + 1) % c.slots.len();
                    return Ok(());
                }
                Err(vk::Result::ERROR_OUT_OF_DATE_KHR) => self.dirty = true,
                Err(err) => return Err(describe(err)),
            }
        }
        Err("swapchain stayed out of date".into())
    }
}

fn display_format(source: vk::Format) -> vk::Format {
    match source {
        vk::Format::R16G16B16A16_SFLOAT => vk::Format::B8G8R8A8_SRGB,
        // Packed UNORM carries display values. Convert channel widths and
        // ordering in the GPU blit without applying a second gamma curve.
        vk::Format::A2B10G10R10_UNORM_PACK32 | vk::Format::A2R10G10B10_UNORM_PACK32 => {
            vk::Format::B8G8R8A8_UNORM
        }
        other => other,
    }
}

struct Destination {
    image: vk::Image,
    extent: vk::Extent2D,
    final_layout: vk::ImageLayout,
}

unsafe fn transfer(
    dev: &ash::Device,
    cmd: vk::CommandBuffer,
    src: vk::Image,
    home: vk::ImageLayout,
    size: vk::Extent2D,
    destination: Destination,
    blit: bool,
) {
    use vk::{AccessFlags2 as A, ImageLayout as L, PipelineStageFlags2 as S};
    let Destination {
        image: dst,
        extent,
        final_layout,
    } = destination;
    let range = vk::ImageSubresourceRange::default()
        .aspect_mask(vk::ImageAspectFlags::COLOR)
        .level_count(1)
        .layer_count(1);
    let layer = vk::ImageSubresourceLayers::default()
        .aspect_mask(vk::ImageAspectFlags::COLOR)
        .layer_count(1);
    let barrier = vk::ImageMemoryBarrier2::default()
        .src_queue_family_index(vk::QUEUE_FAMILY_IGNORED)
        .dst_queue_family_index(vk::QUEUE_FAMILY_IGNORED)
        .subresource_range(range);
    let src_copy = L::TRANSFER_SRC_OPTIMAL;
    let dst_copy = L::TRANSFER_DST_OPTIMAL;
    let before = [
        barrier
            .image(src)
            .old_layout(home)
            .new_layout(src_copy)
            .src_stage_mask(S::ALL_COMMANDS)
            .src_access_mask(A::MEMORY_WRITE)
            .dst_stage_mask(S::TRANSFER)
            .dst_access_mask(A::TRANSFER_READ),
        barrier
            .image(dst)
            .old_layout(L::UNDEFINED)
            .new_layout(dst_copy)
            .dst_stage_mask(S::TRANSFER)
            .dst_access_mask(A::TRANSFER_WRITE),
    ];
    dev.cmd_pipeline_barrier2(
        cmd,
        &vk::DependencyInfo::default().image_memory_barriers(&before),
    );
    if !blit {
        let region = vk::ImageCopy::default()
            .src_subresource(layer)
            .dst_subresource(layer)
            .extent(vk::Extent3D {
                width: size.width,
                height: size.height,
                depth: 1,
            });
        dev.cmd_copy_image(cmd, src, src_copy, dst, dst_copy, &[region]);
    } else {
        let scale = (extent.width as f64 / size.width as f64)
            .min(extent.height as f64 / size.height as f64);
        let w = (size.width as f64 * scale).round().max(1.) as i32;
        let h = (size.height as f64 * scale).round().max(1.) as i32;
        let x = (extent.width as i32 - w) / 2;
        let y = (extent.height as i32 - h) / 2;
        if w != extent.width as i32 || h != extent.height as i32 {
            let black = vk::ClearColorValue {
                float32: [0., 0., 0., 1.],
            };
            dev.cmd_clear_color_image(cmd, dst, dst_copy, &black, &[range]);
            let clear = [barrier
                .image(dst)
                .old_layout(dst_copy)
                .new_layout(dst_copy)
                .src_stage_mask(S::TRANSFER)
                .src_access_mask(A::TRANSFER_WRITE)
                .dst_stage_mask(S::TRANSFER)
                .dst_access_mask(A::TRANSFER_WRITE)];
            dev.cmd_pipeline_barrier2(
                cmd,
                &vk::DependencyInfo::default().image_memory_barriers(&clear),
            );
        }
        let region = vk::ImageBlit::default()
            .src_subresource(layer)
            .dst_subresource(layer)
            .src_offsets([
                vk::Offset3D::default(),
                vk::Offset3D {
                    x: size.width as i32,
                    y: size.height as i32,
                    z: 1,
                },
            ])
            .dst_offsets([
                vk::Offset3D { x, y, z: 0 },
                vk::Offset3D {
                    x: x + w,
                    y: y + h,
                    z: 1,
                },
            ]);
        dev.cmd_blit_image(
            cmd,
            src,
            src_copy,
            dst,
            dst_copy,
            &[region],
            vk::Filter::LINEAR,
        );
    }
    let mut finish = barrier
        .image(dst)
        .old_layout(dst_copy)
        .new_layout(final_layout)
        .src_stage_mask(S::TRANSFER)
        .src_access_mask(A::TRANSFER_WRITE);
    if final_layout != L::PRESENT_SRC_KHR {
        finish = finish
            .dst_stage_mask(S::ALL_COMMANDS)
            .dst_access_mask(A::MEMORY_READ | A::MEMORY_WRITE);
    }
    let after = [
        barrier
            .image(src)
            .old_layout(src_copy)
            .new_layout(home)
            .src_stage_mask(S::TRANSFER)
            .src_access_mask(A::TRANSFER_READ)
            .dst_stage_mask(S::ALL_COMMANDS)
            .dst_access_mask(A::MEMORY_READ | A::MEMORY_WRITE),
        finish,
    ];
    dev.cmd_pipeline_barrier2(
        cmd,
        &vk::DependencyInfo::default().image_memory_barriers(&after),
    );
}

#[no_mangle]
pub unsafe extern "C" fn rm_swapchain_create(
    device: H,
    hwnd: isize,
    instance: isize,
) -> *mut Presenter {
    ffi(ptr::null_mut(), || {
        let h = get(device)?;
        if !matches!(h.obj, Object::Device) {
            return Err("expected Metal device".into());
        }
        Ok(Box::into_raw(Presenter::create(
            h.ctx.clone(),
            hwnd,
            instance,
        )?))
    })
}

#[no_mangle]
pub unsafe extern "C" fn rm_swapchain_present(
    p: *mut Presenter,
    source: H,
    width: u32,
    height: u32,
    stats: *mut [u64; 5],
) -> bool {
    ffi(false, || {
        let presenter = p.as_mut().ok_or("missing swapchain")?;
        let out = stats.as_mut().ok_or("missing swapchain statistics")?;
        let h = get(source)?;
        let Object::Texture(tex, _) = &h.obj else {
            return Err("expected drawable texture".into());
        };
        if !Arc::ptr_eq(&presenter.ctx, &h.ctx) {
            return Err("wrong presentation device".into());
        }
        presenter.present(tex, width, height)?;
        let c = &presenter.chain;
        *out = [
            presenter.frames,
            presenter.generations,
            c.mode.as_raw() as u64,
            c.extent.width as u64,
            c.extent.height as u64,
        ];
        Ok(true)
    })
}

#[no_mangle]
pub unsafe extern "C" fn rm_swapchain_destroy(p: *mut Presenter) {
    if !p.is_null() {
        ffi((), || {
            drop(Box::from_raw(p));
            Ok(())
        });
    }
}

impl Drop for Presenter {
    fn drop(&mut self) {
        unsafe {
            let _ = self.clear();
            self.khr.destroy_surface(self.surface, None);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::objects::{rm_device, rm_region, rm_texture};

    #[test]
    fn display_formats_keep_byte_targets_and_encode_half_floats() {
        use vk::Format as F;
        for format in [F::B8G8R8A8_UNORM, F::B8G8R8A8_SRGB] {
            assert!(display_format(format) == format);
        }
        assert!(display_format(F::R16G16B16A16_SFLOAT) == F::B8G8R8A8_SRGB);
        for format in [F::A2B10G10R10_UNORM_PACK32, F::A2R10G10B10_UNORM_PACK32] {
            assert!(display_format(format) == F::B8G8R8A8_UNORM);
        }
    }

    #[test]
    #[ignore = "requires a local Vulkan device with linear filtering on RGBA16Float"]
    fn transfer_half_to_srgb() {
        let floats = [
            0x3800u16, 0x3400, 0x3000, 0x3800, 0xbc00, 0x4000, 0x3c00, 0x3c00,
        ];
        let data = floats
            .into_iter()
            .flat_map(u16::to_le_bytes)
            .collect::<Vec<_>>();
        check_transfer(115, 81, data, [99, 137, 188, 128, 255, 255, 0, 255]);
    }

    #[test]
    #[ignore = "requires a local Vulkan device with packed UNORM filtering"]
    fn transfer_ten_to_eight() {
        let words = [
            1023u32 | (512 << 10) | (1 << 30),
            (1023 << 20) | (256 << 10) | (2 << 30),
        ];
        let data = words
            .into_iter()
            .flat_map(u32::to_le_bytes)
            .collect::<Vec<_>>();
        check_transfer(90, 80, data.clone(), [0, 128, 255, 85, 255, 64, 0, 170]);
        check_transfer(94, 80, data, [255, 128, 0, 85, 0, 64, 255, 170]);
    }

    fn check_transfer(src_fmt: u32, dst_fmt: u32, mut data: Vec<u8>, expected: [u8; 8]) {
        // Use the exact presentation commands with a readable surrogate
        // destination. This catches a raw copy, a missing sRGB encode,
        // swapped channels, alpha conversion and damage to the source.
        unsafe {
            let device = rm_device(-1);
            assert!(!device.is_null());
            let device = Box::from_raw(device);
            let tex = |pixel| {
                let p = rm_texture(&*device, pixel, 2, 1, 5, 0, 1);
                assert!(!p.is_null());
                Box::from_raw(p)
            };
            let src = tex(src_fmt);
            let dst = tex(dst_fmt);
            let source = |h: &crate::objects::Handle| {
                let Object::Texture(t, _) = &h.obj else {
                    panic!()
                };
                t.presentation_source().unwrap()
            };
            let (from, home, format) = source(&src);
            let (to, final_layout, target) = source(&dst);
            assert!(target == display_format(format));
            let original = data.clone();
            let region = |h: &crate::objects::Handle, write, ptr, bytes: usize| {
                assert!(rm_region(h, write, 0, 0, 0, 2, 1, bytes as u64, ptr, bytes));
            };
            region(&src, true, data.as_mut_ptr(), data.len());
            // replace_region queues an upload. Flush both image initializations
            // before submitting a raw transfer outside the runtime scheduler.
            data.fill(0);
            region(&src, false, data.as_mut_ptr(), data.len());
            assert_eq!(data, original);
            let raw = device.ctx.dev.raw();
            let dev = raw.device;
            let info =
                vk::CommandPoolCreateInfo::default().queue_family_index(raw.queue_family_index);
            let pool = dev.create_command_pool(&info, None).unwrap();
            let allocate = vk::CommandBufferAllocateInfo::default()
                .command_pool(pool)
                .command_buffer_count(1);
            let cmd = dev.allocate_command_buffers(&allocate).unwrap()[0];
            dev.begin_command_buffer(cmd, &vk::CommandBufferBeginInfo::default())
                .unwrap();
            let extent = vk::Extent2D {
                width: 2,
                height: 1,
            };
            transfer(
                dev,
                cmd,
                from,
                home,
                extent,
                Destination {
                    image: to,
                    extent,
                    final_layout,
                },
                true,
            );
            dev.end_command_buffer(cmd).unwrap();
            let commands = [cmd];
            let submit = [vk::SubmitInfo::default().command_buffers(&commands)];
            device.ctx.dev.with_present_queue(|queue| {
                dev.queue_submit(queue, &submit, vk::Fence::null()).unwrap();
                dev.queue_wait_idle(queue).unwrap();
            });
            dev.destroy_command_pool(pool, None);

            let mut pixel = [0u8; 8];
            region(&dst, false, pixel.as_mut_ptr(), 8);
            for (value, expected) in pixel.iter().zip(expected) {
                assert!(
                    value.abs_diff(expected) <= 1,
                    "unexpected BGRA pixels {pixel:?}"
                );
            }
            data.fill(0);
            region(&src, false, data.as_mut_ptr(), data.len());
            assert_eq!(data, original);
        }
    }
}
