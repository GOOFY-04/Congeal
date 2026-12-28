"""Check optional per-encoder Vulkan timestamps without a guest or licensed shader."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import ctypes as ct
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from depth_only import B, P, Q, Record, api, check  # noqa: E402


def test(dll, gpu):
    lib = api(dll)
    for name, result, args in (
            ('gpu_profile', None, [B]), ('gpu_trace', ct.c_int32, [P, ct.POINTER(Q), ct.c_size_t]),
            ('commit_unobserved', B, [P]), ('command_times', B, [P, ct.POINTER(Q)])):
        function = getattr(lib, 'rm_' + name)
        function.argtypes, function.restype = args, result
    with ExitStack() as stack:
        def own(ptr):
            if not ptr:
                raise RuntimeError(lib.rm_last_error().decode(errors='replace'))
            stack.callback(lib.rm_destroy, ptr)
            return ptr

        for index in range(16):
            device = lib.rm_device(index)
            if device and gpu.casefold() in lib.rm_name(device).decode().casefold():
                own(device)
                break
            if device:
                lib.rm_destroy(device)
        else:
            raise RuntimeError('matching Vulkan device unavailable')
        queue = own(lib.rm_object(device, 1, 8))
        n = 65536
        src = own(lib.rm_buffer(device, n, 2, None))
        dst = own(lib.rm_buffer(device, n, 0, None))
        records = (Record * 6)()
        records[0].op = records[3].op = 1
        records[2].op = records[5].op = 4
        records[1].op, records[1].a, records[1].slot = 6, src, 0x93
        records[1].args[1] = n
        records[4].op, records[4].a, records[4].b = 5, src, dst
        records[4].args[2] = n
        out = (Q*6)()
        times = (Q*4)()

        def record():
            return lib.rm_record(queue, records, len(records))

        def submit(cmd):
            check(lib.rm_commit_unobserved(cmd) and lib.rm_wait(cmd, False)
                  and lib.rm_status(cmd) == 4 and lib.rm_command_times(cmd, times)
                  and 0 < times[2] <= times[3], 'GPU completion or timestamps missing')
            check(ct.string_at(lib.rm_contents(dst), n) == b'\x93' * n, 'blit data mismatch')

        lib.rm_gpu_profile(True)
        stack.callback(lib.rm_gpu_profile, False)
        cmd = own(record())
        check(lib.rm_gpu_trace(cmd, out, 2) < 0, 'accepted an uncommitted command')
        submit(cmd)
        check(lib.rm_gpu_trace(cmd, None, 2) < 0 and lib.rm_gpu_trace(cmd, out, 1) < 0
              and lib.rm_gpu_trace(dst, out, 2) < 0, 'accepted invalid trace request')
        check(lib.rm_gpu_trace(cmd, out, 2) == 2 and out[:2] == out[3:5] == [1, 0]
              and out[2]+out[5] > 0, 'missing encoder timestamps')
        previous = list(out)
        with ThreadPoolExecutor(max_workers=1) as pool:
            other = own(pool.submit(record).result())
            submit(other)
            check(lib.rm_gpu_trace(other, out, 2) < 0, 'profiling crossed recording threads')
        # Slot zero is the start mark. Crossing the capacity must produce
        # an unavailable trace, never a plausible-looking truncated prefix.
        many = (Record * (512 * len(records)))(*(list(records) * 512))
        overflow = own(lib.rm_record(queue, many, len(many)))
        submit(overflow)
        full = (Q * (3 * 1024))()
        check(lib.rm_gpu_trace(overflow, full, 1024) < 0, 'accepted an incomplete trace')
        lib.rm_gpu_profile(False)
        disabled = own(record())
        submit(disabled)
        check(lib.rm_gpu_trace(disabled, out, 2) < 0, 'disabled command was profiled')
        check(lib.rm_gpu_trace(cmd, out, 2) == 2 and list(out) == previous,
              'subsequent work changed a completed trace')
        print('PASS', lib.rm_name(device).decode(), 'timestamps, thread isolation and overflow rejection')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--backend', required=True, type=Path)
    parser.add_argument('--gpu', required=True)
    args = parser.parse_args()
    test(args.backend.resolve(strict=True), args.gpu)
