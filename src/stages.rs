//! Large Vulkan kernels compile out of process through the pinned runtime's
//! stage protocol. Retry only an explicit unfilled stage, never a driver error.
use crate::{describe, Result};
use std::collections::HashSet;

pub const STAGE_BYTES: u64 = 5 << 30;

// One kernel can need several variants at creation and more at dispatch.
// Keep retries bounded even on a full cache or a persistently evicted entry.
pub fn retry<T>(
    device: &rt::Device,
    mut make: impl FnMut() -> std::result::Result<T, rt::Error>,
) -> Result<T> {
    let mut seen = HashSet::new();
    loop {
        match make() {
            Ok(state) => return Ok(state),
            Err(rt::Error::StageUnfilled(request)) => {
                if seen.len() >= 16 || !seen.insert(request.clone()) {
                    return Err("unresolved Vulkan stage after helper fill".into());
                }
                fill(device, &request)?;
            }
            Err(error) => return Err(describe(error)),
        }
    }
}

#[cfg(not(windows))]
fn fill(_: &rt::Device, request: &rt::StageRequest) -> Result<()> {
    Err(describe(rt::Error::StageUnfilled(request.clone())))
}

#[cfg(windows)]
use bounded::fill;

#[cfg(windows)]
mod bounded {
    use super::{Result, STAGE_BYTES};
    use std::{
        ffi::OsString,
        mem::size_of,
        os::windows::{
            ffi::OsStringExt,
            io::{AsRawHandle, FromRawHandle, OwnedHandle},
            process::CommandExt,
        },
        path::PathBuf,
        process::{Child, Command, Stdio},
        ptr::{null, null_mut},
        sync::Mutex,
        time::Duration,
    };
    use windows_sys::Win32::{
        Foundation::WAIT_OBJECT_0,
        System::{
            JobObjects::*,
            LibraryLoader::*,
            Threading::{WaitForSingleObject, CREATE_NO_WINDOW},
        },
    };

    const TIMEOUT: Duration = Duration::from_secs(600);
    static SLOT: Mutex<()> = Mutex::new(());

    // Resolve relative to the loaded backend. Never search the guest bundle,
    // PATH, the current working directory or a guest-controlled filename.
    fn helper_path() -> Result<PathBuf> {
        let mut module = null_mut();
        let mut filename = vec![0u16; 32768];
        let count = unsafe {
            if GetModuleHandleExW(
                GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS
                    | GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
                helper_path as *const () as *const u16,
                &mut module,
            ) == 0
            {
                return Err("cannot locate stage backend".into());
            }
            GetModuleFileNameW(module, filename.as_mut_ptr(), filename.len() as u32) as usize
        };
        if count == 0 || count >= filename.len() {
            return Err("invalid stage backend path".into());
        }
        let mut file = PathBuf::from(OsString::from_wide(&filename[..count]));
        file.set_file_name("congeal-stage.exe");
        if !file.is_absolute() || !file.is_file() {
            return Err("missing congeal-stage.exe beside the Vulkan backend".into());
        }
        Ok(file)
    }

    fn job() -> Result<OwnedHandle> {
        unsafe {
            let handle = CreateJobObjectW(null(), null());
            if handle.is_null() {
                return Err("stage job creation failed".into());
            }
            let owned = OwnedHandle::from_raw_handle(handle);
            let mut limits = JOBOBJECT_EXTENDED_LIMIT_INFORMATION::default();
            limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
                | JOB_OBJECT_LIMIT_PROCESS_MEMORY
                | JOB_OBJECT_LIMIT_ACTIVE_PROCESS;
            limits.BasicLimitInformation.ActiveProcessLimit = 1;
            limits.ProcessMemoryLimit = STAGE_BYTES as usize;
            if SetInformationJobObject(
                handle,
                JobObjectExtendedLimitInformation,
                (&limits as *const JOBOBJECT_EXTENDED_LIMIT_INFORMATION).cast(),
                size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
            ) == 0
            {
                return Err("stage job limits failed".into());
            }
            Ok(owned)
        }
    }

    struct Guard(Child);
    impl Drop for Guard {
        fn drop(&mut self) {
            let _ = self.0.kill();
            let _ = self.0.wait();
        }
    }

    fn monitor(mut child: Guard, timeout: Duration) -> Result<()> {
        let status =
            unsafe { WaitForSingleObject(child.0.as_raw_handle(), timeout.as_millis() as u32) };
        if status != WAIT_OBJECT_0 {
            return Err("stage helper timed out or wait failed".into());
        }
        if !child.0.wait().is_ok_and(|s| s.success()) {
            return Err("stage helper exited unsuccessfully".into());
        }
        Ok(())
    }

    pub(super) fn fill(device: &rt::Device, request: &rt::StageRequest) -> Result<()> {
        let _permit = SLOT.lock().unwrap_or_else(|p| p.into_inner());
        let program = helper_path()?;
        let job = job()?;
        let mut child = Guard(
            Command::new(&program)
                .current_dir(program.parent().ok_or("missing stage directory")?)
                .creation_flags(CREATE_NO_WINDOW)
                .stdin(Stdio::piped())
                .stdout(Stdio::piped())
                .stderr(Stdio::null())
                .spawn()
                .map_err(|_| "stage helper failed to start")?,
        );
        if unsafe { AssignProcessToJobObject(job.as_raw_handle(), child.0.as_raw_handle()) } == 0 {
            return Err("cannot limit the stage helper".into());
        }
        let input = child.0.stdin.take().ok_or("missing stage input")?;
        let output = child.0.stdout.take().ok_or("missing stage output")?;
        // The monitor owns the process. Closing its pipes unblocks fill_stage
        // even if the driver hangs while compiling or returns a partial reply.
        let monitor = std::thread::Builder::new()
            .name("stage-watch".into())
            .spawn(move || monitor(child, TIMEOUT))
            .map_err(|_| "stage monitor failed to start")?;
        let reply = device.fill_stage(request, input, output);
        monitor.join().map_err(|_| "stage monitor failed")??;
        let spans = reply.map_err(|e| format!("stage fill failed: {e:?}"))?;
        if std::env::var_os("RM_STAGE_LOG").is_some() {
            eprintln!(
                "Congeal | Vulkan stage weight {} compiled in {} ms",
                request.weight(),
                spans.compile_nanos / 1_000_000
            );
        }
        Ok(())
    }
}
