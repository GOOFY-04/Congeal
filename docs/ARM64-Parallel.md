# ARM64 translation and parallel execution

The default scheduler runs one guest context at a time. The experimental
`--parallel-workers 2` through `--parallel-workers 8` option gives ready
pthreads private ARM64 engines on Windows worker threads. `--guest-cpus N`
independently controls how many logical CPUs the app sees. Neither option
forces an app to create runnable work.

## What runs concurrently

- The host pauses the canonical machine and saves the next FIFO contexts.
  A native engine runs each bounded slice with its own registers, stack
  view and clock. On first access, the worker copies ordinary guest RAM
  with its original permissions. Read-only pages can be shared as input.
- Only the scheduler publishes writes. It commits in order and checks
  every subsequent read set against earlier changes. A conflict, invalid
  mapping, raw trap or page budget exhaustion discards that slice and its
  successors. Discarded work resumes from the original context. Disjoint
  data sharing one page can still cause a conservative rejection.
- An import stops the worker before the service instruction. The original
  engine performs the call, callbacks, synchronization and cleanup. A
  return from the main callback ends the group. GPU-backed pages, active
  JIT writes and per-thread stack-bound cells stay on the serial path.
- Eligible work may include the main context during a noninteractive
  computation. With main-thread window priority, a runnable UI thread
  keeps the normal path. Instruction observers and block sampling require
  the serial scheduler.
- Each host worker reuses a private CPU and timer. At the end of a slice
  every mapping and temporary hook is removed. Traps discard the engine.
  A completed import can resume at its return address only after verifying
  the timed SVC/RET stub. Pending integer return values become final on
  commit. Object lifetime changes stay on the canonical engine.
- Mapping and translation still cost time. Threads doing frequent
  imports, locks or large streaming transfers can cost more than they save.
  A short cooldown limits retries. Leave the option off for ordinary use
  until a paired run on the actual application shows a gain.

A process report includes `parallel` when enabled. `maxConcurrentEngines`
and `overlapSeconds` count overlapping emulation intervals of committed
slices only. `committedCPUSeconds` sums OS thread CPU time, which is coarse on
Windows. `wallSeconds` includes setup, speculative retries and commit.
`guestBlockVisits` includes committed worker visits. No page contents, host
thread IDs or guest addresses appear in these statistics. The `skipped`
counters separate UI priority, short budgets, cooldown and import stops.
`gateReturns` counts eligible return sites encountered during scheduling,
including attempts that did not result in committed parallel work.

## Reproducing the checks

Build the vector engine as in [the setup guide](Launcher.md#setup).
Run from the repository root in PowerShell.

```powershell
$env:LIBUNICORN_PATH = (Resolve-Path target/guest-engine/vectors).Path
python -B tests/guest_parallel.py
python -B tests/guest_parallel.py --bench 80000000 5
```

The test runs four ARM64 pthreads and joins them using the real import
gate. It checks the sum of each range in both registers and guest RAM.
Separate cases cover shared increments, LSE atomics, a dependent reader,
permissions, TSD, external mappings, page budgets, the primary return and
exactly-once imports. In the first five-run check on an i9-13900HX, elapsed
medians were 435 ms with one engine, 264 ms with two, and 157 ms with four.
That result describes a compute loop with independent outputs.

A four-thread Blender 4.5.18 Cycles CPU control (256 square, four samples)
returned the same decoded RGBA pixels as the single-thread control. The
original scheduler committed five slices in two rounds with 5.2 ms
of overlap across at most three engines. Resuming completed import returns
with worker reuse committed 95 slices in 28 rounds and overlapped 115 ms
across up to four engines. Both runs took about 29 seconds including
startup. This small render checks correctness. No application speedup
was established. Use `tests/arm64_apps.py cycles` with `--cycles-threads 4`
and `--parallel-workers 4` plus the standard Blender arguments to repeat it.

## Avoiding host callbacks during startup

On the canonical engine the import gate can resolve the current pthread
and acquire or release an uncontended read/write lock. Contention and
additional readers still enter the scheduler. This optimization does not
run guest services concurrently. See the [counter definitions](Launcher.md)
and `tests/guest_scheduler.py` for promotion, handoff and collision checks.

A local UE5 startup probe timed the first application menu refresh after
loading the same binary with warm caches, two guest CPUs and a single
emulator. With the new routes disabled it took 148.515 seconds. Enabled,
it took 89.438 seconds (39.8% less elapsed time in this pair), with
3,197,448 inline read/write lock calls and 1,178,521 inline identity calls.
Both stops had nine menu items, 28 guest threads, 731 render pipelines,
three compute pipelines, 21 submissions, 28 dispatches and no draws.
The stop was deliberately placed before menu refresh. Counts and timing
can vary with scheduling. This is a startup comparison, not a frame rate.

## Fixed branches

The optional engine registers contiguous, internally owned read/execute
text from mapped Mach-O segments. Within a registered segment, a fixed
cross-page branch can use QEMU's tracked direct-jump mechanism. It unlinks
incoming edges before a host write, permission change or unmap. Dynamic
destinations, non-registered mappings and guests with instruction tracing
keep the existing lookup. Engines lacking the registration API still work.

With a separate trusted previous engine directory in `$previous`, run

```powershell
python -I -B tests/guest_dispatch.py target/guest-engine/vectors --reference $previous --cases text-call text-branch loop direct blr --pairs 12 --iterations 1750000
python -I -B tests/guest_memory.py target/guest-engine/vectors
```

The paired microbenchmark reduced median cycles per cross-page call by
27.8% and per direct jump by 51.2%. Both won 12 of 12 pairs on one logical
processor. In a separate Blender 4.5.18 ARM64 viewport check using the
serial scheduler, run order was previous, candidate, candidate, previous.
The five-frame elapsed times were 48.312, 45.500, 45.360 and 49.640 s.
All three captured PNGs matched across all four runs. That is 7.2% less
elapsed time in a short local comparison. Startup and host load affect it.
The same configuration ran 536 draws and 29 dispatches each time.
