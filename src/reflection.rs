//! Reflection and specialization share the same AIR function descriptor as pipeline creation.
use crate::{
    describe, ffi,
    objects::{get, pack, Graphics, Handle, Object, H},
    Result,
};
use std::{ffi::CStr, os::raw::c_char, ptr, slice};
use translator::{library::FunctionConstantValue, metal::DataType, reflection::Binding, Budget};

#[repr(C)]
pub struct Reflection {
    name: [u8; 256],
    index: u32,
    kind: u32,
    access: u32,
    flags: u32,
}

/// Extra fields for pipeline bindings. Keep Reflection stable for constants
/// and old clients of rm_reflect_function.
#[repr(C)]
pub struct BindingInfo {
    base: Reflection,
    alignment: u64,
    data_size: u64,
    data_type: u32,
    texture_type: u32,
    array_length: u32,
    depth_texture: u32,
}

/// One single sampler or array of samplers from a function's AIR layout.
#[repr(C)]
pub struct SamplerMember {
    index: u32,
    count: u32,
    offset: u64,
    stride: u64,
}

/// Return the top-level sampler ranges. Use the function's actual constants
/// and AIR offsets, including any gaps in the Metal argument indices.
#[no_mangle]
pub unsafe extern "C" fn rm_sampler_layout(
    h: H,
    index: u32,
    size_align: *mut u64,
    output: *mut SamplerMember,
    capacity: usize,
) -> i32 {
    ffi(-1, || {
        let Object::Function(desc) = &get(h)?.obj else {
            return Err("function required".into());
        };
        let layout = desc
            .function
            .argument_buffer_layout(index, &desc.constants, &Budget::standard())
            .map_err(describe)?;
        if size_align.is_null() || layout.members.len() > i32::MAX as usize
            || (!output.is_null() && capacity < layout.members.len())
        {
            return Err("invalid argument layout capacity".into());
        }
        for member in &layout.members {
            if member.ty != translator::bind::ArgumentType::Sampler
                || member.size != 8 || member.ids_per_element != 1
            {
                return Err("expected a sampler-only argument buffer".into());
            }
        }
        size_align.write(layout.encoded_length);
        size_align.add(1).write(layout.alignment);
        if !output.is_null() {
            for (i, m) in layout.members.iter().enumerate() {
                output.add(i).write(SamplerMember {
                    index: m.id,
                    count: m.count,
                    offset: m.offset,
                    stride: m.stride,
                });
            }
        }
        Ok(layout.members.len() as i32)
    })
}

#[repr(C)]
pub struct Constant {
    name: *const c_char,
    index: u32,
    kind: u32,
    bytes: *const u8,
    size: usize,
}

fn entry(name: &str, index: u32, kind: u32, access: u32, flags: u32) -> Result<Reflection> {
    if name.len() >= 256 || name.contains('\0') {
        return Err("invalid reflection name".into());
    }
    let mut out = Reflection {
        name: [0; 256],
        index,
        kind,
        access,
        flags,
    };
    out.name[..name.len()].copy_from_slice(name.as_bytes());
    Ok(out)
}

fn binding_entry(b: &Binding) -> Result<Reflection> {
    entry(
        b.name(),
        b.index(),
        b.binding_type().as_raw(),
        b.access().as_raw(),
        u32::from(b.is_used()) | (u32::from(b.is_argument()) << 1),
    )
}

fn binding_info(b: &Binding) -> Result<BindingInfo> {
    let mut row = BindingInfo {
        base: binding_entry(b)?,
        alignment: 0,
        data_size: 0,
        data_type: 0,
        texture_type: 0,
        array_length: 0,
        depth_texture: 0,
    };
    if let Some(buf) = b.buffer() {
        row.alignment = buf.buffer_alignment();
        row.data_size = buf.buffer_data_size();
        row.data_type = buf.buffer_data_type().as_raw();
    } else if let Some(shared) = b.threadgroup() {
        row.alignment = shared.threadgroup_memory_alignment();
        row.data_size = shared.threadgroup_memory_data_size();
    } else if let Some(texture) = b.texture() {
        row.data_type = texture.texture_data_type().as_raw();
        row.texture_type = texture.texture_type().as_raw();
        row.array_length = texture.array_length();
        row.depth_texture = u32::from(texture.is_depth_texture());
    }
    Ok(row)
}

fn binding_rows(bindings: &[Binding]) -> Result<Vec<BindingInfo>> {
    bindings.iter().map(binding_info).collect()
}

/// The caller owns the output. Return the UTF-8 byte count, including one NUL per
/// entry. A null output queries the size. Never return pointers into the library.
#[no_mangle]
pub unsafe extern "C" fn rm_library_names(h: H, output: *mut u8, capacity: usize) -> i32 {
    ffi(-1, || {
        let Object::Library(lib) = &get(h)?.obj else {
            return Err("library required".into());
        };
        let mut len = 0usize;
        for entry in lib.functions() {
            if entry.name.is_empty() || entry.name.contains('\0') {
                return Err("invalid library entry name".into());
            }
            len = len
                .checked_add(entry.name.len() + 1)
                .filter(|&n| n <= i32::MAX as usize)
                .ok_or("library entry names too large")?;
        }
        if !output.is_null() {
            if len > capacity {
                return Err("library names capacity exceeded".into());
            }
            let mut pos = 0;
            for entry in lib.functions() {
                let n = entry.name.len();
                ptr::copy_nonoverlapping(entry.name.as_ptr(), output.add(pos), n);
                pos += n;
                output.add(pos).write(0);
                pos += 1;
            }
        }
        Ok(len as i32)
    })
}

#[no_mangle]
pub unsafe extern "C" fn rm_reflect_function(
    h: H,
    query: u32,
    output: *mut Reflection,
    capacity: usize,
) -> i32 {
    ffi(-1, || {
        let Object::Function(desc) = &get(h)?.obj else {
            return Err("function required".into());
        };
        let budget = Budget::standard();
        let rows: Vec<Reflection> = match query {
            0 => {
                return Ok(desc
                    .function
                    .properties(&budget)
                    .map_err(describe)?
                    .function_type()
                    .as_raw() as i32)
            }
            1 => desc
                .function
                .function_constants_dictionary()
                .map_err(describe)?
                .into_values()
                .map(|c| {
                    entry(
                        c.name(),
                        c.index(),
                        c.data_type().as_raw(),
                        0,
                        u32::from(c.is_required()),
                    )
                })
                .collect::<Result<_>>()?,
            2 => rt::ComputePipelineDescriptor::new(rt::StageSource::Function((**desc).clone()))
                .reflection(&budget)
                .map_err(describe)?
                .bindings()
                .iter()
                .map(binding_entry)
                .collect::<Result<_>>()?,
            3 | 4 => {
                let properties = desc.function.properties(&budget).map_err(describe)?;
                let attributes = if query == 3 {
                    properties.vertex_attributes()
                } else {
                    properties.stage_input_attributes()
                };
                attributes
                    .unwrap_or_default()
                    .iter()
                    .map(|a| {
                        entry(
                            a.name(),
                            a.attribute_index(),
                            a.attribute_type().as_raw(),
                            0,
                            u32::from(a.is_active())
                                | (u32::from(a.is_patch_data()) << 1)
                                | (u32::from(a.is_patch_control_point_data()) << 2),
                        )
                    })
                    .collect::<Result<_>>()?
            }
            _ => return Err("unknown reflection query".into()),
        };
        if !output.is_null() {
            if rows.len() > capacity {
                return Err("reflection capacity exceeded".into());
            }
            ptr::copy_nonoverlapping(rows.as_ptr(), output, rows.len());
        }
        i32::try_from(rows.len()).map_err(describe)
    })
}

#[no_mangle]
pub unsafe extern "C" fn rm_reflect_compute(
    function: H,
    output: *mut BindingInfo,
    capacity: usize,
) -> i32 {
    ffi(-1, || {
        let h = get(function)?;
        let info = rt::ComputePipelineDescriptor::new(h.stage(function)?)
            .reflection(&Budget::standard())
            .map_err(describe)?;
        let n = i32::try_from(info.bindings().len()).map_err(describe)?;
        if !output.is_null() {
            if info.bindings().len() > capacity {
                return Err("compute reflection capacity exceeded".into());
            }
            let rows = binding_rows(info.bindings())?;
            ptr::copy_nonoverlapping(rows.as_ptr(), output, rows.len());
        }
        Ok(n)
    })
}

/// Return the vertex count and write the fragment count. Either stage's
/// buffer can be null to query its size. Validate both before writing either.
#[no_mangle]
pub unsafe extern "C" fn rm_reflect_render(
    device: H,
    vertex: H,
    fragment: H,
    graphics: *const Graphics,
    vs: *mut BindingInfo,
    fs: *mut BindingInfo,
    capacity: usize,
    fragment_count: *mut u32,
) -> i32 {
    ffi(-1, || {
        let h = get(device)?;
        if !matches!(h.obj, Object::Device) || fragment_count.is_null() {
            return Err("device and fragment count required".into());
        }
        let g = graphics.as_ref().ok_or("render descriptor required")?;
        let info = g
            .render_stages(h, vertex, fragment)?
            .reflection(&Budget::standard())
            .map_err(describe)?;
        let vertex = info.vertex_bindings();
        let fragment = info.fragment_bindings();
        if (!vs.is_null() && vertex.len() > capacity)
            || (!fs.is_null() && fragment.len() > capacity)
        {
            return Err("render reflection capacity exceeded".into());
        }
        let n = i32::try_from(vertex.len()).map_err(describe)?;
        let m = u32::try_from(fragment.len()).map_err(describe)?;
        let (v, f) = (binding_rows(vertex)?, binding_rows(fragment)?);
        if !vs.is_null() {
            ptr::copy_nonoverlapping(v.as_ptr(), vs, v.len());
        }
        if !fs.is_null() {
            ptr::copy_nonoverlapping(f.as_ptr(), fs, f.len());
        }
        fragment_count.write(m);
        Ok(n)
    })
}

#[no_mangle]
pub unsafe extern "C" fn rm_specialize_function(
    h: H,
    values: *const Constant,
    count: usize,
) -> *mut Handle {
    ffi(ptr::null_mut(), || {
        let host = get(h)?;
        let Object::Function(original) = &host.obj else {
            return Err("function required".into());
        };
        if count > 1024 || (count != 0 && values.is_null()) {
            return Err("invalid constant array".into());
        }
        let mut desc = original.clone();
        desc.specialized = true;
        for i in 0..count {
            let c = &*values.add(i);
            if c.bytes.is_null() || !(1..=128).contains(&c.size) {
                return Err("invalid constant size".into());
            }
            let ty = DataType::try_from(c.kind).map_err(describe)?;
            let value = FunctionConstantValue::new(ty, slice::from_raw_parts(c.bytes, c.size));
            desc.constants = if c.name.is_null() {
                desc.constants.with_index(c.index, value)
            } else {
                desc.constants
                    .with_name(CStr::from_ptr(c.name).to_str().map_err(describe)?, value)
            };
        }
        Ok(pack(&host.ctx, Object::Function(desc)))
    })
}
