# Compare native Metal and Congeal

[compare_metal.py](../tools/compare_metal.py) runs the same shader sources and test inputs on two GPUs. It checks each readback against an independent expected result and compares actual bytes across hosts. The Mac serves as a reference for these tests only. Normal use of Congeal needs no remote host.

## Run from Windows

Use the Windows [SDK prerequisites](../README.md#run-the-studio-example), Python 3.10 or newer and OpenSSH. The Mac needs Apple Silicon, command line developer tools with `xcrun clang`, the Metal framework and a working GPU. The tests use runtime shader compilation on macOS. They can run without the offline `metal` and `metallib` executables on the Mac.

Configure your own SSH alias and verify its host key and noninteractive sign-in first. Replace `metal-reference` with that alias. Keep hostnames and credentials out of the repository.

```powershell
.\build.ps1 -Frontend GNU
$env:CONGEAL_MAC = 'metal-reference'
python tools/compare_metal.py --gpu 'RTX 4060'
```

The default run includes all source-based tests. Use `--host` to override the host alias and `--dll` to test a different build of `reverse_molten.dll`. The script copies the DLL to a temporary directory before loading it. Use `--core` to omit both texture-view tests when comparing an earlier build without that API. Each probe has a 180-second timeout by default.

## What crosses the network

The controller sends a small tar stream over one SSH connection with strict host-key checking and batch mode. It includes the [native Objective-C harness](../tests/dual_native.m), [shared fixture header](../tests/dual_fixture.h) and the three shaders below. The optional Xcode run adds one verified library. Application bundles, local build directories, SSH credentials and Windows DLLs stay off the wire.

The Mac compiles and runs the harness in a temporary directory. A shell trap removes the test files on exit. Metal compiles the shaders with MSL 2.3 and 3.0 and returns binary GPU readbacks over SSH. The [Windows probe](../tests/dual_vulkan.cpp) uses MinGW-w64 and the Congeal C ABI with local MSL 2.3 compilation. These tests exercise GPU translation and execution directly. They do not load a guest Mach-O or exercise Objective-C dispatch on Windows.

## What is measured

| Fixture | Check |
| --- | --- |
| [Resource selection](../tests/handle_joins.metal) | Compare all 128 `float4` results for nested texture selection, two arrays and a local resource table. Each kernel uses both nearest and linear filtering across two passes. |
| [Indirect drawing](../tests/indirect.metal) | A compute kernel writes arguments for 500,000 non-indexed and 500,000 indexed instances. Compare all 2,073,600 BGRA8 pixels and check the GPU-written `__METAL_VERSION__` word against the requested dialect. |
| [Render attachments](../tests/dual_vulkan.cpp) | Clear mip 1, slice 1 of a two-layer RGBA32Float texture. Read the result through a 2D view and verify that adjacent slices and mip levels remain unchanged. |
| [Shared texture views](../tests/dual_views.metal) | Write through the same view from a compute shader, read the parent and check the adjacent subresources again. Update a texel in the parent, drop the parent handle and read the view on the GPU. |
| [Private heap views](../tests/dual_views.metal) | Clear a 2D view of a placement-heap texture as a render attachment. Read back the parent's mip through a blit. Clear the parent, release parent and heap handles, then read the view in a compute kernel. |

These inputs use exactly representable values. A one-bit difference is a failure. Both compilers and GPU implementations can differ for other workloads. The million-instance test is a synthetic rasterization test and provides no GravityMark score or measured scene frame.

## Optional shared MSL 3.0 library

To isolate the two backends from differences in source compilation, use a trusted artifact from the [macOS workflow](../.github/workflows/metal.yml). Extract its contents to `target/macos-metal/reference`. Provide the SHA-256 of `manifest.json` from a trusted build record.

```powershell
python tools/compare_metal.py --xcode-3 target/macos-metal/reference --manifest-sha256 $env:TRUSTED_MANIFEST_SHA256
```

The tool verifies the manifest digest, `tests/indirect.metal` digest, library metadata and library digest before sending `indirect-3.0-fast.metallib`. Both GPUs load the same binary and independently produce another image and version word. If omitted, the digest defaults to the pinned Xcode 16.4 artifact also used in [xcode_guest.py](../tests/xcode_guest.py). This test exercises precompiled MSL 3.0 input on Windows. It does not enable MSL 3.0 source compilation there.

## Results

On 2026-12-15 an Apple M3 and an NVIDIA GeForce RTX 4060 Laptop GPU passed 83 source-based checks. With the shared Xcode 16.4 MSL 3.0 library they passed all 89 checks. The shader returned 230 for MSL 2.3 and 300 for MSL 3.0. The 1920 × 1080 BGRA8 image SHA-256 was `fc2dd5f17c2c19387e8d5981b7a94eaed205aa3bbc073d39a0b4366cb7c1c6b1` on both devices in every run.

Each run writes a JSON report under `target/differential/`. The default file is `all.json`. Other modes use `core.json` or add the `-xcode3` suffix. Reports contain GPU names, input and DLL hashes, and the size, digest and mismatch count of each check. Failures include the first differing lane or pixel as raw bytes. The process returns nonzero for setup errors, truncated output or mismatches. To test failure detection offline, run `python tests/dual_compare.py`.
