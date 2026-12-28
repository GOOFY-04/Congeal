# Unity players on Windows x64

These tests run published macOS applications on a local NVIDIA GeForce RTX 4060 Laptop GPU. The launcher selects the ARM64 Mach-O slice, preloads the bundled Mono libraries and lets Mono generate ARM64 instructions in guest memory. Congeal translates those instructions and the Unity player, handles selected Darwin and Cocoa calls, and executes Metal work through Vulkan. Use trusted software only. This is an experimental compatibility layer without security isolation.

## SwarmECS Sandbox v0.4.0

The [universal release](https://github.com/futuredo/swarm-ecs-sandbox/releases/tag/v0.4.0) uses Unity 6000.3.9f1. The two tests ran the 10,000-agent scene at 960 × 540. Both passed the player's deterministic twin-world probe. All 18 Metal library requests succeeded in each run with no language version fallback or pipeline failure. Neither run issued compute dispatches.

| Test | Presentations | Vulkan submissions | Draws | Timed GPU work | Wall time | End condition |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| `swarm` | 120 | 300 | 1,853 | 109.69 ms | 166.27 s | Frame limit |
| `swarm-exit` | 122 | 290 | 1,213 | 61.39 ms | 162.81 s | Guest exit 0 |

### What passed

* **Keyboard input.** The launcher sends Space, 2 and Space as six key events. The test checks the highlighted Overview and Navigation tabs, the pause label and motion in a fixed 182 × 119 region. It counts pixels where at least one RGB channel changed by more than 20. The region changed by 3,417 pixels before pause, zero during pause, zero after the view switch while paused, and 3,712 after resume.
* **Readback and exit.** The player's [built-in capture mode](https://github.com/futuredo/swarm-ecs-sandbox/blob/v0.4.0/Assets/SwarmSandbox/Runtime/SwarmAutomatedCapture.cs) synchronized 2,073,600 bytes and wrote a PNG to the guest filesystem. After the application exited normally, the harness decoded that PNG and compared all 518,400 RGB pixels with the last four independently captured drawables. Presentation 121 matched exactly. The check allows a different matching frame within that range on another run.

The active simulation ran slowly. Frames 102 to 105 took 16.78 seconds (about 0.18 FPS). Other development work ran concurrently. GPU time sums timed batches and excludes CPU translation and other host work. The timings are individual observations. Audio initialization failed and Unity decompressed unsupported texture formats in software. Networking, live mouse interaction and other Unity releases are outside these checks.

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
```

Each run retains its report, launcher log and sampled frames. The exit test also writes `swarm.png`. Repeat a command with `--verify-only` to check saved results. The interactive test uses a fixed input schedule. A slow startup can miss that schedule and will fail the visual checks.
