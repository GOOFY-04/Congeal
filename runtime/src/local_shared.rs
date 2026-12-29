// SPDX-License-Identifier: LGPL-3.0-or-later
// Preserve the allocator's normal charge, mapping and cleanup on each try.
// The ring's type is device-local, host-visible and coherent. Keep ordinary
// pool blocks and devices with unified memory on the original path.
fn make_allocation(
    core: &Core,
    class: MemoryClass,
    len: u64,
    site: Option<Site>,
) -> Result<Allocation, Error> {
    if class == MemoryClass::Shared
        && matches!(site, Some(Site::SharedTake))
        && len > ALLOCATION_LEN
        && !core.unified_memory()
        && core.coherence.is_none()
        && core.device_local & (1 << core.memory_types.shared) == 0
        && std::env::var_os("RM_LOCAL_SHARED").as_deref() == Some(std::ffi::OsStr::new("1"))
    {
        match make_typed_allocation(core, class, len, site, Some(core.memory_types.ring)) {
            Err(Error::Vulkan {
                result: vk::Result::ERROR_OUT_OF_DEVICE_MEMORY
                    | vk::Result::ERROR_OUT_OF_HOST_MEMORY
                    | vk::Result::ERROR_MEMORY_MAP_FAILED,
                ..
            }) => {}
            result => return result,
        }
    }
    make_typed_allocation(core, class, len, site, None)
}
