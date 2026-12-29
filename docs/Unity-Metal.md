# Unity players on Windows x64

These tests run published macOS applications on a local NVIDIA GeForce RTX 4060 Laptop GPU. The launcher selects the ARM64 Mach-O slice, preloads the bundled Mono libraries and lets Mono generate ARM64 instructions in guest memory. Congeal translates those instructions and the Unity player, handles selected Darwin and Cocoa calls, and executes Metal work through Vulkan. Use trusted software only. This is an experimental compatibility layer without security isolation.

## Guest JIT permissions

The optional vector engine can apply one permission change to up to 256 guest JIT ranges in a single transaction. It requires an exact match for each complete mapping, in address order, backed by private guest RAM. It checks the entire list before changing any range. Split or replaced mappings are looked up afresh. Unsupported cases and older engines use the original per-range operations. Memory listeners still refresh the CPU translation caches. The [memory tests](../tests/guest_memory.py) check permission faults, guest code replacement, invalid ranges, external mappings and addresses in the current instruction stream.

Two instrumented SwarmECS runs each made 35,644 permission transitions. Cumulative time inside the transition service fell from 15.19 s to 0.97 s. The second run recorded 35,643 batches and one fallback. Both passed the player self-test, saved the Overview screenshot and exited with code zero. Startup animation lengths, tracing overhead and concurrent work differed. This comparison only characterizes permission handling. Active simulation remains CPU-bound.

## SwarmECS Sandbox v0.4.0

The [universal release](https://github.com/futuredo/swarm-ecs-sandbox/releases/tag/v0.4.0) uses Unity 6000.3.9f1. The tests ran the 10,000-agent scene at 960 × 540. All passed the player's deterministic twin-world probe. All 18 Metal library requests succeeded in each run with no language version fallback or pipeline failure. These runs issued no compute dispatches.

| Test | Presentations | Vulkan submissions | Draws | Timed GPU work | Wall time | End condition |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| `swarm` | 120 | 300 | 1,853 | 109.69 ms | 166.27 s | Frame limit |
| `swarm-exit` | 118 | 288 | 1,217 | 96.93 ms | 166.02 s | Guest exit 0 |
| `swarm-exit-bc` | 119 | 291 | 1,220 | 96.62 ms | 183.42 s | Guest exit 0 |

### What passed

* **Keyboard input.** The launcher sends Space, 2 and Space as six key events. The test checks the highlighted Overview and Navigation tabs, the pause label and motion in a fixed 182 × 119 region. It counts pixels where at least one RGB channel changed by more than 20. The region changed by 3,417 pixels before pause, zero during pause, zero after the view switch while paused, and 3,712 after resume.
* **Readback and exit.** The player's [built-in capture mode](https://github.com/futuredo/swarm-ecs-sandbox/blob/v0.4.0/Assets/SwarmSandbox/Runtime/SwarmAutomatedCapture.cs) synchronized 2,073,600 bytes and wrote a PNG to the guest filesystem. After the application exited normally, the harness decoded that PNG and compared all 518,400 RGB pixels with the last four independently captured drawables. Presentation 117 matched exactly in the default run and 118 in the BC run. The check allows a different matching frame within that range on another run.

### Lock and clock overhead

The native import bridge handles a successful `pthread_mutex_trylock` or `os_unfair_lock_trylock` only after observing a release and finding a free cached slot. Contended and recursive acquisitions still go through the scheduler. For `mach_absolute_time` and `mach_continuous_time`, the bridge checks whether the Windows performance counter has the same epoch as the existing guest clock and an exact integer conversion to nanoseconds. Pending graphics work forces the ordinary service. The [scheduler tests](../tests/guest_scheduler.py) cover return values, ownership handoffs, clock bounds and fallback.

Two `swarm-exit-bc` runs on the same host with the same vector engine and Vulkan DLL both ended at a matching screenshot and a normal guest exit.

| Run | Wall seconds | Presentations | Inlined locks | Inlined Mach calls / all clock calls | Exact screenshot match |
| --- | ---: | ---: | ---: | ---: | ---: |
| Before | 163.28 | 99 | 1,123,673 | 0 / 275,814 | 98 |
| After | 118.14 | 90 | 1,439,544 | 269,589 / 276,391 | 89 |

Splash timing, simulation work and host load varied. These are end-to-end observations. Use the counters to confirm the fast paths on a new run.

For a fixed work count, set `LIBUNICORN_PATH` to the absolute path of the vector build directory and run `python -B tests/guest_gate.py --count 30000 --repeat 3`. The test alternates the service order, checks the final register state, validates timestamps against the host interval and checks for leaked lock ownership. In this synthetic loop the median of 30,000 `mach_absolute_time` queries fell from 346.5 to 1.9 ms. The same number of uncontended pthread trylock/unlock pairs took 1,250.1 and 3.0 ms. The Python control executes both lock operations in Python. Previous vector builds could already accelerate some unlocks. These timings isolate import costs and do not predict game frame rates.

### Mouse input

The [window test](../tests/pointer_apps.py) waits for the player's deterministic probe to pass before scheduling input. Its hidden Win32 window receives nine pointer messages, including a press and release on separate frames. The test clicks Pause, Navigation and Resume and checks the tab highlight and agent movement. It uses the same 182 × 119 image region as the keyboard test. Changed pixel counts were 3,266 before pause, zero while paused, zero after switching tabs and 3,005 after resume.

The Vulkan swapchain presented 63 frames and read back only eight. All nine pointer messages reached guest responders and no key events were sent. The player issued 1,559 draws and 169 submissions. The run took 100.72 seconds including startup. It ended when the harness posted a close message to its own window. The number of splash frames varies between runs.

The pointer test now compares the paused Navigation region at offsets 16 and 17. In a run with empty shader caches the tab changed at offset 15, three presentations after the click. Comparing 14 and 15 included the transition. The checks still require the original tab before the click, the new tab afterward, zero changed pixels in both paused pairs and visible movement before and after the pause. Offline verification retains the old offsets and checks for earlier captures.

### Sampling generated code

Pass `--profile-blocks` to the Unity commands in [the application harness](../tests/arm64_apps.py) or [the pointer harness](../tests/pointer_apps.py). Use the same options with `--verify-only` to recheck a run. The pointer harness writes interval counts in `samples.json` at the first ready presentation and each captured frame. Frame offsets start at scene readiness. Time and block visits are cumulative, while sample counts cover the preceding interval. The verifier checks each class against the process report. It accepts a short final interval between the last capture and handling the close message.

In two runs with `--prefer-main-thread` the pointer test observed the following. Another workload was running during sampling. The proportions describe sampled guest execution and are not a breakdown of wall time.

| Player and interval | Block visits (millions) | Samples in live JIT mappings | All samples | JIT share |
| --- | ---: | ---: | ---: | ---: |
| SwarmECS, through scene readiness | 1,150.6 | 537 | 2,462 | 21.8% |
| SwarmECS, active, after offset 1 through 4 | 1,872.1 | 1,411 | 1,433 | 98.5% |
| SwarmECS, paused, after offset 8 through 17 | 10.0 | 17 | 72 | 23.6% |
| SwarmECS, resumed, after offset 23 through 24 | 640.5 | 547 | 553 | 98.9% |
| Afterfall, through the readiness marker | 970.3 | 44 | 3,509 | 1.3% |
| Afterfall, first Settings visit, after offset 2 through 10 | 672.0 | 906 | 1,866 | 48.6% |

SwarmECS changed 3,266, 0, 0 and 2,919 pixels in the four image comparisons. A separate run sampled 1,346 of 1,367 active observations in JIT mappings over the same three frames. The two players had no dropped samples. The [launcher notes](Launcher.md) describe the 10 ms sampler and its gaps. Neither test records JIT addresses or generated instructions.

### Compressed textures

The optional `swarm-exit-bc` test selects the partial Mac 2 graphics profile. The same backend handled two BC3 sRGB textures and three block-padded mip copies without Unity's software decompression warning. The peak texture staging allocation fell from 15,376,032 bytes to 11,597,860 bytes (24.6%). This counter covers temporary texture uploads. Total GPU memory and frame rate are separate measurements.

The active simulation ran slowly. Frames 102 to 105 took 16.78 seconds (about 0.18 FPS). Other development work ran concurrently. GPU time sums timed batches and excludes CPU translation and other host work. The timings are individual observations. Audio initialization failed. The default profile uses software texture decompression. Networking and other Unity releases are outside these checks.

### Reproduce

1. Follow [launcher setup](Launcher.md#setup), including the guest libc++ build. The tests used Metal Developer Tools for Windows 1.2.
2. Verify `SwarmECS-Sandbox-v0.4.0-macOS-universal.zip` against the publisher's checksum `0ecea87cca37ef14073e37f78a8580273b93d2c5e4f617d3ce33337637d3e6e9`. Extract the complete `SwarmECS.app` under `target/apps`. The harness checks a digest of all 151 relative filenames and file contents before and after each run.
3. Run in PowerShell from the repository root. Use fresh output directories, your own installed font files and the appropriate GPU substring. The font mounts are read-only.

```powershell
python -I -m pip install numpy Pillow
.\tools\build-guest-engine.ps1 -Vectors
cargo +stable-x86_64-pc-windows-gnu build --release --locked --features multi-draw,grid-2d --target-dir target/multi-draw
$opts = @(
  '--app', 'target/apps/SwarmECS.app',
  '--engine', 'target/guest-engine/vectors',
  '--backend', 'target/multi-draw/release/reverse_molten.dll',
  '--gpu', '4060', '--timeout', '720',
  '--font', (Join-Path $env:WINDIR 'Fonts/arial.ttf'),
  '--font', (Join-Path $env:WINDIR 'Fonts/arialbd.ttf')
)
python -I -B tests/arm64_apps.py swarm @opts --out target/apps/input-1
python -I -B tests/arm64_apps.py swarm-exit @opts --out target/apps/exit-1
python -I -B tests/arm64_apps.py swarm-exit-bc @opts --out target/apps/exit-bc-1
python -I -B tests/pointer_apps.py swarm @opts --out target/apps/swarm-pointer-1
```

Each run retains its report, launcher log and sampled frames. The exit test also writes `swarm.png`. Repeat a command with `--verify-only` to check saved results. The keyboard test uses a fixed input schedule. A slow startup can miss that schedule and will fail the visual checks. For manual input, run `python -I -B tests/pointer_apps.py swarm @opts --interactive --out target/apps/swarm-live-1`. This opens a visible Vulkan window without automated input or frame capture. Close the window to end the session.

## Afterfall v0.1.1

The [universal release](https://github.com/Ale-Newport/AfterFall/releases/tag/v0.1.1) uses Unity 6000.3.28f1. Its [built-in tour](https://github.com/Ale-Newport/AfterFall/blob/v0.1.1/Assets/_Afterfall/Scripts/Presentation/Game/AutoTour.cs) navigates the main menu, new game, load game, settings and controls screens. The test checks the content and dimensions of the five distinct screenshots, validates the order of tour messages and requires the final guest screenshot to match a completed drawable pixel for pixel in RGB.

The menu run stopped at presentation 167 with 377 submissions, 601 draws, no compute dispatches and 10,368,000 bytes of managed texture readback. All eight shader requests succeeded without a language version fallback. Presentations 160 through 167 all matched the controls screenshot. The run took 449.39 seconds on the host. Timed GPU work summed to 160.43 ms. The `png-limit` status indicates a screenshot checkpoint. It does not establish normal shutdown or gameplay. Audio initialization failed and Unity used software texture decompression.

### Menu input and preferences

The ordinary player starts without the tour flag. It needs a key window to receive input. The guest main loop sends the initial application, main window and key window notifications to delegates and observers once the guest window is ready. The test keeps the host window hidden and posts Win32 messages to that window alone. It uses a Vulkan swapchain and reads back only eight checkpoints.

In each launch seven clicks open Settings, toggle **Invert vertical look**, go back, reopen Settings, go back, open Controls and close it. The test checks the checkbox on screen before and after the click and after reopening the panel. It also checks the controls text and compares all four main menu images pixel for pixel in RGB. Each launch ends with a host window close. The [full tour](#complete-tour-and-save-recovery) separately exercises normal guest exit.

Both runs delivered all 21 pointer messages with zero unhandled events. The first run showed the option off, on and on again. The second opened with the option on, switched it off and kept it off. Its first Settings image matched the reopened panel from the first run byte for byte in RGB. The other seven game settings were unchanged. The two sessions took 291.92 and 289.48 seconds and presented 150 and 147 frames, including the splash screen. Each accepted all eight shader requests.

Use the [pinned release](#reproduce-the-tour), a fresh output directory for each run and the same two fonts. Run the second test in a new process with the first run's private preferences file.

```powershell
$menu = @(
  '--app', 'target/apps/AFTERFALL.app',
  '--engine', 'target/guest-engine/vectors',
  '--backend', 'target/multi-draw/release/reverse_molten.dll',
  '--gpu', '4060', '--timeout', '1200',
  '--font', (Join-Path $env:WINDIR 'Fonts/arial.ttf'),
  '--font', (Join-Path $env:WINDIR 'Fonts/arialbd.ttf')
)
$first = 'target/apps/afterfall-menu-1'
$second = 'target/apps/afterfall-menu-2'
$restore = Join-Path $first 'defaults.json'
python -I -B tests/pointer_apps.py afterfall @menu --out $first
python -I -B tests/pointer_apps.py afterfall @menu --out $second --import-defaults $restore
python -I -B tests/pointer_apps.py afterfall @menu --out $first --verify-only
python -I -B tests/pointer_apps.py afterfall @menu --out $second --import-defaults $restore --verify-only
```

For a visible window with manual input, add `--interactive` to a fresh run. The [launcher](Launcher.md) saves explicit scalar `NSUserDefaults` values to a new file. It identifies an application by the ARM64 executable digest and bundle identifier. These files can include private Unity identifiers. Keep them out of source control. The snapshots exclude world saves.

### Scheduling a busy window

The original [Unity player code](https://github.com/Ale-Newport/AfterFall/blob/v0.1.1/Assets/_Afterfall/Scripts/Presentation/Rendering/ProceduralTextures.cs) starts generating the surface catalogue on background threads just after scene load. In one instrumented 10-second interval, the guest main thread consumed just over 60 ms of host thread CPU time and blocked or yielded on 192 of 196 slices. The same run spent most of the interval on workers. A separate instrumented menu run counted 603.5 million thread-local lookups and 418 million sine and cosine calls combined.

With `--prefer-main-thread`, the launcher shares a nominal 1 ms budget among ready workers while the main thread is runnable, with a minimum of 125 µs per worker. When the main thread blocks on a mutex, the scheduler can run its owner next and return to the main thread on release. It takes the next regular runnable thread after at most eight targeted selections. Suspension, wait conditions, guest deadlines and lock ownership checks still apply. A blocked main thread waiting on a semaphore, condition variable or timer allows ordinary 25 ms worker slices.

| Afterfall menu test | First menu sample | Total | Thread switches | Early worker deadlines | Targeted selections |
| --- | ---: | ---: | ---: | ---: | ---: |
| Default | 234.45 s | 269.64 s | 25,959 | — | — |
| Prefer main thread | 35.19 s | 57.58 s | 10,314 | 7,474 | 765 |
| Prefer main thread, restored setting | 34.69 s | 72.25 s | 22,154 | 18,298 | 1,665 |

The runs used the same engine, Vulkan DLL and application, one at a time, with the preferred run first. All three passed the seven-click menu test. The third launch started with the saved option checked and switched it off again. Between the two fresh starts, seven of eight checkpoints matched exactly in RGB. The remaining difference was confined to a strip of the reopened settings panel. The first sample uses a monotonic clock just before PNG encoding, after reading back the second presentation following the scene marker. It includes startup and does not measure input-to-display latency.

The faster session closed while more background work was outstanding. It executed 31.6 million inline math calls compared with 453.3 million in the control. The test measures how soon the menu responds. World generation can still wait for textures, and one translated context runs at a time. This option can delay background work. It is off by default.

The [SwarmECS input test](#mouse-input) and [Blender viewport](Native-Apps.md#selecting-and-zooming-in-the-viewport) also passed with `--prefer-main-thread`. SwarmECS repeated the four pixel counts exactly over 112 presentations with eight readbacks. Blender repeated the selection widths of 57, 20, 57 and 69 pixels over 20 presentations with four readbacks. Both closed on a host message with no unhandled input.

```powershell
# Reuse $menu above. Run one command at a time with new output directories.
python -I -B tests/pointer_apps.py afterfall @menu --out target/apps/preferred-1 --prefer-main-thread
python -I -B tests/pointer_apps.py afterfall @menu --out target/apps/control-1
python -I -B tests/pointer_apps.py afterfall @menu --prefer-main-thread --out target/apps/preferred-2 --import-defaults target/apps/preferred-1/defaults.json
```

### Starting a new game

The `afterfall-camp` test continues through world generation and navigation mesh creation. The game captured the starting camp, character and HUD at 960 × 540. Its sixth screenshot matched presentation 221 exactly. The test also checks the health bars, selected quick slot, clock and color variation in the central landscape. It stops at the screenshot boundary and leaves later gameplay and shutdown unverified.

This run took 901.22 seconds, with 222 presentations, 520 submissions, 16,210 draws, 12,441,600 bytes of managed texture readback and 461.38 ms of timed GPU work. The 82 MSL 2.3 requests all succeeded with no pipeline failures or version fallback. The CPU path recorded 25.30 billion guest block visits, 790 million thread-local lookups and 499 million scalar math calls. Interactive performance remains out of reach.

This longer test increases the live texture and buffer handle limits to 4,096 and 8,192. It explicitly enables `--relaxed-debug-groups`. Congeal counted 15 unmatched debug pops and four unclosed groups. Draw and pipeline checks stay enabled. The shorter menu test uses the default limits and strict debug nesting.

### Gathering and building

The `afterfall-play-bc` test continues to midday, harvests fallen branches, opens the backpack and crafting UI, selects construction mode and previews a wooden foundation. The guest reported two logs collected and a valid preview. The eleventh screenshot showed two approaching enemies. It matched presentation 413 of 414 pixel for pixel. Tests check the event order, crafting and placement controls, green preview, HUD, eleven distinct image digests and the final image against completed Vulkan drawables. The enemy count is a visual observation.

The Mac2Graphics run allocated two BC1 and two BC3 textures and used three padded blits. Unity reported no software decompression. The run took 901.80 seconds, issued 154,738 draws in 971 submissions and read 22,809,600 bytes back through managed textures. All 84 MSL 2.3 requests succeeded. Timed GPU work totaled 2.75 seconds. The game's six-frame camp sample averaged 1,020.9 ms per frame. The tour uses an eightfold timeout allowance, the same resource limits as the camp test and relaxed debug markers (178 unmatched pops, 55 unclosed groups). The run stops at `06_infected.png`. It does not test placing a completed building, combat, the remaining tour or shutdown. Audio initialization still fails.

### Complete tour and save recovery

The original ARM64 player finished its built-in tour at 960 × 540 and exited with code zero. All 32 requested RGB images were distinct. The last screenshot, taken after the save was reopened, matched presentation 1,840 of 1,842 byte for byte in RGB. The harness uses the release's own checkpoints, verifies the exported image hashes and checks the final eight completed Vulkan drawables. The run kept all 176 bundle files unchanged.

The player built a settlement, recruited two colonists, grew and harvested a crop, defended a shelter, ran a pump and charged a battery. The battery powered three workshops at night after the generator was switched off. The tour also covered a death, respawn, recovery of ten items, pause, resume and the debug overlay. The guest restored 56 of 56 structures, both colonists, the planted crop, workshop recipe, power connection and battery charge. Save replacement used two guest hard links. The save lived in the guest filesystem for the lifetime of this process. This test does not cover opening that save on a later launch.

| Measurement | Full tour |
| --- | ---: |
| Elapsed time | 2,314.55 s |
| Submissions with GPU timestamps | 5,260 / 5,260 |
| GPU timestamp intervals, summed | 35.75 s |
| Draws | 2,542,558 |
| Accepted MSL 2.3 requests | 96 / 96 |
| Managed texture readback | 66,355,200 bytes |
| Start camp / strategic map / night | 998 / 482 / 1,450 ms per frame |

The guest sampled only six, seven and three frames respectively. Other work ran on the laptop during this tour. The game reported zero tour errors. Audio initialization failed, Mono warned about six worker aborts during shutdown, and relaxed Metal debug markers counted 5,422 unmatched pops and 1,396 unclosed groups. With the two font files mounted, the debug overlay no longer logged a missing font. No command buffer remained active at exit.

### Reopening a saved world

The [world test](../tests/afterfall_save.py) starts the ordinary ARM64 player twice. The first launch clicks **New Game**, keeps the default Survival settings and enters a random world. The second uses the same unmodified application with one [private snapshot](Launcher.md) in its guest filesystem. Both launches send Escape to pause and click **Quit to desktop (saves first)**. Input goes to a hidden Win32 swapchain window. Both launches require a normal guest exit with code zero. Neither enables the tour.

The second launch checks the additional [Continue button](https://github.com/Ale-Newport/AfterFall/blob/v0.1.1/Assets/_Afterfall/Scripts/Presentation/UI/MenuScreens.cs) before clicking it. The game reads its own [save format](https://github.com/Ale-Newport/AfterFall/blob/v0.1.1/Assets/_Afterfall/Scripts/Persistence/SaveSerializer.cs). The test verifies the import against the original file, checks the HUD, landscape and pause menu, and compares the exported worlds. Object IDs, types and positions must match, along with the seed, inventory and player spawn. Elapsed game time must advance and the save count must increase by one.

| Launch | First menu sample | First HUD sample | Total | Draws | Presentations / readbacks | Saved bytes |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| New Game | 33.94 s | 482.14 s | 504.48 s | 60,828 | 138 / 11 | 487,709 |
| Continue | 36.55 s | 458.03 s | 481.19 s | 60,931 | 124 / 10 | 479,250 |

Both launches preserved all 176 application files. All 31 structures and 1,357 resource nodes matched across saves. Player position was unchanged. World simulation time advanced from 1.75 to 3.50 seconds and the save counter went from one to two. Replacement produced one guest hard link on the second run. The test delivered 15 pointer and four key events with zero unhandled events. Both runs accepted all 82 MSL requests.

These are individual observations with other work on the host. Timed GPU intervals summed to 0.96 and 0.52 seconds. The launcher thread used 493.23 and 475.14 seconds of CPU time. The menu responds well before play begins. Loading a save still incurs the cost of background generation. Audio failed to initialize. Both runs used relaxed debug markers with 54 unmatched pops and 17 unclosed groups each. Mono logged worker abort warnings at shutdown. No command buffers remained active.

Use the `$menu` arguments from [Menu input and preferences](#menu-input-and-preferences) and two fresh directories. The harness enables `--prefer-main-thread` and uses the first slot, `save1.afsave`. Increase the timeout on slower hosts.

```powershell
$world1 = 'target/apps/world-1'
$world2 = 'target/apps/world-2'
$previous = Join-Path $world1 'world.cgsave'
python -I -B tests/afterfall_save.py @menu --out $world1
if ($LASTEXITCODE) { throw 'New game failed' }
python -I -B tests/afterfall_save.py @menu --out $world2 --restore $previous
if ($LASTEXITCODE) { throw 'Continue failed' }
python -I -B tests/afterfall_save.py @menu --out $world1 --verify-only
python -I -B tests/afterfall_save.py @menu --out $world2 --restore $previous --verify-only
```

For manual play, open a visible window with the second snapshot. The interactive mode leaves input to you. Choose **Continue** and use the game's pause menu to save and quit. A new `world.cgsave` will be written in the output directory. Omit `--restore` and its argument to start fresh. If no save exists on exit, `--save-world` reports an error. Keep snapshots and preferences private.

```powershell
python -I -B tests/pointer_apps.py afterfall @menu --interactive --prefer-main-thread --restore (Join-Path $world2 'world.cgsave') --save-world --out target/apps/world-live-1
```

### Reproduce the tour

Use the same build as above. Verify `AFTERFALL-v0.1.1-macOS-universal.zip` against SHA-256 `568bff3f5d61b2f27f1f83e40be139d316fc3b3934d3195cb709545dcef91913` and extract the complete app. The harness checks all 176 relative filenames and file contents before and after execution. No game files or screenshots are distributed here.

```powershell
python -I -B tests/arm64_apps.py afterfall --app target/apps/AFTERFALL.app --engine target/guest-engine/vectors --backend target/multi-draw/release/reverse_molten.dll --gpu 4060 --timeout 1300 --out target/apps/afterfall-1
python -I -B tests/arm64_apps.py afterfall-camp --app target/apps/AFTERFALL.app --engine target/guest-engine/vectors --backend target/multi-draw/release/reverse_molten.dll --gpu 4060 --timeout 2250 --out target/apps/camp-1
python -I -B tests/arm64_apps.py afterfall-play-bc --app target/apps/AFTERFALL.app --engine target/guest-engine/vectors --backend target/multi-draw/release/reverse_molten.dll --gpu 4060 --timeout 3000 --out target/apps/play-bc-1

$full = @(
  '--app', 'target/apps/AFTERFALL.app',
  '--engine', 'target/guest-engine/vectors',
  '--backend', 'target/multi-draw/release/reverse_molten.dll',
  '--gpu', '4060', '--timeout', '10800',
  '--font', (Join-Path $env:WINDIR 'Fonts/arial.ttf'),
  '--font', (Join-Path $env:WINDIR 'Fonts/arialbd.ttf'),
  '--out', 'target/apps/full-tour-1'
)
python -I -B tests/arm64_apps.py afterfall-tour-bc @full
if ($LASTEXITCODE) { throw 'Tour failed' }
python -I -B tests/arm64_apps.py afterfall-tour-bc @full --verify-only
```

Add `--verify-only` to recheck an existing run. The guest writes PNGs into its virtual filesystem. The launcher exports only the requested files and the last eight completed frames.

## Shared execution of guest JIT code

Opt-in shared workers can run ARM64 code generated by Mono while the parent
is parked. Before a group starts, the scheduler checks the current mapping
generation, the set of guest JIT allocations and the instruction cache flush
counter. Every allocation must be a complete, aligned RX region. A thread
in write mode cannot participate. Permission changes invalidate the previous
worker generation. A flush with no address-space edits also retires all
worker translations. JIT pages remain guest memory.

The following commands reuse the SwarmECS options above. Compare schedulers
with the same number of CPUs visible to Unity. Cooperative scheduling remains
the default.

```powershell
python -I -B tests/arm64_apps.py swarm @opts --unity-cpus 2 --out target/apps/mono-control
python -I -B tests/arm64_apps.py swarm @opts --unity-cpus 2 --shared-workers --parallel-workers 2 --out target/apps/mono-shared
python -I -B tests/arm64_apps.py swarm-exit-bc @opts --unity-cpus 2 --shared-workers --parallel-workers 2 --out target/apps/mono-exit
```

On an RTX 4060 Laptop GPU, two 120-frame shared runs passed the six key
events, view change, pause and resume checks. They recorded 778 and 831
native rounds with 15.55 s and 17.14 s of overlap. A separate run used
the player's own Overview export and exited normally in 91.781 s. The
960 × 540 PNG matched presentation 120 of 121 pixel for pixel. Its 1,396
native rounds produced 2,792 shared slices with 30.09 s of overlap.
All three runs had zero replayed slices and one preflight fallback before
the first guest JIT mapping. All 18 shader libraries were accepted.

The scene advances 10,000 agents according to elapsed time. At the same
presentation number two runs can show different logic ticks. Reducing the
time slice from 25 ms to 3 ms increased mean elapsed time from 62.38 to
79.78 s in a four-run comparison. The average interval within the two
active portions (102–105 and 117–119) also increased from 2.86 to 3.71 s.
This test demonstrates correctness and concurrent execution. Timing varies
with simulation progress and is insufficient to claim a general speedup.
