# Congeal for Windows

The desktop preview launches trusted macOS ARM64 applications on Windows x64. A separate Windows process loads each guest. The [ARM64 engine](ARM64-Parallel.md) executes its code and the Metal bridge sends supported commands to the selected Vulkan GPU. The launcher can inspect an application even if a GPU is unavailable.

**Only run software you trust.** This is an experimental runtime with no security sandbox. A recognized app type does not guarantee compatibility. No game, model, macOS installation or Apple development tools are distributed here.

## Open an app

1. Start `Congeal.exe` in the local Windows folder or `dist/Congeal/Congeal.exe` in a prepared checkout. Use **English** or **简体中文** to switch languages. The choice is saved locally in `Congeal/language.json`.
2. Drag in an expanded `.app` folder or a ZIP with one top-level application. The folder and ZIP buttons do the same thing. A file argument opens the inspection page. Nothing launches during inspection.
3. Review the ARM64 executable, profile and Vulkan GPU. Select **Remember setup** to reuse these choices, the window size and the scheduling mode for this app on the next launch. If the app starts through a script, select a binary entry. Congeal never runs the script. Intel-only executables are unsupported.
4. Select **Launch**. Initial translation and shader compilation can take minutes. Before the first draw or dispatch, the status line shows guest threads, mapped memory, shader libraries and pipeline creations. It switches to frames, draws and compute dispatches as GPU work completes. Guest threads can run cooperatively even on a machine with many cores.
5. Close the guest window or select **Stop** to interrupt at a runtime checkpoint. A force stop becomes available after eight seconds. An interrupted application can lose unsaved work. A forced stop may leave no report.

### App library

The library opens on startup. Search by app or folder name. **Open** inspects a bundle, and **Launch settings** returns to the current app without inspecting it again. Use **Pin** or the **•••** menu to keep up to 32 apps in addition to the last six unpinned entries. **Clear** forgets only unpinned entries. **Remove from library** forgets one record and its launch setup. Neither action deletes applications, imported files, reports or Unity preferences.

After an interactive launch with **Remember setup**, the row offers **Launch** alongside **Settings**. Quick launch always inspects the bundle again. It needs a matching version, detected profile, selected executable, unique GPU and supported scheduling mode. The worker also checks the saved SHA-256 of the selected ARM64 executable slice before running. If a check fails, review the settings and launch manually. Older saved setups and executables above 512 MiB require manual launch until a fingerprint is available. Blender project paths are never saved for quick launch. This check covers the selected executable only. It cannot verify libraries, assets or the publisher.

### Read the run monitor

During execution the settings area shows the current app, recent FPS, completed frames, draws and compute dispatches. **View report** opens a **Performance** tab after a completed run. Its average FPS excludes startup and requires at least three presentations over 0.2 seconds or more. A dash means there is no sample.

* The ARM64 bar divides the measured time by the number of simultaneous engines. Each interval counts once. It includes only committed slices that visited at least 4,096 translated blocks and did not exit on YIELD. The overlap total counts intervals with at least two such engines. This can include preemption or spinning and does not measure CPU utilization.
* Main thread CPU time includes lane zero. Shared worker CPU time sums the other shared ARM64 threads, including dispatch overhead. The shared block fraction uses the total number of guest block visits as its denominator.
* Vulkan execution uses GPU timestamps from timed batches. Host wait is the elapsed wait for submitted Vulkan work. These times can overlap. Do not add them to estimate frame time.

The library row's **Report** button reopens the last shareable summary, including after a restart. It is cleared when the detected profile or version changes or when the record is removed. The library never follows a stored path to a full report.

Choose **Select summary** to open **Shareable summary**, then press Ctrl+C. The summary includes only recognized profile, scheduler and result codes and numeric counters. It excludes guest output, app identifiers, device names, files and paths. The **Full report** tab opens the original local JSON on demand. It can contain private data. No tab uploads anything.

For Unity Mono, Unity IL2CPP and Unreal Engine 5, **Window size** requests
960 × 540 (default), 1280 × 720 or 1920 × 1080. Unity receives the
windowed screen arguments and Unreal receives `-ResX` and `-ResY`.
The guest can change size during startup. The Windows preview can also
scale the last frame to fit the available desktop. With Vulkan presentation
the report distinguishes the requested size (`requestedWidth` and
`requestedHeight`), the final Metal drawable (`drawableWidth` and
`drawableHeight`) and the Vulkan display surface (`swapWidth` and
`swapHeight`). No extra pixel readback is needed. Other profiles keep
their own sizing rules, including the fixed 1080p GravityMark scene.

A three-frame launcher check on one Windows desktop measured the following.
These are startup frames. A game may change its drawable later.

| App | Requested | Metal drawable | Vulkan surface |
| --- | --- | --- | --- |
| SwarmECS (Mono) | 1920 × 1080 | 1920 × 1080 | 1691 × 951 |
| BAYSHIFT (IL2CPP) | 1920 × 1080 | 800 × 600 | 1691 × 951 |
| Director's Cut (UE5) | 1280 × 720 | 1280 × 720 | 1280 × 720 |

One 960 × 540 quick-launch check with Director's Cut on Windows and a laptop RTX 4060 used four shared workers and four guest CPUs. Three Vulkan presentations completed with 2,010 draws, 250 dispatches, 3,594 shared slices and zero shared fallbacks. The 40.907 s run included startup. The monitor reported 656.14 ms with at least two qualifying ARM64 engines in flight, 95.21 ms of GPU time over 106 timed batches and 305.17 ms of host waits. This checks the launch path and counters only.

The live FPS estimate uses consecutive progress updates after the first frame. It clears after three seconds without an update. The final average divides completed intervals by the time from first to last presentation across views, excluding startup. It requires three frames over at least 0.2 seconds. Use longer runs for comparisons.

A blocked guest is distinct from a closed window, a frame limit and a successful guest exit. The launcher is for interactive previews. It does not automatically save or export guest files. Use the [CLI](Launcher.md) for explicit save handling, custom arguments, model inputs, headless output and longer runs.

## Profiles

| Profile | Behavior |
| --- | --- |
| Metal window | Application-controlled loop with a native Vulkan swapchain. |
| MetalKit | One MTKView, up to 10,000 frames. Used for Pebble. |
| Unity Mono | Enables guest JIT and preloads the bundle's Mono runtime. |
| Unity IL2CPP | Loads the native GameAssembly library. No guest JIT. |
| Godot | Mobile renderer with the Metal driver and dummy audio. |
| Blender 4.5 | Factory scene or an optional [Cycles project render](#render-a-blender-project). Automatic scripts are disabled. |
| GravityMark | Metal, 1920 × 1080, TAA, one million asteroids. Uses an MSL 2.3 ceiling. Use the benchmark harness for score validation. |
| Unreal Engine 5 | Experimental Apple 7 selection and sparse address reservations. See [current limitations](Game-Engines.md). |
| No window | Runs a guest without presenting a surface. Console text is suppressed. |

The Unity presets make available only the selected Windows fonts (Arial, Arial Bold and Microsoft YaHei, when present) as read-only inputs.

### Render a Blender project

1. Open an unmodified ARM64 Blender 4.5 application. Keep its detected
   profile and default executable. Select **Choose .blend** or drop one
   trusted project onto the window. Pick 4, 16 or 64 samples.
2. Select **Render PNG**. Blender opens the saved frame in the background.
   Congeal requests the Cycles Metal GPU device and checks for Vulkan
   compute work, a successful guest exit and a matching PNG digest.
3. Select **View PNG** and **Save a copy**. The preview rechecks the hash
   and saves the original bytes. The local image remains in
   `target/desktop/renders`. **Remove** clears the project selection and
   returns to normal interactive startup. The launcher does not remember
   the project path or put it in the shareable summary.

Use a self-contained project up to 512 MiB with a camera and packed
assets. The guest gets only the selected input under `/Inputs`, read-only.
The directory and adjacent files stay outside that mount. Automatic
script execution and loading the saved UI are disabled. Only use trusted
projects. This preview renders the saved camera view with three bounces,
no compositor, sequencer, denoising or adaptive sampling. It keeps the
scene's resolution percentage up to 1920 × 1080, or 1080 × 1920 in
portrait. Some scenes require unsupported APIs or different shaders.

Without a manifest, the desktop uses the local Windows compiler and a
macOS 13 profile with the MSL 2.3 ceiling. For the tested Metal 3.1 path,
install the complete [Cycles artifact](Cycles-Metal.md#exact-msl-31) for
Blender 4.5.18 and MSL 3.1 under `target/desktop/cycles-3.1`. Keep its
notices and licenses. The launcher pins `manifest.json` to
`35da61b5d12b94a08313f3cb6de1cf15749e513325f26fc82b96fee18de5b466`
and selects the macOS 14 profile. A mismatched library, source or options
will fail. This single kernel covers the tested scenes only.

The same worker can run from a checkout with an explicit GPU index.

```powershell
python -I -B tools/app_launch.py run .\Blender.app --gpu 0 --blend .\scene.blend --samples 16
```

On one RTX 4060 Laptop GPU the [orrery](Cycles-Metal.md) at 960 × 640 and
16 samples used 63 pipelines and 160 dispatches in both modes. Compared
with the earlier Metal 3.1 render, 54 pixels differed in Windows compiler
mode and five in exact 3.1 mode. The latter differed by at most one
channel level. A second project rendered at 1920 × 1080 with four shared
workers, 53 dispatches and no worker fallbacks. A third used a Chinese
file name with spaces. Its SHA-256 stayed unchanged.

### Choosing a scheduler

Leave **Cooperative** selected for a first launch. The two- and four-worker options are experimental.
Isolated workers use private snapshots. Shared workers support CPU tasks such as Blender
Cycles or llama.cpp and some Unity IL2CPP builds with [idle Metal buffers](ARM64-Parallel.md#idle-metal-buffers).
They require the updated vector engine and native imports. The launcher checks
availability before launch. Unreal requires the additional [sparse memory extension](ARM64-Parallel.md#sparse-guest-memory) for shared scheduling. Unity Mono also supports shared workers during [sealed guest JIT execution](Unity-Metal.md#shared-execution-of-guest-jit-code).

Unreal exposes four guest CPUs when using **4 shared workers** and two in other modes.
For other profiles with a fixed guest CPU count, this selection changes the host workers only.
Profiles without a fixed CPU count expose the selected worker count to the guest.
The result shows observed peak concurrency, shared slices and fallbacks. A run can
contain both shared work and fallback. The shareable summary includes the number
of JIT rounds, mapping checks and retirements along with worker build and overlap
times. A high overlap alone does not imply that an app runs faster.
Applications with few runnable threads or frequent graphics services may run slower. A lack of
observed overlap is normal in a single-threaded app. See [ARM64 scheduling](ARM64-Parallel.md).

## Build and install locally

Complete the [CLI setup](Launcher.md#setup) including guest C++ support, the vector engine for a compatible x86-64-v3 CPU, and Apple's Windows Metal compiler for runtime shaders. Use the x64 .NET 8 SDK to build the WPF app and the .NET 8 Desktop Runtime to run it. The application remains inside the checkout. Copying the EXE alone omits the worker, runtime and dependencies.

```powershell
.\tools\build-guest-engine.ps1 -Vectors
.\tools\build-desktop.ps1 -BuildBackend
.\dist\Congeal\Congeal.exe
```

If the backend is already built with the multi-draw and grid-2d features, pass `-BackendDir target/release` instead of `-BuildBackend`. Both the DLL and its stage helper are copied and checked. Set `CONGEAL_PYTHON` to the absolute path of the desired Python executable to override interpreter discovery. The worker runs in isolated mode and looks for Unicorn in `pebble-lab/build/deps` or the interpreter's installed packages.

## Standalone local folder

For a private copy on a compatible Windows x64 PC, complete the CLI setup
above first. Build the vector engine and backend, including the stage
helper. With Python 3.11+ and the .NET 8 SDK on the build machine, run

```powershell
python -I -B tools/portable_desktop.py --out dist/Congeal-local --backend-dir target/release --download
python -I -B tools/portable_desktop.py --out dist/Congeal-local --verify-only
.\dist\Congeal-local\Congeal.exe
```

The assembler requires a new output folder. It verifies pinned Python
archives, uses a self-contained .NET 8 publish and includes local copies of
the guest runtime, ARM64 engine, Vulkan bridge and shader stage helper.
Omit `--download` if the archives are already in the cache. The SDK also
needs its runtime packs at publish time. No interpreter or .NET SDK
installation is required to launch the resulting folder.

Keep the whole folder together in a writable location. The Windows Vulkan
driver, system runtime dependencies, x86-64-v3 CPU and any needed Apple
shader compiler remain external. The local assembly is for personal
testing. No guest app, compiler, driver or model is included. Review the
upstream terms and source obligations before redistributing binaries.

`--verify-only` checks files against the local inventory before probing the
interpreter, native helpers, ARM64 engine and Vulkan adapters. The inventory
detects accidental changes, not the authenticity of a folder received
from someone else. Reports, imported apps and normal shader caches can
change without affecting this check. The launcher gives short bilingual
explanations for common failures and keeps detailed diagnostics local.

## Keep Unity preferences

Select **Keep app prefs** on the detected Unity Mono or IL2CPP profile to restore
a previous session's `NSUserDefaults` and save changes on normal exit, window
close or a graceful **Stop**. This is off by default. It is independent of
**Remember setup**, which can remember the checkbox for future launches.
Changing the executable or reopening an app without a saved setup clears the
checkbox. Keep separate backups of any important data. Games can store progress
in other files, such as the [Afterfall world](Unity-Metal.md). This option
only preserves the defaults dictionary.

Each local snapshot under `target/desktop/preferences` is a private JSON file
limited to 1 MiB. Congeal selects it by resolved bundle path, version, entry,
profile, ARM64 executable digest and bundle identifier. Only one session can
update it at a time. The runner validates the application identity and the
launcher verifies the completed file before replacing the previous one. A
blocked guest, failed export, forced stop or frame-limited test leaves the
previous snapshot intact. Turn off **Keep app prefs** to ignore an incompatible
snapshot. Clearing history does not erase preference data. Avoid sharing the
preferences directory or full logs.

Two launcher runs of BAYSHIFT restored all 13 entries after a graceful stop.
The same check on SwarmECS with two shared workers restored all eight entries.
In both cases the imported digest matched the first export. To repeat the
check with a trusted Unity app that writes preferences, use the self-test with
`--cancel --keep-preferences`, then repeat with `--restored` as well. This
writes local preferences for the selected app.

## Local data

* The launcher stores paths in `Congeal/recent.json`, display metadata, pins and the last filtered summary in `Congeal/library.json`, and optional launch choices and entry fingerprints in `Congeal/profiles.json` under local application data. Clearing **Remember setup** forgets the current app's saved choices. Treat these files as private.
* When available, the launcher reads a bounded PNG thumbnail from the declared local ICNS file. The library stores only a fixed 64 × 64 BGRA thumbnail. Listing apps never opens their folders or contacts an icon service.
* Imported bundles stay in `target/desktop/imports` under a SHA-256 directory. Reimporting an unchanged ZIP reuses the copy. Imports require a single outer app with a regular Info.plist and a compatible executable. The importer rejects ambiguous paths, unsupported links, encrypted files and expanded contents over 12 GiB.
* Reports stay in `target/desktop/reports`. Imports and reports can be removed while no guest is running. Check reports before sharing them. Neither reports nor application files are uploaded by the launcher.

## Verification

`python -I -B tests/desktop.py` runs the offline importer and profile tests. The optional WPF self-test takes a trusted bundle or ZIP, records only the launcher's own UI under `target/desktop/smoke` and leaves normal history untouched. Without an explicit test option it only checks the selected app. Add `--run` for three frames or `--cancel` for a stop during loading. With Blender, `--run --blend .\scene.blend` instead renders the selected camera at four samples and checks the image preview. Add `--library` to check pins, filtering, retention, GPU mismatch and removal in temporary storage. With `--library --run`, pass `--saved-entry` and the expected ARM64 slice SHA-256 to exercise quick launch. Use `--library --previous` followed by an existing `share.json` to check the report UI without running a guest. Add `--settings` to check saving, reopening and forgetting a profile in an isolated directory, `--shared` to select four shared workers, or `--isolated` for two isolated workers. Unity and Unreal tests also accept `--720p` or `--1080p`. For example, `--settings --run --720p` verifies preference handling and a three-frame launch.

```powershell
.\dist\Congeal\Congeal.exe --selftest .\Pebble.app --run
.\dist\Congeal\Congeal.exe --selftest .\PAL3_v0.97_macOS_universal.zip --run --en
```

On the validation machine, the WPF path rendered three frames and nine draws with Pebble 1.0.6. The PAL3 v0.97 ZIP path delivered three swapchain presentations and nine draws. A separate PAL3 stop test produced a cancelled report. SwarmECS presented three frames with six draws. Blender 4.5.18 presented three frames with 391 draws and 19 dispatches. A three-frame GoKart run issued 1,998 draws and 74 dispatches. GravityMark presented three startup frames with 20 draws at the 1080p, one-million-asteroid setting. These short end-to-end checks do not measure scene performance or a benchmark score. See the [independent IL2CPP test](Game-Engines.md) for input and frame-content validation.

The local standalone assembly also passed the three-frame checks with
a system-only search path and a working directory outside the project.
Pebble recorded nine draws. PAL3 IL2CPP recorded nine draws and three
swapchain presentations. Director's Cut UE5 recorded 2,010 draws, 250
dispatches and three swapchain presentations. The inventory and offline
probe passed again after all three. These tests used the same Windows
machine with a Vulkan driver and the Apple compiler installed.
