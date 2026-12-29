# ARM64 game engine probes

Both probes run the developers' release binaries through the [Windows launcher](Launcher.md). No game source is rebuilt. The tests use a local RTX 4060 Laptop GPU, the vector engine, an explicit Mac graphics profile, two guest CPUs and the normal serial guest scheduler. A guest thread count is not a count of simultaneous host workers.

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

[Director's Cut v1.0.0](https://github.com/jamieweavis/directors-cut/releases/tag/v1.0.0) ships a thin ARM64 application with a 5.9.0 bundle version. The launcher loads six libraries, runs all 12,706 initializers, enters the real game thread and reaches engine pre-initialization, package discovery and localization. The UE5 probe is incomplete. The harness returns status 2 for a game-thread-only result and does not count this as playable or rendered.

The guest requests a 77 GiB anonymous reservation. The opt-in `--reserve-gib 128` address budget handles non-executable MAP_NORESERVE regions on first touch. Backing pages are charged to the separate mapping budget. Large NSThread stacks have their own address range and retain the total 512 MiB guest thread stack cap. File handles, pipes, local locks and notifications remain guest-local. The bridge cannot validate Apple code signing or run an external macOS utility.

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
