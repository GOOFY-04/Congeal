"""Synchronous ARM64 time slices on Windows x64 with Unicorn 2.1.4."""

import ctypes as ct
from pathlib import Path
import subprocess
import tempfile

import unicorn as u
from unicorn.arm64_const import UC_ARM64_REG_PC as PC

from image import require
from host_tools import helper_path


class State(ct.Structure):
    _fields_ = [('stop', ct.c_void_p), ('deadline', ct.c_int64), ('stopped_at', ct.c_uint64),
                ('blocks', ct.c_uint32), ('status', ct.c_int), ('full_blocks', ct.c_uint64)]


def build(source=None):
    source = source or Path(__file__).resolve().with_suffix('.c')
    path = helper_path(source)
    directory = path.parent
    if not path.is_file():
        directory.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=directory) as td:
            out = Path(td) / path.name
            subprocess.run(['gcc.exe', '-std=c11', '-O3', '-Wall', '-Wextra', '-shared',
                            str(source), '-o', str(out)], check=True, timeout=60,
                           creationflags=subprocess.CREATE_NO_WINDOW)
            try:
                out.rename(path)
            except FileExistsError:
                pass
    return path


class SliceClock:
    def __init__(self, uc, *, inline=True):
        require(u.__version__ == '2.1.4' and ct.sizeof(ct.c_void_p) == 8,
                'timed slices require Unicorn 2.1.4 on Windows x64')
        from unicorn.unicorn_py3.unicorn import uclib

        self.dll = ct.CDLL(str(build()))
        self.dll.arm_slice.argtypes = [ct.POINTER(State), ct.c_uint64]
        self.dll.arm_slice.restype = None
        self.state = State(ct.cast(uclib.uc_emu_stop, ct.c_void_p))
        self.handle = ct.c_size_t()
        err = uclib.uc_hook_add(uc._uch, ct.byref(self.handle), u.UC_HOOK_BLOCK,
                                 ct.cast(self.dll.check_slice, ct.c_void_p), ct.byref(self.state), 1, 0)
        if err:
            raise u.UcError(err)
        # The native callback holds a pointer to state for the entire life of uc.
        uc._congeal_clock = self
        self.inline = False
        register = getattr(uclib, 'congeal_slice_v1', None)
        if inline and register:
            register.argtypes = [ct.c_void_p, ct.c_size_t, ct.c_void_p]
            register.restype = ct.c_int
            self.inline = bool(register(uc._uch, self.handle, ct.byref(self.state, State.blocks.offset)))

    @property
    def blocks(self):
        """Cumulative block hook visits. The current block may stop before execution."""
        state = self.state
        return state.full_blocks + (4096 - state.blocks if state.blocks else 0)

    def run(self, uc, pc, stop, us):
        self.dll.arm_slice(ct.byref(self.state), us)
        uc.emu_start(pc, stop, timeout=0, count=0)
        if self.state.status:
            raise u.UcError(self.state.status)
        if self.state.stopped_at:
            require(uc.reg_read(PC) == self.state.stopped_at, 'inconsistent ARM64 resume address')
