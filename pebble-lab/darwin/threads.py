"""Bounded guest scheduler with optional isolated ARM64 worker slices.

Waiters resume after their import returns. The execution watchdog only stops
the entire guest. All stacks are disjoint with unmapped guard intervals.
"""

from collections import deque
from dataclasses import dataclass, field
import ctypes
import struct
import time
import clocks
from lock_owners import LockOwners
from guest_regions import intersecting
from image import require
from unicorn.arm64_const import (
    UC_ARM64_REG_X0 as X0,
    UC_ARM64_REG_FP as FP,
    UC_ARM64_REG_NZCV as NZCV,
    UC_ARM64_REG_SP as SP,
    UC_ARM64_REG_LR as LR,
    UC_ARM64_REG_PC as PC,
    UC_ARM64_REG_TPIDRRO_EL0 as TPIDRRO,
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
    releasing: list = field(default_factory=list)
    wait: tuple = ()
    detached: bool = False
    exited: bool = False
    result: int = 0
    joined: bool = False
    resume_value: int | None = None
    resume_object: int = 0
    resume_build: bool = False
    cancelstate: int = 0
    canceltype: int = 0
    specific: dict = field(default_factory=dict)
    tsd: int = 0
    pthread: int = 0
    local_blocks: dict = field(default_factory=dict)
    tlv_destructors: list = field(default_factory=list)
    finishing: bool = False
    cleanup_round: int = 0
    cleanup_key: int = 256
    once_stack: list = field(default_factory=list)
    image_callbacks: list = field(default_factory=list)
    comparisons: list = field(default_factory=list)
    # A cooperative thread can yield between returning a +1 object and its
    # caller claiming it. The import gate borrows only the running thread's
    # cell for one slice. Python and translated calls observe the same value.
    _arc_return: object = field(default_factory=ctypes.c_uint64, init=False, repr=False, compare=False)
    service_queue: object = None
    qos: tuple = (0, 0)
    schedule: tuple = (1, 31)
    jit_write: bool = False
    parallel_done: bool = False
    parallel_service: int = 0
    parallel_blocks: int = -1
    parallel_spin: bool = False
    probe_after_wait: bool = False
    spin_streak: int = 0
    compute_ready: bool = False
    spin_compute: bool = False
    pair_probe: bool = False
    render_target: tuple = None
    compute_service: bool = False
    suspensions: int = 0
    policy_hints: dict = field(default_factory=dict)
    signal_mask: int = 0
    signal_stack: tuple = (0, 0, 4)
    thread_name: bytes = b''
    initial_args: tuple = ()
    ns_thread: int = 0
    stack_slot: int = 0

    @property
    def pending_return(self):
        return self._arc_return.value

    @pending_return.setter
    def pending_return(self, value):
        self._arc_return.value = value


class Threads:
    functions = set(
        """
        pthread_attr_init pthread_attr_destroy pthread_attr_setstacksize pthread_attr_set_qos_class_np
        thread_suspend thread_resume thread_get_state thread_policy_set
        semaphore_create semaphore_destroy semaphore_signal semaphore_wait semaphore_timedwait
        pthread_attr_getstacksize pthread_attr_getdetachstate pthread_get_stackaddr_np pthread_get_stacksize_np
        pthread_attr_setschedpolicy pthread_attr_setschedparam pthread_attr_setscope
        pthread_getschedparam pthread_setschedparam sched_yield sched_get_priority_min sched_get_priority_max
        pthread_mutexattr_setprotocol pthread_mutexattr_setpshared
        pthread_attr_setdetachstate pthread_getname_np pthread_setname_np pthread_main_np
        pthread_create pthread_detach pthread_exit pthread_join pthread_self pthread_threadid_np
        pthread_cond_timedwait pthread_cond_timedwait_relative_np
        pthread_setcancelstate pthread_setcanceltype pthread_cond_init pthread_cond_destroy
        pthread_cond_signal pthread_cond_broadcast pthread_cond_wait pthread_mutex_init pthread_mutex_destroy
        pthread_mutex_lock pthread_mutex_trylock pthread_mutex_unlock objc_sync_enter objc_sync_exit usleep nanosleep
        pthread_mach_thread_np pthread_equal pthread_key_create pthread_key_delete pthread_getspecific pthread_setspecific
        pthread_mutexattr_init pthread_mutexattr_destroy pthread_mutexattr_settype
        pthread_once dispatch_once dispatch_once_f swift_once lab_once_return
        pthread_rwlock_init pthread_rwlock_destroy pthread_rwlock_rdlock pthread_rwlock_tryrdlock
        pthread_rwlock_wrlock pthread_rwlock_trywrlock pthread_rwlock_unlock
    """.split()
    )

    def __init__(self, vm, errno):
        from runtime import STACK

        self.vm = vm
        self.attrs = {}
        self.mutex = {}
        self.mutex_types = {}
        self.mutex_attributes = {}
        self.mutex_depth = {}
        self.tls_keys = {}
        self.active_keys = (ctypes.c_ubyte * 512)()
        self.publish_tsd = False
        self.pthread_ids = {}
        # Darwin reserves the low TSD slots for the pthread and system libraries.
        self.next_key = 256
        self.rwlocks = {}
        self.rw_slots = None
        self.once = {}
        self.conditions = set()
        self.semaphore_waiters = {}
        self.mach_semaphores = {}
        self.next_semaphore = 0x1000
        self.main = Thread(
            1,
            STACK,
            0x200000,
            errno,
            pools=vm.pools,
            copy_stack=vm.callbacks.continuations,
            metal_stack=vm.callbacks.metal_stack,
            releasing=getattr(vm.callbacks, 'releasing', []),
        )
        self.current = self.main
        self.threads = {1: self.main}
        self.created = 1
        self.recycled = 0
        self.hint_yields = 0
        self.ready = deque()
        self.switches = 0
        self.slice_end = float('inf')
        self.clock = None
        self.parallel = None
        self.metal_jobs = None
        self.submission = self.slice_stop = None
        self.reslice = False
        self.block_profile = None
        self.yielded = False
        self.progress = None
        self.next_progress = 0
        self.sleep_seconds = 0.0
        self.next_poll = 0.0
        self.prefer_main = False
        self.priority_turns = self.short_slices = self.handoffs = 0
        self.main_handoff = False

    @property
    def block_visits(self):
        return (self.clock.blocks if self.clock else 0) + (self.parallel.blocks if self.parallel else 0)

    def _interactive(self):
        window = getattr(self.vm, 'window', None)
        return (self.prefer_main and self.vm.timed_slices and window is not None
                and window.input_enabled and window.hwnd and not self.main.suspensions
                and not self.main.exited)

    def _quantum(self):
        # While the window owner can run, give other runnable contexts a
        # share of a 1 ms budget. Keep a floor for large worker pools.
        if self.current is not self.main and self._interactive():
            if not self.main.wait:
                self.short_slices += 1
                return max(.000125, .001 / max(1, len(self.ready)))
            if self.main.wait[0] in ('lock', 'nslock'):
                self.short_slices += 1
                return .001
        # Bound publication latency while synchronous Metal callers wait.
        if self.metal_jobs and self.metal_jobs.jobs:
            return .003
        return .025

    def _next_thread(self):
        # Help the thread that can release the UI mutex, then its new
        # owner. Never change lock ownership here. After eight targeted
        # turns let the head of the runnable FIFO make progress.
        if self.priority_turns < 8 and self._interactive():
            preferred = None
            if self.current is self.main and self.main.wait[:1] == ('lock',):
                preferred = self.threads.get(self.mutex.get(self.main.wait[1]))
            elif self.current is self.main and self.main.wait[:1] == ('nslock',):
                preferred = self.threads.get(self.main.wait[2].owner)
            elif self.main_handoff and not self.main.wait:
                preferred = self.main
            if preferred and not (preferred.suspensions or preferred.exited or preferred.wait):
                for index, thread in enumerate(self.ready):
                    if thread is preferred:
                        del self.ready[index]
                        self.priority_turns += 1
                        self.handoffs += 1
                        return thread
        self.priority_turns = 0
        return self.ready.popleft()

    def pause(self, *wait):
        self.current.wait = wait
        self.yielded = True
        self.vm.uc.emu_stop()

    def reschedule(self):
        # Finish the current import first. It may have installed a callback
        # as the next PC, so resuming at the caller's LR would skip work.
        self.reslice = True
        self.slice_end = 0

    def wake(self, reason):
        for t in self.threads.values():
            if t.wait[: len(reason)] == reason:
                t.wait = ()
                self.ready.append(t)
                return True
        return False

    def wait_semaphore(self, key, expiry):
        if expiry is not None and expiry <= clocks.uptime_ns():
            return 49  # KERN_OPERATION_TIMED_OUT
        self.semaphore_waiters.setdefault(key, deque()).append(self.current)
        self.pause('semaphore', key, expiry)
        return 0

    def wait_shared_event(self, event, target, timeout_ms):
        if not timeout_ms:
            return 0
        expiry = clocks.uptime_ns() + timeout_ms * 1_000_000
        self.vm.ref(event, 1)
        self.pause('shared_event', event, target, expiry)
        return 0

    def _event_done(self, thread, reached):
        self.vm.ref(thread.wait[1], -1)
        thread.resume_value = int(reached)
        thread.wait = ()
        self.ready.append(thread)

    def signal_shared_event(self, event, value):
        now = clocks.uptime_ns()
        for thread in self.threads.values():
            if thread.wait[:2] == ('shared_event', event):
                _, _, target, expiry = thread.wait
                if value >= target or now >= expiry:
                    self._event_done(thread, now < expiry)

    def _semaphore_done(self, waiter, status):
        key = waiter.wait[1]
        queue = self.semaphore_waiters[key]
        queue.remove(waiter)
        if not queue:
            del self.semaphore_waiters[key]
        waiter.resume_value = status
        waiter.wait = ()
        self.ready.append(waiter)

    def signal_semaphore(self, key):
        # A long host call may have crossed one or more deadlines since
        # the last scheduler tick. Never give a late signal to a timed-out wait.
        waiters = self.semaphore_waiters.get(key)
        if not waiters:
            return False
        now = clocks.uptime_ns()
        while waiters:
            expiry = waiters[0].wait[2]
            if expiry is None or expiry > now:
                self._semaphore_done(waiters[0], 0)
                return True
            self._semaphore_done(waiters[0], 49)
        return False

    def foundation_lock(self, ptr, state, op):
        """Use a disjoint namespace from both pthreads and recursive objc_sync."""
        current = self.current.ident
        if op == 'unlock':
            require(state.owner == current, 'NSLock not owned by caller')
            state.owner = 0
            if state.waiters:
                for t in self.threads.values():
                    if t.wait[:2] == ('nslock', ptr) and t.wait[2] is state:
                        # A paused import resumes after the call. Transfer
                        # ownership before making the thread runnable.
                        state.owner = t.ident
                        state.waiters -= 1
                        t.wait = ()
                        self.ready.append(t)
                        if t is self.main and self._interactive():
                            self.main_handoff = True
                            self.reschedule()
                        break
                require(state.owner, 'missing NSLock waiter')
            return 0
        if not state.owner:
            state.owner = current
            return int(op == 'tryLock')
        if op == 'tryLock':
            return 0
        require(state.owner != current, 'recursive NSLock acquisition')
        state.waiters += 1
        self.pause('nslock', ptr, state)
        return 0

    def _assign_mutex(self, p, thread):
        # Both handoff and condition reacquisition run with all CPUs stopped.
        # A native unlock cannot wake another waiter. Keep the tag private
        # until the last waiter owns the lock and the recursion depth is zero.
        if (isinstance(self.mutex, LockOwners) and p > 0 and not self.mutex_depth.get(p)
                and not any(t.wait == ('lock', p) for t in self.threads.values())):
            self.mutex.assign_uncontested(p, thread.ident)
        else:
            self.mutex[p] = thread.ident

    def unlock(self, p):
        require(self.mutex.get(p) == self.current.ident, 'mutex not owned by caller')
        if self.mutex_depth.get(p, 0):
            self.mutex_depth[p] -= 1
            return
        del self.mutex[p]
        for t in self.threads.values():
            if t.wait == ('lock', p):
                t.wait = ()
                self._assign_mutex(p, t)
                self.ready.append(t)
                if t is self.main and self._interactive():
                    self.main_handoff = True
                    self.reschedule()
                break

    def _notify_condition(self, key, broadcast):
        for waiter in self.threads.values():
            if waiter.wait[:2] == ('cond', key):
                self._wake_condition(waiter, 0)
                if not broadcast:
                    break

    def _wake_condition(self, waiter, result):
        # A timed-out waiter must own the mutex again before returning.
        mutex = waiter.wait[2]
        waiter.resume_value = result
        if mutex in self.mutex:
            waiter.wait = ('lock', mutex)
        else:
            waiter.wait = ()
            self._assign_mutex(mutex, waiter)
            self.ready.append(waiter)

    def _join(self, worker, out):
        if out:
            self.vm.abi.put(out, 'Q', worker.result)
        worker.joined = True

    def _cleanup_thread(self, t):
        """Pick one cleanup callback to run on the original guest stack."""
        if t.tlv_destructors:
            return t.tlv_destructors.pop()
        if t.service_queue is not None:
            return None  # reusable work-queue thread
        # A pthread key must be cleared before invoking its destructor.
        # A destructor may yield, delete keys or repopulate an earlier key.
        while t.cleanup_round < 4:
            for key in sorted(self.tls_keys):
                if key < t.cleanup_key:
                    continue
                if self.publish_tsd and t.tsd:
                    addr = t.tsd + key*8
                    value = self.vm.abi.get(addr)
                    if value:
                        self.vm.abi.put(addr, 'Q', 0)
                else:
                    value = t.specific.pop(key, 0)
                if value and self.tls_keys[key]:
                    t.cleanup_key = key+1
                    return self.tls_keys[key], value
            if t.cleanup_key == 256:
                break
            t.cleanup_key = 256
            t.cleanup_round += 1
        return None

    def _reap(self, worker):
        if worker.ns_thread:
            self.vm.ref(worker.ns_thread, -1)
            worker.ns_thread = 0
        if worker.service_queue is not None:
            worker.service_queue.reap(worker)
            return
        for waiter in self.threads.values():
            if waiter.wait[:2] == ('join', worker.ident):
                self._join(worker, waiter.wait[2])
                waiter.wait = ()
                self.ready.append(waiter)
                break

    def _retire_one(self):
        # Retain join results until explicitly consumed. An idle service
        # queue still owns its stack. A detached pthread becomes disposable
        # only after its final destructor has run and execution moved on.
        metal = getattr(self.vm, 'metal_abi', None)
        for thread in self.threads.values():
            if (thread is self.main or thread is self.current or not thread.stack_slot or
                    not thread.exited or not (thread.joined or thread.detached) or
                    thread.service_queue is not None or thread.ns_thread or thread in self.ready):
                continue
            lo, hi = thread.stack, thread.stack + thread.size
            if metal and any(b.get('address', 0) < hi and
                             b.get('address', 0) + b.get('size', 0) > lo
                             for b in metal.buffers.values() if b.get('address')):
                continue
            # Only retire a whole stack with its original RW permissions.
            if (lo, hi-1, 3) not in intersecting(self.vm.uc, lo, hi):
                continue
            self.vm.uc.mem_unmap(lo, thread.size)
            self.pthread_ids.pop(thread.pthread, None)
            del self.threads[thread.ident]
            self.recycled += 1
            return True
        return False

    def start(self, pc, arg, size=512 << 10, service_queue=None, *, large_stack=False):
        # Keep identities monotonically increasing and independent of the
        # bounded stack slots. Stale thread ports must never name a new task.
        ident = max(self.created, max(self.threads)) + 1
        ceiling = (128 if large_stack else 8) << 20
        if ident > 0x7fffffff or not 0 < size <= ceiling:
            return None
        while len(self.threads) >= 128 or size + sum(t.size for t in self.threads.values()) > 512 << 20:
            if not self._retire_one():
                return None
        used = {t.stack_slot or t.ident for t in self.threads.values()}
        slot = next(n for n in range(2, 129) if n not in used)
        base = 0x310000000 + slot * 0x1000000
        if size > 8 << 20:
            # Large NSThread stacks occupy separate, guarded address slots
            # between the Swift marker table and sparse VM reservations.
            base = 0x28000000000 + slot * 0x10000000
        self.vm.uc.mem_map(base, size, 3)
        thread = Thread(ident, base, size, self.vm.alloc(4), pc, arg,
                        detached=service_queue is not None, service_queue=service_queue,
                        signal_mask=self.current.signal_mask, stack_slot=slot)
        self.created = ident
        self.threads[ident] = thread
        self.ready.append(thread)
        return thread

    def _handle(self, t):
        # Darwin pthread_t is a pointer. libpthread's inline cleanup stack
        # accesses the pointer-sized slot at offset 8 directly.
        if not self.publish_tsd:
            return t.ident
        if not t.pthread:
            t.pthread = self.vm.alloc(1024)
            self.vm.uc.mem_write(t.pthread, bytes(1024))
            self.pthread_ids[t.pthread] = t.ident
        return t.pthread

    def call(self, name, a, b, c, d):
        t = self.current
        if self.publish_tsd and name in (
                'pthread_join', 'pthread_detach', 'pthread_getname_np', 'pthread_get_stackaddr_np',
                'pthread_get_stacksize_np', 'pthread_getschedparam', 'pthread_setschedparam',
                'pthread_mach_thread_np', 'pthread_threadid_np') and a:
            a = self.pthread_ids.get(a, -1)
        vm = self.vm
        if name == 'thread_policy_set':
            target = self.threads.get(a & 0xffffffff)
            if not target or target.exited:
                return 37
            flavor = b & 0xffffffff
            if not c or d != 1 or flavor not in (1, 3, 4):
                return 4
            target.policy_hints[flavor] = vm.extension.get(c, 'i')
            return 0
        if name in ('thread_suspend', 'thread_resume', 'thread_get_state'):
            other = self.threads.get(a & 0xffffffff)
            if not other or other.exited:
                return 37
            if other is t:
                return 4
            if name == 'thread_suspend':
                other.suspensions += 1
                return 0
            if name == 'thread_resume':
                if not other.suspensions:
                    return 5
                other.suspensions -= 1
                return 0
            # ARM_THREAD_STATE64, count is in natural_t units. Read the
            # saved guest context for conservative stack and root scans.
            if b != 6 or not c or not d or vm.extension.get(d, 'I') < 68 or not other.context:
                return 4
            regs = other.context.reg_read_batch((*range(X0, X0+29), FP, LR, SP, PC, NZCV))
            vm.uc.mem_write(c, struct.pack('<33QII', *regs, 0))
            vm.abi.put(d, 'I', 68)
            return 0
        if name == 'semaphore_create':
            if a != 0x101 or not b or c not in (0, 1) or d & 0x80000000:
                return 4
            if len(self.mach_semaphores) >= 4096:
                return 6
            port = self.next_semaphore
            self.next_semaphore += 1
            self.mach_semaphores[port] = d & 0xffffffff
            vm.abi.put(b, 'I', port)
            return 0
        if name == 'semaphore_destroy':
            if a != 0x101 or b not in self.mach_semaphores:
                return 4
            for waiter in list(self.semaphore_waiters.get(('mach', b), ())):
                self._semaphore_done(waiter, 37)  # KERN_TERMINATED
            del self.mach_semaphores[b]
            return 0
        if name in ('semaphore_signal', 'semaphore_wait', 'semaphore_timedwait'):
            port = a & 0xffffffff
            if port not in self.mach_semaphores:
                return 4
            key = ('mach', port)
            if name == 'semaphore_signal':
                if not self.signal_semaphore(key):
                    self.mach_semaphores[port] += 1
                return 0
            expiry = None
            if name == 'semaphore_timedwait':
                sec, ns = b & 0xffffffff, b >> 32
                if ns >= 10**9:
                    return 4
                expiry = clocks.uptime_ns() + sec*10**9 + ns
            if self.mach_semaphores[port]:
                self.mach_semaphores[port] -= 1
                return 0
            return self.wait_semaphore(key, expiry)
        if name in ('pthread_once', 'dispatch_once', 'dispatch_once_f', 'swift_once'):
            # Swift and Dispatch use a pointer-sized predicate and can
            # bypass the import once the guest observes all bits set.
            shared = name != 'pthread_once'
            key = (shared, a)
            if shared:
                require(a and not a % 8, 'invalid once predicate')
                value = vm.abi.get(a)
                if value == (1 << 64) - 1:
                    return 0
                require(not value, 'unsupported once predicate state')
            state = self.once.get(key)
            if state == 0:
                return 0
            if state is not None:
                require(state != t.ident, 'recursive once initialization')
                self.pause('once', key)
                return 0
            args = ()
            if name == 'dispatch_once':
                require(b, 'missing once block')
                b, args = vm.abi.get(b+16), (b,)
            elif name == 'dispatch_once_f':
                b, args = c, (b,)
            elif name == 'swift_once':
                args = (c,)
            require(b and not b % 4, 'invalid once function')
            self.once[key] = t.ident
            t.once_stack.append((key, vm.uc.reg_read(LR)))
            vm.uc.reg_write(LR, vm.extension.symbols['_lab_once_return'])
            return vm.branch(b, *args)
        if name == 'lab_once_return':
            require(t.once_stack, 'missing once continuation')
            key, lr = t.once_stack.pop()
            require(self.once.get(key) == t.ident, 'incorrect once owner')
            if key[0]:
                vm.abi.put(key[1], 'Q', (1 << 64) - 1)
                del self.once[key]
            else:
                self.once[key] = 0
            while self.wake(('once', key)):
                pass
            vm.uc.reg_write(LR, lr)
            return 0
        if name.startswith('pthread_rwlock_'):
            return self._rwlock(name[15:], a, b)
        if name == 'pthread_main_np':
            return int(t is self.main)
        if name == 'pthread_setname_np':
            label = vm.cstring(a) if a else b''
            if len(label) >= 64:
                return 34
            t.thread_name = label
            return 0
        if name == 'pthread_getname_np':
            target = self.threads.get(a)
            if not target:
                return 3
            if len(target.thread_name) >= c:
                return 34
            vm.uc.mem_write(b, target.thread_name + b'\0')
            return 0
        if name == 'sched_yield':
            self.reschedule()
            return 0
        if name in ('sched_get_priority_min', 'sched_get_priority_max'):
            if a & 0xffffffff not in (1, 2, 4):
                return vm.extension.fail(22)
            return 15 if name.endswith('_min') else 47
        if name in ('pthread_get_stackaddr_np', 'pthread_get_stacksize_np'):
            target = self.threads.get(a)
            if not target or target.exited:
                return 0
            return target.size + (target.stack if name == 'pthread_get_stackaddr_np' else 0)
        if name in ('pthread_attr_getstacksize', 'pthread_attr_getdetachstate'):
            if a not in self.attrs or not b:
                return 22
            if name == 'pthread_attr_getstacksize':
                vm.abi.put(b, 'Q', self.attrs[a]['size'])
            else:
                vm.abi.put(b, 'I', 2 if self.attrs[a]['detached'] else 1)
            return 0
        if name in ('pthread_getschedparam', 'pthread_setschedparam'):
            # Scheduling parameters are hints on cooperative guest threads.
            # Neither the Windows priority nor a host policy is changed.
            target = self.threads.get(a)
            if not target or target.exited:
                return 3
            if not c:
                return 22
            if name == 'pthread_getschedparam':
                if not b:
                    return 22
                vm.abi.put(b, 'I', target.schedule[0])
                vm.abi.put(c, 'iI', target.schedule[1], 0)
            else:
                policy = b & 0xffffffff
                if policy not in (1, 2, 4):
                    return 22
                priority = vm.extension.get(c, 'i')
                if not 0 <= priority <= 63:
                    return 22
                target.schedule = policy, priority
            return 0
        if name == 'pthread_attr_init':
            self.attrs[a] = dict(size=512 << 10, qos=(0, 0), detached=False, schedule=(1, 31))
        elif name == 'pthread_attr_setscope':
            if a not in self.attrs or b not in (1, 2):
                return 22
            return 0 if b == 1 else 45
        elif name in ('pthread_attr_setschedpolicy', 'pthread_attr_setschedparam'):
            if a not in self.attrs:
                return 22
            policy, priority = self.attrs[a]['schedule']
            if name == 'pthread_attr_setschedpolicy':
                policy = b & 0xffffffff
                if policy not in (1, 2, 4):
                    return 22
            else:
                if not b:
                    return 22
                priority = vm.extension.get(b, 'i')
                if not 0 <= priority <= 63:
                    return 22
            self.attrs[a]['schedule'] = policy, priority
        elif name == 'pthread_attr_set_qos_class_np':
            # QoS is a hint. Keep it on the virtual thread without changing host priorities.
            level, relative = b & 0xffffffff, ctypes.c_int32(c).value
            if a not in self.attrs or level not in (0x09, 0x11, 0x15, 0x19, 0x21) or not -15 <= relative <= 0:
                return 22
            self.attrs[a]['qos'] = level, relative
        elif name == 'pthread_attr_setdetachstate':
            if a not in self.attrs or b not in (1, 2):
                return 22
            self.attrs[a]['detached'] = b == 2
        elif name == 'pthread_attr_setstacksize':
            if a not in self.attrs or b < 16384 or b > 8 << 20:
                return 22
            self.attrs[a]['size'] = (b + 16383) & -16384
        elif name == 'pthread_attr_destroy':
            if self.attrs.pop(a, None) is None:
                return 22
        elif name == 'pthread_create':
            if b and b not in self.attrs:
                return 22
            thread = self.start(c, d, self.attrs[b]['size'] if b else 512 << 10)
            if thread is None:
                return 35
            if b:
                thread.qos = self.attrs[b]['qos']
                thread.schedule = self.attrs[b]['schedule']
                thread.detached = self.attrs[b]['detached']
            vm.abi.put(a, 'Q', self._handle(thread))
            self.pause()
        elif name in ('pthread_detach', 'pthread_join'):
            target = self.threads.get(a)
            if not target or target.joined:
                return 3
            if target.detached or any(w.wait[:2]==('join', a) for w in self.threads.values()):
                return 22
            if name == 'pthread_detach':
                target.detached = True
            elif t is target:
                return 11
            elif target.exited:
                self._join(target, b)
            else:
                self.pause('join', a, b)
        elif name == 'pthread_exit':
            require(t.service_queue is None, 'pthread_exit in a guest callback')
            t.result = a
            t.exited = True
            self.pause()
        elif name == 'pthread_self':
            return self._handle(t)
        elif name == 'pthread_equal':
            return int(a == b)
        elif name == 'pthread_mach_thread_np':
            return a if a in self.threads else 0
        elif name == 'pthread_key_create':
            if len(self.tls_keys) >= 512:
                return 35
            key = self.next_key
            while key in self.tls_keys:
                key = 256 + (key-255) % 512
            self.next_key = 256 + (key-255) % 512
            self.tls_keys[key] = b
            self.active_keys[key-256] = 1
            vm.abi.put(a, 'Q', key)
        elif name == 'pthread_key_delete':
            if a not in self.tls_keys:
                return 22
            del self.tls_keys[a]
            self.active_keys[a-256] = 0
            for worker in self.threads.values():
                worker.specific.pop(a, None)
                if self.publish_tsd and worker.tsd:
                    vm.abi.put(worker.tsd+a*8, 'Q', 0)
        elif name == 'pthread_getspecific':
            if a not in self.tls_keys:
                return 0
            if self.publish_tsd and t.tsd:
                return vm.abi.get(t.tsd+a*8)
            return t.specific.get(a, 0)
        elif name == 'pthread_setspecific':
            if a not in self.tls_keys:
                return 22
            if self.publish_tsd and t.tsd:
                vm.abi.put(t.tsd+a*8, 'Q', b)
            else:
                t.specific[a] = b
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
        elif name == 'pthread_mutexattr_init':
            self.mutex_attributes[a] = 0
        elif name in ('pthread_mutexattr_setprotocol', 'pthread_mutexattr_setpshared'):
            if a not in self.mutex_attributes:
                return 22
            if name == 'pthread_mutexattr_setpshared':
                return 0 if b == 2 else 45 if b == 1 else 22
            return 0 if b == 0 else 45 if b in (1, 2) else 22
        elif name == 'pthread_mutexattr_settype':
            if a not in self.mutex_attributes or b not in (0, 1, 2):
                return 22
            self.mutex_attributes[a] = b
        elif name == 'pthread_mutexattr_destroy':
            if self.mutex_attributes.pop(a, None) is None:
                return 22
        elif name == 'pthread_mutex_init':
            if b and b not in self.mutex_attributes:
                return 22
            if a in self.mutex:
                return 16
            self.mutex_types[a] = self.mutex_attributes.get(b, 0)
        elif name == 'pthread_mutex_destroy':
            if a in self.mutex:
                return 16
            self.mutex_types.pop(a, None)
            self.mutex_depth.pop(a, None)
        elif name in ('objc_sync_enter', 'objc_sync_exit'):
            if not a:
                return 0
            # Guest object addresses occupy the unsigned range. Negative keys
            # keep recursive Objective-C monitors separate from pthread mutexes.
            key = -a
            if name == 'objc_sync_exit':
                if self.mutex.get(key) != t.ident:
                    return -1
                self.unlock(key)
                if not self.mutex_depth.get(key):
                    self.mutex_depth.pop(key, None)
            elif self.mutex.get(key) == t.ident:
                self.mutex_depth[key] = self.mutex_depth.get(key, 0) + 1
            elif key in self.mutex:
                self.pause('lock', key)
            else:
                self.mutex[key] = t.ident
        elif name in ('pthread_mutex_lock', 'pthread_mutex_trylock'):
            if a in self.mutex:
                if self.mutex[a] == t.ident and self.mutex_types.get(a) == 2:
                    self.mutex_depth[a] = self.mutex_depth.get(a, 0) + 1
                    return 0
                if name == 'pthread_mutex_trylock':
                    return 16
                if self.mutex[a] == t.ident and self.mutex_types.get(a) == 1:
                    return 11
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
        elif name in ('pthread_cond_wait', 'pthread_cond_timedwait', 'pthread_cond_timedwait_relative_np'):
            expires = None
            if name != 'pthread_cond_wait':
                sec, ns = struct.unpack('<qq', vm.uc.mem_read(c, 16))
                if not 0 <= ns < 1_000_000_000 or (sec < 0 and name.endswith('_np')):
                    return 22
                interval = sec + ns / 1e9
                if not name.endswith('_np'):
                    interval -= time.time()
                expires = time.monotonic() + max(interval, 0)
            self.unlock(b)
            self.pause('cond', a, b, expires)
        elif name in ('pthread_cond_signal', 'pthread_cond_broadcast'):
            self._notify_condition(a, name == 'pthread_cond_broadcast')
        elif name == 'nanosleep':
            sec, ns = struct.unpack('<qq', self.vm.uc.mem_read(a, 16))
            if sec < 0 or not 0 <= ns < 1_000_000_000:
                self.vm.uc.mem_write(self.current.errno, struct.pack('<I', 22))
                return -1
            self.pause('sleep', time.monotonic() + sec + ns / 1e9)
        elif name == 'usleep':
            self.pause('sleep', time.monotonic() + (a & 0xFFFFFFFF) / 1e6)
        else:
            raise NotImplementedError(name)
        return 0

    def _rwlock(self, op, key, attr):
        owners = self.rwlocks.setdefault(key, {})
        if self.rw_slots:
            self.rw_slots.promote(key, owners)
        ident = self.current.ident
        # Positive counts are readers. A sole negative count is a writer.
        if op in ('init', 'destroy'):
            if owners:
                return 16
            if op == 'init' and attr:
                return 22
            if op == 'destroy':
                self.rwlocks.pop(key)
            elif self.rw_slots:
                self.rw_slots.publish_free(key)
            return 0
        if op == 'unlock':
            if ident not in owners:
                return 1
            if owners[ident] > 1:
                owners[ident] -= 1
                return 0
            del owners[ident]
            if not owners:
                for thread in self.threads.values():
                    if thread.wait[:2] == ('rw', key):
                        mode = thread.wait[2]
                        if mode == -1 and owners:
                            break
                        owners[thread.ident] = mode
                        thread.wait = ()
                        self.ready.append(thread)
                        if mode == -1:
                            break
                if self.rw_slots:
                    if not owners:
                        self.rw_slots.publish_free(key)
                    elif (self.parallel and self.parallel.shared and
                          not any(t.wait[:2] == ('rw', key) for t in self.threads.values())):
                        self.rw_slots.handoff(key, owners)
            return 0
        mode = 1 if op.endswith('rdlock') else -1
        if owners and (mode == -1 or -1 in owners.values()):
            if op.startswith('try'):
                return 16
            self.pause('rw', key, mode)
        else:
            owners[ident] = owners.get(ident, 0) + mode
        return 0

    def _window_tick(self, end):
        """Peek at native messages outside emulation, never dispatch to the guest here."""
        window = getattr(self.vm, 'window', None)
        if self.vm.timed_slices and window and window.input_enabled and window.hwnd:
            now = time.monotonic()
            if now >= self.next_poll:
                window.poll()
                self.next_poll = time.monotonic() + .025
            if window.hwnd:
                return min(end, self.next_poll)
        return end

    def ensure_tsd(self, t):
        if not t.tsd:
            t.tsd = self.vm.alloc(8192)
            self.vm.uc.mem_write(t.tsd, bytes(8192))
            self.vm.abi.put(t.tsd, 'QQ', self._handle(t), t.errno)
            for key, value in t.specific.items():
                self.vm.abi.put(t.tsd+8*key, 'Q', value)
            t.specific.clear()

    def run(self, pc, stop, timeout):
        uc = self.vm.uc
        if self.vm.timed_slices and self.clock is None:
            from slice_clock import SliceClock
            self.clock = SliceClock(uc, profile=self.block_profile)
        bounds = getattr(self.vm, 'stack_bounds_address', None)
        if bounds is not None:
            from slice_clock import publish_bounds
        published = None
        deadline = time.monotonic() + timeout / 1e6
        while True:
            t = self.current
            if self.publish_tsd:
                self.ensure_tsd(t)
                uc.reg_write(TPIDRRO, t.tsd)
            if bounds is not None and t is not published:
                publish_bounds(uc, bounds, t.stack, t.stack + t.size)
                published = t
            self.yielded = False
            self.reslice = self.main_handoff = False
            remaining = int((deadline - time.monotonic()) * 1e6)
            require(remaining > 0, 'guest execution timeout')
            # Yield on instruction boundaries even if a guest spin loop
            # makes no imports. A compiler callback can exceed a time slice.
            # The SVC import path can safely resume a timed-out host call.
            # Keep count disabled for its entire lifetime. Unicorn can reuse
            # translated blocks without counting when toggling it mid-run.
            quantum = len(self.threads) > 1 and any(
                other is not t and not other.exited for other in self.threads.values())
            if self.vm.timed_slices:
                if self.progress and time.monotonic() >= self.next_progress:
                    self.next_progress = time.monotonic() + self.progress()
                end = min(deadline, self.next_progress) if self.progress else deadline
                end = self._window_tick(end)
                self.slice_end = min(time.monotonic() + self._quantum(), end) if quantum else end
                duration = max(1, int((self.slice_end - time.monotonic()) * 1e6))
                # A timer thread can leave PC at a load whose destination has
                # already changed. Stop synchronously before a translated block.
                gate = getattr(self.vm, 'native_gate', None)
                budget = min(remaining, duration)
                # The peer's slice already committed. Its final SVC, if
                # trapped, has yet to execute. A short service can use this
                # FIFO turn instead of saving and restoring the same PC.
                joined = t.parallel_done
                t.parallel_done = False
                if (t.compute_service and pc == t.parallel_service and pc != stop
                        and self.parallel and self.parallel.continue_compute(self, pc, budget)):
                    # At this thread's own FIFO turn, run its pending SVC and
                    # let the normal clock find the next compute interval.
                    # A wait, callback or redirected return still takes effect.
                    run_parent, short = True, False
                elif joined:
                    short = (pc != stop and t.parallel_service and self.parallel
                             and self.parallel.service_turn(self, pc, budget, joined=True))
                    run_parent = short
                else:
                    run_parent = not self.parallel or not self.parallel.step(self, pc, stop, budget)
                    short = (run_parent and t.parallel_service and self.parallel
                             and self.parallel.service_turn(self, pc, budget))
                if run_parent:
                    if short:
                        # Finish the synchronous service normally, keeping its
                        # exact resulting PC. Never synthesize a return via LR.
                        self.reschedule()
                    t.parallel_service = 0
                    t.compute_service = False
                    if gate:
                        gate.begin_slice()
                    try:
                        track = self.parallel and self.parallel.shared
                        if track:
                            before = self.clock.blocks
                            if not short and gate and (target := self.parallel.probe_compute(self, t, budget)):
                                self.clock.state.quiet_target = target
                                self.clock.state.probe_period = 2048 if target == 1 else 4096
                                self.clock.state.interrupts = gate.interrupt_count
                            if t.compute_ready:
                                self.parallel.unpaired_compute += 1
                                t.compute_ready = False
                                t.pair_probe = t.spin_compute = False
                            self.clock.hint_budget = self.parallel.spin_budget(self, t, budget)
                        self.slice_stop = stop
                        if not (track and gate and not short and self.parallel.can_pair_service(self, pc)
                                and self.parallel.run_with_peers(self, pc, stop, budget)):
                            self.clock.run(uc, pc, stop, budget, hints=bool(self.ready))
                        hints = self.clock.yields
                        if track:
                            blocks = self.clock.blocks - before
                            # The deliberately short parent turn says nothing
                            # about the length of the following guest work.
                            if not short or self.yielded or hints != self.hint_yields or blocks >= 512:
                                t.parallel_blocks = blocks
                            # A long slice can finish at a wait or spend its
                            # final instructions in a YIELD loop. Its total
                            # length does not predict the code after a wake.
                            after_wait = t.probe_after_wait
                            t.probe_after_wait = bool(self.yielded or hints != self.hint_yields)
                            was_spinning = t.parallel_spin
                            t.parallel_spin = (hints != self.hint_yields
                                               and blocks < 192 + 2 * self.clock.hint_budget)
                            t.spin_streak = min(6, t.spin_streak + 1) if t.parallel_spin else 0
                            if self.clock.state.compute_stop and not (self.yielded or self.reslice):
                                t.compute_ready = True
                                t.pair_probe = self.clock.state.period == 2048
                                self.parallel.pair_stops += t.pair_probe
                                t.spin_compute = was_spinning
                                self.parallel.wake_compute += after_wait
                                self.parallel.spin_compute_stops += was_spinning
                                self.parallel.compute_stops += 1
                                self.parallel.early_stops += self.clock.state.quiet_target == 1
                        self.hint_yields = hints
                    finally:
                        self.slice_stop = None
                        if track:
                            self.clock.state.interrupts = None
                        if gate:
                            gate.collect()
            else:
                uc.emu_start(pc, stop, timeout=remaining, count=2_000_000 if quantum else 0)
            if self.submission is not None:
                # The SVC is complete and its original context is still
                # current. The native call must join before another service.
                submission, self.submission = self.submission, None
                submission.finish(self, stop)
            if getattr(self, 'present_limit_reached', False):
                from guest_errors import PresentLimit
                raise PresentLimit
            if self.vm.exit_status is not None:
                return
            pc = uc.reg_read(LR if self.yielded else PC)
            if self.yielded and t.wait[:1] == ('file_access',):
                pc = t.wait[2]  # retry the blocked stdio import with its arguments intact
            pending = getattr(self.vm, 'pending_graphics', None)
            if pending is not None:
                require(t is self.main and not self.yielded,
                        'cannot suspend a scheduled graphics handler')
                # Complete on the submitting thread before switching to
                # another guest or returning from main. A timer can stop
                # between imports, so resume the exact interrupted PC.
                if t.metal_stack:
                    require(pc != stop, 'unfinished scheduled graphics handler')
                    continue
                if pending.interrupt('', pc):
                    pc = uc.reg_read(PC)
                    continue
            if not self.yielded and pc == stop:
                if t is self.main:
                    return
                if not t.finishing:
                    t.result = uc.reg_read(X0)
                t.exited = True
            elif not self.yielded and not quantum and not self.reslice:
                # A preview tick, like a progress tick, may interrupt a single
                # runnable thread. Resume from its PC without switching contexts.
                if self.vm.timed_slices and end < deadline:
                    continue
                raise RuntimeError('guest execution timeout')
            if t.exited and (callback := self._cleanup_thread(t)):
                t.exited = False
                t.finishing = True
                pc, arg = callback
                uc.reg_write(X0, arg)
                uc.reg_write(LR, stop)
                continue
            if t.exited:
                self._reap(t)
            else:
                t.pc = pc
                # A suspended thread owns its context exclusively. Workers
                # have already joined before the scheduler can get here.
                if t.context is None:
                    t.context = uc.context_save()
                else:
                    uc.context_update(t.context)
                t.pools = self.vm.pools
                if not t.wait:
                    self.ready.append(t)
            while True:
                now = time.monotonic()
                require(now < deadline, 'guest execution timeout')
                sleeps = []
                for item in self.threads.values():
                    if not item.wait:
                        continue
                    kind = item.wait[0]
                    if kind == 'metal_build':
                        if self.metal_jobs.ready(item):
                            item.wait = ()
                            item.resume_build = True
                            self.ready.appendleft(item)
                    elif kind == 'shared_event':
                        remaining_ns = item.wait[3] - clocks.uptime_ns()
                        if remaining_ns <= 0:
                            self._event_done(item, False)
                        else:
                            sleeps.append(now + remaining_ns / 1e9)
                    elif kind == 'semaphore' and item.wait[2] is not None:
                        remaining_ns = item.wait[2] - clocks.uptime_ns()
                        if remaining_ns <= 0:
                            self._semaphore_done(item, 49)
                        else:
                            sleeps.append(now + remaining_ns / 1e9)
                    elif kind == 'cond' and len(item.wait) == 4 and item.wait[3] is not None:
                        if now >= item.wait[3]:
                            self._wake_condition(item, 60)  # Darwin ETIMEDOUT
                        else:
                            sleeps.append(item.wait[3])
                    elif kind == 'stream':
                        expiry = self.vm.extension.loopback.resume(item, now)
                        if expiry is not None:
                            sleeps.append(expiry)
                    elif kind == 'poll':
                        _, address, count, expiry = item.wait
                        ready = self.vm.extension.call('poll', address, count, 0, 0, 0, 0, 0, 0)
                        if ready or (expiry is not None and now >= expiry):
                            item.resume_value = ready
                            item.wait = ()
                            self.ready.append(item)
                        elif expiry is not None:
                            sleeps.append(expiry)
                    elif kind == 'sleep':
                        if now >= item.wait[1]:
                            item.wait = ()
                            self.ready.append(item)
                        else:
                            sleeps.append(item.wait[1])
                if self.ready and self.ready[0].suspensions:
                    for _ in range(len(self.ready)):
                        self.ready.rotate(-1)
                        if not self.ready[0].suspensions:
                            break
                if self.ready and not self.ready[0].suspensions:
                    break
                if self.metal_jobs and self.metal_jobs.waiting():
                    wake = self._window_tick(min(deadline, min(sleeps, default=deadline)))
                    self.metal_jobs.wait(wake - time.monotonic())
                    continue
                require(sleeps, 'no runnable guest thread')
                wake = self._window_tick(min(min(sleeps), deadline))
                before_sleep = time.monotonic()
                time.sleep(max(0, wake - before_sleep))
                self.sleep_seconds += time.monotonic() - before_sleep
            nxt = self._next_thread()
            self.current = nxt
            if nxt is not t:
                if t.jit_write != nxt.jit_write:
                    self.vm.extension.protect_jit(nxt.jit_write)
                self.switches += 1
            self.vm.pools = nxt.pools
            self.vm.callbacks.continuations = nxt.copy_stack
            self.vm.callbacks.metal_stack = nxt.metal_stack
            self.vm.callbacks.releasing = nxt.releasing
            if nxt.context is None:
                uc.reg_write(X0, nxt.arg)
                for index, value in enumerate(nxt.initial_args, 1):
                    uc.reg_write(X0+index, value)
                uc.reg_write(SP, nxt.stack + nxt.size - 256)
                uc.reg_write(LR, stop)
            elif nxt is not t:
                uc.context_restore(nxt.context)
            if nxt.resume_value is not None:
                uc.reg_write(X0, nxt.resume_value)
                nxt.resume_value = None
            if nxt.resume_build:
                # The SVC already executed. Apply its return only after
                # restoring the caller's pool, context and guest stack.
                nxt.resume_build = False
                uc.reg_write(X0, self.metal_jobs.resume(nxt))
            if nxt.resume_object:
                # Return into the requester's autorelease pool and ARC context.
                uc.reg_write(X0, self.vm.autorelease(nxt.resume_object))
                nxt.resume_object = 0
            pc = nxt.pc
