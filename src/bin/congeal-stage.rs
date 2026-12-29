//! One bounded Vulkan pipeline compilation per process. The calling DLL sets
//! the process limits before sending a request on the input pipe.
fn main() -> std::process::ExitCode {
    use std::io::BufRead;
    let mut input = std::io::stdin().lock();
    if !matches!(input.fill_buf(), Ok(data) if !data.is_empty()) {
        return std::process::ExitCode::FAILURE;
    }
    let Ok(api) = rt::Instance::new(&[
        #[cfg(windows)]
        ash::khr::win32_surface::NAME,
    ]) else {
        return std::process::ExitCode::FAILURE;
    };
    match rt::serve_stage(
        &api,
        rt::DeviceOptions::default(),
        input,
        std::io::stdout().lock(),
    ) {
        Ok(()) => std::process::ExitCode::SUCCESS,
        Err(_) => std::process::ExitCode::FAILURE,
    }
}
