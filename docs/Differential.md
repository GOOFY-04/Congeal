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

## System Metal archives

[compare_archive.py](../tools/compare_archive.py) sends three in-tree shaders through the [system archive builder](Launcher.md#building-with-the-system-metal-compiler), then runs the native reference with the same dialect and math mode as each archived library. The Windows probe loads the AIR directly and renders on the selected Vulkan device. The default compares MSL 2.3 and 3.0. `--extended` adds 2.4, 3.1, 3.2 and 4.0 and requires a Mac that supports them.

```powershell
python -I -B tools/compare_archive.py --host metal-reference --gpu 4060 --extended --save target/differential/archives.json
```

On 2026-12-27 the extended test passed on an Apple M3 paired separately with an RTX 4060 Laptop GPU and Intel integrated graphics. Each comparison used 36 libraries and 612 checks. These comprise 17 outputs × 6 dialects × 2 math modes × 3 comparisons (Metal to CPU, Vulkan to CPU, Vulkan to Metal). All six dialect markers came from the GPU. Every 1080p draw produced the same pixels. This measures the selected fixtures only. In particular, the resource test exercises two-array and nested choices that an earlier AIR pass rejected when the compiler represented the handle as a single-use 64-bit integer.

## One ARM64 program on both hosts

[compare_compute.py](../tools/compare_compute.py) sends just [dual_compute.m](../tests/dual_compute.m) to a trusted Apple Silicon Mac. Clang builds a standalone ARM64 macOS 13 executable there. The Mac verifies its signature, runs it on Metal and returns the binary, native readbacks and three file digests over SSH. The local tool checks all digests and passes the unchanged Mach-O to the normal Congeal launcher. Both platforms compile the same MSL 2.3 source at runtime. The report checks the loaded ARM64 image, 19 submissions, 20 dispatches, exact grids and 133,379 requested threads. Neither host receives a commercial application or its shaders. Both temporary directories are removed after the test.

```powershell
$env:CONGEAL_MAC = 'metal-reference'
python -I -B tools/compare_compute.py --gpu 4060 --native-imports --save target/differential/nvidia.json
python -I -B tools/compare_compute.py --gpu Intel --save target/differential/intel.json
```

Add `--archive-3` for a matched MSL 3.0 run. The controller also sends the shader literal from the same in-tree file to the system archive builder. Windows runs the unchanged ARM64 binary with the manifest, an empty disk cache and the local compiler disabled. Each atomic record includes a GPU-generated language marker. The test rejects a marker from the wrong dialect even when all other fields agree.

On an Apple M3, an RTX 4060 Laptop GPU with native imports and Intel integrated graphics with Python imports, both the local MSL 2.3 and archived MSL 3.0 runs matched. The two 8,192-byte tree reductions and 1,088-byte threadgroup test agreed byte for byte with independent CPU calculations. These controls check intermediate rounding, synchronization, the last group of three lanes and 52 untouched bytes. The 32-lane reduction returns 16 when summed and the 64-lane reduction returns zero for the same input.

A separate kernel appends one 12-byte record per group via an atomic counter. It binds the counter and table to different offsets of the same shared buffer. Each host ran eight trials each at 32 and 64 threads per group. All 16 trials per GPU had the expected count, record values, multiplicities and untouched bytes. All 16 paired raw tables differed on each Windows GPU. Ordering varied even on the native Mac. The report keeps raw equality separate from the order-independent check. This control illustrates why the two checks can disagree. It does not validate an application's private buffer layout.

The launcher also [replays](Launcher.md#replaying-compute-on-identical-inputs) the first four submissions on separate buffers. The three deterministic commands must match exactly. The first atomic append can change order. Local input names and guest bytes stay out of the JSON report.

## Split render libraries in the same ARM64 application

[compare_render.py](../tools/compare_render.py) builds [one small Objective-C program](../tests/dual_render.m) on an Apple Silicon host. It uses the same SSH and temporary-file protocol as the compute test. Only this in-tree fixture and its two pinned shader requests are eligible for remote compilation. The first Windows launch runs with the MSL 2.3 ceiling to capture the original 3.0 requests. The fragment library arrives before the vertex library. The program sets up a float2 attribute at index 2 in buffer 1 and draws two instances of a triangle strip.

```powershell
$env:CONGEAL_MAC = 'metal-reference'
python -I -B tools/compare_render.py --gpu 4060 --native-imports --save target/differential/render-nvidia.json
python -I -B tools/compare_render.py --gpu Intel --save target/differential/render-intel.json
```

The compiler uses the observed pipeline pair to compile the fragment stage, then removes the extra vertex entry after verifying its identity. Each resulting library exposes just the original entry. The final Windows launch disables the local compiler and checks both manifest hits and the ARM64 image digest.

The BGRA8 target is 64 × 32. Blue and red encode the fragment and vertex MSL versions independently. Green distinguishes the two instances and alpha selects the upper half using fragment position. The test checks every pixel against a CPU reference, including the different 2.3 control. With the same ARM64 executable, the Apple M3, NVIDIA RTX 4060 Laptop GPU and Intel integrated graphics produced the same 8,192 bytes at MSL 3.0. The SHA-256 was `4de1c9b0066523af1597b0abb431eb6bb7c9dd61fc99378ef1ac0e12c3930bc4`. This covers two simple separate libraries and a specific vertex input layout.

### Dynamic vertex strides

Use `python -I -B tools/compare_render.py --strided --native-imports --gpu 4060` with the SSH alias and SDK configured above. This mode requests `--guest-macos 14.0` for the guest availability check. The same ARM64 executable on the default 13.0 profile took its unsupported branch and returned 19 before any draw. The normal and indirect fixtures still use 13.0.

Four successive draws supply strides of 12, 16, 20 and 24 bytes using [four vertex binding commands](https://developer.apple.com/documentation/metal/vertex-shader-resource-preparation-commands). They cover an initial offset, moving that offset, copying inline vertices and an array with a static slot. Each draw covers six rows. Two clear rows follow each strip. The test checks all 2,048 pixels, including the 512 untouched pixels. The MSL 3.0 program on an Apple M3, an RTX 4060 Laptop GPU and Intel integrated graphics yielded the same SHA-256 of `0c503387b4cd45ea56c5f2ff5e7481e180140e6015c7d5fb7338a107aaca7764`. The RTX 4060 also passed with native imports disabled. Each Windows launch checked a separate MSL 2.3 control.

### Repeated indirect draws

Add `--indirect` to the render commands to run 1,024 plain and 1,024 indexed indirect draws in one encoder. The fixture assigns each command a pixel and permutes argument offsets. Selected commands use zero instances so that the clear value must survive. The indexed half also uses an index buffer offset, a first index, a base vertex and a base instance. Both cases use the same shaders as the direct draw.

The Apple M3, RTX 4060 Laptop GPU and Intel integrated graphics returned identical BGRA bytes for the same ARM64 program with MSL 3.0. The output SHA-256 was `c8dc0ceeb1ef37798c25fac01e68fd4466333c922104a3fadb8a3b8734bdb676`. With `--native-imports`, both Windows devices recorded 2,046 batched messages and two ordinary sends. The checker also requires the MSL 2.3 control to match its own expected pixels.

### Repeat an Apple reference offline

Use `--save-reference NEW_DIR` with a live run of [compare_render.py](../tools/compare_render.py) to retain the trusted ARM64 test executable, original Metal pixels, exact MSL 3.0 libraries and their manifests locally. The directory includes a Git ignore rule. Save the printed SHA-256 separately. Only use bundles you built on a trusted Mac. A checksum binds the files to that result but cannot authenticate the person who supplied the checksum.

```powershell
$folder = 'target/differential/my-indirect'
$report = 'target/differential/my-indirect-live.json'
python -I -B tools/compare_render.py --host metal-reference --indirect --gpu 4060 --native-imports --save-reference $folder --save $report
if ($LASTEXITCODE) { throw 'Reference comparison failed' }
$pin = (Get-Content -Raw -LiteralPath $report | ConvertFrom-Json).referenceSha256
python -I -B tools/compare_render.py --reuse-reference $folder --reference-sha256 $pin --indirect --gpu Intel --native-imports
```

Repeat with the same mode on another device or with a different backend. Each mode needs its own reference. The offline path checks the local test source, mode, executable, Apple readback, library manifest and libraries, then copies the executable to a temporary directory. It ignores `CONGEAL_MAC`, rejects an explicit host and stops on a missing or changed file. The Windows MSL 2.3 control still needs the local compiler. The MSL 3.0 pass disables compilation and requires every original request to hit the validated archive. A report with `offlineReference: true` compares against saved native results.

With the contiguous draw path at `595eb3c`, the indirect test used a single M3 reference for four offline comparisons. Both the RTX 4060 Laptop GPU and Intel integrated graphics matched all 2,048 pixels with and without native imports. The native path grouped 2,046 of 2,048 sends on both devices. Both paths passed all logical draws to the backend. Direct draws and dynamic strides also matched exactly. The four-attachment checks below retain separate error counts.

## Four color attachments and depth

[dual_gbuffer.m](../tests/dual_gbuffer.m) uses three separate MSL libraries, a scissored triangle at depth 0.25 and a second triangle behind the clear depth. The five formats match a four-target pipeline observed in GravityMark. The probe uses original test code and no application assets. A compute kernel reads all attachments before a blit saves their stored bytes. The 64 × 8 frame has 300 covered pixels and 212 cleared pixels.

```powershell
python -I -B tools/compare_render.py --gbuffer --gpu 4060 --native-imports
python -I -B tools/compare_render.py --gbuffer --gpu Intel --native-imports
```

[The CPU reference](../tools/deferred_readback.py) checks all 14,336 attachment bytes and 40,960 compute bytes for each device. HDR data includes negative values and highlights up to 28. The reference accepts both adjacent integer codes only at the exact halfway input 0.5 in two normalized channels. The shader read must recover the actual stored code. A nonzero `x / (x + 1)` result may differ by one unit in the last place (ULP) from the correctly rounded value. The test requires exact values elsewhere and records all byte differences separately. It checks the shader language marker in both the fragment and compute stages, including the MSL 2.3 control.

On 2026-12-27 the same ARM64 executable ran on an Apple M3 and two Windows GPUs with MSL 3.0. Each cell counts pixels with different raw values relative to the M3, except for the final column.

| GPU | RGBA16Float | RGBA16Unorm | RGB10A2Unorm | RGBA8Unorm | Depth32Float | Curve | Total different bytes |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| RTX 4060 Laptop GPU | 0 | 36 | 36 | 0 | 0 | 36 | 396 |
| Intel integrated graphics | 0 | 0 | 0 | 0 | 0 | 36 | 36 |

NVIDIA stored 32767 and 511 at the halfway inputs where Apple and Intel stored 32768 and 512. Both Windows GPUs differed from the M3 by one ULP at 36 curve samples. The NVIDIA result repeated with the Python import path. These are bounded comparisons. Neither Windows result was byte-identical to the entire native output. The probe verifies a format combination, leaving full scene lighting and native benchmark parity open.

## HDR highlights and sRGB

[dual_highlights.m](../tests/dual_highlights.m) draws a 256 × 16 ramp spanning −8 through 1012. All RGB inputs are exactly representable as half floats. Two further draws read the same RGBA16Float texture. Both clamp negative channels to zero and apply `x / (1 + x)`. One outputs linear color to BGRA8Unorm_sRGB. The other applies the sRGB transfer function explicitly and writes BGRA8Unorm. Alpha carries a language version marker. A blit returns all 65,536 bytes.

```powershell
python -I -B tools/compare_render.py --highlights --gpu 4060 --native-imports --save-reference target/hdr-m3 --save target/hdr-m3.json
$pin = (Get-Content -Raw target/hdr-m3.json | ConvertFrom-Json).referenceSha256
python -I -B tools/compare_render.py --highlights --gpu Intel --native-imports --reuse-reference target/hdr-m3 --reference-sha256 $pin
```

The live test uses the configured SSH host. The offline command needs only the saved reference and trusted digest. [The independent calculation](../tools/highlight_readback.py) requires exact half-float and alpha results, and at most one code of error in each RGB channel. A local MSL 2.3 control also checks the version marker. Each MSL 3.0 replay used four original libraries with no version fallback.

All 4,096 raw HDR pixels matched the Apple M3 on both Windows adapters. Counts below are individual RGB channel differences out of 12,288 per path. The mean is the signed difference from the M3 in 8-bit codes. Replaying the same saved reference on NVIDIA reproduced the live results.

| Device | Conversion | Brighter | Darker | Max absolute difference | Mean |
| --- | --- | ---: | ---: | ---: | ---: |
| RTX 4060 Laptop GPU | Hardware sRGB | 453 | 415 | 1 | +0.0031 |
| RTX 4060 Laptop GPU | Explicit sRGB | 0 | 310 | 1 | −0.0252 |
| Intel integrated graphics | Hardware sRGB | 468 | 968 | 1 | −0.0407 |
| Intel integrated graphics | Explicit sRGB | 0 | 18 | 1 | −0.0015 |

The ramp tests the render target and conversion stages. It does not reproduce a game's exposure adaptation, lighting, bloom, temporal history or the desktop compositor.

## Results

On 2026-12-15 an Apple M3 and an NVIDIA GeForce RTX 4060 Laptop GPU passed 83 source-based checks. With the shared Xcode 16.4 MSL 3.0 library they passed all 89 checks. The shader returned 230 for MSL 2.3 and 300 for MSL 3.0. The 1920 × 1080 BGRA8 image SHA-256 was `fc2dd5f17c2c19387e8d5981b7a94eaed205aa3bbc073d39a0b4366cb7c1c6b1` on both devices in every run.

Each run writes a JSON report under `target/differential/`. The default file is `all.json`. Other modes use `core.json` or add the `-xcode3` suffix. Reports contain GPU names, input and DLL hashes, and the size, digest and mismatch count of each check. Failures include the first differing lane or pixel as raw bytes. The process returns nonzero for setup errors, truncated output or mismatches. To test failure detection offline, run `python tests/dual_compare.py`.
