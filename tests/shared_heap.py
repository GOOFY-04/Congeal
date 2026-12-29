"""Verify actual Vulkan heap aliases through guest Metal selectors."""
from pathlib import Path
import argparse
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'pebble-lab/darwin'))
from image import require
from runtime import Darwin
from unicorn.arm64_const import UC_ARM64_REG_X1 as X1


def exercise(vm):
    def send(p, op, *args):
        return vm.dispatch(False, p, vm.objc.sel(op), *args, *([0] * (6 - len(args))))

    device = vm.service('MTLCreateSystemDefaultDevice', *([0] * 8))
    desc = send(vm.objc.cls('MTLHeapDescriptor'), 'new')
    page = vm.metal_abi.page_size
    size = send(device, 'heapBufferSizeAndAlignWithLength:options:', 133, 0)
    align = vm.uc.reg_read(X1)
    require(size == page and align == page, 'shared reservation must cover a whole page')
    send(desc, 'setStorageMode:', 0)
    send(desc, 'setType:', 1)
    send(desc, 'setSize:', page * 3)
    heap = send(device, 'newHeapWithDescriptor:', desc)
    op = 'newBufferWithLength:options:offset:'
    first = send(heap, op, 133, 0, page)
    second = send(heap, op, 133, 0, page)
    third = send(heap, op, page, 0, page * 2)
    require(not send(heap, op, page + 1, 0, page * 2), 'placement beyond heap')
    for options, offset in ((32, 0), (0, 1), (1, 0)):
        try:
            send(heap, op, 128, options, offset)
        except ValueError:
            continue
        raise AssertionError('invalid placement accepted')
    require(send(first, 'length') == 133 and send(first, 'heapOffset') == page, 'placement metadata')
    a, b, c = (send(p, 'contents') for p in (first, second, third))
    require(len({a, b, c}) == 3, 'separate guest mappings')
    vm.uc.mem_write(c, b'next')
    vm.uc.mem_write(a, b'alias')
    require(vm.uc.mem_read(b, 5) == b'alias' and vm.uc.mem_read(c, 4) == b'next', 'alias data')
    vm.ref(heap, -1)
    vm.ref(first, -1)
    require(heap in vm.metal_abi.heaps and vm.uc.mem_read(b, 5) == b'alias', 'heap lifetime')
    vm.ref(second, -1)
    vm.ref(third, -1)
    require(heap not in vm.metal_abi.heaps, 'heap leak')
    send(desc, 'setType:', 0)
    auto = send(device, 'newHeapWithDescriptor:', desc)
    small = [send(auto, 'newBufferWithLength:options:', 5, 0) for _ in range(4)]
    require(all(small[:3]) and not small[3], 'automatic placement exhaustion')
    vm.ref(small[1], -1)
    reuse = send(auto, 'newBufferWithLength:options:', 5, 0)
    require(send(reuse, 'heapOffset') == page, 'reclaim released range')
    for p in (reuse, small[0], small[2], auto, desc, device):
        vm.ref(p, -1)
    require(vm.metal_abi.heap_bytes == 0, 'heap accounting')
    print('Shared placement, aliases, bounds, automatic reuse and ownership passed')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--guest', type=Path, default=ROOT/'pebble-lab/build/PebbleProbe.app')
    parser.add_argument('--backend', type=Path, default=ROOT/'target/release/reverse_molten.dll')
    parser.add_argument('--gpu', default='')
    options = parser.parse_args()
    vm = Darwin(options.guest, frameworks=True, backend=options.backend, gpu=options.gpu)
    try:
        exercise(vm)
    finally:
        vm.close()
