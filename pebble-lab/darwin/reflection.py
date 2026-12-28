"""Bridge Metal reflection to the same native descriptor used for dispatch."""
import ctypes as ct
import hashlib
import struct

from image import require

P, U, N = ct.c_void_p, ct.c_uint32, ct.c_size_t


class Row(ct.Structure):
    _fields_ = [('name', ct.c_char*256), ('index', U), ('type', U), ('access', U), ('flags', U)]


class Binding(Row):
    _fields_ = [('alignment', ct.c_uint64), ('dataSize', ct.c_uint64), ('dataType', U),
                ('textureType', U), ('arrayLength', U), ('depthTexture', U)]


class Constant(ct.Structure):
    _fields_ = [('name', ct.c_char_p), ('index', U), ('type', U), ('bytes', ct.c_char_p), ('size', N)]


def _api(vm):
    lib = vm.metal.lib
    if not hasattr(lib, 'rm_reflect_function'):
        raise NotImplementedError('rebuild the Vulkan backend for AIR reflection')
    lib.rm_reflect_function.argtypes = [P, U, ct.POINTER(Row), N]
    lib.rm_reflect_function.restype = ct.c_int32
    lib.rm_specialize_function.argtypes = [P, ct.POINTER(Constant), N]
    lib.rm_specialize_function.restype = P
    return lib


def _rows(rows, count):
    require(0 <= count <= len(rows), 'invalid AIR reflection count')
    result = []
    for r in rows[:count]:
        item = dict(name=r.name.decode(), index=r.index, type=r.type, access=r.access, flags=r.flags)
        if isinstance(r, Binding):
            if r.type == 0:
                item.update(bufferAlignment=r.alignment, bufferDataSize=r.dataSize, bufferDataType=r.dataType)
            elif r.type == 1:
                item.update(threadgroupMemoryAlignment=r.alignment, threadgroupMemoryDataSize=r.dataSize)
            elif r.type == 2:
                item.update(textureDataType=r.dataType, textureType=r.textureType,
                            arrayLength=r.arrayLength, isDepthTexture=r.depthTexture)
        result.append(item)
    return result


def reflect(vm, fn, query):
    native = vm.handle(fn, 'MTLFunction')
    lib = _api(vm)
    rows = (Row * (0 if query == 0 else 1024))()
    n = lib.rm_reflect_function(native, query, rows, len(rows))
    if n < 0:
        raise NotImplementedError('AIR reflection: ' + vm.metal.last_error().decode(errors='replace')[:512])
    if not query:
        return n
    return _rows(rows, n)


def _compute_rows(vm, function):
    native = getattr(vm.metal.lib, 'rm_reflect_compute', None)
    if native is None:
        return reflect(vm, function, 2)
    native.argtypes = [P, ct.POINTER(Binding), N]
    native.restype = ct.c_int32
    rows = (Binding * 1024)()
    n = native(vm.handle(function, 'MTLFunction'), rows, len(rows))
    if n < 0:
        raise NotImplementedError('AIR compute reflection: ' + vm.metal.last_error().decode(errors='replace')[:512])
    return _rows(rows, n)


def _render_rows(vm, state):
    native = getattr(vm.metal.lib, 'rm_reflect_render', None)
    if native is None:
        raise NotImplementedError('rebuild the Vulkan backend for render reflection')
    native.argtypes = [P, P, P, P, ct.POINTER(Binding), ct.POINTER(Binding), N, ct.POINTER(U)]
    native.restype = ct.c_int32
    device = vm.handle(state['device'], 'MTLDevice')
    vertex = vm.handle(state['vertexFunction'], 'MTLFunction')
    fragment = vm.handle(state['fragmentFunction'], 'MTLFunction') if state['fragmentFunction'] else None
    vs, fs, count = (Binding * 1024)(), (Binding * 1024)(), U()
    n = native(device, vertex, fragment, ct.byref(state['graphics']), vs, fs, len(vs), ct.byref(count))
    if n < 0:
        raise NotImplementedError('AIR render reflection: ' + vm.metal.last_error().decode(errors='replace')[:512])
    return _rows(vs, n), _rows(fs, count.value)


def _binding_arrays(vm, kind, stages):
    fields, owned = {}, []
    for prefix, rows in stages:
        bindings, arguments = [], []
        for item in rows:
            used = item['flags'] & 1
            item.update(isUsed=used, isActive=used, isArgument=(item['flags'] >> 1) & 1)
            ref = vm.obj('MTLBinding', item)
            bindings.append(ref)
            if item['isArgument']:
                arguments.append(ref)
        array = vm.objc.array_taking_ownership(bindings)
        owned.append(array)
        fields[prefix + 'Bindings' if prefix else 'bindings'] = array
        # Descriptor-supplied stage inputs aren't arguments in the function signature.
        if len(arguments) != len(bindings):
            array = vm.objc.array_taking_ownership(vm.ref(ref, 1) for ref in arguments)
            owned.append(array)
        fields[prefix + 'Arguments' if prefix else 'arguments'] = array
    result = vm.obj(kind, fields, True)
    vm.objc.owned_arrays[result] = tuple(owned)
    return result


def pipeline_info(vm, state, compute_function=None):
    if compute_function is not None:
        rows = _compute_rows(vm, compute_function)
        return _binding_arrays(vm, 'MTLComputePipelineReflection', (('', rows),))
    vertex, fragment = _render_rows(vm, vm.handle(state, 'MTLRenderPipelineState'))
    return _binding_arrays(vm, 'MTLRenderPipelineReflection', (('vertex', vertex), ('fragment', fragment)))


def function_names(vm, library):
    names = getattr(vm.metal.lib, 'rm_library_names', None)
    if names is None:
        raise NotImplementedError('rebuild the Vulkan backend for library enumeration')
    names.argtypes = [P, P, N]
    names.restype = ct.c_int32
    size = names(library, None, 0)
    require(0 <= size <= 4 << 20, 'invalid Metal library name table')
    out = ct.create_string_buffer(size)
    require(names(library, out, size) == size, 'inconsistent library names')
    table = out.raw
    require(not table or table.endswith(b'\0'), 'unterminated library names')
    require(table.count(b'\0') <= 65536, 'too many library entries')
    entries = table[:-1].split(b'\0') if table else []
    require(all(0 < len(name) <= 4096 for name in entries), 'invalid library entries')
    return vm.autorelease(vm.objc.array_taking_ownership(
        vm.kit.nsstring(name.decode('utf-8')) for name in entries))


def _size(ty):
    for scalar, size in ((3,4), (16,2), (29,4), (33,4), (37,2), (41,2), (45,1),
                         (49,1), (53,1), (81,8), (85,8)):
        if scalar <= ty < scalar + 4:
            return size * (1+ty-scalar)
    raise NotImplementedError('Metal function constant type ' + str(ty))


def constant_key(values, *, ordered=False):
    """Trace keys use canonical order. Pipeline cache keys preserve call order."""
    digest = hashlib.sha256()
    keys = values if ordered else sorted(values, key=lambda k: (isinstance(k, str), k))
    for key in keys:
        ty, data = values[key]
        tag = b'n' + key.encode() if isinstance(key, str) else b'i' + struct.pack('<I', key)
        digest.update(struct.pack('<III', len(tag), ty, len(data)))
        digest.update(tag)
        digest.update(data)
    return digest.digest()


def _function_error(vm, error, code, reason):
    if error:
        vm.abi.put(error, 'Q', vm.obj('NSError', dict(domain='MTLLibraryErrorDomain', code=code,
                                                        reason=reason), True))
    return 0


def _specialize(vm, library, args):
    name, values, error = args[:3]
    base = vm.message(library, vm.objc.sel('newFunctionWithName:'), name, 0)
    if not base:
        return _function_error(vm, error, 5, 'No matching function in library')
    try:
        inputs = vm.handle(values, 'MTLFunctionConstantValues') if values else {}
        rows = (Constant * len(inputs))()
        for i, (k, (ty, data)) in enumerate(inputs.items()):
            rows[i] = Constant(k.encode() if isinstance(k, str) else None, k if isinstance(k, int) else 0,
                               ty, data, len(data))
        lib = _api(vm)
        native = lib.rm_specialize_function(vm.handle(base, 'MTLFunction'), rows, len(rows))
        if not native:
            return _function_error(vm, error, 3, vm.metal.last_error().decode(errors='replace')[:512])
        result = vm.obj('MTLFunction', native)
        vm.metal_functions[result] = vm.metal_functions[base]
        vm.pipeline.remember_function(result, library, vm.metal_functions[result], inputs)
        if inputs and getattr(vm, 'trace_launches', False):
            vm.pipeline.constant_keys[result] = constant_key(inputs)
        if base in vm.function_records:
            vm.function_records[result] = vm.function_records[base]
        if error:
            vm.abi.put(error, 'Q', 0)
        return result
    finally:
        vm.ref(base, -1)


def _by_descriptor(vm, library, descriptor, error):
    desc = vm.handle(descriptor, 'MTLFunctionDescriptor')
    require(desc is not None, 'uninitialized function descriptor')
    if desc['options']:
        return _function_error(vm, error, 1, 'Unsupported function options')
    name = desc['name']
    if desc['constantValues']:
        fn = _specialize(vm, library, (name, desc['constantValues'], error))
        if not fn:
            return 0
    else:
        fn = vm.message(library, 'newFunctionWithName:', name, 0)
        if not fn:
            return _function_error(vm, error, 5, 'No matching function in library')
        if error:
            vm.abi.put(error, 'Q', 0)
    # Keep the original entry point for backend lookup and shader retry.
    if desc['specializedName']:
        vm.pipeline.specialized_names[fn] = vm.handle(desc['specializedName'], 'NSString')
    return fn


def _constant_range(vm, values, addr, ty, first, count):
    require(0 <= first <= 65536 and 0 <= count <= min(1024, 65536-first), 'invalid Metal constant range')
    if not count:
        return 0
    require(ty in (3, 16, 29, 33, 37, 41, 45, 49, 53, 81, 85), 'expected scalar constant range')
    size = _size(ty)
    require(addr and addr <= (1 << 64)-count*size, 'invalid Metal constant array')
    require(len(values.keys() | set(range(first, first+count))) <= 1024, 'too many Metal constants')
    raw = bytes(vm.uc.mem_read(addr, count * size))
    for i in range(count):
        values[first+i] = (ty, raw[i*size:(i+1)*size])
    return 0


def send(vm, receiver, kind, value, op, args):
    if kind in ('MTLLibrary', 'MTLFunction') and op == 'device' and vm.extension:
        return vm.default_device
    if kind == 'MTLLibrary' and op == 'functionNames':
        return function_names(vm, value)
    if kind == 'MTLLibrary' and op == 'newFunctionWithDescriptor:error:':
        return _by_descriptor(vm, receiver, *args[:2])
    if kind == 'MTLFunction':
        if op in ('vertexAttributes', 'stageInputAttributes'):
            vertex = op == 'vertexAttributes'
            rows = reflect(vm, receiver, 3 if vertex else 4)
            if not rows:
                return 0
            cls = 'MTLVertexAttribute' if vertex else 'MTLAttribute'
            return vm.autorelease(vm.objc.array_taking_ownership(
                vm.obj(cls, dict(name=r['name'], attributeIndex=r['index'], attributeType=r['type'],
                                 isActive=r['flags'] & 1, isPatchData=(r['flags'] >> 1) & 1,
                                 isPatchControlPointData=(r['flags'] >> 2) & 1)) for r in rows))
        if op == 'functionConstantsDictionary':
            items = {}
            for item in reflect(vm, receiver, 1):
                item['required'] = item['flags'] & 1
                items[item['name']] = vm.obj('MTLFunctionConstant', item)
            result = vm.obj('NSDictionary', items, True)
            vm.objc.owned_arrays[result] = tuple(items.values())
            return result
        if op == 'functionType':
            return reflect(vm, receiver, 0)
        if op == 'name':
            return vm.kit.nsstring(vm.pipeline.specialized_names.get(receiver, vm.metal_functions[receiver]), True)
    if kind == 'MTLLibrary' and op == 'newFunctionWithName:constantValues:error:':
        return _specialize(vm, receiver, args)
    if kind in ('MTLComputePipelineReflection', 'MTLRenderPipelineReflection',
                'MTLBinding', 'MTLFunctionConstant', 'MTLVertexAttribute', 'MTLAttribute') and op in value and op != 'flags':
        return vm.kit.nsstring(value[op], True) if op == 'name' else value[op]
    if kind == 'Class' and value == 'MTLFunctionConstantValues' and op in ('new', 'alloc'):
        return vm.obj(value, {})
    if kind == 'MTLFunctionConstantValues':
        if op == 'init':
            vm.objects[receiver][1] = {}
            return receiver
        if op == 'reset':
            value.clear()
            return 0
        if op == 'setConstantValues:type:withRange:':
            return _constant_range(vm, value, *args[:4])
        if op in ('setConstantValue:type:withName:', 'setConstantValue:type:atIndex:'):
            addr, ty, key = args[:3]
            if op.endswith('withName:'):
                key = vm.handle(key, 'NSString')
                require(key and '\0' not in key and len(key.encode()) <= 4096, 'invalid Metal constant name')
            else:
                require(key < 65536, 'Metal constant index')
            require(addr and (key in value or len(value) < 1024), 'invalid function constant')
            value[key] = (ty, bytes(vm.uc.mem_read(addr, _size(ty))))
            return 0
    return NotImplemented
