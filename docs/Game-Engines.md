# ARM64 game engine probes

These probes run the developers' release binaries through the [Windows launcher](Launcher.md). No game source is rebuilt. Unless specified otherwise, the tests use a local RTX 4060 Laptop GPU, the vector engine, an explicit graphics profile, two guest CPUs and the normal serial guest scheduler. A guest thread count is not a count of simultaneous host workers.

## Shared workers

Add `--shared-workers` to the IL2CPP and BAYSHIFT probes below to require
two host workers, actual overlap and at least one round with eligible
[Metal buffer mappings](ARM64-Parallel.md#idle-metal-buffers). A shared
round runs two translated threads at once when both are ready.

| Test | Frames | Key events | Readbacks | Rounds with mappings / native rounds | Peak mappings | Overlap |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| BAYSHIFT race | 160 | 8 | 6 | 449 / 457 | 13 | 6.87 ms |
| Pal3.Unity data chooser | 72 | 4 | 4 | 534 / 542 | 10 | 8.32 ms |

Both runs reported zero shared fallbacks, replayed slices and pipeline
failures. The BAYSHIFT race interval averaged 17.63 FPS. The short
overlap establishes concurrent execution in the games. It is too small
to infer a frame rate benefit. The Pal3.Unity run ends before game data
is loaded. This mode is opt-in.

For Director's Cut add `--shared-workers` to either UE5 test. The
[window replay](../tests/ue_scene.py) accepts `--worker-count 4` as well.
The scheduler may start a smaller group when there are fewer ready threads.
The parent handles input, GPU submissions and Objective-C calls that
require shared state changes. Workers can handle checked getters and
selected reference count operations. The test checks for concurrent
translated work, valid heap mappings, all six input events and all eight
captures. The later capture at frame 47 allows for variation in the menu
transition.

| 49-frame replay, in run order | Process time | Shared rounds | With heap mappings | CPU overlap |
| --- | ---: | ---: | ---: | ---: |
| Two workers | 76.515 s | 2,006 | 1,896 | 4.81 ms |
| Cooperative | 74.375 s | — | — | — |
| Cooperative | 73.453 s | — | — | — |
| Two workers | 76.032 s | 1,882 | 1,777 | 5.36 ms |

Before handling memory reuse hints one earlier shared launch stopped on
an unmapped write. In the two shared runs above the parent prepared the
reused pages before the workers ran. Both reported zero worker faults,
fallbacks, replayed slices and pipeline failures. These are short checks.
Cooperative scheduling was faster on average and remains the default.

### Visible UE5 scheduling check

The first and last builds in the initial four-worker series completed
the same short window check in 80.454 s and 74.328 s. Worker traps fell
from 6,302 to 3,814, but overlap between two or more long slices fell
from 148.1 ms to 120.8 ms. Keep shared workers opt-in. The measurements
below follow run order and include startup unless marked otherwise.

The later 960 × 540 Vulkan window replay used two guest CPUs, two shared
workers and six pointer events. Both local runs verified all eight
captures, 49 visible presents, 26,744 draws, 3,105 dispatches and 1,101
submissions. Neither reported a replay, shared fallback or pipeline failure.

| One run per build | Before | With import and scheduling changes |
| --- | ---: | ---: |
| Process time | 78.844 s | 73.234 s |
| Menu to final capture | 20.844 s | 19.015 s |
| Shared translated block visits | 22,024,551 | 44,475,437 |
| Guest context switches | 59,272 | 51,981 |
| Overlapping engine intervals | 96.1 ms | 200.6 ms |
| Overlap of long slices without a YIELD exit | 50.4 ms | 85.7 ms |

The new run used 1,021 incremental buffer checks and handled 4,278
repeated Metal heap queries in translated code. The baseline long-slice
interval was calculated from the same lane timestamps and 4,096-block
threshold. These are instrumented snapshots with different scheduling
and translation boundaries. The intervals can include spinning. The
timings do not establish a steady frame rate or sustained multicore use.

Changing `--worker-count` to four also exposes four guest CPUs to the
engine. The following two runs use that setting throughout. The latter
includes narrower scheduling of short spinners, deferred synchronization
of parked CPUs and checked Metal reference-count messages.

| Four-worker window replay | Before | After |
| --- | ---: | ---: |
| Process time | 80.454 s | 76.578 s |
| Menu to final capture | 20.500 s | 19.657 s |
| Native groups | 5,514 | 3,024 |
| Native YIELD exits | 8,180 | 2,532 |
| Overlapping engine intervals | 362.7 ms | 367.0 ms |
| At least three engines in flight | 111.4 ms | 107.2 ms |
| Four engines in flight | 21.2 ms | 21.1 ms |
| Long-slice overlap | 148.1 ms | 143.7 ms |
| Four long slices in flight | 1.36 ms | 0.46 ms |
| Peak simultaneous engines | 4 | 4 |

Both passed the 49 visible presents and six-event check. The later run
deferred 1,649 parked engine refreshes. It handled 6,994 resource ownership
messages inline, including 45 on shared workers. Four engines showed
little sustained overlap and took longer than the two-worker run. Keep
shared scheduling opt-in and measure the intended workload.

A further four-worker build with concurrent readers, ordered condition
notifications, texture links and register-only uptime reads completed the
same visible check in 76.953 s, including 19.078 s from menu to final
capture. This is close to the preceding 76.578 s run. Draw and pipeline
callback counts vary between runs. Worker traps fell from 6,027 to 5,726.
At least two engines overlapped for 427.7 ms, three for 132.3 ms and four
for 20.0 ms. The long-slice overlap was 167.1 ms for two or more engines
and 0.84 ms for four. These are engine intervals, including possible
preemption. The run recorded 24 reader joins, 454 queued notifications,
46,513 inline texture links and 43,207 inline ownership sends. The two
message counts include 273 and 811 shared-worker calls respectively.
All 49 presents were visible with six pointer events, eight readbacks,
26,744 draws, 3,103 dispatches and no failed pipeline, replay or fallback.

The next four-worker run combined wait prediction, earlier service on the
parent, private worker journals and checked Metal messages in open pools.
This is a single comparison with the preceding four-worker run.

| 49 visible presents | Previous | Updated |
| --- | ---: | ---: |
| Process time | 76.953 s | 75.969 s |
| Menu to final capture | 19.078 s | 19.610 s |
| Guest context switches | 66,279 | 60,083 |
| Native worker groups | 3,114 | 2,679 |
| Worker traps | 5,726 | 4,602 |
| Traps at pthread_cond_timedwait | 893 | 230 |
| Worker heap queries / ownership sends | 132 / 811 | 243 / 1,261 |
| Two or more engines in flight | 427.7 ms | 410.0 ms |
| Two or more long slices in flight | 167.1 ms | 167.6 ms |
| Four engines in flight | 20.0 ms | 15.0 ms |

The updated run counted 340 direct wait turns and 334 direct compute
service turns. It verified eight captures, six input events, 26,750 draws,
3,105 dispatches, 1,101 submissions and 806 render and 64 compute pipelines.
It reported zero failed pipelines, shared fallbacks or replays. Fewer
worker traps did not produce sustained four-way execution. The post-menu
segment was slightly slower and only one group had four long slices
without a YIELD exit. Shared scheduling remains opt-in.

A later run enabled [direct branches](ARM64-Parallel.md#fixed-branches)
on seven validated text regions per worker and
[reused private translations](ARM64-Parallel.md#reusing-private-translations).
Of 7,613 slices, 5,695 returned to the same engine (74.8%). Assigning the
same recorded groups by queue position would give 2,878 (37.8%).
The count measures placement. It cannot establish cache hits or a speedup.

This run took 76.984 s, including 19.562 s from menu to final capture.
The preceding build finished about one second sooner. Two or more engines
overlapped for 326.4 ms, long slices for 120.4 ms, and four engines for
14.6 ms. Of 2,744 native groups, 1,797 had no long slice. Workers trapped
4,648 times, including 1,956 Objective-C message sends. The replay verified
49 visible frames, eight captures, six input events, 26,740 draws, 3,105
dispatches and 1,104 submissions. No pipeline failed and no guest slice
was replayed or sent through a shared fallback.

The next change lets the last unfair-lock waiter release on a worker,
inlines checked buffer storage queries and resamples short unlock misses
less often. Both columns use four guest CPUs and four native workers.

| Director's Cut, 49 visible frames | Previous | With storage queries and lock changes |
| --- | ---: | ---: |
| Process time | 76.984 s | 74.328 s |
| Menu to final capture | 19.562 s | 18.422 s |
| Groups with no long slice | 1,797 | 1,419 |
| Native worker groups | 2,744 | 2,331 |
| Worker traps | 4,648 | 3,814 |
| Of which Objective-C message sends | 1,956 | 1,765 |
| Of which mutex, reader/writer and unfair unlocks | 916 | 350 |
| Two or more engines in flight | 326.4 ms | 330.0 ms |
| Two or more long slices in flight | 120.4 ms | 120.8 ms |
| Four engines in flight | 14.6 ms | 10.1 ms |

The last build verified eight captures and six pointer events, with
26,734 draws, 3,103 dispatches, 1,102 submissions and zero pipeline failures,
shared fallbacks or replays. It handled 27,648 storage queries inline,
including 238 on workers. Workers visited 75.6 million translated blocks
out of 1.178 billion. The peak was four simultaneous engines. No interval
had four long slices without a YIELD exit.

These are instrumented single runs. The last run also timed view preparation
at 1.73 s, including 1.14 s synchronizing engines and 0.40 s validating
buffer identities and ranges. The scheduler still stops for allocations,
contended locks and GPU submission. Fewer traps explain part of the change
in scheduling. The timings do not establish sustained multicore scaling.

A separate experiment let workers resume after the parent handled pairs
of Objective-C calls in queue order. Of 387 resumed slices, 337 stopped
at another message send before reaching 4,096 blocks. Only 31 reached
that threshold without a YIELD exit. Long-slice overlap rose to 156.2 ms,
but worker traps rose from 3,814 to 4,314 and elapsed time from 74.328 s
to 76.109 s. The window and input checks passed. We dropped this change.

### Shared render recording and guarded GPU waits

The same four-worker check used the original ARM64 game in a visible
960 × 540 Vulkan window. Six pointer events reached the recruitment
panel. The last run verified eight captures and 49 visible presents,
26,718 draws, 3,105 dispatches and 1,103 submissions. There were no
pipeline failures, replays or shared fallbacks. All 809 offloaded
render pipeline requests completed.

| Metric | Earlier scheduler (`4fad4dd`) | Shared recording (`23cdaef`) | Before spin changes | After spin changes (`c7dd86e`) |
| --- | ---: | ---: | ---: | ---: |
| Total including shutdown | 74.328 s | 72.250 s | 69.844 s | 69.843 s |
| Menu to final capture | 18.422 s | 18.375 s | 16.718 s | 17.328 s |
| Host thread CPU | 64.234 s | 61.344 s | 57.906 s | 58.984 s |
| Guest block visits in shared rounds | 6.42% | 12.21% | 12.99% | 13.52% |
| At least two long slices active | 120.8 ms | 678.9 ms | 672.7 ms | 817.9 ms |
| Four long slices active | 0 ms | 209.3 ms | 209.3 ms | 190.8 ms |
| At least two long slices active after the menu | 53.8 ms | 52.4 ms | 51.2 ms | 96.8 ms |
| Total GPU wait on the host | 2.990 s | 3.009 s | 2.764 s | 2.758 s |

A long slice visits at least 4,096 blocks without a YIELD exit.
The intervals count overlapping execution once and can include OS
preemption. The phase split uses the present count at dispatch. Most
overlap still occurs during startup. The last run had just 1.2 ms with
four long slices active after the menu. These are single instrumented
runs with different content and scheduling. More overlap did not
consistently shorten the interaction. The preceding run also included
an experimental render probe that never fired and was removed.

The three private ARM64 threads used 2.41, 1.09 and 0.55 CPU seconds,
including memory synchronization and dispatch. Across the run, 459
slices resumed on shared engines after spin exits, with 259 long slices
and 9.48 million block visits in total. Workers recorded 6,253 render
messages, 344 command descriptor messages and 598 empty pool releases.
The host interleaved 139,354 resource queries with recording, reused
10,982 exact placement requirements and skipped 74,006 unchanged
attachment assignments.

The last run skipped 36 predicted handoffs based on previous cost.
Its 239 guarded waits totaled 569.1 ms, including 85.4 ms overlapping
guest execution and 75.5 ms overlapping long slices. Setup and return
cost another 299.5 ms, up from 208.6 ms in the preceding run. There is
no demonstrated net time saving from guarded waits alone. A subsequent
change (`4a6b2ec`) limits repeated updates of stale memory views during
waits. It has focused scheduler and completion checks only.

[The scene check](../tests/ue_scene.py) records cumulative counters at the
first present and each frame from the menu (24) through the last capture.
`afterMenu` reports the differences between the last two checkpoints.
`gameplay` adds per-frame coverage and elapsed time. `averageCpuCores`
divides host thread CPU plus the private ARM64 workers' CPU by elapsed
wall time. This includes scheduler and capture work on those threads.
GPU time, pipeline compiler threads and other processes are excluded.
Windows thread accounting is coarse, so CPU is aggregated over the
interaction. `framesWithLongOverlap` counts even a brief overlap. Check
`longOverlapPercent` for its share of the full interval.
`--verify-only` also accepts older captures. See
[shared scheduler accounting](ARM64-Parallel.md) for the distinction
between guest overlap, worker CPU time and GPU timings.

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

### BAYSHIFT gameplay

[BAYSHIFT v1.1.0](https://github.com/nearbycoder/bayshift/releases/tag/v1.1.0)
includes its race assets. The unmodified Unity 6000.7.1f1 player loads the
ARM64 GameAssembly and completes 959 initializers with zero guest JIT
mappings. AppKit activates a visible guest key window on the main loop
even when the game has yet to request a drawable. Waiting for a host
window here can stall the player's first render timer.

The [race test](../tests/bayshift.py) posts eight Windows key messages
to a hidden Vulkan window. Enter starts Quick Race, W accelerates and D
steers. Six readbacks verify the selected menu item, car, lap indicator
and changes in the race clock, speed digits and track. The player renders
800 × 600 drawables into a 960 × 540 swapchain. One run recorded 160
presentations, 12,413 draws, 339 submissions, 11 accepted libraries and
zero pipeline failures or shader version fallbacks. Presentations 33 to
160 averaged 16.62 FPS. The entire process took 26.66 s including launch.
The test ends mid-race. The player reports an FMOD initialization failure
and runs without audio.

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

### Window input and live scene

A [separate check](../tests/ue_scene.py) presents to a Win32 window with a Vulkan swapchain. By default it posts mouse messages to a hidden window. With `--window` it checks visibility on every presentation and queues the same drawable coordinates at the AppKit input boundary without capturing the desktop mouse. It moves the pointer and clicks **New run**, then clicks the toolbar to open **Recruits**. AppKit delivers the original game's Objective-C event monitor on the main guest thread. The filter, engine and game logic all execute in the ARM64 application. The check loads no replacement menu, script or level. It verifies the bundle before and after execution, checks eight captured pixel buffers against the presented BGRA digests and looks for the following transitions.

* The loading screen becomes a menu with a 3D backdrop, title, leaderboard and highlighted action.
* A new game shows a vehicle, two HUD strips and an advancing clock. The starting vehicle and lighting can vary.
* The Recruits panel opens over the live scene and shows four action buttons. This stops short of hiring anyone.

| Measurement | Window run |
| --- | ---: |
| Presentations / selected readbacks | 49 / 8 |
| Pointer events | 6 |
| Draws / dispatches | 26,835 / 3,105 |
| GPU submissions | 1,103 |
| Render / compute pipelines | 806 / 64 |
| Failed pipelines | 0 |
| Time to menu sample at frame 24 | 155.719 s |
| Time to frame limit including startup | 271.297 s |
| Sum of GPU timestamps | 2.890 s |

A [later instrumented run with incremental RAM mapping](ARM64-Parallel.md#large-direct-ram-tables) reached the menu at 58.53 s and finished in 84.05 s. The same window checks passed at approximately 1 FPS over presentations 24–49.

The original baseline used the serial guest scheduler and no CPU profiler. GPU timing excludes guest translation, host preparation and most window overhead. Frames 24 to 49 took 114.359 seconds, about 0.22 FPS. The guest responds to input but does not yet run at interactive speed. A count of two unhandled view events refers to mouse moves without a content-view method. The local event monitor still receives the moves. The test uses no audio and ends at a frame limit.

The guest requests a 77 GiB anonymous reservation. The opt-in `--reserve-gib 128` address budget handles non-executable MAP_NORESERVE regions on first touch. Backing pages are charged to the separate mapping budget. Large NSThread stacks have their own address range and retain the total 512 MiB guest thread stack cap. File handles, pipes, local locks and notifications remain guest-local. The bridge cannot validate Apple code signing or run an external macOS utility.

### Recruiting a crew member

Add `--crew` for a 96-frame replay. From the settled Recruits image,
the harness locates an enabled Hire button, clicks it, closes the panel
and opens Crew. It checks for a removed card, changed cash and upkeep,
a lasting HUD entry, a portrait and crew management controls. The game
randomizes roles, prices and portrait colors. The verifier checks both
a bright ring and detail inside it, without requiring a particular rank.
The test sends 18 pointer events and reads back 20 completed frames.

| Shared workers | Seconds including startup | Draws | Dispatches | Peak simultaneous CPUs | CPU overlap |
| --- | ---: | ---: | ---: | ---: | ---: |
| 2 | 113.781 | 56,776 | 6,062 | 2 | 68 ms |
| 4 | 118.500 | 56,596 | 6,065 | 4 | 235 ms |

Both runs passed the image checks with zero pipeline failures, worker
fallbacks or replays. They used different bridge builds during development.
The short overlap and similar times show why additional workers alone
cannot make this game interactive. This check ends on a frame boundary.
It does not test audio, game saves or a full playthrough.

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
| `BAYSHIFT-macOS.zip` | `ad51006af8000b1756d635801be87fd760a64f04c0a976eb243511bf9f72d233` |
| `DirectorsCut-Mac.zip` | `67ad3e77d574b9da3b514a119d76e1ab930e5015d0ae46616be0b327ef6e1f57` |

Extract each application, including its complete Contents directory. The [harness](../tests/engine_games.py) checks the expanded bundle digest before launch. Use a new result directory for every execution. Keep reports, images and logs private. Append `--verify-only` to verify an existing run without executing the guest.

```powershell
$common = @('--engine', 'target/guest-engine/vectors', '--backend', 'target/release/reverse_molten.dll', '--gpu', '4060')
$fonts = @('--font', "$env:WINDIR\Fonts\msyh.ttc", '--font', "$env:WINDIR\Fonts\arial.ttf", '--font', "$env:WINDIR\Fonts\arialbd.ttf")
python -I -B tests/engine_games.py il2cpp --app .\PAL3.app @common @fonts --out target/il2cpp-check
python -I -B tests/bayshift.py --app .\BAYSHIFT.app @common @fonts --out target/bayshift-race
python -I -B tests/engine_games.py ue5 --app .\DirectorsCut-Mac-Shipping.app @common --out target/ue5-check
python -I -B tests/ue_scene.py --app .\DirectorsCut-Mac-Shipping.app @common --window --shared-workers --out target/ue5-window
python -I -B tests/ue_scene.py --app .\DirectorsCut-Mac-Shipping.app @common --crew --shared-workers --worker-count 4 --out target/ue5-crew
```
