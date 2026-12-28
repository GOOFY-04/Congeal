"""Check dispatch geometry against CPU results, including the untouched guard words."""
import argparse
from array import array
from contextlib import ExitStack
import ctypes as ct
from math import prod
from pathlib import Path
import struct
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from depth_only import B, P, Q, U, Record, api, check  # noqa: E402


def expected(dims, local, observing):
    w, h, d = dims
    if not observing:
        return array('I', (x | y << 12 | z << 24
                           for z in range(d) for y in range(h) for x in range(w))).tobytes()
    lx, ly, _ = local
    return array('I', (x % lx | (y % ly) << 6 | (x // lx) << 12 | (y // ly) << 19
                       | min(lx, w - x // lx * lx) << 24 | min(ly, h - y // ly * ly) << 28
                       for y in range(h) for x in range(w))).tobytes()


def test(dll, gpu, metallib, layout):
    lib = api(dll)
    for name, result, args in (
            ('pipeline_compute', P, [P, P, U, B, U, U, U]),
            ('commit_unobserved', B, [P])):
        fn = getattr(lib, 'rm_' + name)
        fn.argtypes, fn.restype = args, result
    if layout:
        lib.rm_gpu_profile.argtypes, lib.rm_gpu_profile.restype = [B], None
        lib.rm_gpu_trace.argtypes = [P, ct.POINTER(Q), ct.c_size_t]
        lib.rm_gpu_trace.restype = ct.c_int32
    with ExitStack() as stack:
        def checked(x):
            if not x:
                raise RuntimeError(lib.rm_last_error().decode(errors='replace'))
            return x

        def own(x):
            stack.callback(lib.rm_destroy, checked(x))
            return x

        for i in range(16):
            dev = lib.rm_device(i)
            if dev and gpu.casefold() in lib.rm_name(dev).decode().casefold():
                own(dev)
                break
            if dev:
                lib.rm_destroy(dev)
        else:
            raise RuntimeError('matching device unavailable')
        queue = own(lib.rm_object(dev, 1, 4))
        data = metallib.read_bytes()
        library = own(lib.rm_library(dev, data, len(data), 0))
        kernels = {}
        for name in ('grid_positions', 'grid_groups'):
            fn = own(lib.rm_function(library, name.encode()))
            kernels[name] = own(lib.rm_pipeline_compute(dev, fn, 0, False, 0, 0, 0))
        if layout:
            lib.rm_gpu_profile(True)
            stack.callback(lib.rm_gpu_profile, False)
        count = 0

        def dispatch(dims, local, op=18, observing=False, fast=False):
            nonlocal count
            name = 'grid_groups' if observing else 'grid_positions'
            label = f'{name} {dims} {local} op {op}'
            words = prod(dims)
            guard = b'\\xad' * 2048
            buf = own(lib.rm_buffer(dev, words * 4 + len(guard), 0, b'\\xad' * (words * 4) + guard))
            cmds = (Record * 5)()
            cmds[0].op, cmds[4].op = 2, 4
            cmds[1].op, cmds[1].a = 11, kernels[name]
            cmds[2].op, cmds[2].a = 12, buf
            cmds[3].op = op
            if op == 18:
                cmds[3].args[:6] = dims + local
            else:
                check(all(n % m == 0 for n, m in zip(dims, local)), label)
                groups = tuple(n // m for n, m in zip(dims, local))
                if op == 19:
                    cmds[3].args[:6] = groups + local
                else:
                    cmds[3].a = own(lib.rm_buffer(dev, 12, 0, struct.pack('<3I', *groups)))
                    cmds[3].args[1:4] = local
            cb = own(lib.rm_record(queue, cmds, len(cmds)))
            checked(lib.rm_commit_unobserved(cb))
            checked(lib.rm_wait(cb, False))
            check(lib.rm_status(cb) == 4, label)
            output = ct.string_at(checked(lib.rm_contents(buf)), words * 4 + len(guard))
            check(output == expected(dims, local, observing) + guard, 'grid mismatch ' + label)
            if layout:
                trace = (Q * 6)()
                check(lib.rm_gpu_trace(cb, trace, 2) == 2 and trace[3] == 1, 'trace ' + label)
                whole = (fast and layout == 'fixed') or op == 20 or observing
                kind = 4 if observing and any(n % m for n, m in zip(dims, local)) else 2 if whole else 3
                check(trace[0] == kind, f'expected module {kind}, got {trace[0]} in {label}')
            count += 1

        group = (8, 8, 1)
        dispatch((1920, 1080, 1), group, 19, fast=True)
        dispatch((512, 128, 1), (7, 5, 1), fast=True)
        dispatch((512, 128, 1), group, 20)
        dispatch((512, 128, 1), group, 19, observing=True)
        dispatch((509, 127, 1), group, observing=True)
        dispatch((509, 127, 1), group)
        dispatch((32, 64, 1), group, fast=True)
        dispatch((256, 72, 1), group)
        dispatch((24, 128, 1), group)
        dispatch((512, 392, 1), (32, 4, 1), fast=True)
        dispatch((7, 8, 1), group)
        dispatch((256, 1, 1), (32, 1, 1))
        dispatch((64, 32, 3), (4, 8, 2))
        print('PASS', lib.rm_name(dev).decode(), count, 'direct, indirect and partition-sensitive grids')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--backend', required=True, type=Path)
    parser.add_argument('--gpu', required=True)
    parser.add_argument('--metallib', required=True, type=Path)
    parser.add_argument('--layout', choices=('fixed', 'dynamic'), help='also check gpu-profile module IDs')
    args = parser.parse_args()
    test(args.backend, args.gpu, args.metallib, args.layout)
