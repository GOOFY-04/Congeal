# Verifying Unity, llama.cpp and Blender on one build

[The suite](../tests/metal_apps.py) runs nine ARM64 guest processes in sequence on Windows x64. It checks the same Vulkan device name and the same SHA-256 digests of the ARM64 engine, native import bridge and Vulkan DLL across all nine. Each individual test checks its pinned application and its own output. Add Afterfall to include two more launches that transfer one save between processes.

| Workload | Guest processes | What must pass |
| --- | ---: | --- |
| [llama.cpp b13743](Llama-Metal.md#mapped-gpu-memory) | 4 | Run `llama-perplexity` and `llama-bench` with each memory policy. Verify kernel order, command counts and memory placement. Compare the two probability files byte for byte. Check pp32 and tg16 timing samples. |
| [Blender 4.5.18 LTS](Native-Apps.md#rendering-a-scripted-scene) | 2 | Create an 81-object scene, reopen its project and render 64 EEVEE samples. Check readback, metadata and lighting at nine locations. |
| [Blender viewport](Native-Apps.md#selecting-and-zooming-in-the-viewport) | 1 | Deselect, select and zoom using a hidden Win32 window. Check the reported state and the visible outline. |
| [SwarmECS v0.4.0](Unity-Metal.md#mouse-input) | 1 | Pause 10,000 simulated agents, change view, resume and check highlights and movement on the GPU output. |
| [SwarmECS screenshot](Unity-Metal.md#what-passed) | 1 | Compare the game's PNG with the last four Vulkan drawables and require a pixel-exact RGB match on at least one. |
| [Optional Afterfall v0.1.1](Unity-Metal.md#reopening-a-saved-world) | 2 | Start a Survival world, save and quit, relaunch, click Continue, save again and compare both worlds. |

The two pointer tests close their own windows. Every other process must exit normally with code zero. Every process except the Blender project writer must submit work with positive GPU timestamps. The suite rejects pipeline failures, shader version fallbacks, outstanding command buffers and changes of runtime. Different guest feature profiles are intentional. Each program uses the APIs that its individual test covers.

## Run on Windows

1. Follow [launcher setup](Launcher.md#setup), including the guest libc++ build. Use the [vector engine and multi-draw build](Unity-Metal.md#reproduce). The recorded runs used Python 3.12, NumPy, Pillow, Apple Metal Developer Tools for Windows 1.2 and an RTX 4060 Laptop GPU. The placement checks require host-visible, coherent device-local memory on a discrete GPU and a separate cached type.
2. Use the pinned [Blender](Native-Apps.md#reproduce) and [SwarmECS](Unity-Metal.md#reproduce) applications. Put the [macOS ARM64 llama.cpp tarball and Qwen2.5 1.5B Q4_K_M](Llama-Metal.md#run-a-local-chat) in `target/llama`. You can use `--llama` to point to another input folder and `--model qwen2.5-0.5b-instruct-q4_k_m.gguf` to select the smaller model. Use only trusted software. This runtime provides no security isolation.
3. Run from the repository root in PowerShell. Select your GPU by name substring, use your installed font files and choose a fresh output directory. The suite reads local inputs. Reuse trusted local shader caches to reduce compilation time.

```powershell
$checks = @(
  '--gpu', '4060',
  '--blender', 'target/apps/Blender.app',
  '--swarm', 'target/apps/SwarmECS.app',
  '--font', (Join-Path $env:WINDIR 'Fonts/arial.ttf'),
  '--font', (Join-Path $env:WINDIR 'Fonts/arialbd.ttf'),
  '--out', 'target/apps/checks-1'
)
python -I -B tests/metal_apps.py @checks
if ($LASTEXITCODE) { throw 'Application validation failed' }
python -I -B tests/metal_apps.py @checks --verify-only
if ($LASTEXITCODE) { throw 'Saved results changed' }
```

To include the Survival world, add `--afterfall target/apps/AFTERFALL.app` to both commands and use a new output folder. Allow roughly 16–19 extra minutes on the test laptop. For interactive sessions see [Unity](Unity-Metal.md#reopening-a-saved-world), [Blender](Native-Apps.md#selecting-and-zooming-in-the-viewport) and [chat](Llama-Metal.md#run-a-local-chat).

The suite writes `summary.json` after all checks succeed. With `--verify-only` it rechecks the individual outputs and rebuilds the summary in memory for an exact comparison, without launching the guest applications. Keep the original inputs and all result directories. Logs, screenshots, probabilities and saves may contain private or third-party data. Keep them local. Reports check consistency and cannot authenticate evidence.

### Resuming an interrupted run

Keep the unfinished output directory, the original inputs and the same runtime build. Once the earlier run has stopped, repeat its command with `--resume-from` and the name of the first stage to rerun. The order is `qwen`, `orrery`, `viewport`, `swarm`, `exit`, then `new` and `continue` when using Afterfall. For example, after an interruption at the SwarmECS pointer test, run the following with the original `$checks`.

```powershell
python -I -B tests/metal_apps.py @checks --resume-from swarm
if ($LASTEXITCODE) { throw 'Application validation failed' }
python -I -B tests/metal_apps.py @checks --verify-only
```

The suite rechecks every earlier stage offline before launching any guests. If an earlier check fails, resume from that stage. The selected stage and everything after it run again in fresh directories. Existing directories stay intact, with retries named `swarm-retry1`, `swarm-retry2` and so on. Keep all attempts together. The Continue test always uses the selected New Game save. A completed run has a `summary.json` and cannot be resumed. Its `retries` field, when present, identifies the selected attempt for each retried stage. Rechecking includes the selected results only. The combined timings exclude failed attempts and need not describe a single uninterrupted session.

An actual retry with Qwen2.5 0.5B reused seven verified guest results covering 371.42 seconds of guest process time. The first pointer attempt captured the Navigation transition too early. The retry checked two settled paused frames, then the game's screenshot matched presentation 69 of 70. All nine selected processes accepted 624 library requests. An independent offline check rebuilt the summary exactly.

## Recorded runs

### Preview 0.5

The [0.5 source preview](https://github.com/GOOFY-04/Congeal/releases/tag/v0.5.0-preview.1)
passed all seven scenarios using the unpacked source ZIP, warm shader caches
and a single RTX 4060 Laptop GPU. Offline verification reproduced the summary.
Durations are sums of guest process times. The Unity event timing and frame
counts vary between runs.

| Scenario | Processes | Seconds | Draws | Dispatches | Presents |
| --- | ---: | ---: | ---: | ---: | ---: |
| Qwen2.5 1.5B | 4 | 54.579 | 0 | 71,280 | 0 |
| Blender orrery | 2 | 79.938 | 15,174 | 1,887 | 0 |
| Blender viewport | 1 | 29.063 | 2,929 | 110 | 20 |
| SwarmECS interaction | 1 | 45.250 | 1,903 | 0 | 117 |
| SwarmECS exit | 1 | 108.625 | 1,223 | 0 | 105 |
| Afterfall new game | 1 | 432.703 | 67,424 | 0 | 126 |
| Afterfall continue | 1 | 383.828 | 71,513 | 0 | 132 |
| Total | 11 | 1,133.986 | 160,166 | 73,277 | 500 |

The suite recorded 2,393 submissions and accepted all 788 library requests
without language fallback or pipeline failure. The two memory policies produced
the same Qwen probability distribution and PPL 69.0000. The 16-token probe
measured 30.02 tokens/s with local shared storage and 5.84 with cached storage.
Afterfall reloaded 31 structures and 1,217 nodes and wrote another save.
These Unity runs used silent audio.

The [release report](https://github.com/GOOFY-04/Congeal/releases/download/v0.5.0-preview.1/Congeal-0.5.0-preview.1-regression.json)
records the build digests, 637 checks and the additional game, desktop,
[Cycles](Cycles-Metal.md#cycles-orrery) and
[Qwen 7B](Llama-Metal.md#flash-attention-with-fp16-and-bf16-caches)
runs. The totals above exclude those additional runs. The Blender orrery in
the table uses a different rendering path from the separate Cycles comparison.

### Preview 0.4

The [0.4 source revision](https://github.com/GOOFY-04/Congeal/commit/dc1fd81ffb4b0e9e8ec5e28275c66bf6dbd77852)
passed all seven scenarios on the RTX 4060 Laptop GPU with warm shader
caches. The verifier from the unpacked source archive reproduced the
summary, including the saved world and all image, distribution and binary
digests checked by the suite. Timings are per guest process or a sum of
process durations. Host load and guest scheduling can change the frame
counts between runs.

| Scenario | Processes | Seconds | Draws | Dispatches | Presents |
| --- | ---: | ---: | ---: | ---: | ---: |
| Qwen2.5 1.5B | 4 | 51.421 | 0 | 71,280 | 0 |
| Blender orrery | 2 | 87.875 | 15,174 | 1,887 | 0 |
| Blender viewport | 1 | 28.453 | 2,929 | 110 | 20 |
| SwarmECS interaction | 1 | 51.906 | 1,671 | 0 | 122 |
| SwarmECS exit | 1 | 105.937 | 1,227 | 0 | 124 |
| Afterfall new game | 1 | 378.188 | 53,137 | 0 | 129 |
| Afterfall continue | 1 | 370.719 | 53,278 | 0 | 130 |
| Total | 11 | 1,074.499 | 127,416 | 73,277 | 525 |

The 2,417 submissions used 788 accepted Metal library requests with no
language fallback or pipeline failure. Both Qwen policies produced the
same probability distribution and PPL 69.0000. The 16-token generation
probe measured 31.33 tokens/s with local shared storage and 6.09 with
cached storage. The 7B tests have a [separate protocol](Llama-Metal.md#sustained-7b-decode).
Afterfall restored 31 structures and 1,221 nodes, then wrote a second
save. Both Unity games ran without audio, and the logs included Mono
shutdown warnings.

### Earlier full run on the same machine

The [private stack update](https://github.com/GOOFY-04/Congeal/commit/5f782e0)
and the [float atomic backend](https://github.com/GOOFY-04/Congeal/commit/65feb5c)
passed the 11-process run on an RTX 4060 Laptop GPU. All 788 Metal library
requests succeeded with zero shader version fallbacks. The verifier reproduced
the complete summary from the local files. These timings include concurrent
development on the same host. Use the results as functional checks.

| Stage | Processes | Seconds | Draws | Compute dispatches | Submissions |
| --- | ---: | ---: | ---: | ---: | ---: |
| Qwen2.5 1.5B | 4 | 73.359 | 0 | 71,280 | 660 |
| Blender project and render | 2 | 83.359 | 15,174 | 1,887 | 267 |
| Blender viewport | 1 | 32.157 | 2,929 | 110 | 237 |
| SwarmECS input | 1 | 59.188 | 1,659 | 0 | 266 |
| SwarmECS screenshot | 1 | 155.500 | 1,221 | 0 | 273 |
| Afterfall new world | 1 | 399.500 | 52,880 | 0 | 345 |
| Afterfall continue | 1 | 440.328 | 52,969 | 0 | 325 |
| **Total** | **11** | **1,243.391** | **126,832** | **73,277** | **2,373** |

The two Qwen memory policies agreed on the distribution and PPL 69.0000.
Blender saved and rendered the scene in separate processes. The viewport
outline widths changed from 57 to 20, 57 and 69 pixels. SwarmECS paused
and resumed, and its screenshot matched presentation 100. Afterfall
restored all 31 structures and 1,173 resource nodes. The guest save counter
advanced from one to two. There were 490 presentations across all tests.

### Earlier full run

All 11 ARM64 processes passed on Windows x64 using the RTX 4060 Laptop GPU, the [updated ARM64 engine](https://github.com/GOOFY-04/Congeal/commit/b357ea5) and warm shader caches. This run used Qwen2.5 1.5B and included both Afterfall launches. No other Congeal benchmark or build ran alongside it. Nine guest programs exited with code zero and the two pointer tests closed their own windows. All 788 Metal library requests succeeded with zero shader version fallbacks, pipeline failures or outstanding command buffers. A separate offline verification reproduced the entire summary.

| Stage | Processes | Seconds | Draws | Compute dispatches | Submissions |
| --- | ---: | ---: | ---: | ---: | ---: |
| Qwen | 4 | 71.73 | 0 | 71,280 | 660 |
| Blender project and render | 2 | 106.38 | 15,174 | 1,887 | 267 |
| Blender viewport | 1 | 41.83 | 3,467 | 110 | 267 |
| SwarmECS input | 1 | 51.38 | 1,700 | 0 | 273 |
| SwarmECS screenshot | 1 | 156.94 | 1,221 | 0 | 274 |
| Afterfall new world | 1 | 478.11 | 61,697 | 0 | 338 |
| Afterfall continue | 1 | 502.11 | 65,366 | 0 | 312 |
| **Total** | **11** | **1,408.47** | **148,625** | **73,277** | **2,391** |

The total sums unrounded guest process times. Time spent checking inputs between processes is excluded. Different models, cache state, concurrent work and random worlds make direct timing comparisons across runs unreliable.

- **llama.cpp** produced the same distribution file as the earlier 1.5B run, with PPL 69.0000 under both memory policies. Mapped GPU memory measured 109.86 tokens/s for pp32 and 6.26 tokens/s for tg16. Cached memory measured 42.41 and 3.39 tokens/s respectively.
- **Blender** saved the project in 60.22 seconds. A fresh process rendered the [same PNG](media/blender-orrery.png) in 46.16 seconds. The four viewport outline widths were 57, 20, 57 and 69 pixels.
- **SwarmECS** changed 3,266, 0, 0 and 2,935 pixels in the four movement checks. Presentation 101 of 102 matched the player screenshot across all 518,400 RGB pixels.
- **Afterfall** reached the world after 418.64 seconds on New Game and 478.13 seconds on Continue. Both saves had the same seed, player spawn, inventory, 31 structure placements and 1,084 node placements. The save count advanced from one to two and the world clock from 1.50 to 3.25 seconds. The host emulation thread used 471.11 and 490.98 CPU seconds. Timed Vulkan batches accounted for 0.60 and 0.96 GPU seconds. World loading remains slow.

### Nine processes with warm shader caches

One complete execution with warm shader caches and Qwen2.5 1.5B on the RTX 4060 Laptop GPU produced the following results. The guest process times add up to 429.80 seconds, excluding time spent between processes such as checking the GGUF. All 624 Metal library requests were accepted with no shader version fallback. A separate verification pass reproduced the entire summary.

| Stage | Process seconds | Draws | Compute dispatches | Submissions | Result |
| --- | ---: | ---: | ---: | ---: | --- |
| Qwen | 71.33 | 0 | 71,280 | 660 | Both policies produced byte-identical KLD files and PPL 69.0000. Generation measured 6.22 tokens/s in mapped GPU memory and 3.45 tokens/s in cached memory. |
| Blender scene | 109.84 | 15,174 | 1,887 | 267 | Creation and save took 65.36 s and the render took 44.48 s. The output PNG matched six previous renders byte for byte. |
| Blender viewport | 40.17 | 3,287 | 110 | 257 | The orange outline spanned 57, 20, 57 and 69 pixels across the four checkpoints. |
| SwarmECS input | 53.33 | 1,697 | 0 | 272 | Changed pixel counts in the simulation region were 3,266, 0, 0 and 3,005. |
| SwarmECS screenshot | 155.13 | 1,221 | 0 | 281 | Presentation 108 of 109 matched all 518,400 RGB pixels. |

### Complete run with empty Congeal shader caches

The 11-process run started with new Metal library and pipeline cache directories and used Qwen2.5 0.5B. Stages shared the new caches as they filled. This did not reset the driver's own cache. Other development jobs ran concurrently. The times show how long the checks took, not a controlled speed comparison.

| Stage | Processes | Seconds | Draws | Compute dispatches | Library requests |
| --- | ---: | ---: | ---: | ---: | ---: |
| Qwen | 4 | 119.06 | 0 | 61,160 | 156 |
| Blender project and render | 2 | 145.97 | 15,174 | 1,887 | 83 |
| Blender viewport | 1 | 135.47 | 3,826 | 110 | 349 |
| SwarmECS input and screenshot | 2 | 254.05 | 2,756 | 0 | 36 |
| Afterfall new world | 1 | 555.49 | 64,431 | 0 | 82 |
| Afterfall continue | 1 | 545.47 | 64,562 | 0 | 82 |
| **Total** | **11** | **1,755.50** | **150,749** | **63,157** | **788** |

All 788 library requests succeeded. The run issued 2,073 submissions and had no shader version fallbacks or pipeline failures. The two Qwen policies produced identical distributions and a perplexity of 76.995. Blender produced the [same PNG](media/blender-orrery.png) as the warm run. The SwarmECS screenshot matched presentation 97 of 98.

The [two Afterfall sessions](Unity-Metal.md#reopening-a-saved-world) used separate processes. The second process restored the same seed, player spawn, inventory and placements of 31 structures and 1,225 nodes. The world clock advanced from 1.75 to 3.50 seconds and the save counter rose from one to two. The number of resource nodes varies between newly generated worlds. Both players exited with code zero. Offline verification reproduced the complete summary.

### Nine processes on the updated ARM64 engine

After the [checked import change](Launcher.md#arm64-dispatch-measurements), a separate nine-process run with Qwen2.5 1.5B and warm caches accepted all 624 requests. The Qwen distribution and Blender PNG were byte-identical to the previous 1.5B run. The viewport widths and SwarmECS movement counts matched, and the game's screenshot matched presentation 84 of 85. The run issued 21,444 draws and 73,277 dispatches. Its 479.02 process seconds included concurrent work on the same host.

### Limitations

Unity runs slowly without audio, the separate [Cycles Metal probe](Cycles-Metal.md) requires an experimental device profile, and the [Qwen CPU probability comparison](Llama-Metal.md#qwen-float32-reference) still exceeds the 1.5B KL threshold. This suite compares two SIMD32 memory policies. It does not validate the CPU comparison or report a composite score.

For offline tests of the summary checks, run `python -I -B tests/metal_apps_checks.py`.
