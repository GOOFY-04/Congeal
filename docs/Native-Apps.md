# Original macOS apps on Windows x64

These tests run the published ARM64 executables. The launcher loads their Mach-O images and bundled libraries, translates guest instructions and implements selected Darwin and Cocoa calls. The app creates its own Metal pipelines. Congeal translates their AIR to SPIR-V and submits Vulkan commands on the selected local GPU. Only trusted applications belong here. There is no security isolation.

See also the [Unity player tests](Unity-Metal.md) and [llama.cpp inference tests](Llama-Metal.md).

## Blender 4.5.18 LTS

![The fifth presented frame from Blender with the factory cube selected](media/blender-viewport.png)

The image above came from a completed CAMetalLayer drawable at 640 × 480. The test starts with factory settings and disables the splash through Blender's Python interface. It captures presentations 2, 3 and 5 and ends on a **frame limit**. The edit probe below tests keyboard input. The [window edit and save test](#reopening-a-window-edit) also exercises normal GUI shutdown. File dialogs remain unverified. The [project test](#saving-and-reopening-a-project) checks persistence in background mode.

| Probe | Output | Vulkan submissions | Draws | Compute dispatches | Timed GPU work | Wall time |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Viewport | Five presentations | 96 | 536 | 29 | 24.04 ms | 54.14 s |
| Edit mesh | 26 presentations | 359 | 5,260 | 121 | 141.24 ms | 73.02 s |
| Edit and save | 30 presentations, clean exit | 402 | 5,525 | 158 | 162.73 ms | 59.94 s |
| Reopen edit | [512 × 512 PNG](media/blender-edited.png), EEVEE | 27 | 42 | 131 | 117.17 ms | 77.83 s |
| Workbench | [512 × 512 PNG](media/blender-workbench.png) | 20 | 25 | 25 | 9.88 ms | 70.66 s |
| EEVEE | [512 × 512 PNG](media/blender-eevee.png), four samples | 27 | 42 | 131 | 126.45 ms | 84.31 s |
| [Orrery](#rendering-a-scripted-scene) | [960 × 640 PNG](media/blender-orrery.png), EEVEE, 64 samples | 267 | 15,174 | 1,887 | 2.13 s | 101.81 s |
| Cycles CPU | 256 × 256 PNG, four samples | 0 | 0 | 0 | n/a | 81.72 s |

These are individual development runs on Windows x64 with an NVIDIA GeForce RTX 4060 Laptop GPU. The GPU column sums timed batches. Wall time includes startup, CPU translation, shader preparation and output. Caches were warm and other work ran concurrently. Do not compare these timings as a benchmark.

The three factory-scene background tests open the default camera, cube and light, write a PNG in guest memory and exit with code zero. The harness verifies the PNG hash, dimensions, opacity, background and face lighting. Cycles uses one CPU thread, two bounces and no denoiser. A separate [Cycles Metal comparison](Cycles-Metal.md) now verifies the same scene against a two-thread control. The [Cycles device filter](https://github.com/blender/blender/blob/v4.5.18/intern/cycles/device/metal/util.mm) checks for an Apple GPU name and unified memory. By default the bridge reports the real NVIDIA device name and dedicated memory. Only the opt-in test exposes a virtual shared-memory device.

### EEVEE deferred lighting

![EEVEE rendering of the factory cube and light](media/blender-eevee.png)

The EEVEE probe requests macOS 13.0 so the original application selects its buffer-backed atomic implementation. This avoids the newer path's MSL 3.1 requirement. The test compiled 83 of 83 library requests at their requested versions (3 at 1.1, 76 at 2.2 and 4 at 2.3). It reported no pipeline failures.

Blender's [Metal context](https://github.com/blender/blender/blob/v4.5.18/source/blender/gpu/metal/mtl_context.mm) creates a sampler table through a function's argument encoder. The [translator](../translator/build.rs) can now pair a fixed texture slot with the sampler selected at run time. Before this change the deferred light passes failed and Blender still saved a black cube with exit code zero. The harness checks both the pipeline count and the image. Mean RGB values from 7 × 7 patches on the top, left and right faces were 158.37, 51.39 and 135.93. The Cycles CPU control at 256 × 256 returned 157.88, 51.45 and 135.31. These patches check light direction and contrast on this scene only.

### Editing a mesh through the guest window

| After scaling in Edit Mode | Back in Object Mode |
| --- | --- |
| ![Selected vertices of the enlarged mesh](media/blender-edit.png) | ![Enlarged cube in Object Mode](media/blender-scaled.png) |

The `edit` probe sends **Tab → S → 2 → Return → Tab** to Blender. Its [Cocoa event loop](https://github.com/blender/blender/blob/v4.5.18/intern/ghost/intern/GHOST_SystemCocoa.mm) polls the application queue and dispatches the events to the guest [Metal view](https://github.com/blender/blender/blob/v4.5.18/intern/ghost/intern/GHOST_WindowViewCocoa.hh). The startup script places the virtual pointer over the viewport, records mode and scene state and requests redraws. Only keyboard input modifies the mesh.

Blender reported a change from Object Mode to mesh editing and back. The final cube dimensions were (4, 4, 4), up from (2, 2, 2), with object scale unchanged at (1, 1, 1). The harness checks ten events, the selection toolbar and the orange outline in presentations 5, 8, 18 and 26. The measured widths were 57, 59, 117 and 115 pixels. All 209 library requests succeeded. This run also stopped at its frame limit.

### Selecting and zooming in the viewport

[The pointer test](../tests/pointer_apps.py) posts Win32 mouse events to its own hidden window. The guest receives Cocoa events through its normal application loop. A timer observes the selection and requests redraws. The test clicks empty space, clicks the cube and sends one wheel step. Blender reported selected, unselected and selected again. In four sampled frames, the horizontal span of orange pixels in the cube region measured 57, 20, 57 and 69 pixels. The 3D cursor remains visible when the cube is unselected.

All 20 linear RGBA16Float drawables reached a Vulkan swapchain through GPU blits to sRGB. Only the four verification frames were read back. This run recorded 3,467 draws, 110 compute dispatches, 267 submissions and 349 accepted shader requests in 79.31 seconds. All eight input events had a guest responder. The harness closed the host window. The [separate save test](#reopening-a-window-edit) checks normal guest exit.

Use the `$opts` from [Reproduce](#reproduce) below. The second command opens a visible window with no scripted events or frame sampling. The visible session ends when you close the window or the launcher timeout expires. Unsaved changes and guest-local files are temporary.

```powershell
python -I -B tests/pointer_apps.py blender @opts --out target/apps/blender-pointer-1
python -I -B tests/pointer_apps.py blender @opts --interactive --out target/apps/blender-live-1
```

### Saving and reopening a project

![EEVEE render of the saved box on frame eleven](media/blender-project.png)

The `project` probe runs two independent ARM64 Blender processes. The first changes the cube's scale to (1.5, 0.5, 1), names it TestBox, adds a custom property and sets the current frame to 11. It saves an uncompressed project, changes the in-memory object and reloads the file. The launcher exports the closed 434,983-byte project to a new host file after exit 0.

A fresh process opens the same bytes through a read-only input mount with automatic scripts disabled. The test checks the scene name list, scale, property and frame, then renders with EEVEE. It checks the file and frame in the PNG metadata, the lighting and two regions where the box differs from the factory cube. Both processes exited normally. The project digest was unchanged by the render.

The first process took 45.05 seconds. The second took 99.49 seconds, including 27 Vulkan submissions, 42 draws, 131 compute dispatches and 124.85 ms of timed GPU work. The 512 × 512 PNG matched a separate run byte for byte. The launcher currently limits data exports to 16 MiB.

### Reopening a window edit

![EEVEE render after reopening the mesh edited through the GUI](media/blender-edited.png)

The `edit-save` probe repeats the five key taps above without a frame limit. Only the key events change the mesh. After six observations of the enlarged cube in Object Mode, a Blender Python timer invokes Save As and Quit. This uses the guest operators with a specified filename and skips the file picker. Blender reported a saved session recovery file and exited with code zero after 30 presentations. All 210 library requests succeeded.

A second process opened the exported 505,719-byte project read-only with automatic scripts disabled. It checked all eight vertices at the combinations of ±2 on each axis, six faces, dimensions (4, 4, 4) and scale (1, 1, 1). EEVEE then rendered the enlarged cube with four samples and exited with code zero. All 83 library requests succeeded. The harness checks the file digest, PNG metadata, background and face lighting. Two separate runs produced identical PNG bytes. The viewport used the macOS 14 profile and the EEVEE process used 13.

### Rendering a scripted scene

![An EEVEE render of an enamel planet with brass rings, three moons and a graduated dial](media/blender-orrery.png)

The [scene script](../examples/orrery.py) builds 81 objects with 36,659 mesh faces before modifiers. It sets up beveled edges with hardened normals, seven Principled materials, three area lights and an orthographic camera. The ARM64 build of Blender reads the external script through `--python` and saves a 4,706,442-byte project. A fresh guest mounts that file read-only, renders 64 EEVEE samples with Metal and writes the PNG above. Both processes exit normally.

Two separate builds of the scene took 76.97 and 81.63 seconds. Their project hashes differed. The two render processes took 101.81 and 101.25 seconds. Both accepted all 83 MSL requests without version fallback, recorded the same draw and dispatch counts and produced **byte-identical PNGs**. The SHA-256 was `3760e8d351e3ea580a0eed9405f393bb9d14dd145d6dec3da9432aa8bf45d779`. The [test](../tests/blender_orrery.py) checks the release and library digests, guest exit status, project integrity, render metadata, command counts, readback and nine patches of the image. Other drivers can produce small shading differences.

Two changes in the Darwin layer were needed here. The embedded Python interpreter uses recursive stream locking and Darwin's inline character reads. Blender's zeroing allocator tail-calls `bzero` and uses the destination address left in ARM64 register X0. Congeal now preserves that register in the large-buffer path as well as the short fill.

#### Measuring color conversion and output

A profile of the render process showed over 185,000 calls to `sscanf` and 556,000 calls to `strtod_l`. The output stage reads a 57³ color lookup table. The [Darwin helpers](../pebble-lab/darwin/libc_fast.py) now scan short word lists and convert simple decimals inside the translated guest. They also obtain the current thread's errno address from thread-local storage and search the beginning of long buffers in place. Other formats, long inputs and non-default rounding still use the original services.

| Version | Project creation and save | Fresh render process | PNG saving within that process |
| --- | ---: | ---: | ---: |
| Before, run 1 | 76.97 s | 101.81 s | 33.85 s |
| Before, run 2 | 81.63 s | 101.25 s | 37.16 s |
| With helpers, run 1 | 101.42 s | 58.02 s | 9.60 s |
| With helpers, run 2 | 72.63 s | 51.50 s | 10.06 s |

The four PNGs matched byte for byte. Every render had 78 shader cache hits, 267 submissions, 15,174 draws and 1,887 compute dispatches. The mean render process time fell from 101.53 to 54.76 seconds. The mean time Blender reported for saving the PNG fell from 35.51 to 9.83 seconds. Project creation showed no consistent gain. Other work ran concurrently and GPU time varied.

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
foreach ($test in 'workbench', 'eevee', 'cycles', 'viewport', 'edit', 'project', 'edit-save') {
  python -I -B tests/arm64_apps.py $test @opts --out "target/apps/$test-1"
  if ($LASTEXITCODE) { throw "$test failed" }
}
python -I -B tests/arm64_apps.py viewport @opts --out target/apps/viewport-1 --verify-only
python -I -B tests/blender_orrery.py @opts --out target/apps/orrery-1
python -I -B tests/blender_orrery.py @opts --out target/apps/orrery-1 --verify-only
```

The Metal tests use the opt-in Mac2Graphics profile (`--experimental-family 2002`). The viewport test accepted 205 library requests and recorded zero pipeline failures and zero language-version fallbacks. A vertex-pulling pipeline supplied a stride without attributes. The profile omits that unused Vulkan binding and reports it as `unusedVertexLayouts`. The profile is incomplete.

Blender reserves a performance CPU for the UI when scheduling [shader compilation](https://github.com/blender/blender/blob/v4.5.18/source/blender/gpu/metal/mtl_backend.mm). The viewport tests and EEVEE use `--guest-cpus 2` to leave a worker available. This changes guest-visible processor counts. CPU execution remains cooperative. Workbench and Cycles use the default one CPU. The harness preloads 21 Python extension modules for background rendering and 27 for the viewport.

### Presentation and export

- `--stop-after-present N` counts completed app-driven presentations. The report uses `frame-limit` and omits the guest exit code. Ending before N is a failed test. This option is separate from `--mtk-frames`, which drives an MTKView.
- `--export-png /tmp/cube.png target/apps/cube.png` exports a closed virtual PNG after successful guest exit. This option may be repeated for up to 32 images. It refuses to overwrite files. Frame-limited runs use `--capture-frames` and `--capture-at` instead.
- `--verify-only` checks the local artifacts and their identities without relaunching the application. Keep raw output logs local. The repository does not include application archives, Python modules, runtime-generated shaders or model weights.
