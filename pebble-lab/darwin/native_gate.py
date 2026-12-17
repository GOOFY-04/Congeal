"""Register-only acceleration for trusted ARM64 command-line guests on Windows."""
import ctypes as ct
from pathlib import Path
import time

import unicorn as u
from unicorn.arm64_const import UC_ARM64_REG_PC as PC, UC_ARM64_REG_X0 as X0, UC_ARM64_REG_LR as LR
from unicorn.arm64_const import UC_ARM64_REG_S0 as S0, UC_ARM64_REG_D0 as D0
from unicorn.unicorn_py3.unicorn import uclib, uccallback

from image import require
from math_abi import parameters
from slice_clock import build

P, Q, U, I = ct.c_void_p, ct.c_uint64, ct.c_uint32, ct.c_int
SINGLE, BINARY, MATH, UNARY, SERVICE, HASH = 1, 2, 4, 8, 16, 32
# Restrict direct Swift exports to scalar arguments. The raw-buffer
# overload and all calls with guest object references stay in the VM.
HASH_ARITY = {
    '$ss6HasherV5_hash4seed_S2i_s6UInt64VtFZ': 2,
    '$ss6HasherV5_hash4seed5bytes5countS2i_s6UInt64VSitFZ': 3,
}
OBJC_CALLS = frozenset(('objc_msgSend', 'objc_msgSendSuper2', 'objc_retain', 'objc_release',
                        'objc_autorelease', 'objc_autoreleaseReturnValue', 'objc_retainAutoreleasedReturnValue',
                        'objc_autoreleasePoolPush', 'objc_autoreleasePoolPop', 'objc_opt_self'))

# These services use the same checked guest ABI as the ordinary import path.
# Only the transfer of x0..x7 and the scalar return goes through the C bridge.
SWIFT_CALLS = frozenset("""
    swift_bridgeObjectRetain swift_bridgeObjectRelease swift_bridgeObjectRetain_n swift_bridgeObjectRelease_n
    swift_retain swift_release swift_retain_n swift_release_n swift_retainCount
    swift_unknownObjectRetain swift_unknownObjectRelease swift_unknownObjectRetain_n swift_unknownObjectRelease_n
    swift_beginAccess swift_endAccess swift_allocObject swift_stdlib_random
    $s10Foundation4DataV15_RepresentationOys5UInt8VSicig
    $ss27_stringCompareWithSmolCheck__9expectingSbs11_StringGutsV_ADs01_G16ComparisonResultOtF
    $ss6HasherV5_seedABSi_tcfC $sSS4hash4intoys6HasherVz_tF $ss6HasherV9_finalizeSiyF
    $ss6HasherV8_combineyySuF $ss6HasherV8_combineyys5UInt8VF $ss6HasherV8_combineyys6UInt64VF
""".split())

# Explicit library exports only. Python's hypot uses a different algorithm.
CRT = frozenset('''acos acosh asin asinh atan atan2 atanh cbrt cos cosh exp exp2
                    fmod log log10 log2 pow sin sinh tan tanh copysign erf erfc
                    expm1 log1p sqrt'''.split())


class Entry(ct.Structure):
    _fields_ = [('function', P), ('calls', Q), ('kind', U), ('reg', I)]


class Gate(ct.Structure):
    _fields_ = [('read', P), ('write', P), ('fallback', P), ('unary', P),
                ('entries', ct.POINTER(Entry)), ('gate', Q), ('result', Q),
                ('count', U), ('pc', I), ('x0', I), ('enabled', I),
                ('batch', P), ('service', P), ('args', Q * 8), ('write_result', I)]


class NativeGate:
    def __init__(self, vm, base):
        require(vm.timed_slices and vm.scalar_math and u.__version__ == '2.1.4'
                and ct.sizeof(P) == 8 and ct.sizeof(Gate) == 160 and ct.sizeof(Entry) == 24,
                'native import ABI mismatch')
        self.vm = vm
        self.dll = ct.CDLL(str(build(Path(__file__).with_name('guest_gate.c'))))
        self.crt = ct.CDLL('ucrtbase.dll')
        self.math_calls = self.unary_calls = self.objc_calls = self.swift_calls = 0
        self.services = {}
        self.handlers = {}
        self.slots = []
        count = len(vm.imports)
        table = (Entry * count)()
        for address, symbol in vm.imports.items():
            index, rest = divmod(address - base, 8)
            require(not rest and 0 <= index < count, 'non-contiguous import stubs')
            name = symbol[1:]
            if name in vm.unary_imports:
                table[index].kind = UNARY
                self.handlers[index] = vm.unary_imports[name]
            elif name in HASH_ARITY and name not in vm.extension.functions:
                # Let the regular Swift ABI load its own runtime on first use.
                table[index].kind = SERVICE
                self.services[index] = name, True
            elif (name in OBJC_CALLS or name in SWIFT_CALLS) and name not in vm.extension.functions:
                table[index].kind = SERVICE
                self.services[index] = name, name in SWIFT_CALLS
                continue  # Count before invoking the same guest-visible service.
            elif name in vm.scalar_math.calls:
                single, binary = parameters(name)
                stem = name[:-1] if single else name
                if stem not in CRT:
                    continue
                ptr = ct.cast(getattr(self.crt, stem), P)
                table[index] = Entry(ptr, 0, MATH | int(single) | (BINARY if binary else 0),
                                     S0 if single else D0)
            else:
                continue
            self.slots.append((name, table[index]))

        # Keep the same exception propagation as Unicorn's hook_add wrapper.
        # ctypes never passes a guest-provided pointer to either callback.
        self.fallback = uccallback(vm.uc, ct.CFUNCTYPE(None, P, U))(self._fallback)
        self.unary = uccallback(vm.uc, ct.CFUNCTYPE(None, P, U, Q))(self._unary)
        self.service = uccallback(vm.uc, ct.CFUNCTYPE(None, P, U))(self._service)
        self.state = Gate(ct.cast(uclib.uc_reg_read, P), ct.cast(uclib.uc_reg_write, P),
                          ct.cast(self.fallback, P), ct.cast(self.unary, P), table, base, 0,
                          count, PC, X0, 0, ct.cast(uclib.uc_reg_read_batch, P), ct.cast(self.service, P))
        hook = ct.c_size_t()
        err = uclib.uc_hook_add(vm.uc._uch, ct.byref(hook), u.UC_HOOK_INTR,
                               ct.cast(self.dll.import_trap, P), ct.byref(self.state), 1, 0)
        if err:
            raise u.UcError(err)
        vm.uc._congeal_gate = self

    def refresh(self):
        # A fork child must exec immediately. ARC can claim a pending value
        # only on the next import. Timed slices poll any attached window.
        system = self.vm.extension
        self.state.enabled = int(getattr(system, 'fork_state', None) is None
                                 and not system.threads.current.pending_return)

    def _fallback(self, uc, number):
        if number == 0xffffffff:
            raise RuntimeError('failed to write an ARM64 import result')
        self.state.enabled = 0
        self.vm._trap(uc, number, None)
        self.refresh()

    def _unary(self, uc, index, value):
        self.state.enabled = 0
        try:
            self.state.result = self.handlers[index](value)
        except Exception:
            name = self.vm.imports[self.state.gate + 8*index][1:]
            self.vm.recent.append((hex(uc.reg_read(LR)), name, hex(value)))
            raise
        self.state.enabled = 1
        if time.monotonic() >= self.vm.extension.threads.slice_end:
            uc.emu_stop()

    def _service(self, uc, index):
        vm, state = self.vm, self.state
        state.enabled = 0
        name, swift = self.services[index]
        vm.events[name] += 1
        if swift:
            self.swift_calls += 1
        else:
            self.objc_calls += 1
        args = state.args[:]
        try:
            result = vm.service(name, *args)
        except Exception:
            vm.recent.append((hex(uc.reg_read(LR)), name, *(hex(x) for x in args[:4])))
            raise
        if name in HASH_ARITY and getattr(vm.abi, 'lib', None) is not None:
            # The first call just completed through the checked Python path.
            # The ABI object owns the DLL for the lifetime of this guest.
            entry = state.entries[index]
            entry.function = ct.cast(getattr(vm.abi.lib, name), P)
            entry.reg = HASH_ARITY[name]
            entry.kind = HASH
        if getattr(vm.callbacks, 'deallocators', None):
            # The block trampoline snapshots the return registers before branching.
            if result is not None:
                uc.reg_write(X0, result & ((1 << 64)-1))
            vm.callbacks.drain_deallocators()
        elif result is not None:
            state.result = result
            state.write_result = 1
        self.refresh()
        if time.monotonic() >= vm.extension.threads.slice_end:
            uc.emu_stop()

    def pending_calls(self):
        # A stdout import can emit a checkpoint before the current slice
        # returns. Read native increments in place, without flushing events
        # or changing the state of the import bridge.
        math = unary = swift = 0
        for _, entry in self.slots:
            if entry.kind == UNARY:
                unary += entry.calls
            elif entry.kind == HASH:
                swift += entry.calls
            else:
                math += entry.calls
        return math, unary, swift

    def collect(self):
        # Called on every exit from the emulator including errors and yields.
        self.state.enabled = 0
        for name, entry in self.slots:
            if entry.calls:
                self.vm.events[name] += entry.calls
                if entry.kind == UNARY:
                    self.unary_calls += entry.calls
                elif entry.kind == HASH:
                    self.swift_calls += entry.calls
                else:
                    self.math_calls += entry.calls
                entry.calls = 0
