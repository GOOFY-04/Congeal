"""Run exact-source MSL 3.0 kernels through the Metal ABI on a Vulkan GPU."""
import argparse
from pathlib import Path
import struct
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/'tools'), str(ROOT/'pebble-lab/darwin')]
from build_compute_probes import requests  # noqa: E402
from image import require  # noqa: E402
from metal_manifest import load  # noqa: E402
from msl import compile_library  # noqa: E402
from runtime import Darwin  # noqa: E402


def exercise(vm, manifest, digest):
    def send(receiver, selector, *args):
        return vm.dispatch(False, receiver, vm.objc.sel(selector), *args, *([0] * (6-len(args))))

    dev = vm.service('MTLCreateSystemDefaultDevice', *([0]*8))
    native = vm.handle(dev, 'MTLDevice')
    queue = send(dev, 'newCommandQueue')
    library = load(manifest, digest, allow_archive=False)
    sources = requests()
    require(library.keys() == sources.keys(), 'wrong compute source, options or dialect')
    vm.manifest_cache = library
    error = vm.alloc(8)
    libraries = {}
    for _, source in sources.values():
        lib = compile_library(vm, native, source, {'languageVersion': 0x30000, 'fastMathEnabled': False}, error)
        require(lib and vm.compilations[-1].get('manifestHit'), 'expected exact MSL 3.0')
        libraries[source] = lib

    def submit(kernel, count, width, *inputs):
        signature = b'void '+kernel.encode()+b'('
        lib = next(lib for source, lib in libraries.items() if signature in source)
        fn = send(lib, 'newFunctionWithName:', vm.kit.nsstring(kernel))
        require(fn, 'missing '+kernel)
        pipeline = send(dev, 'newComputePipelineStateWithFunction:error:', fn, error)
        if not pipeline:
            raise RuntimeError(kernel + ' ' + str(vm.trace[-1])[:640])
        require(send(pipeline, 'threadExecutionWidth') == 32, 'expected a SIMD32 device')
        cmd = send(queue, 'commandBuffer')
        enc = send(cmd, 'computeCommandEncoder')
        send(enc, 'setComputePipelineState:', pipeline)
        output = []
        for slot, data in enumerate(inputs):
            buf = send(dev, 'newBufferWithLength:options:', len(data), 0)
            addr = send(buf, 'contents')
            vm.uc.mem_write(addr, data)
            output.append((addr, len(data)))
            send(enc, 'setBuffer:offset:atIndex:', buf, 0, slot)
        groups, lanes = [vm.bytes(struct.pack('<3Q', n, 1, 1)) for n in (count, width)]
        send(enc, 'dispatchThreadgroups:threadsPerThreadgroup:', groups, lanes)
        send(enc, 'endEncoding')
        send(cmd, 'commit')
        send(cmd, 'waitUntilCompleted')
        require(send(cmd, 'status') == 4 and not send(cmd, 'error'), 'failed submission '+kernel)
        return tuple(bytes(vm.uc.mem_read(addr, size)) for addr, size in output)

    # The implementation lowers weak CAS to SPIR-V's strong bitwise CAS.
    cases = [(0, 0), (0, 0x80000000), (0x80000000, 0), (0x80000000, 0x80000000),
             (0x3f800000, 0x40000000), (0x7fc002ab, 0x7fc002ab),
             (0x7fc002ab, 0x7fc002ac), (0x7f800000, 0x7f800000)] * 4
    words = b''.join(struct.pack('<I', old) for old, _ in cases)
    desired, guard = 0x40b00000, 0xabadcafe
    args = b''.join(struct.pack('<4I', cmp, desired, 0x55555555, guard) for _, cmp in cases)
    actual, seen = submit('float_compare', 1, 32, words, args)
    for i, (old, cmp) in enumerate(cases):
        require(struct.unpack_from('<I', actual, 4*i)[0] == (desired if old == cmp else old),
                f'CAS write at {i}')
        require(struct.unpack_from('<4I', seen, 16*i) == (cmp, desired, old, guard), f'observed word at {i}')
    print('PASS 32 bitwise float comparisons including signed zeros and NaN payloads')
    n = 512
    for _ in range(3):
        total, data = submit('float_tickets', n//64, 64, bytes(4), b'\xff'*(4*n))
        require(total == struct.pack('<f', n) and sorted(struct.unpack(f'<{n}I', data)) == list(range(n)),
                'lost or duplicated tickets')
    print('PASS 3 x 512 contending compare-exchange lanes')

    data, = submit('probe_simd32', 4, 96, bytes(4*96*32))
    for i in range(384):
        lane, base = i%32, i & ~31
        want = (32, lane, base*32+528, base+32, i^17, base+7, 1, 0)
        require(struct.unpack_from('<8I', data, i*32) == want, f'bad subgroup {i}')
    print('PASS 12 SIMD32 reductions, shuffle, broadcast and votes')

    tiles = 8
    inputs = [[float((j*mul+i*7+j//12)%23-11) for i in range(tiles) for j in range(96)]
              for mul in (3, 5)]
    left, right = inputs
    expected = [-8192.] * (96*tiles)

    def pack(values):
        return struct.pack(f'<{len(values)}f', *values)

    output = pack(expected)

    for offset in range(0, len(left), 96):
        for y in range(8):
            for x in range(8):
                expected[offset+12*y+x+3] = 2+sum(
                    left[offset+12*y+2+k]*right[offset+12*x+1+k] for k in range(8))
    lhs, rhs, result = submit('tiled_product', tiles, 32, pack(left), pack(right), output)
    require(lhs == pack(left) and rhs == pack(right), 'matrix input overwritten')
    require(result == pack(expected), 'matrix product or row guards differ')
    require(vm.encoder.completed_dispatches == 6, 'incomplete compute run')
    print('PASS 8 transposed 8x8 matrix products with padded input and output rows')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--guest', type=Path, default=ROOT/'pebble-lab/build/PebbleProbe.app')
    parser.add_argument('--backend', type=Path, required=True)
    parser.add_argument('--gpu', required=True)
    parser.add_argument('--manifest', type=Path, required=True)
    parser.add_argument('--sha256', required=True)
    args = parser.parse_args()
    machine = Darwin(args.guest, diagnostic=True, frameworks=True, backend=args.backend, gpu=args.gpu)
    try:
        exercise(machine, args.manifest, args.sha256)
    finally:
        machine.close()
