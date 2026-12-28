# GoKart on the ARM64 launcher

The [GoKart 0.0.4 macOS release](https://github.com/AgentiLoop/GoKart/releases/tag/v0.0.4) uses Godot 4.7.2. Its universal executable includes an ARM64 slice. The launcher ran that slice and the original PCK on Windows. The game selected **Metal 2.3, Forward Mobile**. The Vulkan backend ran on a GeForce RTX 4060 Laptop GPU.

No game source build, executable patch or resource replacement was involved. [The verifier](../tests/verify_godot.py) checks all 30 files against the original ZIP and verifies the guest ARM64 image, the preloaded framework, submitted work and selected drawable hashes. Only acquire the release from a trusted source. The launcher runs trusted programs and provides no security isolation.

## Reproduction

Complete [launcher setup](Launcher.md#setup) including the C++ runtime. Build the [optional vector engine](Launcher.md#optional-cpu-acceleration) on a compatible machine. The test was run with Windows Metal Developer Tools 1.2 and local compiler caches. Put `GoKart-0.0.4-macos-universal.zip` in `target/godot` and extract the original `GoKart.app` alongside it. Use fresh output names.

```powershell
.\tools\build-guest-engine.ps1 -Vectors
cargo +stable-x86_64-pc-windows-gnu build --release --locked --features multi-draw,grid-2d --target-dir target/multi-draw
$root = 'target/godot'
$run = "$root/race"
$dll = 'target/multi-draw/release/reverse_molten.dll'
$opts = @(
  '--entry', 'MacOS/GoKart', '--gpu', '4060', '--backend', $dll,
  '--engine', 'target/guest-engine/vectors', '--native-imports', '--guest-macos', '14.0',
  '--timeout', '2700', '--progress', '30', '--high-qos', '--prefer-performance-cores',
  '--experimental-family', '4', '--godot-shader-cache', "$root/variants",
  '--buffer-mib', '4096', '--buffer-handles', '16384', '--texture-handles', '16384',
  '--preload-framework', 'Frameworks/libwebrtc_native.macos.template_release.universal.framework',
  '--key-tap', '2:return', '--key-tap', '4:return', '--key-tap', '6:return', '--key-tap', '27-55:up',
  '--capture-frames', "$run-frames", '--report', "$run.json"
)
foreach ($frame in 1,2,4,6,9,20,30,36,44,50,55,59) {
  $opts += @('--capture-at', "$frame")
}
$guest = @(
  '--rendering-driver', 'metal', '--rendering-method', 'mobile', '--audio-driver', 'Dummy',
  '--disable-crash-handler', '--single-threaded-scene', '--quit-after', '58',
  '--verbose', '--accessibility-driver', 'dummy', '--render-thread', 'safe'
)
python -I -B -u congeal.py run @opts --swapchain "$root/GoKart.app" -- @guest
if ($LASTEXITCODE) { throw 'Guest run failed' }
python -I -B tests/verify_godot.py "$root/GoKart-0.0.4-macos-universal.zip" "$root/GoKart.app" `
  "$run.json" "$run-frames" "$run-frames/frame-000059.png" $dll
```

The game produced one splash presentation in addition to 58 main-loop iterations. Three Return taps reached the title, track selection and race. The Up key was held from presentations 27 to 55. Frame 30 showed the start signal. Frame 59 showed the karts entering a bend. These are guest NSEvent messages delivered to the responder. The capture set is keyed by presentation count. Rendering and simulation timing vary.

For an offscreen run replace `--swapchain` with `--frame "$run.png"` and use `"$run.png"` as the final image argument to the verifier. For live keyboard input remove all four `--key-tap` options. The window passes key events through the Core Foundation main loop. Scripted runs ignore host typing. The verifier expects the scripted sequence.

## Results

| Run | Wall time (s) | Vulkan time (s) | Draws | Compute dispatches | Drawable readbacks |
| --- | ---: | ---: | ---: | ---: | ---: |
| Offscreen, empty guest variant cache | 422.250 | 1.289 | 99,680 | 1,260 | 59 |
| Offscreen, 55 guest variants loaded, validation enabled | 294.297 | 1.373 | 99,732 | 1,260 | 59 |
| Vulkan window, 55 guest variants loaded, validation enabled | 318.219 | 1.375 | 99,763 | 1,260 | 12 |

All three runs exited with code 0, delivered eight input events, produced 59 distinct presentation numbers and passed the twelve-image check. The window showed 1,280 × 720 drawables via an Immediate swapchain. The two validation runs logged no Vulkan validation or synchronization errors. All runs initialized 3,145 constructors, accepted 454 of 454 MSL 2.3 requests, created 64 compute pipelines and submitted 168 timed batches. They reported zero version fallbacks and zero pipeline creation failures. Peak live buffer count was 5,849, with 102,482,944 bytes of buffer storage.

The wall times include startup, compilation, guest CPU work, validation where enabled and some concurrent testing. They cannot isolate cache or display speedups. The Vulkan intervals exclude most of that work. The title and first race scene can take minutes to load. The window may temporarily stop responding while a long host call prepares a pipeline. This is a bounded compatibility run, well below real-time play speed.

## ARM64 import performance

Four offscreen runs used one Vulkan backend, 55 preloaded guest variants, the same input schedule, block profiling and host-side timestamps at presentation. The intervals include time spent in the observer and saving earlier images. The end-to-end column includes launch and shutdown. The CPU and GPU can overlap.

| Optional engine and bridge | End to end (s) | Frames 4–5 (s) | Frames 30–59 (s) | Observed FPS, 30–59 | Draws |
| --- | ---: | ---: | ---: | ---: | ---: |
| Baseline | 229.797 | 107.266 | 27.532 | 1.05 | 99,682 |
| Scalar and mixed-register math | 161.312 | 51.706 | 26.423 | 1.10 | 99,740 |
| Plus pthread mutexes | 143.734 | 52.098 | 25.478 | 1.14 | 99,689 |
| Plus checked four-byte lock operations | 129.687 | 57.153 | 12.036 | 2.41 | 99,706 |

The last run handled 26,284,741 math imports and 4,635,018 lock operations in translated code, including 1,733,816 unfair lock operations. In the baseline, 4,103,905 calls to `ldexpf` occurred between frames 4 and 5. This helps explain why the largest math improvement occurred there. The observations cover one run per configuration, with differences in clock speed, simulation and work submitted. They do not measure the isolated cost of each import.

### Launcher confirmation

The following runs used the current Vulkan backend and the ordinary launcher without block profiling or validation layers. The first started with an empty guest variant cache. The second loaded the 55 saved variants. Both had warm host compiler caches. Use `--require-fast-imports` on the verifier above to require scalar math and both lock paths. Capture records include `elapsedSeconds` so the verifier can report 29 intervals between frames 30 and 59.

| Output | End to end (s) | Frame 6 (s) | Frames 30–59 (s) | Observed FPS, 30–59 | Draws | Dispatches | Readbacks |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Offscreen | 348.203 | 309.844 | 14.000 | 2.07 | 99,699 | 1,268 | 59 |
| Immediate swapchain | 123.828 | 85.907 | 11.906 | 2.44 | 99,742 | 1,284 | 12 |

Both runs reached frame 59 and exited with code 0. Each accepted 454 library requests with no version fallbacks or pipeline failures. The 12 captured images passed their per-run integrity and scene-change checks. The swapchain run recorded 0.896 s of Vulkan work. Startup and guest CPU time still dominate. Comparing these two runs alone cannot isolate cache savings from presentation overhead.

## Limits

- The opt-in Apple4 profile selects a tested subset of shader features after Vulkan capability checks. The engine can describe the device as Apple or integrated. Vulkan selects the actual GPU. This profile is not an Apple GPU certification.
- The WebRTC framework is bundled with the app. Its preload allows the guest extension to initialize. Guest networking remains disabled. Multiplayer, sound, mouse input, save persistence and a complete race were not verified.
- The engine reported RGBFloat conversion to RGBAFloat. At shutdown it reported two leaked Node3D instances, two errors querying their paths after removal from the scene tree, and 11 unclaimed StringName values. These warnings also occurred offscreen. Several hundred imports remain unbound on unexercised paths.
- These results cover one release, renderer, profile and sequence. Other Godot projects may use different frameworks, rendering features, plug-ins or inputs.
