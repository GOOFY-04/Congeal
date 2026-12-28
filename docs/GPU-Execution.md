# Measuring GPU execution

The optional `gpu-profile` Cargo feature adds two diagnostic exports to the
Vulkan backend. Regular builds have no extra query pools, markers or switches.
Build a separate DLL for diagnostics and keep scoring runs free of these probes.

```powershell
cargo +stable-x86_64-pc-windows-gnu build --release --locked --features gpu-profile,multi-draw --target-dir target/profile
python -I -B tests/gpu_profile.py --backend target/profile/release/reverse_molten.dll --gpu 4060
```

Call `rm_gpu_profile(bool enabled)` on the recording thread before recording a
command buffer. Each enabled recording owns a fresh Vulkan timestamp pool. The
queue keeps it alive through retirement even if the caller releases its handle.
After waiting for completion, call
`int32_t rm_gpu_trace(void *command, uint64_t (*out)[3], size_t capacity)`.
Capacity is measured in rows. Each row gives a marker kind, a process-local
pipeline content ID (zero for encoder ends), and elapsed device nanoseconds
since the previous marker. The first interval starts at the top of the first
segment. Subsequent marks use bottom-of-pipe timestamps.

| Kind | Marker |
| --- | --- |
| 1 | Encoder end |
| 2 | Whole compute module |
| 3 | Dynamic grid tiles |
| 4 | Partial threadgroups |
| 5 | Emulated SIMD groups |
| 6 | Emulated SIMD groups and partial threadgroups |

The result is the number of rows or a negative value for an unavailable trace,
invalid request, undersized output or overflow. Each command has space for one
start mark and up to 1,023 intervals. Intervals include intervening barriers
and stalls and may perturb overlap. They do not measure isolated shader
instructions. Keep the ordinary command timestamps and guest-reported score
as the end-to-end measurements.

## Optional two-dimensional dispatch

The `grid-2d` feature uses a fixed 8 × 32 local shape for selected direct
compute grids. This removes dynamic position decoding for kernels whose
partition the AIR translator has proved unobservable. Only the existing
`Form::Tiled` path is eligible. The grid must be one layer deep, at least
32 × 64, with both extents divisible by eight. Heights below 384 must also
be divisible by 32. This caps unused invocations at 6.25% of the logical
grid. The existing nonuniform edge guard protects ragged grids.

Indirect dispatches, image-only pipelines, and kernels that observe their
threadgroups retain the original policy. No Metal grid, argument, draw count
or shader source is edited. A pipeline used with both eligible and other
grids may need an additional Vulkan specialization. Performance depends on the
GPU and shader.

Run `./tests/grid.ps1 -Gpu 4060` on Windows with Metal Developer Tools installed.
Use `-Dynamic` for the control. Both variants compare all output words and a
trailing guard with a CPU reference and inspect which module the GPU ran.
The tests cover direct thread counts, whole groups, indirect arguments,
ragged groups, one- and three-dimensional grids and observable partitions.
