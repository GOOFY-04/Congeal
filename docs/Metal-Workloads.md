# Geekbench Metal workload measurements

The original ARM64 macOS workers ran on a GeForce RTX 4060 Laptop GPU through Congeal on Windows. Both runs reached result handling, covering 11 of 11 workloads in 7.1.2 and 8 of 8 in 6.7.1. Each process returned 255 after one denied network request. Neither run produced a score. No results were uploaded.

The verifier checked executable and runtime hashes, workload order, dispatch geometry, timing and the offline outcome. The workloads produced zero pipeline creation failures and zero MSL version fallbacks. The 7.1.2 worker used the opt-in linear texture storage inheritance path once. These checks establish execution coverage. A separate [comparison of readback values](Launcher.md#paired-vector-rows-on-712) found differences on some workloads, so numerical parity remains open.

Elapsed intervals are measured between the application's workload messages. They include guest CPU work, waits and scheduled sleeps. The complete process time also includes startup and result handling. GPU time is the sum of timestamp intervals for submitted batches. The invocation count sums direct grid dimensions across dispatches. Adaptive repetition counts can change from run to run.

## Geekbench 7.1.2

The worker issued **347,303 dispatches**. It created 6,881 compute pipelines. The runtime accepted all 1,370 MSL 2.3 requests and copied 19,320,229,320 bytes of managed buffer data back to the guest.

The full process took 1,041.656 s. Vulkan timestamps totaled 46.352646 s across 23,617 batches.

| Workload | Dispatches | Direct invocations | Elapsed (s) | GPU (s) |
| --- | ---: | ---: | ---: | ---: |
| Background Blur | 39,020 | 10,596,908,714 | 91.328 | 4.253932 |
| Face Tracking | 54,370 | 42,168,059,351 | 85.235 | 6.925953 |
| Super Resolution | 151,866 | 45,380,663,606 | 194.797 | 15.798731 |
| Horizon Detection | 3,043 | 61,499,487,483 | 25.437 | 2.503266 |
| Photo Filter | 3,441 | 34,183,364,986 | 50.063 | 3.536629 |
| Video Filter | 2,321 | 3,117,097,842 | 50.734 | 1.860935 |
| RAW | 3,706 | 37,003,438,426 | 20.937 | 2.681103 |
| Feature Matching | 11,347 | 43,716,128,967 | 67.969 | 2.696320 |
| Path Tracer | 1,876 | 2,652,504,526 | 29.750 | 1.488534 |
| Particle Physics | 21,444 | 11,624,513,578 | 234.563 | 2.073047 |
| Fluid Simulation | 54,869 | 68,354,736,212 | 178.531 | 2.534195 |

ARM64 worker SHA-256 `a49fedbe51c3ed977366bd1c871f1f74863dbb99b88fa3f3c6e4b7da73f45f86`.

## Geekbench 6.7.1

The worker issued **34,550 dispatches**. It created 3,362 compute pipelines. The runtime accepted all 896 MSL 2.3 requests and copied 4,535,078,080 bytes of managed buffer data back to the guest.

The full process took 161.062 s. Vulkan timestamps totaled 13.206658 s across 10,946 batches.

| Workload | Dispatches | Direct invocations | Elapsed (s) | GPU (s) |
| --- | ---: | ---: | ---: | ---: |
| Background Blur | 8,246 | 4,596,570,742 | 12.578 | 1.310127 |
| Face Detection | 8,594 | 12,459,567,699 | 17.938 | 1.522649 |
| Horizon Detection | 3,043 | 61,489,659,643 | 26.766 | 2.824346 |
| Edge Detection | 1,981 | 46,703,155,221 | 13.656 | 1.940545 |
| Gaussian Blur | 682 | 15,251,558,442 | 24.125 | 2.386130 |
| Feature Matching | 6,399 | 11,192,183,951 | 33.594 | 1.469206 |
| Stereo Matching | 863 | 151,563,583 | 12.250 | 0.489023 |
| Particle Physics | 4,742 | 4,763,156,522 | 8.796 | 1.264632 |

ARM64 worker SHA-256 `eadf81b27b00db097785f798b25019a0529d86b4521217f3141d59970be1e9be`.

## Reproduction

Use your own copy of the corresponding macOS application. Follow the [launcher setup](Launcher.md#geekbench-metal) for the engine, native bridge, Metal tools, Vulkan backend and private caches. In PowerShell, set `$app`, `$engine` (the engine directory), `$backend` and `$bridge` to those local inputs. Use a different output path for each run.

```powershell
$report = 'target/metal-workload.json'
python.exe -I -B tests/geekbench.py $app --engine $engine --backend $backend --gpu 4060 --benchmark --native-imports --inherit-linear-storage --digest-readbacks --digest-transfers --grid-runs --compute-cache-size 128 --prefer-performance-cores --high-qos --timeout 36000 --progress 60 --save $report
python.exe -I -B tests/verify_geekbench.py $app $report --engine (Join-Path $engine 'unicorn.dll') --backend $backend --native-bridge $bridge --timings --geometry
```

Both runs used a macOS 13.0 guest profile. The build fingerprints below identify the measured binaries. Rebuilding after a source change can produce different digests.

| Component | SHA-256 |
| --- | --- |
| ARM64 engine | `391a17022b699b2bf5892f6667a6d55ec334bdd1c8f2ac48e93aee66419163fc` |
| Native import bridge | `32b93ed87599e7e8461ead06bd4d58ba52803968af7ccbcb97543b06539c864c` |
| Vulkan backend | `b26b950eaae53e8f9721c15334c3965f40a9992fff54a4a9ab9f5fba0a7c4dfa` |
