# Scion comparison on Windows x64

On 15 December 2026 we tested [Scion](https://github.com/inigo99/scion) with the same macOS binaries used by Congeal's [Pebble](../pebble-lab/ARM64.md) and [GravityMark](../GRAVITYMARK.md) tests. The Scion build executed an ARM64 Metal control on an RTX 4060 Laptop GPU. Neither application reached a rendered scene through Scion in these runs.

## Build and controls

- We built the Windows host, launcher and patched Dynarmic A64 backend from [Scion v0.3.0](https://github.com/inigo99/scion/tree/86d31e817577e3e647cac49eb7182cf762bd4fc0) with MinGW-w64 GCC 14.2, CMake and Ninja. Clang and LLD 21.1.8 in WSL2 built the ARM64 guest libraries for libSystem, libc++, libobjc, Foundation, AppKit, Metal, AudioToolbox and GameController with Scion's headers and LLVM 18.1.8 runtime sources. The Windows executable ran outside WSL.
- This was a **mixed build**. The v0.3.0 release had no Windows archive at test time. We used the Swift libraries and the two host DLLs, `scion-metal.dll` and `scion-msl.dll`, from the [v0.2.0 Windows release](https://github.com/inigo99/scion/releases/tag/v0.2.0). The SHA-256 of the archive matched GitHub's published digest. The two source tags have identical `src/metal` trees and identical Indium and Clang patches. The Swift overlays can differ. The [upstream build guide](https://github.com/inigo99/scion/blob/86d31e817577e3e647cac49eb7182cf762bd4fc0/docs/building.md) describes the separation of the components.
- As a control we compiled the upstream [ARM64 runtime MSL test](https://github.com/inigo99/scion/blob/86d31e817577e3e647cac49eb7182cf762bd4fc0/tests/metal/msl.m). Both locally compiled hosts passed its compute, reduction, texture and render checks on the NVIDIA GPU with `METAL MSL OK` and exit status 0. The v0.2.0 build also passed on integrated Intel graphics. This checks that the GPU path is operational before testing applications.

## What happened

| Input | Default Objective-C behavior on the v0.3.0 build | With `SCION_TOLERANT=1` |
| --- | --- | --- |
| Pebble 1.0.6 | AppDelegate initialization, then signal 11 and exit 139 before any host Metal operation. | Same stop. |
| GravityMark 1.89 | Read 313 entries from the data archive, selected the RTX 4060, requested a 1920 × 1080 Metal window and logged 12 host Metal operations. An unrecognized `supportsCounterSampling:` message to `_MWDevice` raised `NSInvalidArgumentException` and the application exited with 134. | Logged 108 host Metal operations. `newRenderPipelineStateWithDescriptor:options:reflection:error:` was unavailable and the canvas pipeline failed. After `Creating SceneManager` the application reported that `Async::getNumCores()` could not obtain the CPU count, then exited with 1. |

Scion's [tolerant mode](https://github.com/inigo99/scion/blob/86d31e817577e3e647cac49eb7182cf762bd4fc0/docs/environment.md) returns zero for unrecognized Objective-C messages. It is useful for finding later failures. Metal operation counts include queries and resource creation. They cannot establish that a frame rendered or provide a benchmark score.

A separate diagnostic build tracked unresolved imports individually. At the Pebble fault, register `x0` held the placeholder for `_OBJC_CLASS_$_AVAudioEngine`. This identifies a missing dependency at the crash site. Other unresolved imports remain. The application and its shaders were unchanged.

For comparison we also built the [v0.2.0 host](https://github.com/inigo99/scion/tree/da5b28981b7db6bdda7cb3e082491c840da73474), Dynarmic and six guest frameworks locally, retaining that release's libSystem, libc++, Swift and host DLLs. Both this build and the stock v0.2.0 archive stopped at the Pebble delegate and exited after GravityMark printed its build version, before any host Metal operations.

## Inputs and reproduction

Use trusted applications. We copied each bundle, hashed every file relative to the bundle and checked both the original and the copy before and after the runs. All 8 Pebble files and 31 GravityMark files matched. These are the SHA-256 values of the executables and the engine library.

| File | SHA-256 |
| --- | --- |
| `Pebble` | `cd5cc912b4674b5f8cbbffbed09fc11e81a7357e38f8776e73a44d780b2f72b7` |
| `GravityMark` | `3dfbcf93aee88beaaa71278d5931de939f73307081bff1899b4e8a69b5006fc0` |
| `libTellusim_arm64.dylib` | `062ecf052e2097d52e5e2736750dd34222fac57ebc4b9ba968d1a708fc4290d0` |

Use a fresh PowerShell session with `scion.exe` on `PATH` and change to each copied bundle's `Contents/MacOS` directory before its command. For the NVIDIA tests we selected the NVIDIA Vulkan driver in the child process with `VK_DRIVER_FILES`. Confirm the device name in the output on multi-GPU systems. Keep raw traces private because they can include host paths.

```powershell
$env:SCION_ARCH = 'arm64'
$env:SCION_AUDIO_NULL = '1'
$env:SCION_METAL_INFO = '1'
$env:SCION_METAL_TRACE = '1'

# Run from Pebble.app/Contents/MacOS
scion.exe .\Pebble

# Run from GravityMark_1.89.app/Contents/MacOS
scion.exe .\GravityMark -metal -width 1920 -height 1080 -asteroids 1000000 -fullscreen 0 -temporal 1 -vsync 0 -raster 0 -meshlet 0 -raytracing 0 -nosensors 1 -sensors 0 -benchmark 1 -count 1 -close 1
```

For binding and selector traces, set `SCION_TRACE=1` and `SCION_TRACE_MSG=1`. Repeat with `SCION_TOLERANT=1` for the diagnostic comparison. No application binaries, upstream Scion binaries or machine-specific traces are included here.
