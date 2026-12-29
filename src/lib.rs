//! C ABI used by the ReverseMolten C++ recording layer.
mod compiler;
mod encode;
mod managed;
mod objects;
mod reflection;
mod stages;
#[cfg(windows)]
mod swapchain;

use objects::Handle;
use std::{
    cell::RefCell,
    ffi::{c_char, CString},
    panic::{catch_unwind, AssertUnwindSafe},
};
type Result<T> = std::result::Result<T, String>;

thread_local! {
    static ERROR: RefCell<CString> = RefCell::new(CString::default());
}

fn ffi<T>(failure: T, call: impl FnOnce() -> Result<T>) -> T {
    let message = match catch_unwind(AssertUnwindSafe(call)) {
        Ok(Ok(result)) => return result,
        Ok(Err(msg)) => msg,
        Err(_) => "panic inside Vulkan backend".to_owned(),
    };
    ERROR.with(|slot| {
        *slot.borrow_mut() = CString::new(message.replace('\0', "?")).unwrap_or_default()
    });
    failure
}

fn describe(e: impl std::fmt::Debug) -> String {
    format!("{e:?}")
}

#[no_mangle]
pub extern "C" fn rm_last_error() -> *const c_char {
    ERROR.with(|e| e.borrow().as_ptr())
}

#[no_mangle]
pub unsafe extern "C" fn rm_destroy(h: *mut Handle) {
    if !h.is_null() {
        ffi((), || {
            drop(Box::from_raw(h));
            Ok(())
        });
    }
}
