//! Reflection and specialization share the same AIR function descriptor as pipeline creation.
use crate::{
    describe, ffi,
    objects::{get, pack, Handle, Object, H},
    Result,
};
use std::{ffi::CStr, os::raw::c_char, ptr, slice};
use translator::{library::FunctionConstantValue, metal::DataType, Budget};

#[repr(C)]
pub struct Reflection {
    name: [u8; 256],
    index: u32,
    kind: u32,
    access: u32,
    flags: u32,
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
                .map(|b| {
                    entry(
                        b.name(),
                        b.index(),
                        b.binding_type().as_raw(),
                        b.access().as_raw(),
                        u32::from(b.is_used()) | (u32::from(b.is_argument()) << 1),
                    )
                })
                .collect::<Result<_>>()?,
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
