"""Exercise cached and device-local shared buffers on one discrete Vulkan adapter."""
import argparse
from contextlib import ExitStack
import ctypes as ct
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from depth_only import B, P, Record, api, check  # noqa: E402

BLOCK = 16 << 20
LENGTH = BLOCK + (64 << 10)


def test(dll, gpu, local):
    lib = api(dll)
    for name in ('rm_commit_unobserved', 'rm_buffer_device_local', 'rm_device_unified_memory'):
        fn = getattr(lib, name)
        fn.argtypes, fn.restype = [P], B
    with ExitStack() as resources:
        def checked(value):
            check(value, lib.rm_last_error().decode(errors='replace'))
            return value

        def keep(value):
            resources.callback(lib.rm_destroy, checked(value))
            return value

        for index in range(16):
            device = lib.rm_device(index)
            if device and gpu.casefold() in lib.rm_name(device).decode().casefold():
                keep(device)
                break
            if device:
                lib.rm_destroy(device)
        else:
            raise RuntimeError('GPU unavailable')
        check(not lib.rm_device_unified_memory(device), 'requires a discrete GPU')
        queue = keep(lib.rm_object(device, 1, 4))

        def blit(src, dst, offset, into, size):
            records = (Record*3)()
            records[0].op, records[2].op = 1, 4
            records[1].op, records[1].a, records[1].b = 5, src, dst
            records[1].args[:3] = (offset, into, size)
            cmd = keep(lib.rm_record(queue, records, len(records)))
            checked(lib.rm_commit_unobserved(cmd))
            checked(lib.rm_wait(cmd, False))
            check(lib.rm_status(cmd) == 4, 'blit failed')

        stage = keep(lib.rm_buffer(device, BLOCK, 0, None))
        small = keep(lib.rm_buffer(device, 4096, 0, None))
        for buf in (stage, small):
            check(not lib.rm_buffer_device_local(buf), 'unexpected placement of ordinary allocation')
        private = keep(lib.rm_buffer(device, 4096, 2, None))
        check(lib.rm_buffer_device_local(private) and not lib.rm_contents(private), 'private buffer changed')

        initial = bytes(range(256))*(LENGTH//256)
        buf = keep(lib.rm_buffer(device, LENGTH, 0, initial))
        check(lib.rm_buffer_device_local(buf) == local, 'unexpected large buffer placement')
        mapped = checked(lib.rm_contents(buf))
        staging = checked(lib.rm_contents(stage))
        expected = bytearray(initial)
        # Exercise host writes, GPU writes crossing the readback boundary,
        # and a direct coherent CPU read without an explicit invalidate.
        ct.memset(mapped, 0x35, 4096)
        expected[:4096] = b'5'*4096
        ct.memset(staging, 0x5a, 8192)
        blit(stage, buf, 0, BLOCK-4096, 8192)
        expected[BLOCK-4096:BLOCK+4096] = b'Z'*8192
        check(ct.string_at(mapped+BLOCK-4, 8) == b'Z'*8, 'missing GPU write')
        for start in range(0, LENGTH, BLOCK):
            size = min(BLOCK, LENGTH-start)
            blit(buf, stage, start, 0, size)
            check(ct.string_at(staging, size) == expected[start:start+size], 'readback mismatch')
        check(lib.rm_contents(buf) == mapped, 'host mapping changed')
        print('PASS', lib.rm_name(device).decode(), 'local' if local else 'cached', LENGTH, 'bytes')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--backend', type=Path, required=True)
    parser.add_argument('--gpu', required=True)
    parser.add_argument('--local', action='store_true')
    opts = parser.parse_args()
    os.environ['RM_LOCAL_SHARED'] = str(int(opts.local))
    test(opts.backend, opts.gpu, opts.local)
