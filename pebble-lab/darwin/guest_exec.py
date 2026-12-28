"""Bounded, synchronous fork -> exec -> wait for single-threaded app launchers.

A fork is speculative. The child must issue exec immediately and can only
name another indexed Mach-O within the bundle. Copy-on-write restores both
the parent's registers and guest RAM before it sees a child PID. No Windows
subprocess, PATH search, shell or user environment is involved.
"""
import ctypes as ct
import posixpath
import dispatch_data
from dispatch_queue import DispatchQueues
from metal_completion import CompletionQueue

from runtime import LR, u
from image import require
from libsystem import LibSystem


class GuestProcess(LibSystem):
    fast_memory = True
    native_resource_refs = True
    arena = None
    track_edges = False
    process_files = True
    functions = (LibSystem.functions | dispatch_data.FUNCTIONS | CompletionQueue.functions | DispatchQueues.functions
                 | {'fork', 'vfork', 'execv', 'execvp', 'wait', 'waitpid'})

    def __init__(self, cwd, files, *, run_child, pid, ppid, **kwargs):
        super().__init__(cwd, files, **kwargs)
        self.run_child = run_child
        self.pid, self.ppid = pid, ppid
        self.fork_state = None
        self.child = None
        self.arc_returns = True
        self.next_child = 0
        self.child_codes = []
        # Keep large guest allocations out of the contiguous object arena.
        # Page regions can be returned to the host immediately on free.
        self.large_limit = 3 << 30
        self.large_live = self.large_peak = 0
        self.large_count = self.large_failures = self.largest_request = 0
        self.large = {}
        self.large_top = 0x10000000000  # above Metal mappings and below Swift markers
        self.unary_imports['_Znwm'] = self.unary_imports['_Znam'] = self._new

    def bind(self, stubs):
        self.completions = CompletionQueue(self, stubs)
        self.queues = DispatchQueues(self, stubs)
        self.dispatch_data = dispatch_data.DispatchData(self)
        self.dispatch_data.bind(stubs)
        super().bind(stubs)

    def _new(self, n):
        result = self._malloc(n)
        if not result:
            # Throwing operator new must not return a null pointer.
            raise MemoryError('guest operator new failed')
        return result

    @property
    def reused_bytes(self):
        return self.arena.state.reused if self.arena else self._reused_bytes

    @reused_bytes.setter
    def reused_bytes(self, n):
        self._reused_bytes = n

    @property
    def free_by_size(self):
        return list(self.arena.spans()) if self.arena else super().free_by_size

    def _malloc(self, n, zero=False, alignment=16):
        if n <= self.vm.allocation_limit:
            if self.arena:
                return self.arena.allocate(self.vm, n, zero, alignment)
            return super()._malloc(n, zero, alignment)
        require(0 < alignment <= 65536 and not alignment & (alignment-1), 'invalid large alignment')
        self.largest_request = max(self.largest_request, min(n, (1 << 64)-1))
        length = (n+65535) & -65536
        base = self.large_top
        if length > self.large_limit-self.large_live or base+length+65536 > 0x20000000000:
            self.large_failures += 1
            return self.fail(12, 0)  # ENOMEM, including overflowing calloc
        try:
            # New anonymous Unicorn regions are zero-filled and non-executable.
            self.vm.uc.mem_map(base, length, u.UC_PROT_READ | u.UC_PROT_WRITE)
        except u.UcError as error:
            if error.errno != u.UC_ERR_NOMEM:
                raise
            self.large_failures += 1
            return self.fail(12, 0)
        self.large[base] = length
        self.live[base] = (n+15) & -16
        self.vm.sizes[base] = n
        self.large_top += length+65536
        self.large_live += length
        self.large_count += 1
        self.large_peak = max(self.large_peak, self.large_live)
        return base

    def _free(self, p):
        if p not in self.large:
            if self.arena:
                require(p not in self.borrowed, 'free while borrowed by Metal')
                self.arena.free(p)
                self.zone_allocations.pop(p, None)
                return 0
            return super()._free(p)
        require(p not in self.borrowed, 'free while borrowed by Metal')
        length = self.large[p]
        self.vm.uc.mem_unmap(p, length)
        self.large_live -= length
        del self.large[p], self.vm.sizes[p], self.live[p]
        self.zone_allocations.pop(p, None)
        if p+length+65536 == self.large_top:
            self.large_top = p
        return 0

    def large_range(self, ptr, length):
        return any(base <= ptr and ptr+length <= base+self.live[base] for base in self.large)

    def _mode(self, mode):
        self.vm.uc.ctl(u.UC_CTL_CONTEXT_MODE, u.UC_CTL_IO_WRITE, ct.c_int(mode))

    def _fork(self):
        t = self.threads
        # A speculative fork cannot safely replay registered callbacks across
        # the snapshot. Decline it before any child or callback can run.
        if (self.atfork or self.run_child is None or self.child or len(t.threads) != 1 or self.vm.metal
                or self.vm.window or getattr(self.vm.audio, 'blocks', ()) or self.next_child >= 8):
            return self.fail(35)  # EAGAIN
        require(self.timed_slices, 'guest exec requires synchronous import traps')
        self._mode(u.UC_CTL_CONTEXT_CPU | u.UC_CTL_CONTEXT_MEMORY)
        try:
            self.fork_state = self.vm.uc.context_save()
        except BaseException:
            self._mode(u.UC_CTL_CONTEXT_CPU)
            raise
        return 0

    def _exec(self, path_ptr, argv_ptr):
        if not self.fork_state:
            raise NotImplementedError('exec without an immediately preceding fork')
        vm = self.vm
        path = vm.text(path_ptr)
        require('/' in path and '\\' not in path and ':' not in path, 'exec requires a guest path')
        target = posixpath.normpath(posixpath.join(self.cwd, path))
        require(self.bundle and target.startswith(self.bundle + '/Contents/')
                and target in self.readonly, 'exec target outside indexed bundle')
        args, size = [], 0
        for i in range(257):
            p = self.get(argv_ptr + 8*i)
            if not p:
                break
            raw = vm.cstring(p, 32768)
            size += len(raw) + 1
            require(size <= 128 << 10, 'guest exec argument bytes')
            args.append(raw.decode())
        require(0 < len(args) <= 256, 'guest exec argument count')
        vm.uc.context_restore(self.fork_state)
        self.fork_state = None
        self._mode(u.UC_CTL_CONTEXT_CPU)
        self.next_child += 1
        child_pid = self.pid * 10 + self.next_child
        self.child = child_pid, target, args
        return vm.branch(vm.uc.reg_read(LR), child_pid)

    def _wait(self, pid, status, options):
        require(options == 0, 'only a blocking child wait is supported')
        if not self.child or (pid & 0xffffffff) not in (0xffffffff, 0, self.child[0]):
            return self.fail(10)  # ECHILD
        child_pid, path, args = self.child
        self.child = None
        code = self.run_child(path, args, child_pid, self)
        self.child_codes.append(code & 255)
        if status:
            self.put(status, 'I', (code & 255) << 8)
        return child_pid

    def call(self, name, *args):
        if name in DispatchQueues.functions:
            return self.queues.dispatch(name, *args)
        if name in CompletionQueue.functions:
            return self.completions.call(name)
        if name in dispatch_data.FUNCTIONS:
            return self.dispatch_data.call(name, *args)
        if name in ('fork', 'vfork'):
            return self._fork()
        if name in ('execv', 'execvp'):
            return self._exec(*args[:2])
        if name in ('waitpid', 'wait'):
            return self._wait(*args[:3]) if name == 'waitpid' else self._wait(-1, args[0], 0)
        return super().call(name, *args)

    def check_exit(self):
        require(self.fork_state is None and self.child is None, 'incomplete guest fork/exec/wait')
