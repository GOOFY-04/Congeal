# Congeal

Congeal is an experimental **Metal-to-Vulkan compatibility layer for Windows x64**. It runs selected Metal workloads on a local Vulkan GPU. A C++17 SDK lets you build a Windows application against a subset of Metal. A separate user-mode runtime can load a macOS ARM64 executable and route its Metal calls to the same GPU backend.

The ARM64 path runs inside a Windows process without a macOS VM or a remote Mac. The [desktop launcher](docs/Desktop.md) opens trusted ARM64 `.app` folders and ZIP archives. The [command line](docs/Launcher.md) also accepts individual Mach-O executables. Both default to cooperative scheduling. [Parallel ARM64 workers](docs/ARM64-Parallel.md) are opt-in. Framework coverage is partial and large games can run well below real time.

[0.6.0 Preview 1 · Source and results](https://github.com/GOOFY-04/Congeal/releases/tag/v0.6.0-preview.1) · [Windows desktop launcher](docs/Desktop.md) · [Try the SDK](#run-the-studio-example) · [Execution path](#how-it-works) · [Progress](#compatibility-progress) · [ARM64 application tests](docs/Metal-Apps.md) · [Native Metal comparison](docs/Differential.md) · [SDK reference](docs/SDK.md)

## Demo · Pebble on Windows

[![Pebble 1.0.6 entering a single-player world, drawing terrain, pausing and moving the camera on Windows with Vulkan](docs/media/pebble-arm64.gif)](https://raw.githubusercontent.com/GOOFY-04/Congeal/main/docs/media/pebble-arm64.mp4)

**[Watch the 12-second MP4](https://raw.githubusercontent.com/GOOFY-04/Congeal/main/docs/media/pebble-arm64.mp4)** · [Video file](docs/media/pebble-arm64.mp4) · [ARM64 test notes (中文)](pebble-lab/ARM64.md)

This time-lapse shows 19 frames read back from an NVIDIA GeForce RTX 4060 Laptop GPU at 1440 × 810. The run took **161 seconds**. The clock in the lower right shows elapsed time. Scripted input selects Singleplayer, creates a world, pauses, resumes and moves the camera.

The original ARM64 executable generated the terrain, meshes and lighting. Its SHA-256 matched before and after the run. On exit, the test verified player state and 19 saved chunks. Distant terrain is incomplete. The [separate Windows source port](pebble-lab/README.md) was not used for this capture.

Game by [Brian Gao, Pebble 1.0.6](https://github.com/thebriangao/pebble/tree/2419b8d60f5bcdd99acb3b6b65e3a87d0b34e109). Textures and GUI by the [Faithful 32x team and contributors](https://faithfulpack.net/). [Game license](docs/media/PEBBLE-LICENSE.txt) · [Faithful license](docs/media/FAITHFUL-LICENSE.txt)

## How it works

```text
macOS ARM64 .app                         Windows C++17 application
        │                                             │
  Mach-O loader + Unicorn                      Metal.hpp facade
        │                                             │
  Darwin, Swift, Objective-C                          │
  AppKit / MetalKit bridges                           │
        └──────────────────┬──────────────────────────┘
                     Metal commands
                    In-process C ABI
                           │
                    Rust GPU backend  ◀────── SPIR-V
                           │                    ▲
                         Vulkan           AIR translation
                           │                    ▲
                        Local GPU         .metallib / AIR
                           │                    ▲
                  Readback or window       MSL compiler*
```

1. **Load the application.** The [Mach-O loader](pebble-lab/darwin/image.py) maps segments, applies supported fixups and resolves imports. [Unicorn](https://www.unicorn-engine.org/) dynamically translates guest ARM64 instructions on the x64 host. The [runtime](pebble-lab/darwin/runtime.py) implements the Darwin, Objective-C and Swift calls needed by the tested paths. A native C++ program enters through [Metal.hpp](include/Metal/Metal.hpp) and skips guest execution.
2. **Record commands.** The [Objective-C Metal bridge](pebble-lab/darwin/metal_abi.py) and [C++ front end](src/Metal.cpp) encode resource bindings, render passes, compute dispatches and copies for the [C ABI](include/ReverseMolten/API.hpp).
3. **Translate shaders.** The compiler marked `*` is optional for supported precompiled libraries. For source input, Apple's Windows tools compile Metal Shading Language (MSL) to Apple Intermediate Representation (AIR) and package it as a `.metallib`. For supported runtime requests, the [system Metal compiler on a Mac](docs/Launcher.md#building-with-the-system-metal-compiler) can also prepare exact libraries in advance. The [AIR patch](air/src/handle_select.rs) normalizes selected texture and sampler operations. The [translator patch](translator/build.rs) pairs a bound texture with a sampler fetched from an argument buffer. [metal2vulkan](https://github.com/steelbrain/metal2vulkan/tree/be289d6d80ebe0f837402283ef1805ba4ab09677) translates the shaders to SPIR-V for Vulkan.
4. **Execute and present.** The [Rust backend](src/encode.rs) submits work through the Vulkan runtime. A [Win32 swapchain](src/swapchain.rs) can present a single window on the same Vulkan device and read back only frames selected for validation. Studio reads pixels back into a BMP. The Pebble test can capture GPU output directly or display it in a Win32 window via synchronous readback and GDI.

## Compatibility progress

### 0.6.0 Preview 1

[Download the source ZIP](https://github.com/GOOFY-04/Congeal/releases/download/v0.6.0-preview.1/Congeal-0.6.0-preview.1-source.zip) and follow the [Windows setup guide](docs/Launcher.md#setup). This preview requires a local build. Only run trusted software. The guest runtime has no security sandbox.

- **ARM64 and Objective-C** · Shared workers can handle [short memory fills and uncontested locks](docs/ARM64-Parallel.md#shared-mapping-refresh-and-short-pattern-writes). The runtime [routes common ownership and Metal messages](docs/ARM64-Parallel.md#routing-host-objective-c-messages) directly after guest method lookup.
- **Desktop launcher** · [Pin and search Mac apps](docs/Desktop.md#app-library) and launch with saved settings. [Open a Blender project](docs/Desktop.md#render-a-blender-project), choose a Cycles sample count and preview the verified PNG. Unity players can [keep app preferences](docs/Desktop.md#keep-unity-preferences) between launches.
- **Games and compute** · A longer [UE5 interaction test](docs/Game-Engines.md#recruiting-a-crew-member) checks hiring and the updated roster. The ARM64 llama.cpp console supports MSL 3.1 Flash Attention with FP16 or BF16 caches. Both produced the expected [Chinese counting sequence](docs/Llama-Metal.md#chinese-decoding-and-end-of-generation-checks) with Qwen2.5 7B.

The [preview validation report](https://github.com/GOOFY-04/Congeal/releases/download/v0.6.0-preview.1/Congeal-0.6.0-preview.1-validation.json) summarizes existing checks on the release code. All 677 tests in 18 groups passed. A 49-frame Director's Cut smoke test on an RTX 4060 Laptop GPU passed eight image checks and six pointer events with no pipeline failures or shared-worker fallbacks. It took 73.23 seconds including startup. The last full Unity, llama.cpp and Blender regression was on [0.5](docs/Metal-Apps.md#preview-05).

### Workload coverage

The ARM64 and GPU validation runs used Windows x64 and an RTX 4060 Laptop GPU. Studio also ran on Intel integrated graphics. Comparing Studio's MinGW build on Intel with its MSVC build on NVIDIA showed a maximum difference of one level per 8-bit RGB channel. Support varies with the binary, shader and driver.

[Test Unity, llama.cpp and Blender](docs/Metal-Apps.md) with one command. The nine standard processes share the ARM64 engine, native import bridge, Vulkan DLL and device. The optional Afterfall save and reload checks add two processes. [Resume an interrupted run](docs/Metal-Apps.md#resuming-an-interrupted-run) without losing earlier results.

| Workload | Verified | Current limit |
| --- | --- | --- |
| [Studio](examples/Studio.cpp) | A single command buffer uploads a palette, runs compute, renders a full-screen triangle and reads back the result. | Offscreen example using the C++ subset. |
| [ARM64 CPU](docs/ARM64-Parallel.md) | The vector engine lowers integer dot products to [AVX2](docs/ARM64-Parallel.md#quantized-integer-dot-products). Qwen2.5 0.5B averaged 4.21 tokens/s in four translated CPU threads with the [shared worker placement policy](docs/ARM64-Parallel.md#cpu-placement-for-shared-workers), up from 3.26 with caller-only placement. | One hybrid CPU and one short prompt. Eight workers saw no benefit from the same preference. Results vary with guest synchronization. |
| [ARM64 launcher](docs/Launcher.md) | A standalone Mach-O, a two-process bundle and an app with four nested dylibs passed Metal compute tests. Independent CPU calculations checked direct and CPU-encoded indirect dispatches, partial updates, ordered events and linear texture readbacks. [Private request capture and replay](docs/Launcher.md#capturing-and-compiling-runtime-requests) verified macro variants and an Xcode-built MSL 3.0 million-instance frame. | Immediate fork, exec and wait within one bundle. One guest CPU context by default. [Experimental parallel workers](docs/ARM64-Parallel.md) can run two to eight translated ARM64 contexts concurrently. |
| [Same-input GPU replay](docs/Launcher.md#same-input-checks-on-geekbench-metal) | Six offline runs replayed 360 submissions on independent clones. All 120 Particle Physics replays matched every buffer. In 7.1.2 Feature Matching all 300 synchronized outputs matched. [Cross-buffer checks](docs/Launcher.md#matching-feature-records-across-buffers) linked ranked candidates to the final feature table in both releases. | Both versions failed strict equality on other buffers. Some intermediate records remain unmatched. Native Metal parity remains unverified. |
| [Geekbench Metal](docs/Launcher.md#geekbench-metal) | The original macOS CLI reached result handling on the RTX 4060 Laptop GPU in 6.7.1 (8/8 workloads), 7.1.0 and 7.1.2 (11/11 each). A [7.1.2 run](docs/Metal-Workloads.md) completed all 11 workloads in 1,041.656 s, including 46.353 s of GPU time across 23,617 Vulkan batches. The [updated runtime](docs/Metal-Workloads.md#full-runs-with-the-updated-arm64-engine) completed 347,303 dispatches on 7.1.2 and matched 1,580 of 1,640 readbacks against the first run. Horizon Detection and Particle Physics differed. [Run data and comparisons](docs/Geekbench-Metal.json) | The 7.x runs used opt-in linear texture storage inheritance. Dispatch counts and readbacks can vary. Networking is disabled and there is no official score. |
| [GoKart 0.0.4](docs/Godot-Metal.md) | The original ARM64 slice of the universal Godot 4.7.2 game ran through menus, the starting grid and a bend. The [launcher run](docs/Godot-Metal.md#launcher-confirmation) presented 59 frames, read back 12 and averaged 2.44 FPS between frames 30 and 59. | Requires opt-in Apple4 shader selection, a higher handle budget and preloading the bundled WebRTC extension. Scripted input, silent audio, slow rendering and shutdown warnings. |
| [Unity 6 · IL2CPP](docs/Game-Engines.md#unity-il2cpp) | BAYSHIFT v1.1.0 entered a Quick Race over 160 frames using Windows keyboard input. [Four runs](docs/ARM64-Parallel.md#strong-references-in-application-allocations) reached a median of 22.72 FPS during the race. Pal3.Unity v0.97 opened its data chooser over 72 frames. | Short driving segment only. Pal3 requires original game data. Audio unavailable. |
| [Unreal Engine 5](docs/Game-Engines.md#unreal-engine-5) | Director's Cut started a new game, [hired a crew member](docs/Game-Engines.md#recruiting-a-crew-member) and opened the updated roster. The [window test](tests/ue_scene.py) checked 96 Vulkan presentations at 960 × 540, 18 pointer events and 20 captures. A separate [visible 49-frame replay](docs/Game-Engines.md#visible-ue5-scheduling-check) measures worker overlap and startup time. | Experimental Apple 7 profile. The 96 frames took 113.78 s including startup on two shared workers. No audio or long session tested. |
| [Unity 6 · SwarmECS](docs/Unity-Metal.md) | The ARM64 player ran a 10,000-agent scene with Mono JIT, paused, changed views and resumed. The player's screenshots matched Vulkan output pixel for pixel. In one active interval, 98.5% of [ARM64 block samples](docs/Unity-Metal.md#sampling-generated-code) fell in Mono JIT mappings. [Direct BC3 uploads](docs/Unity-Metal.md#compressed-textures) reduced peak texture staging by 24.6%. | Scripted keyboard and [mouse input](docs/Unity-Metal.md#mouse-input) at 960 × 540. [Two shared workers](docs/Unity-Metal.md#shared-execution-of-guest-jit-code) overlapped for 30 seconds in the exit test. Active simulation still took seconds per frame. Audio unavailable. |
| [Unity 6 · Afterfall](docs/Unity-Metal.md#afterfall-v011) | The ARM64 release finished its [32-screenshot tour](docs/Unity-Metal.md#complete-tour-and-save-recovery) and exited normally. It restored all 56 structures and two colonists after combat and respawn. All 96 shader requests succeeded. The [ordinary player](docs/Unity-Metal.md#reopening-a-saved-world) saved, quit, resumed in a new process and saved again. The [latest run](docs/Metal-Apps.md#full-run-on-the-current-engine) restored all 31 structures and 1,173 resource nodes. [Optional menu scheduling](docs/Unity-Metal.md#scheduling-a-busy-window) brought the first menu sample from 234 s to 35 s. | 960 × 540. About eight minutes to reach gameplay. Short samples ranged from 0.48 to 1.45 seconds per frame. Relaxed debug markers, Mono shutdown warnings and no audio. |
| [Blender 4.5.18 LTS](docs/Native-Apps.md) | The ARM64 release built and rendered an [81-object orrery](docs/Native-Apps.md#rendering-a-scripted-scene) seven times with byte-identical [64-sample PNGs](docs/media/blender-orrery.png). It rendered the factory cube with [Metal Workbench](docs/media/blender-workbench.png) and [EEVEE](docs/Native-Apps.md#eevee-deferred-lighting) and presented a [3D viewport](docs/media/blender-viewport.png). [Mouse input](docs/Native-Apps.md#selecting-and-zooming-in-the-viewport) selected and zoomed the cube. [Keyboard input](docs/Native-Apps.md#editing-a-mesh-through-the-guest-window) doubled the mesh dimensions. The GUI saved the edit and quit cleanly. A [fresh process](docs/Native-Apps.md#reopening-a-window-edit) verified the mesh and rendered it. [Cycles Metal](docs/Cycles-Metal.md) matched a four-sample guest CPU render pixel for pixel. A [16-sample Cycles orrery](docs/Cycles-Metal.md#cycles-orrery) matched 99.49% of pixels exactly against four concurrent ARM64 CPU workers. | Partial Mac2Graphics profile. Scripted input and save. File dialogs untested. EEVEE uses the guest macOS 13 profile. Cycles uses the opt-in shared-memory profile. The cube ran with pinned [MSL 3.0](docs/Cycles-Metal.md#exact-msl-30) and [MSL 3.1](docs/Cycles-Metal.md#exact-msl-31) kernels without a version fallback. |
| [Qwen2.5 7B](docs/Llama-Metal.md#qwen25-7b-on-a-discrete-gpu) | The ARM64 llama.cpp Metal path offloaded 29/29 layers on an RTX 4060 Laptop GPU and matched the native Vulkan completion with SIMD32, [SIMD-group matrices](docs/Llama-Metal.md#qwen-7b-simd-group-matrix-control) and [MSL 3.1 Flash Attention](docs/Llama-Metal.md#flash-attention-with-fp16-and-bf16-caches) with FP16 or BF16 keys and values. | Q4_K_M, 21 prompt and 64 generated tokens. [Two SIMD32 runs](docs/Llama-Metal.md#cpu-submission-improvements) averaged 23.80 tokens/s during decode versus 47.21 for native Vulkan. [Chinese counting](docs/Llama-Metal.md#chinese-decoding-and-end-of-generation-checks) reached the end token with 270 samples in a 512-token context on both cache types. |
| [llama.cpp b13743](docs/Llama-Metal.md) | Six GGUF files matched a translated CPU completion on their pinned prompts. [Interactive chat](docs/Llama-Metal.md#run-a-local-chat) ran two turns in Chinese on Qwen2.5 0.5B and 1.5B. [llama-bench](docs/Llama-Metal.md#throughput-after-compute-batching) measured 7.20 and 6.26 generated tokens/s respectively with mapped GPU memory on an RTX 4060 Laptop GPU. Both matched all 30 top choices in the [native Vulkan comparison](docs/Llama-Metal.md#windows-cpu-and-vulkan-controls). | Mixed CPU and GPU execution. The 1.5B [SIMD32 probability test](docs/Llama-Metal.md#qwen-float32-reference) matched 30/30 float32 top choices and exceeded the CPU KL limit. Shared buffers showed a case difference on a separate prompt. |
| [Pipeline reflection](docs/Launcher.md#function-descriptors-and-reflection) | The ARM64 and [C++](docs/SDK.md#pipeline-reflection) fixtures queried bindings on NVIDIA and Intel. The ARM64 app used the returned slots to draw a triangle and check 128 pixels. | Vertex, fragment and compute bindings. Nested struct and pointer reflection is unavailable. |
| [PongMetal](mng4060/README.md) | The Windows source port runs the Swift game logic and Metal shaders with keyboard controls, FXAA and SMAA. | A Win32 host supplies input and presentation. This test skips the ARM64 loader. |
| [Indirect drawing](tests/indirect.cpp) and [multiple render targets](tests/mrt.cpp) | One million instances at 1920 × 1080 matched the reference pixel by pixel. The two-attachment test checks independent output and write masks. | Focused GPU tests. They do not measure GravityMark performance. |
| [Separate render libraries](docs/Differential.md#split-render-libraries-in-the-same-arm64-application) | The same ARM64 program rendered 2,048 identical pixels on an Apple M3, NVIDIA and Intel at MSL 3.0. Both shader stages emit language markers. | Tested with one vertex and one fragment library. Capturing and preparing new sources is a separate step. |
| [AIR resource handles](tests/handle_joins.metal) | Texture selection, indexed arrays and control-flow joins pass targeted checks. A 128-vector test matched expected values on Vulkan and on an Apple M3 with native Metal using MSL 2.3 and 3.0. | Some resource patterns remain unsupported. Full argument buffer and Metal 3 coverage is pending. |
| [AppKit and MetalKit](docs/Launcher.md#single-view-appkit-applications) | The general launcher ran an [Objective-C example](tests/guest_mtk.m) with a resize and an sRGB format change. The original Pebble executable [created a world, rendered terrain, paused and resumed](docs/Launcher.md#from-the-menu-to-an-interactive-world) using Win32 mouse and keyboard events. The latest 1440 × 810 test took 82.1 seconds for 15 frames and delivered all 40 input events. | One active MTKView, slow cooperative callbacks, partial input and no persistent save in this test. |
| [Pebble 1.0.6](pebble-lab/ARM64.md) | The dedicated launcher runs the unmodified ARM64 executable into a world, draws terrain and the HUD, handles scripted input and writes saves. A separate run loaded a saved world. | Build-specific Swift layouts and imports, cooperative scheduling on one guest execution thread, slow frames and incomplete terrain. |
| [Concurrent compute](docs/Launcher.md#concurrent-compute-passes) | Both C++ and ARM64 passed nine dispatches and two explicit barriers on NVIDIA and Intel, matching all 768 integer outputs. | Barriers cover the full compute encoder. GPU overlap is unmeasured. |
| [Multisample rendering](docs/Launcher.md#multisample-rendering) | ARM64 and C++ clients verified 4× coverage, 8,192 resolved color pixels and 4,096 combined depth/stencil pixels on NVIDIA and Intel. An ARM64 MTKView resized, switched to sRGB and returned to single sampling. | Private 2D targets and arrays. Hardware resolves, with sample zero verified for depth and stencil. |
| [Dynamic vertex strides](docs/Launcher.md#dynamic-vertex-strides) | Four [ARM64 draws](docs/Differential.md#dynamic-vertex-strides) with strides from 12 to 24 bytes matched the M3 on NVIDIA and Intel. The [C++ SDK](docs/SDK.md#dynamic-vertex-strides) passed with both compilers on both GPUs. | Use `--guest-macos 14.0` for macOS 14 availability checks. Vertex formats and strides remain device dependent. |
| [Raster state](docs/Launcher.md#raster-state-and-depth-tests) | The ARM64 and C++ paths passed the same 32,768-pixel test for constant blending, wireframe, depth clipping, depth clamping and two-sided stencil. The C++ test passed on NVIDIA and Intel GPUs. | Stencil requires a combined depth/stencil attachment. Render barriers order the entire encoder. |
| [Texture views](tests/texture_view.py) | The ARM64 bridge and [C++ SDK](docs/SDK.md#texture-views) forward format, type, mip and slice ranges. Nested views share storage and retain their parents. GPU tests cover [layered draws](tests/render_subresources.py) into array slices and 3D color planes, private heaps, compute barriers and copies. | Supports 2D, 2D array, cube, cube array and full multisample views. Format reinterpretation depends on the image and driver. Rebuild C++ clients when upgrading. |
| [GravityMark 1.89](GRAVITYMARK.md) | At **1920 × 1080 with one million asteroids** and TAA on an RTX 4060 Laptop GPU, the original ARM64 Metal app reached **4,261 points at 25.5 FPS** with a native Vulkan swapchain. The original Windows x64 Vulkan app reached **8,286 at 49.6 FPS**. [Nine windowed runs](docs/Launcher.md#rotated-windows-controls) | Three-run medians. The 48.58% gap covers the full paths. The swapchain sampled 203 of 12,729 frames for pixel checks. The [native Metal comparison](docs/Launcher.md#compare-the-final-image) found similar highlights at the final camera on an Apple M3. A slow first frame can cause a brief opening flash. A [local highlight difference](GRAVITYMARK.md#第六段切换与图像验收) at the sixth camera also appeared in a delayed native Vulkan run. |

The [second set of nine runs](docs/Launcher.md#two-swapchain-runtimes) measured **3,626 at 21.7 FPS** for the updated ARM64 runtime and **7,787 at 46.6 FPS** for native Windows Vulkan. The gap was 53.44%. The previous runtime scored 3,655 at 21.9 FPS in that same series. Use the first series to compare GDI and swapchain presentation, and the second to compare runtime versions.

In the [earlier first-frame test](docs/GravityMark-1.89.json), GravityMark created 217 texture views, 197 compute pipelines and 49 graphics pipelines. The deferred lighting shader that previously hit `HandleUse` compiled successfully. All 294 library requests succeeded, including 269 disk cache hits. The Windows compiler rejected the requested Metal 3 source mode in strict testing. The explicit MSL 2.3 cap changes the compiler setting and leaves the application and shader text intact.

The [system compiler path](docs/Launcher.md#reproduce-with-a-trusted-compiler) prepared 244 distinct shaders on an Apple Silicon Mac. Congeal then ran the original app on Windows with the local Metal compiler disabled. All 294 library requests matched, including 290 for MSL 3.0 and four for MSL 1.2. No compiler host is needed during playback. The [incremental archive tool](docs/Launcher.md#updating-a-system-archive) checks coverage locally and can compile only missing requests and their required vertex partners.

Add [`-Window`](docs/Launcher.md#live-gravitymark-window) to a full GravityMark run to watch the scene on Windows. Use [`-Swapchain -SampleEvery 64`](docs/Launcher.md#vulkan-swapchain) for GPU presentation with sampled validation, or `-Window` alone for GDI and full readback. After a slow first frame (at least four seconds), the preview waits for presentation 5 to avoid a brief opening flash. Use `-RevealAt 1` to see the full transition. [Earlier offscreen controls](docs/Launcher.md#scheduled-presentation-and-readback) measured **3,908 points at 23.4 FPS** with full readback and overlapping presentation. [Offscreen data](docs/GravityMark-Runs.json)

For exact MSL replay, use the [PowerShell options](docs/Launcher.md#reproduce-with-a-trusted-compiler) with `-Benchmark -Save`, a trusted manifest and its digest. Use `-Benchmark -Msl23 -TimedSlices` with the [Windows runner](run-gravitymark.ps1) to repeat the older capped pass. An intervening run stopped at the 1,024 texture object limit and produced no score. Full benchmark mode now permits up to 16,384 texture and view handles with the same limits on backing allocations and bytes. The [results parser](tests/gravitymark_result.py) reads the application's score after completion. The [offline verifier](tests/verify_gravitymark.py) checks the program log, frame times, GPU work, final PNG and input hashes. The separate `-FirstFrame` mode stops at the first visible scene and cannot produce a score.

### Cross-platform validation

The [differential test runner](docs/Differential.md) uses SSH to run native Metal on an Apple Silicon Mac and Vulkan on Windows. It compares GPU readbacks against each other and against independently computed values. On an Apple M3 and an RTX 4060 Laptop GPU all 83 source-based checks passed. Adding a shared Xcode-built MSL 3.0 library brought the total to 89. The million-instance images matched across all 2,073,600 pixels.

The [archive comparison](docs/Differential.md#system-metal-archives) checked MSL 2.3, 2.4, 3.0, 3.1, 3.2 and 4.0 in both math modes against native Metal and independent expected values. NVIDIA and Intel each passed 612 checks with the M3 reference. This covers specific shaders and operations in those language modes.

The [ARM64 compute comparison](docs/Differential.md#one-arm64-program-on-both-hosts) runs the same macOS executable on Apple M3 and through Congeal on NVIDIA and Intel. All 17,472 deterministic output bytes matched on both Windows GPUs. The atomic append tests produced the expected records on all three GPUs with different ordering.

We also [built Scion and tested the same application bundles](docs/Scion.md). The report identifies the exact source tags, prebuilt components and application stops. A [review of Machlator's Metal implementation](docs/Machlator.md) covers texture aliasing, resource lifetime, shader handling and game-specific compatibility settings.

## Run the Studio example

Start here to test the complete shader and GPU path without a macOS application bundle.

- Windows x64, PowerShell, Git, tar, Rustup, and MinGW-w64 with `g++` and `ar` on `PATH`. The Rust backend requires Rust 1.98 or newer.
- [Metal Developer Tools for Windows](https://developer.apple.com/metal/tools/) for `metal.exe` and `metallib.exe`. Set `RM_METAL_BIN` to the directory containing both tools if installed outside the default location.
- A Vulkan 1.3 driver that meets the [upstream device requirements](https://github.com/steelbrain/metal2vulkan/tree/be289d6d80ebe0f837402283ef1805ba4ab09677/crates/metal2vulkan-runtime#floor).

```powershell
git clone https://github.com/GOOFY-04/Congeal.git
Set-Location Congeal
rustup toolchain install stable-x86_64-pc-windows-gnu
.\build.ps1 -Frontend GNU
.\dist\bin\Studio-gnu.exe .\dist\bin\Studio.metallib .\target\Studio.bmp
```

Open `target/Studio.bmp` to inspect the rendered image. The program overwrites that file on each run. Studio selects the first eligible GPU and prints its name. For the checks below, replace the device substring with one that matches your GPU.

```powershell
.\tests\indirect.ps1 -GPU 'RTX 4060'
```

Congeal retains the `ReverseMolten` CMake package, library filenames and `rm_*` exports for existing applications. See [SDK integration](docs/SDK.md) for MSVC, CMake, resource lifetimes and shader options.

### Trying the ARM64 experiments

Use trusted inputs only. The runtime executes guest code in the host process and provides no security isolation.

- **Windows desktop** supports local `.app` folders and ZIP import, ARM64 entry selection, Vulkan device selection, per-app scheduler settings, requested game sizes of 540p, 720p and 1080p, [Cycles project renders](docs/Desktop.md#render-a-blender-project), [live ARM64 and GPU timings](docs/Desktop.md#read-the-run-monitor) and cancellation. See the [desktop guide](docs/Desktop.md) to build in a checkout or assemble a [standalone local folder](docs/Desktop.md#standalone-local-folder). Keep the EXE with its runtime files.
- **Command-line applications** use [one launcher](docs/Launcher.md) for bundle discovery, GPU selection, guest arguments and reports. With Python alone, try `.\congeal.cmd inspect "Example.app"`. After [setup](docs/Launcher.md#setup), run `.\congeal.cmd doctor` to check ARM64 execution and GPU selection. For a matching CLI companion, try `.\congeal.cmd run --cli "Example.app" -- --help`.
- **Pebble** requires the exact tested executable, matching shaders, Windows Swift libraries and Python dependencies. The [build recipe](pebble-lab/ci/pebble.yml) pins the upstream source. A fresh build can produce a different executable hash. Review the [launcher checks](pebble-lab/darwin/launch.py) and [setup notes (中文)](pebble-lab/ARM64.md) before running it.
- **GravityMark** requires your own copy of the macOS 1.89 application. The [test notes (中文)](GRAVITYMARK.md) explain strict mode, the MSL compatibility option and how to interpret the captured frames.

The repository includes source, tests and the demo recording. Supply the application bundles, toolchains and game assets separately.

## Credits and licensing

Congeal builds on [metal2vulkan](https://github.com/steelbrain/metal2vulkan) and [Unicorn](https://www.unicorn-engine.org/).

- Congeal's original code is available under the [MIT License](LICENSE), except for the AIR and runtime patches.
- The local modifications in [air/](air), [translator/](translator), [runtime/](runtime) and their [shared extractor](pinned.rs) are licensed under [LGPL-3.0-or-later](licenses/LICENSE-LGPL-3.0).
- Third-party code, dependencies and artwork remain under their respective terms. See [third-party notices](THIRD_PARTY.md) before redistributing the SDK or demo.
