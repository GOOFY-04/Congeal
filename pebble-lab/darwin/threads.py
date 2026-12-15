"""Bounded, single-core guest scheduler. Only one Unicorn context runs at once.

Waiters resume after their import returns. The execution watchdog only stops
the entire guest. All stacks are disjoint with unmapped guard intervals.
"""

from collections import deque
from dataclasses import dataclass, field
import struct
import time
from image import require
from unicorn.arm64_const import (
    UC_ARM64_REG_X0 as X0,
    UC_ARM64_REG_SP as SP,
    UC_ARM64_REG_LR as LR,
    UC_ARM64_REG_PC as PC,
)


@dataclass
class Thread:
    ident: int
    stack: int
    size: int
    errno: int
    pc: int = 0
    arg: int = 0
    context: object = None
    pools: list = field(default_factory=list)
    copy_stack: list = field(default_factory=list)
    metal_stack: list = field(default_factory=list)
    wait: tuple = ()
    detached: bool = False
    exited: bool = False
    cancelstate: int = 0
    canceltype: int = 0


class Threads:
    functions = set(
        """
        pthread_attr_init pthread_attr_destroy pthread_attr_setstacksize
        pthread_create pthread_detach pthread_exit pthread_self pthread_threadid_np
        pthread_setcancelstate pthread_setcanceltype pthread_cond_init pthread_cond_destroy
        pthread_cond_signal pthread_cond_wait pthread_mutex_init pthread_mutex_destroy
        pthread_mutex_lock pthread_mutex_unlock usleep
    """.split()
    )

    def __init__(self, vm, errno):
        from runtime import STACK

        self.vm = vm
        self.attrs = {}
        self.mutex = {}
        self.conditions = set()
        self.main = Thread(
            1,
            STACK,
            0x200000,
            errno,
            pools=vm.pools,
            copy_stack=vm.callbacks.continuations,
            metal_stack=vm.callbacks.metal_stack,
        )
        self.current = self.main
        self.threads = {1: self.main}
        self.ready = deque()
        self.switches = 0
        self.slice_end = float('inf')
        self.clock = None
        self.yielded = False

    def pause(self, *wait):
        self.current.wait = wait
        self.yielded = True
        self.vm.uc.emu_stop()

    def wake(self, reason):
        for t in self.threads.values():
            if t.wait[: len(reason)] == reason:
                t.wait = ()
                self.ready.append(t)
                return True
        return False

    def unlock(self, p):
        require(self.mutex.get(p) == self.current.ident, 'mutex not owned by caller')
        del self.mutex[p]
        for t in self.threads.values():
            if t.wait == ('lock', p):
                self.mutex[p] = t.ident
                t.wait = ()
                self.ready.append(t)
                break

    def call(self, name, a, b, c, d):
        t = self.current
        vm = self.vm
        if name == 'pthread_attr_init':
            self.attrs[a] = 512 << 10
        elif name == 'pthread_attr_setstacksize':
            if a not in self.attrs or b < 16384 or b > 8 << 20:
                return 22
            self.attrs[a] = (b + 16383) & -16384
        elif name == 'pthread_attr_destroy':
            if self.attrs.pop(a, None) is None:
                return 22
        elif name == 'pthread_create':
            if b and b not in self.attrs:
                return 22
            ident = len(self.threads) + 1
            if ident > 32:
                return 35
            size = self.attrs.get(b, 512 << 10)
            base = 0x310000000 + ident * 0x1000000
            vm.uc.mem_map(base, size, 3)
            thread = Thread(ident, base, size, vm.alloc(4), c, d)
            self.threads[ident] = thread
            vm.abi.put(a, 'Q', ident)
            self.ready.append(thread)
            self.pause()
        elif name == 'pthread_detach':
            if a not in self.threads:
                return 3
            if self.threads[a].detached:
                return 22
            self.threads[a].detached = True
        elif name == 'pthread_exit':
            t.exited = True
            self.pause()
        elif name == 'pthread_self':
            return t.ident
        elif name == 'pthread_threadid_np':
            if a and a not in self.threads:
                return 3
            vm.abi.put(b, 'Q', a or t.ident)
        elif name in ('pthread_setcancelstate', 'pthread_setcanceltype'):
            key = name[11:]
            if a not in (0, 1):
                return 22
            if b:
                vm.abi.put(b, 'I', getattr(t, key))
            setattr(t, key, a)
        elif name == 'pthread_mutex_init':
            if b:
                return 22
            if a in self.mutex:
                return 16
        elif name == 'pthread_mutex_destroy':
            if a in self.mutex:
                return 16
        elif name == 'pthread_mutex_lock':
            if a in self.mutex:
                self.pause('lock', a)
            else:
                self.mutex[a] = t.ident
        elif name == 'pthread_mutex_unlock':
            self.unlock(a)
        elif name == 'pthread_cond_init':
            if b:
                return 22
            self.conditions.add(a)
        elif name == 'pthread_cond_destroy':
            if any(w.wait[:2] == ('cond', a) for w in self.threads.values()):
                return 16
            self.conditions.discard(a)
        elif name == 'pthread_cond_wait':
            self.unlock(b)
            self.pause('cond', a, b)
        elif name == 'pthread_cond_signal':
            for waiter in self.threads.values():
                if waiter.wait[:2] == ('cond', a):
                    mutex = waiter.wait[2]
                    if mutex in self.mutex:
                        waiter.wait = ('lock', mutex)
                    else:
                        self.mutex[mutex] = waiter.ident
                        waiter.wait = ()
                        self.ready.append(waiter)
                    break
        elif name == 'usleep':
            self.pause('sleep', time.monotonic() + (a & 0xFFFFFFFF) / 1e6)
        else:
            raise NotImplementedError(name)
        return 0

    def run(self, pc, stop, timeout):
        uc = self.vm.uc
        if self.vm.timed_slices and self.clock is None:
            from slice_clock import SliceClock
            self.clock = SliceClock(uc)
        bounds = getattr(self.vm, 'stack_bounds_address', None)
        published = None
        deadline = time.monotonic() + timeout / 1e6
        while True:
            t = self.current
            if bounds is not None and t is not published:
                uc.mem_write(bounds, struct.pack('<QQ', t.stack, t.stack + t.size))
                published = t
            self.yielded = False
            remaining = int((deadline - time.monotonic()) * 1e6)
            require(remaining > 0, 'guest execution timeout')
            # Yield on instruction boundaries even if a guest spin loop
            # makes no imports. A compiler callback can exceed a time slice.
            # The SVC import path can safely resume a timed-out host call.
            # Keep count disabled for its entire lifetime. Unicorn can reuse
            # translated blocks without counting when toggling it mid-run.
            quantum = len(self.threads) > 1
            if self.vm.timed_slices:
                self.slice_end = time.monotonic() + .025 if quantum else deadline
                # A timer thread can leave PC at a load whose destination has
                # already changed. Stop synchronously before a translated block.
                self.clock.run(uc, pc, stop, min(remaining, 25_000) if quantum else remaining)
            else:
                uc.emu_start(pc, stop, timeout=remaining, count=2_000_000 if quantum else 0)
            if self.vm.exit_status is not None:
                return
            pc = uc.reg_read(LR if self.yielded else PC)
            if not self.yielded and pc == stop:
                if t is self.main:
                    return
                t.exited = True
            elif not self.yielded and not quantum:
                raise RuntimeError('guest execution timeout')
            if not t.exited:
                t.pc = pc
                t.context = uc.context_save()
                t.pools = self.vm.pools
                if not t.wait:
                    self.ready.append(t)
            while True:
                now = time.monotonic()
                require(now < deadline, 'guest execution timeout')
                sleeps = []
                for item in self.threads.values():
                    if item.wait[:1] == ('sleep',):
                        if now >= item.wait[1]:
                            item.wait = ()
                            self.ready.append(item)
                        else:
                            sleeps.append(item.wait[1])
                if self.ready:
                    break
                require(sleeps, 'no runnable guest thread')
                time.sleep(max(0, min(min(sleeps), deadline) - now))
            nxt = self.ready.popleft()
            self.current = nxt
            if nxt is not t:
                self.switches += 1
            self.vm.pools = nxt.pools
            self.vm.callbacks.continuations = nxt.copy_stack
            self.vm.callbacks.metal_stack = nxt.metal_stack
            if nxt.context is None:
                uc.reg_write(X0, nxt.arg)
                uc.reg_write(SP, nxt.stack + nxt.size - 256)
                uc.reg_write(LR, stop)
            elif nxt is not t:
                uc.context_restore(nxt.context)
            pc = nxt.pc
