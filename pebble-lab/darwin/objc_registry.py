"""Objective-C 2.0 class metadata for little-endian ARM64 images.

Keep guest classes, metaclasses, IMPs, and ivar offsets in their image address
space. Imported classes have minimal guest records and use the host bridge for
implemented methods. This registry does not synthesize framework behavior.
"""
from dataclasses import dataclass, field
import math
import re
import struct
from image import require


@dataclass(frozen=True)
class Method:
    name: str
    selector: int
    types: str
    imp: int
    relative: bool


@dataclass(frozen=True)
class Ivar:
    name: str
    offset: int
    size: int
    types: str


@dataclass
class ClassInfo:
    address: int
    name: str
    isa: int
    superclass: int
    instance_size: int
    is_meta: bool
    is_host: bool
    methods: dict = field(default_factory=dict)
    ivars: dict = field(default_factory=dict)
    protocols: tuple = ()


def swift_alias(name):
    """Only expand the top-level legacy _TtC<module><class> name form."""
    m = re.fullmatch(r'_TtC(\d+)([a-zA-Z_]+)(\d+)([a-zA-Z_]\w*)', name)
    if m and len(m[1]) < 9 and len(m[3]) < 9 and int(m[1]) == len(m[2]) and int(m[3]) == len(m[4]):
        return m[2] + '.' + m[4]


class ObjCRegistry:
    # Only classes supported in the bridge or needed as concrete superclasses
    # are imported. A class binding does not imply all its selectors work.
    bridged = frozenset("""
        NSObject _TtCs12_SwiftObject MTKView NSOpenGLView NSString NSData MTLRenderPipelineDescriptor
        MTLDepthStencilDescriptor MTLStencilDescriptor MTLSamplerDescriptor MTLVertexDescriptor
        MTLVertexAttributeDescriptor MTLVertexBufferLayoutDescriptor MTLRenderPipelineColorAttachmentDescriptor
        MTLRenderPassColorAttachmentDescriptor MTLRenderPassDepthAttachmentDescriptor MTLRenderPassStencilAttachmentDescriptor
        MTLRenderPassDescriptor MTLTextureDescriptor NSApplication NSMenu NSMenuItem NSWindow NSAlert NSTextField NSButton
        NSProcessInfo NSNotification NSLock NSBundle NSDictionary NSMutableDictionary NSArray NSMutableArray NSEnumerator NSNumber
        NSConstantDictionary NSConstantIntegerNumber NSConstantDoubleNumber NSConstantFloatNumber NSConstantArray
        NSSet NSMutableSet NSTrackingArea NSAttributedString NSMutableAttributedString
        NSAutoreleasePool AVAudioEngine NSFileManager NSUserDefaults NSOperationQueue NSURL OS_dispatch_queue OS_dispatch_data NSError NSDate
        NSURLRequest NSMutableURLRequest NSURLConnection NSMutableData
        NSRunLoop NSTimer NSThread NSFileHandle NSAppleEventManager NSDateFormatter NSRegularExpression NSTextCheckingResult
        AVAudioOutputNode AVAudioMixerNode AVAudioFormat AVAudioSourceNode
        NSJSONSerialization NSEvent NSCursor NSInputManager NSNull
        NSRunningApplication NSScreen NSWorkspace NSLocale NSAppearance NSView GCController GCMouse GCKeyboard NSNotificationCenter NSDistributedNotificationCenter CAMetalLayer NSColor NSColorSpace
        MTLCompileOptions MTLComputePipelineDescriptor MTLHeapDescriptor NSBitmapImageRep NSImage
        MTLStageInputOutputDescriptor MTLFunctionConstantValues MTLFunctionConstant MTLFunctionDescriptor
        MTLIntersectionFunctionDescriptor
        MTLComputePipelineReflection MTLRenderPipelineReflection MTLBinding MTLVertexAttribute MTLAttribute
        MTLIndirectCommandBufferDescriptor MTLSharedEventListener MTLArgumentDescriptor
        MTLCommandBufferDescriptor MTLComputePassDescriptor
    """.split())
    # Host objects use out-of-line state. A single ISA word in the instance
    # matches the first subclass ivar emitted for Pebble.GameView.
    parents = {
        'NSObject': None,
        'MTLIntersectionFunctionDescriptor': 'MTLFunctionDescriptor',
        'NSMutableSet': 'NSSet',
        'NSMutableDictionary': 'NSDictionary',
        'NSMutableArray': 'NSArray',
        'NSMutableAttributedString': 'NSAttributedString',
        'NSMutableURLRequest': 'NSURLRequest',
        'NSMutableData': 'NSData',
        '_TtCs12_SwiftObject': None,
        'NSResponder': 'NSObject',
        'NSView': 'NSResponder',
        'NSOpenGLView': 'NSView',
        'MTKView': 'NSView',
        'NSApplication': 'NSResponder',
        'NSWindow': 'NSResponder',
        'NSDistributedNotificationCenter': 'NSNotificationCenter',
        'NSValue': 'NSObject',
        'NSNumber': 'NSValue',
        'NSConstantIntegerNumber': 'NSNumber',
        'NSConstantFloatNumber': 'NSNumber',
        'NSConstantDoubleNumber': 'NSNumber',
        'NSConstantDictionary': 'NSDictionary',
        'NSConstantArray': 'NSArray',
    }

    def __init__(self, vm):
        self.vm = vm
        self.records = {}
        self.weak_slots = {}
        self.weak_targets = {}
        self.selectors = vm.selectors
        self._selector_names = {}
        self._implementations = {}
        self.pending_pairs = {}
        self.dynamic_classes = set()
        self.classes = vm.classes
        self.protocols = {}
        self.bindings = {}
        self.selrefs = {}
        self.owned_arrays = {}
        self.registered = False
        self.cache = vm.alloc(32)
        self._host('NSObject')
        for name in sorted(self.bridged):
            self._host(name)

    def _unpack(self, addr, fmt):
        st = struct.Struct('<' + fmt)
        return st.unpack(self.vm.uc.mem_read(addr, st.size))

    def _ptr(self, addr):
        return self._unpack(addr, 'Q')[0]

    def _pack(self, addr, fmt, *args):
        self.vm.uc.mem_write(addr, struct.pack('<' + fmt, *args))

    def _publish(self, record):
        require(record.address not in self.records, 'duplicate Objective-C class address')
        if not record.is_meta:
            require(record.name not in self.classes, 'duplicate Objective-C class ' + record.name)
            self.classes[record.name] = record.address
            alias = swift_alias(record.name)
            if alias:
                self.classes.setdefault(alias, record.address)
        self.records[record.address] = record
        self.vm.objects[record.address] = ['Class', record.name, 1]

    def _host(self, name):
        if name in self.classes:
            return self.classes[name]
        parent = self.parents.get(name, 'NSObject')
        sup = self._host(parent) if parent else 0
        cls = self.vm.alloc(40)
        meta = self.vm.alloc(40)
        string = self.vm.bytes(name.encode('utf-8') + b'\0')
        # The root metaclass points back to its root class. Each subclass's
        # metaclass inherits from the parent's metaclass, not the class.
        msup = self.records[sup].isa if sup else cls
        misa = self.records[msup].isa if sup else meta
        n = 16 if name == '_TtCs12_SwiftObject' else 8
        for addr, isa, base, size, is_meta in [(cls, meta, sup, n, False), (meta, misa, msup, 40, True)]:
            ro = self.vm.alloc(72)
            self._pack(addr, '5Q', isa, base, self.cache, 0, ro)
            flags = int(is_meta) | (0 if sup else 2)
            self._pack(ro, '4I7Q', flags, size, size, 0, 0, string, 0, 0, 0, 0, 0)
            self._publish(ClassInfo(addr, name, isa, base, size, is_meta, True))
        return cls

    def allocate_pair(self, sup, name, extra):
        """Construct guest class records without publishing their name."""
        if (not name or self.cls(name) or extra > 65536 or sup not in self.records or self.records[sup].is_meta
                or any(pair[0].name == name for pair in self.pending_pairs.values())
                or len(self.pending_pairs) + len(self.dynamic_classes)//2 >= 1024):
            return 0
        cls, meta = self.vm.alloc(40+extra), self.vm.alloc(40+extra)
        msup = self.records[sup].isa
        string = self.vm.bytes(name.encode() + bytes(1))
        pair = (ClassInfo(cls, name, meta, sup, self.records[sup].instance_size, False, False),
                ClassInfo(meta, name, self.records[msup].isa, msup, 40, True, False))
        for rec in pair:
            ro = self.vm.alloc(72)
            self._pack(rec.address, '5Q', rec.isa, rec.superclass, self.cache, 0, ro)
            self._pack(ro, '4I7Q', int(rec.is_meta), rec.instance_size, rec.instance_size, 0, 0, string, 0, 0, 0, 0, 0)
            if extra:
                self.vm.uc.mem_write(rec.address+40, bytes(extra))
        self.pending_pairs[cls] = pair
        return cls

    def register_pair(self, cls):
        require(cls in self.pending_pairs, 'unknown or already registered class pair')
        for rec in self.pending_pairs.pop(cls):
            self._publish(rec)
            self.dynamic_classes.add(rec.address)
        self._implementations.clear()
        if gate := getattr(self.vm, 'native_gate', None):
            gate.invalidate_host_sends()
        return 0

    def add_method(self, cls, selector, imp, types):
        rec = self.records.get(cls) if cls in self.dynamic_classes else next(
            (r for pair in self.pending_pairs.values() for r in pair if r.address == cls), None)
        if not rec or not selector or not imp or imp % 4 or len(rec.methods) >= 1024:
            return 0
        name = self.selector_name(selector)
        if not name or name in rec.methods:
            return 0
        if not any(seg.prot & 4 and seg.address <= imp < seg.address + seg.filesz
                   for seg in self.vm.image.segments):
            return 0
        rec.methods[name] = Method(name, selector, types, imp, False)
        self._implementations.clear()
        if gate := getattr(self.vm, 'native_gate', None):
            gate.invalidate_host_sends()
        return 1

    def bind(self, stubs):
        """Populate supported data imports before Image.map."""
        for symbol in sorted(set(self.vm.image.binds.values())):
            if symbol == '__objc_empty_cache':
                address = self.cache
            else:
                match = re.fullmatch(r'_OBJC_(META)?CLASS_\$_(.+)', symbol)
                if not match or match[2] not in self.bridged:
                    continue
                address = self.cls(match[2])
                if match[1]:
                    address = self.records[address].isa
            require(stubs.get(symbol, address) == address, 'conflicting import ' + symbol)
            stubs[symbol] = self.bindings[symbol] = address
        return self.bindings

    def _pointers(self, section):
        for (_, name), (start, size) in self.vm.image.sections.items():
            if name == section:
                require(size % 8 == 0 and size <= 8*100000, 'invalid pointer list ' + name)
                for slot in range(start, start + size, 8):
                    yield slot, self._ptr(slot)

    def register(self):
        """Parse the already rebound image, before any guest initialization."""
        if self.registered:
            return self
        for slot, address in self._pointers('__objc_selrefs'):
            name = self.vm.text(address)
            require(bool(name), 'empty selector')
            self.selrefs[slot] = self.selectors.setdefault(name, address)
            if self.selrefs[slot] != address:
                self._pack(slot, 'Q', self.selrefs[slot])
        for _, address in self._pointers('__objc_protolist'):
            self.protocols[address] = self.vm.text(self._ptr(address + 8))
        for _, address in self._pointers('__objc_classlist'):
            record = self._read_class(address, False)
            meta = self._read_class(record.isa, True)
            require(record.name == meta.name, 'Objective-C metaclass mismatch')
            self._publish(record)
            self._publish(meta)
        # Categories can precede their target class in the same image or
        # attach to an imported class. Link them after all classes exist
        # and before publishing the immutable selector table.
        for _, address in self._pointers('__objc_catlist'):
            self._attach_category(address)
        # An ivar-free subclass can have zero compiled size when its
        # superclass's layout was opaque to Clang. Resolve forward references
        # after publishing all classes and fill each chain only once.
        for record in self.records.values():
            if record.instance_size:
                continue
            pending = []
            for parent in self.hierarchy(record.address):
                require(not parent.is_meta, 'invalid instance superclass')
                if parent.instance_size:
                    for child in pending:
                        child.instance_size = parent.instance_size
                    break
                pending.append(parent)
            else:
                raise ValueError('missing superclass layout')
        # Only trust canonical strings wholly inside read-only mapped file
        # bytes, including the terminator. Other pointers stay live reads.
        immutable = self._constant_strings = [
            (s.address, s.address + s.filesz) for s in self.vm.image.segments
            if (s.prot & 1 and not s.prot & 2) or s.name == '__DATA_CONST']
        for name, address in self.selectors.items():
            end = address + len(name.encode('utf-8')) + 1
            if any(lo <= address and end <= hi for lo, hi in immutable):
                self._selector_names[address] = name
        self.registered = True
        return self

    def _attach_category(self, address):
        require(address and address % 8 == 0, 'invalid Objective-C category')
        name, cls, instance, static, protocols = self._unpack(address, '5Q')
        require(name and self.vm.text(name), 'missing category name')
        if not cls or cls in getattr(self.vm, 'unresolved', {}):
            return  # Weak or unavailable class. There is no receiver to extend.
        record = self.records.get(cls)
        require(record and not record.is_meta, 'invalid category target')
        meta = self.records.get(record.isa)
        require(meta and meta.is_meta, 'invalid category metaclass')
        methods = self._read_methods(instance) if instance else {}
        class_methods = self._read_methods(static) if static else {}
        adopted = self._protocols(protocols) if protocols else ()
        # Later categories shadow earlier definitions. Leave the superclass
        # and instance layout untouched, including on host bridge classes.
        record.methods.update(methods)
        meta.methods.update(class_methods)
        record.protocols = tuple(dict.fromkeys(record.protocols + adopted))
        self._implementations.clear()
        if gate := getattr(self.vm, 'native_gate', None):
            gate.invalidate_host_sends()

    def _protocols(self, protocols):
        count = self._ptr(protocols)
        require(count <= 65536, 'invalid protocol count')
        return tuple(self._ptr(protocols + 8 + i*8) for i in range(count))

    def _read_class(self, address, is_meta):
        require(address and address % 8 == 0, 'invalid class record')
        isa, superclass, _, _, bits = self._unpack(address, '5Q')
        ro = bits & ~7  # Swift ABI and ObjC class flags in the low bits
        flags, start, size, _, _, name, methods, protocols, ivars, _, _ = self._unpack(ro, '4I7Q')
        require(bool(flags & 1) == is_meta, 'wrong Objective-C class kind')
        inherits_size = not is_meta and superclass and not (start or size or ivars or flags & 2)
        require(inherits_size or (0 <= start <= size <= 16*1024**2 and size >= 8), 'invalid instance layout')
        record = ClassInfo(address, self.vm.text(name), isa, superclass, size, is_meta, False)
        if methods:
            record.methods = self._read_methods(methods)
        if protocols:
            record.protocols = self._protocols(protocols)
        if ivars:
            stride, count = self._unpack(ivars, 'II')
            require(32 <= stride <= 1024 and count <= 65536, 'invalid ivar list')
            for i in range(count):
                addr, label, enc, _, length = self._unpack(ivars + 8 + i*stride, '3QII')
                if not addr:  # unnamed bitfield
                    continue
                offset, = self._unpack(addr, 'I')
                require(offset + length <= size, 'ivar outside class layout')
                label = self.vm.text(label)
                record.ivars[label] = Ivar(label, offset, length, self.vm.text(enc) if enc else '')
        return record

    def _read_methods(self, methods):
        flags, count = self._unpack(methods, 'II')
        relative, direct = bool(flags & 0x80000000), bool(flags & 0x40000000)
        stride = flags & 0xfffc
        require((12 if relative else 24) <= stride <= 1024 and count <= 65536, 'invalid method list')
        out = {}
        for i in range(count):
            base = methods + 8 + stride*i
            if relative:
                sel_off, type_off, imp_off = self._unpack(base, '3i')
                slot = base + sel_off
                label = slot if direct else self._ptr(slot)
                enc = base + 4 + type_off
                imp = base + 8 + imp_off
            else:
                label, enc, imp = self._unpack(base, '3Q')
            require(imp % 4 == 0 and any(seg.prot & 4 and seg.address <= imp < seg.address+seg.filesz
                                        for seg in self.vm.image.segments), 'invalid method IMP')
            name = self.vm.text(label)
            require(bool(name), 'missing method name')
            sel = self.selectors.setdefault(name, label)
            out.setdefault(name, Method(name, sel, self.vm.text(enc), imp, relative))
        return out

    def cls(self, name):
        return self.classes.get(name, 0)

    def name(self, cls):
        return self.records[cls].name if cls in self.records else None

    def register_name(self, name, address):
        """Intern a validated UTF-8 literal, retaining existing selector identity."""
        if name in self.selectors:
            return self.selectors[name]
        raw = name.encode('utf-8') + b'\0'
        if name and any(lo <= address and address + len(raw) <= hi
                        for lo, hi in self._constant_strings):
            self._selector_names[address] = name
        else:
            # The caller may reuse writable input immediately. Keep the
            # selector itself on live reads if backed by writable memory.
            address = self.vm.bytes(raw)
        self.selectors[name] = address
        return address

    def sel(self, name):
        if name not in self.selectors:
            require(name and '\0' not in name, 'invalid selector')
            self.selectors[name] = self.vm.bytes(name.encode('utf-8') + b'\0')
        return self.selectors[name]

    def selector_name(self, selector):
        if isinstance(selector, str):
            return selector
        return self._selector_names.get(selector) or self.vm.text(selector)

    def class_of(self, obj):
        if not obj:
            return 0
        if obj in self.records:
            return self.records[obj].isa
        if obj in self.vm.objects:
            entry = self.vm.objects[obj]
            if entry[0] == 'Class':
                cls = self.cls(entry[1])
                return self.records[cls].isa if cls in self.records else 0
            return self.cls(entry[0])
        # Guest-created objects can be allocated directly by Swift.
        isa = self._ptr(obj)
        return isa if isa in self.records else 0

    def superclass(self, cls):
        return self.records[cls].superclass if cls in self.records else 0

    def inherits(self, name, base):
        return name == base or any(record.name == base for record in self.hierarchy(self.cls(name)))

    def hierarchy(self, cls):
        seen = set()
        while cls in self.records:
            require(cls not in seen, 'cycle in Objective-C class chain')
            seen.add(cls)
            yield self.records[cls]
            cls = self.superclass(cls)

    def lookup(self, cls, selector):
        name = self.selector_name(selector)
        if not cls:
            return 0
        # Dynamic additions invalidate the cache. Resolve the receiver ISA
        # (and the start of a super send) separately on every invocation.
        key = cls, name
        imp = self._implementations.get(key)
        if imp is not None:
            return imp
        imp = 0
        for record in self.hierarchy(cls):
            if name in record.methods:
                imp = record.methods[name].imp
                break
        if self.registered and len(self._implementations) < 4096 and name in self.selectors:
            self._implementations[key] = imp
        return imp

    def resolve(self, receiver, selector, current_class=0):
        if not receiver:
            return 0
        start = self.superclass(current_class) if current_class else self.class_of(receiver)
        return self.lookup(start, selector)

    def responds(self, receiver, selector):
        """Query an implemented method without executing it or mutating state."""
        if not receiver or not selector:
            return 0
        name = self.selector_name(selector)
        if self.resolve(receiver, name):
            return 1
        kind, value, _ = self.vm.objects.get(receiver, (None, None, None))
        if name in ('class', 'retain', 'release', 'autorelease', 'retainCount', 'respondsToSelector:'):
            return int(kind is not None)
        if (kind and isinstance(value, dict) and 'drawableSize' in value
                and self.inherits(kind, 'MTKView')):
            return int(name in (
                'device', 'setDevice:', 'delegate', 'setDelegate:', 'colorPixelFormat', 'setColorPixelFormat:',
                'depthStencilPixelFormat', 'setDepthStencilPixelFormat:', 'sampleCount', 'setSampleCount:',
                'clearColor', 'setClearColor:', 'clearDepth', 'setClearDepth:', 'clearStencil', 'setClearStencil:',
                'depthStencilTexture', 'multisampleColorTexture', 'currentRenderPassDescriptor', 'currentDrawable',
                'releaseDrawables', 'drawableSize', 'setDrawableSize:', 'preferredFramesPerSecond',
                'setPreferredFramesPerSecond:', 'isPaused', 'setPaused:', 'framebufferOnly', 'setFramebufferOnly:',
                'enableSetNeedsDisplay', 'setEnableSetNeedsDisplay:', 'bounds', 'frame', 'window', 'convertPoint:fromView:'))
        if kind == 'Class' and value == 'NSCursor':
            return int(name in getattr(self.vm.kit, 'cursors', {})
                       or name in ('hide', 'unhide', 'arrowCursor'))
        if kind == 'Class' and value == 'MTLHeapDescriptor':
            return int(name in ('alloc', 'allocWithZone:', 'new'))
        if kind == 'Class' and value == 'MTLArgumentDescriptor':
            return int(name in ('argumentDescriptor', 'new', 'alloc'))
        if kind == 'Class' and value in ('MTLFunctionDescriptor', 'MTLIntersectionFunctionDescriptor'):
            return int(name in ('functionDescriptor', 'new', 'alloc'))
        if kind == 'Class' and value == 'MTLVertexDescriptor':
            return int(name in ('vertexDescriptor', 'new', 'alloc'))
        if kind == 'Class' and value == 'MTLComputePassDescriptor':
            return int(name in ('alloc', 'new', 'computePassDescriptor'))
        if kind == 'Class' and value == 'MTLCommandBufferDescriptor':
            return int(name in ('alloc', 'new'))
        if kind == 'Class' and value == 'MTLRenderPassDescriptor':
            return int(name in ('alloc', 'new', 'renderPassDescriptor'))
        if kind == 'Class' and value == 'MTLTextureDescriptor':
            from metal_abi import TEX_2D, TEX_CUBE
            return int(name in ('alloc', 'allocWithZone:', 'new', TEX_2D, TEX_CUBE))
        if kind and self.inherits(kind, 'NSWindow') and name == 'setTabbingMode:':
            return 1
        if kind == 'Class' and value == 'GCMouse':
            return int(name in ('class', 'mice', 'current'))
        if kind == 'Class' and value == 'GCKeyboard':
            return int(name in ('class', 'coalescedKeyboard'))
        if kind == 'Class' and value == 'GCController':
            return int(name in ('class', 'controllers', 'current', 'setShouldMonitorBackgroundEvents:',
                                'shouldMonitorBackgroundEvents'))
        if kind == 'Class' and value == 'CAMetalLayer':
            return int(name in ('alloc', 'layer'))
        if kind == 'CAMetalLayer':
            return int(name in ('device', 'setDevice:', 'pixelFormat', 'setPixelFormat:',
                                'framebufferOnly', 'setFramebufferOnly:', 'drawableSize', 'setDrawableSize:',
                                'displaySyncEnabled', 'setDisplaySyncEnabled:', 'presentsWithTransaction',
                                'setPresentsWithTransaction:', 'nextDrawable', 'setMaximumDrawableCount:',
                                'setOpaque:', 'setFrame:', 'frame', 'setContentsScale:', 'contentsScale',
                                'wantsExtendedDynamicRangeContent', 'setWantsExtendedDynamicRangeContent:',
                                'allowsNextDrawableTimeout', 'setAllowsNextDrawableTimeout:', 'maximumDrawableCount',
                                'setBounds:', 'bounds', 'setAnchorPoint:', 'anchorPoint', 'position', 'setPosition:'))
        if kind == 'CAMetalDrawable':
            return int(name in ('texture', 'present'))
        if kind == 'Class' and value == 'MTLSharedEventListener':
            return int(name in ('alloc', 'new') and bool(getattr(self.vm.extension, 'queues', None)))
        if kind and kind.startswith('MTL'):
            from metal_selectors import supports
            return int(supports(self.vm, kind, value, name))
        record = self.records.get(self.class_of(receiver))
        if record and not record.is_host:
            return 0
        raise NotImplementedError(f'respondsToSelector {kind} {name}')

    def ivar(self, cls, name):
        for record in self.hierarchy(cls):
            if name in record.ivars:
                return record.ivars[name]
        return None

    def conforms(self, cls, protocol):
        name = protocol if isinstance(protocol, str) else self.protocols.get(protocol)
        if name is None:
            return False
        seen = set()
        todo = [p for record in self.hierarchy(cls) for p in record.protocols]
        while todo:
            p = todo.pop()
            if p in seen or p not in self.protocols:
                continue
            seen.add(p)
            if self.protocols[p] == name:
                return True
            parents = self._ptr(p + 16)
            if parents:
                n = self._ptr(parents)
                require(n <= 65536, 'invalid protocol parent count')
                todo.extend(self._ptr(parents + 8 + i*8) for i in range(n))
        return False

    def alloc_instance(self, cls):
        """Allocate raw zero-filled instance storage. The caller dispatches init."""
        require(cls in self.records and not self.records[cls].is_meta, 'not an allocatable class')
        record = self.records[cls]
        addr = self.vm.alloc(max(16, record.instance_size))
        # Host classes have only an ISA word. Guest ivars still begin
        # zeroed. A single write also avoids publishing a transient nil ISA.
        self.vm.uc.mem_write(addr, struct.pack('<Q', cls) + bytes(max(0, record.instance_size-8)))
        gate = getattr(self.vm, 'native_gate', None)
        if gate and record.is_host and record.name in (
                'MTLRenderPassDescriptor', 'MTLRenderPassColorAttachmentDescriptor',
                'MTLRenderPassDepthAttachmentDescriptor', 'MTLRenderPassStencilAttachmentDescriptor',
                'MTLVertexDescriptor', 'MTLFunctionDescriptor', 'MTLCommandBufferDescriptor'):
            # The ISA and instance storage remain in the guest. Only the
            # host-side reference count moves to the checked object table.
            self.vm.objects[addr] = gate.object(addr, record.name, None)
        else:
            self.vm.objects[addr] = [record.name, None, 1]
        return addr

    def view_super_init(self, receiver, selector, device):
        """MTKView's initWithFrame:device: after the guest's GameView initializer.

        Under the Apple ARM64 ABI the homogeneous CGFloat aggregate is in
        d0...d3, while the first non-floating argument after _cmd stays in x2.
        Preserve the guest's ISA and ivars. AppKit properties live out of line.
        """
        from unicorn.arm64_const import UC_ARM64_REG_D0
        op = selector if isinstance(selector, str) else self.vm.text(selector)
        if op != 'initWithFrame:device:':
            return NotImplemented
        chain = self.hierarchy(self.class_of(receiver))
        if not any(record.name == 'MTKView' for record in chain):
            return NotImplemented
        require(receiver in self.vm.objects, 'MTKView receiver not allocated')
        obj = self.vm.objects[receiver]
        require(obj[1] is None, 'MTKView double initialization')
        d = [self.vm.uc.reg_read(UC_ARM64_REG_D0 + i) for i in range(4)]
        frame = struct.unpack('<4d', struct.pack('<4Q', *d))
        x, y, width, height = frame
        require(all(map(math.isfinite, frame)) and width >= 0 and height >= 0, 'invalid MTKView bounds')
        if device:
            self.vm.handle(device, 'MTLDevice')
            self.vm.ref(device, 1)
        obj[1] = dict(frame=frame, bounds=(0., 0., width, height), drawableSize=(width, height),
                      device=device, delegate=0, colorPixelFormat=80, depthStencilPixelFormat=0,
                      sampleCount=1, clearColor=(0., 0., 0., 1.), clearDepth=1., clearStencil=0,
                      preferredFramesPerSecond=60, framebufferOnly=1, paused=0, enableSetNeedsDisplay=0)
        return receiver

    def array_taking_ownership(self, objects):
        """Adopt +1 ObjC references for a freshly bridged immutable NSArray."""
        items = tuple(objects)
        require(all(p in self.vm.objects for p in items), 'invalid NSArray element')
        array = self.alloc_instance(self.cls('NSArray'))
        self.vm.objects[array][1] = list(items)
        self.owned_arrays[array] = items
        return array

    def store_weak(self, slot, target):
        require(slot and not slot % 8, 'invalid Objective-C weak slot')
        require(not target or target in self.vm.objects or target in self.records, 'invalid weak object')
        self._pack(slot, 'Q', target)
        previous = self.weak_slots.pop(slot, 0)
        if previous:
            group = self.weak_targets[previous]
            group.remove(slot)
            if not group:
                del self.weak_targets[previous]
        if target:
            self.weak_slots[slot] = target
            self.weak_targets.setdefault(target, set()).add(slot)
        return target

    def drop_refs(self, receiver):
        """Drop out-of-line host state before the last reference disappears."""
        for slot in self.weak_targets.pop(receiver, ()):
            self.weak_slots.pop(slot)
            self._pack(slot, 'Q', 0)
        for child in self.owned_arrays.pop(receiver, ()):
            self.vm.ref(child, -1)
        obj = self.vm.objects.get(receiver)
        if not obj or not isinstance(obj[1], dict):
            return
        kind, values, _ = obj
        if kind.startswith('MTL'):
            cls = self.classes.get(kind)
            if not cls or (cls in self.records and self.records[cls].is_host):
                # Host Metal classes have no AppKit ownership. Weak slots
                # and explicitly owned children were already cleared above.
                return
        hierarchy = {r.name for r in self.hierarchy(self.cls(kind))} | {kind}
        keys = ()
        if 'NSMenu' in hierarchy:
            self.vm.kit.detach_items(receiver, values.pop('items', []))
        if 'NSMenuItem' in hierarchy:
            keys = ('submenu', 'image')
        if 'NSView' in hierarchy:
            for area in values.pop('trackingAreas', ()):
                self.vm.ref(area, -1)
            keys = ('layer',)
        if 'NSWindow' in hierarchy:
            order = getattr(getattr(self.vm, 'kit', None), 'window_order', None)
            if order and receiver in order:
                order.remove(receiver)
            view = self.vm.objects.get(values.get('contentView', 0))
            if view and isinstance(view[1], dict) and view[1].get('window') == receiver:
                view[1]['window'] = 0
            keys = ('contentView', 'colorSpace', 'backgroundColor')
        if 'CAMetalLayer' in hierarchy:
            keys = ('backgroundColor', 'colorspace')
        for key in keys:
            ptr = values.pop(key, 0)
            if ptr:
                self.vm.ref(ptr, -1)
        if not hierarchy.intersection(('CAMetalLayer', 'MTKView')):
            return
        encoder = getattr(self.vm, 'encoder', None)
        if encoder and receiver in encoder.drawables:
            encoder._discard(receiver)
        device = obj[1].pop('device', 0)
        if device:
            self.vm.ref(device, -1)
