"""Small, read-only IOKit view of the selected Vulkan adapter.

Only the experimental Apple 7 graphics profile exposes this two-node tree.
All ports and registry IDs are guest-local. No Windows registry or machine
identifiers are read.
"""
import ctypes as ct
import struct

from image import require

BAD_ARGUMENT = 0xe00002c2
FUNCTIONS = frozenset("""
IORegistryEntryGetChildIterator IORegistryEntryCreateCFProperties
IORegistryEntryGetRegistryEntryID IORegistryEntrySearchCFProperty
""".split())


def iterator(system, node):
    require(len(system.iterators) < 4095, 'guest IOKit iterator limit')
    token = next(i for i in range(1, 4096) if i not in system.iterators)
    system.iterators.add(token)
    if node:
        system.gpu_iterators[token] = node
    return token


def advance(system, token):
    require(token in system.iterators, 'invalid iterator')
    node = system.gpu_iterators.pop(token, None)
    if not node:
        return 0
    require(len(system.gpu_ports) < 4096, 'guest IOKit port limit')
    port = next(i for i in range(4096, 8192) if i not in system.gpu_ports)
    system.gpu_ports[port] = node
    return port


def properties(vm, node):
    if node == 'platform':
        return {'device_type': b'sgx\0'}
    device = vm.service('MTLCreateSystemDefaultDevice', 0, 0, 0, 0, 0, 0, 0, 0)
    try:
        native = vm.handle(device, 'MTLDevice')
        data = {'IOMatchCategory': 'IOAccelerator', 'CFBundleIdentifier': 'org.congeal.Vulkan',
                'model': vm.adapter_name, 'MetalPluginName': 'Congeal'}
        for key, symbol in [('vendor-id', 'rm_device_vendor_id'), ('device-id', 'rm_device_product_id')]:
            query = getattr(vm.metal.lib, symbol, None)
            if query:
                query.argtypes, query.restype = [ct.c_void_p], ct.c_uint32
                data[key] = struct.pack('<I', query(native))
        return data
    finally:
        vm.ref(device, -1)


def cfvalue(vm, value):
    return vm.obj('NSString' if isinstance(value, str) else 'NSData', value)


def call(system, name, a, b, c, d, e):
    vm = system.vm
    node = system.gpu_ports.get(a)
    if not node:
        return 0 if name in ('IORegistryEntrySearchCFProperty', 'IORegistryEntryCreateCFProperty') else BAD_ARGUMENT
    if name == 'IORegistryEntryGetChildIterator':
        if not b or not c or vm.text(b) != 'IOService':
            return BAD_ARGUMENT
        system.put(c, 'I', iterator(system, 'accelerator' if node == 'platform' else None))
        return 0
    if name == 'IORegistryEntryGetRegistryEntryID':
        if not b:
            return BAD_ARGUMENT
        if node == 'accelerator':
            if not getattr(vm, 'adapter_name', None):
                properties(vm, node)
            index = vm.metal.index + 1
        else:
            index = 0
        system.put(b, 'Q', 0x100000000 + index)
        return 0
    if name == 'IORegistryEntryCreateCFProperties':
        if not b:
            return BAD_ARGUMENT
        data = {k: cfvalue(vm, v) for k, v in properties(vm, node).items()}
        result = vm.obj('NSMutableDictionary', data)
        vm.objc.owned_arrays[result] = data.values()
        system.put(b, 'Q', result)
        return 0
    if name == 'IORegistryEntrySearchCFProperty' and (not b or vm.text(b) != 'IOService'):
        return 0
    key = vm.handle(c if name == 'IORegistryEntrySearchCFProperty' else b, 'NSString')
    value = properties(vm, node).get(key)
    return cfvalue(vm, value) if value is not None else 0
