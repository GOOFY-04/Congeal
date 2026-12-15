"""CPU-encoded compute ICBs for serial Metal encoders.

A guest encodes one dispatch per slot. Expand the selected range just
before commit. No indirect GPU writes or dynamic GPU ranges are supported.
"""
import struct

from image import require
from metal_abi import Record

ICB = 'MTLIndirectCommandBuffer'
COMMAND = 'MTLIndirectComputeCommand'
DESCRIPTOR = 'MTLIndirectCommandBufferDescriptor'
GROUPS, THREADS = 1 << 5, 1 << 6
DISPATCH = {
    'concurrentDispatchThreadgroups:threadsPerThreadgroup:': (GROUPS, 19),
    'concurrentDispatchThreads:threadsPerThreadgroup:': (THREADS, 18),
}


def _reset(vm, ptr):
    item = vm.handle(ptr, COMMAND)
    for obj in vm.objc.owned_arrays.pop(ptr, ()):
        vm.ref(obj, -1)
    item.update(pipeline=0, buffers={}, barrier=False, dispatch=None)


def _range(table, first, length):
    require(0 <= first <= first + length <= table['size'], 'invalid indirect command range')
    return range(first, first + length)


def message(vm, p, kind, item, op, args):
    if kind == 'MTLDevice' and op == 'newIndirectCommandBufferWithDescriptor:maxCommandCount:options:':
        desc, count, options = args[:3]
        config = vm.handle(desc, DESCRIPTOR)
        types = config['commandTypes']
        require(types and not (types & ~(GROUPS | THREADS)), 'only indirect compute is available')
        require(0 < count <= 16384 and (config['inheritBuffers'] or config['maxKernelBufferBindCount'] <= 31),
                'indirect compute command limits')
        require(options in (0, 1, 16, 17), 'unsupported indirect buffer storage')
        table = dict(config, device=p, size=count, storageMode=options >> 4, commands={})
        result = vm.obj(ICB, table)
        vm.objc.owned_arrays[result] = [vm.ref(p, 1)]
        return result
    if kind == ICB:
        if op in ('device', 'size', 'storageMode'):
            return item[op]
        if op == 'indirectComputeCommandAtIndex:':
            index = args[0]
            require(0 <= index < item['size'], 'invalid indirect compute index')
            if index not in item['commands']:
                handle = vm.obj(COMMAND, dict(owner=p))
                _reset(vm, handle)
                item['commands'][index] = handle
                vm.objc.owned_arrays[p].append(handle)
            return item['commands'][index]
        if op == 'resetWithRange:':
            for i in _range(item, *args[:2]):
                if i in item['commands']:
                    _reset(vm, item['commands'][i])
            return 0
    if kind != COMMAND:
        return NotImplemented
    table = vm.handle(item['owner'], ICB)
    if op == 'reset':
        _reset(vm, p)
        return 0
    if op in ('setBarrier', 'clearBarrier'):
        item['barrier'] = op == 'setBarrier'
        return 0
    if op == 'setComputePipelineState:':
        pipeline = vm.handle(args[0], 'MTLComputePipelineState')
        require(not table['inheritPipelineState'] and pipeline['device'] == table['device']
                and pipeline['supportIndirectCommandBuffers'], 'invalid indirect compute pipeline')
        previous = item['pipeline']
        item['pipeline'] = vm.ref(args[0], 1)
    elif op == 'setKernelBuffer:offset:atIndex:':
        buf, offset, slot = args[:3]
        require(not table['inheritBuffers'] and 0 <= slot < table['maxKernelBufferBindCount'],
                'invalid indirect compute binding')
        if buf:
            binding = vm.handle(buf, 'MTLBuffer')
            require(binding['device'] == table['device'] and offset < binding['length'],
                    'invalid indirect compute buffer')
        previous = item['buffers'].get(slot, (0, 0))[0]
        item['buffers'][slot] = (vm.ref(buf, 1) if buf else 0, offset)
    elif op in DISPATCH:
        flag, command = DISPATCH[op]
        require(flag & table['commandTypes'] and not item['dispatch'], 'invalid indirect dispatch')
        grid, group = (struct.unpack('<3Q', vm.uc.mem_read(p, 24)) for p in args[:2])
        require(all(0 < n <= 0xffffffff for n in grid+group), 'invalid indirect dispatch size')
        item['dispatch'] = (command, grid, group)
        return 0
    else:
        return NotImplemented
    vm.objc.owned_arrays[p] = [v for v in (item['pipeline'], *(b for b, _ in item['buffers'].values())) if v]
    if previous:
        vm.ref(previous, -1)
    return 0


def encode(encoder, cmd, state, ptr, first, length):
    table = encoder.vm.handle(ptr, ICB)
    require(table['device'] == state['device'], 'cross-device indirect commands')
    slots = _range(table, first, length)
    if not slots:
        return
    state['indirectSlots'] = state.get('indirectSlots', 0) + length
    require(state['indirectSlots'] <= 65536, 'too many indirect command slots')
    require(not state.get('indirectUnsupportedBindings'), 'unsupported indirect resource type')
    encoder._hold(cmd, ptr)
    # Keep an unambiguous position among direct dispatches. Only commands
    # in the chosen range are fetched when the command buffer is committed.
    state.setdefault('indirect', {})[len(state['records'])] = (
        ptr, slots, state['pipeline'], state['computeBindings'].copy())
    state['records'].append(Record(op=0))


def expand(encoder, cmd, state):
    if not state.get('indirect'):
        return state['records'], 0
    vm = encoder.vm
    out, count = [], 0
    for index, record in enumerate(state['records']):
        call = state['indirect'].get(index)
        if not call:
            out.append(record)
            continue
        ptr, slots, parent, saved = call
        table = vm.handle(ptr, ICB)
        # The enclosing encoder is serial. Preserve the barriers before
        # and after the range and every barrier requested inside it.
        out.append(Record(op=21))
        previous_slots = set(saved)
        changed = set()
        for slot in slots:
            handle = table['commands'].get(slot)
            if not handle:
                continue
            item = vm.handle(handle, COMMAND)
            if item['barrier']:
                out.append(Record(op=21))
            if item['dispatch'] is None:
                continue
            if table['inheritPipelineState']:
                require(parent and vm.handle(parent, 'MTLComputePipelineState')['supportIndirectCommandBuffers'],
                        'missing inherited compute pipeline')
            else:
                pso = item['pipeline']
                require(pso in vm.pipeline.compute, 'missing indirect compute pipeline')
                encoder._hold(cmd, pso)
                out.append(Record(op=11, a=vm.pipeline.compute[pso]))
            if not table['inheritBuffers']:
                bindings = item['buffers']
                for i in sorted(previous_slots.union(bindings)):
                    buf, offset = bindings.get(i, (0, 0))
                    if buf:
                        encoder._hold(cmd, buf)
                    rec = Record(op=12, slot=i, a=vm.metal_abi.buffers[buf]['handle'] if buf else None)
                    rec.args[0] = offset
                    out.append(rec)
                    changed.add(i)
                previous_slots = set(bindings)
            op, grid, group = item['dispatch']
            rec = Record(op=op)
            rec.args[:6] = grid + group
            out.append(rec)
            count += 1
            require(len(out) <= 65536, 'too many indirect compute records')
        out.append(Record(op=21))
        if parent and not table['inheritPipelineState']:
            out.append(Record(op=11, a=vm.pipeline.compute[parent]))
        for i in sorted(changed):
            out.append(saved.get(i, Record(op=12, slot=i)))
        require(len(out) <= 65536, 'too many indirect compute records')
    require(len(out) <= 65536, 'too many compute records')
    return out, count
