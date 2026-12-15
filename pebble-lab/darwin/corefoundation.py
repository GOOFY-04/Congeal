"""A small toll-free bridge for CLIs using Core Foundation on Darwin."""
import uuid
from image import require

FUNCTIONS = set("""
CFUUIDCreate CFUUIDCreateString CFRelease CFRetain
CFStringCreateWithCString CFStringCreateWithCStringNoCopy CFStringGetCString
CFStringGetCStringPtr CFStringGetLength CFStringGetFastestEncoding
CFStringGetMaximumSizeForEncoding CFStringGetBytes CFArrayGetCount CFArrayGetValueAtIndex
CFDataGetBytePtr CFDataGetBytes CFDataGetLength
CFDictionaryCreateMutable CFDictionarySetValue CFDictionaryGetValue CFDictionaryGetValueIfPresent
""".split())

UTF8 = 0x08000100
_CODECS = {UTF8: 'utf-8', 0x600: 'ascii', 0x100: 'utf-16-le', 0x201: 'latin-1', 0: 'mac_roman'}


def codec(n):
    require(n in _CODECS, 'unsupported CFString encoding')
    return _CODECS[n]


def call(system, name, a, b, c, d, e, f, g, h):
    vm, write = system.vm, system.vm.uc.mem_write
    if name == 'CFUUIDCreate':
        return vm.obj('NSUUID', uuid.uuid4())
    if name == 'CFUUIDCreateString':
        return vm.obj('NSString', str(vm.handle(b, 'NSUUID')).upper())
    if name in ('CFRelease', 'CFRetain'):
        return vm.ref(a, 1 if name == 'CFRetain' else -1)
    if name == 'CFDictionaryCreateMutable':
        require((c, d) == system.cf_callbacks, 'custom CFDictionary callbacks')
        return vm.obj('NSDictionary', {})
    if name.startswith('CFDictionary'):
        obj = vm.handle(a, 'NSDictionary')
        key = vm.handle(b, 'NSString')
        if name == 'CFDictionarySetValue':
            old = obj.get(key)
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
