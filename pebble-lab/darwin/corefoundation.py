"""A small toll-free bridge for CLIs using Core Foundation on Darwin."""
import struct
import uuid
from image import require

FUNCTIONS = set("""
CFUUIDCreate CFUUIDCreateString CFRelease CFRetain
CFRunLoopGetCurrent CFRunLoopGetMain CFRunLoopRunInMode CFRunLoopStop CFRunLoopWakeUp
CFNotificationCenterGetDistributedCenter CFNotificationCenterAddObserver CFNotificationCenterRemoveObserver
IONotificationPortCreate IOPMAssertionCreateWithDescription IOPMAssertionRelease
IOHIDManagerCreate IOHIDManagerOpen IOHIDManagerClose IOHIDManagerSetDeviceMatching
IOHIDManagerSetDeviceMatchingMultiple IOHIDManagerCopyDevices IOHIDManagerScheduleWithRunLoop
IOHIDManagerUnscheduleFromRunLoop IOHIDManagerRegisterDeviceMatchingCallback
CFSetGetCount CFSetGetValues CFNumberCreate CFNumberGetValue
CFGetTypeID CFArrayGetTypeID CFDictionaryGetTypeID CFNumberGetTypeID CFStringGetTypeID CFDataGetTypeID CFEqual
CFDictionaryAddValue CFDictionaryContainsKey CFStringGetSystemEncoding CFDictionaryCreate CFDictionaryCreateMutableCopy
CFArrayCreate CFArrayCreateMutable CFArrayAppendValue CFArrayRemoveValueAtIndex
CFStringCreateWithCString CFStringCreateWithCStringNoCopy CFStringGetCString
CFStringGetCStringPtr CFStringGetLength CFStringGetFastestEncoding
CFStringGetMaximumSizeForEncoding CFStringGetBytes CFArrayGetCount CFArrayGetValueAtIndex
CFDataGetBytePtr CFDataGetBytes CFDataGetLength
CFDictionaryCreateMutable CFDictionarySetValue CFDictionaryGetValue CFDictionaryGetValueIfPresent
""".split())

# Private, consistent identifiers. Callers compare them with CFGetTypeID.
_TYPES = {'NSString': 1, 'NSData': 2, 'NSDictionary': 3, 'NSArray': 4, 'NSNumber': 5, 'NSSet': 6}
_NUMBER = {i: t for i, t in enumerate('bhiqfdbhiqqfdqqd', 1)}
UTF8 = 0x08000100
_CODECS = {UTF8: 'utf-8', 0x600: 'ascii', 0x100: 'utf-16-le', 0x201: 'latin-1', 0: 'mac_roman'}


def codec(n):
    require(n in _CODECS, 'unsupported CFString encoding')
    return _CODECS[n]


def call(system, name, a, b, c, d, e, f, g, h):
    vm, write = system.vm, system.vm.uc.mem_write
    if name == 'CFNotificationCenterGetDistributedCenter':
        if not hasattr(system, 'cf_center'):
            system.cf_center = vm.obj('CFNotificationCenter', [])
        return system.cf_center
    if name in ('CFNotificationCenterAddObserver', 'CFNotificationCenterRemoveObserver'):
        # Distributed notifications stay inside the virtual process.
        observers = vm.handle(a, 'CFNotificationCenter')
        if name == 'CFNotificationCenterAddObserver':
            require(c, 'missing notification callback')
            observers.append((b, c, vm.handle(d, 'NSString') if d else None, e))
        else:
            key = vm.handle(c, 'NSString') if c else None
            observers[:] = [o for o in observers if o[0] != b or (key and key != o[2]) or (d and d != o[3])]
        return 0
    if name == 'IOPMAssertionCreateWithDescription':
        # This process cannot inhibit sleep or change the host's power policy.
        return 0xe00002c7  # kIOReturnUnsupported
    if name == 'IOPMAssertionRelease':
        return 0xe00002c2  # kIOReturnBadArgument
    if name == 'IONotificationPortCreate':
        return 0  # No Darwin Mach notification service in the guest.
    if name in ('CFRunLoopGetCurrent', 'CFRunLoopGetMain'):
        thread = system.threads.main if name == 'CFRunLoopGetMain' else system.threads.current
        if not hasattr(thread, 'cf_run_loop'):
            thread.cf_run_loop = vm.obj('NSRunLoop', dict(timers={}, owner=thread.ident))
        return thread.cf_run_loop
    if name == 'CFRunLoopRunInMode':
        vm.handle(a, 'NSString')
        ptr = call(system, 'CFRunLoopGetCurrent', 0, 0, 0, 0, 0, 0, 0, 0)
        state = vm.handle(ptr, 'NSRunLoop')
        if state.pop('stop', False):
            return 2  # kCFRunLoopRunStopped
        require(not state.get('timers'), 'CFRunLoop with live timers')
        return 1  # kCFRunLoopRunFinished, no input sources
    if name in ('CFRunLoopStop', 'CFRunLoopWakeUp'):
        state = vm.handle(a, 'NSRunLoop')
        if name == 'CFRunLoopStop':
            state['stop'] = True
        return 0
    if name == 'IOHIDManagerCreate':
        # No physical devices are forwarded from the host. Enumerate a
        # process-local empty device set and preserve registration state.
        return vm.obj('IOHIDManager', dict(opened=False, loops=set(), match=0, callback=(0, 0)))
    if name.startswith('IOHIDManager'):
        state = vm.handle(a, 'IOHIDManager')
        if name == 'IOHIDManagerCopyDevices':
            return vm.obj('NSSet', [])
        if name in ('IOHIDManagerOpen', 'IOHIDManagerClose'):
            state['opened'] = name.endswith('Open')
        elif name == 'IOHIDManagerRegisterDeviceMatchingCallback':
            state['callback'] = b, c
        elif name.startswith('IOHIDManagerSetDeviceMatching'):
            if b:
                vm.handle(b, 'NSArray' if name.endswith('Multiple') else 'NSDictionary')
            old = state['match']
            state['match'] = vm.ref(b, 1) if b else 0
            vm.objc.owned_arrays[a] = (b,) if b else ()
            if old:
                vm.ref(old, -1)
        else:
            vm.handle(b, 'NSRunLoop')
            item = (b, vm.handle(c, 'NSString'))
            if name == 'IOHIDManagerScheduleWithRunLoop':
                state['loops'].add(item)
            else:
                state['loops'].discard(item)
        return 0
    if name in ('CFSetGetCount', 'CFSetGetValues'):
        values = vm.handle(a, 'NSSet')
        if name == 'CFSetGetCount':
            return len(values)
        for i, value in enumerate(values):
            system.put(b+8*i, 'Q', value)
        return 0
    if name == 'CFGetTypeID':
        kind, value, _ = vm.objects[a]
        if kind == 'NSNumber' and type(value) is bool:
            return 7
        require(kind in _TYPES, 'unsupported CF type ' + kind)
        return _TYPES[kind]
    if name.endswith('GetTypeID'):
        return _TYPES['NS'+name[2:-9]]
    if name == 'CFEqual':
        if a == b:
            return 1
        left, right = vm.objects[a], vm.objects[b]
        require(left[0] in ('NSString', 'NSNumber', 'NSData'), 'unsupported CF comparison')
        return int(left[0] == right[0] and left[1] == right[1])
    if name in ('CFNumberCreate', 'CFNumberGetValue'):
        require(b in _NUMBER and c, 'invalid CFNumber conversion')
        fmt = '<' + _NUMBER[b]
        if name == 'CFNumberCreate':
            return vm.obj('NSNumber', struct.unpack(fmt, vm.uc.mem_read(c, struct.calcsize(fmt)))[0])
        value = vm.handle(a, 'NSNumber')
        try:
            raw = struct.pack(fmt, value if fmt[-1] in 'df' else int(value))
        except (ValueError, OverflowError, struct.error):
            return 0
        write(c, raw)
        return int(struct.unpack(fmt, raw)[0] == value)
    if name == 'CFStringGetSystemEncoding':
        return UTF8
    if name in ('CFArrayCreate', 'CFArrayCreateMutable'):
        callbacks, count = (d, c) if name == 'CFArrayCreate' else (c, 0)
        require(callbacks == system.cf_array_callbacks and count <= 65536, 'custom or oversized CFArray')
        items = [system.get(b+i*8, 'Q') for i in range(count)]
        require(all(item in vm.objects for item in items), 'invalid CFArray element')
        obj = vm.objc.array_taking_ownership(vm.ref(item, 1) for item in items)
        if name == 'CFArrayCreateMutable':
            vm.objc.owned_arrays[obj] = vm.handle(obj, 'NSArray')
        return obj
    if name in ('CFArrayAppendValue', 'CFArrayRemoveValueAtIndex'):
        items = vm.handle(a, 'NSArray')
        require(vm.objc.owned_arrays.get(a) is items, 'expected mutable CFArray')
        if name == 'CFArrayAppendValue':
            require(len(items) < 65536 and b in vm.objects, 'invalid array append')
            items.append(vm.ref(b, 1))
        else:
            require(b < len(items), 'invalid array index')
            vm.ref(items.pop(b), -1)
        return 0
    if name == 'CFUUIDCreate':
        return vm.obj('NSUUID', uuid.uuid4())
    if name == 'CFUUIDCreateString':
        return vm.obj('NSString', str(vm.handle(b, 'NSUUID')).upper())
    if name in ('CFRelease', 'CFRetain'):
        return vm.ref(a, 1 if name == 'CFRetain' else -1)
    if name in ('CFDictionaryCreate', 'CFDictionaryCreateMutableCopy'):
        if name == 'CFDictionaryCreate':
            require((e, f) == system.cf_callbacks and d <= 65536, 'custom or oversized CFDictionary')
            source = {vm.handle(system.get(b+i*8, 'Q'), 'NSString'): system.get(c+i*8, 'Q') for i in range(d)}
        else:
            source = vm.handle(c, 'NSDictionary')
        require(all(value in vm.objects for value in source.values()), 'invalid CFDictionary value')
        result = vm.obj('NSDictionary', {key: vm.ref(value, 1) for key, value in source.items()})
        system.owned_dicts.add(result)
        return result
    if name == 'CFDictionaryCreateMutable':
        require((c, d) == system.cf_callbacks, 'custom CFDictionary callbacks')
        return vm.obj('NSDictionary', {})
    if name.startswith('CFDictionary'):
        obj = vm.handle(a, 'NSDictionary')
        key = vm.handle(b, 'NSString')
        if name == 'CFDictionaryContainsKey':
            return int(key in obj)
        if name in ('CFDictionarySetValue', 'CFDictionaryAddValue'):
            old = obj.get(key)
            if old and name == 'CFDictionaryAddValue':
                return 0
            obj[key] = vm.ref(c, 1)
            if old:
                vm.ref(old, -1)
            system.owned_dicts.add(a)
            return 0
        value = obj.get(key, 0)
        if isinstance(value, str):
            value = vm.obj('NSString', value, True)
        if name == 'CFDictionaryGetValueIfPresent':
            if value and c:
                system.put(c, 'Q', value)
            return int(bool(value))
        return value
    if name == 'CFArrayGetCount':
        return len(vm.handle(a, 'NSArray'))
    if name == 'CFArrayGetValueAtIndex':
        return vm.handle(a, 'NSArray')[b]
    if name.startswith('CFData'):
        raw = vm.handle(a, 'NSData')
        if name == 'CFDataGetLength':
            return len(raw)
        if name == 'CFDataGetBytePtr':
            return vm.foundation._data_ptr(a)
        require(b+c <= len(raw), 'CFData range')
        if c:
            write(d, raw[b:b+c])
        return 0
    if name.startswith('CFStringCreateWithCString'):
        # Only borrowed C strings with the null deallocator can be copied
        # without assuming ownership of an arbitrary guest allocation.
        if name.endswith('NoCopy'):
            require(d == system.null_allocator, 'unsupported CFAllocator')
        try:
            return vm.obj('NSString', vm.cstring(b).decode(codec(c)))
        except UnicodeError:
            return 0
    if name == 'CFStringGetMaximumSizeForEncoding':
        return min(2**63-1, a*{'utf-8': 3, 'utf-16-le': 2}.get(codec(b), 1))
    s = vm.handle(a, 'NSString')
    if name == 'CFStringGetLength':
        return len(s.encode('utf-16-le')) // 2
    if name == 'CFStringGetFastestEncoding':
        return UTF8
    if name == 'CFStringGetCStringPtr':
        if b != UTF8:
            return 0
        if a not in system.utf8_strings:
            system.utf8_strings[a] = vm.bytes(s.encode() + b'\0')
        return system.utf8_strings[a]
    if name == 'CFStringGetCString':
        try:
            data = s.encode(codec(d))
        except UnicodeError:
            return 0
        if len(data) >= c:
            return 0
        write(b, data+b'\0')
        return 1
    if name == 'CFStringGetBytes':
        # b,c form CFRange. The ninth argument, usedBufLen, is stack-passed.
        from unicorn.arm64_const import UC_ARM64_REG_SP
        used = system.get(vm.uc.reg_read(UC_ARM64_REG_SP))
        raw = s.encode('utf-16-le')
        require(2*(b+c) <= len(raw) and not f, 'CFString conversion range or format')
        data, n = bytearray(), 0
        for ch in raw[2*b:2*(b+c)].decode('utf-16-le'):
            try:
                chunk = ch.encode(codec(d))
            except UnicodeError:
                if not e:
                    break
                chunk = bytes([e & 255])
            if g and len(data) + len(chunk) > h:
                break
            data.extend(chunk)
            n += 1 + (ord(ch) > 65535)
        if used:
            system.put(used, 'Q', len(data))
        if data and g:
            write(g, bytes(data))
        return n
    raise NotImplementedError(name)
