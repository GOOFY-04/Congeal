# ARM64 llama.cpp with the Metal backend

The original [llama.cpp b13743 macOS ARM64 release](https://github.com/ggml-org/llama.cpp/releases/tag/b13743) generated text on Windows with [stories260K.gguf](https://huggingface.co/ggml-org/models/tree/main/tinyllamas). Congeal loads the original CLI, nine of its bundled dynamic libraries and a locally built Darwin libc++. The Metal backend sends compute work to Vulkan. The guest CPU still executes part of the graph, including operations that need unsupported SIMD-group features. Flash Attention was disabled by the guest.

## Run a local chat

Complete [launcher setup](Launcher.md#setup) including the guest libc++ build, NumPy, the vector engine and the multi-draw backend commands [below](#reproduce-the-three-controls). Place `llama-b13743-bin-macos-arm64.tar.gz` from the [upstream release](https://github.com/ggml-org/llama.cpp/releases/tag/b13743) and [Qwen2.5 0.5B Instruct Q4_K_M](https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF/blob/9217f5db79a29953eb74d5343926648285ec7e67/qwen2.5-0.5b-instruct-q4_k_m.gguf) in `target/llama` with their published names. From the repository root, run one of these commands.

```powershell
python -I -B tools/run_llama.py --interactive --cache
python -I -B tools/run_llama.py --prompt "The capital of France is" --cache
```

- Type a message at the `>` prompt. Type `/exit` on its own line to quit. For a script, use `--stdin-file turns.txt` with UTF-8 lines and a final `/exit`. The input limit is 1 MiB.
- Use `--model target/llama/qwen2.5-1.5b-instruct-q4_k_m.gguf` for the [1.5B model](https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF/blob/91cad51170dc346986eccefdc2dd33a9da36ead9/qwen2.5-1.5b-instruct-q4_k_m.gguf). The 1,117,320,736-byte file uses a bounded read-only guest snapshot. The runner disables optional CPU weight repacking in all 1.5B controls. That copy would require a 979,517,952-byte anonymous mapping, above the 512 MiB single-map limit.
- Use `--model target/llama/SmolLM2-135M-Instruct-Q4_K_M.gguf` for the [smaller model](https://huggingface.co/bartowski/SmolLM2-135M-Instruct-GGUF/blob/09816acd5d99df7be770d85ea30822623dab342c/SmolLM2-135M-Instruct-Q4_K_M.gguf). The [runner](../tools/run_llama.py) verifies the archive, model, executable and eleven bundled libraries on every launch. It stages the release once under `target/llama/console/bin`. It never downloads inputs.
- The defaults are `--mode simd --context 256 --tokens 32 --timeout 900`. The limit includes waiting for input. Use `--mode shared` to disable the experimental SIMD32 profile or `--mode cpu` for the translated CPU control. The guest is single-threaded for inference. Flash Attention and BF16 are off by default.
- Add `--local-shared` to try [mapped GPU memory](#mapped-gpu-memory) on discrete GPUs. This is opt-in. Look for `peakDeviceLocalSharedBytes` in a JSON report to check actual placement.
- The optional `--cache` stores compiled libraries and Vulkan pipeline state under the trusted local output directory. Existing cache environment variables take priority. On this laptop the same single-turn Qwen prompt took 82.36 seconds inside the guest with empty caches and 22.45 seconds on the next launch. Both produced the same Paris answer with 5,004 dispatches and 45 submissions. Other applications ran concurrently. These timings include startup.
- The host does not expose a network port. The guest CLI uses process-local loopback. No transcript or report is saved by default. Use `--report new-report.json` for counters. Command-line prompts can appear in command history and process listings. Use trusted inputs and keep session data private.

An interactive test waited for the CLI prompt before each input. Qwen2.5 0.5B answered a question in Chinese about the capital of France, then interpreted a short follow-up about Italy in context. The answers named Paris and Rome respectively. The test sent `/exit` and observed exit code zero, three input lines, 8,896 dispatches and 80 submissions. The 1.5B model answered the same two live turns correctly, reported 2.6 and 2.4 tokens/s and exited with 10,368 dispatches and 96 submissions. A separate SmolLM2 file-input run completed two English turns with 10,872 dispatches and 108 submissions.

### Chat with a Metal 3.1 profile

Use both 7B shards and the [MSL 3.1 manifest](#xcode-msl-30-and-31-comparison) in `$msl`. For FP16 run the following command. For BF16 use the [matching build](#bf16-keys-and-values) in `$msl` and add `--bf16-kv`.

```powershell
$model = 'target/llama/qwen2.5-7b-instruct-q4_k_m-00001-of-00002.gguf'
python -I -B tools/run_llama.py --interactive --model $model --gpu 4060 --cache --local-shared --context 512 --tokens 320 --simd-matrix --flash-attention @msl
```

The runner checks the complete manifest against the pinned release and the requested precision before opening the guest. Matrix mode selects the experimental Apple 7 family. Flash Attention and BF16 require matrix mode and an exact Metal 3.1 manifest. Choose a context between 128 and 4096 and a per-turn limit of 1 to 1024 below the context size. The CLI accepts ordinary prompts, live input and UTF-8 turn files. Use `/exit` to end a session.

With the [Chinese counting prompt](#chinese-decoding-and-end-of-generation-checks), ARM64 `llama-cli` returned the complete sequence at 23.4 tokens/s with FP16 and 23.5 with BF16. These are single runs of the chat client with tracing off. Both used 17 compute pipelines, 160,419 dispatches and 1,355 submissions. In a separate two-turn BF16 test, the first turn supplied a color and the second recalled it without repeating the color in the question. The guest exited normally after 5,302 dispatches. All three sessions used 39 manifest entries and had zero misses or pipeline failures.

## Reproduce the three controls

Complete the [launcher setup](Launcher.md#setup), build guest libc++ and install NumPy for the float32 vDSP subset. Use a trusted local directory containing the unmodified release tarball and the model. The test checks their SHA-256 digests before staging the files and never runs a host copy of the CLI.

```powershell
python -I -m pip install numpy
.\tools\build-guest-engine.ps1 -Vectors
cargo +stable-x86_64-pc-windows-gnu build --release --locked --features multi-draw,grid-2d --target-dir target/multi-draw
$inputs = 'target/llama'
$opts = @(
  '--archive', "$inputs/llama-b13743-bin-macos-arm64.tar.gz",
  '--model', "$inputs/stories260K.gguf",
  '--engine', 'target/guest-engine/vectors',
  '--backend', 'target/multi-draw/release/reverse_molten.dll',
  '--gpu', '4060', '--out', "$inputs/test-1"
)
python -I -B tests/llama_metal.py @opts
python -I -B tests/llama_metal.py @opts --verify-only
```

Use a fresh output directory for each run. The [harness](../tests/llama_metal.py) materializes versioned library aliases as regular files with the target bytes. The guest gets one read-only file at `/Inputs/stories260K.gguf`. No host environment is inherited by the guest. Keep local logs private, as the application may print internal build paths, model data and prompts.

The prompt was `Once upon a time` with greedy decoding, the CLI option `--seed 42`, 64 generated tokens, one thread and no warmup. The CPU control requests `-ngl 0`. The two Metal runs request `-ngl 99`. The last uses [the release's shared-buffer option](https://github.com/ggml-org/llama.cpp/blob/b13743/ggml/src/ggml-metal/ggml-metal-device.m) via `--guest-env GGML_METAL_SHARED_BUFFERS_ENABLE=1`. The default device profile is unchanged. In a verbose diagnostic run the guest reported 6 of 6 layers offloaded. That placement decision does not guarantee GPU support for every operation.

## Measurements

Three standalone runs per configuration on the RTX 4060 Laptop GPU, with local compiler caches populated. Each column reports its median. Speeds come from the guest's 63 timed decode iterations. The first generated token comes from prompt evaluation. Wall time includes startup. GPU time is the sum of Vulkan timestamp intervals.

| Mode | Decode tokens/s | Wall time (s) | Submissions | Dispatches | GPU time (ms) | No-copy buffer requests served |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| CPU | 98.59 | 2.984 | 0 | 0 | 0 | 0 |
| Metal, private buffers | 6.84 | 11.656 | 6,914 | 2,752 | 152.385 | 4,939 |
| Metal, shared buffers | 18.42 | 5.829 | 1,984 | 2,752 | 31.463 | 14 |

The individual decode rates in run order were 80.64, 98.59 and 99.39 tokens/s on CPU, 6.19, 6.84 and 6.95 with private Metal buffers, and 15.63, 18.47 and 18.42 with shared buffers. The shared mode was 2.69 times as fast as private mode by median rate.

All nine executions exited with status 0. The guest emitted identical text including internal whitespace. SHA-256 of the prompt and continuation, excluding CLI framing, was `414980ecaae54b16f6494706863db761dd03a86828be70272bcb968ac4b75b88`. This comparison checks greedy output. It does not establish bitwise logit parity. The small model also warns about two unset special-token IDs and uses its default values.

Each GPU path created seven compute pipelines and ran 84,864 direct invocations. The verifier matched all 1,984 compute submissions by function, specialization constants, binding layout and dispatch geometry. Some inline arguments, such as offsets, can differ across storage modes. Both paths accepted 39 of 39 MSL 2.3 requests with zero version fallbacks or pipeline failures. The CPU control also initializes the embedded Metal backend and accepts libraries, but submits no GPU work.

The shared-buffer setting removed 4,930 submissions without changing the compute launch sequence. The tiny workload remains slower with GPU offload than on the translated CPU. Both backend synchronization and CPU-side processing are significant. Numbers from this model do not predict performance on large or quantized language models.

## Quantized models and SIMD reductions

The same ARM64 CLI ran two more [TinyLlamas GGUF files](https://huggingface.co/ggml-org/models-moved/tree/main/tinyllamas). The CLI reports 24.41 million parameters including the vocabulary tensors. Use the filenames below, including case. The [harness](../tests/llama_metal.py) verifies both model digests and the release files.

| File | SHA-256 |
| --- | --- |
| `stories15M-q4_0.gguf` | `66967fbece6dbe97886593fdbb73589584927e29119ec31f08090732d1861739` |
| `stories15M-q8_0.gguf` | `2eda49203f2f044f3dddf29a7dd7cc861ef5a0340f518a19613d73ba6d9c06b6` |

The [b13743 device check](https://github.com/ggml-org/llama.cpp/blob/b13743/ggml/src/ggml-metal/ggml-metal-device.m#L1076-L1085) uses Metal family queries to select SIMD reductions, matrix operations and BF16. For these two inputs, all three controls set `-fa off` and `--guest-env GGML_METAL_BF16_DISABLE=1`. Both GPU modes also use shared buffers. Only the SIMD32 mode adds `--experimental-family 5001`. This opts into a **partial, compute-only** Metal 3 profile. Apple7 remains unavailable. No SIMD-group matrix instructions or BF16 are enabled. Do not rely on this option for untested Metal 3 features.

The backend checks Vulkan compute subgroups for basic operations, vote, arithmetic, ballot and both shuffle types. It requires minimum, default and maximum widths of 32, full compute subgroups, subgroup size control, extended subgroup types, FP16 and Int8. The launcher additionally requires at least 1,024 threads per group, X and Y limits of at least 1,024 each and 32 KiB of shared memory. Missing exports or failed checks leave the family query false. The test fails if the guest does not make a successful query. It checks the ordered compute function digests in addition to the counters.

```powershell
foreach ($q in 'q4','q8') {
    foreach ($i in 0,1,2) {
        $argsForRun = @(
            '--archive', "$inputs/llama-b13743-bin-macos-arm64.tar.gz",
            '--model', "$inputs/stories15M-${q}_0.gguf",
            '--engine', 'target/guest-engine/vectors',
            '--backend', 'target/multi-draw/release/reverse_molten.dll',
            '--gpu', '4060', '--out', "$inputs/quant-$q-$i", '--rotate', $i
        )
        python -I -B tests/llama_metal.py @argsForRun
        if ($LASTEXITCODE) { throw 'Quantized control failed' }
        python -I -B tests/llama_metal.py @argsForRun --verify-only
        if ($LASTEXITCODE) { throw 'Quantized verification failed' }
    }
}
```

Each row is the median of three runs with rotated launch order. The engine and native import bridge were unchanged. The backend with Vulkan feature queries had SHA-256 `bf246f6d4937d80f2ae1581c4e053a23403b2727e6226f67c0115ef90fe9c553`. The GPU was an RTX 4060 Laptop. Six further runs with Vulkan validation and synchronization checks passed and are excluded from the medians.

| Model | Mode | Decode tokens/s | Wall (s) | Submissions | Dispatches | GPU (ms) |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Q4_0 | ARM64 CPU | 26.21 | 7.734 | 0 | 0 | 0 |
| Q4_0 | Metal shared | 9.86 | 12.063 | 2,368 | 3,264 | 62.306 |
| Q4_0 | Metal shared + SIMD32 | 23.65 | 7.890 | 128 | 7,936 | 732.377 |
| Q8_0 | ARM64 CPU | 27.02 | 7.672 | 0 | 0 | 0 |
| Q8_0 | Metal shared | 9.91 | 12.015 | 2,368 | 3,264 | 62.389 |
| Q8_0 | Metal shared + SIMD32 | 22.61 | 8.062 | 128 | 7,936 | 849.776 |

SIMD32 increased the median decode rate by **2.40× on Q4_0** and **2.28× on Q8_0** over the default shared-buffer Metal mode. The regular shared mode executed seven compute pipelines and 816,656 invocations. The new profile used 15 pipelines and 155,622,064 invocations on Q4_0, or 14 pipelines and 222,805,936 invocations on Q8_0. It moved more work to the GPU while reducing transfers and submissions. A separate verbose Q4_0 diagnostic showed the guest loading `kernel_mul_mv_q4_0_f32`. This remains mixed execution. CPU decoding was faster for both small models.

All 18 timed runs exited normally and accepted 39 of 39 MSL 2.3 libraries. Each quantization matched its own 64-token CPU output. SHA-256 of the prompt plus decoded text was `71e62f13f8a8bf01d6789846b88eec0eb1bc83aa8211c5129103d18bc77f72a6` on Q4_0 and `33d7300c6fee4b7f0c4ac5cc32ad5b0ac3eb3385cbf4bed3ad5bf57c88f0eb9f` on Q8_0. The guest warned about tokenizer metadata and a 256-token context exceeding the training length of 128. This test used only 69 tokens including the prompt.

### Retest with the updated ARM64 runtime

The same CLI and three GGUF files ran with the [current engine, bridge and backend](Metal-Workloads.md#full-runs-with-the-updated-arm64-engine) used in the final game and benchmark tests. We rotated the three execution paths for each model with `--rotate 0`, `--rotate 1` and `--rotate 2`, using a fresh output directory for each group. Each of the 27 runs exited normally, accepted 39 original MSL 2.3 requests without fallback and matched the expected greedy text for its own model. A separate `--verify-only` pass rechecked every invocation against the original files, generated output and launch traces.

| Model | Mode | Three decode rates (tokens/s) | Median | Median wall (s) | Median GPU (ms) |
| --- | --- | --- | ---: | ---: | ---: |
| 260K | ARM64 CPU | 90.67 / 99.61 / 96.35 | 96.35 | 3.407 | 0.000 |
| 260K | Metal private | 4.20 / 5.45 / 5.21 | 5.21 | 15.031 | 140.739 |
| 260K | Metal shared | 12.09 / 17.51 / 17.28 | 17.28 | 6.265 | 22.930 |
| Q4_0 | ARM64 CPU | 23.01 / 26.95 / 24.88 | 24.88 | 9.171 | 0.000 |
| Q4_0 | Metal shared | 6.05 / 6.21 / 5.96 | 6.05 | 17.094 | 47.777 |
| Q4_0 | Metal shared + SIMD32 | 24.10 / 23.88 / 20.86 | 23.88 | 8.531 | 457.232 |
| Q8_0 | ARM64 CPU | 26.06 / 27.62 / 26.62 | 26.62 | 8.421 | 0.000 |
| Q8_0 | Metal shared | 5.83 / 6.27 / 6.30 | 6.27 | 17.094 | 47.924 |
| Q8_0 | Metal shared + SIMD32 | 20.33 / 23.98 / 22.75 | 22.75 | 8.703 | 513.855 |

Both quantizations again used 2,368 submissions and 3,264 dispatches for regular shared buffers, or 128 submissions and 7,936 dispatches with SIMD32. The SIMD32 rate was **3.95×** the regular shared rate on Q4_0 and **3.63×** on Q8_0. Median decode rates remained 4.02% and 14.54% below their respective ARM64 CPU controls. A small advantage for SIMD32 over the CPU on the first Q4_0 decode did not repeat. Wall time includes loading and prompt evaluation, so it can rank modes differently from decode rate. Do not infer a runtime speedup from the earlier series at different host load.

### Independent SIMD check

Compile the small [MSL probe](../tests/simd_reduction.metal) with Metal Developer Tools. Run on the same physical device that will execute the application. This loads an actual metallib, translates its AIR and checks 384 lanes across twelve subgroups against a CPU reference. It covers subgroup width, lane index, float sum and maximum, XOR shuffle, broadcast and both votes.

```powershell
$env:LIBUNICORN_PATH = (Resolve-Path 'target/guest-engine/vectors').Path
& "$env:RM_METAL_BIN/metal.exe" '-std=macos-metal2.3' -c tests/simd_reduction.metal -o target/simd.air
if ($LASTEXITCODE) { throw 'AIR compilation failed' }
& "$env:RM_METAL_BIN/metallib.exe" target/simd.air -o target/simd.metallib
if ($LASTEXITCODE) { throw 'Library creation failed' }
python -B tests/volume_texture.py --gpu 4060 --reduction target/simd.metallib `
  --backend target/multi-draw/release/reverse_molten.dll
```

## Scope

- `newBufferWithBytesNoCopy` keeps the same guest address while Vulkan owns the backing. The bridge migrates the covered pages at bind and release, retains guest permissions, checks overlaps and reports the requested length to the deallocator.
- The bridge provides a subset of Accelerate float32 vector arithmetic and reductions. Its ILP64 `cblas_sgemm` implementation stages bounded guest matrices in NumPy, including padded row-major and column-major layouts. These CPU calls do not count as Vulkan work. It also supports selected private VM, read-only file and terminal queries. Unimplemented imports remain in the release.
- These tests do not require a Mac at run time. The model and Apple or third-party binaries are separate inputs.

## Instruction models on the ARM64 CLI

The same [harness](../tests/llama_metal.py) also covers three Q4_K_M instruction models. Download [SmolLM2 135M Instruct](https://huggingface.co/bartowski/SmolLM2-135M-Instruct-GGUF/blob/09816acd5d99df7be770d85ea30822623dab342c/SmolLM2-135M-Instruct-Q4_K_M.gguf) and [Qwen2.5 0.5B Instruct](https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF/blob/9217f5db79a29953eb74d5343926648285ec7e67/qwen2.5-0.5b-instruct-q4_k_m.gguf) plus [Qwen2.5 1.5B Instruct](https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF/blob/91cad51170dc346986eccefdc2dd33a9da36ead9/qwen2.5-1.5b-instruct-q4_k_m.gguf) into the same input folder as the b13743 archive. File names and digests are checked before launch.

```powershell
$inputs = 'target/llama'
foreach ($model in @('SmolLM2-135M-Instruct-Q4_K_M.gguf', 'qwen2.5-0.5b-instruct-q4_k_m.gguf',
                     'qwen2.5-1.5b-instruct-q4_k_m.gguf')) {
  $opts = @(
    '--archive', "$inputs/llama-b13743-bin-macos-arm64.tar.gz",
    '--model', "$inputs/$model",
    '--engine', 'target/guest-engine/vectors',
    '--backend', 'target/multi-draw/release/reverse_molten.dll',
    '--gpu', '4060', '--out', "$inputs/test-$model"
  )
  python -I -B tests/llama_metal.py @opts
  if ($LASTEXITCODE) { throw 'Launch or verification failed' }
  python -I -B tests/llama_metal.py @opts --verify-only
  if ($LASTEXITCODE) { throw 'Report verification failed' }
}
```

Each model ran in single-turn mode with a 128-token context, greedy decoding, one guest CPU thread, Flash Attention and BF16 disabled and a 16-token limit. Each of the following is a single instrumented compatibility run on an RTX 4060 Laptop GPU during development. Times depend on host contention. Decode rates exclude setup and prompt evaluation.

| Model | ARM64 CPU tok/s | Shared tok/s | Shared submissions / dispatches | SIMD32 tok/s | SIMD32 submissions / dispatches |
| --- | ---: | ---: | ---: | ---: | ---: |
| SmolLM2 135M | 3.16 | 1.16 | 1,448 / 1,944 | 4.45 | 48 / 4,832 |
| Qwen2.5 0.5B | 1.18 | 0.75 | 3,856 / 4,656 | 4.59 | 80 / 8,896 |
| Qwen2.5 1.5B | 0.57 | 0.39 | 562 / 678 | 2.62 | 12 / 1,296 |

The CPU and both Metal configurations emitted byte-identical text within each row. SmolLM2 completed the capital-of-France prompt with Paris in eight sampled tokens including the stop token. Qwen 0.5B counted through “eight,” before reaching the token limit. Qwen 1.5B answered the capital question with Paris, using two sampled tokens including stop. Its decode rate covers just one timed step. See the [longer runs](#qwen-15b-benchmark) for generation throughput. The release warns that it overrides the type of token 128247 in this Qwen file on all three paths. No model bytes were changed.

The test checks the transcript digest, token counts, guest and backend identities and ordered kernel traces. It does not compare logits. GPU routes still use the guest CPU for some operations. The shared Qwen 0.5B run mirrored 384 subranges, copying 3,010,560 bytes in each direction at synchronous boundaries. The experimental SIMD32 run required no such transfers.

A second Qwen 1.5B prompt asked for a count in words. Both CPU and SIMD32 used lower case. The shared path capitalized each number. All three generated 16 tokens through eight. To reproduce this difference, run `tests/llama_metal.py` with the same 1.5B options, a new output directory and `--counting`. This diagnostic pins both transcripts and the two Metal kernel traces separately. A successful reproduction still records a difference.

## Probability comparisons

The second [test](../tests/llama_distribution.py) uses the original ARM64 `llama-perplexity` from the same b13743 archive. It runs a fixed short English passage with two 32-token chunks and evaluates the last 15 predictions in each. Each mode uses the same 64 input IDs for a given model. CPU uses the translated guest with the local Accelerate implementation. Both GPU paths mix guest CPU and Metal work. Flash Attention and BF16 are disabled.

| Model | CPU PPL | Shared PPL | SIMD32 PPL | Shared / SIMD32 top-1 matches vs CPU | Shared / SIMD32 mean TV | Shared / SIMD32 mean KL |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Stories 15M Q4_0 | 139.9783 | 139.6641 | 143.4331 | 30 / 30 | 0.01448 / 0.02046 | 0.000776 / 0.001506 |
| Stories 15M Q8_0 | 118.7339 | 118.1185 | 117.3071 | 28 / 27 | 0.01341 / 0.01547 | 0.000782 / 0.000930 |
| SmolLM2 135M Q4_K_M | 72.1243 | 71.7547 | 71.4981 | 28 / 27 | 0.03287 / 0.03496 | 0.004127 / 0.004448 |
| Qwen2.5 0.5B Q4_K_M | 76.9992 | 76.5161 | 76.9950 | 30 / 30 | 0.02522 / 0.02454 | 0.002292 / 0.002287 |

PPL is the guest utility's perplexity. The other columns are approximate. Its [KLD writer](https://github.com/ggml-org/llama.cpp/blob/b13743/tools/perplexity/perplexity.cpp) clips values 16 log units below the highest logit and quantizes each row to 16 bits. The test reconstructs and normalizes every row. Total variation (TV) is half the sum of absolute probability differences. KL is the mean of the per-position divergences from CPU to Metal, in nats. Each top-1 count is out of 30. There are 32,000, 49,152 and 151,936 candidates per row for Stories, SmolLM2 and Qwen respectively.

All twelve KLD files matched their own repeated runs byte for byte on this machine. A second pass through the public launcher's `--export-data` option reproduced all twelve files exactly. The test validates the byte count and SHA-256 in each report before decoding the data. The largest relative PPL difference from CPU was +2.47% on Stories Q4_0 SIMD32. Matching greedy text on the earlier prompts does not imply identical distributions. The small sample and different tokenizers make these results unsuitable for ranking model quality. They do not isolate the effect of the translator from differences in the original CPU and Metal kernels.

### Reproduce the probability check

Use the pinned files and build from the previous sections. In PowerShell run the following from the repository root. Each output directory must be new. Reuse a trusted local shader cache to reduce repeated compilation.

```powershell
$inputs = 'target/llama'
$env:RM_METALLIB_CACHE = [IO.Path]::GetFullPath("$inputs/metal-cache")
foreach ($model in @('stories15M-q4_0.gguf', 'stories15M-q8_0.gguf',
                     'SmolLM2-135M-Instruct-Q4_K_M.gguf', 'qwen2.5-0.5b-instruct-q4_k_m.gguf')) {
  $opts = @(
    '--archive', "$inputs/llama-b13743-bin-macos-arm64.tar.gz",
    '--model', "$inputs/$model",
    '--engine', 'target/guest-engine/vectors',
    '--backend', 'target/multi-draw/release/reverse_molten.dll',
    '--gpu', '4060', '--out', "$inputs/probabilities-$model"
  )
  python -I -B tests/llama_distribution.py @opts
  if ($LASTEXITCODE) { throw 'Probability check failed' }
  python -I -B tests/llama_distribution.py @opts --verify-only
  if ($LASTEXITCODE) { throw 'Saved results failed verification' }
}
```

The test verifies the archive, models, selected executable, libraries, zero exits, MSL request counts, per-submission kernel sequences and KLD digests. It checks token IDs, probability mass and perplexity reconstructed from the scored tokens. The regression limits for this input are a relative PPL difference below 3.5%, at least 26 top-1 matches, mean TV below 0.05 and mean KL below 0.007. These are local regression thresholds chosen after the first observations. They provide no accuracy guarantee on other prompts.

### Qwen float32 reference

On Qwen2.5 1.5B the translated CPU produced a PPL of 67.7769. Shared produced 68.3508 with 30/30 top-1 matches, mean TV 0.01418 and KL 0.000779. SIMD32 produced 69.0000 with 29/30 matches, mean TV 0.04389 and **KL 0.007103**. The SIMD32 comparison exceeds the 0.007 CPU regression limit. The first row accounts for the one changed top-1 token. Disabling Metal fusion produced identical KLD files. Float32 key and value caches still gave KL 0.007077 against the original CPU run.

A separate [NumPy reference](../tests/llama_qwen_reference.py) reads the same GGUF weights using the upstream [gguf](https://pypi.org/project/gguf/) dequantizers. It evaluates the same two token chunks using a float32 [Qwen2 forward pass](https://github.com/ggml-org/llama.cpp/blob/b13743/src/models/qwen2.cpp), scores the same thirty targets and applies the same clipping window for distribution comparisons. It keeps no model cache and writes no weights. Each invocation first verifies the original ARM64 runs. The table compares each path with this independent estimate.

| Model | Reference PPL | CPU mean KL | Shared mean KL | SIMD32 mean KL | SIMD32 mean TV | SIMD32 top-1 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Qwen2.5 0.5B | 76.93774 | 0.002256 | 0.002449 | 0.00000352 | 0.000906 | 30 / 30 |
| Qwen2.5 1.5B | 69.00104 | 0.007094 | 0.006608 | 0.00000362 | 0.000830 | 30 / 30 |

SIMD32 was closest to float32 on this sample. The guest's [CPU implementation](https://github.com/ggml-org/llama.cpp/blob/b13743/ggml/src/ggml-cpu/ggml-cpu.c#L304-L307) can use Q8_K activations for Q4_K dot products. Differences in kernel arithmetic are a possible contributor. The measurements do not isolate one cause. The float32 check has a separate threshold and leaves the CPU-based failure visible.

With NumPy and `gguf==0.19.0` in the test interpreter, run the following. For the smaller model reuse the matching probability output above with `--verify-only`. The last command below intentionally reports the **known CPU comparison failure** on the 1.5B sample.

```powershell
$inputs = 'target/llama'
$model = 'qwen2.5-1.5b-instruct-q4_k_m.gguf'
$opts = @(
  '--archive', "$inputs/llama-b13743-bin-macos-arm64.tar.gz",
  '--model', "$inputs/$model", '--gpu', '4060',
  '--engine', 'target/guest-engine/vectors',
  '--backend', 'target/multi-draw/release/reverse_molten.dll',
  '--out', "$inputs/probabilities-$model"
)
python -I -B tests/llama_qwen_reference.py @opts
if ($LASTEXITCODE) { throw 'Float32 reference failed' }
python -I -B tests/llama_distribution.py @opts --verify-only
```

## Console chat and the embedded server

The original b13743 [llama-cli](https://github.com/ggml-org/llama.cpp/blob/b13743/tools/cli/cli-server.h) starts a server and connects to it with a [client](https://github.com/ggml-org/llama.cpp/blob/b13743/tools/cli/cli-client.cpp) in the same process. The [chat test](../tests/llama_chat.py) stages the ARM64 executable, eleven bundled libraries including the server implementation and the local guest libc++. It opts into `--guest-loopback`. Congeal passes bytes between guest threads in memory. No host port is opened, DNS is unavailable and `guestNetwork` stays false. The number of readiness checks varies with timing. The test requires matching connect and accept counts, nonzero traffic, zero denied operations and no live sockets at exit.

SmolLM2 received two lines through `--stdin-file` followed by `/exit`. It answered “The capital of France is Paris.” and “The capital of Italy is Rome.” in one session. Qwen received the counting prompt from the instruction test in single-turn mode. Its response stopped after “Two” at the 16-token cap. Both models produced matching answer text across the three modes. The harness checks output separately from timing and verifies the kernel sequence including server startup.

| Model | Turns | Shared submissions / dispatches | SIMD32 submissions / dispatches |
| --- | ---: | ---: | ---: |
| SmolLM2 135M | 2 | 3,258 / 4,374 | 108 / 10,872 |
| Qwen2.5 0.5B | 1 | 4,121 / 4,947 | 85 / 9,452 |

All six processes initialized 44 guest routines and exited with code zero. Each accepted all 39 MSL 2.3 requests. The CPU controls submitted no GPU work. Each run used one inference thread, a context of 256, greedy sampling, a 16-token limit per turn and Flash Attention off.

```powershell
$inputs = 'target/llama'
foreach ($model in @('SmolLM2-135M-Instruct-Q4_K_M.gguf', 'qwen2.5-0.5b-instruct-q4_k_m.gguf')) {
  $opts = @(
    '--archive', "$inputs/llama-b13743-bin-macos-arm64.tar.gz",
    '--model', "$inputs/$model", '--gpu', '4060',
    '--engine', 'target/guest-engine/vectors',
    '--backend', 'target/multi-draw/release/reverse_molten.dll',
    '--out', "$inputs/chat-$model"
  )
  python -I -B tests/llama_chat.py @opts
  if ($LASTEXITCODE) { throw 'Chat test failed' }
  python -I -B tests/llama_chat.py @opts --verify-only
  if ($LASTEXITCODE) { throw 'Chat verification failed' }
}
```

### Small reads during model loading

The vector build of the guest engine supports short, checked writes into ordinary read/write RAM. With `--native-imports`, repeated `fread` calls on a read-only file can use up to 64 KiB of bytes from the host's buffered reader. The bridge consumes a complete request of at most 128 bytes only after checking the entire guest destination. It reconciles the file position before seek, read, pushback, mapping or close operations through the stream or its guest descriptor. A memory hook, unsupported destination, partial final element or older engine keeps the normal import path. Reports include `inlineFreadCalls` and `inlineFreadBytes`.

On this laptop a two-turn Qwen2.5 0.5B SIMD32 session used one thread, 256 context tokens, a 32-token limit, `--simple-io`, `--checkpoints` and a warm shader cache. In the order previous engine, updated engine, updated engine, previous engine, guest process times were 37.984, 19.750, 18.954 and 39.375 seconds. The mean time to the CLI banner fell from 34.64 to 15.67 seconds. The two new runs each served 1,519,602 small reads inline. This mainly measures startup and token vocabulary loading. It does not demonstrate faster steady-state generation.

The two Chinese prompts asked for the capital of France and then followed up with Italy. All four runs returned Paris and Rome in Chinese and exited normally. They matched on 8,896 dispatches, 80 submissions, kernel sequence, grids, binding layouts and specialization constants. One run differed in the raw inline argument digests on 64 submissions. The tests make no claim of byte-identical argument payloads.

## ARM64 llama-bench

The [benchmark harness](../tests/llama_bench.py) runs the original [llama-bench](https://github.com/ggml-org/llama.cpp/blob/b13743/tools/llama-bench/llama-bench.cpp) on the RTX 4060 Laptop GPU. Each entry below combines two launches with three measured repetitions each. Values are mean ± sample standard deviation in tokens per second, recomputed from the six raw nanosecond samples. The first order was CPU, shared, SIMD32. The second was SIMD32, CPU, shared. Runs were sequential with warm shader caches and no other Congeal workload.

| GGUF | Execution | Prompt processing pp32 | Generation tg16 | Submissions / dispatches per process |
| --- | --- | ---: | ---: | ---: |
| Stories 15M Q4_0 | ARM64 CPU | 71.78 ± 1.89 | 28.89 ± 0.89 | 0 / 0 |
| Stories 15M Q4_0 | Shared | 66.51 ± 1.39 | 11.14 ± 0.72 | 1,961 / 2,703 |
| Stories 15M Q4_0 | SIMD32 | 793.12 ± 27.09 | 31.49 ± 1.91 | 106 / 6,572 |
| Qwen2.5 0.5B Q4_K_M | ARM64 CPU | 4.43 ± 0.09 | 1.24 ± 0.03 | 0 / 0 |
| Qwen2.5 0.5B Q4_K_M | Shared | 3.99 ± 0.07 | 0.73 ± 0.01 | 12,869 / 15,423 |
| Qwen2.5 0.5B Q4_K_M | SIMD32 | 70.40 ± 6.22 | 5.68 ± 0.16 | 265 / 29,468 |

The guest measures a 32-token prompt and a separate 16-token generation test with a single inference thread, warmup, Flash Attention off and GPU layers set to 0 or 99. Rates exclude model loading. Command counts cover the entire process including warmup. The Qwen SIMD32 decode mean was 4.59 times the translated CPU mean. Shared alone was slower than CPU on both models. This is a small synthetic workload with tracing enabled. It gives no native Windows or native Apple Silicon baseline.

The harness checks both JSONL rows against the requested settings, build ID, model size, sample times, throughput statistics, kernel sequence, transfer counts and launch totals. Use the same archive, engine and backend as the previous tests.

```powershell
$inputs = 'target/llama'
foreach ($first in 'cpu', 'simd') {
  foreach ($model in 'stories15M-q4_0.gguf', 'qwen2.5-0.5b-instruct-q4_k_m.gguf') {
    $opts = @(
      '--archive', "$inputs/llama-b13743-bin-macos-arm64.tar.gz",
      '--model', "$inputs/$model", '--gpu', '4060', '--first', $first,
      '--engine', 'target/guest-engine/vectors',
      '--backend', 'target/multi-draw/release/reverse_molten.dll',
      '--out', "$inputs/bench-$first-$model"
    )
    python -I -B tests/llama_bench.py @opts
    if ($LASTEXITCODE) { throw 'Benchmark failed' }
    python -I -B tests/llama_bench.py @opts --verify-only
    if ($LASTEXITCODE) { throw 'Benchmark verification failed' }
  }
}
```

### Qwen 1.5B benchmark

A separate development run used the same pp32 and tg16 settings with `--repack 0`, one process per mode and three measured samples. Other applications ran concurrently, including a Unity tour. This comparison uses the translated ARM64 CPU as its baseline.

| Execution | Prompt tokens/s | Generated tokens/s | Submissions / dispatches |
| --- | ---: | ---: | ---: |
| ARM64 CPU | 1.34 ± 0.06 | 0.635 ± 0.008 | 0 / 0 |
| Shared | 1.28 ± 0.08 | 0.392 ± 0.004 | 14,893 / 17,967 |
| SIMD32 | 51.30 ± 1.16 | 2.934 ± 0.030 | 318 / 34,344 |

The SIMD32 generation mean was 4.62 times the translated CPU mean. To reproduce it, select `qwen2.5-1.5b-instruct-q4_k_m.gguf` in the benchmark loop above and run the `simd` order. The harness checks the repack flag in each timing record.

## Windows CPU and Vulkan controls

[llama_windows.py](../tests/llama_windows.py) compares the ARM64 distributions with a second build of [b13743](https://github.com/ggml-org/llama.cpp/releases/tag/b13743) on the same computer. It runs the upstream x64 Windows versions of `llama-perplexity` and `llama-bench` from `llama-b13743-bin-win-vulkan-x64.zip` (SHA-256 `d6c64cfcc83d06215347d721d76b2ed865e4ae248b09117bb2a3a469b7450832`). The ARM64 tarball has SHA-256 `fb427cec41ab9f33b0be11c321cf532b4e469b486a2db37fcaff3ae5c09f313d`. Test inputs, extracted executables, logs and logits stay local.

Both builds read the same Q4_K_M file and score the same 30 positions. The native CPU setting uses `-dev none -ngl 0`. The GPU setting selects the single adapter matching the guest report by name. On this hybrid laptop that was the RTX 4060 Laptop, listed second. The check requires 25/25 or 29/29 layers offloaded and the expected GPU weight buffer in both utilities. CPU runs must place zero layers on the GPU. Model repacking is off for 1.5B.

| Qwen2.5 | Windows CPU PPL | Windows Vulkan PPL | ARM64 Metal SIMD32 PPL | Top-1 vs Vulkan | Mean TV vs Vulkan | Mean KL from Vulkan |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 0.5B | 77.7679 | 76.8051 | 76.9950 | 30/30 | 0.00813 | 0.000234 |
| 1.5B | 68.8523 | 68.9732 | 69.0000 | 30/30 | 0.01256 | 0.000556 |

Reversing the native run order gave identical KLD files per backend. The Vulkan comparison requires 30 top-1 matches, mean KL below 0.001 and an absolute relative PPL difference below 0.5% on this input. These are separate sample-specific checks. The 1.5B result still exceeds the translated CPU comparison limit above. Against the Windows CPU, SIMD32 matches 28/30 top choices with mean KL 0.01312.

| Qwen2.5 | Windows backend | pp32 tokens/s, run 1 / 2 | tg16 tokens/s, run 1 / 2 |
| --- | --- | ---: | ---: |
| 0.5B | CPU | 65.85 / 87.41 | 21.15 / 26.53 |
| 0.5B | Vulkan | 4112.46 / 5267.81 | 245.73 / 244.25 |
| 1.5B | CPU | 48.31 / 39.15 | 12.02 / 11.19 |
| 1.5B | Vulkan | 3120.59 / 3140.91 | 142.02 / 143.54 |

Values are means of three timed samples per run. The Windows and ARM64 builds use different CPU implementations, GPU kernels, command paths and instrumentation. The Unity tour ran concurrently. The gap includes all of these effects.

First produce the ARM64 probability directories above. Supply the engine and backend used to create those reports. The verifier checks the recorded execution and exported distributions even when the separate CPU-distance assertion fails.

```powershell
$inputs = 'target/llama'
foreach ($size in '0.5b', '1.5b') {
  $model = "qwen2.5-$size-instruct-q4_k_m.gguf"
  foreach ($first in 'vulkan', 'cpu') {
    $opts = @(
      '--archive', "$inputs/llama-b13743-bin-macos-arm64.tar.gz",
      '--windows', "$inputs/llama-b13743-bin-win-vulkan-x64.zip",
      '--model', "$inputs/$model", '--gpu', '4060', '--first', $first,
      '--engine', 'target/guest-engine/vectors',
      '--backend', 'target/multi-draw/release/reverse_molten.dll',
      '--guest', "$inputs/probabilities-$model",
      '--out', "$inputs/windows-$first-$model"
    )
    python -I -B tests/llama_windows.py @opts
    if ($LASTEXITCODE) { throw 'Native comparison failed' }
    python -I -B tests/llama_windows.py @opts --verify-only
    if ($LASTEXITCODE) { throw 'Native evidence changed' }
  }
}
```

## Mapped GPU memory

On discrete GPUs, the default shared allocation favors CPU-cached memory. `--local-shared` in [the chat launcher](../tools/run_llama.py) sets `RM_LOCAL_SHARED=1` only for its child process. The same environment setting works with the standalone backend. It prefers a device-local, host-visible, coherent Vulkan memory type for new Shared buffer blocks over 16 MiB on discrete devices whose default Shared type is coherent and nonlocal. Ordinary pool blocks, unified memory and Private buffers keep the existing allocation policy. The allocator checks the allowed memory types and retries the default type on allocation or mapping pressure. This can increase VRAM consumption and slow CPU reads.

An aligned no-copy mapping retains its guest address and permissions. On release, the bridge restores the whole mapped range, including trailing bytes and GPU modifications. Reading a large write-combined mapping directly was expensive on this machine. The bridge uses synchronous blits into at most 16 MiB of cached staging at a time when no deferred transfer is active. Reports give the peak bytes in live GPU-local Shared buffers (`peakDeviceLocalSharedBytes`, null for older backends) and cumulative bytes restored by these internal blits (`deviceLocalRestoreBytes`). Internal restores contribute to wall time and are outside the guest command totals.

[The placement test](../tests/llama_placement.py) runs the original ARM64 SIMD32 utilities with the same DLL and both memory policies. It verifies submission, dispatch and transfer counts and the ordered kernel digests. It requires equal KLD bytes, equal PPL and observed placement in both modes. On the RTX 4060 Laptop the GPU-local peak and restored size were 411,451,392 bytes for 0.5B and 999,768,064 for 1.5B. Both matched the earlier CPU-cached SIMD32 results byte for byte. This leaves the 1.5B CPU comparison failure unchanged.

A fresh placement run extracts the two executables and their libraries into one `bin` folder. It checks the archive, model and all files for each tool before every launch. Sharing the pinned b13743 files reduced the extracted payload from 40 files (90,192,096 bytes) to 12 files (22,821,344 bytes) per run. Logs, KLD outputs and reports remain separate. `--verify-only` also reads the older layout with a separate `bin` per tool and policy.

| Qwen2.5 | Memory | pp32 tokens/s | tg16 tokens/s | Guest GPU time, s | Benchmark process, s |
| --- | --- | ---: | ---: | ---: | ---: |
| 0.5B | CPU-cached | 71.96 | 4.18 | 4.05 | 21.50 |
| 0.5B | GPU-local | 100.02 | 5.00 | 2.10 | 19.66 |
| 1.5B | CPU-cached | 49.41 | 2.89 | 9.59 | 30.14 |
| 1.5B | GPU-local | 83.89 | 3.44 | 3.31 | 28.64 |

One pair per model with Vulkan synchronization validation enabled. The 0.5B pair ran cached first, the 1.5B pair local first. The Unity tour was running concurrently and performance varied with host load. Guest GPU time sums timestamp intervals across the benchmark, including warmup. Each rate is a mean of three guest samples. Both paths also passed the independent host/GPU write and readback test across the 16 MiB boundary.

```powershell
$backend = 'target/multi-draw/release/reverse_molten.dll'
python -I -B tests/shared_buffers.py --backend $backend --gpu 4060
python -I -B tests/shared_buffers.py --backend $backend --gpu 4060 --local
$inputs = 'target/llama'
foreach ($size in '0.5b', '1.5b') {
  $model = "qwen2.5-$size-instruct-q4_k_m.gguf"
  foreach ($first in 'cached', 'local') {
    $opts = @(
      '--archive', "$inputs/llama-b13743-bin-macos-arm64.tar.gz",
      '--model', "$inputs/$model", '--gpu', '4060', '--first', $first,
      '--engine', 'target/guest-engine/vectors', '--backend', $backend,
      '--out', "$inputs/placement-$first-$model"
    )
    python -I -B tests/llama_placement.py @opts
    if ($LASTEXITCODE) { throw 'Placement comparison failed' }
    python -I -B tests/llama_placement.py @opts --verify-only
    if ($LASTEXITCODE) { throw 'Placement evidence changed' }
  }
}
```

## Batching compute encoder messages

The ARM64 guest uses command buffers with unretained references. The [native import bridge](../pebble-lab/darwin/native_gate.py) can batch their checked compute messages while retaining the original lifetime rules. A potentially final release drains pending identity checks before the object disappears. Submission still rejects a dead object or a different object at the same guest address. Render batches still require retained references.

The bridge copies up to 256 bytes per inline compute parameter at send time. It validates both chunks before publishing the record and removes any previous buffer offset binding in that slot. Larger inputs and failed checks take the ordinary message path. Threadgroup memory lengths use a separate checked record. The [ARM64 tests](../tests/guest_render.py) reuse guest storage inside one translated loop, exceed a batch's payload capacity, replace inline values, and exercise final releases, invalid slots and cross-device resources.

Add `--require-batching` to the placement commands above with the vector engine. In a repeat with synchronization validation and the same RTX 4060 Laptop, the pinned kernel sequence, dispatch counts and probability files remained unchanged. The following counters are from the local-memory benchmark runs including warmup. Inline parameter and threadgroup counts are subsets of bindings.

| Qwen2.5 | Batched dispatches / total | Batched bindings | Inline parameters | Threadgroup lengths | Batched barriers |
| --- | ---: | ---: | ---: | ---: | ---: |
| 0.5B | 29,283 / 29,468 | 138,375 | 29,467 | 15,369 | 20,351 |
| 1.5B | 34,127 / 34,344 | 161,271 | 34,343 | 17,913 | 23,743 |

These counts describe Objective-C messages. The guest still issues the same Metal commands and the backend executes the same kernel launches.

### Throughput after compute batching

We repeated the placement test with `--require-batching` on an RTX 4060 Laptop GPU after the Unity tour ended, with warm shader caches and Vulkan validation disabled. The first pair ran CPU-cached memory first. The second pair reversed the order. Each column reports tokens per second. Each run averages three timed samples. The last column compares mean generation rates across the two pairs.

| Qwen2.5 Q4_K_M | Memory | pp32 run 1 | pp32 run 2 | tg16 run 1 | tg16 run 2 | Mean tg16 | Change |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 0.5B | CPU-cached | 79.33 | 83.55 | 6.21 | 6.07 | 6.14 | baseline |
| 0.5B | GPU-local | 174.10 | 126.57 | 7.85 | 6.54 | 7.20 | +17.2% |
| 1.5B | CPU-cached | 51.22 | 48.92 | 3.56 | 3.52 | 3.54 | baseline |
| 1.5B | GPU-local | 115.94 | 106.62 | 6.27 | 6.25 | 6.26 | +76.8% |

The bridge batched compute messages under both policies, so these differences measure the effect of memory placement in this configuration. The earlier validation runs had different host load. These short runs show considerable variation, particularly for the smaller model.

All four pairs reproduced the original SIMD32 probability files byte for byte, with the same kernel order and dispatch counts. This connects the faster runs to the [Windows Vulkan comparison](#windows-cpu-and-vulkan-controls). The separate 1.5B CPU distance check still exceeds its limit.

## Qwen2.5 7B on a discrete GPU

Use both original Q4_K_M shards from the [pinned Qwen release](https://huggingface.co/Qwen/Qwen2.5-7B-Instruct-GGUF/tree/bb5d59e06d9551d752d08b292a50eb208b07ab1f) in `target/llama`. Leave the names intact and select the first shard. The launcher verifies both SHA-256 digests and mounts the pair read-only. The test also requires the original macOS arm64 and Windows Vulkan x64 archives from [llama.cpp b13743](https://github.com/ggml-org/llama.cpp/releases/tag/b13743). Neither models nor executables are included. Use the [same build](#reproduce-the-three-controls) and enough free host memory and commit space for both guest memory and GPU allocations. The test machine has 40 GiB of RAM and 8 GiB of VRAM.

```powershell
python -I -B tests/llama_7b.py --gpu 4060 --out target/qwen7-run
python -I -B tests/llama_7b.py --gpu 4060 --out target/qwen7-run --verify-only
```

The first command runs ARM64 `llama-completion` with Metal and then x64 `llama-completion` with Vulkan on the same named GPU. The second verifies the saved results against the current binaries and inputs. Use a fresh directory for each run. The fixed prompt requests a count in words. Both paths use greedy sampling, a 128-token context, one CPU thread, disabled Flash Attention and no warmup. Both report 29/29 layers offloaded and a 4,168.09 MiB GPU model buffer. The check compares the generated text against both the other runtime and a fixed digest. This exercises one short prompt, with no claim of bitwise logit parity.

| RTX 4060 Laptop GPU | ARM64 Metal via Congeal | Windows Vulkan |
| --- | ---: | ---: |
| Decode, warm caches, first run | 4.61 tokens/s | 32.58 tokens/s |
| Decode, warm caches, repeat | 4.65 tokens/s | 32.96 tokens/s |

Each rate covers the 15 timed decode steps for a 16-token answer after 20 input tokens. The first output token comes from prompt evaluation. The guest took 39.44 seconds including startup in the repeat. It bound 39 Metal libraries without a version fallback, built 13 compute pipelines, made 10,368 dispatches in 96 submissions and recorded 1.37 seconds in GPU timestamp intervals. The measured decode rate is about 14% of native. These are short runs with an already populated cache. The GPU time excludes translation, model loading, CPU work and gaps between submissions.

The 7B profile streams tensor data with upstream `--load-mode none --lazy-mode off --no-repack` to avoid overlapping borrowed Metal buffers. It raises the aggregate mapping and buffer budgets to 6,144 MiB each, the individual private VM allocation limit to 2,048 MiB and the large allocation budget to 5,632 MiB. Larger reads require an explicitly expanded VM limit, a mounted read-only file and a writable guest range. The bridge copies up to 1 MiB at a time. The repeat streamed 753,629,184 bytes through this path and peaked at 4,450,287,616 bytes of GPU-local shared memory. The default test uses the partial Metal 3 compute profile after checking the Vulkan device. It leaves BF16 and SIMD-group matrices disabled.

### Qwen 7B SIMD-group matrix control

Reuse the first run's local extraction after verifying every file against the pinned archive.
The additional test selects the experimental Apple 7 profile to enable llama.cpp's matrix kernels.
It still disables BF16 and uses the application's MSL 2.3 shaders. This workload does not establish
full Apple GPU or Metal 3 language compatibility.

```powershell
python -I -B tests/llama_7b.py --gpu 4060 --simd-matrix --guest-bin target/qwen7-run/bin --out target/qwen7-matrix
python -I -B tests/llama_7b.py --gpu 4060 --simd-matrix --guest-bin target/qwen7-run/bin --out target/qwen7-matrix --verify-only
```

The test checks the Q4_K, Q6_K and FP16 matrix pipelines, the ordered function and grid digests
across 80 dispatch batches and the same fixed completion as the native Windows control. One
pair of runs with the shared-worker-capable engine used 39 libraries, 10,368 dispatches and
96 submissions in each profile. Both generated the same text.

| GPU profile | Compute pipelines | Direct invocations | GPU time | Decode | Paired native Vulkan |
| --- | ---: | ---: | ---: | ---: | ---: |
| Metal 3 SIMD32 | 13 | 1,061,301,632 | 1.221 s | 6.15 tokens/s | 33.21 tokens/s |
| Apple 7 matrix | 16 | 504,433,024 | 1.181 s | 5.38 tokens/s | 34.49 tokens/s |

Only the matrix check records full dispatch traces. Lower invocation counts did not translate
into higher decode throughput in this sample. Use the same instrumentation for timing studies.

### Sustained 7B decode

`--tokens 64` selects a pinned 21-token prompt that produces a 64-token
greedy completion within the same 128-token context. The speed reported
by llama.cpp covers 63 decode calls. The first token comes from prompt
evaluation. Both profiles require the full 29/29 layer offload, an exact
answer digest and a fresh matching Windows control. These commands use the MSL 2.3 default
even on the experimental device profiles.

```powershell
python -I -B tests/llama_7b.py --gpu 4060 --tokens 64 --guest-bin target/qwen7-run/bin --out target/qwen7-long
python -I -B tests/llama_7b.py --gpu 4060 --tokens 64 --simd-matrix --guest-bin target/qwen7-run/bin --out target/qwen7-long-mm
```

The second command additionally verifies 320 ordered kernel and grid
digests. For comparable timings, use new output directories and pass
`--timing-only` to both commands. This retains the kernel load checks,
work totals and answer comparison while suppressing the detailed trace.
Use the same options with `--verify-only` to recheck a run.

In one SIMD32, matrix, matrix, SIMD32 sequence on the RTX 4060 Laptop
GPU, each run loaded 39 libraries, submitted 384 batches and dispatched
41,472 kernels. The table gives the means of two untraced trials per
profile. GPU time covers all timed batches. Wall time includes guest
startup and model loading and excludes the separate control.

| Profile | Direct invocations | GPU time | Wall time | Decode | Native Vulkan |
| --- | ---: | ---: | ---: | ---: | ---: |
| SIMD32 | 2,628,889,600 | 4.155 s | 36.95 s | 5.47 tokens/s | 47.13 tokens/s |
| Apple 7 matrix | 2,044,012,544 | 4.040 s | 38.26 s | 5.30 tokens/s | 46.15 tokens/s |

The SIMD32 rates were 5.78 and 5.16 tokens/s. The matrix rates were
5.16 and 5.43. The difference between the means is smaller than the
observed variation. These runs establish a working longer decode and
lower invocation count, with a substantial gap to native Vulkan.

### CPU submission improvements

Each row below is its own four-run ABBA comparison on the RTX 4060 Laptop
GPU using the same pinned 64-token SIMD32 completion. Values are the means
of the two runs for each implementation. These are separate experiments,
so their percentages should not be added.

| Change | Decode before → after (tokens/s) | Guest process before → after | Native Vulkan after (tokens/s) |
| --- | ---: | ---: | ---: |
| [Keep compute batches across short format calls](ARM64-Parallel.md#short-integer-and-string-formatting) | 7.64 → 11.78 | 29.51 → 25.98 s | 47.61 |
| [Checked NSLock and pipeline queries](ARM64-Parallel.md#foundation-locks) | 11.88 → 14.90 | 26.59 → 25.27 s | 47.33 |
| [Track outstanding borrows by address](ARM64-Parallel.md#allocation-during-compute-encoding) | 14.44 → 23.80 | 25.90 → 23.73 s | 47.21 |

The last four guest rates were 14.20, 23.80, 23.79 and 14.68 tokens/s.
Mean GPU time changed from 2.33 to 2.27 s. Every run matched the native
answer byte for byte with 41,472 dispatches and 384 submissions. The two
optimized runs reached about half of the native decode rate. Process time
also includes import, graph preparation and teardown. This small prompt
does not measure sustained chat speed or large-context memory use.

### Xcode MSL 3.0 and 3.1 comparison

The [original b13743 Metal backend](https://github.com/ggml-org/llama.cpp/blob/b13743/ggml/src/ggml-metal/ggml-metal-device.m)
leaves the language version unspecified when Metal 4 tensors are disabled.
Congeal normally resolves that default to MSL 2.3. An opt-in
`--msl-default` selects 3.0 or 3.1 with an exact offline manifest.
Explicit guest language choices keep their own keys. The MSL 3.1 path
requires the macOS 14 profile. The 7B test uses that guest profile for
all three language versions.

The [builder](../tools/build_llama_metal.py) verifies the upstream archive
and the ARM64 Metal dylib. It reads each pair of embedded source symbols
and requires the 39 ranges to cover the whole source section without
overlap. Only the original embed macro is enabled. Both
[MSL 3.0](https://github.com/GOOFY-04/Congeal/actions/runs/52534576543)
and [MSL 3.1](https://github.com/GOOFY-04/Congeal/actions/runs/52531847743)
used Xcode 16.4. Each version produced 37 libraries with 1,312 functions
in total. The two Metal 4 tensor modules compiled to empty containers.
The builder requires both original source digests and exact, target-specific
96-byte containers for them. No tensor kernel ran. BF16 was disabled.

| Language | SIMD32 decode | Matched native Vulkan | Matrix decode with tracing | Matched native Vulkan |
| --- | ---: | ---: | ---: | ---: |
| 2.3 | 23.61 | 46.35 | 21.28 | 46.93 |
| 3.0 | 23.15 | 44.70 | 21.02 | 47.06 |
| 3.1 | 23.96 | 47.37 | 21.29 | 46.70 |

All rates are tokens/s for the 64-token prompt test on the RTX 4060
Laptop GPU. Each cell is one measurement. Treat this as a compatibility
check. The traced matrix path has extra CPU work. Each 3.x run hit 39
exact manifest entries with no fallback or pipeline failure. All runs
matched the native answer byte for byte, issued 41,472 dispatches and
submitted 384 batches. The full ARM64 process took 24.813 s in the
3.1 SIMD32 run, including startup and teardown. Timed GPU work was 2.256 s.

The matrix control also ran at 16 tokens on each version. All 80 short
and 320 long submission records agreed across dialects on source, macros,
math mode, entry point, constants, limits, argument data, bindings and
launch dimensions. The original `functionSha256` includes the language
version and remains authoritative for replay. The verifier pins it
separately per version. The additional `sourceFunctionSha256` omits
only that version from the source request identity. It is unavailable
for opaque binary libraries. The 2.3 baseline supplies the common
source and grid sequences.

The verifier additionally pins the ordered, full submission records for
both prompt lengths. It canonicalizes the JSON, excluding only the separately
checked version-specific function identity. Reordering records, changing a
buffer binding or altering a single grid run invalidates this digest. Older
2.3 reports without source identifiers retain the original narrower check.

To reproduce, use the pinned b13743 archive specified above. Run the
[manual workflow](../.github/workflows/llama-metal.yml) or build on a Mac
from this checkout. The builder needs no model, guest log or private capture.

```bash
python3 -I -B tools/build_llama_metal.py --archive llama-b13743-bin-macos-arm64.tar.gz --msl 3.1 --out target/llama-metal3
```

Transfer the complete output folder. Compare the manifest SHA-256 with the
trusted build log before use. On Windows, supply that digest in
`$env:CONGEAL_LLAMA_SHA256`. For 3.0, change both the selected version
and the library folder and use its own digest.

```powershell
$msl = @('--msl-default', '3.1', '--metal-manifest', 'target/llama-metal3/manifest.json',
         '--manifest-sha256', $env:CONGEAL_LLAMA_SHA256)
python -I -B tests/llama_7b.py --gpu 4060 --tokens 64 --guest-bin target/qwen7-run/bin @msl --out target/qwen7-msl31
python -I -B tests/llama_7b.py --gpu 4060 --tokens 64 --guest-bin target/qwen7-run/bin --simd-matrix @msl --out target/qwen7-msl31-mm
```

As in the earlier runs, repeat a command with `--verify-only` for an
offline check. Use a new output directory for each live run.

### BF16 keys and values

The same unmodified ARM64 b13743 executable ran with a 14 MiB BF16
key/value cache on the RTX 4060 Laptop GPU. Model weights stayed Q4_K_M.
All 29 layers were offloaded. Both executables used
`--cache-type-k bf16 --cache-type-v bf16` and the same prompt, seed
and greedy decoding settings.

Build a separate MSL 3.1 manifest with `--bf16` in the command above,
or enable the BF16 option in the [workflow](../.github/workflows/llama-metal.yml).
Use its own folder and digest in `$msl`. The BF16 macro changes all 39
source request keys. The ordinary 3.1 libraries cannot substitute for it.

```powershell
python -I -B tests/llama_7b.py --gpu 4060 --tokens 64 --guest-bin target/qwen7-run/bin --simd-matrix --bf16-kv @msl --out target/qwen7-bf16
```

| Generated tokens | ARM64 Metal tokens/s | Windows Vulkan tokens/s | Dispatches per run | Traced submissions |
| ---: | ---: | ---: | ---: | ---: |
| 16 | 18.38, 20.03 | 11.24, 38.04 | 10,368 | 80 |
| 64 | 21.35, 21.00 | 47.07, 46.82 | 41,472 | 320 |

The first short control was unusually slow. The two longer runs measured
63 decode steps each and took 24.69 and 24.14 seconds end to end for
the ARM64 guest, including model startup. The verifier checks the
selected adapter, cache type and size, BF16 row writes, the BF16 matrix
kernel and both BF16 matrix-vector variants. The output text matched
native Vulkan and the pinned reference in all four runs. Only the two
function identity fields differed from the corresponding FP16 submission
records. Both identities and the full remaining schedule are pinned.
These results cover the two prompts above. They do not measure the
effect of cache precision on arbitrary model output.

### Flash Attention with FP16 and BF16 caches

Both KV formats ran fused prompt and token attention with the ARM64
release of llama.cpp b13743. The BF16 path exercises the same mixed
FP32 × BF16 matrix instruction with a BF16 result as the
[standalone AIR test](Cycles-Metal.md#standalone-compute-probes).
Use the MSL 3.1 manifest and digest for the chosen cache precision.
For example, with the BF16 build selected in `$msl` above, run

```powershell
python -I -B tests/llama_7b.py --gpu 4060 --tokens 64 --guest-bin target/qwen7-run/bin --simd-matrix --flash-attention --bf16-kv @msl --out target/qwen7-flash-bf16
```

For FP16, omit `--bf16-kv` and use the original MSL 3.1 build without
the BF16 macro. Omit `--flash-attention` to keep separate attention
dispatches. The flag sets `-fa on` for both the translated guest and the native Vulkan control.
Use `--tokens 16` with a new output directory for the shorter check.

| Cache | Tokens generated | Dispatches | Total submissions | Traced compute submissions | Metal tokens/s | Native Vulkan tokens/s |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| FP16 | 16 | 9,472 | 80 | 64 | 18.80 | 39.58 |
| BF16 | 16 | 9,472 | 80 | 64 | 18.61 | 40.97 |
| FP16 | 64 | 37,888 | 320 | 256 | 19.06 | 46.28 |
| BF16 | 64 | 37,888 | 320 | 256 | 19.23 | 47.81 |

These traced runs checked 39 manifest hits, 15 compute pipelines, all
four attention kernel specializations, cache ownership, all 29 layers on
the GPU, exact grid and function identities and the ordered submission
records. Both completions matched the pinned answers byte for byte for
each cache precision. The 64-token run used 8.64% fewer dispatches and
16.67% fewer submissions than separate attention. Peak device-local
shared allocation was 4,450,287,616 bytes in all four runs.

For timing, repeat with `--timing-only`. Eight runs used the 21-token
prompt, 64 generated tokens and no dispatch tracing. Each run checked
the requested flags, shader log, totals, adapter and output. The order
was FP16 off/on, BF16 off/on, BF16 on/off, FP16 on/off.

| KV format | Flash Attention | ARM64 Metal tokens/s | Native Vulkan tokens/s | Mean ARM64 GPU time (s) |
| --- | --- | ---: | ---: | ---: |
| FP16 | Off | 20.86, 22.02 | 45.48, 46.32 | 2.397 |
| FP16 | On | 22.44, 22.97 | 45.97, 46.54 | 2.331 |
| BF16 | Off | 21.67, 22.02 | 44.21, 46.51 | 2.384 |
| BF16 | On | 22.58, 23.46 | 47.39, 46.91 | 2.327 |

On this RTX 4060 Laptop GPU, mean guest decode throughput increased by
5.9% with FP16 caches and 5.4% with BF16 caches. The decoder timed 63
steps. GPU time is the sum of device timestamps for the whole request,
including prompt work. These two samples per configuration cover a
short context and warm shader caches. Startup, long-context performance
and text quality on other prompts require separate measurements.

### Chinese decoding and end-of-generation checks

The same two binaries and pinned Q4_K_M shards counted from one to one hundred in Chinese. The prompt, including the chat template, occupies 36 tokens. The first test stops at the 128-token cap after 五十一 and a separator. The second allows 320 samples and stops at the model's end token after 一百. The full answer contains 361 characters including 99 separators. [Independent tests](../tests/llama_native_controls.py) construct both expected strings from decimal digits. They check the answer digests separately from both applications.

| KV | Context | Samples | Stop | Dispatches | Compute / total submissions | Metal tokens/s | Native Vulkan tokens/s |
| --- | ---: | ---: | --- | ---: | ---: | ---: | ---: |
| FP16 | 256 | 128 | Limit | 75,776 | 512 / 640 | 20.17 | 47.84 |
| BF16 | 256 | 128 | Limit | 75,776 | 512 / 640 | 20.51 | 42.69 |
| FP16 | 512 | 270 | End token | 159,840 | 1,080 / 1,350 | 20.22 | 50.56 |
| BF16 | 512 | 270 | End token | 159,840 | 1,080 / 1,350 | 21.66 | 51.34 |

Each row is one traced run on the same RTX 4060 Laptop GPU. Throughput covers 127 or 269 timed decode steps. The full run counts the sampled end token. The verifier checks the termination signal and strips the CLI's end marker before comparing UTF-8 answers. The 512-cell run places a 28 MiB KV cache on the selected device. All runs used 29/29 GPU layers, 15 compute pipelines and 39/39 Xcode MSL 3.1 requests. This is one deterministic counting task, with no measurement of open-ended answer quality.

Use the FP16 manifest in `$msl` from the earlier example. For BF16 select the matching manifest and add `--bf16-kv`. Use a fresh output directory for each run. Repeat with the same arguments and `--verify-only` to check saved results.

```powershell
python -I -B tests/llama_7b.py --gpu 4060 --tokens 128 --guest-bin target/qwen7-run/bin --simd-matrix --flash-attention @msl --out target/qwen7-zh-prefix
python -I -B tests/llama_7b.py --gpu 4060 --tokens 320 --guest-bin target/qwen7-run/bin --simd-matrix --flash-attention @msl --out target/qwen7-zh-full
```

### Moving large models between guest memory and Metal

A buffer created from guest bytes now reads through Unicorn directly into
the new host allocation in chunks of at most 1 MiB. Releasing a large
device-local loan uses one cached 16 MiB staging buffer and one queue
per mapping. Each Vulkan copy must finish successfully before the host
restores those bytes through Unicorn. Original page protections and
the rounded final page are preserved. Wrapped accessors, including
sparse memory, keep the original path.

On one RTX 4060 Laptop GPU, four instrumented ARM64 `llama-cli` runs
used Qwen2.5-7B Q4_K_M, a 256-token context, the 128-token Chinese
counting prefix, MSL 3.1, Flash Attention and FP16 KV. The order was
original, updated, updated, original with separate processes. Each
run restored 4,416,880,640 device-local bytes and returned the same
171 characters with 39 manifest hits and 76,355 compute dispatches.

| Mean of two runs, seconds | Original | Updated |
| --- | ---: | ---: |
| Five large buffer creations | 3.818 | 2.998 |
| Five large mapping restorations | 2.613 | 1.192 |
| Host thread CPU | 19.945 | 17.398 |
| Timed GPU work | 4.316 | 4.345 |
| Process wall time | 27.234 | 24.758 |

The savings affect load and teardown. This comparison does not establish
a change in steady-state generation rate. `tests/shared_buffers.py --workers`
checks an additional 33,619,968-byte read-only mapping, including GPU writes
across both staging boundaries and a partial final page, with and without
`--local`.
