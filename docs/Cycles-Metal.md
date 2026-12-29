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

## Exact MSL 3.0

A second run used the original MSL 3.0 request without a compiler fallback.
The [manual Xcode workflow](../.github/workflows/cycles-metal.yml) verifies the
official Blender DMG checksum, reads its public Cycles headers and reconstructs
the adaptive factory kernel. The 2,442,498-byte result matched the request
from the ARM64 app on Windows byte for byte. No capture or application is
uploaded. Xcode compiles the library. Windows translates the resulting AIR
and runs the Vulkan dispatches locally.

Run **Compile Cycles Metal 3** with `3.0` on a trusted commit, download the
`cycles-metal3` artifact and check the archive digest. Use the printed
manifest SHA-256 from that build. Alternatively, on macOS with Xcode run
`python3 -I -B tools/build_cycles.py --app /Applications/Blender.app --out cycles-metal3`
and transfer the resulting directory with its notices. Append
`--metal-manifest .\cycles-metal3\manifest.json --manifest-sha256 $Digest`
to the command above and select a new output folder. A different source,
option, binary or digest fails the check. Keep the CPU run in the pair.

On the RTX 4060 Laptop GPU, the cached Metal process took 28.125 seconds,
including 69.20 ms of timed GPU work. It recorded one MSL 3.0 manifest hit,
zero misses, zero version fallbacks, 63 pipelines and 28 dispatches. The
CPU control completed in 28.531 seconds. Both decoded RGBA buffers had
SHA-256 `a966fca5076de19dc42e57f3790012af10aebba5e45fd9b49ece4585b045013f`.
The shader that previously failed was `cycles_metal_integrator_shade_surface`.
The translator now accepts `air.atomic.global.cmpxchg.weak.f32`, compares
32-bit representations, then returns the observed bits to the thread-local
expected slot. This uses the existing integer compare-exchange lowering and
keeps the memory scope and order checks.

## Exact MSL 3.1

Select `3.1` in the [Cycles build workflow](https://github.com/GOOFY-04/Congeal/actions/runs/52512227208)
or add `--msl 3.1` to the macOS build command. Pass `--msl 3.1` to
`tests/cycles_metal.py` or `tests/cycles_orrery.py` with the matching manifest
and its SHA-256. This selects the macOS 14 guest profile. The schema 2 manifest
pins `air64-apple-macosx14.0` and the hash of the original 3.1 source request.
A macOS 13 profile rejects this library.

The first 3.1 run on the same GPU matched the ARM64 CPU control on all
65,536 RGBA pixels. It used one manifest hit, zero misses, zero version
fallbacks, 63 compute pipelines and 28 dispatches. The cold Metal process
took 349.438 s including pipeline creation, with 80.41 ms of timed GPU work.
The CPU process took 24.937 s. The cold time and the cached 3.0 time above
measure different startup costs.

## Standalone compute probes

The separate [compute workflow](../.github/workflows/metal3-compute.yml)
compiles three repository shaders with Xcode and precise MSL 3.0. Extract
`metal3-compute` into a trusted directory and use its build log digest.
With the diagnostic probe app installed, run

```powershell
$env:LIBUNICORN_PATH = (Resolve-Path .\target\guest-engine\vectors).Path
python -I -B tests/metal3_compute.py --backend target/release/reverse_molten.dll `
  --gpu 4060 --manifest .\metal3-compute\manifest.json --sha256 $Digest
```

Six dispatches checked 32 float comparisons including signed zero and NaN
payloads, three groups of 512 competing increments, 12 SIMD32 groups with
reductions and cross-lane operations, and eight transposed 8 × 8 matrix
products with row padding. The previous backend rejected the first shader.

The same workflow also builds a separate `metal31-compute` artifact for
macOS 14. Add `--msl 3.1` and use its manifest and corresponding digest.
On an RTX 4060 Laptop GPU all ten dispatches passed, including these four
additional kernels from [bfloat.metal](../tests/bfloat.metal).

- Widen all 65,536 BF16 encodings, checking NaNs by class and other values
  bit for bit, including signed zeros and subnormals.
- Convert 262,144 FP32 inputs to BF16, including values on both sides of
  a nearest-even rounding boundary and the boundary itself.
- Multiply 32 pairs of padded 8 × 8 BF16 matrices with FP32 accumulation,
  a transposed right operand and a bias. Check every output and padding byte.
- Multiply 32 FP32 and BF16 matrix pairs with a BF16 accumulator and BF16
  output. Round once at the end of each dot product and verify 2,048
  results including 43 ties and all padding bytes. The original AIR
  parser rejected this result format. The [Xcode 16.4 probes](https://github.com/GOOFY-04/Congeal/actions/runs/52559281642)
  used manifest SHA-256 `8a74c03b2e3ef20970d26b4dc6a847893fd857e3d16bc766fc42bd5b6d2db2c2`.

These are standalone Metal ABI tests with Xcode-built libraries. The
translator can represent BF16 in wider registers. Passing doesn't imply
native BF16 hardware instructions or that a particular scene uses BF16.
These tests cover a subset of Metal 3.

## Cycles orrery

![Cycles Metal render of the brass orrery with a teal planet and three moons](media/blender-cycles-orrery.png)

[This comparison](../tests/cycles_orrery.py) runs the ARM64 application
three times. The first process creates the [orrery](../examples/orrery.py)
and saves 81 objects and 36,659 polygons. Two more processes open that
same project. They render 960 × 640 at 16 samples with three bounces,
a fixed seed, no adaptive sampling and no denoising. Both request four
Blender render threads. Only the GPU run selects the Metal device.
The CPU control uses the [native shared worker pool](ARM64-Parallel.md#native-windows-worker-pool).

| Measurement | Metal via Vulkan | Translated ARM64 CPU |
| --- | ---: | ---: |
| Blender log time at the final sample | 10.38 s | 255.53 s |
| Whole render process, including startup | 37.844 s | 283.250 s |
| Timed Vulkan work | 4.317 s | 0 |
| Dispatches / submissions | 160 / 79 | 0 / 0 |
| Compute pipelines | 63 | 0 |

The initial save took another 43.25 seconds. The Metal run matched the
same MSL 3.0 kernel as the factory scene, with zero version fallbacks.
The CPU run recorded 9,561 native groups, 38,235 shared slices and
237.18 seconds of overlap, reaching four concurrent engines without
fallback or replay. Both processes exited normally. Timing is from one
warm-cache run on the same laptop. This comparison says nothing about
native Windows Blender or the speed of an Apple GPU.

All nine sampled regions passed. Of 614,400 pixels, 611,293 matched
exactly. 688 differed by more than two levels in at least one RGB
channel, including 41 by more than 64. The mean absolute RGB error was
0.013934 and the largest channel error was 169 on the 0–255 scale.
An earlier paired trial also had 688 pixels over two levels. The time
to the last sample was 10.44 s and 258.34 s in that trial.

A [separate MSL 3.1 run](#exact-msl-31) on the preview 0.4 engine
accepted the exact macOS 14 library. It reached the last sample in
10.05 s on Metal (35.937 s process time, 4.053 s timed Vulkan work)
and 272.09 s on four ARM64 CPU workers (299.469 s process time).
Other tests ran during the CPU reference. This is an image check and
the timings are descriptive. Of the 614,400 pixels, 611,298 matched
exactly, 688 differed by more than two levels and 41 by more than 64.
The CPU run overlapped for 253.38 s across 10,213 native groups, with
no fallback or replay. The project save took 39.75 s.

Use the exact MSL 3.0 manifest above. Rebuild the vector engine first.

```powershell
python -I -B tests/cycles_orrery.py --app .\Blender.app --engine .\target\guest-engine\vectors --backend .\target\release\reverse_molten.dll --gpu 4060 --metal-manifest .\cycles-metal3\manifest.json --manifest-sha256 $Digest --out .\target\cycles-orrery
```

Append `--verify-only` to verify the saved project, both PNG files,
logs, binary identities, device counters, worker statistics and summary.

## What the profile does

* [Cycles filters devices](https://github.com/blender/blender/blob/v4.5.18/intern/cycles/device/metal/util.mm) by name and unified memory. The explicit `--experimental-unified-metal` flag adds a virtual Apple Metal label around the physical adapter name and exposes the bridge's shared buffer mapping. It requires `--experimental-family 5001` and a successful SIMD32 and compute-limit check. The physical GPU remains discrete. The report identifies both the Vulkan device and the emulated guest memory profile.
* Both modes use the macOS 13 guest profile. The default local Windows compiler mode uses `--msl23` and reports one language version fallback. [Cycles' own adaptive compilation](https://github.com/blender/blender/blob/v4.5.18/intern/cycles/util/debug.cpp) selects kernels for this scene with specialization disabled. This does not establish full Metal 3 language or API support.
* Argument encoders support compact resource tables with GPU buffer addresses, texture IDs and samplers. [A separate test](../tests/sampler_arguments.py) performs a GPU read and write through two encoded pointers. No hardware ray-tracing API, MetalRT, production scene coverage or denoiser is claimed here.
* Large Vulkan stages compile in a separate process on Windows. Each helper handles one request under a 5 GiB process memory limit and a 600 second deadline. The most expensive surface kernel in a preceding cold 64 × 64 probe took 226.8 seconds. The paired run reused cached stages. Keep the shader and driver caches local to trusted builds and allow ample free memory on first launch.
