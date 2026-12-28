"""Function-derived sampler-only Metal argument buffers."""

import ctypes as ct
import struct

from image import require

P, U, Q = ct.c_void_p, ct.c_uint32, ct.c_uint64
MAX_SAMPLERS = 4096


class Member(ct.Structure):
    _fields_ = [('index', U), ('count', U), ('offset', Q), ('stride', Q)]


def create(bridge, function, index):
    vm = bridge.vm
    layout = getattr(vm.metal.lib, 'rm_sampler_layout', None)
    require(layout is not None, 'rebuild backend for sampler argument buffers')
    require(0 <= index < 1 << 32, 'invalid argument buffer index')
    layout.argtypes = [P, U, ct.POINTER(Q), ct.POINTER(Member), ct.c_size_t]
    layout.restype = ct.c_int32
    dims, members = (Q * 2)(), (Member * MAX_SAMPLERS)()
    n = layout(function, index, dims, members, len(members))
    if n < 0:
        raise NotImplementedError('sampler layout: ' + vm.metal.last_error().decode(errors='replace')[:512])
    size, alignment = dims
    require(0 < n <= len(members) and size > 0 and alignment > 0, 'invalid sampler layout')
    offsets = {}
    for m in members[:n]:
        require(0 < m.count <= MAX_SAMPLERS - len(offsets) and
                (m.count == 1 or m.stride >= 8), 'invalid sampler member')
        for j in range(m.count):
            slot, offset = m.index + j, m.offset + j * m.stride
            require(slot not in offsets and offset + 8 <= size, 'invalid sampler range')
            offsets[slot] = offset
    state = dict(encodedLength=size, alignment=alignment, offsets=offsets,
                 buffer=0, base=0, device=vm.default_device)
    encoder = vm.obj('MTLArgumentEncoder', state)
    bridge._retain(encoder, 'device', state['device'])
    return encoder


def resource_id(bridge, ptr):
    if not ptr:
        return 0
    vm = bridge.vm
    vm.handle(ptr, 'MTLSamplerState')
    get_id = getattr(vm.metal.lib, 'rm_sampler_gpu_id', None)
    require(get_id is not None, 'rebuild backend for sampler resource IDs')
    get_id.argtypes = [P]
    get_id.restype = Q
    result = get_id(bridge.native(ptr))
    require(result != 0, 'invalid sampler resource ID')
    return result


def send(bridge, encoder, state, op, args):
    vm = bridge.vm
    if op in ('device', 'encodedLength', 'alignment'):
        return state[op]
    if op in ('setArgumentBuffer:offset:', 'setArgumentBuffer:startOffset:arrayElement:'):
        buf, start = args[:2]
        length = state['encodedLength']
        base = start + (args[2] * length if op.endswith('arrayElement:') else 0)
        if buf:
            data = vm.handle(buf, 'MTLBuffer')
            require(data['device'] == state['device'] and data['storageMode'] != 2,
                    'argument buffer must be CPU-visible on the encoder device')
            require(0 <= base <= data['length'] - length and base % state['alignment'] == 0,
                    'invalid argument buffer offset')
        bridge._retain(encoder, 'buffer', buf)
        state.update(buffer=buf, base=base)
        return 0
    if op == 'setSamplerState:atIndex:':
        start, pointers = args[1], (args[0],)
    elif op == 'setSamplerStates:withRange:':
        source, start, count = args[:3]
        if not count:
            return 0
        require(source and 0 < count <= len(state['offsets']), 'invalid sampler count')
        pointers = struct.unpack(f'<{count}Q', vm.uc.mem_read(source, count * 8))
    else:
        return NotImplemented
    buf = state['buffer']
    require(buf, 'missing argument buffer')
    # Resolve the entire range before writing, including gaps in [[id(n)]].
    writes = []
    for j, ptr in enumerate(pointers):
        offset = state['offsets'].get(start + j)
        require(offset is not None, 'missing sampler argument index')
        if ptr:
            sampler = vm.handle(ptr, 'MTLSamplerState')
            require(sampler['supportArgumentBuffers'] and sampler['device'] == state['device'],
                    'incompatible argument buffer sampler')
        writes.append((state['base'] + offset, struct.pack('<Q', resource_id(bridge, ptr))))
    address = vm.metal_abi._contents(buf)
    require(address, 'unmapped argument buffer')
    entry = vm.metal_abi.buffers[buf]
    if 'dirty' in entry:
        vm.metal_abi._modify_ranges(entry, [(pos, pos + 8) for pos, _ in writes])
    for pos, raw in writes:
        vm.uc.mem_write(address + pos, raw)
    return 0
