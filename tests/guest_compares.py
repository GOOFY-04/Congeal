"""Exercise bounded libc comparisons on ARM64, with the Python services as controls."""

import collections
from pathlib import Path
import random
import struct
import sys
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'pebble-lab/darwin'))
from runtime import Darwin, GATE, RETURN, PC, LR, X0, MASK, u  # noqa: E402
from libsystem import LibSystem  # noqa: E402
from swift_abi import SwiftABI  # noqa: E402

LEFT, RIGHT = 0x10000, 0x20000


class Guest(Darwin):
    """Use the normal import hook without an application bundle."""

    def __init__(self, fast, *, timed=False, symbols=('strncmp', 'memcmp'), native=False, resources=False,
                 cpu_model=None):
        self.uc = u.Uc(u.UC_ARCH_ARM64, u.UC_MODE_ARM)
        if cpu_model is not None:
            self.uc.ctl_set_cpu_model(cpu_model)
        self.uc.mem_map(GATE, 65536, 5)
        self.uc.mem_write(RETURN, struct.pack('<I', 0xD503201F))
        for addr in (LEFT, RIGHT):
            self.uc.mem_map(addr, 4096, 3)
        self.window = None
        self.events = collections.Counter()
        self.recent = collections.deque(maxlen=18)
        self.frameworks = True
        self.cg = SimpleNamespace(functions=set())
        self._arg_ids = tuple(range(X0, X0 + 8))
        self._batch = None
        self.extension = LibSystem(fast_compares=fast, timed_slices=timed)
        self.extension.native_imports = native
        self.extension.native_resource_refs = resources
        self.extension.vm = self
        self.extension.get = SwiftABI.get.__get__(self)
        # Only the import entries are under test. Ignore data bindings.
        self.stdout_file = self.extension.stderr = self.extension.stdin = 0
        self.objects = {}
        self.callbacks = SimpleNamespace(deallocators=[])
        self.objc = SimpleNamespace(cls=lambda _: 0)
        self.kit = SimpleNamespace(nsstring=lambda _: 0)
        self.alloc = self.bytes = lambda _: 0
        self.stubs = self._import_stubs(symbols)
        self.extension.bind(self.stubs)
        self._hook_imports()

    def compare(self, symbol, a, b, length):
        self.uc.reg_write_batch([(X0, a), (X0 + 1, b), (X0 + 2, length), (LR, RETURN)])
        self.uc.emu_start(self.stubs[symbol], RETURN, count=8000)
        if self.uc.reg_read(PC) != RETURN or self.uc.reg_read(LR) != RETURN:
            raise AssertionError('comparison did not return normally')
        return self.uc.reg_read(X0)


class CompareTests(unittest.TestCase):
    def setUp(self):
        self.fast, self.control = Guest(True), Guest(False)

    def check(self, left, right, n):
        a, b = LEFT + 4096 - len(left), RIGHT + 4096 - len(right)
        for vm in (self.fast, self.control):
            if left:
                vm.uc.mem_write(a, left)
                vm.uc.mem_write(b, right)
        for symbol in ('_strncmp', '_memcmp'):
            fast = self.fast.compare(symbol, a, b, n)
            control = self.control.compare(symbol, a, b, n)
            self.assertEqual(fast, control, (symbol, n))

    def test_random_page_tails(self):
        rng = random.Random(1)
        for n in (0, 1, 2, 3, 4, 6, 8, 15, 16, 64, 255, 256, 257, 1024):
            for j in range(10):
                left = rng.randbytes(n)
                right = bytearray(left)
                if n and j:
                    right[rng.randrange(n)] ^= 255
                self.check(left, bytes(right), n)

    def test_terminator_and_unsigned_difference(self):
        vm = self.fast
        vm.uc.mem_write(LEFT + 4095, b'\0')
        vm.uc.mem_write(RIGHT + 4095, b'\0')
        self.assertEqual(vm.compare('_strncmp', LEFT + 4095, RIGHT + 4095, 256), 0)
        vm.uc.mem_write(LEFT, b'\0\xff')
        vm.uc.mem_write(RIGHT, b'\0\1')
        self.assertEqual(vm.compare('_strncmp', LEFT, RIGHT, 2), 0)
        self.assertEqual(vm.compare('_memcmp', LEFT, RIGHT, 2), 1)
        self.assertEqual(vm.compare('_strncmp', RIGHT + 1, LEFT + 1, 1), (-254) & MASK)
        self.assertEqual(vm.compare('_memcmp', RIGHT + 1, LEFT + 1, 1), MASK)

    def test_hook_fallback_and_limits(self):
        for symbol, limit in [('_strncmp', 1 << 20), ('_memcmp', 64 << 20)]:
            self.assertNotEqual(self.fast.stubs[symbol], self.control.stubs[symbol])
            self.assertEqual(self.fast.stubs[symbol], self.fast.extension.symbols[symbol])
            for vm in (self.fast, self.control):
                self.assertEqual(vm.compare(symbol, 0, 0, 0), 0)
                self.assertEqual(vm.compare(symbol, LEFT, RIGHT, 256), 0)
            self.assertEqual(self.fast.events[symbol[1:]], 0)
            self.assertEqual(self.control.events[symbol[1:]], 2)
            self.assertEqual(self.fast.compare(symbol, LEFT, RIGHT, 257), 0)
            self.assertEqual(self.fast.events[symbol[1:]], 1)
            with self.assertRaisesRegex(ValueError, symbol[1:]):
                self.fast.compare(symbol, LEFT, RIGHT, limit + 1)


if __name__ == '__main__':
    unittest.main()
