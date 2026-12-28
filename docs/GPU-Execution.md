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

## Scheduling and drawable readback

The offscreen GravityMark launcher keeps synchronous execution by default.
Add `-ParallelReadback` to submit the drawable blit to the same physical
Vulkan queue after rendering and move its completion wait and immutable
copy to one worker. Only one staging slot may be outstanding. The guest
thread reclaims it before reuse and publishes the previous frame before the
next submission's completion counters advance. The first scene frame stays
synchronous. `-ParallelValidation` independently checks one immutable frame
at a time with the native pixel observer.

`-OverlapPresent` also overlaps one readback, and takes precedence if
both switches are set. It submits the blit in queue order and delays the
host copy until just after the next commit, while that GPU work is in flight.
An earlier observer boundary or shutdown drains the transfer as needed.
The copy runs on the submitting thread to avoid contending for the Python
interpreter lock during command recording. The ARM64 guest can prepare the
next command once one eligible render command reaches scheduled status. The queue slot and retained references stay live. The
runtime runs scheduled handlers on the submitting thread, waits for actual
completion before reporting success, then invokes completion handlers once.
A suspended import resumes before its first side effect. A timer interruption
preserves the complete CPU context, the Darwin red zone and the pending ARC
return. Other guest threads cannot run until the scheduled command drains.

This experimental policy assumes a single submitting guest thread, a
nonblocking scheduled handler and normal Metal ownership of mapped memory.
A program writing through a previously obtained shared pointer must still
honor GPU lifetimes. Unknown service calls, a blocking semaphore wait, queue
pressure, GPU observation, a new commit or a scheduler boundary drain the
pending command. Managed aliases, unretained resources, synchronization
events, fences, and replay paths remain synchronous. A failed submission
cannot publish a successful completion.

`deferredNanoseconds` counts the time between scheduling and joining,
including guest work and any GPU idle time. `deferredWaitNanoseconds` is
the remaining main-thread GPU wait at that join. `readbackWorkerNanoseconds`
includes the transfer wait and copy in worker mode. In inline mode
`readbackInlineNanoseconds` includes the wait and copy, and
`readbackAfterSubmitFrames` counts joins after a subsequent commit.
`readbackWaitNanoseconds` measures the entire join visible to the main
thread in either mode. The following command's `waitNanoseconds` starts
after the join. These intervals may overlap GPU work. Do not sum
them or interpret the entire deferral as time saved.
