"""ARM64 CFRunLoopSourceContext v0. Dispatch all callbacks inside the guest."""
import struct
from unicorn.arm64_const import UC_ARM64_REG_LR as LR
from image import require

FUNCTIONS = set("""
CFRunLoopSourceCreate CFRunLoopSourceSignal CFRunLoopSourceInvalidate
CFRunLoopSourceIsValid CFRunLoopSourceGetOrder CFRunLoopContainsSource
""".split())
SOURCE = 'CFRunLoopSource'
DEFAULT = 'kCFRunLoopDefaultMode'
COMMON = 'kCFRunLoopCommonModes'


def invoke(vm, pc, args, done):
    blocks = vm.callbacks
    blocks.continuations.append((vm.uc.reg_read(LR), done))
    vm.uc.reg_write(LR, blocks.resume)
    return vm.branch(pc, *args)


def remove(vm, ptr, source, loop, mode):
    source['loops'].remove((loop, mode))
    vm.handle(loop, 'NSRunLoop')['custom'].pop((ptr, mode))
    vm.ref(ptr, -1)


def call(system, name, a, b, c):
    vm = system.vm
    if name == 'CFRunLoopSourceCreate':
        require(not a and c, 'invalid run loop source context')
        version, info, retain, release, _, _, _, schedule, cancel, perform = struct.unpack(
            '<10Q', vm.uc.mem_read(c, 80))
        require(not version and perform, 'unsupported run loop source')
        require((not retain and not release) or
                (vm.imports.get(retain) == '_CFRetain' and vm.imports.get(release) == '_CFRelease'),
                'unsupported run loop context ownership')
        if retain:
            vm.ref(info, 1)
        return vm.obj(SOURCE, dict(valid=True, signaled=False, order=b if b < 1<<63 else b-(1<<64),
                                   context=info, owns=bool(retain), schedule=schedule, cancel=cancel,
                                   perform=perform, loops=set()))
    if name in ('CFRunLoopAddSource', 'CFRunLoopRemoveSource', 'CFRunLoopContainsSource'):
        loop = vm.handle(a, 'NSRunLoop')
        source = vm.handle(b, SOURCE)
        mode = vm.handle(c, 'NSString')
        key = (a, mode)
        loops = source['loops']
        if name == 'CFRunLoopContainsSource':
            return int(key in loops)
        if name == 'CFRunLoopAddSource' and key not in loops and source.get('valid', True):
            loops.add(key)
            vm.ref(b, 1)
            if 'perform' in source:
                loop.setdefault('custom', {})[b, mode] = c
                vm.ref(c, 1)
                if source['schedule']:
                    return invoke(vm, source['schedule'], (source['context'], a, c), lambda: 0)
        elif name == 'CFRunLoopRemoveSource' and key in loops:
            if 'perform' not in source:
                loops.remove(key)
                vm.ref(b, -1)
                return 0
            return unschedule(vm, b, source, a, mode, lambda: 0)
        return 0
    source = vm.handle(a, SOURCE)
    if name == 'CFRunLoopSourceIsValid':
        return int(source.get('valid', True))
    if name == 'CFRunLoopSourceGetOrder':
        return source.get('order', 0)
    if name == 'CFRunLoopSourceSignal':
        if source.get('valid') and 'perform' in source:
            source['signaled'] = True
        return 0
    require(name == 'CFRunLoopSourceInvalidate' and 'perform' in source, 'unsupported source')
    source['valid'] = source['signaled'] = False

    def next_loop():
        if not source['loops']:
            return 0
        return unschedule(vm, a, source, *next(iter(source['loops'])), next_loop)
    return next_loop()


def unschedule(vm, ptr, source, loop, mode, done):
    handle = vm.handle(loop, 'NSRunLoop')['custom'][ptr, mode]
    vm.ref(ptr, 1)
    remove(vm, ptr, source, loop, mode)

    def finish():
        vm.ref(handle, -1)
        vm.ref(ptr, -1)
        return done()
    if source['cancel']:
        return invoke(vm, source['cancel'], (source['context'], loop, handle), finish)
    return finish()


def pending(vm, loop, mode=DEFAULT):
    matches = []
    for ptr, registered in loop.get('custom', ()):
        if registered != mode and not (mode == DEFAULT and registered == COMMON):
            continue
        source = vm.handle(ptr, SOURCE)
        if source['valid'] and source['signaled']:
            matches.append((source['order'], ptr))
    if matches:
        _, ptr = min(matches)
        source = vm.handle(ptr, SOURCE)
        source['signaled'] = False
        return vm.ref(ptr, 1), source['perform'], source['context']
