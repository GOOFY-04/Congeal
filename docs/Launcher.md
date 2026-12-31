# Congeal ARM64 launcher

Use `congeal.cmd` from the repository root on Windows x64. It runs trusted macOS ARM64 command-line binaries and selected single-view applications in a Windows process and sends supported Metal work to a local Vulkan GPU. The runtime needs no running Mac or macOS installation. Treat the input as native code. Congeal provides **no security isolation**.

For a windowed interface, see the [desktop launcher](Desktop.md). Its worker uses the same runtime and reports.

## Setup

Install a Vulkan driver, 64-bit Python 3.12, MinGW-w64 GCC, Git and the Rust GNU toolchain. Runtime MSL compilation uses [Apple Metal Developer Tools for Windows](https://developer.apple.com/metal/tools/). The validation machine used version 1.2. Set `RM_METAL_BIN` to the compiler directory if installed in a different location.

```powershell
python.exe -m pip install --target pebble-lab/build/deps unicorn==2.1.4 Pillow numpy
rustup toolchain install stable-x86_64-pc-windows-gnu
cargo +stable-x86_64-pc-windows-gnu build --release --locked
.\congeal.cmd devices
.\congeal.cmd doctor --gpu 4060
```

GCC builds a small local timing helper the first time a guest runs. The launcher loads `target/release/reverse_molten.dll`. Precompiled, compatible Metal libraries can run without the MSL compiler. Some tests in this repository use a separate copy of the backend.

C++ guests such as Geekbench also need a guest `libc++.1.dylib`. Build it once in a Linux or WSL shell at the repository root. The tested toolchain used Clang, Clang++ and LLD 21.1.8, Bash, curl, tar, xz, sed and sha256sum. Ensure the unversioned commands are on the Linux PATH. The script downloads and verifies the [Scion build inputs](https://github.com/inigo99/scion/tree/86d31e817577e3e647cac49eb7182cf762bd4fc0) and LLVM 18.1.8 runtime sources. It builds ARM64 code and installs it under the ignored `pebble-lab/build` directory.

```bash
bash tools/build-guest-libcxx.sh
```

WSL is only a build environment here. Run the launcher and Vulkan tests in Windows.

### Check the host

With Python alone, use `inspect` to read executable headers and dependencies. The `devices` command needs the Vulkan backend but works without Unicorn. Run `doctor` to execute two synthetic ARM64 instructions and open the selected Vulkan device. These checks never start a guest application. The JSON report shows the loaded engine digest and the Vulkan index and name. It omits host paths and loader error text.

A zero exit status indicates that the core checks passed. Exit 1 indicates a missing requirement or an unsuccessful probe. The timing helper can be cached or ready to build with GCC. The probe checks for a compiler but does not run it. Check the separate `optional` fields for the guest C++ library, Metal compiler tools, PNG support and native import helper. These checks establish availability only. An application can still require unsupported APIs.

To test a second build without replacing a running DLL, pass `--backend target/timed/release/reverse_molten.dll` to `devices`, `doctor`, `run` or the Geekbench, graphics and compute bundle tests. Build it with `cargo +stable-x86_64-pc-windows-gnu build --release --locked --target-dir target/timed`. Only load trusted DLLs. Supply the same backend path to the report verifier.

## Choose the executable

```powershell
.\congeal.cmd inspect "Example.app"
.\congeal.cmd inspect --entry Resources/tool "Example.app"
.\congeal.cmd run --entry Resources/tool --gpu 4060 --report target/run.json "Example.app" -- --help
.\congeal.cmd run --gpu 0 --frame target/last.png .\ExampleTool -- arg1 arg2
```

- `inspect` lists candidate executables under `Contents`, including ARM64 slices in universal files. Use the paths it prints with `--entry`. For a selected executable, `dependencies` summarizes system frameworks, Swift libraries, libc++ linkage and unresolved relative install names across all linked images. This is a static inventory. It cannot determine which APIs the guest will call.
- `run` accepts a standalone executable, a binary inside a bundle, or an app directory. A directory defaults to `CFBundleExecutable` under `Contents/MacOS`. A wrapper script requires explicit selection. The launcher never runs it through a host shell.
- `--cli` selects a single same-name ARM64 companion directly under `Resources` or `Helpers`, ignoring case, spaces, dots, underscores and hyphens. An ambiguous or missing match requires `--entry`. The launcher uses no product database.
- `--export-defaults settings.json` saves the main process's explicit `NSUserDefaults` values in a new file on exit 0 or when the host closes a live swapchain window. Use `--import-defaults settings.json` on a later launch with the same ARM64 executable and bundle identifier. The options are independent. To retain edits after importing, choose a different new export file. Without these options, preferences stay private to the process.
- A defaults snapshot holds at most 4,096 scalar values in 1 MiB of UTF-8 JSON. Supported types are strings, booleans, signed 64-bit integers and finite floating-point numbers. Registered fallbacks, arbitrary files and game saves are excluded. Use trusted snapshots only. Keep them private. Reports record the key count, size and SHA-256 digest. Closing the host window exports values already received by the bridge and skips any later guest shutdown work.
- `--export-save slot.dat new.cgsave` copies one closed, nonempty file of up to 16 MiB from a guest subdirectory of `~/Library/Application Support` into a new snapshot. The basename must match a single in-memory file. Ambiguous names, open writers, input mounts and existing output files are rejected. The main process must exit with code zero or the host must close a live swapchain window. Wait for the application to finish writing before closing the window.
- `--import-save previous.cgsave` restores one file at its original guest location before main runs. The application can edit the restored copy. Add `--export-save slot.dat next.cgsave` to keep the result. The snapshot contains the relative guest path and file content, an application identity derived from the ARM64 executable and bundle identifier, and a SHA-256 checksum. The guest filename never becomes a host path. Use only trusted snapshots. They are unencrypted and may contain private information. Reports contain sizes and hashes. Preferences, companion files and backup saves require separate handling.
- `--stdin-file FILE` reads at most 1 MiB from one regular file into the main process's standard input. The guest receives the original bytes through a shared file position for stdio and reads on descriptor zero. The file is not mounted by this option. Use UTF-8 and LF for text. Keep prompts and logs private.
- `--stdin-lines` accepts UTF-8 input on demand from the console or a pipe. It shares the same 1 MiB limit, converts CRLF to LF and counts time spent waiting for input against `--timeout`. Choose either this or `--stdin-file`. The standard report records line and delivered byte counts. The guest can read anything typed while the option is active.
- `chmod` stores permission bits on in-memory files and directories under the virtual temporary and home directories. Owner bits affect virtual file opens and access checks. These changes never reach host files. Full POSIX directory permissions and user identities are outside this model.
- `--guest-cpus N` reports a logical CPU count. `--parallel-workers N` independently enables [experimental parallel ARM64 slices](ARM64-Parallel.md). Both default to one.
- `--guest-jit` enables guest-generated ARM64 code for [Unity and Mono](Unity-Metal.md#guest-jit-permissions). The launcher tracks MAP_JIT ranges, applies per-thread read/write or read/execute permissions on cooperative context switches, and invalidates translated code when the guest publishes a change. Generated bytes remain in guest memory. The report records `guestJitMaps`, `guestJitFlushes`, successful permission changes in `guestJitBatches` and per-range retries in `guestJitFallbacks`. The latter two count transitions, including switches between guest threads.
- `--guest-loopback` enables bounded in-memory byte streams for threads of the same guest process. It supports IPv4 connections to `127.0.0.1`, binding to this address or the virtual wildcard, local stream pairs and a subset of Darwin socket options and poll. No Windows socket, DNS resolver or host port is involved. Other addresses and cross-process clients cannot connect. The limits are 128 stream descriptors and 256 KiB per receive queue. This option defaults to off. The report keeps `guestNetwork` false and adds `guestLoopback` counts for connections, accepts, bytes, denied operations and remaining descriptors.
- `--gpu` takes a Vulkan adapter index or case-insensitive name substring. The default prefers a discrete GPU. Only the selected adapter is exposed through Metal. The arguments **after** `--` go to the guest. A guest flag with the same spelling has its own meaning.
- `--library` supplies a guest dependency by filename. Repeat it for more files. The launcher follows direct and transitive dependencies inside a bundle and selects the local guest libc++ for its system install name. Use `--no-libcxx` to disable automatic selection. The loader supports a subset of chained, legacy dyld and indirect fixups. Full dyld resolution, encrypted executables and loading new code at runtime are unsupported.
- `--preload-framework Frameworks/Name.framework` adds a flat, indexed framework from the app’s Contents directory. The loader reads its own Resources/Info.plist, resolves its dependencies and runs the constructors before main. Guest NSBundle and dlopen can then find the preloaded executable. Repeat the option for additional frameworks. Only use this with trusted code. Initialization runs even if the application never requests the framework.
- `--experimental-family 1` or `4` opts into a partial family profile for shader selection. The runtime checks Vulkan workgroup limits and sample counts. Profile 4 also requires cube arrays and subgroup quad operations, and expands the graphics sampler binding space to 32 slots. It does not certify Apple hardware support. [GoKart](Godot-Metal.md) exercises profile 4.
- `--experimental-family 5001` enables a separate partial Metal 3 profile for SIMD reductions. Only the exact family 5001 query can succeed. It requires fixed-width 32-lane Vulkan compute subgroups, the required operations and the [tested limits](Llama-Metal.md#quantized-models-and-simd-reductions). Check `simd32Queries` and `simd32Accepted` in the process report. The option leaves the MSL version, Apple-family responses and sampler count unchanged from the default. It does not implement all features associated with this family. Use it only with a workload known to avoid unsupported features such as BF16 and SIMD-group matrices.
- `--prefer-main-thread` is optional with `--swapchain`. It shortens guest worker time slices while the main thread is ready and can prioritize the holder of a contended main-thread mutex. It requires a live input window and leaves Windows process priority and affinity unchanged. See the [Afterfall comparison](Unity-Metal.md#scheduling-a-busy-window) for tradeoffs.
- `--swapchain` presents a single application-driven CAMetalLayer in a Vulkan window on the rendering device. It requires a visible guest NSWindow with a BGRA8 or linear RGBA16Float drawable and a working Win32 surface. Half-float frames use a [Vulkan blit](https://docs.vulkan.org/spec/latest/chapters/copies.html#copies-blit) to an sRGB surface for SDR display. The guest keeps its original floating-point texture. The surface must support BGRA8 sRGB and the GPU must support linear blitting between the formats. The report counts half-float presentations in `swapchain.linearToSRGB`. With no image options it skips drawable readbacks. Use `--capture-frames` for specific frames. `--frame` requests all readbacks to preserve the last frame, whose index is unknown during rendering. Closing the host window reports `window-closed`. An independent MTKView loop or an external presenter cannot share this option.
- The swapchain window queues local mouse movement, button presses, dragging, vertical wheel steps, Shift, Control and a subset of keys. It converts letterboxed drawable pixels to guest window points without a readback. Delivery happens through the guest application loop or nonblocking AppKit polling. The one-window bridge sends pointer events to the content view and key events to its first responder. It lacks general subview hit testing, tablet pressure, gestures and IME support. Scheduled `--key-tap` input disables live input. `pointerEvents`, `keyEvents` and `modifierEvents` count dequeued events. `unhandledEvents` counts deliveries with no pointer or modifier handler.
- `--buffer-handles` limits live Metal buffers independently of their total size. The default is 2,048 and the maximum is 32,768. The report records both `peakBufferHandles` and `peakBufferBytes`.
- `--key-tap 2:return` delivers a physical key to the guest key window’s first responder or content view after two drawable presentations. The following presentation triggers key-up. Return, Tab, Space, Escape, unmodified A–Z, the ten top-row digits and the four arrow names are supported. Use `--key-tap 8-48:up` to hold the Up arrow between specified presentations. Repeat in increasing order without overlapping key intervals. Scheduled events can reach the guest through a Core Foundation run loop or through nonblocking AppKit event polling and dispatch. The report counts sent and pending events. A guest that stops drawing will not reach later inputs. No host keystrokes are generated.
- `--relaxed-debug-groups` counts unmatched Metal debug markers as `unmatchedDebugPops` and `unclosedDebugGroups`. At encoder completion or command submission the launcher clears leftover nesting only in that scope. The default is to stop on mismatched groups. The depth cap, encoder lifetime, command status and render validation still apply.
- `--stop-after-png /tmp/shot.png new-shot.png` waits for the first application presentation where the guest has closed the named PNG for writing. Repeat with up to 16 distinct guest paths and new host outputs to require every screenshot before stopping. Combine with `--capture-last` for a comparison with recent drawables. The report records `png-limit`, the presentation number in `pngLimit` and verified PNG metadata in argument order in `capturedPNGs`. It omits the guest exit code. An early guest exit or invalid PNG fails the probe.
- `--export-png /tmp/shot.png new-shot.png` requires normal guest exit with code zero. Repeat up to 32 times with unique source and output paths. The launcher validates every image before writing any. The report uses `exportedPNG` for one file or `exportedPNGs` in argument order for multiple files. Use only one of the PNG modes. Both accept closed, still PNG files under guest `/tmp`, and require a new host file outside bundles. Leave out `--mtk-frames` and `--stop-after-present` for these modes.
- `--export-data /tmp/scene.blend new-scene.blend` copies a nonempty guest file of up to 16 MiB after a successful exit. Choose a new file outside application bundles with the same extension (`.blend`, `.kld` or `.bin`). Open writers and frame or screenshot limits prevent export. The launcher records the byte count and SHA-256 in `exportedData`. It copies bytes without interpreting them. Treat the result as private, untrusted application data. Pass a trusted export back to another run with `--input new-scene.blend` and open `/Inputs/new-scene.blend` in the guest.
- `--capture-frames DIR --capture-last 4` keeps the final four completed BGRA8 drawables in memory, then writes them at exit or a presentation limit. This is useful when a game submits its own screenshot shortly before quitting and startup frame counts vary. Select 1 to 32 presentations within the 256 MiB raw pixel budget. Use this without `--capture-at` or `--swapchain`.
- `--capture-frames DIR --capture-at 2 --capture-at 5` writes selected BGRA8 drawables as PNGs under a new directory. Repeat the one-based index up to 32 times within a 256 MiB raw pixel budget. The report lists the dimensions, presentation numbers and SHA-256 values of the original BGRA bytes for completed captures. Each new capture includes `elapsedSeconds` on the host clock from process startup, sampled before PNG compression. Intervals may include work for earlier captures. Requested frames beyond exit produce no entry.
- `--godot-shader-cache DIR` saves the guest’s Godot Metal variants in a local container keyed by the executable, linked libraries, backend and profile. The cap is 128 MiB per identity with at most 4,096 entries. Only use a trusted directory outside the app. The checksum detects corruption but cannot authenticate a cache.
- `--timeout` sets a shared wall-time budget in seconds for initializers, main and children. The default is 900. Active compiler and driver calls can delay a stop. `--buffer-mib` defaults to 2048. Managed buffers can require an additional CPU-visible allocation. Allow space for the guest heap, memory maps, shader compilation and driver allocations.
- The `mmap` arena has a separate 3 GiB live budget. Ordinary mappings have a 512 MiB per-call limit. A read-only, non-fixed mapping of a mounted file can span up to 2 GiB, within the file and the same arena budget. The launcher copies the data in 1 MiB chunks and seals the snapshot before guest execution resumes. Partial unmaps preserve the write restriction on both remaining spans. The host file never receives changes.
- `--large-mib` sets a separate live allocation budget for guest malloc requests larger than 512 MiB. The default is 3072 MiB per guest process. Zero disables this pool. These requests get non-executable mappings rounded to 64 KiB and released on free. A rejected request returns a null pointer and Darwin `ENOMEM`. A failing throwing C++ allocation stops the guest because the bridge cannot unwind a C++ allocation exception. This budget does not reserve memory in advance.
- `--texture-handles` limits the number of live textures and views together. The default is 1,024. Renderers with many short-lived views can request up to 16,384. The maximum stays at 1,024 backing textures and 1 GiB of texture storage.
- `--guest-env NAME=VALUE` sets an explicit variable before guest initializers. Repeat up to 64 times. Host variables are never copied. HOME, TMPDIR and LANG are reserved. Do not put secrets on a command line. See [llama.cpp Metal](Llama-Metal.md) for a shared-buffer example.
- `--font FILE` makes an individually selected TTF, OTF or TTC file readable under `/System/Library/Fonts/Supplemental`. Repeat to add other faces. This supports engines that enumerate files and load their own glyphs. No host font directory is scanned and this does not populate the Core Text font database.
- `--input FILE` makes a single regular file readable as `/Inputs/<filename>`. Repeat the option for additional data with distinct filenames. Supply the guest path after `--`. The launcher does not scan sibling files or include data in executable and library discovery. Choose report and frame destinations separate from the inputs.
- `--progress 60` prints elapsed time and cumulative counters to stderr. `--quiet` suppresses guest text. Guest console text can contain sensitive information. `--report` writes a local JSON file without guest arguments, stdout, environment or host paths. `--checkpoints` adds counters and byte offsets for up to 1,024 stdout lines. `--frame` saves the last presented frame, if any. Choose output files outside app bundles. Existing regular output files are replaced.
- `--msl23` caps the selected source language version. `--retry-optimization` allows alternate compiler optimization levels after a failed pipeline. Both are opt-in. Neither is used by the Geekbench tests.
- `--digest-readbacks` adds a SHA-256 digest of synchronized managed buffers to the report. The test harness accepts the same option. At each command buffer completion, Congeal hashes the final CPU-visible bytes of each synchronized buffer in first-use order, with an eight-byte little-endian length before each value. It skips duplicate synchronizations of the same buffer in the same command buffer. This adds CPU time and can include application padding or uninitialized values. Compare digests only for deterministic inputs. Leave this off for timing runs.

For repeated runs, optional trusted local caches reduce compiler work. Keep them outside the app bundle and do not share them with untrusted processes.

```powershell
$env:RM_METALLIB_CACHE = Join-Path $PWD 'target/shader-cache'
$env:RM_PIPELINE_CACHE = Join-Path $PWD 'target/pipeline-cache'
```

For local diagnostics, `--digest-transfers` includes `--digest-readbacks` and adds a hash, size, offset and command counters for each of the first 16,384 managed transfers per process. Uploads reflect modified staging ranges at commit. Readbacks reflect final synchronized values at completion. A separate list records up to 16,384 compute submissions. The report marks each truncated list. These options add CPU work and can expose hashes of small inputs. Keep the detailed reports private.

Each compute submission records the full grid digest and separate hashes for the following inputs in dispatch order.

| Comparison | Digest input |
| --- | --- |
| `extents` | Metal dispatch type and grid dimensions in the original units. For GPU-selected grids the offset replaces the dimensions. |
| `groups` | Three dimensions of the requested threadgroup. |
| `threads` | Effective three-dimensional thread extent for every direct dispatch. A group-count request is multiplied by its group size on each axis. A submission with an indirect grid is marked unknown. |
| `bindings` | Compute encoder boundaries, barriers, buffer slots and offsets, inline slots and lengths, texture and sampler slots, dynamic threadgroup memory and dispatch positions. First-use numbers preserve repeated handle use within a submission without recording addresses. |
| `functions` | Runtime MSL source digest, selected version, fast-math and optimization settings, entry point and the digest of any macro definitions. |
| `constants` | Function constant names or indices, types and values supplied for specialization. |
| `limits` | Reported execution width and maximum total threads per group. |
| `inline` | Ordered inline byte bindings including their slot and length. |

The function, constant and limit digests are unavailable for submissions containing a dispatch without a tracked runtime MSL request. Unknowns never count as matches. Matching requests do not prove identical generated machine code. These comparisons exclude texture data, shared buffers and the contents of GPU-selected grids.

Use `--grid-runs` for per-dispatch geometry when a submission contains many kernels. This includes `--digest-transfers` and stores the dimensions and repeat count of each consecutive group of identical requests. For indirect work the report contains the byte offset and group shape. The process budget is 524,288 runs. Older reports without a `gridRunLimit` field use 65,536. A submission that would cross the cap and all subsequent submissions have no detailed geometry. The verifier reconstructs the digests and invocation counts. For aligned submissions with complete records it counts how many individual dispatches changed only their threadgroup dimensions, only their effective thread extent, both, or neither. It reports GPU-selected grids separately.

`--digest-records` includes the transfer log and adds a diagnostic for output records that may arrive in different orders. For each synchronized readback of at most 4 MiB it tries widths of 4, 8, 12, 16, 20, 24, 28, 32, 48 and 64 bytes. Only complete layouts with at least two records are eligible. It sorts raw records lexicographically and hashes the result including duplicates. Sorting can substantially increase CPU time. It runs on a copy after synchronization and leaves guest data untouched.

Use `--compare-readbacks` with two such reports to see which differing readbacks match after sorting. It compares only aligned submissions and sizes. A matching digest at one width is evidence for a permutation at that width. It does not identify the guest's record layout or show that reordering is correct. A byte mismatch still fails the strict comparison.

Use `--repeats` on a single verified benchmark with a complete `--digest-transfers` or `--digest-records` trace. The verifier groups intervals within each workload. Each interval starts after the preceding readback submission and ends at the next one. The key uses relative submission numbers, upload ranges and hashes, direct dispatch shapes, pipeline and binding hashes, inline data and the ordered readback sizes. The output lists counts and buffer positions. It omits the hashes and raw data. Indirect grids and unresolved functions are marked unavailable. Unrecorded texture contents, previous inputs and persistent GPU state can differ even when the recorded fields match.

In each of the two 6.7.1 cache runs, 631 out of 660 readbacks belonged to repeated intervals. The 3,457,440-byte Horizon Detection buffer varied across all 20 repetitions. Three Feature Matching buffers varied across 19 repetitions. Particle Physics was stable within each run despite differing across the two runs. In the three earlier traces with record sorting (runs 4, 5 and 7), the Horizon Detection buffer was stable **within each run** after sorting 12-byte chunks. This did not reconcile the differences **between runs**. The two 96,000-byte Feature Matching buffers were stable after sorting 24-byte chunks, while the 48,000-byte buffer still varied at every tested width. The strict comparison continues to fail.

A [controlled reduction test](../tests/guest_compute.m) uses the same 1,024 inputs, grid extent and compute pipeline with two threadgroup widths. It disables fast math and checks an integer result alongside a group sum. Pairing 2²⁴ with 1 before adding −2²⁴ loses the one in binary32. Cancelling the two large terms first preserves it. The [host reference](../tests/guest_bundle.py) rounds each addition to binary32 and checks the complete managed output. Only the group and full grid hashes change in the launch comparison. This illustrates a potential source of variation. It cannot attribute differences in a third-party workload.

### Private readback capture

Use `--capture-readbacks NEW_DIR --report run.json` for local debugging on trusted inputs. With the Geekbench harness use `--save` instead of `--report`. This also enables the transfer log. Each distinct synchronized managed buffer of up to 4 MiB is written under its SHA-256 plus `.readback` in a new local directory outside the application bundle. All guest processes share a 4,096-file, 128 MiB budget. The JSON `readbackCapture` field reports file and byte counts, duplicate buffers, oversized buffers and entries skipped for budget reasons. Only entries in the bounded transfer log are eligible. Check `transferDigestsTruncated` before using the capture. Uploads and textures are excluded.

**Keep the directory private.** Buffers can contain application data, images and padding. The directory includes its own Git ignore rule. The launcher never includes buffer contents or the folder name in the JSON report. Capture adds CPU and disk work. Use it for correctness investigations and keep it off for performance measurements.

### Replaying compute on identical inputs

Use `--replay-compute 3 --report target/check.json` to repeat the third submission of each guest process. To follow a workload when submission numbers move, run once with `--digest-transfers` and use an entire `functionSha256` from `dispatchDigests` in place of the number. The function sequence selects work independently of its output. It does not constrain specialization, group width or other input values. Use `--replay-matches N` to include the first N submissions of each selected sequence per process. The default is one. Up to 16 selectors, 20 matches per digest and 64 checks per process are accepted. Overlapping selections share one check.

Before the original submission, the [launcher](../pebble-lab/darwin/compute_replay.py) copies the complete backing allocations, verifies their logical bytes and keeps the copies alive until the original finishes. A second execution uses the same live pipelines, inline data, buffer offsets, threadgroup sizes, barriers and batch boundaries. All buffer references, including pending uploads and both sides of copies, point into a separate set of allocations. Multiple slots that refer to one buffer still share one allocation. The launcher checks every logical byte against the original on completion. A raw mismatch records the first and last changed offsets, both inclusive. It never replaces a guest result.

This check supports buffer-only compute and blit passes, including expanded CPU indirect commands and indirect grids in standalone buffers. It skips submissions with textures, samplers, heap allocations, fences, events, unsupported operations, no compute dispatch or no buffers. The default limit is 256 backing allocations totaling 512 MiB, plus up to 32 MiB for temporary readback. Use `--replay-mib N` to set a per-submission clone budget of 1 to 1,024 MiB. A submission over that budget is reported as skipped with reason `byte-limit`. The setting has no effect on guest allocations or capture limits. The diagnostic needs that extra memory in addition to the guest allocations. A failed snapshot or GPU operation stops the run. A mismatch, skipped submission or missing selector does not change the guest exit code. Inspect `computeReplays` in every process and use `--require-identical-replays` with [verify_geekbench.py](../tests/verify_geekbench.py) for a strict check.

Replay adds copies, comparisons and GPU submissions. Guest dispatch counts, command timestamps and GPU batch totals cover only the original work. The extra time is visible to wall clocks and can affect later tuning decisions. Do not use these runs for performance comparisons. The report includes replay batch counts, elapsed diagnostic time and hashes. The optional `--capture-replay NEW_DIR` writes differing repeated results, including intermediate buffers, under the same file and byte limits as readback capture with a separate private directory and budget. The [offline probe](../tests/geekbench_replay.py) verifies both sets of files and rejects ambiguous output associations. See [native controls](Differential.md#one-arm64-program-on-both-hosts) for the distinction between byte identity and an unordered result.

Add `--replay-records` to check for record permutations even on buffers too large for private capture. After comparing every byte, the launcher checks fixed record widths from 4 through 64 bytes that divide the buffer. It sorts only the complete records intersecting the changed interval. Equal surrounding bytes and duplicate records are accounted for. `permutationWidths` lists exact matches, an empty list means no tested width matched and `null` means a change extended past the first 256 KiB. This bounded test assumes a table starting at byte zero. It does not change the original mismatch, skip a byte comparison or establish a buffer layout. No raw records are added to the report.

For an offline inspection of intermediate buffers, `--capture-replay-prefixes NEW_DIR` also enables record comparison. It saves both the original and replay prefixes for each differing buffer whose last mismatch falls within the first 256 KiB. Each prefix ends at that mismatch plus up to 63 matching bytes to complete a record. A separate 128 MiB, 4,096-file budget applies across processes. Larger mismatch ranges produce no prefix. Both sides can contain sensitive application data. The files stay in a separate local directory with an ignore rule. Do not publish or upload them. The report contains counts and digests only. The [reader](../tools/readback_data.py) checks the files, difference bounds and record widths. A prefix cannot reconstruct the full buffer or establish the contents of the omitted tail.

### Same-input checks on Geekbench Metal

The first two [offline runs](Compute-Replay.json) used the same ARM64 engine, native imports and Vulkan backend on an RTX 4060 Laptop GPU. All eight workloads in 6.7.1 and eleven in 7.1.2 reached their results stage. The guest upload was denied and each program exited with 255 without a score. Version 7.1.2 needed one linear storage override. The clone limit was 1,024 MiB per submission. All 120 selected submissions ran. For the largest one, copying the backing buffers required 911,347,712 bytes.

The three match columns report **byte equality**. A submission only matches if all of its buffers match, including intermediate storage. The readback column covers only the synchronized outputs associated with these submissions. The last column counts differing buffers over 4 MiB, which were compared in full but have no saved copy. Neither run passed the strict replay test.

| Version | Workload | Replayed dispatches | Submissions | Buffers | Readbacks | Oversized differences |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| 6.7.1 | Horizon Detection | 200 | 0/20 | 240/260 | 20/40 | 0 |
| 6.7.1 | Feature Matching | 2,580 | 0/20 | 860/1,000 | 380/440 | 20 |
| 6.7.1 | Particle Physics | 4,000 | 20/20 | 80/80 | 20/20 | 0 |
| 7.1.2 | Horizon Detection | 200 | 0/20 | 240/260 | 20/40 | 0 |
| 7.1.2 | Feature Matching | 5,980 | 0/20 | 1,200/1,240 | 100/100 | 40 |
| 7.1.2 | Particle Physics | 20,000 | 20/20 | 80/80 | 20/20 | 0 |

- In Horizon Detection, all 40 counts matched. Every table differed in order. Splitting the active prefix into 12-byte records gave the same multiset including duplicates, and the tails were identical. The counts were 29 and 33 for the two versions. A later, separate submission writes a 94,080,000-byte image. These checks do not replay that submission.
- In 6.7.1 Feature Matching, resolving two indices into 24-byte records preserved the multiset of 637 pairs including their payloads in all 20 checks. In 7.1.2, all 100 synchronized buffers matched exactly. Two larger intermediate buffers per repetition still differed. The candidate layouts remain hypotheses. [Independent native controls](Differential.md#one-arm64-program-on-both-hosts) demonstrate order sensitivity on a separate program.
- Both Particle Physics runs used 64 threads per group. All 40 submissions matched at that width. A clone keeps the original geometry. This does not test other group widths or prove agreement with native Metal.

For a private reproduction, use the three function sequence hashes from a complete `--grid-runs` report. Select the 10-dispatch Horizon command, the 129- or 299-dispatch Feature command and the 200- or 1,000-dispatch Particle command. Add `--replay-compute` once per digest, `--replay-matches 20 --replay-mib 1024` and separate new directories for `--capture-readbacks` and `--capture-replay` to the offline benchmark. Run `python -I -B tests/geekbench_replay.py APP REPORT READBACKS REPLAYS --engine ENGINE_DLL --native-bridge BRIDGE_DLL --backend VULKAN_DLL` with the original inputs. Add `--check-published` to match one of the retained reports and all its counters. Use `python -I -B tests/replay_summary.py` for a consistency check of the aggregate data alone.

### Checking differences by record width

The next two [offline runs](Compute-Replay.json) added `--replay-records --high-qos` and repeated all 120 comparisons. They used the same CPU engine, Vulkan DLL and GPU as the first two. The 6.7.1 repeat used the newer native import bridge. Both runs selected HighQoS. All workloads reached results, with 34,550 and 347,263 guest dispatches respectively. Both guests exited with 255 after the network request was denied. Neither produced a score.

| Version | Workload | Replayed dispatches | Submissions | Buffers | Readbacks | Oversized differences |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| 6.7.1 | Horizon Detection | 200 | 0/20 | 240/260 | 20/40 | 0 |
| 6.7.1 | Feature Matching | 2,580 | 0/20 | 860/1,000 | 380/440 | 20 |
| 6.7.1 | Particle Physics | 4,000 | 20/20 | 80/80 | 20/20 | 0 |
| 7.1.2 | Horizon Detection | 200 | 0/20 | 240/260 | 20/40 | 0 |
| 7.1.2 | Feature Matching | 5,980 | 0/20 | 1,200/1,240 | 100/100 | 40 |
| 7.1.2 | Particle Physics | 20,000 | 20/20 | 80/80 | 20/20 | 0 |

The totals above count only byte-identical results as matches. The next table groups every differing buffer from these two repeats by size and the record widths that preserved all values and their multiplicities. Each test assumes an array starting at byte zero. Smaller divisors can match incidentally.

| Version | Workload | Buffer bytes | Differing buffers | Matching record widths in bytes |
| --- | --- | ---: | ---: | --- |
| 6.7.1 | Horizon Detection | 3,457,440 | 20 | 4, 12 |
| 6.7.1 | Feature Matching | 48,000 | 20 | none |
| 6.7.1 | Feature Matching | 96,000 | 20 | none |
| 6.7.1 | Feature Matching | 96,000 | 40 | 4, 8, 12, 24 |
| 6.7.1 | Feature Matching | 128,000 | 40 | 4, 8, 16, 32 |
| 6.7.1 | Feature Matching | 23,939,040 | 20 | none |
| 7.1.2 | Horizon Detection | 3,457,440 | 20 | 4, 12 |
| 7.1.2 | Feature Matching | 29,906,160 | 20 | none |
| 7.1.2 | Feature Matching | 47,810,328 | 20 | none |

- Horizon Detection returned 38 candidates per check on 6.7.1 and 59 on 7.1.2. Counts, active 12-byte records and unused tails matched across all 40 submissions. Record order differed in every case.
- On 6.7.1, four Feature Matching buffers per submission admitted permutations of 24- or 32-byte records. The three other buffers did not match any tested width. Resolving the candidate indices still yielded the same 637 pairs in each comparison.
- On 7.1.2, all 100 Feature Matching readbacks in this repeat matched, including 170 resolved pairs per check. The two larger intermediate allocations differed in every comparison. No tested zero-based record width explained either difference. For the larger and smaller buffers respectively, the last differing byte was at most 44,997 and 39,758 (zero-based).
- Particle Physics again matched all 40 submissions. Strict full-buffer equality failed in both launches. Matching synchronized readbacks alone cannot establish agreement with native Metal.

### Command queues and resource lifetime

An explicit `enqueue` reserves the command's place in the queue. If a later command is committed first, its status stays committed until the earlier reservation is submitted. The launcher submits the contiguous ready commands in reservation order and delivers their scheduled and completion blocks with the original command objects. Waiting for a still-uncommitted predecessor across guest threads is unsupported.

Each Objective-C queue lazily creates one backend queue and reuses it for subsequent submissions. The launcher defaults to 64 unfinished command buffers per queue. [Selecting a smaller or larger limit](https://developer.apple.com/documentation/metal/mtldevice/makecommandqueue%28maxcommandbuffercount%3A%29) affects guest recording as well as the backend. When full, the queue suspends the requesting guest thread until another command completes or an unsubmitted buffer is destroyed. Waiters receive slots in request order. GPU submission still runs synchronously on the host.

By default a [command buffer](https://developer.apple.com/documentation/metal/mtlcommandqueue/makecommandbuffer%28%29) holds its resources through GPU completion. Use `commandBufferWithUnretainedReferences` or disable [retainedReferences](https://developer.apple.com/documentation/metal/mtlcommandbufferdescriptor/retainedreferences) on an `MTLCommandBufferDescriptor` to manage those lifetimes in the app. The launcher checks resource identity before submitting an unretained buffer. A missing or replaced resource stops the run. Only the default zero error options are supported.

The `TNarrow` ARM64 test requests a one-buffer queue, verifies blocking and wakeup on both discard and completion, and submits two GPU passes through one native queue. The report counts guest and backend queues, waits, unretained buffers and remaining live queues.

### Binding multiple resources

The Objective-C bridge accepts [buffer arrays](https://developer.apple.com/documentation/metal/mtlcomputecommandencoder/setbuffers%28_%3Aoffsets%3Arange%3A%29), texture arrays and sampler arrays in compute, vertex and [fragment](https://developer.apple.com/documentation/metal/mtlrendercommandencoder/setfragmentbuffers%28_%3Aoffsets%3Arange%3A%29) stages. Each range uses the same recording path as individual bindings. A nil element clears its slot. The bridge reads the array when the guest encodes the command and applies the command buffer's resource retention policy. The compute encoder also accepts `useResources:count:usage:` for buffers and textures.

### Reusing compute pipelines

Pass `--compute-cache-size 128` to the launcher or the Geekbench harness to keep up to 128 idle native compute pipelines per guest process. The default is zero. The limit is 256. A live pipeline is never shared with another guest object. The key includes the device, the SHA-256 digest of the actual library bytes, the function name, typed specialization inputs, group constraints and indirect command support. A new guest pipeline always gets its own label and lifetime.

The cache skips functions without a known binary, stage input descriptors and fallback compiler retries. Idle states are evicted on capacity pressure and released at process teardown. A failed build with idle entries first drops them and retries once. The report includes `computeCacheSize`, `computeCacheHits`, `computeCacheEvictions` and `idleComputePipelines`. `computePipelines` counts successful guest requests, including hits. This in-memory cache is independent of the compiler and Vulkan disk caches.

The [ARM64 test](../tests/guest_compute.m) varies a function constant through 17, 91, 17, 6 and 91. At capacity two, five requests produce one hit and two evictions. The test releases the function and changes the constants table before dispatch, then checks all 320 GPU results against a CPU calculation with the cache both enabled and disabled.

## Guest dynamic libraries

The launcher resolves up to 16 ARM64 libraries before entering the application. It expands `@executable_path` relative to the main binary and `@loader_path` relative to the importing image. `@rpath` searches that image's run paths followed by inherited run paths. Each directory is interpreted inside the indexed guest bundle. No guest install name is used as a host file path. Explicit external libraries can depend on other explicitly supplied libraries.

Bindings use the library ordinal in each importing image. An install name must match its provider. The loader rejects conflicting providers and cycles. Constructors run once per image, dependencies first. `dlopen` and `dlsym` can refer to loaded images. They do not scan the host for additional code. Discovery reports `linkedLibraries`, `transitiveLibraries`, `libraryInitializers` and Metal imports across the loaded images. Execution reports include full-file SHA-256 digests in discovery order.

## Guest environment and files

Guest version queries default to macOS 13.0. Use `run --guest-macos 14.0` to exercise code guarded by a macOS 14 availability test. The launcher records `guestMacOS` and uses the selection for child processes, `NSProcessInfo`, `kern.osproductversion` and [Clang's Darwin availability checks](https://github.com/llvm/llvm-project/blob/main/compiler-rt/lib/builtins/os_version_check.c). These checks compare the first macOS requirement in a platform table. A query with no macOS requirement succeeds. This option changes the reported guest version only. Use selector and feature checks to determine whether a particular API is implemented.

The Darwin bridge also accepts `rewind` on guest streams and a bounded integer subset of `sscanf` with literal delimiters, whitespace, `%%`, `%d`, `%u`, `%x` and `%X`. Unsupported formats fail before any assignment. A guest assertion stops the run without disclosing the guest's source path or assertion text.

Guest read-only streams support `fopen$DARWIN_EXTSN`, `fileno`, `fdopen`, shared offsets and the descriptor flags needed by the [Darwin file API](https://github.com/apple-oss-distributions/xnu/blob/main/bsd/sys/fcntl.h). Guest task VM allocation uses private, non-executable pages. A borrowed Metal buffer can occupy a page-aligned subrange of one mapping. The retained address, original guest permissions and bytes outside the requested length survive migration. Live overlaps and unmaps of borrowed pages are rejected.

The guest environment returned by `NSProcessInfo` uses the same virtual values as `getenv`. Swift can bridge string dictionaries with normalized key hashing and linear probing. Foundation directory creation, file copies and listings use the in-memory filesystem shared by the guest parent and child. Copying an indexed app resource into guest storage leaves the original file unchanged. The bridge supports single files, a subset of directory options and the guest's existing in-memory database adapter. These changes do not persist when the launcher exits.

### Swift value layouts

The [fixed-layout tuple decoder](../pebble-lab/darwin/swift_tuple.py) accepts two to sixteen known fields with optional plain ASCII labels. It reads local struct layouts from the guest's value witnesses, uses natural field alignment and writes [Swift tuple metadata](https://github.com/swiftlang/swift/blob/main/docs/ABI/TypeMetadata.rst#tuple-metadata) with element offsets and type references. Array copies and destruction visit the active reference fields. Labels use a length followed by identifier bytes in the [Swift mangling](https://github.com/swiftlang/swift/blob/main/docs/ABI/Mangling.rst).

Unknown or ambiguous fields, unsupported ownership conventions and incomplete layouts stop synthesis. Earlier, explicitly defined layouts still have separate handling. This covers only a subset of Swift metadata and value witnesses. Run `python -B tests/swift_tuples.py` to check the synthesized records, array strides, copy and destruction using a synthetic guest.

## Runtime MSL options

The Windows compiler path accepts [preprocessorMacros](https://developer.apple.com/documentation/metal/mtlcompileoptions/preprocessormacros) with identifier keys and string or finite number values. A request can include up to 128 definitions, 8,192 argument characters in total and 512 printable ASCII characters per replacement. A trailing backslash is unsupported. The bridge copies the dictionary when assigned, supplies each definition as one compiler argument and keeps the original source bytes. Definitions are sorted for reproducible memory and disk cache keys. The report counts requests with definitions in `macroRequests`. The application test changes a numeric macro, restores it, and checks both the GPU output and the request hashes.

## Xcode libraries for runtime MSL requests

For trusted programs whose MSL sources are known at build time, use the [macOS builder](../tools/build_metal.py) or its [Actions workflow](../.github/workflows/metal.yml). It builds the MetalGuest executable and twelve shader variants with a manifest. Copy the output directory to the Windows machine and provide the manifest SHA-256 from the trusted build record. The libraries and guest executable are separate local inputs.

```powershell
$set = 'target/macos-metal/reference'
.\congeal.cmd run --gpu 4060 --metal-manifest "$set/manifest.json" --manifest-sha256 $env:TRUSTED_MANIFEST_SHA256 --report target/guest-msl3.json --frame target/guest-msl3.png "$set/MetalGuest" -- 3.0
```

The launcher verifies the manifest, each library digest, MSL version and AIR target before starting the guest. It selects a library using the SHA-256 of the requested source, exact language version and fast-math flag. Schemas 2 and 3 also support `macroSha256`, the SHA-256 of the sorted UTF-8 definition arguments joined by one NUL byte. Schema 1 and entries without that field match only requests with no macros. Reports count `manifestHits` and `manifestMisses`. A miss stops execution without consulting the Windows compiler or disk cache. The launcher rejects `--msl23` and `--retry-optimization` in this mode. These checks rely on a trusted build to associate each source with the right binary.

The tested Xcode 16.4 set produced the same 1920 × 1080 image with MSL 2.3 and 3.0 through this CLI. The [independent guest test](../tests/xcode_guest.py) checks the GPU version word and all pixels. The local Windows 1.2 tools could compile the 2.3 variant from source. This setup provides no general MSL 3.0 source compiler on Windows.

### Capturing and compiling runtime requests

Enable `--capture-msl NEW_DIR` only for trusted code that you have permission to save and compile. **The capture directory contains the exact guest shader sources and macro values. Keep it private.** Capture is off by default. Use new local directories outside app bundles and keep reports and frames outside the capture. The launcher adds ignore rules. It never sends the capture to another machine. The ordinary report contains only counts, byte size and the SHA-256 of `requests.json` in `metalCapture`.

Build the [demo bundle](#independent-smoke-test) and run the following on Windows. This example captures three requests in the CLI child, compiles the two distinct variants, and launches the same worker directly with the resulting manifest.

```powershell
$app = 'target/guest-compute/Compute Demo.app'
.\congeal.cmd run --gpu 4060 --cli --capture-msl target/requests --report target/requests-run.json $app -- TMacro
$capture = (Get-Content -Raw target/requests-run.json | ConvertFrom-Json).metalCapture
$build = python -I -B tools/compile_requests.py target/requests/requests.json --sha256 $capture.sha256 --out target/compiled
if ($LASTEXITCODE) { throw 'Offline compilation failed' }
$digest = ($build | ConvertFrom-Json).sha256
.\congeal.cmd run --gpu 4060 --metal-manifest target/compiled/manifest.json --manifest-sha256 $digest --report target/replay.json $app -- TMacro
```

Capture records the original language request before compilation, even on a frontend error or with the optional 2.3 ceiling. Only requests reached by the process tree are available. A request set must contain 1–512 variants. The limits are 4 MiB per source and 128 MiB of unique source data. The [offline builder](../tools/compile_requests.py) verifies the index and all sources before running a compiler. It shares the launcher's target, language, fast-math, preprocessor and implicit standard library settings. Failed compilation leaves no manifest.

For an unavailable language version, the same script can run in a trusted checkout with Xcode and Python 3 on macOS. Transfer the private directory separately, supply the index digest from the original run and bring the compiled directory back with a trusted copy of the printed manifest digest. To reuse previously verified binaries, add `--reuse PATH/manifest.json --reuse-sha256 DIGEST`. Only exact variants are reused. No guest executable rebuild is required.

```sh
python3 -I -B tools/compile_requests.py private/requests.json --sha256 "$CAPTURE_SHA256" --out compiled
```

The [integration test](../tests/guest_requests.py) uses the Xcode set above and the demo bundle. It checks five GPU buffer readbacks, including implicit standard library declarations. With Windows tools 1.2, MetalGuest exited 11 when compiling MSL 3.0. Reusing the matching Xcode library and disabling the local compiler reproduced the full reference frame. A 2.3 request against that 3.0-only set failed before dispatch.

```powershell
python -I -B tests/guest_requests.py --manifest "$set/manifest.json" --manifest-sha256 $env:TRUSTED_MANIFEST_SHA256 --gpu 4060
```

### Building with the system Metal compiler

For supported shaders, [compile_archive.py](../tools/compile_archive.py) uses [Metal binary archives](https://developer.apple.com/documentation/metal/metal-binary-archives) on an Apple Silicon Mac with Command Line Tools. It requires a working Metal device and `xcrun clang`. The tested Mac had system Python 3.9.6 and no offline `metal` compiler. Windows can subsequently run the ARM64 executable with the resulting libraries while disconnected from the Mac.

Start with the private capture above. Review the requests before using a remote host. **`--host` sends the validated shader text and macro values to that Mac**, together with the [compiler helper](../tools/archive_metal.m). Only use a trusted SSH alias with a verified host key, noninteractive sign-in and sources you can share. No guest executable, Windows path, readback or login secret is part of the compiler request. The helper builds in a private temporary directory. The tool never runs automatically.

```powershell
$built = python -I -B tools/compile_archive.py target/requests/requests.json --sha256 $capture.sha256 --host metal-reference --out target/archived
if ($LASTEXITCODE) { throw 'Metal archive build failed' }
$archive = $built | ConvertFrom-Json
.\congeal.cmd run --gpu 4060 --metal-manifest target/archived/manifest.json --manifest-sha256 $archive.sha256 --report target/archive-run.json $app -- TMacro
```

To check a later run against an earlier private capture, compare both indexes locally with their independently recorded digests. The optional manifest check opens and verifies every library and counts exact variants available for the new requests. No compiler, GPU or network connection is involved.

```powershell
$previous = (Get-Content -Raw target/first-run.json | ConvertFrom-Json).metalCapture
$current = (Get-Content -Raw target/next-run.json | ConvertFrom-Json).metalCapture
python -I -B tools/compare_requests.py target/first/requests.json target/next/requests.json `
    --reference-sha256 $previous.sha256 --sha256 $current.sha256 `
    --manifest target/archived/manifest.json --manifest-sha256 $archive.sha256
```

[The comparison](../tools/compare_requests.py) verifies each source against its digest, resolves render-pair indices to source and compiler options, and compares unordered collections with multiplicities. Function identities, vertex and fragment roles, color attachment order, depth, stencil and sample counts must match. Exit 0 means the requests and recorded pairs match and any supplied manifest covers every current request. Exit 1 means a difference or missing coverage. Exit 2 means validation failed. The report contains only counts and a match flag. Coverage applies only to the observed requests. It does not establish pipeline creation or rendering correctness. Two independent GravityMark captures had different raw index digests but matched on all 244 variants and 44 render pairs, with all 244 libraries verified locally.

To compile the full set locally on the Mac, run this in a trusted checkout with the capture already present. Return the resulting directory and a trusted copy of the printed digest to Windows.

```sh
python3 -I -B tools/compile_archive.py private/requests.json --sha256 "$CAPTURE_SHA256" --local --out archived
```

The helper compiles the requested dialect, macros and math mode, and populates pipeline descriptors to obtain an archive. The [reader](../pebble-lab/darwin/metal_archive.py) selects the portable AIR slice, checks its function names and stages against Metal, verifies every module digest and records the observed target in a schema 3 manifest. The native Apple GPU image is discarded. The tested archive contained `air64_v28-apple-macosx26.5.0`. The offline builder targets macOS 13 and refuses to relabel these libraries via `--reuse`.

This is experimental. A system update may change the archive layout. The reader rejects unknown formats, incomplete function sets, specialized constants and mismatched options. The compiler accepts compute, standalone vertex functions, common vertex attributes, and multiple functions in one render library. For a fragment compiled separately, it needs a captured vertex partner. Keep the normal offline compiler for other sources. A manifest miss remains fatal. A shader dialect alone does not specify which API features an application needs.

For a successful render pipeline with stages from separate runtime sources, the private capture also records the request indices, SHA-256 of each entry name, sample count and attachment formats. These pairs are included in the index digest (request schema 2). A pair uses the source and options recorded before an optional language ceiling. The builder compiles vertices first and uses a previously observed descriptor to archive a separate fragment. The temporary vertex layout is only for compilation. The application supplies the layout used for drawing. Windows keeps the fragment's original AIR and metadata, checking the removed vertex module against the standalone library by name and module digest. The compiler rejects mismatched dialects or math modes, unknown partners and incomplete entry sets. The output manifest retains the original request order.

Add `--archive-host metal-reference` to the integration test to compile only the pinned in-tree fixtures. With local compilation disabled for replay, the RTX 4060 Laptop GPU and Intel integrated graphics matched seven buffer readbacks for macro variants, a reduction, a partial threadgroup and concurrent dispatches. The unchanged MetalGuest requested MSL 3.0 and drew one million instances in two draws. Both devices reproduced the Xcode frame and rejected a 2.3 request against the 3.0 manifest. The function constant test failed before publishing a library as expected. The integration test also verifies multisampling, raster state and a four-function reflection fixture that binds vertex attribute 2 to buffer 1 for drawing. The reflected draw produced 128 identical pixels across compilers on each GPU. Half intensity rounded to green code 127 on NVIDIA and 128 on Intel.

### Updating a system archive

Use the new capture's own digest and the trusted digest of the previous **system archive**. A preview validates the source files, settings and cached libraries locally. It reports exact matches, compilation requests, cached vertex dependencies and source bytes. The byte count excludes compiler settings, the helper and transport overhead.

```powershell
$update = @('target/next/requests.json', '--sha256', $current.sha256,
            '--reuse', 'target/archived/manifest.json', '--reuse-sha256', $archive.sha256)
python -I -B tools/compile_archive.py @update --plan-only
```

When `compileRequests` is zero, the existing manifest can serve the same requests directly. To write a fresh manifest in capture order, use `--offline --out target/reordered`. Offline mode fails before creating the directory if any library is missing. Even with `--host`, a complete cache skips the SSH process.

For an incomplete cache, review the missing sources and their dependencies before explicitly selecting a compiler.

```powershell
python -I -B tools/compile_archive.py @update --host metal-reference --out target/updated
```

The helper receives missing variants and the vertex partners required for missing fragment functions. A cached vertex may have to be compiled again for pairing. Its AIR module digests must match the original before the original library can be reused. All reused and newly produced libraries must share the same AIR target. The tool creates a new directory and keeps the old one intact. Never mix offline compiler libraries with a system archive.

Both GravityMark captures used the same 244 requests. Repacking the second capture needed no connection. In a separate test with two libraries omitted, the tool reused 242, sent three requests including one cached vertex partner (1,331 source bytes), and recovered all 244 libraries byte for byte. The new manifest digest matched the offline repack of the same capture.

### Libraries shipped with an application

The ARM64 launcher can open precompiled [Metal libraries](https://developer.apple.com/documentation/metal/metal-libraries) without invoking a source compiler. The default search location is `Contents/Resources/default.metallib` in the main app. For [an explicit bundle](https://developer.apple.com/documentation/metal/mtldevice/makedefaultlibrary%28bundle%3A%29), the bridge also understands indexed `.bundle` directories under the app's `Contents` tree, with resources in `Contents/Resources` or at the bundle root. These are resource lookups only. They do not load nested executable code.

File and file-URL requests must resolve to a file in the read-only guest index. The loader caps each library at 32 MiB and reports missing and malformed files to the guest. A missing nested library cannot fall back to the main one. Programs can enumerate [function names](https://developer.apple.com/documentation/metal/mtllibrary/functionnames) and receive a nil function for an unknown name. Rebuild the backend DLL to use enumeration. With launch tracing enabled, the function digest distinguishes libraries by binary content, even if two kernels have the same name.

The following regression uses the trusted Xcode fixture set above to populate a temporary app. The test harness needs the manifest to verify its inputs. The guest itself opens the files directly with the source compiler unavailable. Build the Objective-C worker as described in [Independent smoke test](#independent-smoke-test) first.

```powershell
python -I -B tests/guest_metallib.py --manifest "$set/manifest.json" --manifest-sha256 $env:TRUSTED_MANIFEST_SHA256 --gpu 4060
```

Both direct and child launches check the 2.3 and 3.0 version words, indirect command arguments and untouched padding. Each launch must read back exactly 448 expected bytes across five file opens and two in-memory loads with zero MSL requests. The report separates `fileLibraries` and `dataLibraries`.

For [in-memory libraries](https://developer.apple.com/documentation/metal/mtldevice/makelibrary%28data%3A%29), the bridge implements [Dispatch data creation](https://developer.apple.com/documentation/dispatch/dispatch_data_create), mapping, size, subranges, concatenation and reference counting. The default destructor copies the bytes. The free destructor transfers ownership of a live guest malloc allocation. A mapped view or subrange keeps the original storage alive, and concatenation of two nonempty regions makes a new contiguous copy. Mapped bytes are read-only by contract. The bridge rejects a custom block destructor or unmap destructor. The current limits are 32 MiB per region and 128 MiB of live backing data per process. `dispatchDataBytes` and `peakDispatchDataBytes` track this storage independently of Metal buffers.

### Function descriptors and reflection

The bridge accepts [MTLFunctionDescriptor](https://developer.apple.com/documentation/metal/mtlfunctiondescriptor) for synchronous library lookup. It supports a name, an optional specialized name and function constant values. A specialized name changes the guest-visible name while the original symbol still identifies the AIR entry point. A missing function or nonzero function options return nil with an error when requested. Binary archives and linked functions are unsupported.

The [range setter](https://developer.apple.com/documentation/metal/mtlfunctionconstantvalues/setconstantvalues%3Atype%3Awithrange%3A) accepts scalar constants, up to 1,024 entries and indices below 65,536. The synchronous [compute pipeline and reflection](https://developer.apple.com/documentation/metal/mtldevice/makecomputepipelinestate%28function%3Aoptions%3Areflection%3A%29) overload also accepts a function directly. The test specializes two constants, releases the descriptor inputs and checks one reflected binding plus 128 GPU values.

The [render reflection](https://developer.apple.com/documentation/metal/mtlrenderpipelinereflection) overloads accept binding info and buffer type info. The launcher reads the specialized AIR functions and the pipeline's vertex layout. Vertex and fragment bindings have separate arrays. A stage input supplied by the vertex descriptor appears in the bindings array. The legacy arguments array selects declared parameters. A vertex-only pipeline returns empty fragment arrays. The supported properties cover names, indices, types, access, use, buffer and threadgroup sizes and alignments, texture shape, component type, array length and depth. Nested struct and pointer reflection is unavailable. A stage is limited to 1,024 bindings.

The ARM64 `TJReflection` fixture requests synchronous and asynchronous reflection. It releases the original descriptor while the callback is pending and retains the reflection beyond the callback. It uses reflected slots to supply vertex coordinates, a translation and a fragment color, draws a triangle and checks all 128 BGRA8 pixels against a CPU reference. It also tests a depth-only pipeline, disabled reflection and an unsupported option.

### Metal compilation callbacks

The general launcher accepts completion handlers for source libraries, functions with constants or descriptors, compute pipelines and render pipelines, including both reflection variants. See Apple's [compute completion signatures](https://developer.apple.com/documentation/metal/mtldevice/makecomputepipelinestate%28function%3Acompletionhandler%3A%29) and the [Clang Blocks ABI](https://clang.llvm.org/docs/Block-ABI-Apple.html).

The Windows compiler and Vulkan pipeline creation still run synchronously. The launcher copies the guest block, waits for its ARM64 copy helper and delivers the result, reflection or error on a separate guest stack. This lets a caller hold a semaphore until the handler is ready. A guest that keeps a result beyond the call must retain it. The worker drains an autorelease pool and releases the block after each invocation.

The scheduler runs one guest context at a time. It reuses up to four completion workers and accepts at most 256 outstanding callbacks. Each process has 128 lifetime thread slots including the main thread. Worker stacks are limited to 8 MiB each, with a 512 MiB total stack budget including the main thread. Retired workers retain their slots so their identities cannot alias new workers. A wait cycle that blocks all workers can still stall execution. No worker invokes guest code directly on a Windows driver thread. The process report counts delivered and pending callbacks, live block copies and live by-reference captures.

The launcher implements [Dispatch deadlines](https://github.com/swiftlang/swift-corelibs-libdispatch/blob/main/dispatch/time.h) for semaphore waits. Use `dispatch_time` for relative deadlines and `dispatch_walltime` for UTC. A zero timeout polls, and `DISPATCH_TIME_FOREVER` has no semaphore deadline. The launcher's overall timeout still applies. A timed-out wait returns Darwin status 49. An arriving signal wakes the first unexpired waiter or leaves a permit for the next consumer. Wall deadlines are converted to a relative interval when the wait begins. Uptime and continuous time both use the host performance counter.

The [ARM64 test](../tests/guest_compute.m) executes 55 callbacks. It blocks four workers, queues eight additional requests, checks missing-function errors, submits a nested compute pipeline, creates a render pipeline and verifies all 128 compute results. The [bundle harness](../tests/guest_bundle.py) checks the independent digest and requires no pending callbacks or captured block references at exit.

### Dispatch queues and groups

The general launcher supports C [Dispatch queues](https://github.com/swiftlang/swift-corelibs-libdispatch/blob/main/dispatch/queue.h) and [groups](https://github.com/swiftlang/swift-corelibs-libdispatch/blob/main/dispatch/group.h). Use a serial queue, a queue created with the standard concurrent attribute, or a global queue. Async, sync, group async and group notify accept guest blocks or the corresponding `_f` entry points with a guest function and context. The caller owns a synchronous block until the call returns. Asynchronous submissions copy their blocks and retain their queues.

Serial queues preserve FIFO order across waits. A group can be entered manually or by a submitted job. Its last leave wakes all unexpired waiters and enqueues notifications once, even if another thread immediately reuses the group. An empty group accepts a notification immediately. Group waits use the same deadlines as semaphore waits.

On private concurrent queues, `dispatch_barrier_async` and `dispatch_barrier_sync` (including their function variants) wait for earlier work to finish and exclude later jobs until the barrier returns. Jobs waiting for a free stack count as earlier work. On global queues a barrier behaves like a regular submission. Serial queues retain FIFO ordering.

The general launcher shares the initialization state of [Dispatch once](https://github.com/swiftlang/swift-corelibs-libdispatch/blob/main/dispatch/once.h) and the [Darwin Swift once ABI](https://github.com/swiftlang/swift/blob/main/stdlib/public/runtime/Once.cpp). The initializer runs on the caller's stack. Other guest threads wait until it returns and the launcher writes the completed predicate. The ARM64 test blocks a Metal initializer, waits from a second thread through the Swift entry point and checks the result behind a barrier.

Dispatch jobs share one guest CPU with other work. Up to four reusable guest stacks are available for Dispatch, separately from the Metal completion workers. Synchronous submissions also use a worker stack. The pool accepts 256 outstanding jobs including pending notifications. Code that blocks the entire pool waiting for another job can stall. The C interface does not implement main-queue servicing, custom queue attributes, priorities or targets.

`dispatch_apply` and `dispatch_apply_f` synchronously invoke the guest block or function for each index. On serial queues one worker processes all indices in order. On concurrent queues up to four workers draw from a shared counter. This keeps the number of jobs independent of the iteration count. Automatic selection uses the default global queue. Nested global applies run on the calling worker so the outer apply cannot exhaust all available stacks. The ARM64 integration test performs 644 iterations across serial, concurrent and nested automatic calls, then uploads the prepared buffer and verifies all 128 GPU results.

The process report records `dispatchQueueJobs`, `pendingDispatchJobs` and `dispatchApplyIterations` without queue labels. The ARM64 queue test submits 15 jobs, exercises four blocked workers, releases queues with work outstanding and verifies a compute readback from a serial job. Both direct and forked launches run this test.

### Feature discovery

The launcher handles [Objective-C selector queries](https://developer.apple.com/documentation/objectivec/nsobjectprotocol/responds%28to%3A%29) through both message sends and the optimized runtime import. Guest methods take precedence. For bridged Metal receivers it checks a [conservative set of selectors](../pebble-lab/darwin/metal_selectors.py) without encoding a command or compiling a shader. For example, the library enumeration probe checks the loaded backend for the matching export. The runtime source compiler probe checks the launch option.

A positive result means the bridge implements the method for some inputs. Applications must still check the result of the call. In particular, a device can answer a ray tracing query while returning false. Unsupported argument combinations and incomplete framework coverage remain possible.

## Geekbench Metal

[Per-workload measurements for 7.1.2 and 6.7.1](Metal-Workloads.md) include dispatch counts, direct invocations, elapsed intervals, Vulkan timestamps and reproduction commands.

The [local validation summary](Geekbench-Metal.json) includes SHA-256 digests of the macOS archives, ARM64 executables, workload files and runtime components. All three tested versions listed the selected RTX 4060 Laptop GPU and exited with code 0 in device enumeration mode.

**7.1.2 completed all eleven [GPU workloads](https://www.geekbench.com/blog/2026/07/geekbench-7/)** in a local offline run. The original macOS CLI launched its bundled ARM64 worker. The worker completed 14,249 Metal command buffers and 347,183 dispatches, with 6,821 compute pipelines and 1,370 accepted MSL 2.3 library requests across 15 distinct sources. The run recorded 1,640 synchronized readbacks with no pipeline failures or MSL version fallback. The guest reached result handling, attempted a network request and exited with code 255. No score was obtained or submitted.

The first attempt stopped at the start of Path Tracer. A shared texture request used a managed buffer. The completed run enabled [storage inheritance](#linear-texture-storage-and-events) and recorded one adjustment for one buffer-backed texture. The guest wrote 44,040,192 bytes through linear texture region updates. A [separate synthetic test](#independent-smoke-test) verifies the storage and pixel layout against a CPU calculation. Coverage of the commercial workload cannot establish native numerical parity.

| 7.1.2 workload | Dispatches | Hashed buffers | Elapsed seconds | Backend seconds |
| --- | ---: | ---: | ---: | ---: |
| Background Blur | 39,020 | 200 | 309.860 | 11.313 |
| Face Tracking | 54,370 | 220 | 365.328 | 15.556 |
| Super Resolution | 151,866 | 20 | 818.062 | 47.122 |
| Horizon Detection | 3,043 | 60 | 73.266 | 4.154 |
| Photo Filter | 3,441 | 160 | 233.234 | 4.752 |
| Video Filter | 2,321 | 800 | 229.438 | 2.650 |
| RAW | 3,586 | 20 | 64.234 | 4.070 |
| Feature Matching | 11,347 | 100 | 371.766 | 6.081 |
| Path Tracer | 1,876 | 20 | 173.531 | 2.102 |
| Particle Physics | 21,444 | 20 | 976.000 | 4.634 |
| Fluid Simulation | 54,869 | 20 | 1,019.594 | 8.464 |

The full launcher run took 4,648.797 seconds including startup and shutdown. The 110.898 backend seconds cover synchronous record, commit and wait calls. The rest includes guest CPU execution, bridge work, shader preparation, transfers, hashing and 60 seconds of guest sleep. Rows span consecutive workload announcements through the result announcement. These timings include a partially warm cache and concurrent host activity. They are unsuitable for ranking GPUs.

**7.1.0 completed all eleven workloads** in 4,091.657 seconds. The worker submitted 14,289 Metal command buffers containing 347,223 dispatches. All 1,370 MSL 2.3 library requests succeeded. The run created 6,841 compute pipelines, recorded 1,640 synchronized readbacks and used the same single texture storage adjustment during Path Tracer. The worker and parent returned 255 after a blocked network request at result handling. No score was obtained or submitted.

The 7.1.0 run spent 102.465 seconds in the synchronous backend calls. Particle Physics and Fluid Simulation together took 1,645.406 seconds and accounted for over 66 billion ARM64 block visits. These first two 7.x runs predate the inline countdown and GPU timestamp measurements. They used different guest engine builds, and RAW issued 40 additional dispatches on 7.1.0. Their elapsed times cannot isolate the effect of an engine change.

### Timed 7.1.2 run

The second 7.1.2 run took **3,670.671 seconds**. The original CLI and worker reached the offline result step after 14,289 command buffers, 347,223 dispatches and 1,640 synchronized readbacks. All 6,841 compute pipeline requests succeeded. The synchronous backend calls took 109.681 seconds, including GPU waits. All 23,357 Vulkan batches reported timestamps totaling **82.485 seconds**. The application attempted one blocked network operation and returned 255. There is no official score.

| Workload | Wall time (s) | Vulkan time (s) | Timed batches | Guest samples |
| --- | ---: | ---: | ---: | ---: |
| Background Blur | 303.813 | 8.803 | 1,912 | 21,549 |
| Face Tracking | 274.187 | 12.099 | 3,410 | 21,437 |
| Super Resolution | 737.516 | 35.236 | 4,932 | 52,663 |
| Horizon Detection | 78.437 | 3.022 | 2,801 | 5,475 |
| Photo Filter | 200.438 | 4.146 | 1,588 | 13,519 |
| Video Filter | 172.328 | 2.506 | 260 | 13,192 |
| RAW | 47.187 | 3.226 | 2,021 | 3,051 |
| Feature Matching | 329.407 | 3.379 | 3,177 | 24,357 |
| Path Tracer | 128.437 | 1.801 | 343 | 10,897 |
| Particle Physics | 764.516 | 2.547 | 267 | 74,478 |
| Fluid Simulation | 620.484 | 5.721 | 2,646 | 57,389 |

Particle Physics and Fluid Simulation took 1,385 seconds combined. They account for 88.3% of the worker's 75.52 billion ARM64 block visits and 8.268 seconds of measured Vulkan execution. Three blocks accounted for at least 96.2% of Particle Physics samples. Sampling occurs at guest timer checks and excludes time spent inside long host calls. Super Resolution alone accounted for 35.236 seconds of Vulkan time.

This run used the optional inline clock, native imports, storage inheritance, transfer hashes, grid tracing and guest profiling at revision `a788539`. It predates the new Objective-C fast path, vector comparisons and idle compute cache. The first 7.1.2 run took 4,648.797 seconds. RAW issued 3,626 dispatches here versus 3,586 previously. The aggregate readback digests differ. Engine changes, launch choices and concurrent host activity prevent a controlled speedup or numerical equivalence claim.

### Pipeline reuse on 7.1.2

Revision `dc20bcb` completed all eleven workloads with the optional 128-entry compute cache and a newer CPU engine. Of 6,841 pipeline requests, 3,258 reused idle pipelines. The cache evicted 3,485 and retained 98 at exit. The worker made 9,058,462 native Objective-C calls and used the linear storage override once. All 23,717 batches had valid GPU timestamps. The GPU total fell to **62.875 seconds** and inclusive backend time to 83.651 seconds. Total elapsed time rose to **4,714.312 seconds**. This comparison spans different runtime revisions, launch choices and host activity. It cannot isolate the effect of caching.

| Workload | Earlier wall s | Later wall s | Later GPU s | Matching readbacks | Matching grid sequences |
| --- | ---: | ---: | ---: | ---: | ---: |
| Background Blur | 303.813 | 250.234 | 6.425 | 200/200 | 1,168/1,892 |
| Face Tracking | 274.187 | 350.219 | 7.244 | 220/220 | 1,646/2,438 |
| Super Resolution | 737.516 | 635.641 | 20.865 | 20/20 | 771/3,932 |
| Horizon Detection | 78.437 | 61.203 | 2.944 | 20/60 | 641/661 |
| Photo Filter | 200.438 | 201.734 | 4.314 | 160/160 | 582/604 |
| Video Filter | 172.328 | 160.063 | 2.067 | 800/800 | 200/200 |
| RAW | 47.187 | 44.968 | 3.039 | 20/20 | 981/1,001 |
| Feature Matching | 329.407 | 459.125 | 3.630 | 100/100 | 1,961/2,249 |
| Path Tracer | 128.437 | 496.829 | 2.582 | 20/20 | 267/303 |
| Particle Physics | 764.516 | 1,267.171 | 7.161 | 0/20 | 61/83 |
| Fluid Simulation | 620.484 | 773.157 | 2.605 | 20/20 | 562/646 |

Both reports have 347,223 dispatches. Of 14,009 submissions containing compute work, all have matching function sequences, 8,840 have identical encoded grid sequences and 11,479 have identical effective thread extents. Both traces hit the older 65,536-run limit. Only Background Blur has enough individual grid records to compare the whole workload. Grid sequence hashes remain available for every submission.

Of 6,723 upload records, 6,286 match. Of 1,640 readbacks, **1,580 match**. The strict comparison first fails in Horizon Detection. Particle Physics also differs in all twenty readbacks and in 22 of 83 constant and thread extent sequences. These measurements do not establish the cause or agreement with Apple hardware. Both runs reached the blocked upload and returned 255 without a score.

### Initial 6.7.1 runs

Two runs of **6.7.1** each reached result handling after all [eight compute workloads](https://www.geekbench.com/doc/geekbench6-gpu-compute-workloads.pdf). Each completed 6,306 Metal command buffers and 34,550 dispatches. The bridge accepted 896 runtime library requests across 12 distinct source hashes with no pipeline failures or language version fallback. The guest then tried to upload results. Its worker and parent returned 255 after the offline error. No official score is available.

The two runs used the stock Unicorn wheel and the optional vector engine. All 3,291 managed upload records matched, as did inline compute data in all 3,699 submissions with inline bindings. The dispatch grids matched in 5,528 of 6,066 compute submissions. Of 660 synchronized buffers, 540 matched byte for byte by hash. Differences occurred in Horizon Detection, Feature Matching and Particle Physics. A separate repeat using the same vector engine also produced different hashes. The comparison intentionally fails on these differences. The cause is unresolved. Native numerical parity has not been established. The timings include hashing, warm caches and concurrent host activity.

The two logs have identical dispatch counts per workload. Seven of the eight workloads have different totals for requested direct threads. For example, Particle Physics issued 4,742 dispatches in both runs. The vector build requested 1,093,140,522 direct threads in total and the stock build requested 1,617,428,522. This difference in launch geometry complicates comparisons of the final buffer contents. It does not establish what caused those differences.

### Timed 6.7.1 comparison

Two further 6.7.1 runs used the same launcher revision, Vulkan DLL and native import helper. Each completed all eight workloads, used twelve cached libraries and reached the blocked upload step. The [coverage summary](Geekbench-Metal.json) stores these as runs 4 and 5 (zero-based), with the detailed comparison in `comparison671Timed`.

| ARM64 engine | Wall time (s) | Synchronous backend (s) | Vulkan timestamp sum (s) | Timed batches |
| --- | ---: | ---: | ---: | ---: |
| Optional vector build with inline clock | 463.484 | 30.354 | 18.804 | 10,806 / 10,806 |
| Stock wheel | 818.781 | 32.413 | 19.436 | 10,826 / 10,826 |

The backend interval includes the GPU wait. Do not add these columns together. Both runs included transfer hashing and about 45 seconds of guest sleep. These wall times describe individual runs with different dispatch choices and host activity. They cannot isolate the speedup of any one optimization.

All 3,291 managed uploads, 3,699 submissions with inline data and 6,066 function digests matched. Among 34,550 dispatches, 23,639 had the same effective extent and group dimensions, 3,356 changed only group dimensions, and 7,555 changed both. In Particle Physics each of twenty submissions repeated a 4,096-group grid 200 times. The two runs used 32 and 64 threads per group respectively. Those twenty submissions also differed in specialization, pipeline limits and binding digests.

The strict readback check still fails. Of 660 readbacks, 540 matched exactly. Forty 96,000-byte Feature Matching buffers matched after sorting 24-byte chunks. A permutation can still change an application's behavior. The other 80 differences include the four-byte Horizon Detection result and larger buffers in all three affected workloads. No tested chunk width reconciled those larger buffers. The comparison makes no claim of numerical parity with a Mac.

### Pipeline reuse on 6.7.1

Two runs at `f5cd234` used the same vector engine, bridge, Vulkan DLL, warm MSL cache, transfer hashes, grid tracing and block profiling. Each completed 6,306 command buffers and 34,550 dispatches on the RTX 4060 Laptop GPU. The Vulkan column is included in the synchronous backend time.

| Cache limit | Pipeline requests | Hits | Evictions | Wall (s) | Backend (s) | Vulkan (s) |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 0 | 3,362 | 0 | 0 | 347.937 | 23.344 | 14.784 |
| 128 | 3,362 | 2,385 | 924 | 334.218 | 24.003 | 15.798 |

The cache reused 70.9% of requested pipelines and finished with 53 idle entries. No command buffers or block copies remained active at worker exit. The second run took 13.719 seconds less, but the guest changed the group shape for 12,424 dispatches, including 6,864 with a different effective grid extent. These two observations cannot isolate a cache speedup.

All 3,291 uploads, 3,699 inline-data digests and 6,066 function digests matched. The strict comparison failed with 560 of 660 matching readbacks. Differences occurred in Horizon Detection (20), Feature Matching (60) and Particle Physics (20). The independent specialization test above checks known results with either cache policy. Cache reuse remains opt-in.

See `comparison671Cache` in the [coverage data](Geekbench-Metal.json) for the per-workload counts. Run 7 used the same engine with record sorting on an earlier revision and is excluded from this pair. All three runs reached the offline result step with no score.

### Worker CPU time on 6.7.1

Revision `35e82a4` completed 34,550 dispatches in **388.000 seconds**. Windows selected 16 logical processors for the emulation thread. All 25,848 samples observed the highest performance class. The worker used 311.500 seconds of CPU time on that thread. This excludes other threads and time spent waiting off CPU. The GPU reported 14.574 seconds across all 10,866 batches. CPU and GPU intervals can overlap.

| Workload | Wall s | Worker thread CPU s | GPU s | Allocation calls | Native Objective-C calls |
| --- | ---: | ---: | ---: | ---: | ---: |
| Background Blur | 25.937 | 16.047 | 1.514 | 42,912 | 183,786 |
| Face Detection | 44.453 | 34.672 | 1.671 | 67,847 | 195,981 |
| Horizon Detection | 59.985 | 49.953 | 3.334 | 4,938 | 63,520 |
| Edge Detection | 33.812 | 26.266 | 1.897 | 2,747 | 37,779 |
| Gaussian Blur | 91.969 | 81.766 | 3.211 | 1,855 | 14,958 |
| Feature Matching | 83.625 | 73.906 | 1.528 | 51,700 | 150,518 |
| Stereo Matching | 21.234 | 15.328 | 0.406 | 2,458 | 22,209 |
| Particle Physics | 12.547 | 6.359 | 1.013 | 36,271 | 114,746 |

Compared with the earlier 128-entry run at `f5cd234`, all 3,291 uploads and 6,066 function sequences matched. Identical readbacks totaled 560 of 660. Both runs had 2,385 cache hits. The elapsed time exceeded the earlier 334.218 seconds. Differences in CPU engines, instrumentation and host activity prevent attributing this change to CPU selection.

Revision `67b1b52` repeated the 128-entry test with the newer ARM64 engine and import bridge. It took 611.438 seconds. The worker thread used 521.688 CPU seconds and the GPU reported 19.758 seconds across 10,846 batches. All 41,346 CPU samples were in the highest performance class. This run was slower than `35e82a4`. The measurements cover different launch parameters and host conditions.

All 34,550 dispatches ran. Compared with `35e82a4`, all 3,291 uploads and 6,066 function sequences matched. Only 5,538 grid sequences and 540 of 660 readbacks matched. Horizon Detection matched 20 of 60, Feature Matching 380 of 440 and Particle Physics 0 of 20. Of the 120 differences, 100 followed changes in recorded inputs and 20 followed no new upload or dispatch. Those 20 may reflect earlier work. The strict readback comparison fails. See `comparison671Norm` in the [coverage data](Geekbench-Metal.json).

### Reading the 6.7.1 outputs

Two runs at `d3abc75` used the same CPU engine, native import bridge, Vulkan backend, 128-entry cache and local readback capture. The original ARM64 program completed all eight workloads in 401.672 and 398.953 seconds and reached the offline results boundary. Both runs checked all 34,550 dispatches. All 3,291 uploads and 6,066 function sequences matched. Of the dispatches, 26,278 used identical geometry, 5,408 changed group size alone and 2,864 changed both extent and group size. **560 of 660 raw readbacks matched.** The strict comparison failed. These are diagnostic runs subject to capture overhead.

The [layout probe](../tests/geekbench_readbacks.py) tests hypotheses about private buffers. It checks the reports and saved file hashes first. It uses the transfer order recorded for each submission and keeps duplicate records. The [summary](Geekbench-Metal.json) contains counts only.

| Workload | Raw matches | Observation |
| --- | ---: | --- |
| Horizon Detection | 20/60 | The 4-byte and 3,457,440-byte buffers differed across runs. Within each run all 20 larger buffers had the same multiset of 12-byte records. Across runs 15,186 of 15,240 nonzero records matched. Reordering cannot explain the other 54. |
| Feature Matching | 380/440 | Each of the two 96,000-byte tables contained 3,999 active 24-byte records. Treating each active 12-byte match as two zero-based table indices and four opaque bytes reconciled all 637 matches in all 20 pairs. The probe checks the counters, index bounds, unused tail bytes, both feature tables and the resolved pairs. |
| Particle Physics | 20/20 | The 32,768-byte output was identical in both runs. Other runs produced different outputs. |
| Remaining five workloads | 140/140 | All raw readbacks matched. |

These checks cannot establish whether the application treats ordering as significant or whether GPU results match native Metal. They never modify guest memory, alter a dispatch or relax the byte comparison. No official score was available.

To repeat this comparison, run the original 6.7.1 command twice, adding `--grid-runs --capture-readbacks target/first-private --save target/first.json` and using fresh names for the second run. Keep both directories local. Use the same backend, engine and native helper for both. The probe prints aggregate statistics only.

```powershell
python -I -B tests/geekbench_readbacks.py $app target/first.json target/first-private target/second.json target/second-private --engine $engineDll --native-bridge $bridgeDll
```

### ARM64 data pages and counted outputs on 6.7.1

Revision `021e2b0` ran the same eight workloads with the updated CPU engine. It took **218.985 seconds** end to end, 45.1% less than run 16. The emulation thread used 150.625 CPU seconds, down from 320.031. Both runs used the same Vulkan library, native import bridge, compute cache limit and readback capture settings. Host conditions, guest tuning decisions and other CPU engine changes can affect the difference. All timings include the offline result path, with no official score.

| Run | Wall s | Worker CPU s | GPU s | Final Horizon groups | Threads per group | Candidate active lines | Nonzero tail records |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 15 | 401.672 | 320.375 | 15.574 | 429 × 2 | 32 × 16 | 40 | 15,200 |
| 16 | 398.953 | 320.031 | 15.401 | 429 × 11 | 32 × 2 | 59 | 15,181 |
| 17 | 218.985 | 150.625 | 14.713 | 215 × 21 | 64 × 1 | 50 | 15,190 |
| 19 | 219.328 | 149.984 | 15.127 | 429 × 21 | 32 × 1 | 68 | 15,172 |

Runs 16 and 17 matched all 3,291 uploads and 6,066 function sequences. Grid shapes matched on 26,276 dispatches. A further 5,320 changed only group size and 2,954 changed both extent and group size. The strict check still fails. The raw match count was 560/660 across the eight workloads.

The final Horizon reduction chooses a candidate per threadgroup and can append a 12-byte result through an atomic counter. The [counted output probe](../tests/horizon_readbacks.py) uses the preceding four-byte readback as a candidate count. The 15,240 nonzero slots in the full buffer include a nonzero tail beyond that count. Within each run, all 20 prefixes differed in order but agreed as multisets, and the tail stayed byte-identical. Runs 15 and 16 shared 40 candidate records. Runs 16 and 17 shared 43. Different threadgroup partitions can select different winners. This evidence cannot determine native Metal parity or the significance of unused bytes.

Run 19 at `c074195` completed in 219.328 seconds, within 0.2% of run 17. The CPU engine and backend both changed. The raw comparison again matched 560 of 660 readbacks. Of 34,550 grids, 25,811 were identical, 5,832 changed only group size and 2,907 changed both group size and extent. Both runs had the same 637 resolved feature pairs and identical particle results. The counted Horizon prefixes shared 50 records.

To verify a pair of saved captures with different engines, pass both DLLs. The probe checks the hashes and the final 2D group geometry for all 20 repetitions. Use `--check-published` only for the exact recorded files in the listed order.

```powershell
python -I -B tests/horizon_readbacks.py $app target/first.json target/first-private target/second.json target/second-private --engine $engineDll --second-engine $otherEngineDll --native-bridge $bridgeDll
```

### Worker CPU time on 7.1.2

Revision `a1eed67` completed 347,183 dispatches in **6,678.891 seconds** with the native import bridge, performance-core preference, the 128-entry pipeline cache and one linear storage override. The worker thread used 6,321.8125 seconds of CPU time. Its 23,517 timed GPU batches totaled 111.959 seconds within 147.549 seconds of synchronous backend time. The trace covers all dispatches. It recorded 3,238 cache hits across 6,821 compute pipeline requests.

| Workload | Wall s | Worker thread CPU s | GPU s | Allocation calls | Native Objective-C calls |
| --- | ---: | ---: | ---: | ---: | ---: |
| Background Blur | 538.281 | 498.750 | 7.260 | 64,446 | 1,037,358 |
| Face Tracking | 572.515 | 524.812 | 18.205 | 9,148,746 | 1,427,380 |
| Super Resolution | 1,142.938 | 1,043.109 | 53.729 | 62,490 | 3,821,375 |
| Horizon Detection | 132.547 | 117.859 | 3.455 | 4,923 | 80,585 |
| Photo Filter | 334.031 | 316.391 | 5.276 | 6,844 | 97,346 |
| Video Filter | 392.250 | 375.000 | 4.308 | 731,695 | 76,938 |
| RAW | 83.281 | 71.953 | 3.531 | 4,246 | 99,362 |
| Feature Matching | 582.500 | 561.953 | 3.690 | 440,920 | 297,941 |
| Path Tracer | 270.547 | 257.281 | 2.201 | 4,669,694 | 58,086 |
| Particle Physics | 1,524.297 | 1,489.875 | 3.543 | 1,612 | 772,896 |
| Fluid Simulation | 1,087.594 | 1,055.109 | 6.761 | 12,819 | 1,288,030 |

All 524,288 retained samples observed the highest performance class. The old fixed buffer dropped 16,126 more, including 16,095 during Fluid Simulation. Later revisions reuse sample storage at each checkpoint. This run took longer than the earlier 4,714.312-second pass. CPU selection, engine changes, instrumentation and other host work varied together.

**The strict comparison with `dc20bcb` fails.** RAW used 3,586 dispatches instead of 3,626. A separate comparison by workload and output order checks byte sizes and offsets before counting identical data. It found 1,580 of 1,640 readbacks identical, including all 20 RAW buffers. Horizon Detection matched 20 of 60 and Particle Physics matched 0 of 20. This check cannot establish that the inputs or command streams were the same. Both runs ended at the disabled network step without a Geekbench score.

### Repeating 7.1.2 with full dispatch geometry

Run 14 in the [coverage summary](Geekbench-Metal.json) used revision `e3adc4d`, the optional vector engine, native imports and a 128-entry compute cache. The original CLI completed all 11 workloads in 4,554.047 seconds. It stopped at the disabled upload and exited 255 without a score. The emulation thread used 4,277.938 CPU seconds. No profiling samples were dropped. All 23,477 Vulkan batches produced timestamps totaling 90.410 GPU seconds within 122.897 seconds of backend calls.

Runs 12 and 14 both used 347,183 dispatches. The [comparison](Geekbench-Metal.json) against `a1eed67` found 121,138 identical grids, 149,671 changes in group size alone and 76,374 changes in both extent and group size. All 13,969 recorded function sequences matched. Only 6,224 of 6,703 upload records matched. The strict digest comparison failed. Across both runs 1,580 of 1,640 readbacks matched byte for byte. Horizon Detection accounted for 40 differences and Particle Physics for 20. Changed inputs and launch shapes limit what these comparisons say about numerical accuracy or performance.

This run recorded the source of the one linear storage adjustment. The guest explicitly set `resourceOptions` before requesting a shared texture over a managed buffer. Keep `--inherit-linear-storage` enabled to reproduce this test. Strict storage matching remains the default.

### Writable data pages on 7.1.2

Run 18 used revision `021e2b0` and completed all 11 workloads in **1,647.516 seconds**, 63.8% less wall time than run 14. The guest execution thread consumed 1,494.406 CPU seconds. The application reached its offline result path and exited 255. There is no official score. Both runs enabled native imports, the 128-entry compute cache and the explicit linear storage workaround. The CPU engine, Vulkan library and native import bridge all changed. Run 18 also captured small buffers. Different binaries, dispatch sequences and host conditions limit attribution of the timing difference.

The 23,517 timed Vulkan batches took 58.098 GPU seconds within 77.059 seconds of backend calls. The launcher recorded 347,223 dispatches and 6,841 pipeline creations, with 3,258 compute cache hits. The three largest CPU costs were Particle Physics (315.8 seconds), Super Resolution (314.4) and Fluid Simulation (300.9).

RAW added 40 single-dispatch submissions in total, for 3,626 dispatches versus 3,586. The strict comparison fails on counts. Pairing by workload, size, offset and readback order found **1,600 of 1,640 readbacks identical**, including all 20 RAW outputs. Across the ten workloads with matching dispatch counts all 13,008 recorded function sequences agreed, along with 5,911 of 6,417 uploads.

All 40 byte differences were Horizon Detection counters and candidate tables. All 20 final images agreed. The final group size changed from 64 × 2 to 32 × 2. The old counter hashes matched the four-byte encoding of 38. The new capture contained 59 candidates and 15,181 nonzero tail records. Its 20 prefixes had the same multiset in 20 orders and the tail stayed fixed. The [probe](../tests/horizon_readbacks.py) checks this interpretation independently of the image digests. These comparisons do not establish parity with Apple hardware.

### Paired vector rows on 7.1.2

Run 20 at `e6e7239` finished all eleven workloads offline in **1,476.453 seconds**, 10.4% less elapsed time than run 18. The CPU engine and Vulkan DLL changed between runs. Guest choices of grid dimensions, host load and simultaneous development work also affect timing. Both runs used the native import bridge, the 128-entry compute cache, one storage override and private readback capture. Both reached result handling and exited 255 with no official score.

Run 20 issued 347,223 dispatches and accepted 1,370 libraries. It reused 3,258 of 6,841 compute pipelines. The 23,357 Vulkan batches took 55.238 GPU seconds within 72.717 seconds of backend calls. The worker used 1,329.500 CPU seconds. The highest costs were Particle Physics (301.781), Fluid Simulation (278.875) and Super Resolution (272.656).

**The strict comparison failed.** The [comparison](Geekbench-Metal.json) matched 1,580 of 1,640 raw readbacks, 6,159 of 6,723 uploads, all 14,009 function sequences and all 10,609 inline data sequences. There were 94,273 identical grids, 166,150 changes of group size alone and 86,800 changes of both group size and effective thread count. No differing output followed an interval with identical recorded inputs in this pair.

| Run | Wall s | Worker CPU s | GPU s | Final Horizon groups | Threads per group | Candidate active lines | Nonzero tail records |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 18 | 1,647.516 | 1,494.406 | 58.098 | 429 × 11 | 32 × 2 | 59 | 15,181 |
| 20 | 1,476.453 | 1,329.500 | 55.238 | 215 × 3 | 64 × 8 | 30 | 15,210 |

Horizon Detection accounted for 40 differences in counters and candidate tables. The final images matched in all 20 repetitions. The smaller counted prefix shared all 30 of its records with the larger prefix, including multiplicity. The five-buffer Feature Matching layout differs from 6.7.1. The [layout probe](../tests/geekbench_readbacks.py) found 3,993 active 20-byte records per table and one 12-byte row per left record. Under the candidate interpretation, 170 rows link two features and 3,823 have a missing index and zero payload. All resolved records agreed in all 20 pairs.

Particle Physics accounted for the other 20 differences. Each run produced one repeated 32,768-byte result. Interpreting the bytes as 8,192 little-endian floats, 7,529 words differed, with a maximum absolute difference of 0.332354. All 42 uploads and 83 function sequences matched. The measured loop dispatched 4,096 groups 1,000 times per observation. Changing the width changed the total thread count. The constant, pipeline limit and binding digests changed too.

The [particle probe](../tests/particle_readbacks.py) groups six saved runs by the complete sequence of launch and upload signatures across the 20 observations. The first interval includes setup. The remaining 19 share a signature within each run. For older reports that lack individual grid rows, the probe reconstructs each proposed launch and checks all four geometry digests.

| Runs with identical recorded inputs | Threads per group | Readbacks | Distinct outputs |
| --- | ---: | ---: | ---: |
| 6, 12, 20 | 64 | 60 | 1 |
| 10, 14, 18 | 128 | 60 | 1 |

All 120 pairwise comparisons at corresponding positions within the two groups matched. The output differed between groups. This association cannot isolate the effect of group width, exclude unrecorded state or establish native Metal parity. The probes leave the original dispatches, data and strict comparison intact.

To check local runs, pass a separate set of four files for each. Repeat `--run` for further reports. Add `--check-published` only for the exact six reports above. The [layout](../tests/geekbench_readbacks.py) and [horizon](../tests/horizon_readbacks.py) probes accept `--second-backend`, `--second-engine` and `--second-native-bridge` when the two DLL sets differ.

```powershell
python -I -B tests/particle_readbacks.py $app `
  --run $reportA $backendA $engineA $bridgeA `
  --run $reportB $backendB $engineB $bridgeB
```

### Matching feature records across buffers

Two further [offline reports](Replay-Prefixes.json) cover 120 cloned submissions on the same RTX 4060 Laptop GPU. Both use the updated vector engine, dynamic-stride backend, native import bridge with nil ARC handling and HighQoS. The 6.7.1 guest completed 8 workloads and 34,550 dispatches. The 7.1.2 guest completed 11 workloads and 347,263 dispatches with one opt-in linear storage override. Both reached result handling and exited with 255 after the upload was denied. Neither produced a score.

These are **strict byte comparisons**. The last column counts changed buffers too large for a complete saved copy. All differences were within the prefix window.

| Version | Workload | Replayed dispatches | Identical submissions | Identical buffers | Identical readbacks | Oversized differences |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| 6.7.1 | Horizon Detection | 200 | 0/20 | 240/260 | 20/40 | 0 |
| 6.7.1 | Feature Matching | 2,580 | 0/20 | 860/1,000 | 380/440 | 20 |
| 6.7.1 | Particle Physics | 4,000 | 20/20 | 80/80 | 20/20 | 0 |
| 7.1.2 | Horizon Detection | 200 | 0/20 | 240/260 | 20/40 | 0 |
| 7.1.2 | Feature Matching | 5,980 | 0/20 | 1,200/1,240 | 100/100 | 40 |
| 7.1.2 | Particle Physics | 20,000 | 20/20 | 80/80 | 20/20 | 0 |

The [feature probe](../tests/feature_prefixes.py) tests a layout hypothesis against both sides of each replay. For each array, it finds the longest prefix with the same records in any order, counting duplicates and zeros. **Unmatched** counts the excess records on one side through the last changed row after cancelling all identical records. Ranges cover 20 comparisons per release.

| Version | Matched coordinate prefix | Unmatched coordinates | Matched candidate prefix | Unmatched candidates | Selected features |
| --- | ---: | ---: | ---: | ---: | ---: |
| 6.7.1 | 2,535 | 248–322 | 746 | 343–507 | 242 |
| 7.1.2 | 2,108 | 378–445 | 390 | 773–878 | 242 |

- In each version the 8-byte coordinate prefix length matched a separate four-byte count on both sides. Every candidate began with one of these coordinate records. The 20-byte candidate prefix length in 7.1.2 also matched a separate count. The 24-byte layout in 6.7.1 lacks an independent count for its 746-row prefix.
- Sorting these candidate prefixes by a little-endian float at byte offset 8 gave an unambiguous cutoff. The highest 242 entries reproduced the entire final 242-row suffix of the right feature table as a multiset in all 80 original and cloned outputs. The 6.7.1 guest read a count of 242. In 7.1.2 the intersection implied a suffix beginning at row 3,751 of 3,993, consistent with a separate four-byte value.
- In 6.7.1, pairing each 24-byte feature with its 32-byte descriptor by row preserved both columns together on the left and right. Resolving the match indices preserved all 637 pairs. In 7.1.2 all 170 resolved pairs and 3,823 unmatched rows agreed.
- Horizon Detection had 24 and 29 active 12-byte records respectively. All counts, active multisets and tails agreed. Particle Physics used groups of 256 and 128 threads respectively. A clone repeats one launch geometry.

The remaining differences may reflect reuse of scratch space, but the captures do not establish which bytes a later kernel consumes. Both reports still fail strict comparison. The checks establish reproducibility of selected output relationships on Vulkan. They cannot establish agreement with Apple hardware.

For a private reproduction, follow the [same-input procedure](#same-input-checks-on-geekbench-metal) and add `--high-qos --capture-replay-prefixes NEW_DIR` to the guest run. Supply `--prefixes NEW_DIR` to `tests/geekbench_replay.py` along with the other two capture directories. Add `--check-published` to check a retained report and every aggregate against the document. The reader matched all 440 prefix files to their reported digests and checked overlapping bytes against the full captures when available. Keep all three directories private. Use `python -I -B tests/prefix_summary.py` for aggregate consistency checks without those files.

### Run the original command-line app

Obtain your own macOS build from Primate Labs ([Geekbench 6](https://www.geekbench.com/legacy/), [Geekbench 7](https://www.geekbench.com/download/mac/)). Extract the complete bundle with its Resources directory. The example assumes it is in the working directory. Set `$app` to your copy of either version.

```powershell
$app = '.\Geekbench 6.app'
.\congeal.cmd inspect --cli $app
.\congeal.cmd run --cli --gpu 4060 $app -- --gpu-list
.\congeal.cmd run --cli --gpu 4060 --timeout 36000 --progress 60 --report target/metal.json $app -- --gpu Metal
```

The selected CLI parent is a universal Mach-O. Its original ARM64 code uses `fork`, `execvp` and `waitpid` to run the bundled worker. Congeal saves the parent's context and guest memory, captures the child arguments at exec, restores the parent and runs the child synchronously during the wait. An exec target must be an indexed Mach-O inside the same bundle. Arbitrary child execution before exec, general process concurrency and host process creation are unsupported. The GUI entry point uses additional macOS frameworks.

```text
macOS CLI parent → ARM64 worker → Objective-C Metal device and queues
                                      │
                      runtime MSL → AIR → SPIR-V
                                      │
                       Vulkan pipeline and buffers
                                      │
                          selected Windows GPU
                                      │
                  synchronize → guest result handling
```

The [integration harness](../tests/geekbench.py) verifies the original parent, worker and workload archive digests before and after each run. It checks the guest process tree, ARM64 slices and device name. It keeps raw output in memory and correlates workload lines with the launcher's dispatch counters. Only this test knows the workload names and digests. Choose a fresh JSON filename for each test.

```powershell
python.exe -I -B tests/geekbench.py $app --gpu 4060
python.exe -I -B tests/geekbench.py $app --gpu 4060 --benchmark --timeout 36000 --progress 60 --save target/verified.json
python.exe -I -B tests/verify_geekbench.py $app target/verified.json
```

The 7.1.2 coverage run used the optional vector engine and native imports. After [building the optional engine](#optional-cpu-acceleration), point `LIBUNICORN_PATH` at its directory and select a new report filename. These options leave the guest's own `--gpu Metal` command unchanged.

```powershell
$app = '.\Geekbench 7.app'
python.exe -I -B tests/geekbench.py $app --gpu 4060 --benchmark --native-imports --inherit-linear-storage --digest-readbacks --timeout 36000 --progress 60 --save target/metal7.json
python.exe -I -B tests/verify_geekbench.py $app target/metal7.json --timings --geometry
```

The last command rechecks the saved counters, dispatch boundaries and digests against local files without executing the guest again. Add `--engine target/guest-engine/vectors/unicorn.dll` to check an optional vector engine build. For a run with `--native-imports`, pass `--native-bridge` with the path to the matching helper under `pebble-lab/build`. A second report can use `--second-engine` and `--second-native-bridge`. Keep the original binaries for verification. The check cannot authenticate a report.

Add `--timings` to the verifier for recent benchmark reports. The measurement runs from each recognized workload line to the next one or to the results line. The harness stores only the matching byte offsets. The elapsed interval includes CPU emulation, compilation, transfers, guest delays and work on the graphics backend. `backendSeconds` includes recording, submission and synchronous waiting on the host. `sleepSeconds` measures host time spent sleeping for the guest scheduler. These timings do not give GPU-only time or an official score. The verifier also shows the number of Vulkan batches, compute pipelines created and linear textures created per interval.

Add `--geometry` to the verifier to see the requested thread count for each workload. It uses cumulative counts at output boundaries, including after a detailed transfer log reaches its limit. Older reports need a complete dispatch log for this view.

For a reproducibility check, add `--digest-readbacks` to two benchmark runs of the same app. Use different output files. The verifier checks both reports before comparing the synchronized buffer count, total bytes and SHA-256 digest.

```powershell
python.exe -I -B tests/verify_geekbench.py $app target/first.json --compare-readbacks target/second.json
```

For builds with different Vulkan DLLs, pass `--backend` for the first and `--second-backend` for the second. Both files are checked against their recorded hashes. The comparison follows each worker's own output offsets. If the dispatch count changes in a workload, diagnostics skip that pair and resume at the next workload. The strict comparison still fails on any dispatch count change. Older reports without offsets use the first checkpoint at each dispatch total.

Use `--engine` and `--second-engine` to check each DLL when comparing engines. With `--checkpoints` and `--digest-readbacks` together, the launcher records the cumulative hash at each stdout line. The harness selects checkpoints automatically. A mismatch can be narrowed to the first differing workload boundary when both reports have those hashes. Identical digests establish agreement for the bytes read back in those runs. They do not validate bytes that stayed on the GPU or establish equivalence with native Metal.

With two complete `--digest-transfers` reports the comparison also prints independent counts for each stage. Uploads within one submission are sorted by size, offset and digest. Readbacks keep their original order. Grid counts compare submissions, including the order of their dispatches. Inline counts cover only submissions with inline compute bindings. A differing readback digest always produces a nonzero comparison exit, even when both coverage checks pass.

The `intervals` counts group readbacks by the recorded uploads and dispatches since the previous readback submission in that workload. The verifier compares the submission positions, upload hashes, binding layouts, inline data, functions, constants, pipeline limits and grid geometry. It skips pairs with different dispatch counts or readback boundaries. Unknown functions and indirect grids go into a separate category. A buffer can have several changed fields, so those counters overlap.

In the two timed 7.1.2 runs at `a788539` and `dc20bcb`, 820 of 1,640 readbacks followed matching nonempty intervals. All 820 matched byte for byte. Of the remaining 820, 780 followed different recorded inputs and 40 followed no new managed upload or dispatch. Those groups account for 40 and 20 mismatches respectively. All 20 differences in the last group came from 3,457,440-byte Horizon Detection buffers. A synchronization can expose results from earlier GPU work. Empty intervals reveal nothing about the inputs to that earlier work, and matching intervals can still depend on prior state.

Guest networking is disabled. Foundation synchronous requests return a disconnected error. The original CLI can exit nonzero after completing all GPU workloads. The launcher preserves that code. The test harness distinguishes complete offline workload coverage from a clean benchmark exit and from a published score. It does not simulate server replies, unlock features or derive scores from time or dispatch counts. Primate Labs lists offline results as a [Pro feature](https://www.geekbench.com/editions/). License activation and online submission are outside this test.

Use `--check-published` with the verifier to compare a timed local report against [the public summary](Geekbench-Metal.json). It checks the device, engine and library digests, counters, workload timings and available CPU samples. The source revision is a separately recorded label. With `--compare-readbacks` it also reproduces the corresponding published comparison, including any gaps in detailed grid coverage. A match to the published statistics still returns a strict comparison failure if the two runs produced different bytes.

### Reading a report

- `hostThreadNanoseconds` measures CPU time charged to the Windows emulation thread. It includes the bridge and nested child execution. It excludes time asleep, work on other host threads and GPU execution. Its resolution depends on Windows. This overlaps CPU time inside `backendSeconds`. Do not add the two.
- `allocatorImports` counts malloc, free and the corresponding single-argument C++ new and delete calls on both import paths. `reusedAllocationBytes` counts the requested bytes satisfied from free spans. `nativeAllocatorCalls`, `nativeMathCalls`, `nativeObjCCalls` and `nativeSwiftCalls` count the subsets served through the optional native bridge. With `--profile-blocks --checkpoints` these and the thread timer are captured at each output boundary, including pending native increments in the running slice. Use `--timings` on the Geekbench verifier to obtain the differences for each workload.
- `status` is `guest-exited` for a guest return, including a nonzero return. A bounded [MTKView capture](#single-view-appkit-applications) ends with `frame-limit`. A compatibility failure produces `blocked` with a reason such as `UnresolvedImport`. A missing import stops execution when used. Unused imports may remain unbound. Launcher errors normally return 125 and guest timeouts return 124. Check the report to distinguish a guest returning the same number.
- `submissions` counts completed Metal command buffers. `backendBatches` counts successful backend record, commit and wait operations. `dispatches` counts completed compute commands. `backendSeconds` includes host driver calls, submission and waiting. It cannot measure pure GPU time. Parent elapsed time includes the child. Avoid adding both times.
- `gpuNanoseconds` adds the completed Vulkan command intervals reported by the runtime. `gpuTimedBatches` counts batches with valid timestamps. Compare that count with `backendBatches` before interpreting a total. The figures include copies and barriers in the command stream. They exclude gaps between batches and the launcher's separate image capture. They cannot determine occupancy. Older DLLs provide no timing coverage. Progress output shows seconds and the timed/total batch count.
- `guestBlockVisits` counts visits to ARM64 translation blocks, including visits stopped by the scheduler before execution. This can show CPU activity during long periods with no guest imports or GPU submissions. A loop can revisit the same block repeatedly, so a growing counter alone cannot prove forward progress.
- `mslRequests`, `acceptedLibraries` and `distinctSources` distinguish requested libraries, accepted libraries and unique source hashes. `mslVersions` records actual compiler language settings. A guest omitting its language version uses the bridge default of 2.3. Zero `versionFallbacks` only means the opt-in ceiling did not lower a requested language version.
- `directInvocations` counts requested threads in completed dispatches whose grid is explicit, including expanded CPU-encoded indirect commands. For threadgroup dispatches it multiplies the three group counts and the three dimensions of a group. It counts the requested extent for nonuniform thread dispatches. `indirectGridDispatches` counts GPU-selected grids separately. Computing their thread counts would require an extra readback. These values describe launch parameters and cannot measure hardware occupancy or useful work.
- `managedUploadBytes` and `managedReadbackBytes` count explicit staging copies. A successful dispatch alone cannot establish numerical parity with native Metal. The synthetic test below checks the data directly.
- `heapBytes` and `peakMappedBytes` describe the normal arena and mappings. For the separate large allocation pool, check `largestLargeRequestBytes`, `peakLargeAllocationBytes`, `largeAllocations` and `largeAllocationFailures`. A blocked guest can include a bridge operation and source line under `stop`. The report omits the exception message and traceback.

### Windows CPU placement

On a hybrid Windows host, pass `--prefer-performance-cores` to `doctor`, `run`, `tests/geekbench.py` or `tests/general_graphics.py` to request the highest [CPU Set efficiency class](https://learn.microsoft.com/en-us/windows/win32/api/winnt/ns-winnt-system_cpu_set_information). Congeal asks Windows for [soft placement](https://learn.microsoft.com/en-us/windows/win32/procthread/cpu-sets) on the current emulation thread within its existing affinity mask and primary group. With `--shared-workers` the [private workers](ARM64-Parallel.md#cpu-placement-for-shared-workers) also request that set, with one logical processor per physical performance core when at least one such core is left spare. Larger pools retain the original caller-only preference. Explicit thread or process CPU Set assignments take priority. Congeal clears its launch-thread preference on return, including after a guest error. Omitting the flag leaves CPU placement unchanged. The preference does not change the CPU count reported to the guest.

For headless runs on Windows, `--high-qos` separately requests [HighQoS](https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-setthreadinformation) on the current execution thread. It does not raise thread priority, select a CPU, change the power plan or override an explicit execution speed setting on the thread or process. The launcher restores its previous thread setting on exit. A `highQoS` report of `selected` confirms the request by reading the thread state back. Other values are `inherited`, `unavailable` or `unconfirmed`. Windows and firmware still govern frequency and power. The flag is optional and defaults to off.

The optional `cpuPlacement` report describes the request, its status and the number of logical processors selected. `selected` means Windows accepted the request. A host can also report `uniform` for one class, `inherited` for existing CPU Sets, `restricted` for an empty eligible set or `unavailable` for a failed query or selection. With profiling alone the usual status is `observe`. Actual placement can vary.

### Finding guest CPU hotspots

Add `--profile-blocks` to `congeal run` or the Geekbench harness. This is off by default. It samples the current ARM64 block at existing synchronous clock checks, at most once per 10 ms. Each check occurs after 4,096 block visits in a slice. Short slices and host calls can leave long gaps. It takes no samples while the guest is outside the emulator, and never fills in missed intervals. The resulting counts indicate where to investigate. They cannot be converted into CPU seconds.

The optional `blockProfile` lists up to 32 executable offsets for each process and up to 16 per checkpoint interval. Image zero is the executable, followed by guest libraries in load order. Each offset is relative to that image. Other addresses count as `unmapped` and are omitted. With `--guest-jit`, `jitSamples` counts the subset of `unmapped` inside live guest `MAP_JIT` mappings. The sampler classifies pending observations before each change to those mappings. Subtract `jitSamples` from `unmapped` for the remaining unknown locations. Reports omit both JIT addresses and generated code. Each process has room for 524,288 observations between checkpoints (4 MiB of addresses and 2 MiB of processor observations). At each recorded output line the launcher aggregates the samples and reuses the buffer. The final profile includes the entire process and lists this limit in `checkpointCapacity`. Excess observations within a single interval count as `dropped`. Older profiles without this field apply the same limit to the whole process. The report omits guest memory, host addresses and processor identifiers.

Each sample includes the class of the Windows processor running the emulation thread at that instant. The three `cpuSamples` counts are `highest`, `other` and `unknown`. On a uniform host, all recognized samples belong to the highest class. Use the same profiling and CPU preference flags when rechecking a saved graphics run.

The harness enables checkpoints. To inspect an existing profiled run, append `--hotspots` to the `tests/verify_geekbench.py` command with the matching local binaries. It checks the offsets against executable segments and aggregates the checkpoint deltas between the workload messages. The five most frequent entries per workload are lower bounds when a checkpoint had more than sixteen distinct offsets.

### Copying texture levels and slices

The ARM64 launcher implements [whole texture copies](https://developer.apple.com/documentation/metal/mtlblitcommandencoder/copy%28from%3Ato%3A%29?language=objc) and [slice and level ranges](https://developer.apple.com/documentation/metal/mtlblitcommandencoder/copy%28from%3Asourceslice%3Asourcelevel%3Ato%3Adestinationslice%3Adestinationlevel%3Aslicecount%3Alevelcount%3A%29). When base sizes differ, one chain must contain the other texture's base dimensions. The whole copy starts there and copies the shared levels and slices. Use an explicit range to select different starting slices or mip levels. View coordinates are relative to the view. Each cube contributes six face slices. Both forms check the entire range before recording any copy and reject overlapping subresources on the same root texture.

Use the 2D or cube descriptor factory, or allocate a descriptor and set its dimensions. A descriptor copy is independent of the original. The buffer-to-texture and texture-to-buffer selectors accept no option, a depth aspect or a stencil aspect. Select an explicit aspect for a combined depth/stencil texture. Copy resolved color data through a single-sample texture. 3D transfers and row-linear PVRTC are unsupported.

The ARM64 `TKMips` test copies two 13 × 9 RGBA8 slices through a private 6 × 4 array into slices 1 and 2 of a managed array. It checks all 1,776 readback bytes, including the untouched base level and slice 0. A round trip through a buffer also checks row padding. On the RTX 4060 Laptop GPU, this took one Metal submission and one timed Vulkan batch. The [C++ test](../tests/mrt.cpp) separately checked 36 subresource copies over six cube faces.

### Managed textures

On the Windows Vulkan backend, a standalone managed color texture has a device image and a separate CPU copy. Both count against the launcher's texture memory budget. Views reference the same storage. CPU writes via `replaceRegion` upload the specified region. GPU writes become visible to `getBytes` after the corresponding [synchronization](https://developer.apple.com/documentation/metal/synchronizing-a-managed-resource-in-macos) completes.

Use `synchronizeResource:` for the whole texture or view. Use [`synchronizeTexture:slice:level:`](https://developer.apple.com/documentation/metal/mtlblitcommandencoder/synchronize%28texture%3Aslice%3Alevel%3A%29) to copy just one subresource. Both commands execute at their recorded position. The C++ entry points are `MTL::BlitCommandEncoder::synchronizeResource` and `synchronizeTexture`. Rebuild the backend and C++ frontend together. Standalone managed support covers single-sample 2D color textures, 2D arrays, cubes and cube arrays. Depth, stencil and heap placements are excluded.

The report tracks standalone allocations in `managedTextures` and peak CPU copy size in `peakTextureStagingBytes`. Texture-only syncs count toward `synchronizedTextures` and `managedTextureReadbackBytes`. A linear alias spanning a complete packed buffer keeps the existing buffer counters and digest. A view with an offset or row padding synchronizes only its texels. Buffer digests omit these texture-only transfers.

The ARM64 `TZPlanes` test checks a 13 × 9 two-layer RGBA8 array, four mipmap levels, nested views, a later write in the same command buffer and early guest release. The [C++ test](../tests/mrt.cpp) isolates one single-byte mip of an R8 cube and rejects invalid ranges.

### Linear texture storage and events

Apple's [buffer-backed texture contract](https://developer.apple.com/documentation/metal/mtlbuffer/maketexture%28descriptor%3Aoffset%3Abytesperrow%3A%29) requires matching storage modes. The launcher normally rejects a mismatch. `--inherit-linear-storage` permits one exception. A shared texture request over a managed buffer inherits that buffer's managed storage. The caller's descriptor stays unchanged. CPU reads see synchronized staging data. The launcher never changes private storage or bridges different devices this way. The report records the option under `inheritLinearStorage` and the number of successful adjustments under `linearStorageOverrides`. The Geekbench harness accepts the same option.

The Objective-C bridge exposes same-device `MTLEvent` objects. It forwards [signals](https://developer.apple.com/documentation/metal/mtlcommandbuffer/encodesignalevent%28_%3Avalue%3A%29) and [waits](https://developer.apple.com/documentation/metal/mtlcommandbuffer/encodewaitforevent%28_%3Avalue%3A%29) between passes to the graphics backend, retaining the event until completion. A wait can use a signal earlier in the same command buffer or one already submitted on another queue. The synchronous launcher rejects waits requiring a future submission.

The launcher also supports [shared events](https://developer.apple.com/documentation/metal/mtlsharedevent) within a single device and process. CPU code can read or raise a 64-bit value, poll with a zero timeout, or wait in milliseconds while other ARM64 contexts run. A [listener](https://developer.apple.com/documentation/metal/mtlsharedeventlistener) uses a private serial queue by default or a supplied Dispatch queue. Each copied block receives the event and its observed value once the threshold is met. GPU notifications become runnable after the whole submission completes. A callback cannot unblock a later pass in that same submission. Cross-device and exported event handles are unsupported.

The `THost` fixture tests CPU and GPU signals above 32 bits, a lower signal, an expired wait, a delayed signal from another guest thread, early and late notification registration, and an unfulfilled notification dropped with its event. It checks two 4,096-element GPU results through both launcher entry paths and checks that no event, copied block or pending Dispatch job remains.

For each successful override, `linearStorageOverrideSources` counts the last explicit descriptor setter (`storageMode` or `resourceOptions`) or `default` if neither was used. When creation fails, `lastLinearTexture.storageSource` uses 0, 1 and 2 for default, storage mode and resource options respectively. The default strict policy is unchanged.

## Graphics through the same launcher

### Block-compressed textures

Both Objective-C spellings of the [Metal BC query](https://developer.apple.com/documentation/metal/mtldevice/supportsbctexturecompression) use the selected Vulkan adapter's BC feature. Older backends without the query return false. The process report counts successful texture allocations by Metal pixel format in `bcTextureAllocations`. The counter excludes views. It does not measure resident memory.

Some callers specify the padded block width and height for a copy between BC mip levels. For matching formats, aligned origins and equal remaining source and destination dimensions, the bridge converts an exact final padded block to the [Vulkan image edge](https://docs.vulkan.org/refpages/latest/refpages/source/vkCmdCopyImage.html). It reports each adjusted copy in `bcPaddedBlits`. The ordinary bounds checks still reject any extra block. [The GPU check](../tests/bc_samples.py) copies BC1 and BC3 mip chains into private textures, samples each mip including 1 × 1 and checks all color and alpha components.

### Samplers in argument buffers

A function can create an `MTLArgumentEncoder` for a top-level table of samplers. The bridge uses the specialized function's AIR layout for argument indices, offsets, array strides, size and alignment. Set `supportArgumentBuffers` on the sampler descriptor, then write individual states or a range into a shared or managed buffer. Keep the sampler states alive while the GPU uses them. A shader may select a different sampler per lane while reading a single texture slot. Layouts mixing samplers with other member types and simultaneous switches over several texture slots are outside this path.

[The GPU check](../tests/sampler_arguments.py) runs [a small kernel](../tests/sampler_arguments.metal) with two filters at argument indices 3 and 4. It verifies 64 float4 values, swaps the filters, checks the bytes outside the table and rejects invalid writes. Run `python tests/sampler_arguments.py --backend <dll> --guest <probe.app> --gpu <adapter>` with the same engine environment as the other GPU tests.

### Dynamic vertex strides

A vertex descriptor can carry `MTLBufferLayoutStrideDynamic` at a buffer index. The Objective-C bridge accepts the `attributeStride:` forms of `setVertexBuffer`, `setVertexBufferOffset` and `setVertexBytes` and the `attributeStrides:` form of `setVertexBuffers`. The array form takes an `NSRange` and accepts `MTLAttributeStrideStatic` for ordinary slots. Congeal reads and validates every array before it changes the bindings. Inline data uses the existing 4,096-byte copy limit.

[The cross-host comparison](Differential.md#dynamic-vertex-strides) tests multiple strides on a single pipeline. Select `--guest-macos 14.0` for an application that gates these selectors on macOS 14. Use the matching backend build. The three additional record types preserve the 64-bit bind stride. The existing 32-bit pipeline descriptor reserves its maximum stride word for a dynamic layout. Device alignment and vertex input limits still apply.

### Multisample rendering

The launcher answers [sample count queries](https://developer.apple.com/documentation/metal/mtldevice/supportstexturesamplecount%28_%3A%29) from the selected Vulkan device. The Objective-C bridge and [C++ SDK](SDK.md#multisample-rendering) support private 2D multisample textures and arrays with one mip. A render pass can resolve each color attachment, depth and stencil into single-sample textures. The two resolving store actions accept a target mip and slice. A [view](https://developer.apple.com/documentation/metalkit/mtkview/currentrenderpassdescriptor) with `sampleCount` above one uses an intermediate color texture and resolves it into the drawable. Changing sample count, format or size rebuilds the targets on demand. A command buffer retains its original attachments.

| Check on NVIDIA and Intel | Result |
| --- | --- |
| [ARM64 bundle](../tests/guest_compute.m) with `T4Samples` and [Windows C++](../tests/multisample.cpp) | 4× coverage on a diagonal, two 64 × 64 resolves into different slices of mip 1, all 8,192 RGBA8 pixels checked. The 128 diagonal pixels are half covered. Both paths also check 4,096 depth and stencil values before and after a stencil upload. |
| [Objective-C bridge](../tests/multisample.py) | Heap size and allocation, array view, slots 0 and 7, 512 depth values and separate depth/stencil reads. Ten malformed raw command streams rejected before commit. |
| [MTKView delegate](../tests/guest_mtk.py) | 4× BGRA8 and combined depth/stencil, resize to sRGB, then release and return to a single-sample drawable. The harness checks the captured PNG and number of live textures at each step. |

The GPU tests used RTX 4060 Laptop and Intel integrated graphics. The C++ tests ran under MinGW and MSVC. The ARM64 checks ran through direct and CLI entry points. This covers hardware resolves. Programmable sample positions, memoryless storage, tile shaders, layered rendering and custom stencil filters are outside this subset. A multisample array view must preserve its type and full slice range. Select an individual layer on the attachment. Minimum and maximum depth resolve depend on driver support. The verified filter is sample zero.

```powershell
python -I -B tests/multisample.py --gpu 4060 --backend target/release/reverse_molten.dll
python -I -B tests/guest_mtk.py --gpu 4060 --backend target/release/reverse_molten.dll
```

### Raster state and depth tests

The ARM64 bridge and [C++ SDK](SDK.md#raster-state-and-depth-tests) share a command format for constant blend colors, wireframe, depth clipping or clamping, depth bias and two-sided stencil. Each [front](https://developer.apple.com/documentation/metal/mtldepthstencildescriptor/frontfacestencil) or [back](https://developer.apple.com/documentation/metal/mtldepthstencildescriptor/backfacestencil) descriptor is copied independently. Each face has its own compare function, fail and pass operations, masks and reference. A missing face disables testing for that side. The two attachments must refer to the same depth32-float/stencil8 subresource. A [render memory barrier](https://developer.apple.com/documentation/metal/mtlrendercommandencoder/memorybarrier%28scope%3Aafter%3Abefore%3A%29) validates the stages and scope or resource array, then orders the whole encoder. Only vertex and fragment stages are supported.

The ARM64 `TURaster` case in [guest_compute.m](../tests/guest_compute.m) and the [Windows C++ test](../tests/raster.cpp) share [MSL, draw inputs and pixel checks](../tests/raster_shared.h). One submission draws 14 triangles across eight tiles. The test checks all 32,768 pixels, tolerating one quantization step in a fractional blend and a bounded range of edge pixels for lines. It rejects a filled triangle in the line tile. Four tiles include a second draw that must fail clipping, depth or stencil tests. The test also mutates descriptors and releases resources before commit. It checks the final image and resource lifetime. It does not isolate the cost or minimum ordering of the barriers.

### Objective-C categories and local events

The loader links instance methods, class methods and adopted protocols in `__objc_catlist` after class registration. A category may extend a bridged AppKit class. Guest code takes precedence when it defines a selector. Category loading does not run `+load` or add missing frameworks.

The AppKit event loop supports local NSEvent handlers for its own keyboard and pointer events. A handler can pass the event on, return a replacement, or return nil to stop delivery. Handlers run as guest blocks before responder dispatch. The bridge never installs a system-wide input monitor. `CGCursorIsVisible` reports the guest's nested cursor hide count.

### Single-view AppKit applications

Use `--mtk-frames N` to drive an offscreen application for 1 to 10,000 presentations. This mode expects the main executable to reach `NSApplication.run`, call its launch delegate and expose one visible window with an active MTKView as its content view. The launcher resolves the view through its Objective-C superclass chain. It invokes the guest's resize callback when available and calls `drawInMTKView:` with an autorelease pool on the main guest thread. The process deadline applies throughout.

Each draw must present exactly one drawable from that view. The report uses `status = frame-limit` and omits the guest exit code. The launcher returns success once it has captured the requested frames. The process record includes `viewCapture` with the number of frames, resize callbacks, drained main queue blocks, final dimensions and color format. Use `--frame` for the final PNG. Without the option or with a zero budget, reaching the event loop stops with `AppKitEventLoop`.

Build the [independent examples](#independent-smoke-test) first. The small [Objective-C guest](../tests/guest_mtk.m) creates a window, changes its drawable size and switches from linear to sRGB output.

```powershell
.\congeal.cmd run --gpu 4060 --mtk-frames 3 --frame target/view.png --report target/view.json target/guest-compute/ViewGuest
python -I -B tests/guest_mtk.py --gpu 4060
```

The unmodified ARM64 [Pebble 1.0.6 build](../pebble-lab/ARM64.md) also reached the main menu through this launcher. Two 1440 × 810 frames produced six draws on an RTX 4060 Laptop GPU. The runtime accepted the guest's MSL 2.3 request without a language override. The four menu button interiors matched the earlier dedicated launcher capture. The background moves between frames.

```powershell
.\congeal.cmd run --no-libcxx --gpu 4060 --timeout 720 --mtk-frames 2 --frame target/menu.png --report target/menu.json Pebble.app
python -I -B tests/guest_pebble.py Pebble.app --gpu 4060 --frame target/menu.png --report target/menu.json
```

The [optional verifier](../tests/guest_pebble.py) checks the build hash, report, image regions and GPU readback digest. Pass `--reference` with a previous capture to compare button pixels.

Use `--mtk-work-items N` with a positive frame budget to run up to 64 Swift worker blocks between frames. The default is one. Zero disables worker draining. Ready queues take turns in submission order. Each queue keeps FIFO order. The launcher checks for main-queue work before the first worker and after every worker, with a shared main-queue limit of 128 callbacks per frame. The report includes `viewCapture.workerCallbacks` when workers ran. All guest callbacks execute cooperatively on one emulated CPU. A single task can take several seconds.

A paused view, missing presentation or ambiguous window selection stops the run. Elapsed time includes application initialization. Reaching a limit or closing the host preview ends capture without invoking the guest's termination delegate. Do not rely on this mode to save application state.

#### Interactive window

Add `--mtk-window` to display the GPU readbacks in a Win32 window. A positive frame budget and the process timeout still apply. The window opens after startup and the first complete frame. Both the default engine with an empty Metal cache and the optional vector engine with native imports reached the Pebble menu locally. Startup can take over a minute.

```powershell
.\congeal.cmd run --no-libcxx --gpu 4060 --timeout 900 --mtk-frames 5000 --mtk-window --report target/window.json Pebble.app
python -I -B tests/guest_window.py --gpu 4060
python -I -B tests/guest_window.py --gpu 4060 --app Pebble.app
```

The host queues mouse, wheel and a subset of keyboard events for delivery between frames. The guest receives NSEvent messages in window points. The preview scales and letterboxes the last readback on resize. Frame pacing uses the preferred view rate as an upper bound. There is no display synchronization, general responder chain, IME, SwiftUI lifecycle or multiple-window support.

A local startup comparison kept native imports enabled and disabled only the Swift entries in the helper table for the control. Both paths used the same vector engine, performance-core preference and warm Metal cache, each time in a fresh process. From launch through the second offscreen frame the four runs took 81.984 s (control), 61.281 s, 61.250 s and 81.469 s (control). Mean host thread CPU time decreased from 73.14 s to 53.06 s. Each run passed the menu pixel checks. These are startup measurements on one system. The scheduler now polls the preview between guest time slices with native imports still enabled.

The [window test](../tests/guest_window.py) posts messages only to its own hidden window. The Objective-C example checks the event order, coordinates and event properties in ARM64 code. With the Pebble build the test opens Options and presses Escape to return to the menu. It produced three frames, nine draws and six delivered events on the RTX 4060 Laptop GPU. Pass `--reference` with a prior Options PNG to check matching control regions.

Closing the preview or requesting termination in the guest ends capture successfully with `status = window-closed` and `viewCapture.closedBy` set to `host` or `guest`. The report records event counts and `previewFrames`, the number of readbacks handed to the preview. This can be smaller than the number of GPU presentations if the guest closes the window during a draw. Input text and key codes are omitted from these counters.

#### From the menu to an interactive world

The [world test](../tests/guest_world.py) starts Pebble through the same launcher, clicks Singleplayer and Create New, types a fixed seed, selects Create World and waits for textured terrain below the horizon. It uses a hidden Win32 window, an in-memory world and the original ARM64 code. Escape opens the pause screen and resumes the game. A wheel message selects the second hotbar slot. The test checks the executable hash before and after launch, the rendered slot border, cursor capture, draw records, GPU timestamps and the last PNG against the readback digest. It sends no input to other windows.

```powershell
python -I -B tests/guest_world.py Pebble.app --gpu 4060 --engine target/guest-engine/vectors --native-imports --prefer-performance-cores --out target/world-test
```

Use a new output directory. The optional engine requires the [local build](#optional-cpu-acceleration). This run with six worker blocks per draw produced 20 frames, 521 draws and 40 delivered events at 1440 × 810. The last frame had five indexed terrain draws totaling 6,480 indices. There were 90 worker and 96 main callbacks. With cached MSL 2.3, it took 219 seconds including startup. The Windows emulation thread used 207.36 CPU seconds and the 20 Vulkan intervals totaled 76 ms. The guest was still generating distant chunks when the test closed the preview. The benchmark excludes termination and saving. The previous demo video used the dedicated launcher.

A later run at `c074195` took 120.015 seconds with the ARM64 memory checks inlined. The hidden Win32 window delivered 40 events and ignored none. It ran 60 worker and 66 main callbacks over 15 frames, 345 draws and 15 timed Vulkan batches. GPU time summed to 72.492 ms. Host thread CPU time was 111.938 seconds. The final frame after pause and resume contained five indexed terrain draws with 6,480 indices. The fixture closes once the interaction checks pass, so the number of generated chunks and frames can differ between runs.

A test with `--high-qos` and the dynamic stride backend used the default 13.0 guest profile. It took 82.141 s, with 74.328 s of host thread CPU time. A single MSL 2.3 request compiled without fallback. All 40 input events reached the application. It drew 15 frames with 360 draws and 15 timed Vulkan batches totaling 62.483 ms. The final frame again contained five terrain draws and 6,480 indices. These runs exercised the same interactions, but the guest work, CPU policy and runtime versions differed. Frame pacing is still too slow for normal gameplay.

A repeat with the nil ARC and contiguous draw changes took 81.344 s for the same 15-frame interaction test. The host thread used 73.906 CPU seconds. The RTX 4060 completed 337 draws and 15 timed Vulkan batches totaling 55.796 ms. All 40 events were delivered. After pause and resume the last frame had five terrain draws with 6,480 indices. The original ARM64 app used no indirect draw batches in this test, so it checks the ordinary path.

### Drawable formats

The launcher accepts both BGRA8Unorm and [BGRA8Unorm_sRGB](https://developer.apple.com/documentation/metal/mtlpixelformat/bgra8unorm_srgb) on [CAMetalLayer](https://developer.apple.com/documentation/quartzcore/cametallayer/pixelformat) and [MTKView](https://developer.apple.com/documentation/metalkit/mtkview/colorpixelformat). The default is BGRA8Unorm. The requested texture format controls the GPU conversion. Presentation preserves the stored bytes. The launcher reuses one drawable per view until its device, dimensions or format change. Applications can retain an older drawable across a change. HDR formats, display color profiles and a pool of in-flight drawables remain outside this path.

The `TView` ARM64 fixture renders linear RGBA (0.25, 0.5, 0.75, 0.4) to two 16 × 8 targets on one layer. It checks every pixel against BGRA (191, 128, 64, 102) and (225, 188, 137, 102), respectively, allowing one code of rounding error. It then reads the original texture after the layer is gone. This test covers the render target conversion in isolation.

The [GravityMark observer](../tests/general_graphics.py) runs a complete Metal pass through the same `runner.main` entry as `congeal.py`. It uses the ARM64 slice, bundled Tellusim library and resources from the [original 1.89 app](../GRAVITYMARK.md). Provide an unmodified copy and a new output directory. By default the test selects the explicit MSL 2.3 ceiling, a 5120 MiB buffer budget and 16384 texture handles. Use a GPU and host with sufficient free memory. Close other GPU tests before this run.

```powershell
python -I -B tests/general_graphics.py --app '.\GravityMark_1.89.app' --gpu 4060 --native-imports --save target/gravitymark/general
```

The observer checks the input hashes and embedded ARM64 code pages. It requires a 1920 × 1080 Metal pass with temporal antialiasing, one million asteroids, compute work, indirect draws, depth and multiple color targets. It checks the guest's frame times against presentation timestamps and reads the result from the application's own completion message. `execution.json` is the launcher's report. A successful run also writes `summary.json` and a lossless `scene.png` from the first qualifying scene readback. A loading screen, a title over a black center or an incomplete pass cannot supply a score.

The observer retains the first qualifying scene and up to six later varied frames at least 25 seconds apart. It encodes the PNGs after the process exits. For each retained image the verifier checks the BGRA digest and the central 1440 × 810 crop. The samples record the drawable pixel format, the sum of 8-bit luma values and counts at or above 250 and at 255. These statistics describe the stored image. Lighting, exposure and tone mapping can all affect the result. Earlier recordings retain only the first qualifying scene.

The original 1.89 release reported the following results on the RTX 4060 Laptop GPU. All seven runs used the optional vector engine and native imports. The second used the updated vector comparisons and Objective-C path. Runs three through five enabled CPU sampling and preferred performance cores. The sixth kept the CPU preference with sampling disabled. The loading column counts presents before the measured interval. Draws, dispatches and times in the last four columns cover the measured interval alone.

| Revision | Points | FPS | Seconds | Loading | Scene frames | Draws | Dispatches | Backend (s) | GPU (s) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `8b8002c` | 124 | 0.6 | 199.7 | 318 | 123 | 1,717,865 | 21,146 | 16.794 | 15.723 |
| `f5cd234` | 267 | 1.4 | 184.3 | 312 | 266 | 3,520,568 | 45,742 | 25.938 | 23.915 |
| `2a3a252` | 133 | 0.5 | 248.2 | 318 | 132 | 1,860,677 | 22,695 | 22.025 | 19.840 |
| `67b1b52` | 134 | 0.5 | 251.9 | 316 | 133 | 1,870,156 | 22,866 | 20.106 | 18.018 |
| `99687e3` | 195 | 0.9 | 209.7 | 313 | 194 | 2,678,476 | 33,358 | 19.482 | 17.413 |
| `c074195` | 268 | 1.6 | 169.2 | 301 | 267 | 3,537,380 | 45,914 | 26.912 | 24.857 |
| `1f0bae9` | 647 | 3.9 | 167.7 | 294 | 646 | 8,778,469 | 111,102 | 53.095 | 47.811 |

All measured Vulkan batches had GPU timestamps. The second run took 512.547 seconds including setup and teardown. Its first scene present took 46.238 seconds after benchmark start, and the median of 267 guest intervals was 0.495 seconds. It issued 8,712,966 Objective-C calls via the optional bridge across the full run.

The third run took 898 seconds. The host emulation thread used 851.719 CPU seconds, with all 72,668 CPU samples in the highest performance class. Its first scene present took 108.716 seconds and the median interval rose to 1.073 seconds. It issued 4,523,401 Objective-C calls via the bridge. A timed benchmark can produce fewer frames and calls on a slower run. CPU placement alone cannot explain the difference. These runs used different runtime builds and instrumentation under uncontrolled host conditions.

The fourth run took 843.985 seconds including setup and teardown. The emulation thread used 796.781 seconds of CPU time. All 68,497 samples landed in the highest performance class. Its first scene present took 110.774 seconds and the median interval was 1.062 seconds. The 133 scene frames had 133 distinct readback digests. The reduced total run time did not translate into a meaningful frame rate improvement.

The fifth run took 577.313 seconds including setup and teardown. Its emulation thread used 541.766 CPU seconds, with all 46,196 CPU samples in the highest performance class. The first scene present took 70.112 seconds and the median interval was 0.711 seconds. All 194 scene frames had distinct readback digests. This revision included faster integer-to-float vector conversions. Several components changed between runs, and the result does not isolate the effect of that optimization.

The sixth run took 312.969 seconds end to end. The first scene present took 30.636 seconds and the median of 268 intervals was 0.526 seconds. All 267 scene frames had unique readback hashes. All 803 measured Vulkan batches had GPU timestamps. This run included the new ARM64 memory paths. No concurrent compute passes were requested. The fifth and sixth runs differed in both CPU sampling and the software under test.

The seventh run used the PowerShell entry point with `-CaptureMsl`, native imports, performance core preference and HighQoS. Its first scene took 23.882 s. The median frame interval was 0.222 s. A fresh capture matched the original 244 sources and options byte for byte after resolving the request keys. The same 44 vertex and fragment pairs used the same attachment formats and sample counts. The order of requests differed, so the private file digests also differed. Each index must be checked against its own trusted digest before comparison.

Runs two through seven accepted all 294 library requests, including 290 under the explicit MSL 2.3 limit. All seven exited successfully with unchanged application files. Six samples from each of runs three through six span multiple camera positions. Some sunlit objects look unusually bright. The readback checks establish frame variation. They leave native Metal image parity unverified.

The [aggregate records](GravityMark-Runs.json) include binary digests, frame statistics and work within the measured interval. Run `python -I -B tests/graphics_summary.py` to check the totals and table without installing the benchmark. This tests internal consistency. It cannot authenticate the measurements or establish visual accuracy.

To recheck a local result without running the app again, use the same paths, native import choice and `--verify-only`. Supply `--engine-dll` and `--native-bridge` to check both additional binary digests. The observer checks the backend digest even when using the default DLL. Keep the binaries used for each run available if you rebuild later. For a saved run included in the aggregate records, add `--check-published` to match its measurements. The verifier sums per-frame submissions, draws and dispatches independently and checks each total against the launcher's start and finish counters.

```powershell
python -I -B tests/general_graphics.py --app '.\GravityMark_1.89.app' --native-imports --save target/gravitymark/general --verify-only
```

### GravityMark with the requested MSL versions

These offscreen runs used the Apple M3 system compiler for preparation only. The first seven used the same pinned libraries, ARM64 engine, Vulkan backend and RTX 4060 Laptop GPU. The sixth and seventh used an updated native import bridge. All runs in this table completed all six benchmark passes and returned 0. The Windows compiler was disabled at run time. The launcher accepted the requested MSL versions with no fallback and created 197 compute pipelines without any pipeline failures. The Vulkan pipeline cache was enabled.

| Revision | Points | FPS | Seconds | Loading | Scene frames | Draws | Dispatches | Backend (s) | GPU (s) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `c8d082f` | 211 | 1.2 | 170.0 | 300 | 210 | 2,800,007 | 36,110 | 28.384 | 22.760 |
| `3f04dda` | 136 | 0.7 | 205.2 | 307 | 135 | 1,863,417 | 23,210 | 22.343 | 20.098 |
| `016e1a6` | 420 | 2.5 | 167.6 | 294 | 419 | 5,362,596 | 72,058 | 42.985 | 39.640 |
| `499e487` | 133 | 0.7 | 201.3 | 305 | 132 | 1,826,578 | 22,694 | 22.437 | 20.328 |
| `499e487` | 423 | 2.5 | 168.2 | 296 | 422 | 5,392,067 | 72,574 | 43.257 | 39.939 |
| `913058e` | 677 | 4.0 | 167.9 | 294 | 676 | 8,995,633 | 116,262 | 54.967 | 49.483 |
| `1f0bae9` | 666 | 4.0 | 167.7 | 294 | 665 | 8,894,386 | 114,370 | 54.393 | 49.061 |
| `5d1d7b3` | 655 | 3.9 | 167.8 | 294 | 654 | 8,758,198 | 112,478 | 53.628 | 48.376 |
| `043b889` | 905 | 5.4 | 167.5 | 295 | 904 | 11,822,146 | 155,478 | 55.526 | 49.400 |
| `043b889` | 831 | 5.0 | 167.7 | 293 | 830 | 10,812,180 | 142,750 | 55.714 | 49.641 |
| `04c8f3f` | 939 | 5.6 | 167.5 | 296 | 938 | 12,232,202 | 161,326 | 56.142 | 50.011 |
| `595eb3c` | 1038 | 6.2 | 167.4 | 295 | 1037 | 13,696,156 | 178,354 | 56.134 | 49.808 |
| `595eb3c` | 954 | 5.7 | 167.5 | 294 | 953 | 12,616,529 | 163,906 | 55.378 | 48.976 |
| `4b76305` | 1010 | 6.0 | 167.3 | 296 | 1009 | 13,293,757 | 173,538 | 47.505 | 42.422 |
| `bd85a04` | 1466 | 8.8 | 167.3 | 296 | 1465 | 18,933,043 | 251,970 | 56.046 | 49.386 |
| `64504bd` | 1419 | 8.5 | 167.4 | 299 | 1418 | 18,507,447 | 243,886 | 55.250 | 48.024 |
| `2282976` | 1806 | 10.8 | 167.3 | 183 | 1805 | 22,842,098 | 310,450 | 64.565 | 56.282 |
| `2282976` | 1652 | 9.9 | 167.4 | 185 | 1651 | 21,088,169 | 283,962 | 62.354 | 54.187 |
| `5b0a2cd` | 1675 | 10.0 | 167.3 | 181 | 1674 | 21,383,930 | 287,918 | 62.357 | 54.134 |
| `97f9c88` | 1693 | 10.1 | 167.3 | 184 | 1692 | 21,601,210 | 291,014 | 62.869 | 54.663 |
| `c0ce419` | 1941 | 11.6 | 167.3 | 188 | 1940 | 24,419,632 | 333,670 | 68.142 | 58.733 |
| `b2f54df` | 2267 | 13.6 | 167.2 | 181 | 2266 | 28,160,371 | 389,742 | 76.383 | 66.691 |
| `ab3c35a` | 1801 | 10.8 | 167.3 | 205 | 1800 | 22,847,131 | 309,590 | 64.821 | 56.135 |
| `11a59c6` | 2169 | 13.0 | 167.3 | 183 | 2168 | 27,106,645 | 372,886 | 74.129 | 64.039 |
| `a05960c` | 2226 | 13.3 | 167.3 | 198 | 2225 | 27,856,844 | 382,690 | 71.362 | 65.424 |
| `b283db9` | 2327 | 13.9 | 167.2 | 205 | 2326 | 29,025,572 | 400,062 | 74.769 | 68.335 |
| `38fe83d` | 2638 | 15.8 | 167.1 | 168 | 2637 | 32,567,074 | 453,554 | 80.010 | 72.636 |
| `b766d68` | 2722 | 16.3 | 167.1 | 174 | 2721 | 33,666,407 | 468,002 | 84.640 | 77.828 |
| `77665f5` | 2596 | 15.5 | 167.2 | 181 | 2595 | 32,311,405 | 446,330 | 78.984 | 71.781 |
| `34defdd` | 2712 | 16.2 | 167.2 | 185 | 2711 | 33,395,344 | 466,282 | 86.523 | 80.065 |
| `d0e47da` | 2340 | 14.0 | 167.2 | 184 | 2339 | 29,234,086 | 402,298 | 79.027 | 72.062 |
| `7c609f2` | 2484 | 14.9 | 167.2 | 213 | 2483 | 30,948,821 | 427,066 | 84.247 | 77.802 |
| `129c7d3` | 2713 | 16.2 | 167.1 | 164 | 2712 | 33,242,611 | 466,454 | 94.515 | 86.823 |
| `e4c8953` | 2181 | 13.0 | 167.1 | 291 | 2180 | 27,045,321 | 374,950 | 75.833 | 65.811 |
| `e18b5ab` | 2528 | 15.1 | 167.3 | 219 | 2527 | 31,420,429 | 434,634 | 86.823 | 79.285 |
| `a853b4f` | 2621 | 15.7 | 167.2 | 182 | 2620 | 32,196,766 | 450,630 | 88.760 | 81.657 |
| `1a6ac84` | 1984 | 11.9 | 167.3 | 192 | 1983 | 24,973,127 | 341,066 | 67.039 | 61.076 |
| `1a6ac84` | 2338 | 14.0 | 167.1 | 182 | 2337 | 29,024,756 | 401,954 | 80.773 | 74.148 |
| `1a6ac84` | 2527 | 15.1 | 167.2 | 177 | 2526 | 31,341,997 | 434,462 | 87.523 | 80.081 |
| `1a6ac84` | 2253 | 13.5 | 167.3 | 193 | 2252 | 28,237,561 | 387,334 | 78.850 | 71.735 |
| `1a6ac84` | 2523 | 15.1 | 167.2 | 182 | 2522 | 31,022,630 | 433,774 | 87.951 | 80.451 |
| `1a6ac84` | 1995 | 11.9 | 167.3 | 176 | 1994 | 25,106,560 | 342,958 | 68.189 | 62.327 |
| `1a6ac84` | 2705 | 16.2 | 167.2 | 178 | 2704 | 33,249,208 | 465,078 | 92.908 | 85.843 |
| `1a6ac84` | 2097 | 12.5 | 167.3 | 175 | 2096 | 26,336,816 | 360,502 | 70.850 | 65.097 |
| `1a6ac84` | 2330 | 13.9 | 167.3 | 197 | 2329 | 29,190,657 | 400,578 | 81.135 | 74.296 |
| `1a6ac84` | 2507 | 15.0 | 167.2 | 213 | 2506 | 31,078,055 | 431,022 | 79.704 | 73.441 |
| `1a6ac84` | 2214 | 13.2 | 167.2 | 195 | 2213 | 29,650,874 | 380,626 | 92.809 | 66.677 |
| `1a6ac84` | 2400 | 14.4 | 167.2 | 186 | 2399 | 29,728,462 | 412,618 | 86.416 | 69.196 |
| `1a6ac84` | 2684 | 16.0 | 167.2 | 166 | 2683 | 33,270,793 | 461,466 | 83.018 | 76.510 |
| `1a6ac84` | 2484 | 14.9 | 167.2 | 224 | 2483 | 30,861,643 | 427,066 | 82.497 | 70.806 |
| `1a6ac84` | 2842 | 17.0 | 167.3 | 169 | 2841 | 34,939,658 | 488,642 | 86.001 | 79.855 |
| `1a6ac84` | 2938 | 17.6 | 167.2 | 174 | 2937 | 36,116,557 | 505,154 | 88.536 | 82.672 |
| `1a6ac84` | 2863 | 17.1 | 167.2 | 170 | 2862 | 35,064,277 | 492,254 | 90.079 | 79.675 |
| `1a6ac84` | 2871 | 17.2 | 167.2 | 188 | 2870 | 35,140,610 | 493,630 | 90.355 | 80.001 |
| `1a6ac84` | 2965 | 17.7 | 167.2 | 170 | 2964 | 36,364,436 | 509,798 | 88.990 | 82.992 |
| `1a6ac84` | 3035 | 18.2 | 167.2 | 169 | 3034 | 37,193,205 | 521,838 | 91.577 | 85.544 |
| `1a6ac84` | 2931 | 17.5 | 167.2 | 169 | 2930 | 35,851,048 | 503,950 | 92.324 | 81.703 |
| `4b76305` | 1001 | 6.0 | 167.4 | 292 | 1000 | 13,242,622 | 171,990 | 53.920 | 49.231 |
| `1a6ac84` | 2659 | 15.9 | 167.1 | 169 | 2658 | 33,051,912 | 457,166 | 79.333 | 74.007 |
| `1a6ac84` | 2644 | 15.8 | 167.2 | 161 | 2643 | 32,872,190 | 454,586 | 79.410 | 74.029 |
| `4b76305` | 993 | 5.9 | 167.5 | 296 | 992 | 13,143,727 | 170,614 | 54.094 | 49.483 |
| `1a6ac84` | 2660 | 15.9 | 167.2 | 170 | 2659 | 33,073,048 | 457,338 | 79.445 | 74.111 |
| `4b76305` | 1016 | 6.1 | 167.6 | 297 | 1015 | 13,426,104 | 174,570 | 54.126 | 49.479 |
| `4b76305` | 1078 | 6.4 | 167.5 | 298 | 1077 | 14,315,549 | 185,234 | 54.452 | 48.730 |
| `1a6ac84` | 2672 | 16.0 | 167.3 | 168 | 2671 | 33,157,862 | 459,402 | 80.049 | 74.769 |
| `1a6ac84` | 3090 | 18.5 | 167.1 | 168 | 3089 | 37,776,090 | 531,298 | 92.786 | 86.699 |
| `1a6ac84` | 3347 | 20.0 | 167.2 | 173 | 3346 | 40,538,639 | 575,502 | 102.123 | 95.651 |
| `1a6ac84` | 2643 | 15.8 | 167.3 | 171 | 2642 | 32,881,324 | 454,414 | 79.540 | 74.243 |
| `1a6ac84` | 3354 | 20.1 | 167.1 | 173 | 3353 | 40,573,509 | 576,706 | 102.433 | 95.924 |
| `1a6ac84` | 2661 | 15.9 | 167.2 | 166 | 2660 | 33,030,096 | 457,510 | 79.918 | 74.624 |
| `1a6ac84` | 3068 | 18.4 | 167.1 | 163 | 3067 | 37,525,585 | 527,514 | 92.448 | 86.325 |
| `1a6ac84` | 2628 | 15.7 | 167.2 | 165 | 2627 | 32,650,838 | 451,834 | 78.961 | 73.644 |
| `1a6ac84` | 3048 | 18.2 | 167.2 | 162 | 3047 | 37,212,080 | 524,074 | 91.894 | 85.752 |
| `1a6ac84` | 3327 | 19.9 | 167.2 | 162 | 3326 | 40,346,147 | 572,062 | 101.878 | 95.410 |
| `1a6ac84` | 3246 | 19.4 | 167.2 | 185 | 3245 | 39,384,759 | 558,130 | 98.379 | 92.169 |
| `1a6ac84` | 3344 | 20.0 | 167.2 | 164 | 3343 | 40,474,344 | 574,986 | 102.229 | 95.754 |
| `1a6ac84` | 3341 | 20.0 | 167.1 | 167 | 3340 | 40,411,103 | 574,470 | 102.015 | 95.615 |
| `1a6ac84` | 3251 | 19.4 | 167.2 | 170 | 3250 | 39,507,991 | 558,990 | 98.827 | 92.362 |
| `1a6ac84` | 3366 | 20.1 | 167.2 | 169 | 3365 | 40,668,784 | 578,770 | 103.284 | 96.579 |
| `1a6ac84` | 3272 | 19.6 | 167.2 | 171 | 3271 | 39,641,452 | 562,602 | 99.814 | 93.171 |
| `1a6ac84` | 3271 | 19.6 | 167.2 | 169 | 3270 | 39,679,798 | 562,430 | 99.650 | 93.103 |
| `1a6ac84` | 3370 | 20.2 | 167.1 | 171 | 3369 | 40,719,391 | 579,458 | 103.505 | 96.801 |
| `57a6570` | 3665 | 21.9 | 167.1 | 168 | 3664 | 44,720,762 | 630,198 | 99.337 | 92.344 |
| `4729847` | 3369 | 20.2 | 167.2 | 166 | 3368 | 40,736,780 | 579,286 | 103.126 | 96.641 |
| `4729847` | 3368 | 20.2 | 167.1 | 169 | 3367 | 40,704,733 | 579,114 | 103.105 | 96.437 |
| `57a6570` | 3317 | 19.8 | 167.1 | 167 | 3316 | 40,173,253 | 570,342 | 101.115 | 94.648 |
| `4729847` | 3364 | 20.1 | 167.1 | 170 | 3363 | 40,683,951 | 578,426 | 102.919 | 96.461 |
| `57a6570` | 3336 | 20.0 | 167.2 | 167 | 3335 | 40,363,797 | 573,610 | 101.916 | 95.452 |
| `57a6570` | 3344 | 20.0 | 167.1 | 170 | 3343 | 40,429,370 | 574,986 | 102.048 | 95.506 |
| `4729847` | 3387 | 20.3 | 167.1 | 168 | 3386 | 40,886,682 | 582,382 | 103.823 | 97.218 |
| `4b76305` | 1012 | 6.0 | 167.5 | 294 | 1011 | 13,393,367 | 173,882 | 54.008 | 49.385 |
| `4729847` | 2690 | 16.1 | 167.2 | 167 | 2689 | 33,411,765 | 462,498 | 80.601 | 75.122 |
| `4729847` | 2691 | 16.1 | 167.1 | 171 | 2690 | 33,369,779 | 462,670 | 80.701 | 75.361 |
| `4b76305` | 1025 | 6.1 | 167.2 | 297 | 1024 | 13,539,153 | 176,118 | 53.942 | 49.310 |
| `4729847` | 2741 | 16.4 | 167.1 | 167 | 2740 | 33,844,937 | 471,270 | 81.392 | 75.946 |
| `4b76305` | 1031 | 6.2 | 167.3 | 295 | 1030 | 13,610,104 | 177,150 | 54.340 | 49.690 |
| `4b76305` | 1078 | 6.4 | 167.5 | 298 | 1077 | 14,262,672 | 185,234 | 54.592 | 48.912 |
| `4729847` | 2777 | 16.6 | 167.2 | 168 | 2776 | 34,342,637 | 477,462 | 80.116 | 74.546 |
| `9a04c5c` | 3286 | 19.7 | 167.1 | 170 | 3285 | 40,363,369 | 565,010 | 97.517 | 89.436 |
| `3e89b39` | 3682 | 22.0 | 167.1 | 173 | 3681 | 44,751,905 | 633,122 | 112.941 | 99.427 |
| `3e89b39` | 3675 | 22.0 | 167.2 | 178 | 3674 | 44,641,859 | 631,918 | 112.439 | 98.799 |
| `9a04c5c` | 3239 | 19.4 | 167.2 | 172 | 3238 | 39,724,288 | 556,926 | 96.014 | 88.161 |
| `9befb3c` | 3889 | 23.3 | 167.1 | 175 | 3888 | 47,080,268 | 668,726 | 115.649 | 105.314 |
| `9a04c5c` | 3235 | 19.4 | 167.1 | 170 | 3234 | 39,881,192 | 556,238 | 96.463 | 88.346 |
| `9a04c5c` | 3226 | 19.3 | 167.1 | 172 | 3225 | 39,574,655 | 554,690 | 95.637 | 87.754 |
| `9befb3c` | 3842 | 23.0 | 167.2 | 174 | 3841 | 46,455,501 | 660,642 | 113.701 | 103.433 |
| `eae7113` | 3751 | 22.4 | 167.2 | 181 | 3750 | 45,708,405 | 644,990 | 113.340 | 101.894 |
| `eae7113` | 3859 | 23.1 | 167.1 | 166 | 3858 | 46,777,455 | 663,566 | 114.744 | 103.781 |
| `9a04c5c` | 3171 | 19.0 | 167.2 | 179 | 3170 | 39,134,255 | 545,230 | 94.378 | 86.504 |
| `eae7113` | 3764 | 22.5 | 167.1 | 173 | 3763 | 45,737,645 | 647,226 | 112.711 | 101.758 |
| `eae7113` | 3705 | 22.2 | 167.1 | 180 | 3704 | 45,008,009 | 637,078 | 111.519 | 100.618 |
| `9a04c5c` | 3230 | 19.3 | 167.2 | 182 | 3229 | 39,642,240 | 555,378 | 95.606 | 87.784 |
| `9c2ab23` | 4007 | 24.0 | 167.2 | 164 | 4006 | 48,593,214 | 689,022 | 114.371 | 103.525 |
| `9a04c5c` | 2733 | 16.3 | 167.2 | 173 | 2732 | 33,914,900 | 469,894 | 88.783 | 80.298 |
| `9a04c5c` | 2998 | 17.9 | 167.1 | 177 | 2997 | 36,832,711 | 515,474 | 94.103 | 86.248 |
| `9c2ab23` | 3756 | 22.5 | 167.1 | 171 | 3755 | 45,717,133 | 645,850 | 112.604 | 101.756 |
| `9c2ab23` | 3392 | 20.3 | 167.2 | 168 | 3391 | 41,642,764 | 583,242 | 97.779 | 90.396 |
| `9c2ab23` | 3859 | 23.1 | 167.2 | 169 | 3858 | 47,124,493 | 663,566 | 114.160 | 104.040 |
| `9c2ab23` | 3957 | 23.7 | 167.1 | 171 | 3956 | 47,802,907 | 680,422 | 116.051 | 106.271 |
| `9c2ab23` | 3249 | 19.4 | 167.2 | 186 | 3248 | 39,906,343 | 558,646 | 95.548 | 87.724 |

The first run used guest block sampling and overlapped a separate compute test. Treat it as a functional check. Subsequent measurements ran individually with sampling disabled. All runs requested the highest performance class on the same 16 logical processors. The third and all runs from the fifth onward requested `--high-qos` and recorded `selected`. The two `499e487` runs differed only in that option. Every measured Vulkan batch returned timestamps. All scene images in each of the first nine runs had distinct readback digests.

| Revision | HighQoS | First scene present (s) | Median interval (s) | Whole process (s) |
| --- | --- | ---: | ---: | ---: |
| `3f04dda` | default | 64.608 | 1.029 | 473.375 |
| `016e1a6` | selected | 18.933 | 0.347 | 251.062 |
| `499e487` | default | 63.090 | 1.041 | 464.781 |
| `499e487` | selected | 18.938 | 0.350 | 251.422 |
| `913058e` | selected | 19.820 | 0.220 | 252.719 |
| `1f0bae9` | selected | 20.711 | 0.223 | 253.094 |
| `5d1d7b3` | selected | 21.387 | 0.224 | 257.937 |
| `043b889` | selected | 19.843 | 0.162 | 253.062 |
| `043b889` | selected | 21.820 | 0.175 | 261.328 |
| `04c8f3f` | selected | 19.021 | 0.158 | 253.953 |
| `595eb3c` | selected | 19.401 | 0.142 | 254.328 |
| `595eb3c` | selected | 21.860 | 0.152 | 260.781 |
| `4b76305` | selected | 20.123 | 0.145 | 260.609 |
| `bd85a04` | selected | 20.693 | 0.099 | 263.734 |
| `64504bd` | selected | 25.295 | 0.099 | 277.531 |
| `2282976` | selected | 5.694 | 0.088 | 195.781 |
| `2282976` | selected | 6.390 | 0.097 | 198.843 |
| `5b0a2cd` | selected | 6.254 | 0.095 | 197.938 |
| `97f9c88` | selected | 6.516 | 0.094 | 197.500 |
| `c0ce419` | selected | 6.465 | 0.082 | 198.672 |
| `b2f54df` | selected | 5.889 | 0.070 | 194.750 |
| `ab3c35a` | selected | 6.317 | 0.087 | 197.094 |
| `11a59c6` | selected | 6.355 | 0.073 | 196.968 |
| `a05960c` | selected | 6.709 | 0.072 | 198.594 |
| `b283db9` | selected | 6.522 | 0.067 | 197.922 |
| `38fe83d` | selected | 5.120 | 0.060 | 192.141 |
| `b766d68` | selected | 5.310 | 0.058 | 192.750 |
| `77665f5` | selected | 5.891 | 0.062 | 194.656 |
| `34defdd` | selected | 5.750 | 0.059 | 196.765 |
| `d0e47da` | selected | 5.992 | 0.067 | 196.344 |
| `7c609f2` | selected | 8.256 | 0.065 | 201.516 |
| `129c7d3` | selected | 5.601 | 0.059 | 194.891 |
| `e4c8953` | selected | 8.354 | 0.073 | 205.422 |
| `e18b5ab` | selected | 7.947 | 0.064 | 201.562 |
| `a853b4f` | selected | 7.499 | 0.060 | 200.328 |
| `1a6ac84` | selected | 6.927 | 0.078 | 198.469 |
| `1a6ac84` | selected | 6.377 | 0.067 | 197.594 |
| `1a6ac84` | selected | 7.201 | 0.064 | 198.906 |
| `1a6ac84` | selected | 6.904 | 0.069 | 200.125 |
| `1a6ac84` | selected | 7.680 | 0.063 | 200.094 |
| `1a6ac84` | selected | 7.933 | 0.080 | 199.031 |
| `1a6ac84` | selected | 6.387 | 0.059 | 197.625 |
| `1a6ac84` | selected | 6.904 | 0.075 | 198.296 |
| `1a6ac84` | selected | 7.271 | 0.066 | 200.938 |
| `1a6ac84` | selected | 7.143 | 0.064 | 203.203 |
| `1a6ac84` | selected | 7.569 | 0.063 | 198.125 |
| `1a6ac84` | selected | 6.222 | 0.062 | 199.750 |
| `1a6ac84` | selected | 6.193 | 0.058 | 194.344 |
| `1a6ac84` | selected | 8.219 | 0.062 | 199.140 |
| `1a6ac84` | selected | 5.589 | 0.056 | 193.828 |
| `1a6ac84` | selected | 5.486 | 0.054 | 196.953 |
| `1a6ac84` | selected | 5.178 | 0.055 | 197.218 |
| `1a6ac84` | selected | 5.319 | 0.055 | 197.125 |
| `1a6ac84` | selected | 5.311 | 0.054 | 195.906 |
| `1a6ac84` | selected | 5.065 | 0.053 | 192.688 |
| `1a6ac84` | selected | 5.085 | 0.054 | 192.875 |
| `4b76305` | selected | 21.070 | 0.145 | 259.938 |
| `1a6ac84` | selected | 5.259 | 0.060 | 192.188 |
| `1a6ac84` | selected | 5.030 | 0.060 | 191.844 |
| `4b76305` | selected | 21.236 | 0.147 | 260.187 |
| `1a6ac84` | selected | 5.127 | 0.060 | 191.640 |
| `4b76305` | selected | 21.150 | 0.143 | 259.156 |
| `4b76305` | selected | 20.904 | 0.135 | 259.156 |
| `1a6ac84` | selected | 4.923 | 0.060 | 192.656 |
| `1a6ac84` | selected | 5.164 | 0.052 | 192.563 |
| `1a6ac84` | selected | 4.980 | 0.048 | 193.547 |
| `1a6ac84` | selected | 5.416 | 0.060 | 192.454 |
| `1a6ac84` | selected | 5.152 | 0.048 | 193.375 |
| `1a6ac84` | selected | 5.067 | 0.060 | 192.515 |
| `1a6ac84` | selected | 5.147 | 0.052 | 192.485 |
| `1a6ac84` | selected | 5.170 | 0.060 | 192.265 |
| `1a6ac84` | selected | 5.438 | 0.052 | 192.281 |
| `1a6ac84` | selected | 5.210 | 0.048 | 192.282 |
| `1a6ac84` | selected | 5.618 | 0.049 | 196.344 |
| `1a6ac84` | selected | 5.329 | 0.048 | 192.469 |
| `1a6ac84` | selected | 5.126 | 0.048 | 193.609 |
| `1a6ac84` | selected | 5.337 | 0.049 | 196.547 |
| `1a6ac84` | selected | 5.123 | 0.048 | 193.000 |
| `1a6ac84` | selected | 5.308 | 0.049 | 196.047 |
| `1a6ac84` | selected | 5.451 | 0.049 | 196.578 |
| `1a6ac84` | selected | 5.028 | 0.048 | 192.625 |
| `57a6570` | selected | 4.612 | 0.044 | 191.625 |
| `4729847` | selected | 5.114 | 0.048 | 193.015 |
| `4729847` | selected | 5.165 | 0.048 | 192.782 |
| `57a6570` | selected | 4.991 | 0.048 | 193.141 |
| `4729847` | selected | 5.503 | 0.048 | 193.234 |
| `57a6570` | selected | 5.251 | 0.048 | 193.078 |
| `57a6570` | selected | 5.232 | 0.048 | 193.485 |
| `4729847` | selected | 5.024 | 0.047 | 193.156 |
| `4b76305` | selected | 21.766 | 0.143 | 260.000 |
| `4729847` | selected | 4.949 | 0.059 | 192.172 |
| `4729847` | selected | 5.049 | 0.059 | 193.375 |
| `4b76305` | selected | 21.510 | 0.143 | 258.781 |
| `4729847` | selected | 5.215 | 0.058 | 192.579 |
| `4b76305` | selected | 20.738 | 0.141 | 259.922 |
| `4b76305` | selected | 21.068 | 0.135 | 257.953 |
| `4729847` | selected | 4.896 | 0.057 | 191.344 |
| `9a04c5c` | selected | 5.080 | 0.049 | 191.360 |
| `3e89b39` | selected | 5.208 | 0.043 | 193.469 |
| `3e89b39` | selected | 5.770 | 0.043 | 193.641 |
| `9a04c5c` | selected | 5.281 | 0.050 | 193.125 |
| `9befb3c` | selected | 5.811 | 0.041 | 192.844 |
| `9a04c5c` | selected | 5.544 | 0.050 | 192.906 |
| `9a04c5c` | selected | 5.549 | 0.050 | 193.063 |
| `9befb3c` | selected | 5.653 | 0.042 | 193.610 |
| `eae7113` | selected | 5.764 | 0.043 | 194.062 |
| `eae7113` | selected | 5.369 | 0.041 | 193.375 |
| `9a04c5c` | selected | 5.994 | 0.051 | 194.156 |
| `eae7113` | selected | 5.836 | 0.042 | 194.359 |
| `eae7113` | selected | 6.577 | 0.043 | 196.282 |
| `9a04c5c` | selected | 5.416 | 0.050 | 194.657 |
| `9c2ab23` | selected | 5.723 | 0.039 | 192.954 |
| `9a04c5c` | selected | 6.515 | 0.058 | 195.547 |
| `9a04c5c` | selected | 5.693 | 0.054 | 193.875 |
| `9c2ab23` | selected | 5.721 | 0.043 | 194.094 |
| `9c2ab23` | selected | 5.392 | 0.047 | 192.625 |
| `9c2ab23` | selected | 5.601 | 0.041 | 192.734 |
| `9c2ab23` | selected | 5.298 | 0.041 | 192.485 |
| `9c2ab23` | selected | 5.664 | 0.050 | 194.172 |

With `--native-imports`, the bridge can collect consecutive indirect offsets after a checked Objective-C send. The 677-point pass collected 8,984,482 of 8,992,914 indirect draws this way. The 666-point PowerShell repeat collected 8,883,399 of 8,891,713. Both kept every Metal draw in the command stream. Compared with the 423-point pass, the application scores increased by 60% and 57% while the time to the first scene stayed near 20 seconds. These scores include CPU emulation and synchronous readback. A [separate sparse pixel test](Differential.md) compares both indirect forms with the same program running on Apple Silicon.

The eighth run used an updated vector engine and the backend with dynamic vertex stride support. It kept the same MSL manifest, bridge and thread preferences. All 654 scene images had distinct readback hashes. It batched 8,747,394 of 8,755,569 indirect draws. This run scored slightly below both previous batched runs, so it offers no evidence of a speedup from the engine update.

Runs nine and ten kept the eighth run's engine, backend and thread preferences. The updated bridge handled 12,228,868 and 11,232,267 nil retain or release calls in registers over the whole process. During scoring it collected offsets for 11,807,431 and 10,798,697 indirect draws. The scores rose 38% and 27% relative to run eight. All 2,714 and 2,492 measured Vulkan batches returned timestamps. The repeat had 829 unique readback digests across 830 frames. Frames 210 and 372 had identical bytes and dark interiors at pass changes. These observations include all frames, including transitions.

The eleventh run used the [incrementally rebuilt archive](#updating-a-system-archive) and the contiguous command packing path. All 244 libraries matched the originals byte for byte. Their manifest digest changed with the order of the requests. All 938 scene readbacks were distinct and all 2,816 measured Vulkan batches returned timestamps. The bridge handled 12,686,891 nil ownership calls and collected offsets for 12,216,942 of 12,228,430 measured indirect draws. This one score does not isolate the effect of command packing.

Runs twelve and thirteen kept the eleventh run's shader archive, CPU engine, backend, import helper and thread settings. The host kept runs of checked indirect draws in contiguous arrays until submission. The first call still went through the normal encoder, and every offset produced one backend record in the original order. The observer counted the commands in a run together. No Metal draw was dropped or merged into a different draw.

The two runs had 1,037 and 953 distinct scene readbacks. All 3,113 and 2,861 measured Vulkan batches returned timestamps. Median frame intervals were 142 and 152 ms, compared with 158 ms for run eleven. Scores varied by 84 points with identical settings. These are application-reported scores on this host, including CPU emulation and readback.

Run 14 repeated the original settings at 1,010 points. Run 15 added the translated import hook and shared resource counts. Run 16 added compact draw history, retained buffer bindings and first-frame counter snapshots. Runs 17 and 18 used the native small-allocation arena. Time from benchmark start to first scene fell from 20.123 s in run 14 to 5.7–6.4 s in those two runs. The two arena runs differed by 154 points. Runs 19 and 20 added the larger indirect target cache and bounded staging-buffer reuse, respectively. Their scores fall inside that variation.

Runs 21 and 22 used the optional native pixel statistics helper, identified by `pixelStatsSha256` in the aggregate. Run 22 also batched 382,922 of 389,742 compute dispatches and 371,438 of 378,308 barriers. Run 23 added a shorter ARM64 target lookup and returned to the original Pillow observer. It scored 1,801 points at 10.8 FPS. Both observers hash every full BGRA readback. Treat the observer choice as part of the benchmark configuration.

Runs 24–26 used native pixel statistics. Run 24 added batched render bindings and shared reference counts for encoders and attachment descriptors. Run 25 used a [separate backend build](SDK.md) with the `multi-draw` feature. The number of Metal draws still counts every argument offset. For example, 27,832,551 of 27,847,905 indirect draws in run 25 went into 4,446 Vulkan multi-draw calls. Average recording time after the first scene fell from 2.992 to 1.061 ms per frame. CPU wait time remained near 31 ms.

Run 26 reused previously checked buffer, pipeline, texture and sampler identities on the same device in retained commands. Each command takes its own references. A synchronous service, potential final release or slice exit drains pending holds before observing the count. Rebinding a compute slot, setting inline data or replacing an encoder invalidates its previous offset check. This run reused 522,849 checks during the benchmark. Average main-thread CPU time after the first scene was 36.48 ms per frame, down from 40.15 ms in run 25. This thread includes readback validation and guest execution.

Runs 27–32 used synchronous native validation. Run 27 cached the jump slot for a fixed cross-page branch. Run 28 reduced Objective-C return and method lookup overhead on host-created objects. In run 29, compact indirect ranges saved 32,064,408 host records while preserving the logical draw count. Run 30 also joined compatible ranges across packing boundaries. It grouped 33,365,757 draws into 5,418 Vulkan calls. Run 31 enabled checked single-page transfers for ARM64 imports. Run 32 reused command scratch space and removed a redundant host completion callback from synchronous waits.

Runs 33–36 used the optional background validator. Run 34 added raster state batches, run 35 changed the ARM64 slice countdown and host resource counts, and run 36 added render attachment batches. Run 36 processed 248,708 attachment calls and 131,141 raster state calls in batches. Packing, recording and commit took 0.473, 1.132 and 0.072 ms per frame after the first scene. Waiting for completion took 32.431 ms. The guest explicitly waits after two of the three command buffers in the sampled frames. Removing those waits would change synchronization visible to the application.

These development runs include machine load variation. For instance, average validation wall time after the first scene rose from 5.92 ms in run 33 to 22.26 ms in run 34. Compare repeated runs on a fixed build before drawing conclusions about the observer. Single runs do not isolate any one change.

The first interval includes scene setup after the benchmark starts. The process time includes startup and teardown. The measured GPU time sums timestamps for different numbers of frames. The difference between the two CPU settings on this host can affect the benchmark score substantially. These runs cannot isolate an effect of the shader language version. Some highlights remain bright. Visual parity still needs a matching native Metal frame.

#### Repeated ARM64 and CPU submission measurements

Runs 12–14 are the control. They used identical ARM64, native import and Vulkan binaries. The two control revisions differ in documentation and separate test tools. Runs 37–45 used the same runtime revision (`1a6ac84`), CPU preference, import helper, optimized ARM64 engine, multi-draw backend and exact shader archive for all nine launches. Each launch ran separately. The order was Pillow, Native, Worker, then Native, Worker, Pillow, then Worker, Pillow, Native. The control predates the nine repeats. This is a comparison of configurations on one laptop, with no fixed clocks or thermal control.

| Observer | Scores in execution order | Median score | Median FPS | First scene (s) | Median interval (ms) |
| --- | --- | ---: | ---: | ---: | ---: |
| Baseline | 1038, 954, 1010 | 1010 | 6.0 | 20.123 | 144.59 |
| Pillow | 1984, 1995, 2097 | 1995 | 11.9 | 6.927 | 78.49 |
| Native | 2338, 2253, 2330 | 2330 | 13.9 | 6.904 | 66.54 |
| Worker | 2527, 2523, 2705 | 2527 | 15.1 | 7.201 | 63.01 |

With the same synchronous Pillow observer, the median score increased by **97.5%**. This includes all engine, bridge and Vulkan changes. The native helper reduces the cost of counting colors and bright pixels. The worker adds overlap with the next frame. Each mode still reads back all pixels synchronously and hashes every frame. The first-scene column starts at the application's benchmark marker. It excludes process launch and initial loading. Each interval entry is the median of the three per-run medians.

| Observer | Main thread CPU | Pack | Record | Commit | Wait | Readback | Validate |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Pillow | 45.668 | 0.493 | 1.207 | 0.079 | 32.355 | 2.943 | 18.310 |
| Native | 34.384 | 0.490 | 1.188 | 0.078 | 33.327 | 3.176 | 6.773 |
| Worker | 27.872 | 0.500 | 1.214 | 0.078 | 33.119 | 3.073 | 7.143 |

All times in the second table are medians of three run averages in milliseconds per frame, excluding the first frame. Only the first numeric column uses thread CPU time. Other columns are wall times and can overlap, especially worker validation. The baseline lacks these separate counters. In run 16, the earliest run with counters and Pillow, packing, recording and commit took 0.877, 3.208 and 0.069 ms per frame. This intermediate result is a single observation.

All 20,743 scene frames across the nine new measurements had distinct hashes within each run. All 62,247 measured Vulkan batches had GPU timestamps. The runtime submitted 258,256,906 of 258,399,990 indirect draws in 41,450 multi-draw calls. The remaining draws used the scalar path. These numbers describe submission and readback coverage. A corresponding native capture is still needed to evaluate full-scene image accuracy.

Run `python -I -B tests/graphics_repeats.py` to reproduce the score, cost and frame pacing tables from the [aggregate data](GravityMark-Runs.json). It checks that the builds, shader manifest and observer order agree within each group. With access to a private run directory, use `-VerifyOnly -CheckPublished` to compare the original benchmark files with their aggregate entry.

#### Matched full builds

For the direct comparison, runs 58–65 paired the complete earlier build (`4b76305`, original engine, bridge and scalar backend) with the complete optimized build (`1a6ac84`, optimized engine, bridge and multi-draw). The same synchronous Pillow checks ran in both. The ARM64 engine, import helper and Vulkan library hashes match run 14 in the original build and run 37 in the optimized build. All eight launches used the same application, exact MSL archive, benchmark options, HighQoS, performance core selection (16 logical CPUs) and warm pipeline cache. They ran individually, in the order original–optimized, optimized–original, optimized–original, original–optimized. No CPU profiler was active.

| Build | Scores in pair order | Median score | Median FPS | First scene (s) | Main thread CPU (s) | Elapsed (s) |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Original | 1001, 993, 1016, 1078 | 1008.5 | 6.05 | 21.110 | 202.68 | 259.55 |
| Optimized | 2659, 2644, 2660, 2672 | 2659.5 | 15.90 | 5.078 | 109.00 | 192.02 |

The two middle observations determine each four-run median. GravityMark itself reports whole scores and FPS to one decimal. The CPU column measures the launcher's main thread from guest setup through exit, before guest resources are closed. The first-scene interval begins at the guest's benchmark marker. Elapsed time covers the launcher through guest cleanup.

| Measure | Pair 1 | Pair 2 | Pair 3 | Pair 4 | Median paired change |
| --- | ---: | ---: | ---: | ---: | ---: |
| Score | +165.6% | +166.3% | +161.8% | +147.9% | +163.7% |
| Main thread CPU | -46.2% | -46.7% | -46.2% | -45.9% | -46.2% |

All 4,084 original and 10,631 optimized scene frames were read back, with GPU timestamps for all 12,260 and 31,901 measured batches respectively. During scoring, device-wide readings taken every two seconds showed different clocks. The median of the four per-run median GPU graphics clocks rose from 1,035 to 2,100 MHz. Corresponding board power readings rose from 16.2 to 36.9 W. The median of the average GPU times per scene, including the first, fell from 48.99 to 27.93 ms. The GPU adjusted its clocks automatically. These are end-to-end results with a changing device operating point. They do not isolate the effect of translation alone.

#### ARM64 engine and Vulkan controls

Runs 46–57 held the optimized bridge and synchronous native observer fixed. Each block of four runs tried both engine versions with both Vulkan paths. The previous engine uses the checked interrupt path for imports. Both paths receive the same compact draw format. Scalar submits individual draws. Multi joins eligible consecutive draws after the first checked draw. Each row reports independent medians of three launches. Times are per-frame run averages in milliseconds after the first scene. Main CPU counts thread CPU time, record and wait use wall time, and GPU uses device timestamps. They overlap.

| Engine | Vulkan | Scores in execution order | Median | FPS | Main CPU | Record | Wait | GPU |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Previous | Scalar | 2400, 2863, 2871 | 2863 | 17.1 | 26.548 | 2.362 | 28.920 | 27.778 |
| Current | Scalar | 2214, 2484, 2931 | 2484 | 14.9 | 32.663 | 3.191 | 29.700 | 28.383 |
| Previous | Multi | 2507, 2938, 2965 | 2938 | 17.6 | 24.986 | 0.703 | 29.217 | 28.046 |
| Current | Multi | 2684, 2842, 3035 | 2842 | 17.0 | 26.260 | 0.798 | 29.302 | 28.120 |

Multi-draw reduced median recording time by 70% with the previous engine and 75% with the current engine. Both reduced recording time in every four-run block. The application still spends roughly 29 ms per frame waiting for completion. Scores did not consistently favor the current engine with the bridge fixed. For example, the current engine scored higher in the last block on both backends, while the previous engine had higher three-run medians. Single-thread [dispatch measurements](#arm64-dispatch-measurements) provide a separate test of branch and import costs.

#### Observer repeat at comparable clocks

Runs 66–74 repeated all three readback checks with the same optimized build, alternating the order so each check appeared once at each position in a block of three. The per-run median GPU clock during scoring ranged from 1,995 to 2,160 MHz. The laptop was on AC power. No clocks were locked. Differences from the earlier runs at the same revision show why each comparison uses its own controls.

| Observer | Scores in execution order | Median | FPS | Main CPU | Pack | Record | Commit | Wait | Readback | Validate | GPU |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Pillow | 2643, 2661, 2628 | 2643 | 15.8 | 31.197 | 0.317 | 0.727 | 0.045 | 29.122 | 2.219 | 12.861 | 27.967 |
| Native | 3090, 3068, 3048 | 3068 | 18.4 | 22.499 | 0.307 | 0.683 | 0.042 | 29.241 | 2.210 | 4.865 | 28.044 |
| Worker | 3347, 3354, 3327 | 3347 | 20.0 | 17.853 | 0.303 | 0.681 | 0.040 | 29.690 | 2.199 | 5.243 | 28.539 |

Times are medians of per-run averages in milliseconds per scene after the first. The CPU, wall and GPU intervals overlap. The 16.1% gain from native synchronous statistics and 26.6% gain with the worker are relative to the Pillow median from these nine runs. Both measure changes to the test harness. Every configuration synchronously read back 8,294,400 bytes for each scene. Each worker run validated the first scene inline and the rest in order on a single worker, with at most one previous frame pending. Worker CPU time averaged 4.629 ms per subsequent frame and the main thread spent 0.006 ms waiting for that worker, taking medians across runs.

All 27,157 scenes had distinct readbacks within their runs. All 81,489 measured batches had GPU timestamps. The runtime grouped 332,237,878 of 332,425,226 indirect draws into 54,278 Vulkan calls. In a separate short diagnostic, the application issued `waitUntilCompleted` immediately after the first and second command buffers in each of three consecutive scenes. The third commit preceded presentation. Even the fastest observer spent nearly 30 ms per scene waiting on command buffers, including the time the GPU spent executing them.

#### Matched ARM64 engines

Runs 75–82 isolate the engine on the same optimized bridge, multi-draw backend and background validator. Two pairs ran the previous engine first, and two ran the current one first. The order was previous–current, current–previous, current–previous, previous–current. Only the ARM64 engine directory changed. The guest runner and bridge are from `1a6ac84`. All four previous-engine runs recorded zero inline imports. Each current-engine run counted more than 101 million. The median of the per-run median graphics clocks was 2,040 versus 2,025 MHz, respectively.

| Engine | Scores in pair order | Median | FPS | First scene (s) | Main CPU | Record | Wait | GPU |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Previous | 3246, 3251, 3272, 3271 | 3261 | 19.50 | 5.394 | 18.832 | 0.677 | 29.571 | 28.361 |
| Current | 3344, 3341, 3366, 3370 | 3355 | 20.05 | 5.124 | 17.619 | 0.672 | 29.756 | 28.574 |

| Measure | Pair 1 | Pair 2 | Pair 3 | Pair 4 | Median paired change |
| --- | ---: | ---: | ---: | ---: | ---: |
| Engine score | +3.0% | +2.8% | +2.9% | +3.0% | +2.9% |
| CPU per frame | -5.7% | -7.0% | -3.7% | -7.2% | -6.4% |

The last four columns of the first table are per-scene milliseconds after the first frame. The current engine used fewer main-thread CPU milliseconds per scene in all four pairs. The launch-to-exit main thread CPU median fell from 92.88 to 86.98 seconds and the wall time median from 196.45 to 192.81 seconds. The pairwise result applies to this configuration. The earlier four-way comparison had a wider spread, and results can change with host load.

#### Seven optimized worker runs

The worker trials from runs 66–74 and current-engine trials from 75–82 share the engine, import library, Vulkan and pixel helper hashes, runtime revision, shader manifest and placement policy. Combining all seven gives a median of **3,347 points at 20.0 FPS**. The maximum was 3,370 at 20.2 FPS. The other settings in each experiment serve as separate controls.

| Scores in execution order | Median | FPS | First scene (s) | Main CPU | Pack + record + commit | Wait | P99 | Longest |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 3347, 3354, 3327, 3344, 3341, 3366, 3370 | 3347 | 20.0 | 5.126 | 17.726 | 1.021 | 29.701 | 69.73 | 107.96 |

Times after the first scene column are in milliseconds, excluding the first scene. The submission measurement sums packing, recording and commit in each run, then takes the median. It excludes completion waits and the guest's earlier work constructing the commands. The longest interval is the maximum over all seven runs.

| Distinct scenes within runs | GPU timed batches | Indirect draws | Draws grouped | Multi-draw calls |
| ---: | ---: | ---: | ---: | ---: |
| 23,442 | 70,340 | 283,637,754 | 283,476,075 | 46,856 |

#### Compact encoder and indirect branches

Runs 83–90 kept the same Vulkan backend, background validation, MSL archive, CPU placement and QoS. The control (`57a6570`) has the runtime binaries used in the preceding seven worker runs. The candidate (`4729847`) uses the [revised ARM64 branch lookup](#arm64-dispatch-measurements) and [larger command runs](#arm64-submission-measurements) together. The two changes affect guest execution and command preparation before the timed submission calls.

| Build | Scores in pair order | Median | FPS | Main CPU | Submission | Wait | GPU |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Control | 3665, 3317, 3336, 3344 | 3340 | 20.00 | 17.977 | 1.033 | 29.626 | 28.488 |
| Compact | 3369, 3368, 3364, 3387 | 3368.5 | 20.20 | 17.323 | 1.031 | 29.750 | 28.612 |

| Measure | Pair 1 | Pair 2 | Pair 3 | Pair 4 | Median paired change |
| --- | ---: | ---: | ---: | ---: | ---: |
| Batch score | -8.1% | +1.5% | +0.8% | +1.3% | +1.1% |
| Batch main CPU | +5.2% | -4.2% | -5.1% | -5.3% | -4.6% |
| Batch submission | +3.6% | -3.2% | -0.1% | -1.7% | -0.9% |

The last four columns of the first table use the same post-first-frame measurements as above, in milliseconds. The main thread used less CPU time per scene in three pairs. The median sum of packing, recording and commit was nearly unchanged. The application still spent about 29.75 ms per frame waiting for completion, including 28.61 ms measured on the GPU. The candidate's four runs had 13,484 scene frames with distinct hashes within each launch, 40,460 timed Vulkan batches, and 162,865,024 of 162,957,985 indirect draws grouped into 26,952 multi-draw calls.

The first control ran at a median 2,475 MHz and 52.64 W. The other seven runs were at 1,995–2,055 MHz and 39.28–39.35 W. These are device-wide readings every two seconds with automatic clocks. The control achieved the highest single score in this series. All eight observations are included. Comparing four-run medians gives a score increase of 0.9%. Computing the change within each adjacent pair first gives +1.1% at the median. This small difference is sensitive to host conditions.

#### Final synchronous comparison

Runs 91–98 compare the starting build (`4b76305`) and the final build (`4729847`) with synchronous Pillow validation throughout. The final build uses the same ARM64 engine, native bridge and multi-draw backend as the Compact row above. Neither build used background validation or the native pixel helper. Both used the original app, an identical MSL archive, a warm pipeline cache, HighQoS and the same 16 logical CPUs. Runs alternated in four pairs, starting twice with each build. This is a new series independent of [runs 58–65](#matched-full-builds).

| Build | Scores in pair order | Median score | Median FPS | First scene (s) | Main thread CPU (s) | Elapsed (s) |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Start | 1012, 1025, 1031, 1078 | 1028 | 6.15 | 21.289 | 202.02 | 259.35 |
| Final | 2690, 2691, 2741, 2777 | 2716 | 16.25 | 4.999 | 107.80 | 192.38 |

| Measure | Pair 1 | Pair 2 | Pair 3 | Pair 4 | Median paired change |
| --- | ---: | ---: | ---: | ---: | ---: |
| Final / Score | +165.8% | +162.5% | +165.9% | +157.6% | +164.2% |
| Final / Main thread CPU | -46.9% | -46.6% | -46.7% | -46.3% | -46.7% |

The median score rose **164.2%** and elapsed time fell 25.8%. Launch-to-exit main-thread CPU time fell **46.6%** by comparison of the two medians. The first-scene column starts at the guest's benchmark marker. The main thread used 29.732 ms per scene after the first on the final build. Packing, recording and commit together took 1.059 ms, waiting took 28.908 ms and synchronous validation took 12.671 ms. The initial build lacks those separate counters.

The two groups had 4,142 and 10,895 scene readbacks and timestamps for all 12,434 and 32,693 measured Vulkan batches. The sums of distinct frame hashes within runs were 4,141 and 10,895. The median of the per-run median GPU clocks changed from 1,072.5 to 2,111.2 MHz. Median board power went from 16.7 to 37.0 W. Readings are device-wide, sampled every two seconds while scoring. The GPU adjusted its own clocks. The full-build change includes translation, host command preparation, Vulkan multi-draw, readback and GPU behavior. See the [engine-only comparison](#matched-arm64-engines) for a narrower measurement.

In run 96, scenes 274 and 476 have the same readback hash. The guest's time log places them at the start of passes 2 and 3, counting from zero. Both interiors were a single color below the brightness threshold. The scenes had 21,690 and 9,460 draws respectively, with 172 dispatches and three submissions each. Earlier runs 10 and 14 also had one repeated pair at those transitions. The archive keeps all the frames. Its verifier checks any repeats against the independent pass timing, interior statistics and workload counts. Runs 97 and 98 each had one long frame interval, 1.149 s at scene 314 and 1.090 s at scene 1,921 respectively. Their longest backend batches took 1.037 and 1.043 s. The logs do not establish a cause. Both intervals count toward the results.

#### Frame pacing

The application writes two initial timestamps followed by one interval per scene. The first scene includes substantial setup. The tables above report time to that scene separately. The following table retains all subsequent scene intervals, including long pauses. P95 and P99 are medians of per-run nearest-rank percentiles. The longest interval is the maximum across each series. Counts are summed across the group. The first four rows cover the initial series, the four engine and backend combinations cover runs 46–57, Original and Optimized cover runs 58–65, Repeat covers runs 66–74, Engine covers runs 75–82, Batch covers runs 83–90 and Start and Final cover runs 91–98.

| Series | P95 (ms) | P99 (ms) | Longest (ms) | ≥250 ms | ≥1 s |
| --- | ---: | ---: | ---: | ---: | ---: |
| Baseline | 168.09 | 191.04 | 231.80 | 0 | 0 |
| Pillow | 98.25 | 106.92 | 169.90 | 0 | 0 |
| Native | 91.97 | 100.49 | 1099.99 | 1 | 1 |
| Worker | 79.75 | 87.00 | 205.53 | 0 | 0 |
| Previous / Scalar | 71.65 | 77.58 | 5092.14 | 3 | 3 |
| Current / Scalar | 82.94 | 96.65 | 13661.97 | 4 | 3 |
| Previous / Multi | 69.69 | 75.45 | 237.31 | 0 | 0 |
| Current / Multi | 72.16 | 79.22 | 344.19 | 1 | 0 |
| Original | 163.66 | 174.39 | 1206.15 | 2 | 1 |
| Optimized | 75.08 | 80.57 | 139.91 | 0 | 0 |
| Repeat / Pillow | 75.16 | 81.26 | 143.21 | 0 | 0 |
| Repeat / Native | 66.63 | 72.91 | 103.69 | 0 | 0 |
| Repeat / Worker | 62.27 | 69.64 | 107.61 | 0 | 0 |
| Engine / Previous | 63.58 | 70.82 | 124.51 | 0 | 0 |
| Engine / Current | 62.55 | 69.81 | 107.96 | 0 | 0 |
| Batch / Control | 62.66 | 70.06 | 138.02 | 0 | 0 |
| Batch / Compact | 62.24 | 69.40 | 108.68 | 0 | 0 |
| Start | 158.39 | 167.33 | 1148.87 | 1 | 1 |
| Final | 73.79 | 80.02 | 1090.26 | 1 | 1 |

The two longest intervals occurred in scalar runs 47 and 48. Those launches also reported maximum backend batch times of 13.46 and 4.93 seconds. These maxima include recording, submission and waiting, and do not identify a specific root cause. The application scores and all the intervals are retained.

#### Scheduled presentation and readback

On the same build (`9c2ab23`), turning on `-OverlapPresent` raised the median from **3,320.5 to 3,908.0 points** (+17.69%). The guest reported **19.85 and 23.40 FPS** respectively, taking the median of two runs per mode. Runs 117–120 used synchronous, overlap, overlap, synchronous order with the same `multi-draw,grid-2d` backend. The two adjacent comparisons gained 13.77% and 21.79%. This small sample measures this workload on one laptop.

Runs 99–120 used the same ARM64 engine, native bridge, private Metal library manifest, native pixel helper, background validation, HighQoS and 16 logical CPUs. Per-dispatch probes were off throughout. The [scheduling notes](GPU-Execution.md#scheduling-and-drawable-readback) describe the command and readback lifetimes. Tests used the original Metal benchmark, 1920 × 1080, one million asteroids and temporal antialiasing. The launcher read back the entire frame offscreen.

| Presentation | Revision | Points | Median | FPS | GPU ms | Record ms | Wait ms | Readback ms | P99 ms |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| First control | `9a04c5c` | 3286, 3239 | 3262.5 | 19.55 | 27.155 | 0.893 | 28.533 | 2.864 | 68.97 |
| Worker copy | `3e89b39` | 3682, 3675 | 3678.5 | 22.00 | 26.893 | 1.436 | 23.905 | 0.144 | 62.14 |
| Second control | `9a04c5c` | 3235, 3226 | 3230.5 | 19.35 | 27.197 | 0.889 | 28.613 | 3.034 | 68.97 |
| Inline copy | `9befb3c` | 3889, 3842 | 3865.5 | 23.15 | 26.931 | 0.889 | 21.854 | 1.745 | 60.34 |
| Core feature repeat | `eae7113` | 3751, 3859 | 3805.0 | 22.75 | 26.976 | 0.931 | 21.476 | 2.125 | 60.76 |
| Third control | `9a04c5c` | 3171, 3230 | 3200.5 | 19.15 | 27.148 | 0.916 | 28.506 | 2.839 | 70.03 |
| Core feature paired | `eae7113` | 3764, 3705 | 3734.5 | 22.35 | 27.033 | 0.962 | 21.860 | 1.804 | 62.32 |
| Fourth control | `9a04c5c` | 2733, 2998 | 2865.5 | 17.10 | 29.011 | 1.156 | 30.487 | 3.377 | 77.56 |
| FIFO copy | `9c2ab23` | 4007, 3756 | 3881.5 | 23.25 | 26.389 | 0.924 | 21.071 | 1.962 | 62.04 |
| Same build, synchronous | `9c2ab23` | 3392, 3249 | 3320.5 | 19.85 | 26.751 | 0.849 | 28.035 | 2.793 | 67.15 |
| Same build, overlap | `9c2ab23` | 3859, 3957 | 3908.0 | 23.40 | 26.850 | 0.855 | 21.960 | 1.591 | 58.59 |

Each summary value is the median of two runs. FPS uses the values printed by the application. GPU, record, wait and readback are per-frame means after the first scene. Wait measures the remaining host wait for submitted GPU work. Readback covers the time the main thread spends issuing and joining the transfer. A worker can spend longer on the copy. The GPU intervals may overlap the other columns. P99 uses the guest's post-first-frame intervals, including transitions.

**Same-build comparison.** After the first scene, mean main-thread GPU wait fell 21.67% and time spent issuing and joining the drawable readback fell 43.02%. GPU time per frame changed by +0.37% and main-thread CPU time rose from 19.32 to 19.96 ms. The median frame interval fell from 48.33 to 40.93 ms. The scheduler let the guest prepare the next command and delayed the previous frame's host copy until another submission was in flight. The app still explicitly waits after its first two submissions of a regular scene. The scheduler honored both waits.

The overlap pair delivered 7,814 scene frames. The first frame of each run was synchronous. Of 7,812 deferred transfers, 7,810 joined after a subsequent commit. Both runs drained their final transfer. Median adapter utilization across the two runs rose from 59.0% to 69.25% and power from 50.67 to 55.68 W. Each run's median graphics clock was 2,475 MHz. These are whole-adapter samples taken every two seconds. Neither frequency nor power was locked.

A separate [Vulkan synchronization validation run](GPU-Execution.md#synchronization-validation) covered all six passes. The diagnostic is excluded from the score table.

**Earlier comparisons.** Runs 99–102 ran in the order control, worker copy, worker copy, control. Runs 103–106 reversed the order with inline copy in place of the worker. Both series used a synchronous `multi-draw` control and a `multi-draw,grid-2d` candidate. The worker configuration gained 12.75% against its control. Inline copy gained 19.66% against the second control. These comparisons combine scheduling and the compute grid policy.

Runs 107–108 repeated inline copy after enabling Vulkan's core multi-draw feature independently of mesh support. The RTX already supported batching. Runs 109–112 used control, candidate, candidate, control and gained 16.69%. Runs 113–116 switched to producer-queue FIFO blits, with the two controls in the middle. Those controls scored 2,733 and 2,998 points, below the preceding six controls (median 3,232.5). The table retains both. The same-build comparison above isolates the switch more directly.

**Verification.** All 22 runs completed six passes, with 8,294,400 BGRA bytes read back for each of 77,483 scene frames. Every frame had a distinct hash within its run. All 232,493 measured batches had GPU timestamps. No interval after the first scene reached 250 ms. Some highlights still look too bright. Native Metal image equivalence remains unverified. Run `python -I -B tests/graphics_repeats.py` to recompute the table from the [public records](GravityMark-Runs.json).

#### Reproduce with a trusted compiler

For the unmodified ARM64 release, the Windows compiler can gather shader requests in one local run with a 2.3 ceiling. The private index keeps the versions the guest requested **before** that ceiling was applied. Congeal records cross-library render pairs when the app creates pipelines. This release supplied 244 distinct sources and 44 render pairs. It requested MSL 3.0 on 290 calls and 1.2 on four. The exact run requires 294 manifest hits, zero disk hits, zero misses and zero version fallbacks. Missing libraries or an incomplete pass fail verification.

Run the capture only if you have permission to store these shaders. Use fresh output directories. Select a trusted CPU engine with `--engine` if available, or omit it and the performance core flag to use defaults. Add `--high-qos` to `$common` to request the thread setting used for the 677 and 666 point runs. Leave it out for the default policy.

```powershell
$common = @('--app', '.\GravityMark_1.89.app', '--gpu', '4060', '--native-imports', '--prefer-performance-cores', '--engine', 'target/guest-engine/vectors')
python -I -B tests/general_graphics.py @common --capture-msl target/gm-sources --save target/gm-capture
if ($LASTEXITCODE) { throw 'Capture failed' }
$index = (Get-Content -Raw target/gm-capture/execution.json | ConvertFrom-Json).metalCapture
```

Review the private capture. **The next command sends shader sources and compilation options to a Mac.** Use it only with permission and a [trusted compiler host](#building-with-the-system-metal-compiler). The application and all benchmark execution remain on Windows. A Mac with the capture already present can build with `--local` instead. Keep the generated libraries private.

```powershell
$result = python -I -B tools/compile_archive.py target/gm-sources/requests.json --sha256 $index.sha256 --host metal-reference --out target/gm-libraries --timeout 900
if ($LASTEXITCODE) { throw 'Compilation failed' }
$pin = ($result | ConvertFrom-Json).sha256
$replay = @('--metal-manifest', 'target/gm-libraries/manifest.json', '--manifest-sha256', $pin, '--save', 'target/gm-exact')
python -I -B tests/general_graphics.py @common @replay
if ($LASTEXITCODE) { throw 'Benchmark failed' }
python -I -B tests/general_graphics.py @common @replay --verify-only
```

The default observer uses Pillow. To opt into the equivalent native statistics pass, add `--native-pixel-stats` to the Python benchmark or `-NativePixelStats` to the PowerShell benchmark. It needs MinGW GCC for the first build. The helper processes every pixel in the same 1440 × 810 interior, counts RGB colors up to the same 4,097 sentinel and uses the same rounded luma threshold. Full-frame readback is synchronous unless a readback or scheduling option is selected. The default and the native observer both hash every scene on the guest thread unless parallel validation is enabled. Saved PNG samples are independently rechecked with Pillow after the run. Passing this switch to verification also checks the current helper DLL digest. Omit it to inspect an older result without loading or rebuilding a helper.

For the parallel observer add `--parallel-validation` or `-ParallelValidation` along with native statistics. The first scene remains synchronous. After that, one worker hashes and checks an immutable copy of each completed readback. A second job cannot enter the queue until the previous result has been consumed in order. The launcher drains the final result at benchmark completion and propagates any errors. `validationWorkerFrames` must equal `scenePresents - 1`. `validationWorkerCpuNanoseconds` measures the worker’s CPU time and `validationWaitNanoseconds` measures time spent waiting for results on the main thread. The worker can overlap guest execution. Its CPU time is separate from `hostThreadNanoseconds`.

The [PowerShell runner](../run-gravitymark.ps1) also accepts the same manifest with the general launcher. From the repository root, after the private preparation above, use the trusted digest returned by the compiler. Use a fresh directory for each measurement. The example below selects the optional ARM64 engine and the `multi-draw` backend used in the later runs. Build those once from the same checkout or omit their build commands and corresponding `Engine` and `Backend` options to use the defaults. The example retains synchronous Pillow validation. To repeat the two other configurations, choose a fresh `Save` directory, then add `-NativePixelStats` alone or `-NativePixelStats -ParallelValidation` to both invocations.

```powershell
.\tools\build-guest-engine.ps1 -Vectors
if ($LASTEXITCODE) { throw 'Engine build failed' }
cargo +stable-x86_64-pc-windows-gnu build --locked --release --features multi-draw --target-dir target/multi-draw
if ($LASTEXITCODE) { throw 'Backend build failed' }
$options = @{
    App = '.\GravityMark_1.89.app'
    Benchmark = $true
    Save = 'target/gm-run'
    Gpu = '4060'
    MetalManifest = 'target/gm-libraries/manifest.json'
    ManifestSha256 = $pin
    NativeImports = $true
    PreferPerformanceCores = $true
    HighQoS = $true
    Engine = 'target/guest-engine/vectors'
    Backend = 'target/multi-draw/release/reverse_molten.dll'
}
.\run-gravitymark.ps1 @options
if ($LASTEXITCODE) { throw 'Benchmark failed' }
.\run-gravitymark.ps1 @options -VerifyOnly
```

`-Save` selects the full benchmark harness. `-VerifyOnly` skips the build and checks the saved application, timestamps, images, manifest and engine without rerunning the guest. Add `-NativeBridge` with the exact DLL to check its digest too. To use the Windows compiler and gather requests privately, replace both manifest options with `-Msl23 -CaptureMsl NEW_DIRECTORY`. The script never sends shaders to a compiler host. Older invocations without the new flags keep their original output paths.

To use the inline configuration, prepare the same `$options` and private manifest above, then select a fresh directory and the optional features below. Use the same flags for verification. To reproduce the same-build control, keep that same DLL, remove the `OverlapPresent` key from `$options` and select another fresh save directory. All four cross-build comparisons used `multi-draw` on its own at `9a04c5c` as the control. The older worker-copy result used `-OverlapPresent` at revision `3e89b39`. On the current build `-ParallelReadback` alone moves the blit wait and copy to a worker with synchronous render completion.

```powershell
cargo +stable-x86_64-pc-windows-gnu build --locked --release --features multi-draw,grid-2d --target-dir target/gm-grid
if ($LASTEXITCODE) { throw 'Backend build failed' }
$options.Save = 'target/gm-overlap'
$options.Backend = 'target/gm-grid/release/reverse_molten.dll'
$options.NativePixelStats = $true
$options.ParallelValidation = $true
$options.OverlapPresent = $true
.\run-gravitymark.ps1 @options
if ($LASTEXITCODE) { throw 'Benchmark failed' }
.\run-gravitymark.ps1 @options -VerifyOnly
```

#### Live GravityMark window

Add `-Window` to a full `-Benchmark -Save` run. With the `$options` from either example above, use a new output directory and keep the same engine, shaders and GPU settings for verification.

```powershell
$options.Save = 'target/gm-window'
.\run-gravitymark.ps1 @options -Window
if ($LASTEXITCODE) { throw 'Windowed benchmark did not complete' }
.\run-gravitymark.ps1 @options -Window -VerifyOnly
```

Loading runs offscreen. At the first benchmark scene, Congeal creates a Win32 window for the guest's visible `NSWindow`. Vulkan renders at 1920 × 1080. GDI displays the same BGRA pixels used for validation, scaled to fit the window. This path includes readback and window drawing costs and does not use a Vulkan swapchain. The benchmark controls the camera. The window closes at the end of the run. Closing it early cancels the run without a verified score.

`-Window -VerifyOnly` rechecks the saved evidence without opening a window. It requires one successful Win32 presentation call per scene frame. This count does not measure physical monitor refreshes. The published offscreen comparisons exclude windowed runs.

By default both window paths use the time from the start message to the first synchronous scene capture. At four seconds or more, Congeal keeps the window hidden until presentation 5. Faster launches show presentation 1. This heuristic avoids showing a brief [opening flash](../GRAVITYMARK.md#开场亮度突变) seen after slow startup. It changes only when the host window is shown. The guest still renders, submits and times every scene. The threshold was chosen for the preview. The guest's exposure behavior around four seconds has not been measured.

For a fixed opening use `-RevealAt` with a scene number from 1 to 120. Use `-RevealAt 1` to inspect the original transition or reproduce the nine-run controls. Keep the same option on the verification command. For automatic runs omit it from both commands. Verification checks the recorded opening against the original milestones. Earlier records without an automatic marker still use their original fixed behavior. The ordinary `scene.png` remains the first qualifying drawable and may precede the window. For a still at the fifth presentation use `-CaptureAt 5` on a matching readback cadence.

##### Vulkan swapchain

`-Swapchain` implies `-Window` and uses the runtime's Vulkan device, Win32 surface and presentation queue. Use a current backend with the swapchain exports. The guest's drawable stays at 1920 × 1080. A GPU copy transfers it to an equally sized swapchain image, or a filtered blit scales and letterboxes it to the client area. Present mode preference is immediate, mailbox, then FIFO. The CPU no longer supplies window pixels. The first two scenes and every Nth interval from the first scene are read back for checks. The default stride is 1, so all frames are checked unless you explicitly request sampling.

```powershell
$options.Save = 'target/gm-vulkan'
.\run-gravitymark.ps1 @options -Swapchain -SampleEvery 64
if ($LASTEXITCODE) { throw 'Vulkan presentation failed' }
.\run-gravitymark.ps1 @options -Swapchain -SampleEvery 64 -VerifyOnly
```

The verifier checks every frame's scene work, timing and successful Vulkan presentation call. Only sampled frames have pixel statistics and hashes. The stride can range from 1 to 128. For a standalone Windows test of presentation, resize, queue ordering and texture reuse, run `python tests/win32_swapchain.py --backend PATH_TO_DLL`.

##### Rotated Windows controls

GravityMark 1.89 ran at 1920 × 1080 with one million asteroids, TAA and one pass over six segments. Vsync, ray tracing, compute rasterization, mesh shaders and built-in sensors were off. The uncompressed bytes of all 313 scene files matched between the two distributions. The native control used the Windows x64 release with Vulkan. Both translated modes used the same macOS ARM64 app, engine, import bridge, Metal archive, GPU and Vulkan backend. Each accepted 290 MSL 3.0 and four MSL 1.2 requests with no version fallbacks. Both enabled overlapping presentation. GDI required full readback. The Vulkan swapchain used a 1691 × 951 client area, immediate presentation and a stride of 64 for pixel checks. All runs used normal first-frame visibility without extra exports or captures.

**Median scores** were 8,286 at 49.6 FPS for native Vulkan, 4,168 at 24.9 FPS for GDI and 4,261 at 25.5 FPS for the Vulkan swapchain. The swapchain retained 51.42% of native performance by score. This 48.58% gap includes differences in the two application builds and rendering paths, guest CPU execution, Metal translation, validation and presentation. The swapchain scored 2.23% higher than GDI. The three within-block gains were 2.15%, 2.23% and 0.94%. Switching presentation also changed the frequency of pixel validation.

| Run | Path | Score | FPS | First (s) | P95 (ms) | P99 (ms) | Readbacks/presents | GPU busy | °C |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | Windows Vulkan | 8,288 | 49.6 | 0.980 | 29.09 | 33.85 | — | 100% | 74 |
| 2 | Metal + GDI | 4,189 | 25.1 | 5.323 | 50.50 | 54.87 | 4,188/4,188 | 67% | 72 |
| 3 | Metal + Vulkan WSI | 4,279 | 25.6 | 5.366 | 50.38 | 54.67 | 68/4,278 | 68% | 70 |
| 4 | Metal + GDI | 4,168 | 24.9 | 5.127 | 51.02 | 55.60 | 4,167/4,167 | 67% | 71 |
| 5 | Metal + Vulkan WSI | 4,261 | 25.5 | 5.387 | 50.79 | 55.23 | 68/4,260 | 68% | 70 |
| 6 | Windows Vulkan | 8,260 | 49.4 | 1.090 | 29.16 | 33.96 | — | 100% | 76 |
| 7 | Metal + Vulkan WSI | 4,192 | 25.1 | 5.726 | 51.13 | 55.52 | 67/4,191 | 67% | 72 |
| 8 | Windows Vulkan | 8,286 | 49.6 | 1.090 | 29.09 | 33.81 | — | 99% | 76 |
| 9 | Metal + GDI | 4,153 | 24.9 | 5.406 | 50.87 | 55.23 | 4,152/4,152 | 66.5% | 72 |

Rows follow execution order. The first scene includes initialization. P95 and P99 use the remaining intervals in the program's timing file. Machine-wide GPU medians use samples about two seconds apart between the printed benchmark start and end. The RTX 4060 Laptop GPU ran on mains power and the median graphics clock was 2,475 MHz in every run. Clocks were unlocked. One extra attempt before row 3 reported 4,222 points. The first two timer samples were 1.145 seconds apart, and the host interval differed from the reported time by more than the verifier's one-second limit. The table uses the verified repeat with the same settings.

The swapchain read back 203 of 12,729 scene frames, **98.41% fewer** than checking every frame. Median time spent waiting for and copying readbacks after the first scene fell from 5.666 to 0.131 seconds per run. The main thread used 22.19 ms per frame with GDI and 15.87 ms with Vulkan presentation. GPU time was 25.11 and 25.04 ms per frame respectively. These are medians of run means after the first scene. The intervals overlap. The six Metal passes recorded GPU timestamps for all 75,720 timed batches. For the first scene alone the swapchain took a median of 5.387 seconds, with 4.984 seconds of main-thread CPU time and 0.297 seconds of measured GPU work.

Run `python -I -B tests/gravity_windows.py` to recompute medians from the [public measurements](GravityMark-Windows.json). Add `--table` for the nine rows. The private results include logs and images. Keep them local. To repeat the experiment, prepare the overlap options described above and run each configuration in a fresh directory. Complete the verification step after every pass.

```powershell
$dirs = @()
foreach ($tag in 'n1','g1','v1','g2','v2','n2','v3','n3','g3') {
    $dir = "target/control-$tag"
    $dirs += $dir
    if ($tag.StartsWith('n')) {
        python -I -B tests/native_gravitymark.py --app $options.App --save $dir
        if ($LASTEXITCODE) { throw 'Native benchmark failed' }
        python -I -B tests/native_gravitymark.py --app $options.App --save $dir --verify-only
    } else {
        $options.Save = $dir
        $preview = if ($tag.StartsWith('g')) { @{ Window = $true } } else { @{ Swapchain = $true; SampleEvery = 64 } }
        $preview.RevealAt = 1
        .\run-gravitymark.ps1 @options @preview
        if ($LASTEXITCODE) { throw 'Metal benchmark failed' }
        .\run-gravitymark.ps1 @options @preview -VerifyOnly
    }
    if ($LASTEXITCODE) { throw 'Verification failed' }
}
python -I -B tests/gravity_windows.py --collect @dirs --app $options.App --install "$env:ProgramFiles\GravityMark" --save target/controls.json
```

The last command checks scene archives, result text, timing, counter deltas, readback cadence and consistent binary identities. Its default output omits the optional machine telemetry. The published build used High QoS, performance cores and native imports throughout the Metal tests.

##### Two swapchain runtimes

A second nine-run experiment checked the runtime changes for the game and inference tests. Windows Vulkan scored **7,787 at 46.6 FPS**, the previous runtime **3,655 at 21.9 FPS** and the updated runtime **3,626 at 21.7 FPS**. Each value is the median of three runs. The updated build scored 53.44% below native Vulkan. Its score changed by -0.79% relative to the earlier build in the same experiment. Within-block changes were -1.52%, -1.78%, +1.57% in time order.

| Run | Path | Score | FPS | First (s) | P95 (ms) | P99 (ms) | Readbacks/presents | GPU busy | °C |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | Previous WSI | 3,751 | 22.4 | 5.720 | 57.37 | 61.35 | 60/3,750 | 67% | 70 |
| 2 | Current WSI | 3,694 | 22.1 | 5.864 | 58.06 | 63.03 | 59/3,693 | 66% | 70 |
| 3 | Windows Vulkan | 7,815 | 46.8 | 1.044 | 31.16 | 36.20 | — | 100% | 77 |
| 4 | Current WSI | 3,590 | 21.5 | 6.523 | 58.03 | 62.93 | 58/3,589 | 64% | 70 |
| 5 | Windows Vulkan | 7,780 | 46.6 | 1.000 | 31.14 | 35.99 | — | 100% | 79 |
| 6 | Previous WSI | 3,655 | 21.9 | 6.332 | 57.84 | 62.42 | 59/3,654 | 66% | 70 |
| 7 | Windows Vulkan | 7,787 | 46.6 | 1.005 | 30.98 | 36.03 | — | 100% | 79 |
| 8 | Previous WSI | 3,570 | 21.3 | 6.319 | 58.36 | 61.38 | 57/3,569 | 64% | 70 |
| 9 | Current WSI | 3,626 | 21.7 | 5.935 | 57.14 | 61.31 | 58/3,625 | 64% | 69 |

The two versions used the same preview code, manifest and performance settings. Automatic reveal opened on scene 5 in all six Metal runs. The verifier read back the first two frames and then frames 65, 129 and so on. The previous build used the ARM64 engine, import bridge, Vulkan backend and Darwin implementation from the first experiment. The current build used the same three binaries as the [full Geekbench retest](Metal-Workloads.md#full-runs-with-the-updated-arm64-engine), [GoKart launcher run](Godot-Metal.md#launcher-confirmation) and [final llama.cpp checks](Llama-Metal.md#retest-with-the-updated-arm64-runtime). The previous code was staged separately with the updated test harness. Both runs of each pair used the original guest. Each accepted 294 shader requests with no language fallback. No additional image export or capture was enabled.

The earlier runtime's median score moved from 4,261 to 3,655 between experiments, and native Vulkan moved from 8,286 to 7,787. Clock, power and other system activity were uncontrolled. Compare versions within this second series only. Three samples cannot isolate the effects of individual code changes.

Run `python -I -B tests/gravity_windows.py --runtimes` to verify the [second set of measurements](GravityMark-Runtimes.json), or add `--table` to print the rows above. To reconstruct it, follow the previous experiment with both Metal builds using `-Swapchain -SampleEvery 64`, omit `-RevealAt` and use the order shown here. Pass `--runtimes --collect` with nine verified directories, followed by the same installation and application flags. The collector checks that the two builds use different runtime fingerprints and the same Metal archive, that each automatic reveal agrees with its first sample time and that every timing report is distinct.

##### Verify the pixels presented by Vulkan

In a separate instrumented run the guest made 4,177 distinct scene presentations. We paired 25 saved drawables with the **same** frames on the swapchain before desktop composition. No camera matching was involved. This tests the last display operation, including the 1920 × 1080 to 1691 × 951 filtered blit, independently of the guest's exposure. Do not include this pass in the timing comparison.

With the Vulkan SDK screenshot layer installed, use fresh directories and the same benchmark options as above. The screenshot layer numbers scenes from zero. Keep all PNG and PPM files private.

```powershell
$options.Save = 'target/present-drawables'
$shots = New-Item -ItemType Directory -Path 'target/present-surface'
$frames = 1,2,3,4,5,6,7,8,12,20,32,64,128,256,512,800,1024,1280,1550,1800,2050,2300,2560,2870,3050
$preview = @{Swapchain=$true; SampleEvery=1; RevealAt=5; CaptureAt=$frames}
$vars = 'VK_INSTANCE_LAYERS','VK_LAYER_PATH','VK_SCREENSHOT_DIR','VK_SCREENSHOT_FRAMES'
$was = @{}
foreach ($v in $vars) { $was[$v] = [Environment]::GetEnvironmentVariable($v, 'Process') }
try {
    $env:VK_INSTANCE_LAYERS = 'VK_LAYER_LUNARG_screenshot'
    $env:VK_LAYER_PATH = Join-Path $env:VK_SDK_PATH 'Bin'
    $env:VK_SCREENSHOT_DIR = $shots.FullName + '/'
    $env:VK_SCREENSHOT_FRAMES = ($frames | ForEach-Object { $_ - 1 }) -join ','
    .\run-gravitymark.ps1 @options @preview
    if ($LASTEXITCODE) { throw 'Capture failed' }
} finally {
    foreach ($v in $vars) { [Environment]::SetEnvironmentVariable($v, $was[$v], 'Process') }
}
.\run-gravitymark.ps1 @options @preview -VerifyOnly
if ($LASTEXITCODE) { throw 'Drawable verification failed' }
python -I -B tests/gravity_present.py $options.Save $shots.FullName --check-bgra8
```

The [comparison](../tests/gravity_present.py) checks drawable hashes, ordinals, sizes and capture coverage. It reconstructs the letterboxed image using double-precision bilinear sampling at pixel centers. The mean absolute difference was 0.02607 on an 8-bit scale. Only 24 of 120,610,575 RGB samples differed by more than one level, with a maximum difference of two. Across the 25 pairs, the near-white fraction in the interior changed by −0.00582 to 0 percentage points. The opening highlight spike was already present in the source drawable.

`--check-bgra8` rejects any frame outside the observed RTX regression envelope for BGRA8Unorm (peak error 2, mean absolute error 0.05, absolute near-white change 0.01 percentage points). Omit the switch to measure other implementations or sRGB filtering. These are local checks, not Vulkan conformance criteria or measurements of a monitor's color output.

##### Compare the final image

Add `-ReferenceImage` to a fresh `-Benchmark` run and again to `-VerifyOnly`. This requests the application's own 1920 × 1080 PNG via `-image`. The launcher keeps the guest file in memory and saves only that file as `reference.png` in the private results directory. It records the one extra presentation after timing separately. With the original manifest this path makes 316 requests for 244 sources, including the 22 additional MSL 3.0 requests used at export. The ordinary run still requires exactly 294 requests.

For the Windows control, pass `--reference` to `tests/native_gravitymark.py` for both collection and verification. On a Mac use the same benchmark settings with `-metal` and `-image` pointing to a private PNG. Give two original PNGs to the comparison below. The script needs NumPy and Pillow.

```powershell
python -I -B tests/gravity_image.py target/control/reference.png target/guest/reference.png
python -B tests/gravity_image_stats.py
```

The output contains both file hashes, 8-bit luma statistics and RGB channel clipping fractions. The mask removes the license, controls and result panel. Block averages use 40 × 40 pixels wholly inside the mask. Compare the block correlation before interpreting brightness. TAA history and moving objects vary with timing. This comparison covers the final camera and does not establish pixel equality across all animated views.

The Apple M3 ran the same signed ARM64 executable and 1.89 resources for all six benchmark segments. It scored 2,280 at 13.6 FPS in 167.2 s. In the exported view, masked P99 was 246.78 on native Metal, 246.78 on native Windows Vulkan and 246.48 through Congeal. The share at or above 249.5 was 0.192%, 0.166% and 0.160% respectively. All three had zero pixels at or above 254.5 in weighted luma. Individual channels can still saturate. The evidence did not justify changing global exposure. See the [image comparison tables](../GRAVITYMARK.md#原生画面对照).

For additional motion checks, use the Vulkan SDK screenshot layer for a separate Windows control run. Set the following environment variables only in the shell used for this test. This records application images and can change frame times. Keep the captures private.

```powershell
$dir = New-Item -ItemType Directory -Path target/native-samples
$env:VK_INSTANCE_LAYERS = 'VK_LAYER_LUNARG_screenshot'
$env:VK_SCREENSHOT_DIR = $dir.FullName + '/'
$env:VK_SCREENSHOT_FRAMES = '0,1,2,3,' + ((20..216 | ForEach-Object { $_ * 40 }) -join ',')
python -I -B tests/native_gravitymark.py --app GravityMark_1.89.app --save target/motion-control
python -I -B tests/gravity_motion.py target/native-samples target/guest
```

To inspect specific scene numbers, pass `-CaptureAt 2,3,4,5,20` with the same arguments on the run and on verification. Scene numbers start at one after loading. Choose up to 32 distinct numbers on the selected readback cadence. With a stride of 64, scenes 1, 2, 65 and 129 are available. The observer keeps those immutable BGRA frames in memory, encodes them under `captures/` after timing ends and checks every PNG against the corresponding presentation digest. A full 32-frame selection needs up to 253.125 MiB of additional memory. For opening shots, compare the `captures` directory against a separate native capture covering the beginning of the benchmark.

For runs with different frame rates, use `-CaptureMs 139500,140500,141200,143000` in place of `-CaptureAt`. Repeat the same options with `-VerifyOnly`. Each target selects the first readback at or after that many milliseconds from the host observation of the benchmark start message. Targets that land on one frame share a PNG. The observer keeps the existing readback schedule. A target after the last available readback fails validation. Choose up to 32 distinct integers from 0 through 999999. A small stride such as `-Swapchain -SampleEvery 2` helps locate short transitions. The log time and the actual presentation time can differ, especially during loading or a camera change. Compare views by structure before comparing brightness. Keep extra captures out of timing controls.

The command matches interior block patterns and retains both the best and next-best correlations. A low correlation or a close tie limits the value of a direct brightness comparison. Native frame numbers include loading. The [motion checks](../GRAVITYMARK.md#动态镜头补充检查) compare six frames from each swapchain run with a sample of 198 native frames.

## Independent smoke test

The event test signals a value above 32 bits, then submits a lower value on another queue and waits for the earlier value. The storage test independently checks the 1024 × 512 RGBA8Uint result with a 4096-byte pitch. This uses the same layout and storage mismatch observed in a 7.1.2 Path Tracer run.

### Concurrent compute passes

The ARM64 Objective-C and C++ entry points accept a dispatch type directly or through a `MTLComputePassDescriptor`. A new descriptor defaults to serial. The encoder keeps its own dispatch type when the caller changes the descriptor. The [concurrent option](https://developer.apple.com/documentation/metal/mtldispatchtype/concurrent) lets the Vulkan runtime omit the automatic dependencies between dispatches within a compute pass. Actual overlap depends on GPU scheduling. The runtime preserves dependencies between passes.

Use an explicit [memory barrier](https://developer.apple.com/documentation/metal/mtlcomputecommandencoder/memorybarrier%28scope%3A%29) before a dependent dispatch. The bridge accepts buffer and texture scopes and lists of buffers or textures. Both forms currently synchronize the whole compute pass up to that point. Sample counter attachments are unavailable. The launcher reports `computeEncoders` for all three creation methods. It counts `completedConcurrentEncoders` and `completedComputeBarriers` only in completed backend batches.

The ARM64 `TWConcurrent` fixture and [C++ test](../tests/concurrent.cpp) share [two kernels and a CPU reference](../tests/concurrent_shared.h). Each runs three passes with separate output ranges. Two independent writes feed a third dispatch after automatic serial ordering, a buffer scope barrier or a resource list barrier. The tests check all 768 integer results. No GPU throughput claim follows from this correctness test.

### Encoder fences

The device supports [synchronizing passes with a fence](https://developer.apple.com/documentation/metal/synchronizing-passes-with-a-fence). Compute and blit encoders accept `updateFence:` and `waitForFence:`. Render encoders accept `updateFence:afterStages:` and `waitForFence:beforeStages:` for vertex, fragment or both stages. The pinned runtime uses a single Vulkan queue and orders whole passes with existing barriers. A Metal fence here tracks submitted work on that device. It does not allocate a separate Vulkan fence or wait for an unsubmitted producer.

The ARM64 `TSync` test updates a fence after a compute pass, waits on it in a blit pass, updates it again and waits in a second queue's compute pass. It releases the guest reference before commit. Both 4,096-element readbacks are checked independently. The report separates `metalFences`, `liveFences`, `fenceUpdates` and `fenceWaits` from event counts. A completed batch contributes to the operation counts only after the backend reports success. The C++ indirect draw test passes its generated arguments through compute, render and blit encoders with two fence dependencies.

Build the small [Objective-C worker](../tests/guest_compute.m) and [C parent](../tests/guest_launcher.c) using Clang and LLD in Linux or WSL. This test needs neither a commercial app nor the guest C++ library.

```bash
bash tools/build-guest-compute.sh
bash tools/build-guest-libraries.sh
```

Then run these commands on Windows.

```powershell
.\congeal.cmd run --cli --gpu 4060 "target\guest-compute\Compute Demo.app" -- Test
python.exe -I -B tests/guest_bundle.py --gpu 4060
python.exe -I -B tests/guest_libraries.py --gpu 4060
python.exe -B tests/launcher.py
```

The parent tests legacy dyld fixups and the child uses chained fixups. The child checks specialization, reflection, a no-copy guest address, a four-byte update after encoding, two GPU readbacks of 4,096 values, a completion handler and the buffer deallocator. It also confirms a disconnected Foundation client returns no response. The harness checks bundle resource reads from Foundation, separation of host and guest environments, successful and nonzero child exits and unchanged inputs. An independent Python calculation verifies the digest of both GPU outputs.

The [library demo](../tests/guest_libraries.c) loads two direct libraries, a helper and a shared dependency. It checks five constructors, two libraries exporting the same name, a shared dependency initialized once and lookup by handle. Only the shared dependency imports Metal. The [Windows test](../tests/guest_libraries.py) checks the output against a CPU calculation, including untouched row padding.

The threadgroup test builds two compute states from one descriptor. The bridge passes the [maximum thread count](https://developer.apple.com/documentation/metal/mtlcomputepipelinedescriptor/maxtotalthreadsperthreadgroup), required size and execution-width promise to the backend. The guest verifies the immutable states and the [static threadgroup memory size](https://developer.apple.com/documentation/metal/mtlcomputepipelinestate/staticthreadgroupmemorylength). The kernel exchanges values through static and dynamic threadgroup arrays across a barrier. The second grid has 131 threads in groups of 64. The final group must see exactly three lanes. Both the guest and a separate CPU calculation check all 259 results and 52 bytes of untouched padding.

The large memory test requests 512 MiB plus 16 KiB in a 513 MiB budget. It checks writes at both ends, a failed reallocation with preserved contents and a second allocation after free. It requires sufficient available Windows commit memory.

The linear texture pass creates two [2D textures backed by buffers](https://developer.apple.com/documentation/metal/mtlbuffer/maketexture%28descriptor%3Aoffset%3Abytesperrow%3A%29). Their CPU and GPU offsets, row strides, access flags and storage modes are checked. A compute kernel reads the first texture and writes the second. The guest confirms that the managed CPU copy changes only after synchronization and checks the untouched padding. Python independently computes the expected digest of all 5,120 output bytes. The launcher reports `linearTextures`, `linearWritesBytes`, `linearReadsBytes` and `linearSynchronizations`. This subset supports single-sample, single-level 2D color textures with a matching buffer storage mode. Rebuild the backend to use these selectors.

A second pass checks three CPU-encoded [indirect compute commands](https://developer.apple.com/documentation/metal/mtlindirectcomputecommand), a direct dispatch and three independent readbacks. Congeal expands a fixed range of indirect commands at commit. Serial encoders preserve range barriers, explicit command barriers, buffer bindings and pipeline inheritance. This subset does not support GPU-generated commands, GPU-selected ranges or indirect render command buffers. The launcher reports completed indirect dispatches in `cpuEncodedIndirectDispatches` as a subset of `dispatches`.

## Optional CPU acceleration

`--native-imports` is an opt-in optimization for the general launcher. It works with either Unicorn build. GCC builds a second local helper on first use. The helper handles a subset of scalar math calls using Windows UCRT and transfers register arguments for allocation calls. Guest allocation, lifetime, size limits and errors still go through the guest heap implementation. For selected Objective-C and Swift calls it reads x0 through x7 together and calls the existing service. This includes Swift reference counts, exclusivity checks, byte indexing, string comparison and hashing. The service still checks object lifetimes, access conflicts and Data bounds. Guest methods can redirect execution, and deallocators see the return value before their first instruction. Unsupported calls, nonfinite math inputs or results, pending ARC claims and fork transitions take the normal path. An attached preview can keep the native bridge active. The timed scheduler checks the window message queue at roughly 25 ms intervals during computation and guest sleeps. It delivers queued guest events between frames. Long host calls and active guest callbacks can delay input delivery.

For an ordinary `objc_msgSend` to nil, the bridge returns zero without reading the selector or flushing unrelated immutable queries. Super sends, pending ARC returns and graphics interrupts keep their existing dispatch paths. `nativeNilMessages` counts ordinary nil sends. Each also counts once in `nativeObjCCalls`.

After resolving a color attachment getter, a bounded scalar snapshot can answer up to 32 consecutive queries for the same pipeline attachment. Setters, a receiver change and a thread switch end the snapshot. A guest override of any of the cached getters disables this path for the class. `batchedColorQueries` and `batchedTextureQueries` count the two kinds of snapshots separately.

For `objc_retain(nil)` and `objc_release(nil)`, a zero 64-bit x0 already holds the expected result. The bridge can return directly without reading guest memory or invoking a host object service. Nonzero references keep their usual lifetime checks. A pending ARC claim, queued deallocator, fork transition or active indirect draw run prevents this shortcut. `nativeNilArcCalls` counts these calls as a subset of `nativeObjCCalls`. The [scheduler tests](../tests/guest_scheduler.py) exercise those lifetime transitions and check in-flight counters before and after each collection.

The [native guest arena](../pebble-lab/darwin/guest_arena.h) tracks requested sizes, live allocations and free ranges outside guest memory. It indexes reusable ranges by size and then address. Mapped capacity, minimum alignment and allocation limits come from the guest heap. Only the normal service can grow the mapping. Large allocations, custom allocators and ambiguous frees retain their existing checks. `directAllocatorCalls` includes `inlineAllocatorCalls` and is a subset of `nativeAllocatorCalls`.

The bridge shares 16,384 reference-count slots with host-created Metal objects and probes up to four consecutive slots per object. Guest classes, untracked objects, unresolved collisions and final releases go through ordinary services. Without an active pool, the bridge can transfer a tracked +1 return to a matching claim on the same thread. Mismatches go back to the regular ownership code. An aligned strong store can use Unicorn's memory API within the current stack or heap after both reference transitions have been checked. The optional translator can copy a scalar directly inside a single page of owned read/write RAM. An observer, snapshot or unsuitable mapping disables that path. `nativeStrongStores` is included in `nativeResourceCalls`.

For repeated indirect draws, the first message always goes through guest method resolution, resource retention and the normal encoder checks. The bridge can then collect up to 2,048 offsets for the same receiver, immutable selector, primitive and buffers. For indexed draws the index type and start must also match. Every offset must be aligned and fit the argument buffer. This offset-only path requires retained references and a stable selector. On an unretained encoder, a separate mixed run can record indexed indirect draws between buffer, offset and state changes. It checks topology, device, bounds and borrowed identities before accepting each draw. Writable selectors stay on the ordinary path. The bridge flushes pending calls in order before another host service or a thread switch. Each call still describes one Metal draw. Tightly packed runs can use one head and a count up to the next state change or batch boundary. `compactIndirectRecordsSaved` counts records omitted from the host transfer. The [backend](SDK.md) can combine compatible adjacent ranges or emit the scalar commands. Irregular offsets and older backends retain ordinary record packing. `batchedIndirectDraws` counts calls that took this route, including them in `nativeObjCCalls`. The [ARM64 tests](../tests/guest_render.py) compare command bytes, resource references, metadata and errors without a GPU.

For an active encoder, a checked send can start a run of up to 256 additional operations using immutable selectors. The bridge writes normalized command records and keeps separate operation codes and resource tokens. Both render and compute runs support command buffers with unretained references. Those commands remember the original resource identity without extending the guest lifetime. A potential last release drains the run. A recycled resource at the same address fails validation before submission. A bounded cache stores only operation names and counts for 256 recent layouts. Each run checks its resource ownership and reads current argument values. Compute runs support buffer and offset updates, pipelines, samplers, textures, direct and indirect grids, and validated barriers. A grid or resource list is read synchronously at the call site. Inline arguments up to 4 KiB are copied in checked chunks while the send is active. An invalid read leaves the failing send for ordinary dispatch. Resource lists longer than 32 take the ordinary path. Render runs cover checked bindings and unbinds, pipelines, depth and stencil state, viewport and scissor snapshots and visibility result mode. A checked pipeline supplies its topology for later indexed draws. An enabled visibility query needs an aligned offset with eight bytes left in the pass buffer. The bridge keeps separate binding state for object and mesh stages. Mesh draws remain unsupported. After a checked render-pass attachment lookup, a separate run can handle up to 32 repeated getters and scalar setters on that attachment. A writable selector or guest override prevents capture. A miss, callback or thread switch drains queued commands in order. `batchedComputeBindings`, `batchedComputeDispatches`, `batchedComputeBarriers`, `batchedRenderBindings`, `batchedRenderStates` and `batchedAttachmentCalls` are disjoint counts. Each contributes to `nativeObjCCalls`.

The two Swift Hasher functions taking a seed and an integer (with or without a byte count) use the same Windows Swift runtime as the ordinary import path. After the first checked call, the bridge forwards the two or three integer registers directly. Byte counts above eight fall back to validation. The buffer overload and object references stay on the checked path. The optional [microbenchmark](../tests/guest_gate.py) compares the final CPU state after 30,000 chained calls of each form when the Swift runtime is available.

The execution report includes the helper DLL digest in `nativeImportsSha256` when enabled. Each process reports `nativeImports`, `nativeMathCalls`, `nativeAllocatorCalls`, `nativeObjCCalls` and `nativeSwiftCalls`. These counters track calls that used the helper. The synthetic loops compare the final integer, SIMD, control and status registers with the normal import path, including the launcher's reusable register batch. The Swift loop checks the retained count and return value. The Objective-C loop uses an eight-register sum in place of a method body. Its timings measure call overhead. They cannot predict a full workload's speed or establish parity with Apple's math library.

```powershell
python -B tests/guest_gate.py --count 30000 --repeat 3
python -B tests/guest_render.py
python -B tests/guest_scheduler.py
python -B tests/launcher.py
python -I -B tests/guest_bundle.py --gpu 4060 --native-imports
```

Add `--native-imports` to `congeal.cmd run` before the guest path or to the `tests/geekbench.py` harness to try it on a trusted executable.

The general launcher implements short byte scans (`strlen`, `memchr`, `strcmp`, `strspn`, `strcspn`) and common decimal integer conversions as ARM64 helper routines. The scan loops use individual byte loads and can finish in the final byte of a mapped page. The length and comparison loops examine up to 256 bytes before falling back. `memchr` checks the length before reading memory and handles searches of up to 256 bytes inline. `strcmp` compares unsigned bytes including non-UTF-8 inputs. Longer scans, other bases and potential overflow go through the full guest service. Like the existing short copy and comparison helpers, a successful fast call does not generate a host service event.

The default engine is the separately installed Unicorn 2.1.4 wheel. On x86-64-v3 hosts, an optional local AArch64-only build can reduce guest CPU time. This build requires CMake, Ninja, MinGW-w64 GCC, Git for Windows with its Unix tools, curl, tar and Python. Keep the binaries on a compatible machine.

```powershell
.\tools\build-guest-engine.ps1 -Vectors
$env:LIBUNICORN_PATH = (Resolve-Path target/guest-engine/vectors).Path
python.exe -I -B tests/guest_bundle.py --gpu 4060
# Return to normal engine selection when done
Remove-Item Env:LIBUNICORN_PATH
```

To select the engine for one command, use `--engine target/guest-engine/vectors` with `doctor`, `run` or `tests/geekbench.py`. Only select a trusted directory. This loads native code into the host process. The option takes precedence over `LIBUNICORN_PATH`. The launcher checks the DLL that actually loaded against the selected directory. A missing or unloadable selection stops launch. Use `--progress 60` to see the engine digest at startup. The integration harness prints its first twelve hexadecimal digits. The full digest is saved in the report.

Omit `-Vectors` to build the pinned upstream sources unchanged into `target/guest-engine/bin`. Add `-ValidateOnly` to keep a new build isolated while another engine is in use. The optional vector variant uses x86 instructions for selected 128-bit ARM64 half-precision adds and multiplies, and 64-bit or 128-bit single-precision adds, subtracts, multiplies and fused multiply-adds or subtracts. It covers full vectors and selected indexed lanes. For two-lane arithmetic an indexed source can still select the top half of a register. Inactive lanes do not raise FP exceptions and the destination's high half is cleared.

The same build handles selected scalar FP32 comparisons, minima and maxima and exact conversions from small integers. The two- and four-lane FP32 comparison and min/max paths use integer ordering for normal values and zeros. They distinguish signed zeros for extrema and treat both zeros as equal for comparisons. Subnormal, infinite and NaN operands go through the original floating-point routines for each active lane.

After a byte or halfword load into a scalar SIMD register, an adjacent unscaled SCVTF or UCVTF to single precision can use an x86 conversion directly. The loaded value is an integer from 0 to 65,535, so every FPCR rounding mode gives the same exact result. Both instructions keep their program counters. The translator leaves load permissions, faults and writeback to the normal memory path. The [oracle](../tests/guest_engine.py) checks the entire range, including the upper register bits, guest flags, fault recovery and a debugger replacing the value between instructions.

The scalar SCVTF and UCVTF instructions with a W or X source and an FP16 destination also have an exact path. Unscaled integers of magnitude up to 2,048 convert through native FP32 and F16C. The original helper still handles every scaled input and larger magnitude, including overflow and rounding ties. Tests cover every integer in the exact range, high bits that distinguish W from X, the complete destination register and per-instruction guest status.

Unscaled SCVTF and UCVTF from a SIMD register use native conversion for integers of magnitude at most 2²⁴. These values are exact in FP32 under all four FPCR rounding modes. This applies to scalar, two-lane and four-lane inputs. Larger values and fixed-point conversions retain the original rounding and exception handling. The [engine test](../tests/guest_engine.py) covers both sides of the boundary, aliases and both clean and sticky guest flags.

When a scalar FP32 FMADD uses the preceding FMUL as its addend, the engine can handle both in a single helper. It keeps the rounded intermediate and both register writes. The fast path requires nearest-even rounding, the guest inexact flag already set, standard host FP controls and factors that are zero or have magnitude between 2^-36 and 2^60 inclusive. These limits exclude overflow and nonzero subnormal results even after cancellation. Other inputs go through the two original arithmetic operations in order. Dependencies on the product as a multiplier, single stepping and code hooks prevent grouping.

Unscaled scalar FCVT instructions converting FP32 to signed and unsigned 32-bit integers pass the explicit rounding mode to one helper. For normal inputs in range, it rounds the significand using integer operations and sets the sticky inexact flag when needed. Saturation, negative unsigned inputs and special values retain the original exception handling. The comparison harness checks all five rounding modes, the high half of the destination register, per-instruction FPSR values, FPCR-dependent rounding and a scaled conversion.

Scalar FRINTN, FRINTP, FRINTM, FRINTZ and FRINTA use integer operations to round normal FP32 inputs while suppressing the inexact flag. The tests cover ties with even and odd significands, adjacent representable values, both signs and subsequent FPCR-controlled FRINTI and FRINTX. Special values still use SoftFloat.

An eight-lane half-precision FMUL followed by an FADD using its result can share one helper. The product rounds to half before the addition. The two writes remain observable even when a destination aliases a source. With inexact and underflow already sticky, tiny products round in units of 2⁻²⁴. The tests check all 2,048 signed midpoints up to the smallest normal half, both result registers and the guest and host status flags. Other rounding modes, flush modes, special values and possible new exceptions use the per-instruction path.

Two adjacent four-lane indexed FMLA and FMLS instructions can share an eight-lane x86 operation. When four instructions use the same vector operand, the translator can also share its load and the status checks across both pairs. All instructions must pass the original decode and FP access checks in the same translation block. None can read or overwrite an earlier result in the group. All inputs and accumulators are read before the first write. Special inputs, tiny or overflowing results, nonstandard rounding or an unset guest inexact flag use the per-instruction path. Grouping is disabled during single stepping and code tracing. The [engine tests](../tests/guest_engine.py) also check overlapping registers, early exits, instruction limits and page boundaries.

Two adjacent groups of four indexed FP32 operations can share the same signed scalars. When the eight destinations are independent, the translator packs the two source vectors into opposite halves of AVX2 registers. The four broadcast multipliers share one range test. A conservative operand range (zero or magnitudes from 2^-60 to 2^60) keeps products and nonzero results normal and finite. The CPU engine uses the existing four-operation paths for values outside that range. Tests include a single exceptional value in each multiplier lane, mixed FMLA and FMLS, all seven instruction boundaries and interleaved reads or writes that prevent the optimization.

For FP32 distance calculations, an adjacent vector FADD or FSUB and an FMUL that squares its result can share a helper. The two operations retain separate rounding steps and both register writes. The translator keeps the original helper until it has decoded a matching square with the same lane count. The tests cover two and four lanes, instructions of different widths, an overwritten input, overlapping destinations, exception flags, hooks and page boundaries.

For a two-lane value, a scalar MOV extracting the high square and an FMADD accumulating the low product can extend the same calculation. The helper preserves the rounded high square, fuses only the guest's final multiply-add and checks both intermediate squares for exceptions. This form requires a distinct product register. The translator waits for each instruction's decode and FP access checks before extending the operation. Tests stop after each instruction and exercise code hooks, page boundaries, instruction counts, alternate lanes and a changed sign.

An indexed multiply-add can produce an exact zero with a zero multiplier and zero accumulator. The paired path accepts these lanes while products that could have rounded down to zero still use the individual helpers. For an accepted FP32 operation, the only possible new host exception flag is inexact. If it was already set, the helper avoids rewriting MXCSR. Rejected results restore the original control word before falling back.

The build compares registers, condition codes and FP status against the wheel in separate processes before installation. The tests exercise signed zeros, NaNs, subnormals, rounding modes, fused arithmetic and register aliasing. A [native check](../tests/guest_fp_host.c) tests all 64 combinations of host MXCSR exception flags around fourteen ARM64 instruction sequences with three input sets. These tests cannot prove equivalence for all programs. Only one guest CPU context executes at a time.

The optional build can cache writes to identity-mapped, readable and writable RAM owned by the engine. It excludes executable pages, host-provided memory, active memory snapshots, active data observers and custom TLB fill callbacks. A protection change invalidates cached translations. Installing a data observer also refreshes translated code on the next top-level entry. A hook added from inside an active guest callback may need a stop and restart before it can observe that block.

The little-endian ARM64 LDP and STP instructions with two Q registers use a 32-byte path on a plain, single-page translation. Flagged and split accesses use the normal MMU helpers in order. A fault on the second half of a register leaves that destination untouched. Register writeback waits for the complete instruction. The engine checks permissions on both pages of an unaligned read, and refreshes the mapping after a protection callback before retrying the access.

The [memory test](../tests/guest_memory.py) compares the two engines on offsets, writeback, fault state, device callbacks, memory observers and mixed-width accesses. A separate byte model checks registers, memory and guard bytes. The pinned wheel can miss a second-page read protection fault and omit part of a store on a successful permission retry. Those cases use the specified mapping and expected bytes as the reference. The local build also checks snapshot restoration, re-protection, late observer installation and rewritten instructions. To run just this suite, use `python -I -B tests/guest_memory.py target/guest-engine/vectors`.

The x86-64 build tests the Unicorn exit bit in generated code after memory operations. A pending request still follows the original unwind logic. The check remains a side effect in the translator so guest register state is available on a fault. The memory tests also stop at different scalar loads and stores, check the live flags, PC and post-indexed base register and then resume execution. These cases include a callback that explicitly redirects the PC.

The optional build can also emit the slice countdown directly in translated blocks. On x86-64, one memory decrement sets the flags for a conditional branch. The counter expiry path synchronizes the guest PC before entering the existing scheduler. The clock reads the host timer every 4,096 visits, as on the stock wheel. The per-block exit check still handles an explicit stop from a guest import. The `inlineSliceClock` field records whether the engine accepted this optimization. Ordinary block hooks keep their original callback path. The build tests compare the two paths on a short branch loop. Run `python.exe -B tests/guest_scheduler.py` with the selected engine to exercise exact preemption boundaries, dependent loads, context restoration and additional hooks.

The optional build recognizes SVC #0x81 only at aligned, registered import stubs. A successful allocation, reference update or encoder operation can return directly to the translated RET. The two instructions retain separate program counters and block boundaries. A miss uses the original exception machinery. `inlineImportCalls` counts eligible Objective-C calls already included in the bridge totals. It excludes allocation calls. Ordinary instruction observers, extra interrupt hooks, single stepping and explicit stops keep their original paths.

The optional vector engine also has a checked floating-point import callback. It receives only the low lanes of V0 and V1 by reference and X0 by value. It handles finite scalar math calls, signed 32-bit exponents for `ldexp` and `ldexpf`, and sine/cosine register pairs. Other register lanes remain intact. Exceptional inputs and unsupported host rounding modes follow the existing handlers. `inlineMathCalls` is included in `nativeMathCalls`. Older engine DLLs do not register this callback.

With resource tracking and native imports active, a checked unlock makes that address eligible for later uncontended acquisitions and releases. The optional engine and the cooperative scheduler share ownership. A waiter, condition variable, trylock or recursive acquisition consults that ownership and returns the slot to the scheduler. Hash collisions cannot evict a live owner. Pending graphics, pending autorelease work and a different owner send the call to the normal handlers. The engine checks the exact four bytes of an `os_unfair_lock` in ordinary aligned, writable guest memory. Memory observers and engines without this transfer operation keep the normal path.

The vector engine can serve `pthread_getspecific` and `pthread_setspecific` directly for live keys in the public range 256–767. It accesses the current thread's published guest table through the engine's checked word transfers. Key creation, deletion and destructors remain in the scheduler. A context switch changes the active table. Misses and unhandled memory hooks take the regular service path. The report counts these successful transfers in `inlinePthreadSpecificCalls`, separately from `inlineThreadLocalCalls` for Mach-O TLV descriptors. The [Unity input test](Unity-Metal.md) used this path 203,850 times in one run. Other workload counters varied across runs, so this count does not establish a speedup.

[`inlineFoundationLockCalls` and `inlineComputeLimitQueries`](ARM64-Parallel.md#foundation-locks) count checked Objective-C lock sends and compute pipeline limit reads on the parent. They are included once in `nativeObjCCalls`. `inlineAllocatorCalls` counts successful in-block operations on the private arena, including frees checked against [outstanding borrows](ARM64-Parallel.md#allocation-during-compute-encoding).

`inlineLockCalls` counts accelerated pthread mutex and unfair lock operations combined. `inlineUnfairLockCalls` is the subset that used four-byte memory access. Both are separate from `inlineImportCalls` and math totals. Run [the GoKart check](Godot-Metal.md) with `--require-fast-imports` to require both lock types and scalar math in a real game.

Two independent counts cover the current guest thread and pthread read/write locks. `inlineThreadIdentityCalls` includes `pthread_self` and `pthread_mach_thread_np` for the current thread only. The first call that needs a guest pthread allocation, foreign or stale handles, and null inputs still use the scheduler. `inlineRWLockCalls` counts uncontended acquire and release only. A checked initialization or final release without waiters publishes a free slot. Recursion, concurrent readers, a waiting writer and destruction all restore checked scheduler state. Active entries cannot be evicted on a hash collision. Both counters exclude mutex, unfair-lock and math calls. They apply to the canonical emulator. Speculative CPU workers stop before host calls.

The optional AArch64 build uses 65,536 jump cache slots per virtual CPU. Registered read-only text can use [tracked direct edges](ARM64-Parallel.md#fixed-branches) within one segment. Other fixed cross-page branches precompute the slot index at translation time. The source block holds only the index. For indirect jumps on the default 1 KiB page layout, the dispatcher folds the current instruction address into the same index and includes the live branch type when BTI is enabled. Both lookups check the full address, execution flags, trace state, cluster and invalidation flags before following a translated block. Misses, single stepping and other page layouts for indirect jumps keep the ordinary lookup.

A range passed to `ctl_remove_cache` can span adjacent guest code mappings with disjoint backing memory. The pinned wheel can keep stale instructions in the second mapping after a rewrite. The local build invalidates each mapped portion separately. The memory suite checks 120 results against the expected rewritten instructions with both allocation orders, 1 KiB and 4 KiB pages and both byte orders. It also compares 384 indirect jumps, calls and returns to two targets 64 MiB apart that share a cache slot.

### ARM64 dispatch measurements

The [paired test](../tests/guest_dispatch.py) runs small ARM64 loops in two isolated processes. Both use the same native bridge, ARM64 MAX CPU model, scheduler and Windows logical processor. Only one worker runs at a time. Four warmup pairs precede each measurement. The test alternates which build runs first, checks the return PC, register values and import counts, and reads thread cycles around the guest execution including translation. VM setup and explicit garbage collection are outside that interval.

The optional vector build resolves native import transfers against the current guest address map. Its fast path accepts a complete span inside one directly mapped, owned, read/write region. It rechecks permissions, region bounds and RAM backing on every call. The TLV test changes the descriptor offset, switches threads, changes page permissions and replaces the mapping at the same address. Read-only, executable and external mappings use the ordinary service.

Use `--cases tlv cosf pages-32 pages-512 pages-2048` to measure the thread-local accessor, a scalar math control and three working sets of 1 KiB guest pages. The TLV loop sums every returned address. The page loops validate both the running sum and the final value on every page. These cases are opt-in to preserve the original run time of the dispatch suite.

With 1.5 million operations per pair, the TLV medians were 59.48 and 57.10 host cycles per call. The updated engine used 3.91% fewer cycles by the paired median and won 19 of 20 pairs. The `cosf` control changed by −0.37% and the 32-page control by +0.08%. This measures one call path. It does not establish a game speedup. A separate experiment increasing the software TLB minimum to 4,096 entries improved the two larger page loops but slowed small loops and did not improve the active SwarmECS interval. The default sizing policy is unchanged.

In the first comparison, “Previous” denotes the engine from run 14 and “Current” the one from run 37. The next table covers the later branch lookup changes. Each of the two initial sessions used 20 pairs of about two million operations per case. The columns show median host cycles per operation and the median of the paired percentage changes. A negative change means fewer cycles.

| Guest loop | Previous | Current | Paired change | Faster pairs |
| --- | ---: | ---: | ---: | ---: |
| Local add and branch | 4.41 | 4.43 | +2.39% | 11/40 |
| Cross-page direct call | 31.72 | 18.09 | -43.24% | 40/40 |
| Indirect call via BLR | 33.33 | 22.49 | -32.50% | 40/40 |
| 96 alternating targets | 67.37 | 28.73 | -57.91% | 40/40 |
| 128 targets 64 KiB apart | 189.37 | 29.32 | -84.80% | 40/40 |
| Load and branch trampoline | 48.31 | 29.51 | -38.71% | 40/40 |
| Objective-C release of nil | 156.17 | 50.75 | -67.54% | 40/40 |

The local loop gave inconsistent results. With ten million iterations, two separate 40-pair sessions gave -0.98% and -0.96% on two different logical processors. Reversing the engine arguments on the first processor gave +0.03%. The strided targets deliberately stress jump cache collisions. The savings from those synthetic patterns cannot be applied directly to the benchmark score.

A second comparison used the engine from run 83 as the reference and the one from run 84 as the candidate. Both already had the larger jump cache and the inline import path. This test used 40 pairs of approximately three million operations each with the same bridge on both sides.

| Guest loop | Reference cycles | Candidate cycles | Paired change | Faster pairs |
| --- | ---: | ---: | ---: | ---: |
| Local add and branch | 3.34 | 3.35 | +0.45% | 15/40 |
| Cross-page direct call | 15.46 | 14.61 | -4.35% | 38/40 |
| Indirect call via BLR | 18.51 | 16.97 | -8.50% | 40/40 |
| 96 alternating targets | 23.48 | 21.19 | -9.80% | 39/40 |
| 128 targets 64 KiB apart | 24.67 | 22.38 | -8.55% | 39/40 |
| Load and branch trampoline | 25.02 | 23.82 | -5.47% | 39/40 |
| Objective-C release of nil | 42.29 | 41.52 | -1.46% | 38/40 |

Another 40 pairs on a different logical processor used a reference that already had the range invalidation fix. The paired changes were -7.18% on the indirect call, -11.71% on the rotating targets, -9.34% on the strided targets and +0.51% on the local loop. The guest does not explicitly invalidate translated code in the timed loops.

After building the [optional engine](../tools/build-guest-engine.ps1), choose trusted DLL directories. For the previous build use a separate checkout of `4b76305`. Omitting `--reference` selects the pinned Unicorn wheel. Without `--core` the probe selects an available high-performance processor under the current process policy. Use `--json` to inspect individual pairs and engine digests.

```powershell
python -I -B tests/guest_dispatch.py target/guest-engine/vectors --reference $previousEngine --pairs 20 --iterations 2000000
```

### ARM64 submission measurements

The [submission test](../tests/guest_submission.py) first compared the checked Python bridge with the opt-in native bridge at `1a6ac84` under the same ARM64 engine. Each row uses real ARM64 Objective-C messages in a synthetic guest. After four warmups, 12 pairs alternate which path runs first on one logical processor. Times include writing and translating the tiny loop, executing the sends, retaining resources and packing commands. They exclude VM construction, device work, verification and explicit garbage collection.

| Message sequence | Sends | Logical records | Native records packed | Python cycles/send | Native cycles/send | Paired change |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Attachment getters and setters | 1152 | 0 | 0 | 25837.5 | 6345.4 | -75.63% |
| Raster state | 1152 | 1152 | 1152 | 28958.9 | 4501.5 | -84.46% |
| Render stage bindings | 1152 | 864 | 864 | 31799.9 | 5096.6 | -84.06% |
| Compute bindings, dispatches and barriers | 1152 | 1152 | 1152 | 36361.8 | 4882.4 | -86.45% |
| Dense indexed indirect draws | 4175 | 4175 | 3 | 33545.6 | 553.8 | -98.36% |

The attachment case updates descriptor state. Inactive stages retain bindings without emitting commands. For the dense run the test expands the three packed records independently and compares all 4,175 command records byte for byte. Every case checks the return PC, counts, resource holds, selectors, final state and message history. These short loops emphasize repeated messages. The [full application](#matched-full-builds) also performs scene work, changes state, waits on GPU commands and validates every frame. Its earlier build already used a native bridge.

A second experiment compared two **native** bridges in separate processes. The reference was `57a6570` and the candidate was `4729847`. Both used the same final ARM64 engine, HighQoS and test fixtures. Each process ran on the same pinned logical processor as its peer. After four warmup pairs per case, the test recorded 32 interleaved pairs on processor 4 and repeated the experiment on processor 10. The columns show median host cycles per ARM64 message and the median percentage change within pairs. Wins count pairs in which the candidate used fewer cycles.

| Message sequence | CPU 4 before | After | Change | Wins | CPU 10 before | After | Change | Wins |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Attachment access | 5596.8 | 5518.4 | -1.22% | 23/32 | 5778.8 | 5767.1 | -0.11% | 16/32 |
| Raster state | 3863.7 | 3184.4 | -18.08% | 32/32 | 3983.2 | 3224.7 | -19.29% | 32/32 |
| Render stage bindings | 4540.1 | 3726.0 | -17.04% | 32/32 | 4502.1 | 3619.4 | -20.45% | 32/32 |
| Compute, dispatches and barriers | 4386.3 | 3500.7 | -20.52% | 32/32 | 4905.3 | 3841.4 | -21.25% | 31/32 |
| Bindings and draws | 7280.4 | 6984.2 | -3.70% | 29/32 | 7614.0 | 7398.4 | -3.17% | 24/32 |
| Dense indexed indirect draws | 486.1 | 478.4 | -1.82% | 23/32 | 498.7 | 482.1 | -2.22% | 22/32 |

The mixed case repeats 24 bindings and four indexed draws 40 times, producing 880 logical records from 1,120 sends. It breaks up long runs, reducing the opportunity to amortize work across messages. Attachment access and already compact indirect draws showed little change. An independent 12-pair comparison against Python produced the same command digests, logical counts and native record counts across all six cases. The [application measurements](#compact-encoder-and-indirect-branches) include the rest of the frame.

For the second command, set `$previousCheckout` to a separate, trusted checkout prepared at `57a6570` with its runtime dependencies. Both test workers load their own native helpers and require an identical `guest_compares.py` bootstrap. Select a local build of the final engine for both processes.

```powershell
python -I -B tests/guest_submission.py target/guest-engine/vectors --pairs 12 --json
python -I -B tests/guest_submission.py target/guest-engine/vectors --reference $previousCheckout --core 4 --pairs 32 --json
```

## Command timing

In the graphics observer, subtract the corresponding `firstFrame…` values from the measured counters and divide by `scenePresents - 1` for the interval after first presentation. `hostThreadNanoseconds` measures thread CPU time. Packing, recording, commit, wait, drawable readback and scene validation are wall-clock intervals. The device timestamps and host intervals can overlap. Do not add them together. A completed drawable copy may reuse a staging buffer of the same size up to 16 MiB on the same device. Each frame still returns independent bytes.

The bridge tracks [command-buffer groups](https://developer.apple.com/documentation/metal/mtlcommandbuffer/pushdebuggroup%28_%3A%29) separately from [encoder groups](https://developer.apple.com/documentation/metal/mtlcommandencoder/pushdebuggroup%28_%3A%29) and accepts encoder signposts. It checks nesting up to 256 levels and reports counts and peak depth. The marker strings stay out of the diagnostic report. The bridge does not forward them to Vulkan debugging tools.

An ARM64 guest can query the [originating queue](https://developer.apple.com/documentation/metal/mtlcommandbuffer/commandqueue) and device after completion. A queue keeps its device alive, an ordinary command buffer owns its queue and an encoder owns its command buffer. The bridge retains encoded resources through synchronous execution. Dropping an uncommitted command buffer releases those resources and disposes captured blocks without running scheduled or completion handlers. The report counts pending command buffers in `activeCommandBuffers` and live copies of all guest blocks in `liveBlockCopies`. The latter includes blocks unrelated to Metal.

The C++ frontend and ARM64 bridge expose [kernelStartTime](https://developer.apple.com/documentation/metal/mtlcommandbuffer/kernelstarttime), [kernelEndTime](https://developer.apple.com/documentation/metal/mtlcommandbuffer/kernelendtime), [GPUStartTime](https://developer.apple.com/documentation/metal/mtlcommandbuffer/gpustarttime) and [GPUEndTime](https://developer.apple.com/documentation/metal/mtlcommandbuffer/gpuendtime) in seconds on the host performance clock. The kernel pair measures host scheduling. The GPU pair becomes available on completion. Each pair remains zero until available. The runtime maps device ticks onto the host clock and may estimate the offset from completion when calibrated timestamps are unavailable.

The ARM64 bridge still commits synchronously. A command split into multiple Vulkan batches reports the earliest start and latest end, including gaps. An unavailable batch makes the corresponding pair zero. The per-batch sums in the JSON diagnostic exclude those gaps. The [ARM64 compute test](../tests/guest_compute.m) and [C++ indirect draw test](../tests/indirect.cpp) both check timestamps before commit, on completion and after waiting.

## GPU design and scope

The [NVMTL architecture notes](https://github.com/nullmoth/nvidia-macos-driver/blob/main/docs/HOW-IT-WORKS.md) describe a Metal driver plug-in, an AIR translator and a Vulkan implementation on macOS. Congeal uses its own user-mode bridge and the installed Windows Vulkan driver. No NVMTL code, kernel extensions or driver installation are involved.

The Metal device advertises a limited set of capabilities. Metal Performance Shaders and guest OpenCL are unavailable. Reflection and function constants use the same AIR descriptors as pipeline creation. Managed buffers keep a GPU-local allocation and a CPU-visible staging allocation. The bridge merges overlapping modified ranges at commit, preserves disjoint ranges and places readbacks at the recorded synchronization point. Long compute-only batches can be divided at encoder boundaries. Each encoder, dispatch grid and command order stays intact. A large individual encoder can still exceed a driver's time budget.

The specialized [GravityMark](../GRAVITYMARK.md) and [Pebble](../pebble-lab/ARM64.md) harnesses retain their own validation and presentation logic. The optional [delegate loop](#single-view-appkit-applications) covers one active Metal view with offscreen capture or a Win32 preview. See [third-party notices](../THIRD_PARTY.md) for component terms.
