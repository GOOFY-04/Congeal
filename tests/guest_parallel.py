"""Validate real ARM64 pthread slices through the ordinary Darwin scheduler."""
import json
import statistics
import struct
import sys
import time
import unittest
from types import SimpleNamespace

from guest_scheduler import CODE, RETURN, RIGHT, X0, LR, SchedulerGuest
from parallel import Parallel, Slice, Snapshot
from unicorn.arm64_const import UC_CPU_ARM64_MAX

DATA = 0x60000
SUM = (0xf9400001, 0xd2800002, 0x8b010042, 0xf1000421, 0x54ffffc1,
       0xf9000402, 0xaa0203e0, 0xd65f03c0)
INC = (0xf9400001, 0x91000421, 0xf9000001, 0xaa0103e0, 0xd65f03c0)


def machine(workers, count, words, value, shared=False, *, limit=256):
    vm = SchedulerGuest(cpu_model=UC_CPU_ARM64_MAX)
    vm.code(512, *words)
    vm.uc.mem_map(DATA, 4096 * count, 3)
    scheduler = vm.scheduler
    for i in range(count):
        address = DATA if shared else DATA + 4096 * i
        vm.uc.mem_write(address, struct.pack('<Q', value if shared else value + i))
        vm.worker(512, address)
    if workers > 1:
        scheduler.parallel = Parallel(workers, page_limit=limit)
    return vm


def join(vm):
    scheduler = vm.scheduler
    try:
        started = time.perf_counter()
        for ident in reversed(range(2, len(scheduler.threads) + 1)):
            handle = scheduler._handle(scheduler.threads[ident])
            vm.uc.reg_write_batch([(X0, handle), (X0+1, RIGHT), (LR, RETURN)])
            scheduler.run(vm.stubs['_pthread_join'], RETURN, 20_000_000)
            if vm.uc.reg_read(X0) or not scheduler.threads[ident].joined:
                raise AssertionError('join failed')
        elapsed = time.perf_counter() - started
        results = [t.result for t in list(scheduler.threads.values())[1:]]
        return results, elapsed, scheduler.parallel.report() if scheduler.parallel else {}
    finally:
        if scheduler.parallel:
            scheduler.parallel.close()


def measure(workers, count, value):
    vm = machine(workers, count, SUM, value)
    actual, elapsed, report = join(vm)
    expected = [n*(n+1)//2 for n in range(value, value+count)]
    stored = [struct.unpack('<Q', vm.uc.mem_read(DATA + i*4096 + 8, 8))[0] for i in range(count)]
    if actual != expected or stored != expected:
        raise AssertionError((expected, actual, stored))
    return elapsed, report


class ParallelTests(unittest.TestCase):
    def test_independent(self):
        _, report = measure(4, 4, 4_000_000)
        self.assertGreaterEqual(report['committedSlices'], 4)
        self.assertGreater(report['committedBlockVisits'], 100_000)
        self.assertGreaterEqual(report['maxConcurrentEngines'], 2)
        self.assertGreater(report['overlapSeconds'], 0)

    def test_shared_write_replayed(self):
        vm = machine(4, 4, INC, 100, shared=True)
        values, _, report = join(vm)
        self.assertEqual(values, [101, 102, 103, 104])
        self.assertEqual(struct.unpack('<Q', vm.uc.mem_read(DATA, 8))[0], 104)
        self.assertEqual(report['conflictingSlices'], 1)
        self.assertEqual(report['replayedSlices'], 3)

    def test_main_return_does_not_publish_later_workers(self):
        vm = machine(2, 1, INC, 77)
        vm.uc.reg_write_batch([(X0, 48), (LR, RETURN)])
        try:
            vm.scheduler.run(CODE+64, RETURN, 2_000_000)
            self.assertEqual(vm.uc.reg_read(X0), 55)
            self.assertEqual(vm.scheduler.parallel.report()['mainReturns'], 1)
            self.assertEqual(struct.unpack('<Q', vm.uc.mem_read(DATA, 8))[0], 77)
            self.assertIsNone(vm.scheduler.threads[2].context)
        finally:
            vm.scheduler.parallel.close()

    def test_read_after_write(self):
        # The reader changes no page. Checking only its write set would accept stale data.
        vm = machine(2, 2, INC, 55, shared=True)
        vm.code(640, 0xf9400000, 0xd65f03c0)
        vm.scheduler.threads[3].pc = CODE + 640
        values, _, report = join(vm)
        self.assertEqual(values, [56, 56])
        self.assertEqual(report['conflictingSlices'], 1)

    def test_protected_read_after_private_write(self):
        # A discarded speculative increment is never visible to the replay.
        vm = machine(2, 2, (*INC[:3], 0xf9480000, 0xd65f03c0), 77, shared=True)
        vm.stack_bounds_address = DATA + 4096
        values, _, report = join(vm)
        self.assertEqual(values, [vm.scheduler.threads[i].stack for i in (2, 3)])
        self.assertEqual(struct.unpack('<Q', vm.uc.mem_read(DATA, 8))[0], 79)
        self.assertEqual(report['committedSlices'], 0)
        self.assertEqual(report['replayedSlices'], 2)

    def test_atomic_increment(self):
        # mov x1, #1 / ldaddal x1, x2, [x0] / mov x0, x2 / ret
        vm = machine(4, 4, (0xd2800021, 0xf8e10002, 0xaa0203e0, 0xd65f03c0), 55, shared=True)
        values, _, report = join(vm)
        self.assertEqual(values, [55, 56, 57, 58])
        self.assertEqual(struct.unpack('<Q', vm.uc.mem_read(DATA, 8))[0], 59)
        self.assertEqual(report['conflictingSlices'], 1)

    def test_private_thread_state(self):
        # mrs x0,tpidrro_el0 / ldr x0,[x0] / ret
        vm = machine(3, 3, (0xd53bd060, 0xf9400000, 0xd65f03c0), 7)
        vm.uc.mem_map(0x90000, 0x40000, 3)
        slots = iter(range(0x90000, 0xd0000, 0x4000))
        vm.alloc = lambda size: next(slots)
        vm.abi.put = lambda addr, fmt, *nums: vm.uc.mem_write(addr, struct.pack('<' + fmt, *nums))
        vm.scheduler.publish_tsd = True
        values, _, report = join(vm)
        self.assertEqual(values, [vm.scheduler.threads[i].pthread for i in (2, 3, 4)])
        self.assertEqual(len(set(values)), 3)
        self.assertEqual(report['committedSlices'], 3)

    def test_permissions_and_short_regions(self):
        vm = machine(1, 2, INC, 5)
        vm.uc.mem_map(0xa0400, 1024, 1)
        vm.uc.mem_map(0xa0800, 1024, 3)
        vm.uc.mem_map(0xa0c00, 1024, 7)
        snap = Snapshot(vm)
        self.assertEqual(snap.fetch(0xa0401, 1), (0xa0400, bytes(1024), 1))
        self.assertEqual(snap.fetch(0xa0801, 2), (0xa0800, bytes(1024), 3))
        for address, mode in ((0xa0000, 1), (0xa0401, 2), (0xa0801, 4), (0xa0c00, 1)):
            self.assertIsNone(snap.fetch(address, mode))

    def test_page_limit(self):
        vm = machine(2, 2, INC, 5, limit=1)
        values, _, report = join(vm)
        self.assertEqual(values, [6, 7])
        self.assertEqual(report['committedSlices'], 0)
        self.assertEqual(report['replayedSlices'], 2)

    def test_external_page(self):
        vm = machine(2, 2, INC, 25)
        vm.metal_abi = SimpleNamespace(buffers={1: dict(address=DATA+4096, size=8)})
        values, _, report = join(vm)
        self.assertEqual(values, [26, 27])
        self.assertEqual(report['committedSlices'], 1)
        self.assertEqual(report['replayedSlices'], 1)

    def test_completed_import_ret_and_pending_import(self):
        # The SVC has completed. RET must not repeat it or pop a fresh call.
        vm = machine(2, 2, INC, 11)
        parallel = vm.scheduler.parallel
        thread = vm.scheduler.main
        probe = vm.stubs['_probe']
        try:
            vm.uc.reg_write(LR, CODE + 64)
            self.assertIsNone(parallel._start(vm.scheduler, thread, probe, RETURN))
            self.assertEqual(parallel._start(vm.scheduler, thread, probe + 4, RETURN), CODE + 64)
            vm.uc.reg_write(LR, RETURN)
            self.assertIsNone(parallel._start(vm.scheduler, thread, probe + 4, RETURN))
            self.assertIsNone(parallel._start(vm.scheduler, thread, RETURN, RETURN))
            self.assertEqual(dict(vm.results), {})
        finally:
            parallel.close()

    def test_engine_reuse_clears_readonly_code_data_and_faults(self):
        vm = machine(2, 2, INC, 9)
        parallel = vm.scheduler.parallel
        ctx = vm.uc.context_save()
        ctx.reg_write(LR, RETURN)
        ctx.reg_write(X0, DATA)
        local = SimpleNamespace()
        try:
            def execute(limit=256):
                return Slice(Snapshot(vm), parallel.gate, limit).execute(
                    local, ctx, CODE + 512, RETURN, 2_000_000)

            first = execute()
            self.assertEqual(first.context.reg_read(X0), 10)
            engine = local.engine
            self.assertEqual(list(engine[0].mem_regions()), [])
            vm.code(512, INC[0], 0x91000821, *INC[2:])  # Same PC, add two.
            vm.uc.mem_write(DATA, struct.pack('<Q', 40))
            second = execute()
            self.assertIs(local.engine, engine)
            self.assertEqual(second.context.reg_read(X0), 42)
            self.assertGreater(second.blocks, 0)
            self.assertEqual(first.blocks, second.blocks)
            self.assertEqual(first.context.reg_read(X0), 10)
            self.assertIsNone(execute(limit=1))
            self.assertIsNone(local.engine)
            self.assertEqual(execute().context.reg_read(X0), 42)
            self.assertIsNot(local.engine, engine)
        finally:
            parallel.close()

    def test_pending_integer_return_committed_and_replayed(self):
        for shared in (False, True):
            with self.subTest(shared=shared):
                vm = machine(2, 2, INC, 9, shared=shared)
                peer = vm.scheduler.threads[3]
                peer.resume_value = peer.arg
                peer.arg = 0
                values, _, report = join(vm)
                self.assertEqual(values, [10, 11])
                self.assertIsNone(peer.resume_value)
                self.assertEqual(report['replayedSlices'], int(shared))
                self.assertEqual(report['committedSlices'], 2-int(shared))

    def test_import_exactly_once(self):
        # mov x24, lr / mov x0, #1 / blr x22 (_probe) / ret x24
        vm = machine(2, 2, (0xaa1e03f8, 0xd2800020, 0xd63f02c0, 0xd65f0300), 0)
        vm.n = 1
        values, _, report = join(vm)
        self.assertEqual(values, [101, 101])
        self.assertEqual(vm.results[2], [1])
        self.assertEqual(vm.results[3], [1])
        self.assertEqual(report['committedSlices'], 2)


def bench(value=24_000_000, repeat=3):
    for workers in (1, 2, 4):
        times = []
        for _ in range(repeat):
            elapsed, report = measure(workers, 4, value)
            times.append(round(elapsed, 6))
        print(json.dumps(dict(workers=workers, terms=value, guestThreads=4, seconds=times,
                              median=statistics.median(times), last=report)), flush=True)


if __name__ == '__main__':
    if len(sys.argv) > 1 and sys.argv[1] == '--bench':
        bench(*map(int, sys.argv[2:]))
    else:
        unittest.main()
