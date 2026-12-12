//! Runtime compilation is opt-in via the source overload. No shell or PATH lookup.
use crate::Result;
use std::{
    fs,
    path::{Path, PathBuf},
    process::Command,
    sync::atomic::{AtomicU64, Ordering},
};
static NEXT: AtomicU64 = AtomicU64::new(0);
struct Scratch(PathBuf);
impl Drop for Scratch {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}
fn run(exe: &Path, dir: &Path, args: &[&str]) -> Result<()> {
    let mut cmd = Command::new(exe);
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x08000000);
    }
    let out = cmd
        .current_dir(dir)
        .args(args)
        .output()
        .map_err(|e| format!("{}: {e}", exe.display()))?;
    if !out.status.success() {
        return Err(format!(
            "{} ({})\n{}{}",
            exe.display(),
            out.status,
            String::from_utf8_lossy(&out.stderr),
            String::from_utf8_lossy(&out.stdout)
        ));
    }
    Ok(())
}
pub fn compile(src: &[u8], fast: bool) -> Result<Vec<u8>> {
    let tool = std::env::var_os("RM_METAL_BIN")
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from(r"C:\Program Files\Metal Developer Tools\macos\bin"));
    if !tool.is_absolute() {
        return Err("RM_METAL_BIN must be an absolute directory".into());
    }
    let dir = std::env::temp_dir().join(format!(
        "reverse-molten-{}-{}-{}",
        std::process::id(),
        std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap_or_default()
            .as_nanos(),
        NEXT.fetch_add(1, Ordering::Relaxed)
    ));
    fs::create_dir(&dir).map_err(crate::describe)?;
    let tmp = Scratch(dir);
    fs::write(tmp.0.join("library.metal"), src).map_err(crate::describe)?;
    let math = if fast {
        "-ffast-math"
    } else {
        "-fno-fast-math"
    };
    run(
        &tool.join("metal.exe"),
        &tmp.0,
        &[
            "-std=macos-metal2.3",
            "-target",
            "air64-apple-macosx13.0",
            math,
            "-c",
            "library.metal",
            "-o",
            "library.air",
        ],
    )?;
    run(
        &tool.join("metallib.exe"),
        &tmp.0,
        &["library.air", "-o", "library.metallib"],
    )?;
    fs::read(tmp.0.join("library.metallib")).map_err(crate::describe)
}
