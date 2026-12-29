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

To include the Survival world, add `--afterfall target/apps/AFTERFALL.app` to both commands and use a new output folder. Allow about 16 extra minutes on the test laptop. For interactive sessions see [Unity](Unity-Metal.md#reopening-a-saved-world), [Blender](Native-Apps.md#selecting-and-zooming-in-the-viewport) and [chat](Llama-Metal.md#run-a-local-chat).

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

## Recorded run

One complete execution with warm shader caches and Qwen2.5 1.5B on the RTX 4060 Laptop GPU produced the following results. The guest process times add up to 429.80 seconds, excluding time spent between processes such as checking the GGUF. All 624 Metal library requests were accepted with no shader version fallback. A separate verification pass reproduced the entire summary.

| Stage | Process seconds | Draws | Compute dispatches | Submissions | Result |
| --- | ---: | ---: | ---: | ---: | --- |
| Qwen | 71.33 | 0 | 71,280 | 660 | Both policies produced byte-identical KLD files and PPL 69.0000. Generation measured 6.22 tokens/s in mapped GPU memory and 3.45 tokens/s in cached memory. |
| Blender scene | 109.84 | 15,174 | 1,887 | 267 | Creation and save took 65.36 s and the render took 44.48 s. The output PNG matched six previous renders byte for byte. |
| Blender viewport | 40.17 | 3,287 | 110 | 257 | The orange outline spanned 57, 20, 57 and 69 pixels across the four checkpoints. |
| SwarmECS input | 53.33 | 1,697 | 0 | 272 | Changed pixel counts in the simulation region were 3,266, 0, 0 and 3,005. |
| SwarmECS screenshot | 155.13 | 1,221 | 0 | 281 | Presentation 108 of 109 matched all 518,400 RGB pixels. |

The [two Afterfall sessions](Unity-Metal.md#reopening-a-saved-world) were run separately with the same engine, import bridge and backend. See the individual notes for remaining limits. In particular, Unity runs slowly without audio, Blender Cycles GPU is unavailable, and the [Qwen CPU probability comparison](Llama-Metal.md#qwen-float32-reference) still exceeds the 1.5B KL threshold. This suite compares two SIMD32 memory policies. It does not validate the CPU comparison or report a composite score.

For offline tests of the summary checks, run `python -I -B tests/metal_apps_checks.py`.
