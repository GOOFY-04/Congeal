"""Real Unicorn preemption tests for the opt-in LibSystem scheduler."""

from collections import defaultdict
import struct
import time
from types import SimpleNamespace
import unittest

from guest_compares import Guest, LEFT, RIGHT, RETURN, X0
from unicorn.arm64_const import UC_ARM64_REG_X19 as X19, UC_ARM64_REG_LR as LR, UC_ARM64_REG_X16 as X16
from threads import Threads

CODE = 0x30000


class SchedulerGuest(Guest):
    def __init__(self, timed=True):
        super().__init__(True, timed=timed, symbols=('probe', 'usleep', 'strncmp'))
        self.uc.mem_map(CODE, 4096, 5)
        self.pools = []
        self.callbacks = SimpleNamespace(continuations=[], metal_stack=[])
        self.exit_status = None
        self.abi = SimpleNamespace(
            put=lambda addr, fmt, n: self.uc.mem_write(addr, struct.pack('<' + fmt, n))
        )
        self.scheduler = self.extension.threads = Threads(self, 0)
        self.results = defaultdict(list)
        self.delay = False
        self.pause = False
        self.tail = False
        self.restore = False
        self.n = 0
        self.uc.reg_write_batch(
            [(X19, LEFT), (X19 + 3, self.stubs['_probe']), (X19 + 5, RETURN), (LR, RETURN)]
        )
        # loop: mov x0,x23 ; blr x22 ; add x25,x25,x0 ; subs x23,x23,1 ; b.ne loop ; ret x24
        self.code(0, 0xAA1703E0, 0xD63F02C0, 0x8B000339, 0xF10006F7, 0x54FFFF81, 0xD65F0300)
        self.code(64, 0x91001C00, 0xD65F03C0)  # add x0,x0,#7 ; ret
        self.code(96, 0x91002400, 0x17FFFFE9)  # add x0,x0,#9 ; b CODE+8
        # Initialize per-thread counter and sum, preserve LR, branch to loop.
        self.code(160, 0xAA0003F7, 0xD2800019, 0xAA1E03F8, 0x17FFFFD5)
        self.code(192, 0xF9400260, 0xB4FFFFE0, 0xD65F0300)  # spin until a worker writes 1
        self.code(208, 0xD2800020, 0xF9000260, 0xD65F03C0)  # store 1 then return
        self.code(224, 0xD4001001, 0xD65F03C0)  # svc #0x80 ; ret
        self.code(240, 0xD2800000, 0xD63F02C0, 0xD65F02A0)  # join workers and return via x21

    def code(self, offset, *words):
        self.uc.mem_write(CODE + offset, struct.pack('<%dI' % len(words), *words))

    def worker(self, offset, arg):
        # pthread_create normally calls pause inside a guest trap. Test setup
        # creates all workers before run() and lets the scheduler start them.
        result = self.scheduler.call('pthread_create', RIGHT, 0, CODE + offset, arg)
        if result:
            raise RuntimeError('worker creation failed')

    def service(self, name, a, *args):
        if name != 'probe':
            return super().service(name, a, *args)
        thread = self.scheduler.current.ident
        if a == 0 and thread == 1:
            if any(len(self.results[i]) < self.n for i in range(2, 5)):
                self.scheduler.pause('join')
            return 0
        values = self.results[thread]
        expected = (self.n * 3 if thread == 1 else self.n) - len(values)
        if a != expected:
            raise AssertionError(f'import replay or bad context in thread {thread}, {a} != {expected}')
        values.append(a)
        if a == 1 and thread != 1 and all(len(self.results[i]) == self.n for i in range(2, 5)):
            self.scheduler.wake(('join',))
        if self.delay and len(values) == 2:
            time.sleep(0.075)  # Must exceed the 25 ms wall-clock slice.
        if self.pause and len(values) % 13 == 0:
            self.scheduler.call('usleep', 1, 0, 0, 0)
        if self.tail:
            return self.branch(CODE + 64, a + 100)
        if self.restore:
            self.uc.reg_write(LR, CODE + 96)
        return a + 100


class SchedulerTests(unittest.TestCase):
    def test_timed_import_resume(self):
        for action in ('normal', 'tail', 'restore', 'pause'):
            with self.subTest(action=action):
                vm = SchedulerGuest()
                vm.n = 64
                vm.delay = True
                setattr(vm, action, True)
                for _ in range(3):
                    vm.worker(160, vm.n)
                vm.uc.reg_write(X0, vm.n * 3)
                vm.uc.reg_write(X19 + 2, RETURN)
                vm.uc.reg_write(LR, CODE + 240)
                vm.scheduler.run(CODE + 160, RETURN, 8_000_000)
                self.assertGreaterEqual(vm.scheduler.switches, 4)
                for thread in range(1, 5):
                    n = vm.n * (3 if thread == 1 else 1)
                    self.assertEqual(vm.results[thread], list(range(n, 0, -1)))
                n = vm.n * 3
                extra = {'restore': 9, 'tail': 7}.get(action, 0)
                self.assertEqual(vm.uc.reg_read(X19 + 6), n * (n + 1) // 2 + n * (100 + extra))

    def test_busy_loop(self):
        for timed in (False, True):
            vm = SchedulerGuest(timed)
            vm.worker(208, 0)
            vm.scheduler.run(CODE + 192, RETURN, 2_000_000)
            self.assertEqual(vm.scheduler.switches, 2)
            self.assertTrue(vm.scheduler.threads[2].exited)
            self.assertEqual(vm.uc.reg_read(X0), 1)

    def test_deadline(self):
        vm = SchedulerGuest()
        vm.worker(208, 0)
        vm.scheduler.ready.clear()
        vm.scheduler.threads[2].wait = ('cond', 5, 8)
        with self.assertRaisesRegex(ValueError, 'timeout'):
            vm.scheduler.run(CODE + 192, RETURN, 100_000)

    def test_imports_and_syscall(self):
        for timed in (False, True):
            vm = SchedulerGuest(timed)
            for n in (6, 257):
                vm.uc.reg_write_batch([(X0, LEFT), (X0 + 1, RIGHT), (X0 + 2, n)])
                vm.scheduler.run(vm.stubs['_strncmp'], RETURN, 1_000_000)
                self.assertEqual(vm.uc.reg_read(X0), 0)
            self.assertEqual(vm.events['strncmp'], 1)
            vm.uc.reg_write(X16, 0xDEAD)
            vm.scheduler.run(CODE + 224, RETURN, 1_000_000)
            self.assertEqual(vm.uc.reg_read(X0), 78)  # Darwin ENOSYS


if __name__ == '__main__':
    unittest.main()
