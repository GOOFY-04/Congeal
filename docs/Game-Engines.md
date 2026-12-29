# ARM64 game engine probes

Both probes run the developers' release binaries through the [Windows launcher](Launcher.md). No game source is rebuilt. The tests use a local RTX 4060 Laptop GPU, the vector engine, an explicit graphics profile, two guest CPUs and the normal serial guest scheduler. A guest thread count is not a count of simultaneous host workers.

## Unity IL2CPP

[Pal3.Unity v0.97](https://github.com/0x7c13/Pal3.Unity/releases/tag/v0.97) ships a universal Unity 6000.7.0f1 build. The selected slice loads UnityPlayer and the ARM64 GameAssembly library with its original IL2CPP metadata. Two space key presses advanced the notices and reached the localized data directory chooser at 800 × 600. This checks native compiled C# code, input, text and rendering. [The engine](https://github.com/0x7c13/Pal3.Unity) requires user-owned original game data. No such data was loaded. The test does not reach gameplay and FMOD reported no audio device.

| Measurement | Observed |
| --- | ---: |
| Library initializers completed | 959 |
| Guest JIT mappings | 0 |
| Key transitions consumed | 4 |
| Accepted MSL libraries | 8 of 8 |
| Language fallbacks and pipeline failures | 0 |
| Vulkan submissions | 159 |
| Draws | 1,046 |
| Presented frames | 72 |

The test stops at a frame boundary. It does not imply a clean exit or real-time performance. It verifies each frame digest against the captured surface, checks both notices, then checks for the directory chooser rather than relying on the frame count. Frame timing and draw totals vary. The fonts in the example are explicitly selected read-only inputs and remain local.

## Unreal Engine 5

[Director's Cut v1.0.0](https://github.com/jamieweavis/directors-cut/releases/tag/v1.0.0) ships a thin ARM64 application with a 5.9.0 bundle version. The launcher loads six libraries, runs all 12,706 initializers, enters the real game thread and reaches engine pre-initialization, package discovery and localization. The experimental Apple 7 profile reaches the loading screen. The check verifies the third drawable's SHA-256 against its captured pixels and checks the title, amber lettering, background and progress bar at 960 × 540. It also requires GPU timestamps, successful pipelines, parallel render children and depth copies.

| First three presentations | Observed |
| --- | ---: |
| Metal library loads from data | 3,191 |
| Render / compute pipelines | 781 / 61 |
| Pipeline creation failures | 0 |
| Render passes with child encoders / children | 29 / 33 |
| Read-only depth copies | 43 |
| Draws / compute dispatches | 2,010 / 250 |
| GPU batches with timestamps | 106 |
| Peak heap capacity (two shared, one private) | 1,536 MiB |

A fresh drawable returned by an empty callback without a producer is released and logged under `unwrittenDrawables`. It does not trigger a readback, swapchain presentation or frame count. The harness returns status 2 for partial initialization and status 0 for verified frames. This short test stops during loading. It does not establish gameplay, responsiveness or a clean exit.

The guest requests a 77 GiB anonymous reservation. The opt-in `--reserve-gib 128` address budget handles non-executable MAP_NORESERVE regions on first touch. Backing pages are charged to the separate mapping budget. Large NSThread stacks have their own address range and retain the total 512 MiB guest thread stack cap. File handles, pipes, local locks and notifications remain guest-local. The bridge cannot validate Apple code signing or run an external macOS utility.

### Metal resource initialization

The UE5 probe selects `--experimental-family 7`. The launcher checks BC formats, Mac graphics features, a SIMD width of 32, sample counts and workgroup limits before this shader-selection profile can return true. Full Apple GPU feature parity and conformance have not been established. A small guest-local IOKit registry provides the selected Vulkan device's vendor and product numbers and the same synthetic ID as the Metal bridge. No macOS kernel extensions or host system registry are visible.

Shared buffer heaps use one mapped Vulkan allocation with distinct guest views. Automatic placement finds gaps. Explicit placement allows aliases. Reservations cover whole guest pages so the last page never exposes adjacent buffers. Both private and shared heaps accept volume textures. On a discrete GPU the runtime validates the shared texture range but can back the image with an independent allocation. This does not establish buffer-to-image aliasing. The `--metal-heap-mib` limit defaults to 1,024 MiB and the UE5 probe uses 3,072 MiB. This is separate from the guest address reservation and the Metal buffer budget. The report records heap creations, shared heap count and peak live bytes.

Run the direct selector check with `python -I -B tests/shared_heap.py --guest Example.app --backend target/release/reverse_molten.dll` using a trusted, compatible ARM64 probe. It checks overlapping mappings, out-of-range and unaligned placements, lifetime, automatic placement, 3D texture dimensions, typed buffer textures, purgeable state changes and unaligned depth uploads and downloads. The runtime retains in-flight storage even when the guest permits its contents to be discarded.

## Parallel Metal render passes

The bridge collects each child encoder into its own stream of records and
bindings, preserving creation order when children end out of order. At the
parent's end it submits a single render pass with one set of attachment
load and store actions. A new child resets pipeline and raster state while
preserving attachment contents, hazard tracking and resource lifetimes.
A parent with pending children or unresolved store actions is rejected.
The optional counters `parallelRenderPasses`, `parallelRenderChildren` and
`maxOpenRenderChildren` describe encoding, not CPU worker concurrency.

The [GPU test](../tests/parallel_render.py) uses the project's
`tests/indirect.metal` compiled to `target/indirect/indirect.metallib`.
Run it with the same engine and backend setup as the heap test. On an
RTX 4060 Laptop GPU, two encoders completed in reverse order, three draws
modified overlapping pixels, and all 2,073,600 BGRA pixels matched. This
tests clear, scissor reset and ordering without relying on game content.
The same pass writes a Metal visibility result buffer through Vulkan
occlusion queries. It verifies two covered samples in counting mode, a
nonzero boolean result, an empty query that returns zero, and one untouched
64-bit guard. The pass descriptor snapshot retains its original result
buffer. Enabling a query requires an eight-byte aligned in-bounds slot.

## Sampling loaded depth

A pass that loads its depth attachment, issues no depth writes and also
binds that same 2D, single-level, single-sample texture can sample an
ordered private copy. The bridge inserts a GPU blit before the pass,
after earlier producers, and keeps depth testing on the original. Copies
use the command lifetime even with unretained guest references. The
`depthAttachmentCopies` counter excludes passes without an alias.
Writable depth, other views and multisample feedback remain outside
this path.

Run `python -I -B tests/depth_feedback.py --backend target/release/reverse_molten.dll`
after setup with the local Metal compiler. Two passes first clear a
combined depth/stencil target to 0.75 or 0.25 and then test at 0.5 while
reading the depth. Both the sampled color and rejected draw are checked
over all 8,192 pixels, followed by an allocation accounting check.

## Run the checks

Use only trusted application bundles. Congeal does not sandbox guest programs. Complete [setup](Launcher.md#setup), including the guest C++ library and vector engine, and build the multi-draw backend. The repository contains no third-party games, content or system fonts.

| Download | SHA-256 |
| --- | --- |
| `PAL3_v0.97_macOS_universal.zip` | `950ec9c8e174ade6492d94d84d9fbbac962857aef69100682e870884ea172405` |
| `DirectorsCut-Mac.zip` | `67ad3e77d574b9da3b514a119d76e1ab930e5015d0ae46616be0b327ef6e1f57` |

Extract each application, including its complete Contents directory. The [harness](../tests/engine_games.py) checks the expanded bundle digest before launch. Use a new result directory for every execution. Keep reports, images and logs private. Append `--verify-only` to verify an existing run without executing the guest.

```powershell
$common = @('--engine', 'target/guest-engine/vectors', '--backend', 'target/release/reverse_molten.dll', '--gpu', '4060')
$fonts = @('--font', "$env:WINDIR\Fonts\msyh.ttc", '--font', "$env:WINDIR\Fonts\arial.ttf", '--font', "$env:WINDIR\Fonts\arialbd.ttf")
python -I -B tests/engine_games.py il2cpp --app .\PAL3.app @common @fonts --out target/il2cpp-check
python -I -B tests/engine_games.py ue5 --app .\DirectorsCut-Mac-Shipping.app @common --out target/ue5-check
```
