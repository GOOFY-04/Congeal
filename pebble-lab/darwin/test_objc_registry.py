"""End-to-end ObjC metadata and dispatch checks against the unmodified ARM64 app."""
import hashlib
import struct
import argparse
from pathlib import Path

from runtime import BASE, Darwin, executable
from objc_registry import ObjCRegistry, swift_alias
from unicorn.arm64_const import UC_ARM64_REG_D0

APP_HASH = 'cd5cc912b4674b5f8cbbffbed09fc11e81a7357e38f8776e73a44d780b2f72b7'


def check(ok, message):
    if not ok:
        raise AssertionError(message)


def digest(path):
    return hashlib.sha256(executable(path).read_bytes()).hexdigest()


def exercise(vm, registry):
    local = [r for r in registry.records.values() if not r.is_host]
    n_classes = sum(not r.is_meta for r in local)
    n_meta = sum(r.is_meta for r in local)
    n_ivars = sum(len(r.ivars) for r in local)
    n_methods = sum(len(r.methods) for r in local)
    for rec in local:
        check(registry.class_of(rec.address) == rec.isa, 'ISA identity')
        check(rec.isa in registry.records and rec.superclass in registry.records, 'parent data import')
        check(list(registry.hierarchy(rec.address)), 'cycle-free class chain')
    print('guest classes', n_classes, 'metaclasses', n_meta, 'ivars', n_ivars, 'IMPs', n_methods,
          'protocols', len(registry.protocols), 'selrefs', len(registry.selrefs))
    check((n_classes, n_meta, n_ivars, n_methods) == (218, 218, 1040, 27), 'unexpected registry')
    check(len(registry.protocols) == 13 and len(registry.selrefs) == 507, 'protocols and selectors')
    check(registry.register() is registry, 'idempotence')
    check(registry._selector_names, 'missing immutable selectors')
    for slot, sel in registry.selrefs.items():
        check(registry.selector_name(sel) == vm.text(sel), 'selector text mismatch')
        check(sel == registry.sel(vm.text(sel)), 'noncanonical selector')
        check(vm.uc.mem_read(slot, 8) == struct.pack('<Q',sel), 'selref rebinding')
    check(not registry.cls('NoSuchClass'), 'missing class')
    print('host data bindings:', len(registry.bindings), ', '.join(registry.bindings))
    delegate = registry.cls('Pebble.AppDelegate')
    view = registry.cls('Pebble.GameView')
    app = registry.cls('NSApplication')
    check(delegate and delegate == registry.cls('_TtC6Pebble11AppDelegate'), 'Swift alias')
    check(registry.superclass(delegate) == registry.cls('NSObject'), 'AppDelegate parent')
    check(registry.superclass(view) == registry.cls('MTKView'), 'GameView parent')
    check(registry.superclass(registry.class_of(view)) == registry.class_of(registry.cls('MTKView')),
          'GameView metaclass parent')
    for name in ('NSApplicationDelegate', 'MTKViewDelegate', 'NSWindowDelegate', 'NSObject'):
        check(registry.conforms(delegate,name), 'missing conformance to ' + name)
    check(not registry.conforms(delegate,'MTLTexture'), 'false protocol conformance')
    check(registry.ivar(view,'mouseCaptured').offset == 16, 'GameView mouse state')
    check(registry.ivar(delegate,'window').offset == 8, 'AppDelegate window')
    check(registry.ivar(delegate,'fsChecks').offset == 208, 'AppDelegate last ivar')
    check(registry.records[delegate].instance_size == 216, 'AppDelegate size')
    # A host superclass may store its state out of line, never at +8, where
    # the guest's weak app delegate already resides.
    receiver = registry.alloc_instance(view)
    original = vm.uc.mem_read(receiver,32)
    bounds = (10.0, 20.0, 1440.0, 810.0)
    for i, value in enumerate(bounds):
        vm.uc.reg_write(UC_ARM64_REG_D0+i,struct.unpack('<Q',struct.pack('<d',value))[0])
    device = vm.service('MTLCreateSystemDefaultDevice',0,0,0,0,0,0,0,0)
    initial_refs = vm.objects[device][2]
    result = registry.view_super_init(receiver,registry.sel('initWithFrame:device:'),device)
    check(result == receiver and vm.objects[receiver][1]['frame'] == bounds, 'CGRect ABI')
    check(vm.uc.mem_read(receiver,32) == original, 'MTKView superclass clobbered Swift ivars')
    check(vm.objects[device][2] == initial_refs+1, 'MTKView did not retain its device')
    registry.drop_refs(receiver)
    registry.drop_refs(receiver)
    check(vm.objects[device][2] == initial_refs, 'MTKView did not release exactly one device reference')
    print('PASS MTKView ABI, superclass storage and real device lifetime')
    # Enable dispatch in the isolated harness only for the real guest IMPs.
    vm.frameworks = True
    if '_objc_opt_self' not in vm.missing:
        matched = []
        for record in local:
            if record.is_meta or not swift_alias(record.name):
                continue
            symbol = '_$s' + record.name[4:] + 'CMa'
            if symbol not in vm.image.symbols:
                continue
            # ResourcePack's resilient metadata is initialized with a different
            # ABI (swift_getSingletonMetadata). This test covers fixed metadata.
            if swift_alias(record.name) == 'Pebble.ResourcePack':
                continue
            actual = vm.call(symbol,0)
            check(actual == record.address, 'ARM64 metadata mismatch for ' + symbol)
            matched.append(actual)
        check(len(matched) == 215 and delegate in matched and view in matched,
              'unanticipated fixed metadata accessors')
        print('PASS',len(matched),'fixed ARM64 metadata accessors via objc_opt_self '
              '(includes GameView and AppDelegate, excludes resilient ResourcePack)')
    required = {'_swift_getObjectType','_swift_unknownObjectWeakInit','_objc_msgSendSuper2'}
    if required.isdisjoint(vm.missing):
        view_obj = registry.alloc_instance(view)
        selector = registry.sel('initWithFrame:device:')
        init = registry.resolve(view_obj,selector)
        for i, value in enumerate(bounds):
            vm.uc.reg_write(UC_ARM64_REG_D0+i,struct.unpack('<Q',struct.pack('<d',value))[0])
        msgsend = next(pc for pc,symbol in vm.imports.items() if symbol == '_objc_msgSend')
        result = vm.call(msgsend,view_obj,selector,device)
        check(result == view_obj, 'guest GameView initializer failed')
        value = vm.objects[result][1]
        check(value['frame'] == bounds and value['device'] == device, 'guest GameView ABI')
        check(vm.objects[device][2] == initial_refs+1, 'missing guest -> MTKView device retain')
        vm.ref(result,-1)
        check(vm.objects[device][2] == initial_refs, 'missing MTKView device release on deallocation')
        print('PASS guest GameView.initWithFrame:device: -> MTKView forwarding',hex(init))
    # Absolute method record fixture points at an existing read-only guest IMP.
    target = registry.records[view].methods['acceptsFirstResponder']
    check(target.relative and target.types == 'B16@0:8', 'relative entry')
    enc = vm.bytes(target.types.encode() + b'\0')
    absolute = vm.bytes(struct.pack('<II3Q',24,1,target.selector,enc,target.imp))
    decoded = registry._read_methods(absolute)[target.name]
    check(not decoded.relative and decoded.imp == target.imp, 'absolute entry')
    for size,imp in ((8,target.imp),(24,enc)):
        invalid = vm.bytes(struct.pack('<II3Q',size,1,target.selector,enc,imp))
        try:
            registry._read_methods(invalid)
        except ValueError:
            continue
        raise AssertionError('invalid method record accepted')
    print('PASS relative + absolute method parsing, malformed records, selector identity, '
          'inheritance, ivars and conformance')
    app_obj = registry.alloc_instance(app)
    for cls, op, extra in [
        (view,'acceptsFirstResponder',()),
        (delegate,'applicationShouldTerminateAfterLastWindowClosed:',(app_obj,)),
    ]:
        receiver = registry.alloc_instance(cls)
        selector = registry.sel(op)
        check(registry.class_of(receiver) == cls, 'allocated ISA')
        check(vm.uc.mem_read(receiver,8) == struct.pack('<Q',cls), 'in-memory ISA')
        n = registry.records[cls].instance_size
        check(vm.uc.mem_read(receiver+8,n-8) == bytes(n-8), 'ivar storage')
        imp = registry.resolve(receiver,selector)
        check(imp and imp == registry.lookup(cls,op), 'instance method resolution')
        check(not registry.resolve(cls,selector), 'instance method used on class')
        check(not registry.resolve(receiver,selector,cls), 'super dispatch re-entered subclass')
        result = vm.call(imp,receiver,selector,*extra)
        check(result == 1, 'ARM64 method returned wrong value')
        print('PASS guest IMP',registry.name(cls),op,hex(imp),'returned',result)
        msgsend = next(pc for pc,symbol in vm.imports.items() if symbol == '_objc_msgSend')
        result = vm.call(msgsend,receiver,selector,*extra)
        check(result == 1 and vm.events['imp.'+op] >= 1, 'objc_msgSend did not reach guest IMP')
        print('PASS objc_msgSend ->',op,hex(imp))


def main(app, isolated):
    before = digest(app)
    check(before == APP_HASH, 'expected original Actions ARM64 executable')
    vm = Darwin(app, diagnostic=True, frameworks=not isolated)
    try:
        registry = vm.objc
        if isolated:
            # Also permit isolated testing without the Swift bridge. Only
            # rebind supported data slots in the mapped copy, never the file.
            registry = ObjCRegistry(vm)
            bindings = registry.bind({})
            for address, symbol in vm.image.binds.items():
                if symbol in bindings:
                    registry._pack(address, 'Q', bindings[symbol]+vm.image.addends.get(address,0))
            registry.register()
            vm.objc = registry
        exercise(vm,registry)
    finally:
        vm.close()
    check(before == digest(app), 'original executable changed')
    print('SHA256',before)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('app',nargs='?',type=Path,default=BASE/'input/actions-48993928041/Pebble.app')
    parser.add_argument('--isolated',action='store_true')
    options=parser.parse_args()
    main(options.app, options.isolated)
