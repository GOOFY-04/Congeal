# Congeal C++ SDK

The SDK exposes a C++17 subset of Metal and Foundation on Windows x64. The package and binary names retain `ReverseMolten` so existing integrations continue to work. Start with the [Studio walkthrough](../README.md#run-the-studio-example).

## Build options

Run `.\build.ps1` in the repository root. The default build produces both C++ front ends. Choose `-Frontend GNU` for MinGW-w64 or `-Frontend MSVC` for Visual Studio 2022 with the x64 C++ tools. The Rust backend uses `stable-x86_64-pc-windows-gnu` in both cases. Use `-Offline` once Cargo dependencies are cached. Use `-SkipShaders` if you already have a compatible library and want to skip compiling the Studio shader.

The build generates the following files under `dist/`.

| Path | Purpose |
| --- | --- |
| `include/Metal/Metal.hpp` | C++ API entry point |
| `bin/reverse_molten.dll` | Rust backend that loads the system Vulkan loader |
| `lib/ReverseMoltenCpp.lib` and `lib/reverse_molten.lib` | MSVC x64 Release `/MD` front end and DLL import library |
| `lib/libReverseMoltenCpp.a` and `lib/libreverse_molten.dll.a` | MinGW-w64 front end and DLL import library |
| `examples/Studio.cpp` and `examples/Studio.metal` | Example host and shader source |
| `bin/Studio.exe` and `bin/Studio-gnu.exe` | MSVC and MinGW examples that share `bin/Studio.metallib` |

Match the front end to your compiler. MSVC builds require the x64 Visual C++ runtime. Update headers, libraries and DLL together. Recompile clients that still use the older single-color attachment descriptors. The current descriptors have eight slots.

## CMake

Set `ReverseMolten_DIR` to the SDK directory containing `ReverseMoltenConfig.cmake`. With an existing application target named `myApp`, link the front end and copy the runtime beside the executable.

```cmake
find_package(ReverseMolten CONFIG REQUIRED)
target_link_libraries(myApp PRIVATE ReverseMolten::Metal)
add_custom_command(TARGET myApp POST_BUILD
    COMMAND ${CMAKE_COMMAND} -E copy_if_different
    "$<TARGET_FILE:ReverseMolten::Runtime>" "$<TARGET_FILE_DIR:myApp>")
```

Use a matching Release configuration. Include only one implementation of the Metal C++ headers in a translation unit.

## Devices and shaders

- The default device is the first eligible non-CPU Vulkan device in enumeration order. A laptop may select its integrated GPU. Use `MTL::CreateDeviceAtIndex(i)` to select an adapter explicitly.
- `Device::newLibrary(path, error)` and `newLibraryFromBytes` take supported metallib or AIR input. The backend translates shaders and chooses bindings for the selected Vulkan device at pipeline creation.
- `Device::newLibrary(source, options, error)` uses the Windows Metal tools to build a temporary macOS MSL 2.3 library with the requested fast-math setting. Pass only trusted, self-contained source. Set `RM_METAL_BIN` to the compiler directory if necessary.
- Disk caching is off by default. Set `RM_PIPELINE_CACHE` to a dedicated writable directory to enable it.

## Studio command sequence

[Studio.cpp](../examples/Studio.cpp) records four stages into a single command buffer.

1. A blit copies a palette from a shared buffer into a private buffer.
2. A compute kernel reads that buffer and writes an RGBA16Float texture.
3. A full-screen triangle samples the intermediate texture and renders to a BGRA8Unorm attachment.
4. A blit copies the result to shared memory. The CPU waits for completion and writes a BMP.

The first argument selects the shader library and the second selects the output file. The defaults are `Studio.metallib` and `Studio.bmp` in the working directory. Existing output is overwritten.

## Recording and lifetime rules

Record a command buffer on one thread with one encoder open at a time. Call `endEncoding()` before opening the next encoder. The C++ front end retains bound resources, copies 1–4096 bytes passed to `setBytes` immediately and snapshots attachments when the render encoder is created. At `commit()`, the backend processes the encoders in order and handles Vulkan dependencies and barriers. Events may require separate GPU submissions.

If recording or submission fails, `commit()` throws and no completion notification is issued. For accepted submissions, use `waitUntilCompleted()` or inspect `status()` in the callback to detect GPU errors. Callbacks run on a device completion thread. Waiting for later submissions from that thread can stall progress.

Create an `NS::AutoreleasePool` on each calling thread and drain nested pools in reverse order each frame. Use `NS::TransferPtr` for owned `new`, `alloc` or `Create` results and `NS::RetainPtr` for objects that must survive a pool. Synchronize CPU access to shared storage. Private buffers return a null pointer from `contents()`. Wait for outstanding GPU work and release resources before exiting.

`RMRecord` contains process-local pointers. It cannot be serialized or sent over a network.
