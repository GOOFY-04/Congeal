# Blender Cycles on Vulkan through Metal

An unmodified ARM64 Blender 4.5.18 LTS bundle rendered its factory cube in two fresh Windows processes. [The test](../tests/cycles_metal.py) opens the same camera, light and mesh at 256 × 256, four samples and two bounces without denoising. It enables only the Metal device for the first run and only the guest CPU for the second. Both screenshots are PNG files written by Blender itself.

| Metric | Cycles Metal | Guest CPU |
| --- | ---: | ---: |
| Guest threads configured for rendering | 2 | 2 |
| Compute pipelines | 63 | 0 |
| Compute dispatches | 28 | 0 |
| Direct invocations | 10,312,770 | 0 |
| Peak guest Metal buffer bytes | 1,428,668,416 | 0 |
| Timed Vulkan work | 89.35 ms | 0 |
| Process wall time including startup | 45.156 s | 43.015 s |

All 65,536 decoded RGBA pixels matched on one RTX 4060 Laptop GPU. Both processes finished the four samples and exited with code zero. This is a small correctness test. The GPU time excludes Blender startup, shader preparation and work done by the guest CPU. The process times include those costs.

## Reproduction

Use the [Windows build instructions](../README.md) and the [Blender bundle](Native-Apps.md). Build the DLL and `congeal-stage.exe` together with Cargo. Keep both files in the same trusted directory. Install Pillow in the Python environment used by the launcher. The output folder must be new.

```powershell
cargo build --release --locked --features multi-draw,grid-2d
$env:RM_PIPELINE_CACHE = [IO.Path]::GetFullPath('target/pipeline-cache')
$env:RM_METALLIB_CACHE = [IO.Path]::GetFullPath('target/metallib-cache')
New-Item -ItemType Directory -Force -Path $env:RM_PIPELINE_CACHE,$env:RM_METALLIB_CACHE | Out-Null
python -I -B tests/cycles_metal.py --app .\Blender.app --engine .\target\guest-engine\vectors --backend .\target\release\reverse_molten.dll --gpu 4060 --out .\target\cycles-pair
```

Repeat the last command with `--verify-only` to recheck the binaries, reports, guest image hashes, logs, the exported PNGs, face lighting, RGB errors and aggregate file. The verifier allows small sampling differences across drivers. The observed maximum absolute error was zero. Keep logs and caches private.

## What the profile does

* [Cycles filters devices](https://github.com/blender/blender/blob/v4.5.18/intern/cycles/device/metal/util.mm) by name and unified memory. The explicit `--experimental-unified-metal` flag adds a virtual Apple Metal label around the physical adapter name and exposes the bridge's shared buffer mapping. It requires `--experimental-family 5001` and a successful SIMD32 and compute-limit check. The physical GPU remains discrete. The report identifies both the Vulkan device and the emulated guest memory profile.
* The probe uses the macOS 13 guest profile and the Windows compiler with `--msl23`. One library request required a language version fallback. [Cycles' own adaptive compilation](https://github.com/blender/blender/blob/v4.5.18/intern/cycles/util/debug.cpp) selects kernels for this scene with specialization disabled. This does not establish full Metal 3 language or API support.
* Argument encoders support compact resource tables with GPU buffer addresses, texture IDs and samplers. [A separate test](../tests/sampler_arguments.py) performs a GPU read and write through two encoded pointers. No hardware ray-tracing API, MetalRT, production scene coverage or denoiser is claimed here.
* Large Vulkan stages compile in a separate process on Windows. Each helper handles one request under a 5 GiB process memory limit and a 600 second deadline. The most expensive surface kernel in a preceding cold 64 × 64 probe took 226.8 seconds. The paired run reused cached stages. Keep the shader and driver caches local to trusted builds and allow ample free memory on first launch.
