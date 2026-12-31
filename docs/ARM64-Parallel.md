# ARM64 translation and parallel execution

The default scheduler runs one guest context at a time. The experimental
`--parallel-workers 2` through `--parallel-workers 8` option gives ready
pthreads private ARM64 engines on Windows worker threads. `--guest-cpus N`
independently controls how many logical CPUs the app sees. Neither option
forces an app to create runnable work.

## Resident workers sharing guest RAM

On the Windows x64 vector build, add `--shared-workers --native-imports`
to `--parallel-workers 4 --guest-cpus 4` to try guest programs that
communicate during execution. The default remains one execution engine.
Rebuild the vector engine before using this mode. The CPU extension is
newer than the 0.2.0-preview.1 source archive.

- Each worker has its own ARM64 registers, translated code cache, clock,
  import table and stack bounds. Threads see the same ordinary RAM, stack
  contents and immutable program text. Ordinary groups park the scheduler
  until all workers stop. The [parallel caller](#parallel-caller) can also
  run beside restricted workers. ARM64 memory operations use QEMU's parallel
  translation mode. Atomic updates require a checked, naturally aligned,
  writable span. This is an experimental user-mode model. It does not
  establish full ARM weak-memory or exclusive-monitor equivalence.
- A change to a mapping invalidates the old view before the next execution.
  Only a stopped scheduler may refresh it. New stacks and changed protections
  can reuse the code cache. A write to executable bytes requires rebuilding
  the views. Uncommitted reservations remain inaccessible until the
  scheduler backs them. Arbitrary external RAM is excluded. A guest using
  [JIT code](Unity-Metal.md#shared-execution-of-guest-jit-code) may share
  only fully validated read-only executable spans. Guest code writers
  always run on the parent.
- If the group is ineligible before execution, the scheduler can still
  use isolated slices or the original engine. Once a shared group starts,
  writes are visible immediately. Unhandled faults end the run. Replaying
  a slice could duplicate a store. Import misses resume at the exact
  service instruction on the original engine. Peers of a returning main
  thread may already have made progress.
- During a full group, YIELD hints can wait for a running peer. When any
  worker stops, the remaining spinners switch to the bounded hint quota.
  The normal slice deadline still applies. Window priority, object dispatch,
  contended locks, allocation, I/O and graphics services remain on the scheduler.
- Inspect `sharedRounds`, `sharedSlices`, `sharedRebuilds`, `sharedRefreshes`,
  `sharedHints` and `sharedFallbacks` in the process report. A successful
  launch with zero shared slices does not demonstrate concurrent execution.
- `engineWidthNanoseconds` records wall time with exactly one, two, three
  and up to the configured number of engines in flight. Each interval
  contributes once. `largeEngineWidthNanoseconds` excludes slices with
  fewer than 4,096 translated blocks or a YIELD exit before counting the
  active engines. Both measures can include OS preemption or spin waits.

### Parallel caller

On the current vector build the native shared pool enables MTTCG on the
original ARM64 CPU before its first translation. The caller can keep
running its own guest and selected host-side Metal operations while
private CPUs execute runnable threads already in compute. Each side CPU
has an isolated import table. It can execute arithmetic, memory operations
and thread-local queries. It cannot access the caller's object, allocator,
lock, waiter or resource journals. A miss still stops at the original SVC.
A thread that ran early keeps its FIFO entry and publishes its exact PC
once. There is no replay.

The scheduler validates the entire group before entry. A native barrier
joins all side CPUs before a mapping edit, protected host write or nested
entry. Other host calls, including submission, drain the group first.
Only the caller can change the permission or release a view. A failed
preflight leaves the normal parent turn intact. Older builds without
`congeal_caller_v1` and `congeal_window_v1` keep ordinary shared groups.

`parallelCaller` indicates engine support in this run. Check
`parallel.serviceWindows` for actual use. `serviceWindowLongOverlapNs`
counts elapsed time when the caller and at least one side CPU with 4,096
or more block visits and no hint exit were in flight. It excludes setup,
join tails, and ordinary parked-parent groups. It does not prove that the
caller spent the entire interval executing guest code. Use aggregate CPU
time to measure consumed cores.

### Published pthread owner words

A shared worker can acquire or release an uncontested pthread mutex
or a read/write lock already published by the scheduler.
The lock address tag stays fixed until all CPUs stop. A Windows
interlocked compare-exchange changes only its 64-bit owner word.
With two or more readers, bit 63 marks a set of thread IDs 1 through 63.
Every reader adds and removes just its own bit. A writer can acquire only
an empty word. Missing tags, collisions, recursive acquisition, larger
reader IDs and conflicting writers use the original service instruction.
The scheduler materializes every owner before queuing a waiter and may
publish a new grant after serving the last waiter. `committedReaderJoins`
counts shared acquisitions alongside another live reader. The guest can
block without blocking a Windows pool thread.
After a handoff or condition variable wakeup, the parked scheduler can
publish the new mutex owner if the recursion depth is zero and no other
lock waiter remains. A collision with a live owner keeps the new mutex
in the scheduler. A later contender removes the tag before it can queue.
Speculative snapshots cannot update lock words. Foundation locks remain
serial. With the lock-word extension, a shared CPU can reserve a published
unfair-lock owner and atomically change its aligned guest word. A mismatch
restores the old owner. The scheduler hands off a contended unfair lock
while the guest word stays locked. Only the last waiter can resume with a
published owner. Earlier owners must trap on release to wake the next waiter.
`committedUnfairLockCalls` counts successful worker operations separately
from the pthread mutex count.

The report counts these transitions in `committedMutexCalls` and
`committedRWLockCalls`, also included in `committedScalarImports`.
The [worker tests](../tests/guest_shared.py) cover contention through
a forced guest sleep, owner promotion, collisions and a shared counter
incremented 4,000 times with an ordinary load and store inside the mutex.

To measure the independent case with the vector DLL selected, run

```powershell
python -B tests/guest_shared.py --bench-lock mutex 1000000
python -B tests/guest_shared.py --bench-lock rw 1000000
```

Each of four guest pthreads increments its own counter one million times.
The elapsed interval includes worker startup and guest joins. All eight
million acquisitions and releases ran on the shared CPUs in each new run.
All 16 measurements used the same engine DLL, with four trials per
implementation in ABBA then BAAB order for each lock. Counters, call
totals, joins, no shared fallbacks and zero replay were checked every time.

| Median elapsed | Parent handles lock calls | Shared workers | Ratio |
| --- | ---: | ---: | ---: |
| Uncontested mutex | 156.813 ms | 51.437 ms | 3.05× |
| Uncontested write lock | 142.419 ms | 54.535 ms | 2.61× |

The baseline also enabled shared execution. Its workers immediately
trapped on the first lock in each loop. These are independent critical
sections on a single host, measured alongside another CPU workload.
They do not predict the speed of a contended game or application.

### Foundation locks

A contended `NSLock.lock` suspends the calling guest thread. The unlock
service transfers ownership to one waiter before making it runnable.
`tryLock` returns immediately. Recursive locking, unlocking from another
thread and releasing a lock with blocked waiters stop with diagnostics.
The host can prioritize a waiting window owner's lock holder within the
same limits as pthread mutexes. Foundation locks have separate ownership
from pthread mutexes and recursive Objective-C monitors at the same address.
Worker engines still stop at non-null Objective-C sends.

On the parent a checked host send can publish a lock cell and a fixed
selector address. Repeated uncontended operations then update the same
cell without leaving translated code. A waiter, a wrong owner, a
recursive acquisition or a changed object returns to the scheduler.
Only immutable, validated limits on live compute pipelines can use
the corresponding read path. Dynamic class registration invalidates
learned sends. Both paths preserve message counts and the order of the
last selectors across interleaved compute encoder batches.

`tests/guest_shared.py` forces four ARM64 threads to sleep between an
ordinary load and store inside a locked section. It verifies three
distinct blocked waiters, all four results, and the final owner and
waiter count in both worker pools. `tests/guest_render.py` checks
interleaving, rollover, per-pipeline values and receiver reuse.

On the same 64-token Qwen 7B workload, alternating the checked dispatch
and inline paths gave 11.90, 14.98, 14.82 and 11.86 tokens/s in order.
With the inline path the two runs each recorded 82,968
`inlineFoundationLockCalls` and 32,876 `inlineComputeLimitQueries`.
Mean process time fell from 26.59 to 25.27 s. GPU time also fell from
2.48 to 2.32 s. All four outputs, dispatch counts and submissions agreed.

### Sparse guest memory

With `congeal_touch_v1`, workers stop at the exact instruction when they
first encounter missing data in an anonymous `MAP_NORESERVE` span. The
parent waits for the entire group before checking the fault. Only naturally
aligned, single-access LDR/STR or LDUR/STUR operations with a simple
immediate address are eligible. The stopped PC must point into immutable
guest text. The scheduler decodes the size, direction and address again,
compares the result with the failed access and checks the live reservation,
permissions and backing budget. After a successful first touch it resumes
at that PC. Earlier writes stay visible and the next group refreshes the
shared memory view. Out-of-range addresses, protected pages, paired or
split stores and atomic faults stay fatal. A missed worker service still
runs on the parent. Engines without this extension cannot use shared
workers with sparse reservations.

In shared mode the parent also handles Darwin
[`MADV_FREE_REUSE`](https://github.com/apple-oss-distributions/xnu/blob/main/bsd/sys/mman.h)
hints inside a reservation. For a writable range of at most 16 MiB it
requests the same backing as a first write, before a worker might issue a
compound store. The hint preserves existing contents and permissions.
Large or unfulfillable requests remain advisory. `sparseReuseMappings`
counts hints that grew the backing, `sparseReuseBytes` counts cumulative
growth across discard cycles and `sparseSkippedHints` counts skips.
`sparseCommittedBytes` still tracks the high-water mark.

`sparseRounds` counts shared groups with sparse support enabled.
`sparseTouches` counts resolved lane faults, so two workers hitting one
missing page can count twice. The unit tests check both worker pools and
a partially completed pair crossing a reservation chunk boundary.

### Idle Metal buffers

A guest that has called `contents` can still run on shared workers. The
scheduler checks the guest address, allocation length, host backing and
live storage handles of every mapped buffer. The vector engine checks
each complete external region in guest address order before installing
a worker view. Eligible storage includes standalone cached buffers,
managed staging allocations and disjoint host-visible shared heap ranges.
Each heap placement must identify its live heap and complete page-rounded
extent. All live ranges on the heap, including unmapped textures, are
checked for overlap. The cached identity table is invalidated on CPU
view creation, release or placement changes. Queue activity is checked on
every reuse. Heap aliases, Metal no-copy loans, unknown loans, partial
mappings and active graphics or readback work disqualify a group.
A GPU command still runs on the parent. A change of backing retires the
old view before any worker can execute. Older engines without
`congeal_sync_v2` keep the previous restrictions.

When the Metal change journal covers every revision, the scheduler
can validate up to 32 edited identities against the sorted heap and host
ranges of the last accepted view. It removes old extents in a private
copy before looking for overlaps with either neighbor. This includes
placements without CPU mappings. Missing revisions, changed heap
identities and larger edits force full range checks. A rejected view
never replaces the published index. `incrementalRangeChecks` counts
accepted incremental updates. The native address checks still cover
every external mapping on every change of mapping generation.

When two or more resident views need a refresh, the native pool can update
them in parallel. This requires `congeal_refresh_v1`, whose parent-side
lookups only read the frozen mapping table. Older engines and first-time
registrations refresh serially. All views must join before the new generation
is published or a rejected group is discarded. `parallelRefreshViews` and
`refreshOverlapNanoseconds` measure this work separately from ARM64 execution.
The lifetime CPU times of private Windows threads include both activities.
After all native lanes stop, private engines can release their translation
caches concurrently. The scheduler joins every release before the parent
can retire its borrowed memory. `parallelViewCloses` counts those views,
and `sharedCloseNanoseconds` measures pool shutdown separately from
work during the game.

Dispatch data roots hold ordinary guest allocations. A group may use them
only while every loan matches the Dispatch owner's table and fits both the
original allocation and its live backing. The parent remains parked until
the workers stop. Subranges retain the root. A failed check rejects the
group before execution, even on a cached mapping. `dispatchDataRounds`
counts completed groups with at least one such loan outstanding.

`mappedRounds` and `mappedSlices` count executions with one or more eligible
mappings present. `peakSharedMappings` counts the most simultaneous mappings.
These counters cannot establish that a particular worker accessed a buffer.
Run `tests/shared_buffers.py --workers --backend <DLL> --gpu <adapter>`
with the current vector engine for a direct check. Four ARM64 workers
increment a word 400,000 times in total, then the test checks Vulkan
copies in both directions. Shared and managed storage passed on the
RTX 4060 Laptop GPU. The placed buffer variant also checks a separate
guard allocation on the same heap. See the [Unity checks](Game-Engines.md#shared-workers)
for two interactive examples.

### CPU checks

Run `python -B tests/guest_shared.py` with `LIBUNICORN_PATH` set to the
new engine directory. The contention tests use two, four and eight ARM64
threads updating one counter through LDADDAL and LDAXR/STLXR. Other checks
cover stale views, protection changes, thread identities, denied guest
mappings and failure after a visible write. For an application control add
`--shared-workers --parallel-workers 4 --cycles-threads 4 --cycles-samples 32`
to the Blender CPU test below. Compare against the same guest with only
`--cycles-threads 4 --cycles-samples 32`. Both tests require the same
unmodified Blender release, backend and CPU engine.

An A–B–B–A run on Windows x64 used four guest CPUs in every process.
A ran cooperatively and B used four resident workers. Blender 4.5.18
rendered its factory scene at 256 × 256 with 32 samples and two bounces.
Both engines ran the same ARM64 slices and used zero GPU dispatches.

| Run | Blender time at sample 32 (s) | Process (s) | Shared slices |
| --- | ---: | ---: | ---: |
| A | 14.42 | 43.282 | 0 |
| B | 9.57 | 35.922 | 725 |
| B | 9.79 | 36.437 | 715 |
| A | 13.70 | 40.297 | 0 |

Mean time to the last sample dropped from 14.06 s to 9.68 s (1.45×).
Mean total time including startup and saving fell 13.4%. Both B runs
reached four overlapping engines and neither fell back. All four decoded
RGBA buffers had SHA-256
`ac79406360da04db8e9c129f51ea056dbd3c5c41a518372ebf92767478a659d2`.
This small local comparison covers the CPU renderer only. See the
[separate Cycles Metal check](Cycles-Metal.md) for GPU execution.

A separate A–B–B–A check with the private stack update and no concurrent
game or compiler job produced the same RGBA digest. Times to sample 32
were 12.26, 10.35, 10.55 and 12.32 s. Total process times were 37.859,
35.656, 35.438 and 36.703 s. The mean time to sample 32 improved from
12.29 to 10.45 s (1.18×). End-to-end time fell 4.65%. The shared runs
committed 849 and 867 slices with four concurrent engines and no replay or
fallback. In their overlapping work, 12.50 and 13.33 worker CPU seconds
fit into 4.93 and 5.09 wall seconds. Serial startup and output still dominate.

### Qwen CPU completion

```powershell
python -I -B tests/llama_parallel.py --archive $Archive --model $Model `
  --engine $Engine --backend $Backend --gpu 4060 --threads 4 --out $NewDirectory
```

Use the [b13743 macOS ARM64 archive and Qwen2.5 0.5B Instruct Q4_K_M
model](Llama-Metal.md). Pass an unused output directory, or add `--verify`
to check a completed run without launching the app. The optional
`--guest-bin` reuses an extraction after validating it against the release.

On the same machine the CPU-only completion generated the same 16 tokens
in all three runs. The prompt, answer digest, release files, model, thread
counts, zero dispatches and GPU time are checked. Generation rates come
from llama.cpp and exclude prompt processing. These single-run results
are specific to the prompt and model.

| Guest threads | Host engines | Generation (tokens/s) | Process (s) |
| ---: | ---: | ---: | ---: |
| 1 | 1 | 1.20 | 33.125 |
| 4 | 1 | 0.90 | 37.953 |
| 4 | 4 | 1.47 | 24.859 |

### Native Windows worker pool

The shared scheduler now submits each group through one native call.
One lane runs on the calling thread. Up to seven persistent Windows
threads run the other lanes without Python callbacks. Each lane restores
and saves a separate CPU context. A service miss records the interrupt
and stops that lane. The parent validates the address and executes the
pending service only after every lane has stopped. A failed pool allocation
keeps the Python worker path. The report distinguishes `nativeRounds` and
`nativeTraps` from the totals for all shared groups.

For a controlled comparison, add `--compare-pools` to the CPU-only
`tests/llama_parallel.py` run above. It starts two controls, then four
fresh processes in Python, native, native, Python order. For the Cycles
command above, use `--python-worker-pool` for the first and last shared
runs. Use the same engine and inputs throughout. Pool selection only
affects shared workers.

| Workload | Python pool | Native pool | Process mean, Python → native |
| --- | ---: | ---: | ---: |
| Qwen2.5 0.5B, 4 guest threads | 1.79, 1.86 tokens/s | 2.26, 2.28 tokens/s | 22.961 → 20.937 s |
| Cycles CPU, 4 guest threads, 32 samples | 10.13, 10.33 s | 10.03, 10.28 s | 35.141 → 35.039 s |

These runs used the same Windows x64 laptop and engine as the jump
cache test below. All six Qwen completions were byte-identical, including
the single-thread (1.17 tokens/s) and four-thread cooperative (1.05)
controls. The native pair completed 6,776 shared rounds and 24,021 slices.
The two native Cycles runs completed 419 groups and 1,654 slices. All four
Cycles images had identical RGBA bytes. Every shared trial reached four
overlapping engines, with zero shared fallbacks and zero replayed slices.
The 24.4% mean generation gain is specific to this short CPU prompt.
The change in Cycles time is smaller than the observed run-to-run spread.
Windows thread CPU times are coarse and should be interpreted in aggregate.

### Checked Accelerate calls

The next vector build accepts contiguous `vDSP_vadd`, `vDSP_maxv` and
`vDSP_vsmul` on the original engine and resident workers. Each operation
reads at most 4,096 floats per operand into private scratch space before
writing the complete destination. The normal handler covers other strides,
ineligible mappings, NaN operands and signed-zero ties in the maximum.
The worker reports include the committed vector calls in `inlineVectorCalls`.
The isolated snapshot path keeps these operations on the original CPU.

In the initial completion test each mode used 13,402 native vector calls.
Rates in table order were 1.21, 0.92 and 1.76 tokens/s. The four-engine
run made 13,859 guest context switches, down from 19,973 in the preceding
run. All three answer digests matched the original reference.

## Isolated workers without shared RAM

- The host pauses the canonical machine and saves the next FIFO contexts.
  A native engine runs each bounded slice with its own registers, stack
  view and clock. On first access, the worker copies ordinary guest RAM
  with its original permissions. Read-only pages can be shared as input.
- Only the scheduler publishes writes. It commits in order and checks
  every subsequent read set against earlier changes. A conflict, invalid
  mapping, raw trap or page budget exhaustion discards that slice and its
  successors. Discarded work resumes from the original context. Disjoint
  data sharing one page can still cause a conservative rejection.
- A worker can call a small set of checked imports through a private table
  on the vector engine. These include finite scalar math, the current
  pthread identity and access to live pthread keys or already initialized
  thread-local variables. The private table also accepts a zero receiver
  for `objc_msgSend`, `objc_retain`, `objc_release` and
  `objc_retainAutoreleasedReturnValue` with no pending return claim. It
  carries no method pointers, object state or reference counts. A nonzero
  receiver or super send traps before dispatch. `committedNilImports`
  includes only calls in accepted slices. Only the scheduler can publish
  results or counts.
  ARM64 byte loops use the same checked memory view as other guest code.
- Other imports stop at the service instruction. The original engine
  handles callbacks, synchronization and cleanup. A return from the main
  callback ends the group. GPU-backed pages, active JIT writes and the
  per-thread stack bounds cell stay on the serial path.
- Eligible work may include the main context during a noninteractive
  computation. With main-thread window priority, a runnable UI thread
  keeps the normal path. Instruction observers and block sampling require
  the serial scheduler.
- Each host worker reuses a private CPU and timer. At the end of a slice
  every mapping and temporary hook is removed. The one permanent import
  hook is cleared of guest context and counters. Faults discard the engine.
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
`committedScalarImports` excludes every discarded call, including a later
thread reading a page changed by a preceding thread in the same group.

### Native Metal ownership messages

The checked dispatch can learn an immutable retain or release selector
for a concrete Metal resource kind with a live native ownership slot.
Only that kind can use the selector. A class change clears both learned
masks. Shared lanes use atomic compare-and-exchange on the same count and
stop on pending encoder holds, overflow or the last reference. Weak
clearing, cleanup and guest overrides remain on the parent. Each lane
records at most 32 messages before draining its diagnostic history.
`inlineResourceSends` includes the shared subset `committedResourceSends`.
Heap and shared-event ownership tags are outside the encoder binding range.

The Metal texture constructor publishes the original buffer and parent
guest tokens only after it holds their lifetimes. A checked `buffer` or
`parentTexture` send can then teach the corresponding immutable selector.
A nil result has a distinct validity bit. Unpublished objects, pending
encoder holds and mutable selectors take the ordinary path. Detachment or
object data replacement clears both links. These getters share the bounded
message history, with separate `inlineTextureLinks` and
`committedTextureLinks` counters. No getter changes a reference count.
The constructor can also publish a texture's immutable format, width and
height when they fit the owner slot. Workers can answer checked queries
from these fields. `committedTextureQueries` counts those messages.

A buffer can publish its immutable storage mode and the guest token of its
owning heap after the backing reference is held. A standalone buffer uses
a separate valid encoding for a nil heap. A live heap can publish its size.
Buffer creation publishes the logical byte length. A lane can use it
once the `length` selector has passed the ordinary checks. A
successful `contents` call on eligible host-visible storage can publish
the guest address. This never exposes a native pointer. The first mapping,
borrowed storage and actual Vulkan allocations stay on the parent.
All five getters check the concrete kind, selector and owner slot.
Detaching storage, replacing object data or retiring a slot clears the
published values. `inlineStorageQueries` includes `committedStorageQueries`
on shared workers.

After a checked host `+alloc`, each shared lane can reserve one fresh
`MTLCommandBufferDescriptor` using the aligned arena cursor. It writes
only the class pointer to guest memory. The lane records initialization,
retention policy and error options privately. When every lane has stopped,
the scheduler publishes its object and message history before a service
can consume the descriptor. Cross-lane sends, invalid arguments, overrides
and final release still require a parent turn. `commandDescriptors` and
`commandDescriptorSends` count allocations and messages on those lanes.

A register-only Mach uptime read can also run inside an open private
autorelease pool. Clock calls that store into guest memory still drain it.

### Block capture lifetimes

Shared workers can dispose a non-final reference to a forwarded
`__block` cell. They read the forwarding pointer through the checked
guest memory API, then use an atomic compare-and-exchange against a
bounded snapshot of at most 128 live cells. Every lane uses the same
snapshot. Only the parent can allocate a cell, perform the final decrement
or run a guest destructor. Unknown or unreadable cells return to the
original service. The snapshot is published only after all lanes stop.
`committedBlockDisposals` also includes byref helper flags 131 and 135,
which need no ownership change.

### Returning from a service

When two ready threads have each recently executed at least 4,096 blocks,
a shared worker's unfinished import can get a short turn on the parent.
The normal handler completes first. The scheduler then resumes the exact
resulting PC, including a redirected callback, or honors a blocked wait.
The same service is never retried after completion. Predictions use the
checked return target so independent callers of one stub do not share a
short-slice prediction. `shortServiceTurns`
counts this choice. Pending ARC, UI priority, short budgets, JIT writes
and a group cooldown keep the ordinary parent quantum for compute pairs.

A committed peer reaching the head of the queue may use that turn for
its pending service. `joinedServiceTurns` counts these compute pairs.
`joinedWaitTurns` separately counts direct handoffs for an unexecuted
condition wait, semaphore wait or sleep, even during compute backoff.
The original service validates arguments and owns all blocking, deadline
and mutex state. No service runs before its thread's turn.

During a graphics workload a long parent continuation can become ready
after several short host calls. When another ready thread recently did
substantial work, the parent checks its interrupt counter at the existing
4,096-block timer ticks. Two uninterrupted intervals allow a single yield
at a translated block entry. The thread retains its PC and register state,
including flags. It takes an ordinary turn if no pair is available. Pending
ARC, UI priority, JIT writes, profiling and short service turns disable the
probe. `computeStops` counts yields. `computeSlices`, `computeLongSlices`
and `computeBlocks` describe work actually resumed on a shared engine.
When a peer is already at a compute boundary, one quiet interval suffices
to join it. `earlyComputeStops` counts those earlier stops. The scheduler
prefers confirmed work. If a confirmed slice would otherwise run alone,
it can use one peer whose previous turn reached at least 16,384 blocks.
A pending service, a pending ARC return or a recent short-start miss
excludes that peer. `predictedPartners` counts these opportunities and
`confirmedPartners` counts partners reaching 4,096 blocks without a hint
exit. `unpairedCompute` counts serial resumptions. If a pair traps on a non-wait
service, its callers can execute the service and continue on the parent at
their own FIFO turns without an extra round trip through the queue. The
normal PC and callback rules apply. `computeServices` counts these turns.

Two threads that recently exhausted their YIELD quotas can become busy
at the same time. The parent checks for two full intervals after a spin
exit even when the other thread's last sample was short. Consuming any
YIELD quota or taking an import interrupt restarts the interval count.
The original deadline and hint budget still apply. `spinComputeStops`
counts these transitions. `spinComputeSlices`, `spinComputeLongSlices`
and `spinComputeBlocks` are subsets of the corresponding compute totals.

### Condition variables on shared workers

Before starting a group the scheduler freezes the addresses of sleeping
condition waiters and marks every address with a timed waiter. A wait
stops before releasing its mutex, so no new waiter can join the group.
Signals and broadcasts for untimed waiters reserve an ordered slot in a
128-entry log. A notification also arms the group's YIELD limit so a
spinner cannot assume the sleeping thread is already running. Once all
lanes have stopped the scheduler delivers those records in order through
the usual wake and mutex reacquisition path, before any new wait.
A full log, a timed waiter or an unsupported address keeps the original
service. Isolated execution receives no snapshot. `committedEmptyNotifies`
counts addresses with no waiters at entry. `committedQueuedNotifies`
counts logged notifications, including broadcasts to the same queue.

### Bulk LibSystem transfers

The translated short-copy loop still handles requests through 4 KiB.
For larger memcpy, memmove, bzero and zero-valued memset calls up to
1 MiB, the existing checked RAM mover validates both full spans before
any store. Overlap uses memmove semantics. A hook, missing mapping,
nonzero fill, disabled gate or unsupported range retains the service
path. Shared calls count towards `committedBulkCalls`. Isolated
workers cannot publish a transfer.

### Repeated Metal heap queries

After the built-in Metal service returns a buffer size and alignment, the
ordinary ARM64 send can reuse both results from a 1,024-slot host table. The
receiver, registered selector, full byte length and options must all match.
A collision or pending graphics operation takes the ordinary path. Class
registration and the device's final release invalidate the table. The
parent is parked while shared workers read it. The workers have private
counters and cannot call the driver. Isolated workers receive no table.
`inlineHeapQueries` includes the shared subset `committedHeapQueries`.
The parent can reuse the exact pair during buffer placement, counted by
`reusedPlacementRequirements`. It still checks the device, storage mode,
cache policy, offset, capacity and allocation limits. Only the normal
constructor creates the backend handle and publishes its lifetime.

### Import state on a parked worker

Each engine owns one disabled draw journal. No worker route can enable it.
This avoids allocating a 16,480-byte journal on every dispatch. A shared
slice borrows the scheduler's live-key bitmap and the selected guest
thread's descriptor array as read-only metadata until join. TSD values
still use checked guest memory. The next submission binds its own thread
even if it runs on the same engine. Counters stay with each result, and
speculative snapshots keep their own copies of the lookup tables.

### Reusing private translations

Each shared guest thread prefers the engine it used on its previous
submission. The scheduler first reserves those engines in queue order,
then assigns displaced guests to the remaining slots. Only the freshly
synchronized prefix is eligible, including when the group shrinks.
A retired pool loses all preferences. This leaves each translation cache
private and keeps the native pool's engine-to-worker association intact.

After the join the parent puts results back in scheduler order before
resolving faults, servicing traps or publishing messages. The same ordering
applies to the fallback thread pool. `sameEngineSlices` counts returns to
the previous engine and `reassignedSlices` counts placements that differ
from queue position. The two can overlap. Neither measures cache hits.

### Choosing runnable shared peers

The shared scheduler can look past a pending host call, suspended peer or
already committed slice. It inspects up to eight queued peers for small
pools. The original queue still determines when to process a stop, service
or exit. A group that skipped a peer cannot fall back to speculative replay.
Isolated workers still require a consecutive queue prefix.

With live Metal mappings, a service return in fewer than 512 blocks can
defer that starting PC for 128 scheduling opportunities. The table holds
at most 256 entries. If the same return PC repeatedly reaches the same
condition, semaphore or sleep call in fewer than 512 blocks, its delay
doubles up to 2,048 opportunities. Repeated returns that reach the same
mutex, reader/writer or unfair-lock unlock trap in fewer than 64 blocks
use a cap of 1,024 opportunities. `repeatedUnlockBackoffs` counts these
extensions. Another service target restarts the delay. A sample of at
least 512 blocks clears the prediction. These delays only
apply to worker selection. Normal serial turns and wait deadlines continue.
Two previously long slices can pass a group cooldown. When a long slice
has more eligible peers than slots the scheduler checks up to eight peers,
preferring long work over a previously short peer. Unmeasured threads
keep their place, and the runnable queue is unchanged.
A short YIELD loop gets its ordinary turn when other producers are queued.
When all runnable threads join the pool they can wake each other directly.
If selection leaves a queued thread out, `skippedPartialSpins` counts the
short spinners removed from the proposed group.
These choices only affect which engine takes the next turn.

`selectedPastHead` counts committed groups that passed the first queued peer.
`largeOverlapSeconds` measures intervals when at least two committed slices
each visited 4,096 or more translated blocks and neither exited on YIELD.
`largeOverlapRounds` counts groups with any such interval. Both measures
can include spinning or OS preemption. They cannot establish CPU utilization.

## Spin waits and thread lifetime

On the original engine the optional YIELD hook counts hints within a slice
only when another guest context is ready. Normally 32 hints return control
to the scheduler at the next instruction. During mapped graphics work, two
consecutive short hint exits keep a spinner on the original engine and
increase this quota in steps up to 512, counted by `extendedSpinTurns`.
The ordinary slice clock and foreground deadline remain active. A slice
doing other work clears the streak. WFE, WFI, exclusive accesses and
barriers retain their previous behavior. Engines without this extension
still use the normal timer. `scheduledYields` counts these voluntary
returns on the canonical machine.

The scheduler reserves at most 128 thread slots and 512 MiB of aggregate
stacks. Under pressure it can retire a fully exited, joined or detached
pthread and reuse its address slot with a freshly mapped stack. It keeps
thread identities unique and preserves joinable tasks, service queues and
stacks backing Metal buffers. `createdThreads` includes the main thread.
`guestThreads` counts retained slots and `recycledStacks` counts removals.

An ARM64 llama-bench b13743 CPU run with four guest threads, stories15M
Q4_0, 32 prompt tokens and four generated tokens created 153 threads over
the lifetime of one process. It previously stopped at the 128th slot. The
new scheduler recycled 25 slots and completed with both one and four host
engines. The four-engine run took longer on that small model, including
replays at synchronization barriers.

## Reproducing the checks

Build the vector engine as in [the setup guide](Launcher.md#setup).
Run from the repository root in PowerShell.

```powershell
$env:LIBUNICORN_PATH = (Resolve-Path target/guest-engine/vectors).Path
python -B tests/guest_parallel.py
python -B tests/guest_parallel.py --bench 80000000 5
python -B tests/guest_parallel.py --bench-imports 2000000 5
```

The test runs four ARM64 pthreads and joins them using the real import
gate. It checks the sum of each range in both registers and guest RAM.
Separate cases cover shared increments, LSE atomics, a dependent reader,
permissions, TSD, external mappings, page budgets, the primary return and
exactly-once imports. In the first five-run check on an i9-13900HX, elapsed
medians were 435 ms with one engine, 264 ms with two, and 157 ms with four.
That result describes a compute loop with independent outputs.

After adding the private import table, five-run medians on the same laptop
with the vector engine were as follows. Each benchmark has four independent
guest threads. The mixed loop calls `pthread_self` and `cos(0)` once per
iteration and checks all 16,000,012 calls, return values and guest RAM.

| Guest loop | One engine | Two engines | Four engines | Speedup at four |
| --- | ---: | ---: | ---: | ---: |
| Integer sum | 444.5 ms | 248.7 ms | 141.0 ms | 3.15× |
| Identity and scalar math | 257.5 ms | 150.1 ms | 83.8 ms | 3.07× |

These numbers describe the loops only. Compare application performance
using the same guest CPU count and image or token checks.

A larger Cycles CPU check with `--cycles-threads 4 --cycles-samples 32`
produced identical 256 × 256 RGBA bytes at one and four host workers.
The first pair took 40.75 and 41.27 seconds, respectively. The latter run
only committed 70 of 223 attempted slices and overlapped 29 ms. That
workload still benefits little from the isolated execution path.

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

### Timed ARM64 import returns

On the x64 vector build, a standard `svc #0x81; ret` at a registered
import can occupy one translated block. The normal decoder emits the RET
and includes it in invalidation. Only an inline hit can fall through.
A miss takes the original interrupt with the PC at the return instruction.
The helper checks the live stop address even when the complete stub was
cached earlier. Single stepping, extra observers, nonstandard returns
and ordinary engines retain the separate paths. An inline hit therefore
counts one fewer block visit. Compare elapsed time and completed work
alongside block counts when changing engines.

A short paired check against the preceding engine on one x64 laptop
measured the following cycles per call. Each row used four alternating
pairs of 524,288 iterations after warmup. The percentage is the median
paired change. These figures describe dispatch costs only.

| Workload | Previous | Combined | Paired change |
| --- | ---: | ---: | ---: |
| Message to nil | 44.78 | 40.04 | −9.8% |
| Release nil | 49.54 | 43.28 | −10.9% |
| Thread-local lookup | 57.54 | 45.38 | −15.5% |
| cosf | 50.15 | 44.34 | −11.6% |
| Short snprintf | 275.13 | 274.69 | −0.2% |

## Fixed branches

The optional engine registers contiguous, internally owned read/execute
text from mapped Mach-O segments. Within a registered segment, a fixed
cross-page branch can use QEMU's tracked direct-jump mechanism. It unlinks
incoming edges before a host write, permission change or unmap. Dynamic
destinations, non-registered mappings and guests with instruction tracing
keep the existing lookup. Engines lacking the registration API still work.

Fresh shared CPUs also register the parent's verified text after mapping
synchronization. The engine checks permissions, extents and the backing
address independently for every range. The private import page and
external buffers are excluded. Only the parent can change borrowed RX
bytes, which retires all affected workers. Every CPU keeps separate
translation blocks. `workerTextRegions` reports counts per engine in the
last pool, including after shutdown. Older builds report zeros.

A pinned worker microbenchmark compared the two versions with 1,048,576
iterations in four alternating pairs. The paired median change was −31.2%
for a direct cross-page call and −49.9% for a direct branch. Both were
faster in all four pairs. These measurements exclude startup and worker
submission. They measure the branch loops only.

With a separate trusted previous engine directory in `$previous`, run

```powershell
python -I -B tests/guest_dispatch.py target/guest-engine/vectors --reference $previous --cases text-call text-branch loop direct blr --pairs 12 --iterations 1750000
python -I -B tests/guest_dispatch.py target/guest-engine/vectors --reference $previous --cases worker-call worker-branch --pairs 4 --iterations 1048576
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

## Repeated guest memory mappings

Metal buffer access, sparse heap faults and thread scheduling keep changing
the address space. The vector engine maintains an ordered list of currently
allocated RAM offsets alongside the size-ordered block list. It searches for
a sufficiently large non-overlapping gap in one pass. The memory topology
builder uses binary search to skip earlier ranges before applying the usual
overlay and clipping rules. These changes preserve the permission checks,
memory listeners, translation invalidation and independent worker views.

The [memory differential](../tests/guest_memory.py) includes shuffled
allocations with mixed sizes, externally backed RAM, protected middle pages,
partial remaps and reused gaps. It checks stores, loads and protection faults
against the reference engine at 1 KiB and 4 KiB page sizes. On the test machine
10,452 comparisons and 864 independent checks passed.

A local pair of [Director's Cut](Game-Engines.md#unreal-engine-5) runs with
the same Python sampling enabled reached the menu at 182.98 and 137.98 s.
The complete 49-frame replay took 306.50 and 220.59 s. Both passed the
visual and input checks using the cooperative scheduler.

The scheduler publishes two 64-bit stack bounds on each change of guest
thread. The updated engine writes them to the fixed private helper cell
on a stopped CPU, invalidating the affected translations while keeping the
mapping read-only for the guest. It refuses external storage, unaligned
intervals, shared immutable text registrations, snapshots and unexpected
mapping layouts. A live check of the physical page's translation list
skips invalidation when the bounds are only data. An executable use of
that page still invalidates affected code, including a block crossing the
page boundary. Older engines retain the existing checked host write.
Tests at three page sizes check guest loads, failed guest writes and rejected
intervals and external mappings, bringing the independent checks to 888.

With this additional change the 49-frame replay reached the menu at
111.55 s and finished in 176.22 s. All eight captured surfaces and six
input events passed the same checks. That is 42.5% less elapsed time than
the first run, with only 0.39 FPS between presentations 24 and 49. These
are instrumented single runs. The scene and frame timing vary across starts.

### Incremental edits of ordinary RAM

For a direct RAM address space the engine now keeps the page table
uncompressed so individual mappings can change in place. Insertions and
deletions update the ordered address ranges and the matching page table
entries. Deletion can move the last section into a free slot. The engine
updates its index, clears the most recent lookup and performs the standard
TCG listener commit. A subsequent small insertion into a freed large leaf
builds a new subtree. The engine rebuilds the full map if node growth
exceeds its budget.

Subpages, MMIO, snapshots, nested containers, extra region observers,
overlays and ambiguous ranges retain the upstream path. The topology
tests compare guest RAM, borrowed buffers, mixed page sizes, permission
changes, sparse churn and reuse of a large slot against the wheel. The
combined check covered 10,749 comparisons and 888 independent cases.

```powershell
python -I -B tests/guest_dispatch.py target/guest-engine/vectors --reference $previous --cases maps-32 maps-160 maps-384 maps-768 --pairs 8 --iterations 524288
```

Each timed operation maps an external 4–64 KiB buffer, makes it read-only,
restores write access and unmaps it. The example runs 32 operations per
sample with 32, 160, 384 or 768 disjoint live ranges. Across eight pairs
per case on one logical CPU, median paired cycles fell 36.4%, 78.8%,
89.2% and 97.4%. The benchmarks isolate host mapping cost. In the
instrumented Director's Cut run, menu time changed from 111.55 to 107.84 s,
and all 49 presentations took 166.95 s instead of 176.22 s. Input and
visual checks passed. This single comparison saw a 5.3% reduction in
total time. Event timing and draw counts vary between runs.

### Clearing populated jump cache entries

Each worker CPU has a private cache of 65,536 translation pointers. Mark
a group of 16 pointers at every cache publication and clear only populated
groups on a full flush. Per-page and individual invalidations still clear
their original entries. The table key, instruction permissions and memory
listener commit are unchanged. A stale mark can only cause extra clearing.

Using the same mapping benchmark with the incremental engine as reference,
eight paired runs per size reduced median cycles by 93.3%, 92.6%, 90.7%
and 89.7%. Plain branch, TLV and math cases showed mixed changes within
about 3.2%. The instrumented UE5 test passed all checks again at 98.02 s
to the menu and 152.14 s for 49 frames. Presentations 24–49 averaged
0.47 FPS. Tests comparing the ARM64 CPU and memory state against the
reference also passed.

`tests/guest_memory.py` fills every group at 1 and 4 KiB guest page
sizes, then checks full flushes, sparse refills, remapping, replacement
instructions and return PCs. This brings memory coverage to 27,173 wheel
comparisons plus 888 independent cases.

### Bounded guest region queries

The vector engine can now snapshot only the mappings that intersect a
half-open interval. Two binary searches bound the result. Returned rows
keep the original inclusive endpoints and permissions. The scheduler
takes a copy before a caller can unmap or split one of those ranges.
The prior enumeration remains available for older engines, snapshots,
out-of-range queries and large results. Sparse first touches, stream
reads, buffer borrowing, worker import validation and stack retirement
use this query. Nothing is cached across changes to the guest map.

On an instrumented 49-frame Director’s Cut run the full enumerations
dropped from 51,193 to 14. These last 14 were the profiler counting
mappings at specific frames. Wall time went from 161.97 to 95.53 s
and the menu from 100.61 to 64.48 s. Both runs passed the same eight
image checks and six input events. Throughput from presentation 24 to
49 was approximately 0.82 FPS in the second run. The first run spent
52 s in full enumerations. Profiling overhead, scene timing and variable
allocation counts contribute to the elapsed difference.

The independent memory checks now include 1,614 interval queries against
full region snapshots at 1, 4 and 16 KiB page sizes, bringing the total
to 2,502 independent cases plus 27,173 wheel comparisons.

### Large direct RAM tables

With a 1 KiB guest page, the generic I/O slot check stopped incremental
insertions at 1,024 sections. The all-RAM dispatch can use a 16-bit
multipage slot because its TLB entries store the RAM offset, not an
encoded I/O section. Only direct whole-page RAM sections use the wider
limit. The generic I/O path, permission checks and TLB invalidation stay
unchanged. The new test creates 1,610 mappings and checks CPU loads,
stores, external backing, slot reuse, read-only faults and removal across
the boundary. The engine passed 2,529 independent cases and 27,173
comparisons with the wheel.

```powershell
python -I -B tests/guest_dispatch.py target/guest-engine/vectors --reference $previous --cases maps-1k-1022 maps-1k-1024 maps-1k-1280 maps-1k-1600 --pairs 8 --iterations 524288
```

With 1,022 to 1,600 live mappings, the measured lifecycle cost dropped
from 2.96–7.01 million to 29–37 thousand thread cycles per operation.
All 32 pairs favored the new implementation. The reference here is the
preceding build with bounded queries. The separate UE5 replay spent
0.277 s mapping 8,075 external buffers, down from 8.006 s for 8,079.
Total time was 84.05 s and the menu appeared at 58.53 s. Presentations
24–49 took 25.047 s, approximately 1 FPS. The replay passed all eight
image checks and six input events with no pipeline failures. These are
individual instrumented runs with a cooperative guest scheduler.

### Integer register pairs

The x64 vector engine checks the entire 8 or 16 byte span of a plain
little-endian AArch64 LDP or STP against one TLB tag. A hit issues two
ordered host accesses. An unaligned crossing, tagged entry or miss uses
the existing slow accesses in guest order, with the instruction's own
fault PC. The first store can survive a fault on the second word. A
failed load cannot publish a partial pair. Sign-extending loads, repeated
load destinations, single stepping and data observers keep the ordinary
path. The branch lookup checks the AArch64 and single-step flags together
and the two hot lookup helpers are aligned independently.

```powershell
python -I -B tests/guest_memory.py target/guest-engine/vectors
python -I -B tests/guest_dispatch.py target/guest-engine/vectors --reference $previous --cases direct blr text-call text-branch loop pair-64 pair-32 pair-stack tlv release-nil cosf --pairs 20 --iterations 2500000
```

Against the preceding vector build on the i9-13900HX, the paired median
cycle cost dropped 21.2% for one 64-bit store/load pair, 20.2% for 32-bit
and 33.0% for three pairs in each direction. All three won 20/20 trials.
The two unregistered call controls dropped 2.9% and 2.4%. An empty loop
cost 1.5% more. The instrumented UE5 input replay took 84.17 s versus
84.14 s, effectively unchanged. No game-level speedup is implied.
The memory suite compared 36,801 cases against the wheel and ran 2,533
independent checks including a data observer installed after warmup.

### Short integer and string formatting

On the scheduler's ARM64 engine, an eligible `snprintf` can now return
without stopping at the Python service. This covers ASCII literals, `%%`,
`%s` and plain signed, unsigned and hexadecimal integers. The checked
helper reads up to 16 Darwin variadic arguments from the guest stack.
It stages up to 127 output bytes, commits one checked write and returns
the full length even when the destination is truncated. It never passes
a guest format string to a host formatter. Unsupported formats, observers,
pending render or descriptor operations and cross-page strings take the
existing service path. A compute encoder can stay armed because every
grid, argument and byte payload needed at flush time is already copied.
See `inlineFormatCalls` in the process report.

```powershell
python -I -B tests/guest_dispatch.py target/guest-engine/vectors --reference $previous --cases snprintf --pairs 12 --iterations 16384
```

The paired median for a short label and integer fell from 112,131 to
393 cycles per call on this host (12/12 wins). In an ABBA comparison
of [Qwen2.5 7B](Llama-Metal.md#qwen25-7b-on-a-discrete-gpu) with 64 output
tokens, the previous engine decoded at 6.03 and 6.24 tokens/s and the
updated one at 7.15 and 7.70 tokens/s. The mean process time fell from
32.52 to 30.79 s. Both updated runs handled over 41,800 calls in the
helper. All four answers matched the pinned bytes. These were untraced
SIMD32 runs, with GPU time also changing from 3.46 to 3.22 s on average.
The two paired means do not isolate the time spent in the formatter.

A follow-up profile counted 41,138 calls falling back solely because a
compute batch was active. A focused test writes formatted text into the
second half of a 216-byte argument between two sends and compares both
snapshots. It checks retained and borrowed commands, memory observers
and unsupported formats. With the same engine, input and SIMD32 settings
the four interleaved 64-token runs gave these results.

| Short format during compute | Guest tokens/s | Native tokens/s | Guest process | GPU time | Inline calls |
| --- | ---: | ---: | ---: | ---: | ---: |
| Flush first | 7.59 | 47.27 | 29.937 s | 3.226 s | 41,820 |
| Keep batch | 11.80 | 47.51 | 25.640 s | 2.577 s | 82,951 |
| Keep batch | 11.76 | 47.71 | 26.312 s | 2.507 s | 82,951 |
| Flush first | 7.69 | 47.98 | 29.078 s | 3.332 s | 41,818 |

All answers matched, with 41,472 dispatches and 384 submissions per run.
Mean decode throughput rose 54.2% and process time fell 12.0% in this
comparison. Both include changes in CPU/GPU timing.

### Allocation during compute encoding

Only host-side bookkeeping for ordinary private malloc/free operations
can run while a compute batch is open. The pending messages already own
their argument bytes. A synchronous service publishes up to 32 live
borrowed allocation bases to the arena. Free and resize check the exact
base against that set. A match, more than 32 borrows or an active zone
requires the original service. Changes to a loan take effect even if
the total count is unchanged. Guest memory growth, custom allocators
and large mmap allocations still go through the host.

`tests/guest_arena.py` verifies removal, replacement, overflow, resize,
invalid frees and render ordering. With Qwen2.5 7B, five outstanding
loans previously forced unrelated frees onto the slow path. Across two
runs the change raised `inlineAllocatorCalls` from 2,130,325 to 2,262,261
out of 2,262,261 ordinary allocation imports per process.

### Atomic memory access on shared workers

Each worker caches eight checked, writable physical spans for atomic
operations. Every hit checks the mapping generation, full width and
alignment. Both ends of an emulation slice clear the table. A permission
change, an unmap or a new mapping at the same address requires a fresh
validation. The atomic instruction and memory ordering stay unchanged.

The following [microbenchmark](../tests/guest_dispatch.py) ran one
shared CPU on a fixed host processor, with four warm-up pairs followed
by 24 pairs of 2,097,152 increments. Each result checks the old value,
final contents, loop count and return PC. The percentages use the median
of the paired ratios. All 24 pairs were faster in each case.

| Operation | Earlier cycles/op | Updated cycles/op | Paired change |
| --- | ---: | ---: | ---: |
| 32-bit LDADDAL | 30.448 | 20.805 | −32.77% |
| 64-bit LDADDAL | 33.159 | 22.357 | −32.69% |
| 64-bit LDAXR / STLXR | 53.296 | 43.873 | −17.07% |

This measures uncontended access. The [concurrency checks](../tests/guest_shared.py)
also ran both instruction families with two, four and eight actual engines.
On an RTX 4060 Laptop GPU, [buffer tests](../tests/shared_buffers.py)
verified 400,000 increments per path followed by bidirectional Vulkan
copies for shared storage, managed staging and placed buffers, with both
cached and local storage selected.

```powershell
python -I -B tests/guest_dispatch.py .\new --reference .\old --cases rmw-32 rmw-64 rmw-exclusive --pairs 24 --iterations 2097152
```

### Repeated thread-local reads

A private CPU remembers up to 16 validated, aligned guest word addresses
for the duration of an emulation slice. Each hit reloads the current eight
bytes from ordinary RW memory. Mapping changes invalidate the address.
Hooks, memory snapshots, borrowed pages and shared workers retain their
existing checks. The [scheduler tests](../tests/guest_scheduler.py) change
the offset, protect the descriptor and replace the page with both ordinary
and external storage between calls in a single slice.

On one pinned logical processor, 20 alternating pairs of 1,048,576 calls
reduced the median TLV loop cost from 59.215 to 47.673 cycles per call
(−19.83%, 20/20 pairs faster). Changes for the four controls ranged from
−2.10% to +1.41%. These are dispatch microbenchmarks.

```powershell
python -I -B tests/guest_dispatch.py .\new --reference .\old --cases tlv cosf release-nil stub blr --pairs 20 --iterations 1048576
```

The same Afterfall world was restored in alternating order. All four
runs reloaded 31 structures and 1,221 nodes, accepted 82 libraries and
performed two saves. The prior engine took 371.703 and 374.641 seconds,
the private-word cache took 371.719 and 375.610. Roughly 794 million
thread-local calls per run did not translate into a measurable overall
speedup. Presentation counts ranged from 124 to 131.

### Indirect branch experiment

The [dispatch tests](../tests/guest_dispatch.py) include a repeated BLR
and a BLR alternating between two functions, each with a different result.
Both use the same registered executable region. The [memory tests](../tests/guest_memory.py)
also switch to a different region and validate indirect calls after
eviction, rewriting, revoking access, remapping and stopping at a code hook.

An experimental single-target link using an existing QEMU patch slot
reduced cycles in the repeated BLR loop by 31.61% and the alternating
loop by 24.93% in 12 pairs. Two interleaved runs per engine on the same
laptop did not show a corresponding application improvement. The UE5
scene took 77.219 s on the baseline and 77.821 s with the candidate.
BAYSHIFT averaged 20.17 and 19.71 race FPS respectively. All eight
interaction and image checks passed at the workload level. The runtime
keeps the existing indirect lookup. The tests remain available for
future candidates.

```powershell
python -I -B tests/guest_dispatch.py .\new --reference .\old --cases text-blr text-call text-branch text-rotate blr tlv --pairs 12 --iterations 1048576
```

### Address translation table experiment

A fixed 1,024-entry data TLB in each common ARM64 EL1 mode reduced
median paired cycles per operation by 1.60% for a leaf function with
stack spills, 3.86% for three register pairs and 5.33% for a 32-page
read/modify/write loop. A 512-page working set fit the new table and
took 92.80% fewer cycles. A 2,048-page set overflowed both tables and
showed little difference. Each case used 16 pairs of 1,048,576 iterations.

Two shared-worker runs per engine in baseline/candidate/candidate/baseline
order told a different story. BAYSHIFT's race segment averaged 17.81 and
18.21 FPS, but the UE5 trial took 85.70 and 91.35 seconds respectively.
All eight trials passed the same rendering and input checks, with zero
replays and zero shared-worker fallbacks. The runtime retains the adaptive
TLB. The `frame-call` case checks the return value, restored register,
stack pointer and spilled word alongside the existing page tests.

```powershell
python -I -B tests/guest_dispatch.py .\new --reference .\old --cases frame-call pair-stack pages-32 pages-512 pages-2048 --pairs 16 --iterations 1048576
```

### Quantized integer dot products

On AVX2 hosts, the ARM64 vector and indexed forms of `SDOT` and `UDOT`
widen the input bytes to signed or unsigned words before multiplying.
Pair sums and horizontal additions use 32-bit lanes. This avoids early
16-bit saturation. The final accumulation wraps modulo 2³². A 64-bit
result clears the upper lanes. The original helpers remain available
when the host lacks 256-bit vector support.

The [engine test](../tests/guest_engine.py) checks 2,600 signed and
unsigned cases against an independent integer reference and the stock
engine. They include all indexed lanes, all operand alias patterns,
extreme products, accumulator overflow, preserved source registers and
unchanged FPSR. The full comparison covered 12,127,926 cases.

| Instruction | Before, cycles/op | AVX2, cycles/op | Median paired change |
| --- | ---: | ---: | ---: |
| SDOT vector | 14.264 | 2.480 | −82.75% |
| SDOT indexed | 20.193 | 2.349 | −88.47% |
| UDOT vector | 14.429 | 2.511 | −82.64% |
| UDOT indexed | 19.749 | 2.350 | −88.35% |

Each row uses four independent accumulators and 20 alternating pairs
of 1,048,576 iterations. All 80 pairs favored the new translation.

```powershell
python -I -B tests/guest_dispatch.py .\new --reference .\old --cases sdot sdot-index udot udot-index frame-call pair-stack --pairs 20 --iterations 1048576
```

The unmodified ARM64 llama-completion b13743 CPU test used the same
Qwen2.5 0.5B Q4_K_M 16-token prompt and no GPU dispatches. Two runs
per build and thread count used old/new/new/old for one thread and the
reverse order for four. All eight transcripts matched the pinned output.

| CPU configuration | Before, tokens/s | AVX2, tokens/s | Mean total time before → after |
| --- | ---: | ---: | ---: |
| One guest thread | 1.19, 1.24 | 1.56, 1.57 | 32.68 → 26.95 s |
| Four shared native workers | 2.07, 2.28 | 2.84, 2.73 | 21.37 → 18.41 s |

Mean decode throughput improved by 28.8% on one thread and 28.0% on
four. With the new translation the four-worker rate was 1.78× the
one-thread rate. Native groups reached four concurrent engines, with
7.04 and 7.49 seconds of overlap and 24.91 and 26.31 seconds of summed
worker CPU time. Neither build had any shared-worker fallback or replay.

### Keeping attention reductions on their ARM64 workers

The same b13743 CPU completion exposed two distinct causes of handoffs.
The initial path rejected the negative infinity in causal masks. It also
required writable RAM for both inputs to a vector sum even when the first
input was a read-only weight. Checking only the final answer or total
number of inline calls can miss this problem. The original engine may
serve the request after the lane has already stopped.

* A maximum can include either infinity. Addition still defers to the
  ordinary service for opposite infinities, as well as NaNs. Scaling
  stays finite-only and reduction results of either zero sign still
  take the reference path.
* Read-only data is accepted for bounded vector inputs only. The worker
  pointer mapper now propagates the read-only flag into its memory view
  before publication. A single live RW section is still required for the
  entire output. Executable sources, incomplete spans and active memory
  observers disable this path. No host pointer is returned to guest code.
* The two-worker test verifies zero native traps in addition to exact
  sums and unchanged shared input. It fails if the normal engine handles
  the operations on behalf of the workers.

Two interleaved ABBA / BAAB sequences compared the dot-product engine
above with the same engine plus these changes, using four native workers.
All eight runs generated the pinned 16-token answer without GPU work,
shared fallback or replay. These are means of four runs per build.

| Qwen2.5 0.5B Q4_K_M | Before | After |
| --- | ---: | ---: |
| Decode, tokens/s | 2.8925 | 3.3425 |
| Total elapsed, s | 18.074 | 17.144 |
| Inline vector operations | 13,402 | 27,682 |
| Worker service traps | 1,958.25 | 132.75 |
| Shared groups | 3,336.25 | 538.75 |
| Summed worker CPU, s | 24.92 | 30.10 |

A separate trace went from 1,368 addition and 456 maximum traps to
zero for both. Throughput rose 15.6% while elapsed time fell 5.1%.
The workers spent 20.8% more aggregate CPU time. These figures include
busy waits and do not establish improved energy efficiency.

### CPU placement for shared workers

On a hybrid Windows processor, `--prefer-performance-cores` now includes
the private threads created for a shared ARM64 pool. An earlier implementation
set a [Windows CPU Set preference](https://learn.microsoft.com/en-us/windows/win32/procthread/cpu-sets)
on the caller alone. A diagnostic run found that the three native pool
threads had no selection and often ended their slices on efficiency cores.
One logical processor per physical performance core worked best in a short
comparison against the original policy, a shared set containing both SMT
siblings and separate per-lane core assignments.

The pool uses [CoreIndex and Group](https://learn.microsoft.com/en-us/windows/win32/api/winnt/ns-winnt-system_cpu_set_information)
from the Windows topology. When the pool is smaller than the eligible
physical core count, the launch thread and private workers request the
same set with one logical processor per physical core. Larger pools keep
the caller-only preference and leave the private threads to Windows. The OS chooses where each
thread runs. Each worker checks its own group, mask and explicit assignments.
Existing process or thread assignments, uniform hosts and unavailable APIs
leave placement unchanged. Guest CPU count, priorities and the system power
plan are unchanged. The launch preference is cleared on exit and pool
threads end with their guest.

`cpuPlacement.selected` counts logical processors selected for the caller.
`parallel.nativeWorkerPreferences` counts private pool threads with a
successful preference request. Neither measures simultaneous execution.
Use `maxConcurrentEngines` and `overlapSeconds` for that.

The same four-thread Qwen2.5 0.5B control used the same guest, vector DLL
and native pool for both policies. Eight runs alternated ABBA then BAAB,
restoring the original caller-only policy for A. No block profiling, CPU
sampling or GPU dispatches were active. The prompt and 16 generated tokens
were identical, with four concurrent engines and no shared fallback or replay.

| Mean per run | Caller only | Shared preference |
| --- | ---: | ---: |
| Decode, tokens/s | 3.2575 | 4.2075 |
| Elapsed, s | 17.684 | 15.610 |
| Summed worker CPU, s | 30.918 | 23.988 |
| Shared groups | 549 | 475.5 |
| Overlapping wall time, s | 8.106 | 6.237 |

Decode improved by 29.2% and worker CPU time fell by 22.4%. The shorter
overlap accompanied a shorter run. A separate ten-run sweep of 2, 4, 8,
12 and 25 ms maximum shared slices kept the original 25 ms default.
Shorter slices required more scheduling groups and failed to improve
mean decode throughput.

On this eight-performance-core system the same policy applied to all
eight workers regressed from 3.89 to 3.29 tokens/s in an ABBA comparison.
A second eight-run comparison tried every SMT sibling on those cores.
It averaged 3.88 versus 4.96 tokens/s for the caller-only control, with
a particularly slow 1.96 tokens/s run. The final rule leaves both
saturated pools and systems with fewer eligible cores on the earlier
placement policy. All eight engines can still run concurrently.

Blender 4.5.18 provides a second control. The four-worker, 32-sample
Cycles CPU cube took 10.13 and 10.29 s to render under the old policy
versus 9.53 and 9.73 s with the shared preference (ABBA order).
Total process time averaged 35.32 versus 33.46 s. Summed worker CPU
time fell from 12.39 to 9.91 s. All four images had the same RGBA
digest with no GPU dispatches, shared fallbacks or guest replay.

### Dispatch controls after 0.5

The memory differential includes 3,192 more FP and SP cases across
colliding pages, permission changes and remaps. The dispatch harness
also measures an Objective-C message to nil independently of release.
These are controls for two experiments that did not qualify for use.

In 16 paired runs a cached stack TLB slot improved frame calls by 2.53%
but slowed thread-local access by 2.22%. Addressing the instruction
budget relative to the CPU environment improved frame calls by 1.40%
but regressed nil messages by 2.28%, text calls by 2.16% and 32-bit
atomic updates by 5.43%. Both experiments passed the correctness
checks. The default engine retains the earlier translations.

### Guest comparison calls and ARC handoff

The fast LibSystem path now runs the bounded `bsearch` loop on ARM64.
It calls the original comparator, uses the signed low 32 bits of its
result and keeps one entry in the current thread's comparison stack.
A short or misaligned guest stack, a wrapping range or a singleton
keeps the individual host callbacks. Range and nesting limits are
unchanged. `lab_compare_done` counts actual trips through the gate.
The tests check visit order, duplicate keys, misses, saved registers,
a nested search from a `qsort` comparator and invalid arguments.

In a first eight-run BAYSHIFT experiment, one run failed the no-fallback
check when a worker had an outstanding ARC return. Such a worker may
now execute ordinary ARM64 code in shared RAM with **all** its import
predicates disabled. Its first service traps before execution, leaving
the pending object for the canonical CPU. Other lanes keep their own
tables. `pendingArcSlices` tracks these restricted slices. Tests in
both worker pools exercise independent claims and a nil call that
consumes a pending return while the other three lanes stay inline.

With the same scheduler on both sides, eight interleaved BAYSHIFT runs
(ABBA BAAB, two workers, 160 presents each) passed including the
offline checks. Each had zero shared fallback and zero replay. These
runs did not themselves hit a pending ARC slice. Median whole-run time
went from 15.696 to 14.407 s with guest-side search, down 8.2%.
Median host thread CPU time went from 13.875 to 12.250 s, down 11.7%.
Median race rate was 16.96 vs 16.53 FPS. The gain is in total work,
with no demonstrated improvement to steady-state frame rate.

### Empty autorelease pools

The import bridge can reserve a fresh autorelease pool entirely on the
native side of the ARM64 engine. The Objective-C form learns the host
class and constant selector addresses from a successful ordinary
allocation. Method overrides, unresolved selectors, changes to the
class registry, retained objects and unexpected messages keep their
checked paths. The function form uses the full returned token as its
key. A pop with a different token cannot close the current pool.

The bridge never takes a guest pointer as a host address. It advances
the existing allocation cursor only in mapped space and publishes
every object and token size, even when a pool has already closed.
An unfinished allocation or an open pool becomes a regular runtime
object before the next host call, context switch or error. Each run
holds at most 128 rows. A stack records nested Objective-C and function
pools. A separate send log preserves the order of alloc, init and release
messages even if several pools close in the opposite order.

A shared worker can use a private pool log and a snapshot of the selector
guards. It reserves aligned addresses from the existing host cursor with
a bounded atomic compare-exchange. The parent stays parked and no lane
can grow the heap, follow an object pointer or edit allocator metadata
beyond that cursor. After joining, the scheduler publishes each open pool
on its originating thread before resuming a slow service. Pending ARC
claims and speculative workers cannot reserve pools. See
`parallel.committedPoolImports` for worker completions.

A worker can also record one `release` of an empty `NSAutoreleasePool`
opened on that pthread in an earlier turn. The scheduler checks the top
of the stack, class, selector and sole reference before dispatch and
again at join. A child, weak observer, overridden method or deallocator
keeps the release on the host. The scheduler removes the old top before
publishing any new pools. `parallel.committedEmptyPools` counts these
releases within `parallel.committedPoolImports`.

A shared worker can perform a checked heap size query, a texture link
read or a nonfinal resource reference change inside a pool run. These
operations cannot inspect or retain a pool object. Each lane appends
their positions to its existing 384-entry message log. The scheduler
preserves their order with respect to pool creation and release when
publishing the diagnostic history for that lane. A full log stops the
worker before the affected reference count or return registers change.
The parent still handles unknown resources, a final release or a missed
device query. No Vulkan call is made on a worker.

`inlinePoolMessages` and `inlinePoolFunctions`
are included in the ordinary Objective-C totals. See the
[allocator and lifetime tests](../tests/guest_arena.py).

With the same binaries, caches, two shared CPUs and guest search loop,
an ABBA comparison toggled just this path in the native import table.
All four Director's Cut runs verified 49 presentations, six pointer
events, eight readbacks, the 3D menu and the Recruits panel. The
optimization handled 496,277 and 499,227 Objective-C pool messages.

| UE5 elapsed time | Original | With pool runs | Change |
| --- | ---: | ---: | ---: |
| Full test | 87.141 s | 76.680 s | −12.0% |
| Host thread CPU | 77.266 s | 67.367 s | −12.8% |
| Through the menu sample | 59.891 s | 53.508 s | −10.7% |
| First to last present | 44.352 s | 36.414 s | −17.9% |

These are two runs per configuration on one laptop. The last row spans
48 frame intervals including loading and interaction, about 1.32 FPS
with the optimization. The game remains well below real-time speed.

Eight interleaved BAYSHIFT trials (ABBA BAAB, 160 presents) exercised
the push and pop functions. Median time fell from 13.899 to 13.094 s
and the median race rate rose from 17.35 to 18.88 FPS (+8.8%).
The four optimized runs recorded a median of 117,333 inline pool
function calls. All twelve game runs and their offline checks passed
without shared fallback or replay.

### Clocks on shared workers

A committed worker can sample Mach uptime, Darwin nanosecond clock
IDs, `clock_gettime` and `gettimeofday`. UTC uses the same 100 ns
Windows clock as the interpreter. Uptime requires a verified epoch and
an exact integral tick scale. The two output structures use the checked
16-byte guest write. Unsupported clock IDs, CPU clocks, pending ARC
returns, memory hooks and page-boundary misses keep the parent service.
Isolated speculative workers never sample time.

`committedClockCalls` counts the worker subset of `inlineClockCalls`.
`committedTimevalCalls` counts only the timeval subset, including
the corresponding syscall event exactly once. In a two-worker UE5
test 1,172 clock calls completed on shared CPUs, including 683 timeval
writes. A BAYSHIFT run completed 97,592 worker clock calls. Both passed
the interaction, image and concurrency checks. Polling frequency varies
with scheduling. These are coverage counts.

`inlineUnsafeClaims` tracks the separate LibSystem pass-through for
`objc_unsafeClaimAutoreleasedReturnValue`. If a thread has an ARC
handoff to consume, the parent processes the import as usual.

### Thread-local descriptor collisions

Each thread now keeps 128 checked descriptor, offset and result triples
(3 KiB, previously 1.5 KiB). Every fast hit still re-reads the offset
from current guest memory. Workers copy only their own thread's table.
The scheduler tests cover a pair of descriptors that used to alias,
a true collision in the new table and a replacement after changing
the mapping or offset.

Two instrumented UE5 runs counted 65,551 and 11 direct-map collisions
respectively. The number of `_tlv_bootstrap` services entering Python
fell from 76,497 to 11,012. The 49-frame scene passed with both sizes
and in an additional uninstrumented run with 128 entries. Run times
varied enough that this comparison establishes a reduction in host
calls only.

### Arithmetic and texture experiments

`tests/guest_engine.py` checks 35,856 independent 32- and 64-bit addition
and subtraction cases against Python integers. It reads NZCV, the destination
and the results of subsequent carry and overflow consumers. The input matrix
includes register aliases, discarded writes, sign extension and shifted
immediates. `tests/guest_dispatch.py` also accepts `flags-32` and `flags-64`
for paired measurements.

A trial x86-64 lowering kept the result, carry and overflow together. Two
synthetic loops used 4.99% and 10.24% fewer cycles per operation in the
median of 24 pairs. The 49-frame UE5 replay took 76.195 s with the current
engine and 74.157 s with the trial. BAYSHIFT went from 11.125 to 11.344 s
and from 23.53 to 22.52 FPS during the race. These game figures are medians
of two runs per build, ordered A/B/B/A with two shared workers.

A separate Objective-C texture getter experiment took 70.000 and 70.727 s
in UE5, and 11.242 and 11.024 s in BAYSHIFT using the same order. All 16
game runs passed. Neither change showed a consistent end-to-end benefit.
Both experiments were dropped. The arithmetic checks remain in the suite.

### Strong references in application allocations

The native `objc_storeStrong` path can now clear a reference or update
one aligned word in private, non-executable read/write memory outside
the active stack and guest heap. The translated engine checks the current
mapping before accessing the word. A new object is retained before the
write, the old one is released afterwards and a failed write rolls back
the retain. A final release, a pending GPU completion or an unknown object
keeps the original service. The legacy interrupt handler retains its
stack and heap restriction. Remapped external buffers, snapshots and
memory hooks still exercise the fallback.

Eight runs of the 160-frame BAYSHIFT race used two shared workers in
B/A/A/B/A/B/B/A order. A is the previous bridge and B is the new one.
Each build used the same vector engine and Vulkan DLL.

| Median of four processes | A | B |
| --- | ---: | ---: |
| Inline strong stores | 6 | 28,209 |
| Host thread CPU | 10.664 s | 10.172 s |
| Process wall time | 12.133 s | 11.547 s |
| Race interval | 20.50 FPS | 22.72 FPS |

All eight runs passed the input and image checks, including offline
verification. There were no shared fallbacks, replays or pipeline
failures. The race frame rates varied from 20.37 to 21.79 on A and
from 21.33 to 24.93 on B. Race time excludes loading.

### Routing host Objective-C messages

After guest method lookup, host instances send retain, release, autorelease
and retainCount to the common ownership code. This keeps final release,
pool teardown and weak references on their original paths. The runtime
also asks the owning Metal implementation first for selected pipeline
descriptors and texture links. At this stage buffer and parent texture
references were read on each send. The later native ownership path tracks
these links separately from the scalar texture cache. Other
frameworks can still handle unknown selectors.

On one Windows laptop, two shared workers ran each game in A/B/B/A order
with warm caches. The candidate also enabled checked short pattern fills,
which served zero calls in each UE5 run and two per BAYSHIFT run. These
figures measure the two changes together. All eight runs and offline
checks passed.

| Median of two runs per version | Before | After |
| --- | ---: | ---: |
| Director's Cut, 49 frames with startup | 75.203 s | 68.649 s |
| Director's Cut, parent thread CPU | 65.359 s | 59.711 s |
| Director's Cut, menu milestone | 53.320 s | 47.500 s |
| BAYSHIFT, 160 frames with startup | 11.625 s | 11.500 s |
| BAYSHIFT, race segment | 22.31 FPS | 23.20 FPS |

The UE5 runs all used 806 render pipelines, 64 compute pipelines and
3,103 dispatches. The small BAYSHIFT difference needs more samples before
drawing conclusions. The tests check guest overrides on descriptors,
linked textures and ownership calls, changes to returned objects, fallback
selectors, weak slots and nested autorelease pools.

### Shared mapping refresh and short pattern writes

Workers merge the two sorted address lists when refreshing guest mappings.
A smaller group refreshes only the engines that will execute. Each idle
engine must synchronize with the latest parent generation before rejoining,
even when the parent address space has not changed since the previous
group. The native entry guard independently rejects stale generations.
`deferredViewSyncs` counts each unneeded lane refresh at a generation change.
When the parent exposes, retires or places a Metal resource it records the
changed handle in a host-only journal. A complete sequence since the last
successful refresh allows the scheduler to recheck just those identities.
It still checks all live heap intervals, including unmapped textures, all
host ranges and current GPU activity. A gap, ownership change or more than
4,096 edits forces full validation. `updatedBufferTables` counts successful
incremental checks. `reusedBufferTables` counts unchanged revisions.
The scheduler continues to validate every borrowed buffer. It never maps
guard pages into the workers. Use `tests/guest_dispatch.py` with
`--cases sync-64 sync-768 sync-1536` to time a single changed region.

For `memset_pattern16` up to 128 bytes, the bridge reads a complete
pattern before issuing one checked write. A constant may reside in
readable executable memory. The destination must be ordinary writable
data. Isolated workers leave this call to the parent.

A 49-frame Director's Cut smoke test recorded 22,830 short fills including
705 on shared workers, plus 21,965 shared unfair-lock calls. All eight
image checks and six pointer events passed with no shared fallback,
replayed slice or pipeline failure. This is a functional check.

### Vertex descriptor resets

A nil assignment to an unobserved vertex attribute or buffer layout
leaves the slot empty. The first read creates the default object. An
existing slot keeps its token and gets fresh defaults so that earlier
references still observe the reset. `deferredVertexDefaults` counts the
empty resets. After a checked array getter the parent can handle up to
64 repeated getters and nil assignments to the same descriptor's live
arrays in native code. `batchedVertexCalls` counts those sends. The run
drains in order before a slot read, copy, mutation or context switch.
Non-nil replacements, out-of-range indices, guest overrides on either
class or an ancestor and unknown selectors keep the usual dispatch path.

### Recording render calls on shared workers

A checked call on an unretained render encoder identifies its current
guest pthread. At a shared turn the scheduler rechecks that thread,
the open encoder, the command epoch and the borrowed pipeline. Each lane
gets its own copy of the live vertex and fragment slots and a private
command log. A lane can read known resource identities and bounds. It
cannot add references to the command or change another lane's slots.
Inline bytes are copied from checked memory at the send, including when
the source is on the caller's stack.

At join the owner publishes the accepted prefix in order, registers
each new borrowed resource once and invalidates stale parent slot state.
A changed owner, unsupported selector, invalid offset or possible final
release returns control to the ordinary service. Commit still validates
borrowed identities. `parallel.committedRenderSends` counts messages in
these logs. They already contribute to the render batch counters.

The host can also record checked resource getters between encoder sends,
preserving their position in the diagnostic history. A pending hold still
requires ordinary dispatch. `interleavedResourceQueries` is a subset of
the texture and storage counters. Constructors can publish the device
and logical size before a buffer's first binding. A new texture can
publish its device after acquiring the backing references. Dropping the
storage clears this information.

### Render pass access on shared workers

A checked Objective-C send can publish a pass, its color array or an
individual attachment in a bounded table. Rows hold guest identities
and values for ordinary host implementations. Materializing a lazy slot,
changing a texture reference and replacing a child still happen on the
host. These operations invalidate the old row, as do falling to zero
references and changing the method tables.

Workers can read a published parent or array concurrently. A worker
claims an individual mutable attachment for the rest of the round with
a single compare-and-exchange. A second lane stops before its conflicting
send. The host applies journaled writes before processing any trapped
service. A full journal, missing selector or cache collision goes back
to checked dispatch. A hit on lane zero counts toward `committedPassSends`
along with hits on private lanes. `batchedPassSends` also includes the
serial engine.

### Synchronous Metal builds on a shared scheduler

When a guest worker directly requests a render pipeline and another guest
can run, Congeal can park the caller at its Objective-C import. A bounded
host pool receives the native device and function handles plus a private
copy of the descriptor fields. The owner retains the inputs. A worker
copies any thread-local backend error before returning. Only the original
guest pthread can publish the result, write the error slot, touch ARC or
continue past the call. Shutdown destroys abandoned results. Main-thread
requests, nested sends, reflection that needs a synchronous result and
calls during a scheduled graphics handler use the original path.

The optional `metalBuilds` report separates outstanding requests, actual
overlap between backend calls, CPU time on build workers and idle time
waiting for a result when no guest can run. A resumption after peer work
can include time in the ready queue. `parallel.privateWorkerCPUNanoseconds`
lists the Windows CPU times of the private ARM64 threads including their
dispatch overhead. Lane zero already contributes to `hostThreadNanoseconds`.
Do not add `committedCPUSeconds` to those counters. It samples the same
threads during translated slices. Short intervals can be below the
resolution of the Windows CPU clock.

### Guest execution during a Vulkan wait

An updated vector engine exports `congeal_wait_guard_v1`. When native shared
workers are enabled, a direct guest command-buffer commit can park at the
service boundary after submitting a single batch. The scheduler first checks
for eligible continuations in a bounded prefix of the run queue. If there
are none, the submitter waits in place and increments `skippedEmpty`.
A new peer or a verified compute continuation can qualify immediately.
Other peers whose most recent turn visited fewer than 4,096 blocks stay
in the FIFO until normal execution refreshes their estimate.
`skippedShortPeers` counts candidates, including multiple per commit.
After Metal memory has been mapped, an estimate alone can only use a
worker with a current memory generation and buffer table.
`congeal_generation_hint_v1` reads the map revision during the original
commit import. It cannot authorize a refresh. The authoritative generation
stays unavailable until the parent has stopped, and a map change between
the two checks requires revalidation. Older engines conservatively skip
predicted work during the import. The report
counts bypassed candidates in `skippedColdPeers`. A command that has
already completed or failed increments `skippedTerminal` and follows the
ordinary checked wait on the caller.

Each Metal queue compares the union of overlapped intervals with setup
and return time. After two predicted-only handoffs that fail to cover
that cost, skip one eligible prediction. Repeated misses extend this to
two, four and at most eight. A handoff that covers its cost resets the
delay. `costBackoffs` counts delays armed and `skippedCost` counts the
waits left on the ordinary synchronous path. This prediction filter
does not apply to new threads or confirmed compute work.

A separate filter accounts for stale private memory views. If two
handoffs cannot cover the time spent updating views, subsequent waits
can use just the already synchronized prefix. The filter samples again
after one, two or at most four opportunities. It leaves the other threads
in place for an ordinary shared round and always admits new threads.
`refreshedHandoffs` and `refreshNanoseconds` include view construction
and synchronization inside these handoffs. The latter is part of
`handoffNanoseconds`. `refreshBackoffs` counts delays armed and
`deferredColdPeers` counts the candidates removed during those delays.

For a guarded group, lane zero waits on the original thread. Up to three
peers on a four-lane pool can run ordinary
ARM64 code during the wait. They keep their positions in the ready queue.
Unsupported services still trap before execution. Their machine state and
import journals are committed once, after the join. The submitting thread
then checks status, advances event values and runs its own Metal handlers.
Only the caller can perform final releases after joining the lanes,
grow the arena, allocate Vulkan resources or submit other GPU work.
Unretained command references remain live until all lanes join.

The pool revalidates its memory views before launching. Each private CPU
flushes its TLB and installs a one-shot barrier covering the full address
range of all external mappings, including any holes between them. A TLB
fill, native atomic operation or inline data import that touches this range
must observe completion before obtaining a usable address. Sparse memory
and Objective-C services still require the parked parent. The completion
event also shortens a running slice at the next normal block-clock check.
The original synchronous path handles older engines, failed preflight,
split commands, copies requiring additional host synchronization and
reentrant calls.

`submissionWorkers` records these groups separately from ordinary shared
rounds, which require at least two guest engines. Its overlap is the union
of worker intervals within the host's native wait, clipped at each lane's
first external access. It excludes hint exits. The large variant also
requires 4,096 block visits per slice. Neither interval estimates GPU
occupancy or time saved. Handoff time includes preparation and joining.
Worker CPU samples are a subset of the private thread totals.
