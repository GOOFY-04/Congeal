# ARM64 llama.cpp with the Metal backend

The original [llama.cpp b13743 macOS ARM64 release](https://github.com/ggml-org/llama.cpp/releases/tag/b13743) generated text on Windows with [stories260K.gguf](https://huggingface.co/ggml-org/models/tree/main/tinyllamas). Congeal loads the original CLI, nine of its bundled dynamic libraries and a locally built Darwin libc++. The Metal backend sends compute work to Vulkan. The guest CPU still executes part of the graph, including operations that need unsupported SIMD-group features. Flash Attention was disabled by the guest.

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

The prompt was `Once upon a time` with greedy decoding, seed 42, 64 generated tokens, one thread and no warmup. The CPU control requests `-ngl 0`. The two Metal runs request `-ngl 99`. The last uses [the release's shared-buffer option](https://github.com/ggml-org/llama.cpp/blob/b13743/ggml/src/ggml-metal/ggml-metal-device.m) via `--guest-env GGML_METAL_SHARED_BUFFERS_ENABLE=1`. The default device profile is unchanged. In a verbose diagnostic run the guest reported 6 of 6 layers offloaded. That placement decision does not guarantee GPU support for every operation.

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

## Scope

- `newBufferWithBytesNoCopy` keeps the same guest address while Vulkan owns the backing. The bridge migrates the covered pages at bind and release, retains guest permissions, checks overlaps and reports the requested length to the deallocator.
- The bridge provides a subset of Accelerate float32 vector arithmetic and reductions. It also supports selected private VM, read-only file and terminal queries. Unimplemented imports remain in the release.
- These tests do not require a Mac at run time. The model and Apple or third-party binaries are separate inputs.
