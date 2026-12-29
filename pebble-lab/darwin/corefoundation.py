"""A small toll-free bridge for CLIs using Core Foundation on Darwin."""
import struct
import uuid
import cf_loop
import font_catalog
import run_sources
from image import require

FUNCTIONS = cf_loop.FUNCTIONS | run_sources.FUNCTIONS | set("""
nw_path_monitor_create IOPSCopyPowerSourcesInfo IOPSCopyPowerSourcesList IOPSGetPowerSourceDescription
SecStaticCodeCreateWithPath UpdateSystemActivity IORegisterForSystemPower IONotificationPortGetRunLoopSource CFRunLoopAddSource CFRunLoopRemoveSource
CFURLEnumeratorCreateForMountedVolumes CFURLEnumeratorGetNextURL CFURLCopyResourcePropertyForKey
CFURLCopyFileSystemPath CFURLGetFileSystemRepresentation CFURLCreateWithFileSystemPath
CFBundleGetMainBundle CFBundleCreate CFBundleCopyBundleURL CFBundleGetIdentifier CFBundleCopyExecutableURL CFBundleCopyPrivateFrameworksURL
SCDynamicStoreCopyComputerName SCDynamicStoreCopyProxies CFNetworkCopySystemProxySettings
LSSharedFileListCreate LSSharedFileListCopySnapshot CFBooleanGetValue CFLocaleCopyPreferredLanguages CFLocaleCopyCurrent CFLocaleGetIdentifier CFLocaleGetValue CFUUIDCreate CFUUIDCreateString CFUUIDGetUUIDBytes CFUUIDCreateFromUUIDBytes CFRelease CFRetain TISCopyCurrentKeyboardInputSource
TISCopyCurrentASCIICapableKeyboardLayoutInputSource TISCopyCurrentKeyboardLayoutInputSource TISGetInputSourceProperty LMGetKbdType UCKeyTranslate
CTFontManagerCopyAvailableFontFamilyNames CTFontDescriptorCreateWithAttributes
CTFontCreateWithFontDescriptor CTFontDescriptorCopyAttribute CTFontCreateWithName CTFontCopyAttribute
CFRunLoopCopyCurrentMode CFRunLoopGetCurrent CFRunLoopGetMain CFRunLoopRun CFRunLoopRunInMode CFRunLoopStop CFRunLoopWakeUp
CFNotificationCenterGetDistributedCenter CFNotificationCenterAddObserver CFNotificationCenterRemoveObserver
IONotificationPortCreate IOPMAssertionCreateWithDescription IOPMAssertionCreateWithName IOPMAssertionRelease
IOHIDManagerCreate IOHIDManagerOpen IOHIDManagerClose IOHIDManagerSetDeviceMatching
IOHIDManagerSetDeviceMatchingMultiple IOHIDManagerCopyDevices IOHIDManagerScheduleWithRunLoop
IOHIDManagerUnscheduleFromRunLoop IOHIDManagerRegisterDeviceMatchingCallback IOHIDManagerRegisterDeviceRemovalCallback
CFSetGetCount CFSetGetValues CFNumberCreate CFNumberGetValue
CFGetTypeID CFArrayGetTypeID CFDictionaryGetTypeID CFNumberGetTypeID CFStringGetTypeID CFDataGetTypeID CFEqual
CFDictionaryApplyFunction CFDictionaryGetCount CFDictionaryAddValue CFDictionaryContainsKey CFStringGetSystemEncoding CFDictionaryCreate CFDictionaryCreateMutableCopy
CFArrayCreate CFArrayCreateMutable CFArrayAppendValue CFArrayRemoveValueAtIndex
CFStringCompare CFStringHasPrefix CFStringHasSuffix CFStringCreateWithCharacters CFStringCreateWithBytes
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
_CODECS = {UTF8: 'utf-8', 0x600: 'ascii', 0x100: 'utf-16-le', 0x201: 'latin-1', 0: 'mac_roman',
           0x14000100: 'utf-16-le', 0x10000100: 'utf-16-be', 0x0c000100: 'utf-32-le',
           0x1c000100: 'utf-32-le', 0x18000100: 'utf-32-be'}


def codec(n):
    require(n in _CODECS, 'unsupported CFString encoding')
    return _CODECS[n]


def call(system, name, a, b, c, d, e, f, g, h):
    vm, write = system.vm, system.vm.uc.mem_write
    if name in ('TISCopyCurrentKeyboardInputSource', 'TISCopyCurrentASCIICapableKeyboardLayoutInputSource',
                'TISCopyCurrentKeyboardLayoutInputSource'):
        # Physical events use the existing virtual US keyboard mapping.
        if not hasattr(system, 'keyboard_layout'):
            # The layout bytes are a private token shared only with the
            # guest UCKeyTranslate service below.
            system.us_layout = vm.obj('NSData', b'US-ANSI' + bytes(1))
            system.keyboard_layout = vm.obj('TISInputSource', {
                'TISPropertyUnicodeKeyLayoutData': system.us_layout,
                'TISPropertyInputSourceID': vm.obj('NSString', 'com.apple.keylayout.US'),
                'TISPropertyInputSourceType': vm.obj('NSString', 'TISTypeKeyboardLayout'),
                'TSMInputSourcePropertyLocalizedName': vm.obj('NSString', 'U.S.'),
            })
        return vm.ref(system.keyboard_layout, 1)
    if name == 'LMGetKbdType':
        return 40  # ANSI
    if name == 'UCKeyTranslate':
        from unicorn.arm64_const import UC_ARM64_REG_SP as SP
        # Some clients cache an immutable copy of the layout bytes.
        if not getattr(system, 'us_layout', 0) or not a or (
                a != vm.foundation._data_ptr(system.us_layout)
                and bytes(vm.uc.mem_read(a, 8)) != vm.handle(system.us_layout, 'NSData')):
            return -50
        length, output = struct.unpack('<QQ', vm.uc.mem_read(vm.uc.reg_read(SP), 16))
        if not length or not output or not h or c > 3:
            return -50
        if g:
            system.put(g, 'I', 0)
        codes = (0, 11, 8, 2, 14, 3, 5, 4, 34, 38, 40, 37, 46, 45, 31, 35, 12, 15, 1, 17, 32, 9, 13, 7, 16, 6)
        shifted = bool(d & 2)
        if b in codes:
            key = ord('A' if shifted ^ bool(d & 4) else 'a') + codes.index(b)
            if d & 16:
                key &= 31
        else:
            codes = (29, 18, 19, 20, 21, 23, 22, 26, 28, 25, 27, 24, 33, 30, 42, 41, 39, 43, 47, 44, 50)
            if b in codes:
                chars = ')!@#$%^&*(_+{}|:"<>?~' if shifted else "0123456789-=[]\\;',./`"
                key = ord(chars[codes.index(b)])
            else:
                key = {36: 13, 48: 9, 49: 32, 51: 8, 53: 27, 123: 28, 124: 29, 125: 31, 126: 30}.get(b)
        system.put(length, 'I', int(key is not None))
        if key is not None:
            system.put(output, 'H', key)
        return 0
    if name == 'TISGetInputSourceProperty':
        return vm.handle(a, 'TISInputSource').get(vm.handle(b, 'NSString'), 0) if a and b else 0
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
    if name in ('IOPMAssertionCreateWithDescription', 'IOPMAssertionCreateWithName'):
        # This process cannot inhibit sleep or change the host's power policy.
        return 0xe00002c7  # kIOReturnUnsupported
    if name == 'IOPMAssertionRelease':
        return 0xe00002c2  # kIOReturnBadArgument
    if name == 'IONotificationPortCreate':
        return 0  # No Darwin Mach notification service in the guest.
    if name == 'CFRunLoopCopyCurrentMode':
        state = vm.handle(a, 'NSRunLoop')
        mode = state.get('mode')
        if not mode and ('callback' in state or 'returnAddress' in state):
            mode = run_sources.DEFAULT
        return vm.kit.nsstring(mode) if mode else 0
    if name in ('CFRunLoopGetCurrent', 'CFRunLoopGetMain'):
        return cf_loop.current(system, name == 'CFRunLoopGetMain')
    if name in run_sources.FUNCTIONS or name in ('CFRunLoopAddSource', 'CFRunLoopRemoveSource'):
        return run_sources.call(system, name, a, b, c)
    if name in cf_loop.FUNCTIONS:
        return cf_loop.call(system, name, a, b, c, d, e)
    if name in ('CFRunLoopRun', 'CFRunLoopRunInMode'):
        if name == 'CFRunLoopRunInMode':
            vm.handle(a, 'NSString')
        ptr = call(system, 'CFRunLoopGetCurrent', 0, 0, 0, 0, 0, 0, 0, 0)
        state = vm.handle(ptr, 'NSRunLoop')
        if state.pop('stop', False):
            return 2  # kCFRunLoopRunStopped
        require(not state.get('timers'), 'CFRunLoop with live timers')
        if state.get('custom'):
            mode = vm.handle(a, 'NSString') if name == 'CFRunLoopRunInMode' else run_sources.DEFAULT
            ready = run_sources.pending(vm, state, mode)
            if ready:
                source, pc, context = ready
                previous = state.get('mode')
                state['mode'] = mode

                def handled():
                    state['mode'] = previous
                    vm.ref(source, -1)
                    return 4  # kCFRunLoopRunHandledSource
                return run_sources.invoke(vm, pc, (context,), handled)
            if name == 'CFRunLoopRunInMode' and any(k[1] in (mode, run_sources.COMMON) for k in state['custom']):
                return 3  # nonblocking polling
        if name == 'CFRunLoopRun' and state.get('hid'):
            system.threads.pause('cf_run_loop', ptr)
            return 0
        return 1  # kCFRunLoopRunFinished, no input sources
    if name in ('CFRunLoopStop', 'CFRunLoopWakeUp'):
        state = vm.handle(a, 'NSRunLoop')
        if name == 'CFRunLoopStop':
            if not system.threads.wake(('cf_run_loop', a)):
                state['stop'] = True
        else:
            state['wake'] = True
        return 0
    if name == 'SecStaticCodeCreateWithPath':
        # Windows does not provide a Security.framework signing service.
        # Return errSecUnimplemented, never a fabricated code object or
        # verification result. The guest decides how to handle this error.
        if c:
            system.put(c, 'Q', 0)
        return -4
    if name == 'UpdateSystemActivity':
        # Refresh only the guest idle clock. Do not alter Windows power policy.
        import time
        system.last_system_activity = time.monotonic()
        return 0
    if name == 'nw_path_monitor_create':
        # Only guest-local sockets exist. No network interface monitor is
        # available, and no Windows connectivity information is exported.
        return 0
    if name == 'IOPSCopyPowerSourcesInfo':
        return vm.obj('PowerSourcesInfo', ())
    if name == 'IOPSCopyPowerSourcesList':
        vm.handle(a, 'PowerSourcesInfo')
        # The virtual desktop has no battery or UPS.
        return vm.objc.array_taking_ownership([])
    if name == 'IOPSGetPowerSourceDescription':
        vm.handle(a, 'PowerSourcesInfo')
        return 0
    if name == 'IORegisterForSystemPower':
        # Guest-local registration. No host power transitions are forwarded.
        if not (b and c and d):
            return 0
        source = vm.obj('CFRunLoopSource', dict(callback=c, context=a, loops=set()))
        port = vm.obj('IONotificationPort', source)
        if not hasattr(system, 'power_ports'):
            system.power_ports = {}
        handle = 0x7800 + len(system.power_ports)*2
        system.power_ports[handle] = port
        system.put(b, 'Q', port)
        system.put(d, 'I', handle+1)
        return handle
    if name == 'IONotificationPortGetRunLoopSource':
        return vm.handle(a, 'IONotificationPort')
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
        elif name == 'IOHIDManagerRegisterDeviceRemovalCallback':
            state['removed'] = b, c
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
            loop = vm.handle(b, 'NSRunLoop')
            item = (b, vm.handle(c, 'NSString'))
            key = (a, item[1])
            if name == 'IOHIDManagerScheduleWithRunLoop':
                state['loops'].add(item)
                loop.setdefault('hid', set()).add(key)
            else:
                state['loops'].discard(item)
                loop.setdefault('hid', set()).discard(key)
                if not loop['hid']:
                    system.threads.wake(('cf_run_loop', b))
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
    if name == 'CTFontManagerCopyAvailableFontFamilyNames':
        families = sorted({family for family, _, _ in font_catalog.catalog(system)})
        return vm.objc.array_taking_ownership(vm.kit.nsstring(family) for family in families)
    if name == 'CTFontCreateWithName':
        return font_catalog.match(system, vm.handle(a, 'NSString'), fallback=True)
    if name == 'CTFontCopyAttribute':
        font = vm.handle(a, 'CTFont')
        attribute = vm.handle(b, 'NSString')
        if attribute == 'kCTFontURLAttribute':
            return vm.obj('NSURL', font['url'])
        if attribute == 'kCTFontFamilyNameAttribute':
            return vm.kit.nsstring(font['family'])
        return 0
    if name == 'CTFontDescriptorCreateWithAttributes':
        values = vm.handle(a, 'NSDictionary')
        key = 'kCTFontFamilyNameAttribute'
        if a in system.pointer_dicts:
            slot = vm.kit.stubs.get('_' + key)
            key = system.get(slot, 'Q') if slot else None
        family = vm.handle(values[key], 'NSString') if key in values else None
        return vm.obj('CTFontDescriptor', dict(family=family))
    if name == 'CTFontCreateWithFontDescriptor':
        return font_catalog.match(system, vm.handle(a, 'CTFontDescriptor')['family'])
    if name == 'CTFontDescriptorCopyAttribute':
        desc = vm.handle(a, 'CTFontDescriptor')
        key = vm.handle(b, 'NSString')
        return vm.kit.nsstring(desc['family']) if key == 'kCTFontFamilyNameAttribute' and desc['family'] is not None else 0
    if name == 'CFURLEnumeratorCreateForMountedVolumes':
        # Only the root of the synthetic guest file system is mounted.
        return vm.obj('CFURLEnumerator', [vm.obj('NSURL', '/'), False])
    if name == 'CFURLEnumeratorGetNextURL':
        state = vm.handle(a, 'CFURLEnumerator')
        if c:
            system.put(c, 'Q', 0)
        if b:
            system.put(b, 'Q', 0 if state[1] else state[0])
        if state[1]:
            return 2
        state[1] = True
        return 1
    if name == 'CFURLCopyResourcePropertyForKey':
        path, key = vm.handle(a, 'NSURL'), vm.handle(b, 'NSString')
        properties = {'kCFURLVolumeLocalizedNameKey': 'Congeal',
                      'kCFURLVolumeIsLocalKey': True, 'kCFURLVolumeIsEjectableKey': False}
        found = key in properties and (path in system.dirs or path in system.readonly or path in system.files)
        if d:
            system.put(d, 'Q', 0 if found else vm.obj('NSError', {'code': 4}))
        if c:
            value = properties.get(key)
            kind = 'NSString' if isinstance(value, str) else 'NSNumber'
            system.put(c, 'Q', vm.obj(kind, value) if found else 0)
        return int(found)
    if name == 'CFURLCreateWithFileSystemPath':
        import posixpath
        path = vm.handle(b, 'NSString')
        if c or not path or '\0' in path:
            return 0
        return vm.obj('NSURL', posixpath.normpath(posixpath.join(system.cwd, path)))
    if name == 'CFBundleGetMainBundle':
        return vm.kit.message(vm.objc.cls('NSBundle'), 'mainBundle')
    if name == 'CFBundleCreate':
        bundle = vm.foundation.message(vm.objc.cls('NSBundle'), 'bundleWithURL:', b, 0, 0)
        return vm.ref(bundle, 1) if bundle else 0
    if name in ('CFBundleCopyBundleURL', 'CFBundleCopyExecutableURL', 'CFBundleCopyPrivateFrameworksURL',
                'CFBundleGetIdentifier'):
        info = vm.handle(a, 'NSBundle') or {}
        if name == 'CFBundleGetIdentifier':
            if 'bundleRoot' in info:
                return 0
            identifier = system.bundle_info.get('CFBundleIdentifier')
            if not identifier:
                return 0
            if not hasattr(system, 'cf_bundle_identifier'):
                system.cf_bundle_identifier = vm.obj('NSString', identifier)
            return system.cf_bundle_identifier
        if name == 'CFBundleCopyBundleURL':
            root = info.get('bundleRoot', system.bundle)
            return vm.obj('NSURL', root) if root else 0
        if name == 'CFBundleCopyPrivateFrameworksURL':
            path = info.get('bundleRoot', system.bundle) + '/Contents/Frameworks'
            return vm.obj('NSURL', path) if path in system.dirs else 0
        executable = info.get('executablePath') if 'bundleRoot' in info else system.executable
        return vm.obj('NSURL', executable) if executable else 0
    if name == 'CFURLCopyFileSystemPath':
        return vm.obj('NSString', vm.handle(a, 'NSURL')) if b == 0 else 0
    if name == 'CFURLGetFileSystemRepresentation':
        value = vm.handle(a, 'NSURL').encode() + bytes(1)
        if not c or len(value) > d:
            return 0
        write(c, value)
        return 1
    if name in ('SCDynamicStoreCopyProxies', 'CFNetworkCopySystemProxySettings'):
        # Guest network is disabled. Never consult the host proxy settings.
        return vm.obj('NSDictionary', {})
    if name == 'SCDynamicStoreCopyComputerName':
        if b:
            system.put(b, 'I', UTF8)
        return vm.obj('NSString', 'Congeal')
    if name == 'LSSharedFileListCreate':
        return vm.obj('LSSharedFileList', []) if vm.handle(b, 'NSString') == 'kLSSharedFileListFavoriteItems' else 0
    if name == 'LSSharedFileListCopySnapshot':
        vm.handle(a, 'LSSharedFileList')
        if b:
            system.put(b, 'I', 0)
        return vm.obj('NSArray', [])
    if name == 'CFBooleanGetValue':
        return int(bool(vm.handle(a, 'NSNumber')))
    if name == 'CFLocaleCopyPreferredLanguages':
        return vm.objc.array_taking_ownership([vm.obj('NSString', 'en-US')])
    if name == 'CFLocaleCopyCurrent':
        return vm.obj('NSLocale', 'en_US')
    if name in ('CFLocaleGetIdentifier', 'CFLocaleGetValue'):
        locale = vm.handle(a, 'NSLocale')
        value = locale
        if name == 'CFLocaleGetValue':
            lang, _, country = locale.partition('_')
            value = {'kCFLocaleLanguageCode': lang, 'kCFLocaleCountryCode': country}.get(vm.handle(b, 'NSString'))
        if not value:
            return 0
        if not hasattr(system, 'locale_strings'):
            system.locale_strings = {}
        if value not in system.locale_strings:
            system.locale_strings[value] = vm.obj('NSString', value)
        return system.locale_strings[value]
    if name == 'CFUUIDCreate':
        return vm.obj('NSUUID', uuid.uuid4())
    if name == 'CFUUIDCreateFromUUIDBytes':
        return vm.obj('NSUUID', uuid.UUID(bytes=struct.pack('<QQ', b, c)))
    if name == 'CFUUIDGetUUIDBytes':
        return vm.abi.pair(*struct.unpack('<QQ', vm.handle(a, 'NSUUID').bytes))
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
            if c in system.pointer_dicts:
                result = vm.obj('NSDictionary', dict(source))
                system.pointer_dicts.add(result)
                return result
        require(all(value in vm.objects for value in source.values()), 'invalid CFDictionary value')
        result = vm.obj('NSDictionary', {key: vm.ref(value, 1) for key, value in source.items()})
        system.owned_dicts.add(result)
        return result
    if name == 'CFDictionaryCreateMutable':
        require((c, d) in (system.cf_callbacks, (0, 0)), 'custom CFDictionary callbacks')
        result = vm.obj('NSDictionary', {})
        if not c:
            system.pointer_dicts.add(result)
        return result
    if name == 'CFDictionaryGetCount':
        return len(vm.handle(a, 'NSDictionary'))
    if name == 'CFDictionaryApplyFunction':
        obj = vm.handle(a, 'NSDictionary')
        require(b and len(obj) <= 65536, 'invalid dictionary callback')
        items = iter(tuple(obj.items()))
        guarded = []
        vm.ref(a, 1)

        def apply_next():
            while guarded:
                vm.ref(guarded.pop(), -1)
            item = next(items, None)
            if item is None:
                vm.ref(a, -1)
                return 0
            key, value = item
            if a not in system.pointer_dicts:
                key = vm.kit.nsstring(key)
                guarded.append(key)
                if isinstance(value, str):
                    value = vm.kit.nsstring(value)
                    guarded.append(value)
            return run_sources.invoke(vm, b, (key, value, c), apply_next)
        return apply_next()
    if name.startswith('CFDictionary'):
        obj = vm.handle(a, 'NSDictionary')
        key = b if a in system.pointer_dicts else vm.handle(b, 'NSString')
        if name == 'CFDictionaryContainsKey':
            return int(key in obj)
        if name in ('CFDictionarySetValue', 'CFDictionaryAddValue'):
            old = obj.get(key)
            if key in obj and name == 'CFDictionaryAddValue':
                return 0
            if a in system.pointer_dicts:
                obj[key] = c
                return 0
            obj[key] = vm.ref(c, 1)
            if old:
                vm.ref(old, -1)
            if vm.objects[a][0] == 'NSMutableDictionary':
                vm.objc.owned_arrays[a] = obj.values()
            else:
                system.owned_dicts.add(a)
            return 0
        value = obj.get(key, 0)
        if isinstance(value, str):
            value = vm.obj('NSString', value, True)
        if name == 'CFDictionaryGetValueIfPresent':
            if key in obj and c:
                system.put(c, 'Q', value)
            return int(key in obj)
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
    if name == 'CFStringCreateWithBytes':
        require(not a and c <= 8 << 20 and (not c or b), 'invalid CFString byte range')
        data = bytes(vm.uc.mem_read(b, c)) if c else b''
        encoding = codec(d)
        if e & 255:
            if d == UTF8:
                encoding = 'utf-8-sig'
            elif d == 0x100:
                encoding = 'utf-16' if data.startswith((b'\xff\xfe', b'\xfe\xff')) else 'utf-16-be'
        try:
            return vm.obj('NSString', data.decode(encoding))
        except UnicodeError:
            return 0
    if name == 'CFStringCreateWithCharacters':
        require(c <= 4 << 20, 'oversized Unicode string')
        return vm.obj('NSString', bytes(vm.uc.mem_read(b, c*2)).decode('utf-16-le', 'surrogatepass') if c else '')
    if name in ('CFStringCompare', 'CFStringHasPrefix', 'CFStringHasSuffix'):
        left, right = vm.handle(a, 'NSString'), vm.handle(b, 'NSString')
        if name == 'CFStringHasPrefix':
            return int(left.startswith(right))
        if name == 'CFStringHasSuffix':
            return int(left.endswith(right))
        require(not c & ~17, 'unsupported CFString comparison flags')
        if c & 1:
            left, right = left.casefold(), right.casefold()
        if c & 16:
            import unicodedata
            left, right = unicodedata.normalize('NFD', left), unicodedata.normalize('NFD', right)
        return (left > right) - (left < right)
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
        return min(2**63-1, a*{'utf-8': 3, 'utf-16-le': 2, 'utf-16-be': 2,
                               'utf-32-le': 4, 'utf-32-be': 4}.get(codec(b), 1))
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
