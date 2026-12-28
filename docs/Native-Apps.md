# Original macOS apps on Windows x64

These tests run the published ARM64 executables. The launcher loads their Mach-O images and bundled libraries, translates guest instructions and implements selected Darwin and Cocoa calls. The app creates its own Metal pipelines. Congeal translates their AIR to SPIR-V and submits Vulkan commands on the selected local GPU. Only trusted applications belong here. There is no security isolation.

See also the [Unity player tests](Unity-Metal.md) and [llama.cpp inference tests](Llama-Metal.md).

## Blender 4.5.18 LTS

![The fifth presented frame from Blender with the factory cube selected](media/blender-viewport.png)

The image above came from a completed CAMetalLayer drawable at 640 × 480. The test starts with factory settings and disables the splash through Blender's Python interface. It captures presentations 2, 3 and 5 and ends on a **frame limit**. The edit probe below tests keyboard input. File dialogs, scene persistence and normal GUI shutdown remain unverified.

| Probe | Output | Vulkan submissions | Draws | Compute dispatches | Timed GPU work | Wall time |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Viewport | Five presentations | 96 | 536 | 29 | 24.04 ms | 54.14 s |
| Edit mesh | 26 presentations | 359 | 5,260 | 121 | 141.24 ms | 73.02 s |
| Workbench | [512 × 512 PNG](media/blender-workbench.png) | 20 | 25 | 25 | 9.88 ms | 70.66 s |
| Cycles CPU | 256 × 256 PNG, four samples | 0 | 0 | 0 | n/a | 81.72 s |

These are individual development runs on Windows x64 with an NVIDIA GeForce RTX 4060 Laptop GPU. The GPU column sums timed batches. Wall time includes startup, CPU translation, shader preparation and output. Caches were warm and other work ran concurrently. Do not compare these timings as a benchmark.

Both background tests open the default camera, cube and light, write a PNG in guest memory and exit with code zero. The harness verifies the PNG hash, dimensions, opacity, background and face lighting. Cycles uses one CPU thread, two bounces and no denoiser. Cycles GPU rendering and EEVEE are untested.

### Editing a mesh through the guest window

| After scaling in Edit Mode | Back in Object Mode |
| --- | --- |
| ![Selected vertices of the enlarged mesh](media/blender-edit.png) | ![Enlarged cube in Object Mode](media/blender-scaled.png) |

The `edit` probe sends **Tab → S → 2 → Return → Tab** to Blender. Its [Cocoa event loop](https://github.com/blender/blender/blob/v4.5.18/intern/ghost/intern/GHOST_SystemCocoa.mm) polls the application queue and dispatches the events to the guest [Metal view](https://github.com/blender/blender/blob/v4.5.18/intern/ghost/intern/GHOST_WindowViewCocoa.hh). The startup script places the virtual pointer over the viewport, records mode and scene state and requests redraws. Only keyboard input modifies the mesh.

Blender reported a change from Object Mode to mesh editing and back. The final cube dimensions were (4, 4, 4), up from (2, 2, 2), with object scale unchanged at (1, 1, 1). The harness checks ten events, the selection toolbar and the orange outline in presentations 5, 8, 18 and 26. The measured widths were 57, 59, 117 and 115 pixels. All 209 library requests succeeded. This run also stopped at its frame limit.

### Reproduce

1. Complete [launcher setup](Launcher.md#setup), including the guest libc++ build. Install Apple Metal Developer Tools for Windows. The recorded tests used version 1.2.
2. Obtain `blender-4.5.18-macos-arm64.dmg` and its checksum list from the [Blender release directory](https://download.blender.org/release/Blender4.5/). The DMG SHA-256 is `b3d17097e7ae8550183897d4a7455cabb96cfb4dfe9c377d7a9085d23c6cf507`. Extract the complete `Blender.app` bundle under `target/apps` with a DMG-capable extractor. Preserve its directory structure. The harness checks the executable and linked library digests.
3. From the repository root, run the following commands in PowerShell. Adjust the GPU substring for your machine. Choose fresh output directories on each run.

```powershell
python -I -m pip install numpy Pillow
.\tools\build-guest-engine.ps1 -Vectors
cargo +stable-x86_64-pc-windows-gnu build --release --locked --features multi-draw,grid-2d --target-dir target/multi-draw
$opts = @(
  '--app', 'target/apps/Blender.app',
  '--engine', 'target/guest-engine/vectors',
  '--backend', 'target/multi-draw/release/reverse_molten.dll',
  '--gpu', '4060'
)
foreach ($test in 'workbench', 'cycles', 'viewport', 'edit') {
  python -I -B tests/arm64_apps.py $test @opts --out "target/apps/$test-1"
  if ($LASTEXITCODE) { throw "$test failed" }
}
python -I -B tests/arm64_apps.py viewport @opts --out target/apps/viewport-1 --verify-only
```

The three Metal tests use the opt-in Mac2Graphics profile (`--experimental-family 2002`). The viewport test accepted 205 library requests and recorded zero pipeline failures and zero language-version fallbacks. A vertex-pulling pipeline supplied a stride without attributes. The profile omits that unused Vulkan binding and reports it as `unusedVertexLayouts`. The profile is incomplete.

Blender reserves a performance CPU for the UI when scheduling [shader compilation](https://github.com/blender/blender/blob/v4.5.18/source/blender/gpu/metal/mtl_backend.mm). Both viewport tests use `--guest-cpus 2` to leave a worker available. This changes guest-visible processor counts. CPU execution remains cooperative. Background rendering uses the default one CPU. The harness preloads 21 Python extension modules for background rendering and 27 for the viewport.

### Presentation and export

- `--stop-after-present N` counts completed app-driven presentations. The report uses `frame-limit` and omits the guest exit code. Ending before N is a failed test. This option is separate from `--mtk-frames`, which drives an MTKView.
- `--export-png /tmp/cube.png target/apps/cube.png` exports one closed virtual PNG after successful guest exit. It refuses to overwrite files. Frame-limited runs use `--capture-frames` and `--capture-at` instead.
- `--verify-only` checks the local artifacts and their identities without relaunching the application. Keep raw output logs local. The repository does not include application archives, Python modules, runtime-generated shaders or model weights.
