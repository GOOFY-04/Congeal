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


def check_workers(lib, small, stage, blit, private=None, heap=None):
    """Guest LDADDAL -> Vulkan copy -> guest-visible result on an idle buffer."""
    from types import SimpleNamespace
    from guest_shared import workers, join, X0
    from metal_abi import MetalABI

    # Increment the first word of the mapped allocation from each core.
    body = (0xd2800021, 0xaa1303e3, 0xf8e10002, 0xf1000463,
            0x54ffffc1, 0xaa0203e0, 0xd65f03c0)
    vm = workers(4, body)
    iterations = 100_000
    vm.uc.reg_write(X0+19, iterations)
    start = 0x600000000
    entry = dict(handle=small, size=4096, address=0)
    if private:
        entry.update(staging=small, handle=private)
    desc = dict(storageMode=0, size=1 << 20, ranges={3: (65536, 65536+4096), 4: (0, 4096)})
    vm.handle = lambda ptr, kind: desc if kind == 'MTLHeap' else dict(storageMode=int(bool(private)))
    vm.metal = SimpleNamespace(checked=lambda p: p)
    metal = vm.metal_abi = SimpleNamespace(buffers={3: entry}, vm=vm, lib=lib,
                                          placements={3: 7, 4: 7} if heap else {}, heaps={7: heap},
                                          worker_epoch=0, mapping_top=start, page_size=1024)
    try:
        address = MetalABI._contents(metal, 3)
        check(address == start and MetalABI._contents(metal, 3) == start, 'changed mapping')
        vm.uc.mem_write(address, bytes(8))
        for t in list(vm.scheduler.threads.values())[1:]:
            t.arg = address
        results, _, stats = join(vm)
        check(max(results) == 4*iterations-1 and len(set(results)) == 4, 'lost increments')
        check(stats['peakSharedMappings'] == 1 and stats['mappedRounds'] > 0
              and stats['mappedRounds'] == stats['sharedRounds'] == stats['nativeRounds']
              and stats['maxConcurrentEngines'] >= 2 and not stats['replayedSlices']
              and not stats['sharedFallbacks'], 'expected overlapping native CPU workers')
        if heap:
            check(stats['mappedHeapRounds'] == stats['nativeRounds'] and stats['peakHeapMappings'] == 1,
                  'expected shared heap mapping')
        if private:
            blit(small, private, 0, 0, 8)
        blit(private or small, stage, 0, 0, 8)
        check(ct.c_uint64.from_address(lib.rm_contents(stage)).value == 4*iterations,
              'CPU writes did not reach GPU copy')
        ct.c_uint64.from_address(lib.rm_contents(stage)).value = 73
        blit(stage, private or small, 0, 0, 8)
        if private:
            blit(private, small, 0, 0, 8)
        check(int.from_bytes(vm.uc.mem_read(address, 8), 'little') == 73, 'GPU write missing')
        print('PASS 400000 CPU increments and bidirectional Vulkan copies via',
              'managed staging' if private else 'placed buffer' if heap else 'shared buffer')
    finally:
        vm.scheduler.parallel.close()
        if entry['address']:
            vm.uc.mem_unmap(entry['address'], entry['size'])


def check_restore(dll, device, checked, stage, staging, blit, local):
    """Borrow a read-only tensor with a partial last page and GPU writes."""
    from types import SimpleNamespace
    import unicorn as u
    from metal_abi import MetalABI, _plain_memory
    from guest_regions import intersecting

    base = 0x600000000
    size = 2*BLOCK+(64 << 10)
    length = size-35
    uc = u.Uc(u.UC_ARCH_ARM64, u.UC_MODE_ARM)
    check(_plain_memory(uc), 'expected normal guest memory accessors')
    uc.mem_map(base, size, u.UC_PROT_READ)
    original = bytes(range(256))*(size//256)
    uc.mem_write(base, original)
    handles = {1: device}

    def create(kind, desc):
        check(kind == 'MTLBuffer', 'unexpected resource')
        handles[2] = desc
        return 2

    # Let MetalABI bind its own typed command record pointers.
    native = ct.CDLL(str(dll.resolve()))
    native.rm_destroy.argtypes, native.rm_destroy.restype = [P], None
    vm = SimpleNamespace(uc=uc, trace=[], abi=SimpleNamespace(layout={}, ref_offsets={}),
                         extension=SimpleNamespace(jit_ranges={}, mapped={base: size}, borrowed={}),
                         metal=SimpleNamespace(lib=native, checked=checked, destroy=native.rm_destroy),
                         handle=lambda ptr, kind: handles[ptr], obj=create, ref=lambda ptr, change: ptr)
    api = MetalABI(vm)
    buf = api._borrow(1, base, length, 0, 0)
    check(buf == 2 and handles[buf]['length'] == length, 'incorrect borrowed length')
    try:
        entry = api.buffers[buf]
        check(bool(entry.get('localSharedDevice')) == local, 'incorrect borrowed placement')
        check(api._contents(buf) == base and vm.extension.borrowed == {base: size}, 'lost original range')
        expected = bytearray(original)
        for i, off in enumerate((BLOCK-4096, 2*BLOCK-4096, size-8192-64)):
            ct.memset(staging, 0x51+i, 8192)
            blit(stage, entry['handle'], 0, off, 8192)
            expected[off:off+8192] = bytes([0x51+i])*8192
    finally:
        api.release_buffer(buf)
    check(not vm.extension.borrowed and not api.buffer_bytes and not api.local_shared_bytes,
          'outstanding borrowed allocation')
    check(api.local_restore_bytes == (size if local else 0), 'unexpected restore byte count')
    check(intersecting(uc, base, base+size) == [(base, base+size-1, u.UC_PROT_READ)],
          'incorrect restored permissions')
    check(uc.mem_read(base, size) == expected, 'restored data or final page differs')
    uc.mem_unmap(base, size)
    print('PASS', size, 'bytes restored with GPU writes and original guest permissions')


def test(dll, gpu, local, workers=False):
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
        if workers:
            check_workers(lib, small, stage, blit)
        private = keep(lib.rm_buffer(device, 4096, 2, None))
        check(lib.rm_buffer_device_local(private) and not lib.rm_contents(private), 'private buffer changed')
        if workers:
            check_workers(lib, small, stage, blit, private)
            lib.rm_shared_heap.argtypes, lib.rm_shared_heap.restype = [P, ct.c_uint64], P
            lib.rm_heap_buffer.argtypes, lib.rm_heap_buffer.restype = [P, ct.c_uint64, ct.c_uint64], P
            heap = keep(lib.rm_shared_heap(device, 1 << 20))
            guard = keep(lib.rm_heap_buffer(heap, 0, 4096))
            placed = keep(lib.rm_heap_buffer(heap, 65536, 4096))
            check(not lib.rm_buffer_device_local(placed), 'requires cached shared heap')
            ct.memset(checked(lib.rm_contents(guard)), 0xd3, 4096)
            check_workers(lib, placed, stage, blit, heap=heap)
            blit(guard, stage, 0, 0, 4096)
            check(ct.string_at(lib.rm_contents(stage), 4096) == bytes([0xd3])*4096,
                  'adjacent heap placement modified')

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
        if workers:
            check_restore(dll, device, checked, stage, staging, blit, local)
        print('PASS', lib.rm_name(device).decode(), 'local' if local else 'cached', LENGTH, 'bytes')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--backend', type=Path, required=True)
    parser.add_argument('--gpu', required=True)
    parser.add_argument('--local', action='store_true')
    parser.add_argument('--workers', action='store_true', help='test shared ARM64 execution on a live buffer')
    opts = parser.parse_args()
    os.environ['RM_LOCAL_SHARED'] = str(int(opts.local))
    test(opts.backend, opts.gpu, opts.local, opts.workers)
