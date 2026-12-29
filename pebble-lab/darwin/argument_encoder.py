"""Reflected sampler layouts and explicit Metal resource argument buffers."""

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


POINTER, TEXTURE, SAMPLER = 60, 58, 59
SINGLE = {'setBuffer:offset:atIndex:': POINTER, 'setTexture:atIndex:': TEXTURE,
          'setSamplerState:atIndex:': SAMPLER}
RANGE = {'setBuffers:offsets:withRange:': POINTER, 'setTextures:withRange:': TEXTURE,
         'setSamplerStates:withRange:': SAMPLER}


def descriptors(bridge, device, array):
    vm = bridge.vm
    obj = vm.objects.get(array)
    require(obj and obj[0] in ('NSArray', 'NSMutableArray') and isinstance(obj[1], (list, tuple))
            and 0 < len(obj[1]) <= MAX_SAMPLERS, 'expected a nonempty argument descriptor array')
    offsets, types = {}, {}
    for ptr in obj[1]:
        desc = vm.handle(ptr, 'MTLArgumentDescriptor')
        require(desc, 'uninitialized argument descriptor')
        slot, count, kind = desc['index'], desc['arrayLength'], desc['dataType']
        require(kind in (POINTER, TEXTURE, SAMPLER) and desc['access'] in (0, 1, 2)
                and (kind != SAMPLER or desc['access'] == 0)
                and not desc['constantBlockAlignment'], 'unsupported resource descriptor')
        require(0 <= slot < MAX_SAMPLERS and 0 < count <= MAX_SAMPLERS - slot,
                'argument descriptor slot limit')
        for i in range(slot, slot + count):
            require(i not in types, 'overlapping argument descriptors')
            types[i] = kind
    # Resource-only layout. Metal argument IDs need not be contiguous.
    for n, slot in enumerate(sorted(types)):
        offsets[slot] = 8 * n
    state = dict(encodedLength=len(types) * 8, alignment=8, offsets=offsets, types=types,
                 buffer=0, base=0, device=device)
    encoder = vm.obj('MTLArgumentEncoder', state)
    bridge._retain(encoder, 'device', device)
    return encoder


def gpu_word(vm, ptr, kind, offset=0):
    if not ptr:
        require(not offset, 'nonzero offset on nil buffer')
        return 0
    if kind == POINTER:
        buf = vm.handle(ptr, 'MTLBuffer')
        require(0 <= offset < buf['length'], 'argument buffer pointer out of bounds')
        handle = vm.metal_abi.buffers[ptr]['handle']
        api = 'rm_buffer_gpu_address'
    else:
        vm.handle(ptr, 'MTLTexture')
        handle = vm.metal_abi.textures[ptr]
        api = 'rm_texture_gpu_id'
    read = getattr(vm.metal.lib, api, None)
    require(read, 'rebuild backend for resource argument buffers')
    read.argtypes, read.restype = [P], Q
    word = read(handle)
    require(word and 0 < word + offset < 1 << 64, 'invalid GPU resource word')
    return word + offset


def store_resources(bridge, state, op, args):
    vm = bridge.vm
    buf = state['buffer']
    require(buf, 'missing argument buffer')
    if op in SINGLE:
        kind = SINGLE[op]
        start = args[2] if kind == POINTER else args[1]
        pointers = [args[0]]
        offsets = [args[1] if kind == POINTER else 0]
    elif op in RANGE:
        kind = RANGE[op]
        source = args[0]
        start, count = args[2:4] if kind == POINTER else args[1:3]
        if count == 0:
            return 0
        require(source and 0 < count <= len(state['offsets']), 'invalid resource count')
        pointers = struct.unpack(f'<{count}Q', vm.uc.mem_read(source, count * 8))
        offsets = (struct.unpack(f'<{count}Q', vm.uc.mem_read(args[1], count * 8))
                   if kind == POINTER and args[1] else [0] * count)
    else:
        return NotImplemented
    writes = []
    # Validate the entire array before touching any guest-visible slot.
    for slot, ptr, displacement in zip(range(start, start + len(pointers)), pointers, offsets):
        pos = state['offsets'].get(slot)
        require(pos is not None and state['types'][slot] == kind, 'argument type or index mismatch')
        if kind == SAMPLER:
            if ptr:
                sampler = vm.handle(ptr, 'MTLSamplerState')
                require(sampler['supportArgumentBuffers'] and sampler['device'] == state['device'],
                        'incompatible argument buffer sampler')
            word = resource_id(bridge, ptr)
        else:
            if ptr:
                require(vm.metal_abi.devices.get(ptr) == state['device'], 'argument resource device mismatch')
            word = gpu_word(vm, ptr, kind, displacement)
        writes.append((state['base'] + pos, struct.pack('<Q', word)))
    return publish(vm, buf, writes)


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
    if 'types' in state:
        return store_resources(bridge, state, op, args)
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
    return publish(vm, buf, writes)


def publish(vm, buf, writes):
    address = vm.metal_abi._contents(buf)
    require(address, 'unmapped argument buffer')
    entry = vm.metal_abi.buffers[buf]
    if 'dirty' in entry:
        vm.metal_abi._modify_ranges(entry, [(pos, pos + 8) for pos, _ in writes])
    for pos, raw in writes:
        vm.uc.mem_write(address + pos, raw)
    return 0
