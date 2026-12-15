"""Bounded, synchronous fork -> exec -> wait for single-threaded app launchers.

A fork is speculative. The child must issue exec immediately and can only
name another indexed Mach-O within the bundle. Copy-on-write restores both
the parent's registers and guest RAM before it sees a child PID. No Windows
subprocess, PATH search, shell or user environment is involved.
"""
import ctypes as ct
import posixpath

from runtime import LR, u
from image import require
from libsystem import LibSystem


class GuestProcess(LibSystem):
    fast_memory = True
    track_edges = False
    process_files = True
    functions = LibSystem.functions | {'fork', 'vfork', 'execv', 'execvp', 'wait', 'waitpid'}

    def __init__(self, cwd, files, *, run_child, pid, ppid, **kwargs):
        super().__init__(cwd, files, **kwargs)
        self.run_child = run_child
        self.pid, self.ppid = pid, ppid
        self.fork_state = None
        self.child = None
        self.arc_returns = True
        self.next_child = 0
        self.child_codes = []

    def _mode(self, mode):
        self.vm.uc.ctl(u.UC_CTL_CONTEXT_MODE, u.UC_CTL_IO_WRITE, ct.c_int(mode))

    def _fork(self):
        t = self.threads
        if (self.run_child is None or self.child or len(t.threads) != 1 or self.vm.metal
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
        if name in ('fork', 'vfork'):
            return self._fork()
        if name in ('execv', 'execvp'):
            return self._exec(*args[:2])
        if name in ('waitpid', 'wait'):
            return self._wait(*args[:3]) if name == 'waitpid' else self._wait(-1, args[0], 0)
        return super().call(name, *args)

    def check_exit(self):
        require(self.fork_state is None and self.child is None, 'incomplete guest fork/exec/wait')
