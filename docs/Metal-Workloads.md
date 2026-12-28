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

## Regression after the game and inference changes

Both workload suites were run again after the command queue, file mapping, AppKit and graphics changes. The verifier checked the original application images and the new runtime binaries, all workload boundaries, command geometry and GPU timing coverage. Both runs reached results offline. The network request was denied in each case, with exit status 255. Neither produced an official score.

| Release | Completed | Wall seconds | Dispatches | MSL 2.3 libraries | Timed batches | GPU seconds | Matching readbacks vs first run |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 6.7.1 | 8/8 | 154.938 | 34,550 | 896/896 | 10,926 | 12.022023 | 560/660 |
| 7.1.2 | 11/11 | 998.234 | 347,303 | 1,370/1,370 | 23,437 | 50.171652 | 1,580/1,640 |

The strict cumulative byte comparison failed on both versions. The rightmost column pairs individual readback ranges in order within a workload. All range counts, offsets and lengths aligned. Horizon Detection differed on 40 of 60 readbacks in both versions. Feature Matching differed on 60 of 440 in 6.7.1. Particle Physics differed on 20 of 20 in 7.1.2. Some intervals had different launch geometry, uploads or specialization constants, and others had no fresh upload or dispatch before the readback. The trace alone cannot attribute the differences to a specific GPU operation. No claim of numerical equivalence to native Metal follows from completing the workload lists.

The second runs used the same ARM64 engine, native import bridge `49c9731a24c738c8d49453f4ea4d269d84d80c28f919615c2cc487abf0a6bbd7` and Vulkan backend `1516947e5f1d888c94d1570b582b70ff5117b4feaf6b5cdb10ac4a85cf0f57d1`. Other tests ran concurrently during parts of the second 7.1.2 run. Compare these as compatibility runs only.

### Matching feature records across buffers

A third offline run of each release repeated 20 submissions for each of three workloads, 120 replays in all. These [aggregate results](Replay-Regression.json) use the second run's backend and bridge. Both launches enabled linear storage inheritance. The 6.7.1 run used zero linear textures and no overrides. The 7.1.2 run used one override. The guests reached results after 34,550 and 347,183 dispatches respectively.

| Version | Workload | Replayed dispatches | Identical submissions | Identical buffers | Identical readbacks | Oversized differences |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| 6.7.1 | Horizon Detection | 200 | 0/20 | 240/260 | 20/40 | 0 |
| 6.7.1 | Feature Matching | 2,580 | 0/20 | 860/1,000 | 380/440 | 20 |
| 6.7.1 | Particle Physics | 4,000 | 20/20 | 80/80 | 20/20 | 0 |
| 7.1.2 | Horizon Detection | 200 | 0/20 | 240/260 | 20/40 | 0 |
| 7.1.2 | Feature Matching | 5,980 | 0/20 | 1,200/1,240 | 100/100 | 40 |
| 7.1.2 | Particle Physics | 20,000 | 20/20 | 80/80 | 20/20 | 0 |

The final column counts changed buffers too large to capture in full. All observed differences fit in the recorded prefixes. The [record comparison](Launcher.md#matching-feature-records-across-buffers) also tested whether the raw differences changed the associations inferred from the buffers.

| Version | Matched coordinate prefix | Unmatched coordinates | Matched candidate prefix | Unmatched candidates | Selected features |
| --- | ---: | ---: | ---: | ---: | ---: |
| 6.7.1 | 2,535 | 244–322 | 746 | 401–507 | 242 |
| 7.1.2 | 2,108 | 335–464 | 390 | 772–868 | 242 |

- Horizon Detection produced 34 and 29 active 12-byte records respectively. The counts, active records including multiplicities and inactive tails matched within every pair. This comparison excludes a separate image readback.
- Feature Matching preserved all 637 and 170 resolved pairs respectively, including feature and descriptor associations. Some scratch records remained unmatched. The inferred layouts do not establish equivalence of all buffer contents.
- Particle Physics used groups of 128 threads for both releases and every replay was byte-identical. Across the three full 7.1.2 runs the widths were 128, 64 and 128. The two 128-wide runs agreed on all 20 equal-input comparisons. The 64-wide run also changed bindings, constants and launch geometry, so the difference cannot be attributed to width alone.

Reproduce with the [prefix capture procedure](Launcher.md#matching-feature-records-across-buffers) and enable `--inherit-linear-storage` on **both** versions. Run `python -I -B tests/prefix_summary.py` to verify both aggregate tables without access to the application or private captures. The private verifier also accepts `--prefixes` together with `--check-published` for the exact runs.

### Full runs with the updated ARM64 engine

The current import bridge, vector engine and SIMD-capable Vulkan backend ran both full suites on Windows. The experimental Metal family profile was off. Both suites reached the results handler, attempted a network request, then exited with 255 in offline mode. The original score fields were empty. Every timed batch returned a GPU timestamp. The counts below exclude the earlier replay runs.

| Release | Workloads | Wall seconds | Dispatches | MSL 2.3 libraries | Timed batches | GPU seconds | Matching readbacks vs first run |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 6.7.1 | 8/8 | 170.688 | 34,550 | 896/896 | 10,826 | 11.772237 | 540/660 |
| 7.1.2 | 11/11 | 1,056.968 | 347,303 | 1,370/1,370 | 23,937 | 43.744745 | 1,580/1,640 |

The comparison uses the first measurements on this page. Each readback matched the corresponding offset and size. Both releases differed in 40 Horizon Detection and 20 Particle Physics buffers. Version 6.7.1 also differed in 60 Feature Matching buffers. In each version, 20 of the differences followed an interval containing only synchronization. The remaining differences followed changes in recorded uploads or dispatch parameters. Earlier state can persist across intervals. The results do not establish equality with native Metal. The 7.1.2 worker used 93,570,454 inline math calls and 472,123 inline mutex operations. Overall times include CPU work, guest sleeps and host load. Neither run is a controlled speed comparison.

The [particle probe](../tests/particle_readbacks.py) now accepts either release, one version per invocation. Each readback followed 200 dispatches of 4,096 groups in 6.7.1 or 1,000 dispatches of 4,096 groups in 7.1.2. It checks the complete recorded inputs, including bindings, functions, constants, grid geometry and uploads. We reverified seven distinct reports per version with their original executable, CPU engine, bridge and backend. Group membership below is by matching input sequence, with the width shown for reference.

| Release | Threads per group | Runs | Readbacks | Distinct outputs | Matching pairs of corresponding readbacks |
| --- | ---: | ---: | ---: | ---: | ---: |
| 6.7.1 | 64 | 3 | 60 | 1 | 60/60 |
| 6.7.1 | 128 | 1 | 20 | 1 | No second run |
| 6.7.1 | 256 | 3 | 60 | 1 | 60/60 |
| 7.1.2 | 64 | 4 | 80 | 1 | 120/120 |
| 7.1.2 | 128 | 3 | 60 | 1 | 60/60 |

Each pair of runs contributes 20 comparisons. The 300 comparisons reuse observations from the 14 reports. Both latest runs selected 64 threads. Different groups in the same release produced different bytes. The traces cannot attribute this to width alone. Use the [local comparison commands](Launcher.md#paired-vector-rows-on-712) and omit `--check-published` when comparing new reports.

| Component | SHA-256 |
| --- | --- |
| ARM64 engine | `6bd4941d6e44c5c0934edf7d2bacbf7128d613ec94cdf446b184323f3377994c` |
| Native imports | `9560a609652c277b4022a5ff61fecf397326bef8cc99ace7553de8a3f5510dd9` |
| Vulkan backend | `bf246f6d4937d80f2ae1581c4e053a23403b2727e6226f67c0115ef90fe9c553` |
