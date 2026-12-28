"""Bounded, data-only decoder for menu-based AppKit main nibs."""
import plistlib
import re

from image import require
from unicorn.arm64_const import UC_ARM64_REG_LR as LR

MENU_KEYS = {'_NSMainMenu': 'setMainMenu:', '_NSWindowsMenu': 'setWindowsMenu:',
             '_NSServicesMenu': 'setServicesMenu:', '_NSHelpMenu': 'setHelpMenu:'}


class MenuArchive:
    """Follow only explicit keyed-archive references, never unarchive host objects."""
    def __init__(self, payload):
        require(len(payload) <= 2 << 20 and payload.startswith(b'bplist00'), 'unsupported main nib')
        data = plistlib.loads(payload)
        require(data.get('$archiver') == 'NSKeyedArchiver', 'unsupported main nib archiver')
        self.objects = data['$objects']
        require(isinstance(self.objects, list) and 1 < len(self.objects) <= 8192, 'invalid main nib size')
        self.root = self.get(data['$top']['IB.objectdata'])
        require(self.kind(self.root) == 'NSIBObjectData', 'invalid main nib data')
        self.budget = 32768

    def get(self, uid):
        require(isinstance(uid, plistlib.UID) and 0 < uid.data < len(self.objects), 'invalid main nib UID')
        return self.objects[uid.data]

    def kind(self, entry):
        return self.get(entry['$class'])['$classname']

    def text(self, obj, name):
        value = self.get(obj[name]) if name in obj else ''
        require(isinstance(value, str) and len(value) <= 4096, 'invalid main nib string')
        return value

    def array(self, uid):
        entry = self.get(uid)
        require(self.kind(entry) in ('NSArray', 'NSMutableArray'), 'invalid main nib array')
        values = entry['NS.objects']
        self.budget -= len(values)
        require(self.budget >= 0, 'too many main nib references')
        return values

    def connect(self, vm, app):
        kit = vm.kit
        owner = self.root['NSRoot']
        nodes = {owner: app}
        objects = self.array(self.root['NSObjectsKeys'])
        for ref in objects:
            record = self.get(ref)
            kind = self.kind(record)
            if kind == 'NSCustomObject':
                name = self.text(record, 'NSClassName')
                if name == 'NSApplication':
                    nodes[ref] = app
                    continue
                cls = vm.objc.cls(name)
                require(cls and not vm.objc.records[cls].is_host, 'unsupported custom nib class ' + name)
                nodes[ref] = vm.objc.alloc_instance(cls)
            elif kind in ('NSMenu', 'NSMenuItem'):
                ptr = nodes[ref] = kit._new(kind)
                info = vm.handle(ptr, kind)
                info['title'] = self.text(record, 'NSTitle')
                if kind == 'NSMenuItem':
                    info.update(keyEquivalent=self.text(record, 'NSKeyEquiv'),
                                enabled=not record.get('NSIsDisabled', False),
                                separator=bool(record.get('NSIsSeparator', False)))
                else:
                    setter = MENU_KEYS.get(self.text(record, 'NSName'))
                    if setter:
                        kit.message(app, setter, ptr)
            else:
                raise NotImplementedError('main nib object ' + kind)
        for ref in objects:
            record = self.get(ref)
            ptr = nodes[ref]
            if self.kind(record) == 'NSMenu' and 'NSMenuItems' in record:
                for item in self.array(record['NSMenuItems']):
                    kit._attach(ptr, nodes[item])
            if 'NSSubmenu' in record:
                kit._set_object(vm.handle(ptr, 'NSMenuItem'), 'submenu', nodes[record['NSSubmenu']], 'NSMenu')
        for ref in self.array(self.root['NSConnections']):
            link = self.get(ref)
            src = nodes[link['NSSource']]
            dst = nodes[link['NSDestination']] if 'NSDestination' in link else 0
            key = self.text(link, 'NSLabel')
            if self.kind(link) == 'NSNibControlConnector':
                vm.handle(src, 'NSMenuItem').update(action=vm.objc.sel(key), target=dst)
            elif self.kind(link) == 'NSNibOutletConnector':
                if src == app and key == 'delegate':
                    kit.message(app, 'setDelegate:', dst)
                    continue
                cls = vm.objc.class_of(src)
                ivar = vm.objc.ivar(cls, key)
                require(ivar and ivar.types.startswith('@') and ivar.size == 8 and
                        8 <= ivar.offset <= vm.objc.records[cls].instance_size - 8,
                        'unsupported main nib outlet ' + key)
                vm.extension.put(src+ivar.offset, 'Q', dst)
            else:
                raise NotImplementedError('unsupported main nib connector')
        kit.nib_objects = nodes
        return kit.message(app, 'delegate')


def launch(vm):
    system = vm.extension
    require(system and system.bundle and system.threads.current is system.threads.main,
            'NSApplicationMain requires an application bundle on the main thread')
    principal = system.bundle_info.get('NSPrincipalClass', 'NSApplication')
    name = system.bundle_info.get('NSMainNibFile', '')
    require(re.fullmatch(r'[\w -]{1,128}(?:\.nib)?', name) and
            vm.objc.inherits(principal, 'NSApplication'), 'unsupported main nib or principal class')
    base = system.bundle + '/Contents/Resources/' + name.removesuffix('.nib') + '.nib'
    file = system.readonly.get(base + '/keyedobjects.nib') or system.readonly.get(base)
    require(file and file.stat().st_size <= 2 << 20, 'missing or oversized main nib')
    archive = MenuArchive(file.read_bytes())
    app = vm.kit.message(vm.objc.cls(principal), 'sharedApplication')
    delegate = archive.connect(vm, app)
    selector = 'applicationWillFinishLaunching:'
    imp = vm.objc.resolve(delegate, selector) if delegate else 0
    if imp:
        note = vm.kit._new('NSNotification', dict(name='NSApplicationWillFinishLaunchingNotification',
                                                  object=app, userInfo=0), True)
        vm.nib_launching = True
        vm.uc.reg_write(LR, vm.nib_gate)
        return vm.branch(imp, delegate, vm.objc.sel(selector), note)
    return vm.kit.message(app, 'run')
