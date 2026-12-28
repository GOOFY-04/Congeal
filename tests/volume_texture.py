"""Upload a pitched subvolume and verify every returned texel and untouched padding."""
import argparse
import ctypes as ct
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace

from drawable_queue import Metal, MetalABI, Record, commit_for_wait


def test(dll, gpu):
    metal = Metal(dll.resolve())
    check, lib = metal.checked, metal.lib
    with ExitStack() as stack:
        def own(ptr):
            check(ptr)
            stack.callback(metal.destroy, ptr)
            return ptr

        device = own(metal.pick(gpu))
        vm = SimpleNamespace(metal=metal, abi=SimpleNamespace(layout={}, ref_offsets={}),
                             extension=SimpleNamespace(experimental_family=4),
                             uc=SimpleNamespace(query=lambda _: 4096))
        abi = MetalABI(vm)
        abi._bind()
        profile = abi.supports_family(device, 1004)
        assert not abi.supports_family(device, 1005)
        queue = own(lib.rm_object(device, 1, 8))
        tex = own(lib.rm_texture_with_depth(device, 70, 16, 16, 1, 2, 2, 1, 7, 1, 8))
        size = 4096
        src = own(lib.rm_buffer(device, size, 0, None))
        dst = own(lib.rm_buffer(device, size, 0, None))
        payload = bytes((x * 13 + x // 31) % 251 for x in range(size))
        ct.memmove(check(lib.rm_contents(src)), payload, size)
        out = check(lib.rm_contents(dst))
        ct.memset(out, 255, size)
        # Nonzero origin (1,2,1) at level one, 5 x 4 x 3 RGBA8 texels.
        records = (Record * 4)(Record(1), Record(8, 0, src, tex), Record(9, 0, tex, dst), Record(4))
        records[1].args[:] = 16, 64, 384, 5, 4, 3, 1, 2, 1, 1, 0, 0
        records[2].args[:] = 32, 32, 160, 5, 4, 3, 1, 2, 1, 1, 0, 0
        cmd = own(lib.rm_record(queue, records, 4))
        check(commit_for_wait(lib, cmd))
        check(lib.rm_wait(cmd, False))
        expect = bytearray([255] * size)
        for z in range(3):
            for y in range(4):
                a, b = 16 + z * 384 + y * 64, 32 + z * 160 + y * 32
                expect[b:b + 20] = payload[a:a + 20]
        assert ct.string_at(out, size) == expect, 'bad pitched volume roundtrip'
        print(f'PASS pitched 3D texture upload/download, profile 4 available: {profile}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--backend', type=Path, required=True)
    parser.add_argument('--gpu', default='4060')
    options = parser.parse_args()
    test(options.backend, options.gpu)
