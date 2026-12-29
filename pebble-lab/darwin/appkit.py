"""An in-process subset of the macOS GUI object model for the ARM64 guest.

All object addresses are guest addresses. The menu graph is built exclusively by
guest messages. No application resources, host environment or clipboard are read.
"""
import cf_loop
import ns_thread
import hashlib
import math
import posixpath
import re
import struct
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from image import require

STRING_ENCODINGS = {1: 'ascii', 4: 'utf-8', 5: 'latin-1', 10: 'utf-16', 30: 'mac-roman',
                    0x90000100: 'utf-16be', 0x94000100: 'utf-16le',
                    0x8c000100: 'utf-32', 0x98000100: 'utf-32be', 0x9c000100: 'utf-32le'}

NS_NOT_FOUND = (1 << 63) - 1

# Allow the exact 31 regular expressions registered by the stock atlas
# painters. Only compile patterns supplied by the guest through ObjC.
_ATLAS_PATTERNS = frozenset({
    '579aef81202407992c95403bac2f48874300bf173ff4b765d5b1ad1b5c78f100',  # AtlasPainters1.swift:293
    'f838d4b1eecae4cf85e5c7a0c8ce0f050200434c0ef085f7ebea8c598572daa6',  # AtlasPainters1.swift:306
    'f409a18059acbffb069956412b6322ad386d9575e697628130292593c818034a',  # AtlasPainters1.swift:311
    'df2dca0ad8a08756bb4a22ab3c24cd8e68f1d59b71a00231e1ca5371ac270e13',  # AtlasPainters1.swift:316
    '970cd23c7e4c42cded489bb9e52677cf04251d12bc6616480b4e22b6fecb92bd',  # AtlasPainters1.swift:320
    'c5fa37349bfddd00de190cb169100accdcb4d1a30525aea990bc716da1b2b1b8',  # AtlasPainters1.swift:330
    '39eca35a7f5d1ec72ad0cc67aad70716e23659bb277d48b29937281a6f5c147a',  # AtlasPainters1.swift:336
    '0c321518327ae2c983246949c6ef73396639068271600b6670e2490b2faec65a',  # AtlasPainters1.swift:344
    '02fcff595c28f71797cc1a4084084352a8d890310189db8491865aa600e01e54',  # AtlasPainters1.swift:350
    '1599a023afef40717ab76361408c2da999b678c46a45fa29f6df29135f60f11c',  # AtlasPainters1.swift:357
    '27aa7d428b96263599df1963d013ee742ff7e65d2c2eca5e1784e3a571d7eece',  # AtlasPainters1.swift:367
    'ef0b87d088b68c854b2e2af587c84be5d90fe723317fe28b0b97211d669710c5',  # AtlasPainters1.swift:390
    'cb8a5f283f9234c674ec2a0eb28d4ce9903d672d4186a06916afc45dfd53e903',  # AtlasPainters1.swift:416
    'e6307a1b992e9ddb5113895ee1f637a10f3b4544fa0d5b5bfe53c59cc545d8b5',  # AtlasPainters1.swift:433
    '73372e82fa16ccb87b1cd3e0dec6634e737caff8cb0253990eb2271781e857a6',  # AtlasPainters1.swift:443
    '1e9315c5460d7a023f9a5073902521c44030ade716ec3bc924292bbb13f32c92',  # AtlasPainters1.swift:472
    'dab544119b4095f32aa189955c1f763a6dc5469f86812d7c7c29ed20778c0411',  # AtlasPainters1.swift:506
    'b7c3799ad4b8f7db055f475ad2f3b177a05701234f031e235aeaf2d1be859fa0',  # AtlasPainters1.swift:509
    'bfcd65d4c4b59dc49c504c2e77f92a4976451c121c54617debf9b8bdc86f6aed',  # AtlasPainters2.swift:238
    '7509cc47683944a2922219799db714ae94dc188463a0ab4f0487cae29a531732',  # AtlasPainters2.swift:254
    '6ba054f21dd029aa1ac9e96ec03f07a5320a9d604b9d1cd67f2d753d123fbcb1',  # AtlasPainters2.swift:267
    '7eedf1cf2723bd5d2cc4cea83fad9ee74320b3eeb8294f0ebc7d63cfac09416d',  # AtlasPainters2.swift:281
    '741e6710612b81f669beef427509bd0a46affe9d3732ca5e600f07ecb5027dff',  # AtlasPainters2.swift:294
    '695d504e760853a71ce64b572c3add84c4b7c710eaddc50cdadebe9ec2ed7f7c',  # AtlasPainters2.swift:299
    '5a4806794dff268ee203160f970cd48fe4bf7513cf6582c6c6d868b9c71eaa15',  # AtlasPainters2.swift:315
    'aec9e3ce2fab5741f5d2f16e15ab0c50ad82671431bba289155056050255a9a0',  # AtlasPainters2.swift:342
    '556b7f0c40d145a129b295291a6fb0325610341b0c23766aeed48935467769b4',  # AtlasPainters2.swift:658
    '8afee573d277db839cc6cd89815cae6a4944f1c8faffd260341dbc1ed12d85d8',  # AtlasPainters2.swift:674
    '1b2956c622980db0e2869201f685e817f7efe6e182021fe4a0297a93ca3e3ef2',  # AtlasPainters2.swift:685
    '9e18a5b6c915cbce731b003239f5a6d413d42fa29eae5d9115e57ddcc6cc6f23',  # AtlasPainters2.swift:790
    '6ad4243c894a6daca8c76c402c35fedd6ce11e149630e711020d5a67157560a6',  # AtlasPainters2.swift:809
})


def _nsrange(text, start, length):
    """Convert UTF-16 code-unit bounds without accepting half a surrogate."""
    raw = text.encode('utf-16le')
    require(0 <= start <= len(raw)//2 and 0 <= length <= len(raw)//2 - start,
            'NSString range outside string')
    return raw[2*start:2*(start+length)].decode('utf-16le')


def swift_text(vm, lo, hi):
    """Read a Swift 5 ABI small string or tail-allocated large native UTF-8."""
    tag = hi >> 60
    if tag in (10, 14):
        n = (hi >> 56) & 15
        return struct.pack('<QQ', lo, hi)[:n].decode('utf-8')
    if tag in (0, 8) and lo & (1 << 60):
        n = lo & ((1 << 48) - 1)
        require(n <= 1024 * 1024, 'oversized Swift string')
        addr = (hi & ((1 << 60) - 1)) + 32
        return bytes(vm.uc.mem_read(addr, n)).decode('utf-8') if n else ''
    raise NotImplementedError('unsupported Swift.String discriminator %#x' % tag)


def swift_words(vm, text):
    b = text.encode('utf-8')
    if len(b) <= 15:
        tag = (0xE0 if b.isascii() else 0xA0) | len(b)
        return struct.unpack('<QQ', b.ljust(15, b'\0') + bytes([tag]))
    # An immortal tail-allocated string backed by the guest arena.
    addr = vm.bytes(b + b'\0')
    flags = 0xD if b.isascii() else 0x1
    return (flags << 60) | len(b), (1 << 63) | (addr - 32)


class AppKit:
    """Host state for supported selectors. Return NotImplemented for a miss."""

    classes = frozenset("""
        NSApplication NSMenu NSMenuItem NSString NSWindow NSAlert NSButton NSTextField NSNotification
        NSProcessInfo NSLock NSBundle NSDictionary NSMutableDictionary NSArray NSMutableArray NSEnumerator NSNumber AVAudioEngine
        NSSet NSMutableSet NSTrackingArea NSAttributedString NSMutableAttributedString
        NSDate NSDateFormatter NSRunLoop NSTimer NSThread NSFileHandle NSAppleEventManager NSRegularExpression NSTextCheckingResult NSEvent NSCursor NSInputManager
        NSRunningApplication NSScreen NSNotificationCenter NSDistributedNotificationCenter NSWorkspace NSLocale NSAppearance NSView NSValue GCController GCMouse GCKeyboard CAMetalLayer NSColor NSColorSpace
        MTLCompileOptions NSBitmapImageRep NSImage
    """.split())

    def __init__(self, vm):
        self.vm = vm
        self.objc = vm.objc
        self.application = self.process = self.bundle = 0
        self.run_callback = None
        self.launch_notification = 0
        self.cursor_hides = 0
        self.event_monitors = {}
        self.env = {}
        self.stubs = {'_NSApp': vm.bytes(bytes(8))}
        self._owners = {}
        self.owned_dictionaries = set()
        self.focus_stack=[]
        self.window_order=[]
        self.next_window_number = 1
        self.window_titles=[]
        self.layer_returns = {}
        string_globals = {
            '_kCGColorSpaceSRGB': 'kCGColorSpaceSRGB',
            '_kCGColorSpaceExtendedSRGB': 'kCGColorSpaceExtendedSRGB',
            '_kCFRunLoopCommonModes': 'kCFRunLoopCommonModes',
            '_kCFRunLoopDefaultMode': 'kCFRunLoopDefaultMode',
            '_NSRunLoopCommonModes': 'kCFRunLoopCommonModes',
            '_NSDefaultRunLoopMode': 'kCFRunLoopDefaultMode',
            '_NSModalPanelRunLoopMode': 'NSModalPanelRunLoopMode',
            '_NSEventTrackingRunLoopMode': 'NSEventTrackingRunLoopMode',
            '_NSPasteboardTypeString': 'public.utf8-plain-text',
            '_AVMediaTypeAudio': 'soun',
            '_AVMediaTypeVideo': 'vide',
            '_NSBundleDidLoadNotification': 'NSBundleDidLoadNotification',
            '_NSLoadedClasses': 'NSLoadedClasses',
            '_NSLocalizedDescriptionKey': 'NSLocalizedDescription',
            '_NSDeviceSize': 'NSDeviceSize',
            '_NSDeviceResolution': 'NSDeviceResolution',
            '_NSFontAttributeName': 'NSFont',
            '_NSPasteboardTypeFileURL': 'public.file-url',
            '_NSFilenamesPboardType': 'NSFilenamesPboardType',
            '_NSAppearanceNameVibrantDark': 'NSAppearanceNameVibrantDark',
            '_NSAppearanceNameVibrantLight': 'NSAppearanceNameVibrantLight',
            '_NSDeviceWhiteColorSpace': 'NSDeviceWhiteColorSpace',
            '_NSPasteboardTypePNG': 'public.png',
            '_NSPasteboardTypeTIFF': 'public.tiff',
            '_MTLCommandBufferEncoderInfoErrorKey': 'MTLCommandBufferEncoderInfoErrorKey',
            '_MTLCommonCounterSetTimestamp': 'timestamp',
            '_MTLCommonCounterTimestamp': 'GPUTimestamp',
            '_NSProcessInfoPerformanceProfileDidChangeNotification': 'com.apple.system.performance_profile_changed',
            '_kTISNotifySelectedKeyboardInputSourceChanged': 'com.apple.Carbon.TISNotifySelectedKeyboardInputSourceChanged',
            '_kTISPropertyInputSourceLanguages': 'TISPropertyInputSourceLanguages',
            '_kTISPropertyInputSourceID': 'TISPropertyInputSourceID',
            '_kTISPropertyInputSourceType': 'TISPropertyInputSourceType',
            '_kTISPropertyLocalizedName': 'TSMInputSourcePropertyLocalizedName',
            '_kTISPropertyUnicodeKeyLayoutData': 'TISPropertyUnicodeKeyLayoutData',
            '_kTISTypeKeyboardInputMode': 'TISTypeKeyboardInputMode',
            '_kTISTypeKeyboardLayout': 'TISTypeKeyboardLayout',
            '_kCFBundleVersionKey': 'CFBundleVersion',
            '_kCAFilterLinear': 'linear',
            '_kCAFilterNearest': 'nearest',
            '_NSApplicationDidChangeScreenParametersNotification': 'NSApplicationDidChangeScreenParametersNotification',
            '_NSProcessInfoThermalStateDidChangeNotification': 'NSProcessInfoThermalStateDidChangeNotification',
            '_NSProcessInfoPowerStateDidChangeNotification': 'NSProcessInfoPowerStateDidChangeNotification',
        }
        # String identities only. Capture devices are not exposed to the guest.
        for preset in ('Low', 'Medium', 'High', '320x240', '640x480', '960x540', '1280x720', '1920x1080'):
            name = 'AVCaptureSessionPreset' + preset
            string_globals['_' + name] = name
        for key in ('GCControllerDidConnectNotification', 'GCControllerDidDisconnectNotification',
                    'NSApplicationWillResignActiveNotification', 'NSApplicationWillBecomeActiveNotification',
                    'NSApplicationDidResignActiveNotification', 'NSApplicationDidBecomeActiveNotification',
                    'NSWindowDidEnterFullScreenNotification', 'NSWindowDidExitFullScreenNotification',
                    'NSWindowWillStartLiveResizeNotification', 'NSWindowDidEndLiveResizeNotification',
                    'NSWindowDidResizeNotification', 'NSWindowDidMoveNotification', 'NSWindowWillMoveNotification',
                    'NSViewBoundsDidChangeNotification', 'NSViewFrameDidChangeNotification',
                    'NSWorkspaceActiveSpaceDidChangeNotification', 'NSWorkspaceDidWakeNotification',
                    'NSWorkspaceScreensDidWakeNotification', 'NSWorkspaceSessionDidBecomeActiveNotification',
                    'NSWorkspaceSessionDidResignActiveNotification', 'GCMouseDidConnectNotification',
                    'GCMouseDidDisconnectNotification', 'NSBundleResourceRequestLowDiskSpaceNotification',
                    'NSWorkspaceAccessibilityDisplayOptionsDidChangeNotification',
                    'NSURLIsAliasFileKey', 'NSURLIsReadableKey', 'NSURLIsWritableKey',
                    'NSURLIsHiddenKey', 'NSURLIsSystemImmutableKey', 'NSURLVolumeSupportsCaseSensitiveNamesKey',
                    'NSURLVolumeURLKey', 'NSURLContentModificationDateKey'):
            string_globals['_' + key] = key
        imports = set(getattr(getattr(vm, 'image', None), 'binds', {}).values())
        # CMTime constants are inline structures, not pointer-valued objects.
        for name, scale, flags in (('Zero', 1, 1), ('Invalid', 0, 0),
                                   ('PositiveInfinity', 0, 5), ('NegativeInfinity', 0, 9),
                                   ('Indefinite', 0, 17)):
            symbol = '_kCMTime' + name
            if symbol in imports and symbol not in self.stubs:
                self.stubs[symbol] = vm.bytes(struct.pack('<qiIq', 0, scale, flags, 0))
        for symbol in ('_NSZeroRect', '_CGRectZero', '_CGSizeZero', '_CGPointZero',
                       '_NSZeroPoint', '_NSZeroSize'):
            if symbol in imports and symbol not in self.stubs:
                self.stubs[symbol] = vm.bytes(bytes(32 if symbol.endswith(('ZeroRect', 'RectZero')) else 16))
        for attribute in ('FamilyNameAttribute', 'TraitsAttribute', 'SymbolicTrait',
                          'WeightTrait', 'WidthTrait', 'URLAttribute'):
            string_globals['_kCTFont' + attribute] = 'kCTFont' + attribute
        for gravity in ('bottom', 'bottomLeft', 'bottomRight', 'center', 'left', 'resize', 'resizeAspect',
                        'resizeAspectFill', 'right', 'top', 'topLeft', 'topRight'):
            string_globals['_kCAGravity' + gravity[0].upper() + gravity[1:]] = gravity
        constants = {}
        for symbol in sorted(imports.intersection(string_globals)):
            text = string_globals[symbol]
            if text not in constants:
                constants[text] = self.nsstring(text)
            self.stubs[symbol] = vm.bytes(struct.pack('<Q', constants[text]))

    def alloc(self, cls):
        if self.objc.name(cls) not in self.classes:
            return NotImplemented
        p = self.objc.alloc_instance(cls)
        self._initialize(p)
        return p

    def _initialize(self, p, kind=None):
        kind = kind or self.vm.objects[p][0]
        if kind == 'NSApplication':
            value = dict(delegate=0, mainMenu=0, windowsMenu=0, activationPolicy=0,
                         running=False, active=False, launchRequested=False)
        elif kind == 'NSMenu':
            value = dict(title='', items=[])
        elif kind == 'NSMenuItem':
            value = dict(title='', keyEquivalent='', action=0, submenu=0, separator=False)
        elif kind in ('NSString', 'NSAttributedString', 'NSMutableAttributedString'):
            value = ''
        elif kind in ('NSArray', 'NSMutableArray', 'NSSet', 'NSMutableSet'):
            value = []
        elif kind == 'NSLock':
            if gate := getattr(self.vm, 'native_gate', None):
                gate.forget_lock(p)
            from lock_owners import FoundationLock
            value = dict(guard=FoundationLock())
        elif kind == 'NSDateFormatter':
            value = dict(dateStyle=0, timeStyle=0)
        elif kind == 'NSRunLoop':
            value = dict(timers={})
        elif kind == 'CAMetalLayer':
            value = dict(device=0, pixelFormat=80, drawableSize=(0., 0.), framebufferOnly=1,
                         displaySyncEnabled=1, presentsWithTransaction=0, anchorPoint=(0.5, 0.5),
                         wantsExtendedDynamicRangeContent=0, allowsNextDrawableTimeout=1,
                         maximumDrawableCount=3, opaque=1, colorspace=0, EDRMetadata=0,
                         position=(0., 0.), bounds=(0., 0., 0., 0.), contentsScale=(1.,))
        elif kind == 'AVAudioEngine':
            value = dict(running=False, attached=set())
        elif kind == 'NSWindow':
            value = dict(title='', delegate=0, contentView=0, collectionBehavior=0,
                         windowNumber=self.next_window_number,
                         acceptsMouseMovedEvents=0, firstResponder=0)
            self.next_window_number += 1
        else:
            value = {}
        self.vm.objects[p][1] = value
        return p

    def _new(self, name, value=None, auto=False):
        p = self.alloc(self.objc.cls(name))
        require(p is not NotImplemented, 'unsupported class ' + name)
        if value is not None:
            self.vm.objects[p][1] = value
        return self.vm.autorelease(p) if auto else p

    def nsstring(self, text, auto=False):
        require(isinstance(text, str), 'NSString expects str')
        return self._new('NSString', text, auto)

    def string(self, ptr):
        return self.vm.handle(ptr, 'NSString')

    def from_swift(self, lo, hi):
        return self.nsstring(swift_text(self.vm, lo, hi))

    def to_swift(self, ptr):
        return swift_words(self.vm, self.string(ptr) if ptr else '')

    def _order_window(self, p, visible, front=True, key=False):
        # Store guest handles only. Closed or released windows never appear
        # in subsequent arrays. Each returned snapshot retains its members.
        order = self.window_order
        order[:] = [x for x in order if x != p and x in self.vm.objects]
        state = self.vm.objects[p][1]
        state['visible'] = visible
        if not visible:
            state['keyWindow'] = state['mainWindow'] = False
            return
        if key:
            for other in order:
                self.vm.objects[other][1]['keyWindow'] = self.vm.objects[other][1]['mainWindow'] = False
            state['keyWindow'] = state['mainWindow'] = True
        order.insert(0 if front else len(order), p)

    def _set_object(self, value, key, ptr, expected=None):
        if ptr and expected:
            self.vm.handle(ptr, expected)
        old = value.get(key, 0)
        if old != ptr:
            if ptr:
                self.vm.ref(ptr, 1)
            value[key] = ptr
            if old:
                self.vm.ref(old, -1)

    def _dictionary(self, entries, auto):
        """Own object values and snapshot string keys for an immutable dictionary."""
        for ptr in entries.values():
            require(ptr in self.vm.objects, 'invalid dictionary value')
        result = self._new('NSDictionary', dict(entries), auto)
        for ptr in entries.values():
            self.vm.ref(ptr, 1)
        self.owned_dictionaries.add(result)
        return result

    def _float(self):
        from unicorn.arm64_const import UC_ARM64_REG_S0 as S0
        return struct.unpack('<f', struct.pack('<I', self.vm.uc.reg_read(S0)))[0]

    def _return_float(self, number):
        from unicorn.arm64_const import UC_ARM64_REG_S0 as S0
        self.vm.uc.reg_write(S0, struct.unpack('<I', struct.pack('<f', number))[0])
        return 0

    def _number(self, op, value):
        if op in ('numberWithFloat:', 'numberWithDouble:'):
            if op == 'numberWithDouble:':
                number = self._doubles(1)[0]
            else:
                number = self._float()
        elif op == 'numberWithBool:':
            number = bool(value & 0xff)
        else:
            key = op[len('numberWith'):-1]
            unsigned = key.startswith('Unsigned')
            size = {'Char': 8, 'Short': 16, 'Int': 32, 'Integer': 64, 'Long': 64, 'LongLong': 64}.get(
                key.removeprefix('Unsigned'))
            if not size:
                return NotImplemented
            number = value & ((1 << size) - 1)
            if not unsigned and number >> (size-1):
                number -= 1 << size
        return self._new('NSNumber', number, True)

    def _attach(self, menu, item, index=None):
        m = self.vm.handle(menu, 'NSMenu')
        self.vm.handle(item, 'NSMenuItem')
        require(item not in self._owners, 'item already belongs to a menu')
        items = m['items']
        index = len(items) if index is None else index
        require(0 <= index <= len(items), 'invalid menu insertion index')
        self._owners[item] = menu
        items.insert(index, self.vm.ref(item, 1))

    def detach_items(self, menu, items):
        for item in items:
            require(self._owners.get(item) == menu, 'unexpected menu owner')
            del self._owners[item]
            self.vm.ref(item, -1)

    def _menu_item(self, p, title, action, key):
        d = self.vm.handle(p, 'NSMenuItem')
        d.update(title=self.string(title), action=action, keyEquivalent=self.string(key))
        return p

    def _class(self, p, name, op, a=0, b=0):
        if name == 'NSWindow' and op == 'windowNumberAtPoint:belowWindowWithWindowNumber:':
            x, y = self._doubles(2)
            below = not a
            for window in self.window_order:
                if window not in self.vm.objects:
                    continue
                state = self.vm.objects[window][1]
                if not below:
                    below = state['windowNumber'] == a
                    continue
                if not state.get('visible') or state.get('miniaturized') or 'frame' not in state:
                    continue
                left, bottom, width, height = state['frame']
                if left <= x < left + width and bottom <= y < bottom + height:
                    return state['windowNumber']
            return 0
        if name == 'NSWindow' and op in ('frameRectForContentRect:styleMask:', 'contentRectForFrameRect:styleMask:'):
            return self._return_doubles(*self._doubles(4))
        if name == 'NSWindow' and op in ('allowsAutomaticWindowTabbing', 'setAllowsAutomaticWindowTabbing:'):
            return 0  # This window bridge has no automatic tabs.
        if name == 'NSInputManager' and op == 'currentInputManager':
            return 0  # No active legacy input method or marked text.
        if name == 'NSEvent' and op == 'addGlobalMonitorForEventsMatchingMask:handler:':
            return 0  # Never observe input to another Windows application.
        if name == 'NSEvent' and op == 'addLocalMonitorForEventsMatchingMask:handler:':
            require(b, 'missing local event handler')
            def install(block):
                token = self.vm.obj('NSEventMonitor')
                self.event_monitors[token] = (a, block)
                return token
            return self.vm.callbacks.copy_then(b, install)
        if name == 'NSEvent' and op == 'removeMonitor:':
            if a:
                entry = self.event_monitors.pop(a, None)
                require(entry, 'unknown local event monitor')
                self.vm.callbacks.discard_handlers([entry[1]])
                self.vm.ref(a, -1)
            return 0
        if name == 'NSEvent' and op == 'setMouseCoalescingEnabled:':
            self.mouse_coalescing = bool(a)
            return 0
        if name == 'NSEvent' and op == 'isMouseCoalescingEnabled':
            return int(getattr(self, 'mouse_coalescing', True))
        if name == 'NSEvent' and op == 'eventWithCGEvent:':
            if not a:
                return 0
            event = self.vm.handle(a, 'CGEvent')
            if not event['type']:
                return 0
            screen = self._class(self.objc.cls('NSScreen'), 'NSScreen', 'mainScreen')
            x, y = event['point']
            location = (x, self.vm.handle(screen, 'NSScreen')['frame'][3] - y)
            return self._new('NSEvent', dict(type=event['type'], timestamp=event['timestamp'],
                                             buttonNumber=event['buttonNumber'], locationInWindow=location), True)
        if name == 'NSEvent' and op == 'mouseLocation':
            x, y = self.vm.cg.cursor
            if getattr(self.vm.cg, 'cursor_moved', False):
                screen = self._class(self.objc.cls('NSScreen'), 'NSScreen', 'mainScreen')
                y = self.vm.handle(screen, 'NSScreen')['frame'][3] - y
            return self._return_doubles(x, y)
        if name == 'NSEvent' and op in ('pressedMouseButtons', 'modifierFlags'):
            preview = getattr(self.vm.extension, 'drawable_preview', None)
            return (preview.buttons if op == 'pressedMouseButtons' else preview.flags) if preview else 0
        if name == 'NSDate' and op in ('distantPast', 'distantFuture'):
            return self._new(name, -63114076800. if op == 'distantPast' else 63113904000., True)
        if name == 'NSAppearance' and op == 'appearanceNamed:':
            return self._new('NSAppearance', self.string(a), True)
        if name == 'NSColorSpace' and op == 'sRGBColorSpace':
            if not hasattr(self, 'srgb'):
                self.srgb = self._new(name, 'kCGColorSpaceSRGB')
            return self.srgb
        if name == 'NSColor' and op == 'windowBackgroundColor':
            return self._new(name, (0.925, 0.925, 0.925, 1.), True)
        if name == 'NSColor' and op in ('colorWithRed:green:blue:alpha:', 'colorWithCalibratedRed:green:blue:alpha:',
                                        'colorWithSRGBRed:green:blue:alpha:'):
            return self._new(name, tuple(self._doubles(4)), True)
        if name=='NSColor' and op in ('blackColor','clearColor','whiteColor'):
            c=float(op=='whiteColor')
            return self._new(name,(c,c,c,float(op!='clearColor')),True)
        if name == 'GCMouse' and op == 'mice':
            return self.vm.autorelease(self.objc.array_taking_ownership([]))
        if (name, op) in (('GCMouse', 'current'), ('GCKeyboard', 'coalescedKeyboard')):
            return 0  # Pointer and keyboard events are delivered through AppKit.
        if name == 'GCController':
            if op == 'controllers':
                return self.vm.autorelease(self.objc.array_taking_ownership([]))
            if op == 'current':
                return 0
            if op == 'shouldMonitorBackgroundEvents':
                return int(getattr(self, 'background_controllers', False))
        if name == 'NSLocale' and op in ('currentLocale', 'autoupdatingCurrentLocale'):
            return self._new('NSLocale', 'en_US', True)
        if name == 'NSLocale' and op == 'preferredLanguages':
            # Consistent with the guest's LANG=en_US.UTF-8.
            return self.vm.autorelease(self.objc.array_taking_ownership([self.nsstring('en-US')]))
        if name=='CAMetalLayer' and op=='layer':return self._new(name,auto=True)
        if (name,op) in (('NSRunningApplication','currentApplication'),
                         ('NSWorkspace','sharedWorkspace'), ('NSNotificationCenter','defaultCenter'),
                         ('NSAppleEventManager','sharedAppleEventManager'),
                         ('NSDistributedNotificationCenter','defaultCenter')):
            if not hasattr(self,'singletons'):self.singletons={}
            if name not in self.singletons:self.singletons[name]=self._new(name,{})
            return self.singletons[name]
        if name=='NSScreen' and op in ('screens','mainScreen'):
            if not hasattr(self,'screen'):
                import ctypes
                metrics=ctypes.windll.user32.GetSystemMetrics
                self.screen=self._new('NSScreen',dict(frame=(0,0,metrics(0),metrics(1))))
            if op=='mainScreen':return self.screen
            return self._new('NSArray',[self.screen],True)
        if name=='NSCursor' and op in ('operationNotAllowedCursor','arrowCursor','IBeamCursor',
              'pointingHandCursor','openHandCursor','closedHandCursor','crosshairCursor',
              'resizeLeftRightCursor','resizeUpDownCursor','resizeLeftCursor','resizeRightCursor',
              'resizeUpCursor','resizeDownCursor','dragCopyCursor','dragLinkCursor',
              'contextualMenuCursor','disappearingItemCursor'):
            if not hasattr(self,'cursors'):self.cursors={}
            if op not in self.cursors:self.cursors[op]=self.vm.obj(name,dict(shape=op))
            return self.cursors[op]
        if name=='NSCursor' and op in ('hide','unhide'):
            self.cursor_hides = max(0, self.cursor_hides+(1 if op=='hide' else -1))
            return 0
        if op in ('alloc', 'allocWithZone:', 'new'):
            return self.alloc(p)
        if name == 'NSApplication' and op == 'sharedApplication':
            if not self.application:
                self.application = self.objc.alloc_instance(p)
                self._initialize(self.application, 'NSApplication')
                self.vm.uc.mem_write(self.stubs['_NSApp'], struct.pack('<Q', self.application))
            return self.application
        if name == 'NSMenuItem' and op == 'separatorItem':
            item = self._new(name, auto=True)
            self.vm.handle(item, name)['separator'] = True
            return item
        if name == 'NSThread' and op in ('mainThread', 'currentThread', 'isMainThread', 'isMultiThreaded'):
            scheduler = self.vm.extension.threads
            if op == 'isMainThread':
                return int(scheduler.current is scheduler.main)
            if op == 'isMultiThreaded':
                return int(len(scheduler.threads) > 1)
            return ns_thread.current(self, scheduler.main if op == 'mainThread' else scheduler.current)
        if name == 'NSProcessInfo' and op == 'processInfo':
            if not self.process:
                self.process = self._new(name)
            return self.process
        if name == 'NSBundle' and op == 'mainBundle':
            if not self.bundle:
                self.bundle = self._new(name)
            return self.bundle
        if name == 'NSRunLoop' and op in ('mainRunLoop', 'currentRunLoop'):
            return cf_loop.current(self.vm.extension, op == 'mainRunLoop')
        if name == 'NSDictionary' and op == 'dictionary':
            return self._new(name, auto=True)
        if name == 'NSArray' and op == 'array':
            return self._new(name, auto=True)
        if name in ('NSSet','NSMutableSet') and op in ('set','setWithCapacity:'):
            return self._new(name, [], True)
        return NotImplemented

    def post_notification(self, center, name, sender, info=0, *, delegate=0, action=None):
        methods = [(receiver, selector) for receiver, selector, label, source in center.get('observers', ())
                   if (label is None or label == name) and (not source or source == sender)]
        handlers = [(queue, block) for label, source, queue, block in center.get('blocks', {}).values()
                    if (label is None or label == name) and (not source or source == sender)]
        vm = self.vm
        if delegate and delegate in vm.objects and self.objc.resolve(delegate, action):
            entry = delegate, self.objc.sel(action)
            if entry not in methods:
                methods.insert(0, entry)
        if not (methods or handlers):
            return 0
        for queue, _ in handlers:
            if queue:
                require(vm.handle(queue, 'NSOperationQueue').get('main') and
                        vm.extension.threads.current is vm.extension.threads.main,
                        'cross-thread notification delivery')
        notice = self._new('NSNotification', dict(name=name, object=sender, userInfo=info), True)
        return vm.callbacks.notification(notice, methods, handlers)

    def _app(self, p, v, op, a):
        if op=='setPresentationOptions:' and not a:
            v['presentationOptions']=a
            return 0
        if op=='presentationOptions':return v.get('presentationOptions',0)
        if op=='finishLaunching':
            v.update(launchRequested=True,running=True)
            delegate=self._app(p,v,'delegate',0)
            selector='applicationDidFinishLaunching:'
            if delegate and self.vm.objc.resolve(delegate,selector):
                note=self._new('NSNotification',dict(name='NSApplicationDidFinishLaunchingNotification',
                                                    object=p,userInfo=0),True)
                return self.vm.branch(self.vm.objc.resolve(delegate,selector),
                                      delegate,self.vm.objc.sel(selector),note)
            return 0
        if op == 'terminate:':
            v['terminationRequested'] = True
            return 0
        if op in ('registerUserInterfaceItemSearchHandler:', 'unregisterUserInterfaceItemSearchHandler:'):
            require(a in self.vm.objects, 'invalid UI item search handler')
            handlers = v.setdefault('itemSearchHandlers', [])
            if op.startswith('register') and a not in handlers:
                handlers.append(a)
            elif op.startswith('unregister') and a in handlers:
                handlers.remove(a)
            return 0
        if op == 'setDelegate:':
            # AppKit keeps a weak reference. Delegate lifetime remains guest-owned.
            require(not a or a in self.vm.objects, 'invalid application delegate')
            v['delegate'] = a
            return 0
        if op == 'delegate':
            return v['delegate'] if v['delegate'] in self.vm.objects else 0
        if op == 'setActivationPolicy:':
            if a not in (0, 1, 2):
                return 0
            v['activationPolicy'] = a
            return 1
        if op=='setMenu:':op='setMainMenu:'
        if op=='menu':op='mainMenu'
        if op in ('setMainMenu:', 'setWindowsMenu:', 'setServicesMenu:', 'setHelpMenu:'):
            self._set_object(v, op[3].lower()+op[4:-1], a, 'NSMenu')
            return 0
        if op in ('mainMenu', 'windowsMenu', 'activationPolicy', 'servicesMenu', 'helpMenu'):
            return v.get(op, 0)
        if op in ('isRunning', 'isActive'):
            return int(v['running' if op == 'isRunning' else 'active'])
        if op == 'isHidden':
            return int(v.get('hidden', False))
        if op in ('hide:', 'unhide:', 'unhideWithoutActivation', 'activateIgnoringOtherApps:', 'activate'):
            v['hidden'] = op == 'hide:'
            if op != 'unhideWithoutActivation':
                v['active'] = not v['hidden']
            return 0
        if op == 'run':
            require(not v['launchRequested'], 'duplicate application run')
            v['launchRequested'] = True
            delegate = self._app(p, v, 'delegate', 0)
            require(delegate, 'no live delegate for application launch')
            self.launch_notification = self._new('NSNotification', dict(
                name='NSApplicationDidFinishLaunchingNotification', object=p, userInfo=0))
            self.vm.trace.append('NSApplication.run delegate=%#x' % delegate)
            if self.run_callback is None:
                raise NotImplementedError('NSApplication.run needs guest delegate scheduling')
            v['running'] = True
            return self.run_callback(delegate, self.launch_notification)
        return NotImplemented

    def _doubles(self, n):
        from unicorn.arm64_const import UC_ARM64_REG_D0 as D0
        return [struct.unpack('<d', struct.pack('<Q', self.vm.uc.reg_read(D0+i)))[0]
                for i in range(n)]

    def _return_doubles(self, *values):
        from unicorn.arm64_const import UC_ARM64_REG_D0 as D0
        for i, number in enumerate(values):
            self.vm.uc.reg_write(D0+i, struct.unpack('<Q', struct.pack('<d', number))[0])
        return 0

    def _view(self, p, v, op, a):
        # Never swallow initWithFrame:device: or other guest GameView overrides.
        if not isinstance(v, dict) or 'frame' not in v:
            return NotImplemented
        if op in ('frame', 'bounds', 'drawableSize'):
            return self._return_doubles(*v[op])
        if op == 'window':
            window = v.get('window', 0)
            return window if window in self.vm.objects else 0
        if op == 'convertPoint:fromView:':
            # Pebble's GameView is the unflipped content view of its window.
            # NSPoint uses d0/d1 while the source object remains in x2.
            x, y = self._doubles(2)
            if a == p:
                return self._return_doubles(x, y)
            if a:
                return NotImplemented
            bx, by, bw, bh = v['bounds']
            fx, fy, fw, fh = v['frame']
            require(fw and fh, 'zero-size GameView')
            return self._return_doubles(bx + (x-fx)*bw/fw, by + (y-fy)*bh/fh)
        if op in ('clearColor', 'clearDepth'):
            return self._return_doubles(*v['clearColor']) if op == 'clearColor' else self._return_doubles(v[op])
        if op == 'setClearColor:':
            v['clearColor'] = tuple(self._doubles(4))
            return 0
        if op == 'setClearDepth:':
            v['clearDepth'] = self._doubles(1)[0]
            return 0
        names = ('device', 'delegate', 'colorPixelFormat', 'depthStencilPixelFormat', 'sampleCount', 'clearStencil',
                 'preferredFramesPerSecond', 'framebufferOnly', 'paused', 'enableSetNeedsDisplay')
        if op == 'isPaused':
            op = 'paused'
        if op in names:
            return v[op]
        if op.startswith('set') and op.endswith(':'):
            field = op[3].lower() + op[4:-1]
            if field == 'drawableSize':
                wh = self._doubles(2)
                require(all(math.isfinite(x) and x >= 0 for x in wh), 'invalid drawable dimensions')
                v[field] = tuple(wh)
                return 0
            if field == 'device':
                self._set_object(v, field, a, 'MTLDevice')
                return 0
            if field in names:
                if field == 'sampleCount':
                    require(a in (1, 2, 4, 8, 16, 32, 64), 'invalid view sample count')
                v[field] = a & 0xffffffff if field == 'clearStencil' else a
                return 0
        return NotImplemented

    def _regex(self, p, pattern, op, a, b, c, rest):
        if op == 'initWithPattern:options:error:':
            source = self.string(a)
            if b or hashlib.sha256(source.encode()).hexdigest() not in _ATLAS_PATTERNS:
                raise NotImplementedError('NSRegularExpression requires a stock Atlas painter pattern')
            self.vm.objects[p][1] = re.compile(source)
            if c:
                self.vm.uc.mem_write(c, bytes(8))
            return p
        if op == 'pattern':
            return self.nsstring(pattern.pattern, True)
        if op == 'numberOfCaptureGroups':
            return pattern.groups
        if op == 'firstMatchInString:options:range:':
            if b or not rest:
                raise NotImplementedError('NSRegularExpression matching options or missing range')
            subject = _nsrange(self.string(a), c, rest[0])
            require(len(subject) <= 4096, 'oversize atlas name')
            match = pattern.search(subject)
            if not match:
                return 0
            ranges = []
            for first, last in match.regs:
                if first < 0:
                    ranges.append((NS_NOT_FOUND, 0))
                else:
                    start = c + len(subject[:first].encode('utf-16le'))//2
                    length = len(subject[first:last].encode('utf-16le'))//2
                    ranges.append((start, length))
            return self._new('NSTextCheckingResult', tuple(ranges), True)
        return NotImplemented

    def message(self, p, op, a=0, b=0, c=0, *rest):
        if not p:
            return 0
        if p not in self.vm.objects:
            return NotImplemented
        kind, v, _ = self.vm.objects[p]
        if not isinstance(op, str):
            op = self.vm.text(op)
        if kind=='NSString' and op=='stringByAppendingString:':
            return self.nsstring(v+self.string(a),True)
        if kind == 'MTKView':
            return self._view(p, v, op, a)
        if kind!='Class' and kind not in self.classes:
            # Preserve the guest ISA and method overrides. Properties of an
            # inherited AppKit implementation are held outside the guest.
            for record in self.objc.hierarchy(self.objc.cls(kind)):
                if record.is_host and record.name == 'MTKView':
                    return self._view(p, v, op, a)
                if record.is_host and record.name in ('NSApplication', 'NSWindow', 'NSView', 'NSThread',
                                                       'NSMenu', 'NSMenuItem'):
                    kind=record.name
                    break
        name = v if kind == 'Class' else kind
        if kind == 'Class' and op == 'sharedApplication' and self.objc.inherits(name, 'NSApplication'):
            return self._class(p, 'NSApplication', op)
        if name not in self.classes:
            return NotImplemented
        if kind == 'Class':
            if (name, op) in (('NSMutableDictionary', 'dictionary'), ('NSMutableArray', 'array'),
                              ('NSMutableDictionary', 'dictionaryWithCapacity:'),
                              ('NSMutableArray', 'arrayWithCapacity:')):
                return self._new(name, auto=True)
            if name == 'NSRunningApplication' and op == 'runningApplicationsWithBundleIdentifier:':
                # Expose only this guest process. Never inspect host applications.
                bundle_id = getattr(self.vm.extension, 'bundle_info', {}).get('CFBundleIdentifier')
                apps = []
                if bundle_id and a in self.vm.objects and self.string(a) == bundle_id:
                    apps.append(self.vm.ref(self._class(p, name, 'currentApplication'), 1))
                return self.vm.autorelease(self.objc.array_taking_ownership(apps))
            if name == 'NSTimer' and op in (
                    'scheduledTimerWithTimeInterval:target:selector:userInfo:repeats:',
                    'timerWithTimeInterval:target:selector:userInfo:repeats:'):
                interval, = self._doubles(1)
                require(math.isfinite(interval) and a and b and rest, 'invalid timer parameters')
                state = cf_loop.selector_timer(self.vm, interval, a, b, c, rest[0] & 255)
                timer = self._new(name, state, True)
                if op.startswith('scheduled'):
                    cf_loop.add_timer(self.vm, cf_loop.current(self.vm.extension), timer,
                                      'kCFRunLoopDefaultMode')
                return timer
            if name == 'NSTextField' and op == 'labelWithString:':
                return self._new(name, dict(text=self.string(a)), True)
            if name == 'NSNumber' and op.startswith('numberWith') and op.endswith(':'):
                return self._number(op, a)
            if name == 'NSArray' and op in ('arrayWithObjects:', 'arrayWithObjects:count:'):
                if op.endswith('count:'):
                    require(b <= 4096 and (a or not b), 'invalid NSArray count')
                    items = [self.vm.abi.get(a+8*i) for i in range(b)]
                else:
                    from unicorn.arm64_const import UC_ARM64_REG_SP
                    sp = self.vm.uc.reg_read(UC_ARM64_REG_SP)
                    items = []
                    while a:
                        require(len(items) < 4096, 'unterminated NSArray arguments')
                        items.append(a)
                        a = self.vm.abi.get(sp)
                        sp += 8
                require(all(x in self.vm.objects for x in items), 'invalid NSArray element')
                return self.vm.autorelease(self.objc.array_taking_ownership([self.vm.ref(x, 1) for x in items]))
            if name == 'NSArray' and op == 'arrayWithObject:':
                require(a in self.vm.objects, 'invalid NSArray object')
                return self.vm.autorelease(self.objc.array_taking_ownership([self.vm.ref(a, 1)]))
            if name == 'NSDictionary' and op == 'dictionaryWithObject:forKey:':
                return self._dictionary({self.string(b): a}, True)
            if name == 'NSDictionary' and op == 'dictionaryWithObjects:forKeys:count:':
                require(0 <= c <= 4096 and (not c or a and b), 'invalid dictionary count')
                entries = {}
                for i in range(c):
                    key = self.string(self.vm.abi.get(b+i*8))
                    require(key not in entries, 'duplicate dictionary key')
                    entries[key] = self.vm.abi.get(a+i*8)
                return self._dictionary(entries, True)
            if name == 'NSString' and op == 'string':
                return self.nsstring('', True)
            if name == 'NSString' and op == 'stringWithCharacters:length:':
                ptr = self._new('NSString')
                return self.vm.autorelease(self.message(ptr, 'initWithCharacters:length:', a, b))
            if name == 'NSString' and op == 'stringWithUTF8String:':
                return self.nsstring(self.vm.text(a,4<<20), True)
            if name == 'NSString' and op in ('stringWithCString:', 'stringWithCString:encoding:'):
                encoding = 4 if op == 'stringWithCString:' else b
                codec = {1:'ascii', 4:'utf-8', 5:'latin-1', 30:'mac-roman'}.get(encoding)
                if codec and a:
                    try:
                        return self.nsstring(self.vm.cstring(a).decode(codec), True)
                    except UnicodeError:
                        pass
                return 0
            if name == 'GCController' and op == 'setShouldMonitorBackgroundEvents:':
                self.background_controllers = bool(a)
                return 0
            return self._class(p, name, op, a, b)
        if v is None:
            self._initialize(p,kind)
            v = self.vm.objects[p][1]
        if op == 'init':
            return p
        if kind == 'NSFileHandle':
            system = self.vm.extension
            if op in ('initWithFileDescriptor:', 'initWithFileDescriptor:closeOnDealloc:'):
                if a not in system.fds:
                    self.vm.ref(p, -1)
                    return 0
                v.update(fd=a, stream=system.fds[a], owns=(op.endswith('closeOnDealloc:') and bool(b)))
                return p
            fd = v.get('fd', -1)
            if op == 'fileDescriptor':
                return fd
            if op == 'closeFile':
                if fd >= 0 and system.fds.get(fd) is v['stream']:
                    system.call('close', fd, *([0]*7))
                v.update(fd=-1, owns=False)
                return 0
            if op in ('availableData', 'readDataToEndOfFile', 'readDataOfLength:'):
                stream = system.fds.get(fd)
                require(stream and stream is v.get('stream'), 'invalid NSFileHandle')
                size = a if op.endswith(':') else 16 << 20
                require(size <= 16 << 20, 'NSFileHandle read exceeds limit')
                from libsystem import PipeEnd
                if isinstance(stream, PipeEnd):
                    require(not stream.writer, 'cannot read a pipe writer')
                    require(stream.buffer or stream.peer.closed or not size, 'blocking NSFileHandle read')
                    data = bytes(stream.buffer[:size])
                    del stream.buffer[:size]
                else:
                    data = stream.read(size)
                return self.vm.obj('NSData', data, True)
        if kind == 'NSThread':
            return ns_thread.send(self, p, v, op, a, b, c)
        if kind == 'NSTextField' and op == 'setAlignment:':
            v['alignment'] = a
            return 0
        if kind == 'NSAlert':
            if op == 'addButtonWithTitle:':
                return self._new('NSButton', dict(title=self.string(a)), True)
            if op in ('setMessageText:', 'setInformativeText:'):
                v[op] = self.string(a)
                return 0
            if op == 'setAccessoryView:':
                v['accessory'] = self.vm.handle(a, 'NSTextField').get('text', '') if a else ''
                return 0
            if op == 'setAlertStyle:':
                v['style'] = a
                return 0
            if op == 'runModal':
                # No interactive host dialog. Do not silently confirm requests.
                self.vm.trace.append('NSAlert dismissed (headless)')
                return (1 << 64) - 1001  # NSModalResponseAbort
        if kind == 'NSApplication':
            if op in ('addWindowsItem:title:filename:', 'changeWindowsItem:title:filename:',
                      'removeWindowsItem:'):
                require(a in self.vm.objects and self.objc.inherits(self.vm.objects[a][0], 'NSWindow'),
                        'expected a guest window')
                state = self.vm.objects[a][1]
                if op == 'removeWindowsItem:':
                    state.pop('menuItem', None)
                else:
                    state['menuItem'] = (self.string(b) if b else '', bool(c))
                return 0  # Keep guest menu metadata, no host menu is installed.
            if op == 'preventWindowOrdering':
                # Delivery never implicitly raises a guest window on mouseDown.
                # Explicit orderFront: and makeKeyAndOrderFront: still apply.
                return 0
            if op == 'orderedWindows':
                handles = [self.vm.ref(x, 1) for x in self.window_order
                           if x in self.vm.objects and self.vm.objects[x][1].get('visible')]
                return self.vm.autorelease(self.objc.array_taking_ownership(handles))
            if op == 'windowWithWindowNumber:':
                return next((w for w in self.window_order if w in self.vm.objects
                             and self.vm.objects[w][1]['windowNumber'] == a), 0)
            if op in ('keyWindow', 'mainWindow'):
                return next((ptr for ptr, (k, state, *_) in self.vm.objects.items()
                             if isinstance(state, dict) and state.get(op) and
                             k != 'Class' and self.objc.inherits(k, 'NSWindow')), 0)
            if (op=='nextEventMatchingMask:untilDate:inMode:dequeue:' and self.vm.extension
                    and (not b or self.vm.handle(b, 'NSDate') <= 0)):
                from cf_loop import poll_event
                return poll_event(self.vm, p, a, rest and rest[0] & 1)
            if op == 'sendEvent:' and self.vm.extension:
                from cf_loop import dispatch_event
                return dispatch_event(self.vm, a)
            if op=='setApplicationIconImage:':
                self._set_object(v,'icon',a,'NSImage')
                return 0
            if op=='applicationIconImage':return v.get('icon',0)
            return self._app(p, v, op, a)
        if kind=='NSBitmapImageRep':
            if op==('initWithBitmapDataPlanes:pixelsWide:pixelsHigh:bitsPerSample:samplesPerPixel:'
                    'hasAlpha:isPlanar:colorSpaceName:bytesPerRow:bitsPerPixel:'):
                from unicorn.arm64_const import UC_ARM64_REG_SP
                sp=self.vm.uc.reg_read(UC_ARM64_REG_SP)
                planar,space,stride,bpp=struct.unpack('<B7xQQQ',self.vm.uc.mem_read(sp,32))
                bits,samples,alpha=rest
                if planar:
                    # A custom Cocoa cursor has contiguous, packed one-bit
                    # white and alpha planes. Keep both in guest memory.
                    require(not a and bits==1 and samples==2 and alpha&1 and
                            self.string(space)=='NSDeviceWhiteColorSpace', 'unsupported planar bitmap')
                    minimum=(b+7)//8
                    stride=stride or minimum
                    size=stride*c
                    require(b and c and bpp in (0,1) and minimum<=stride and size<=32<<20,
                            'invalid planar bitmap layout')
                    v.update(bitmapData=self.vm.alloc(2*size),bytesPerRow=stride,bytesPerPlane=size,
                             pixelsWide=b,pixelsHigh=c,bitsPerPixel=1,bitsPerSample=1,
                             samplesPerPixel=2,hasAlpha=1,isPlanar=1,numberOfPlanes=2)
                    return p
                require(bits==8 and samples in (3,4) and
                        bool(alpha&1)==(samples==4) and self.string(space)=='NSDeviceRGBColorSpace',
                        'expected interleaved RGB(A) bitmap')
                stride=stride or b*samples
                require(b and c and bpp in (0,samples*8) and b*samples<=stride and stride*c<=64<<20,
                        'invalid bitmap layout')
                ptr=self.vm.abi.get(a) if a else self.vm.alloc(stride*c)
                v.update(bitmapData=ptr,bytesPerRow=stride,bytesPerPlane=stride*c,
                         pixelsWide=b,pixelsHigh=c,bitsPerPixel=samples*8,bitsPerSample=bits,
                         samplesPerPixel=samples,hasAlpha=alpha&1,isPlanar=0,numberOfPlanes=1)
                return p
            if op=='draw':
                if not self.focus_stack or v.get('isPlanar'):return 0
                dest=self.vm.handle(self.focus_stack[-1],'NSImage')
                if tuple(dest['size'])!=(v['pixelsWide'],v['pixelsHigh']):return 0
                size=v['bytesPerRow']*v['pixelsHigh']
                dest.update(bitmap=bytes(self.vm.uc.mem_read(v['bitmapData'],size)),stride=v['bytesPerRow'])
                return 1
            if op in v:return v[op]
        if kind=='NSImage':
            if op in ('initWithContentsOfFile:', 'initWithContentsOfURL:', 'initWithData:'):
                import io
                system = self.vm.extension
                if op == 'initWithData:':
                    raw = self.vm.handle(a, 'NSData') if a else None
                else:
                    location = self.vm.handle(a, 'NSURL' if op.endswith('URL:') else 'NSString') if a else ''
                    path = posixpath.normpath(posixpath.join(system.cwd, location))
                    item = system.readonly.get(path)
                    raw = item.read_bytes() if item and item.stat().st_size <= 16 << 20 else system.files.get(path)
                if raw and len(raw) <= 16 << 20:
                    try:
                        from PIL import Image
                        with Image.open(io.BytesIO(raw), formats=('PNG', 'JPEG', 'TIFF', 'BMP')) as image:
                            if 0 < image.width * image.height <= 4 << 20:
                                v.update(size=image.size, reps=[], stride=image.width*4,
                                         bitmap=image.convert('RGBA').tobytes())
                                return p
                    except (ImportError, OSError, ValueError, SyntaxError):
                        pass
                self.vm.ref(p, -1)
                return 0
            if op=='setSize:':
                v['size'] = self._doubles(2)
                return 0
            if op=='initWithSize:':
                v.update(size=self._doubles(2),reps=[])
                return p
            if op=='addRepresentation:':
                self.vm.handle(a,'NSBitmapImageRep')
                v['reps'].append(self.vm.ref(a,1))
                return 0
            if op=='size':return self._return_doubles(*v['size'])
            if op=='lockFocus':
                self.focus_stack.append(p)
                return 0
            if op=='unlockFocus':
                require(self.focus_stack.pop()==p,'unbalanced image focus')
                return 0
        if kind=='NSCursor' and op=='initWithImage:hotSpot:':
            point=self._doubles(2)
            if not a:
                self.vm.ref(p, -1)
                return 0
            require(all(math.isfinite(x) for x in point),'invalid cursor hotspot')
            self._set_object(v,'image',a,'NSImage')
            v['hotSpot']=point
            return p
        if kind=='NSCursor' and op=='image':return v.get('image',0)
        if kind=='NSCursor' and op=='hotSpot':return self._return_doubles(*v.get('hotSpot',(0.,0.)))
        if kind=='NSCursor' and op=='set':
            self.vm.ref(p,1)
            self.vm.ref(getattr(self,'current_cursor',0),-1)
            self.current_cursor=p
            return 0
        if kind=='MTLCompileOptions':
            if op == 'setPreprocessorMacros:':
                # Copy the dictionary. The caller can free or mutate its own
                # table before the compiler or an optimization retry runs.
                macros = self._dictionary(self.vm.handle(a, 'NSDictionary'), False) if a else 0
                old = v.get('preprocessorMacros', 0)
                v['preprocessorMacros'] = macros
                if old:
                    self.vm.ref(old, -1)
                return 0
            if op in ('setFastMathEnabled:', 'setLanguageVersion:', 'setPreserveInvariance:'):
                v[op[3].lower()+op[4:-1]]=a
                return 0
            if op == 'preserveInvariance':
                return v.get(op, 0)
            if op in ('fastMathEnabled','languageVersion','preprocessorMacros'):
                return v.get(op,{'fastMathEnabled':1,'languageVersion':getattr(self.vm, 'msl_default', 0x20003),'preprocessorMacros':0}[op])
        if kind=='NSRunningApplication' and op=='activateWithOptions:':
            self.vm.objects[self.application][1]['active']=True
            return 1
        if kind == 'NSValue' and op == 'sizeValue':
            require(isinstance(v, tuple) and len(v) == 2, 'expected NSSize')
            return self._return_doubles(*v)
        if kind=='NSScreen':
            if op == 'deviceDescription':
                return self._dictionary({'NSScreenNumber': self._new('NSNumber', 1, True),
                                         'NSDeviceIsScreen': self.nsstring('YES', True),
                                         'NSDeviceResolution': self._new('NSValue', (72., 72.), True),
                                         'NSDeviceSize': self._new('NSValue', tuple(v['frame'][2:]), True),
                                         'NSDeviceBitsPerSample': self._new('NSNumber', 8, True)}, True)
            if op in ('maximumPotentialExtendedDynamicRangeColorComponentValue',
                      'maximumExtendedDynamicRangeColorComponentValue',
                      'maximumReferenceExtendedDynamicRangeColorComponentValue'):
                return self._return_doubles(1.)  # SDR surface
            if op in ('convertRectToBacking:', 'convertRectFromBacking:'):
                return self._return_doubles(*self._doubles(4))
            if op == 'safeAreaInsets':
                return self._return_doubles(0., 0., 0., 0.)
            if op in ('frame','visibleFrame'):return self._return_doubles(*v['frame'])
            if op=='backingScaleFactor':return self._return_doubles(1.)
            if op=='localizedName':return self.nsstring('Windows primary display',True)
        if kind == 'NSWorkspace':
            if op == 'URLForApplicationWithBundleIdentifier:':
                identifier = getattr(self.vm.extension, 'bundle_info', {}).get('CFBundleIdentifier')
                if not a or self.string(a) != identifier:
                    return 0
                bundle = self.message(self.objc.cls('NSBundle'), 'mainBundle')
                return self.vm.foundation.message(bundle, 'bundleURL', 0, 0, 0)
            if op == 'notificationCenter':
                if 'center' not in v:
                    v['center'] = self._new('NSNotificationCenter', {})
                return v['center']
            if op == 'addObserver:forKeyPath:options:context:':
                key = self.string(b)
                # A static accessibility state. Only change notifications are
                # supported, not initial delivery or arbitrary KVO on guest objects.
                require(key == 'voiceOverEnabled' and not c & ~3 and a in self.vm.objects,
                        'unsupported workspace observation')
                v.setdefault('observations', []).append((a, key, rest[0]))
                return 0
            if op in ('removeObserver:forKeyPath:context:', 'removeObserver:forKeyPath:'):
                key = self.string(b)
                observations = v.get('observations', [])
                match = next((item for item in reversed(observations) if item[:2] == (a, key)
                              and (op == 'removeObserver:forKeyPath:' or item[2] == c)), None)
                require(match, 'missing workspace observer')
                observations.remove(match)
                return 0
            if op in ('isVoiceOverEnabled', 'accessibilityDisplayShouldIncreaseContrast',
                      'accessibilityDisplayShouldReduceMotion',
                      'accessibilityDisplayShouldReduceTransparency', 'accessibilityDisplayShouldInvertColors'):
                return 0
        if kind == 'NSAppleEventManager':
            # Guest-only handlers. No external Apple events or Windows messages.
            if op == 'setEventHandler:andSelector:forEventClass:andEventID:':
                key = (c & 0xffffffff, rest[0] & 0xffffffff)
                require(a and b, 'invalid Apple event handler')
                v[key] = (a, self.objc.selector_name(b))
                return 0
            if op == 'removeEventHandlerForEventClass:andEventID:':
                v.pop((a & 0xffffffff, b & 0xffffffff), None)
                return 0
        if kind in ('NSNotificationCenter', 'NSDistributedNotificationCenter'):
            if op in ('postNotificationName:object:', 'postNotificationName:object:userInfo:'):
                key = self.string(a)
                return self.post_notification(v, key, b, c if op.endswith('userInfo:') else 0)
            if op == 'addObserverForName:object:queue:usingBlock:':
                require(rest[0], 'missing notification observer block')
                key = self.string(a) if a else None

                def register(block):
                    token = self.vm.objc.alloc_instance(self.objc.cls('NSObject'))
                    v.setdefault('blocks', {})[token] = (key, b, c, block)
                    return token

                return self.vm.callbacks.copy_then(rest[0], register)
            if op == 'addObserver:selector:name:object:':
                v.setdefault('observers', []).append((a, b, self.string(c) if c else None, rest[0]))
                return 0
            if op in ('removeObserver:', 'removeObserver:name:object:'):
                key = self.string(b) if op != 'removeObserver:' and b else None
                source = c if op != 'removeObserver:' else 0
                entry = v.get('blocks', {}).get(a)
                if entry and (not key or key == entry[0]) and (not source or source == entry[1]):
                    del v['blocks'][a]
                    self.vm.ref(a, -1)
                    return self.vm.callbacks.call('_Block_release', entry[3], 0, 0, 0)
                v['observers'] = [item for item in v.get('observers', [])
                                  if item[0] != a or (key and item[2] != key) or (source and item[3] != source)]
                return 0
        if kind == 'NSEvent':
            if op in ('pressure', 'rotation', 'tangentialPressure'):
                return self._return_float(v.get(op, 0.))
            if op == 'tilt':
                return self._return_doubles(0., 0.)
            if op in ('pointingDeviceType', 'uniqueID'):
                return 0  # Standard mouse, no tablet or pen identity.
            if op == 'timestamp' and 'timestamp' in v:
                return self._return_doubles(v['timestamp'])
            if op in ('window', 'windowNumber'):
                window = v.get('window', 0)
                if op == 'windowNumber':
                    if 'windowNumber' in v:
                        return v['windowNumber']
                    if window in self.vm.objects:
                        kind, state, _ = self.vm.objects[window]
                        if self.objc.inherits(kind, 'NSWindow'):
                            return state['windowNumber']
                    return 0
                return window if window in self.vm.objects else 0
            if op == 'type' and 'type' in v:
                return v['type']
            if op == 'locationInWindow' and 'locationInWindow' in v:
                return self._return_doubles(*v['locationInWindow'])
            if op in ('keyCode', 'modifierFlags', 'buttonNumber', 'clickCount', 'isARepeat',
                      'subtype', 'phase', 'momentumPhase', 'isDirectionInvertedFromDevice'):
                return int(v.get(op, 1 if op == 'clickCount' else 0))
            if op in ('characters', 'charactersIgnoringModifiers'):
                text = v.get(op, '\x1b' if v.get('keyCode') == 53 else None)
                return self.nsstring(text, True) if text is not None else 0
            if op == 'hasPreciseScrollingDeltas':return int(v.get(op,False))
            if op in ('deltaX', 'deltaY', 'scrollingDeltaX', 'scrollingDeltaY'):
                return self._return_doubles(v.get(op, 0.))
        if kind == 'NSRegularExpression':
            return self._regex(p, v, op, a, b, c, rest)
        if kind == 'NSTextCheckingResult':
            if op == 'numberOfRanges':
                return len(v)
            if op in ('range', 'rangeAtIndex:'):
                i = 0 if op == 'range' else a
                require(0 <= i < len(v), 'invalid NSTextCheckingResult capture index')
                return self.vm.abi.pair(*v[i])
        if kind == 'NSMenu':
            if op in ('initWithTitle:', 'setTitle:'):
                v['title'] = self.string(a)
                return p if op.startswith('init') else 0
            if op == 'title':
                return self.nsstring(v['title'], True)
            if op in ('setAutoenablesItems:', 'setDelegate:'):
                if op == 'setDelegate:':
                    require(not a or a in self.vm.objects, 'invalid menu delegate')
                    v['delegate'] = a
                else:
                    v['autoenablesItems'] = int(bool(a))
                return 0
            if op == 'autoenablesItems':
                return v.get(op, 1)
            if op == 'delegate':
                return v.get(op, 0) if v.get(op) in self.vm.objects else 0
            if op == 'update':
                # Headless menus still request fresh entries from their live delegate.
                delegate = v.get('delegate', 0)
                if delegate in self.vm.objects:
                    selector = 'menuNeedsUpdate:'
                    method = self.objc.resolve(delegate, selector)
                    if method:
                        return self.vm.branch(method, delegate, self.objc.sel(selector), p)
                return 0
            if op == 'setSubmenu:forItem:':
                require(self._owners.get(b) == p, 'item does not belong to this menu')
                self._set_object(self.vm.handle(b, 'NSMenuItem'), 'submenu', a, 'NSMenu')
                return 0
            if op == 'itemArray':
                return self.vm.autorelease(self.objc.array_taking_ownership(
                    [self.vm.ref(item, 1) for item in v['items']]))
            if op in ('itemWithTitle:', 'itemWithTag:'):
                title = self.string(a) if op == 'itemWithTitle:' else None
                for item in v['items']:
                    state = self.vm.handle(item, 'NSMenuItem')
                    if (state['title'] == title if title is not None else state.get('tag', 0) == a):
                        return item
                return 0
            if op in ('addItem:', 'insertItem:atIndex:'):
                self._attach(p, a, b if op.startswith('insert') else None)
                return 0
            if op == 'addItemWithTitle:action:keyEquivalent:':
                item = self._menu_item(self._new('NSMenuItem'), a, b, c)
                self._attach(p, item)
                self.vm.ref(item, -1)
                return item
            if op == 'removeAllItems':
                items, v['items'] = v['items'], []
                self.detach_items(p, items)
                return 0
            if op in ('removeItemAtIndex:', 'removeItem:'):
                if op == 'removeItem:':
                    require(a in v['items'], 'unknown NSMenu item')
                    a = v['items'].index(a)
                require(0 <= a < len(v['items']), 'invalid NSMenu index')
                self.detach_items(p, [v['items'].pop(a)])
                return 0
            if op == 'numberOfItems':
                return len(v['items'])
            if op == 'itemAtIndex:':
                require(0 <= a < len(v['items']), 'invalid NSMenu index')
                return v['items'][a]
        if kind == 'NSMenuItem':
            if op in ('setKeyEquivalentModifierMask:', 'setEnabled:', 'setHidden:', 'setTag:', 'setState:'):
                v[op[3].lower()+op[4:-1]] = a
                return 0
            if op in ('setTitle:', 'setKeyEquivalent:'):
                v[op[3].lower()+op[4:-1]] = self.string(a)
                return 0
            if op in ('keyEquivalentModifierMask', 'tag', 'state'):
                return v.get(op, 1 << 20 if op == 'keyEquivalentModifierMask' else 0)
            if op in ('isHidden', 'isEnabled'):
                return v.get(op[2].lower()+op[3:], int(op == 'isEnabled'))
            if op == 'hasSubmenu':
                return int(bool(v.get('submenu')))
            if op == 'setAction:':
                v['action'] = a
                return 0
            if op == 'setImage:':
                self._set_object(v, 'image', a, 'NSImage')
                return 0
            if op in ('image', 'target'):
                return v.get(op, 0)
            if op=='setTarget:':
                v['target']=a
                return 0
            if op == 'initWithTitle:action:keyEquivalent:':
                return self._menu_item(p, a, b, c)
            if op == 'setSubmenu:':
                self._set_object(v, 'submenu', a, 'NSMenu')
                return 0
            if op in ('title', 'keyEquivalent'):
                return self.nsstring(v[op], True)
            if op in ('action', 'submenu'):
                return v[op]
            if op == 'isSeparatorItem':
                return int(v['separator'])
        if kind == 'NSNotification':
            if op == 'name':
                return self.nsstring(v['name'], True)
            if op in ('object', 'userInfo'):
                return v[op]
        if kind == 'NSProcessInfo':
            if op in ('disableSuddenTermination', 'enableSuddenTermination'):
                delta = 1 if op == 'disableSuddenTermination' else -1
                v['suddenTerminationLocks'] = max(0, v.get('suddenTerminationLocks', 0) + delta)
                return 0
            if op == 'systemUptime':
                import time
                return self._return_doubles(time.monotonic())
            if op == 'beginActivityWithOptions:reason:':
                # A process-local token. No Windows sleep or power settings.
                reason = self.string(b)
                token = self.vm.objc.alloc_instance(self.objc.cls('NSObject'))
                self.vm.objects[token][1] = dict(activity=a, reason=reason)
                return self.vm.autorelease(token)
            if op == 'endActivity:':
                token = self.vm.handle(a, 'NSObject')
                require(isinstance(token, dict) and 'activity' in token, 'invalid activity token')
                token.pop('activity')
                return 0
            if op == 'thermalState' and self.vm.extension:
                return 0  # No thermal notifications in user mode.
            if op == 'isOperatingSystemAtLeastVersion:' and self.vm.extension:
                return int(self.vm.extension.macos_version >= struct.unpack('<3q', self.vm.uc.mem_read(a, 24)))
            if op == 'operatingSystemVersionString' and self.vm.extension:
                version = '%d.%d' % self.vm.extension.macos_version[:2]
                return self.nsstring(f'Version {version} (Congeal on Windows x64)', True)
            if op == 'operatingSystemVersion' and self.vm.extension:
                from unicorn.arm64_const import UC_ARM64_REG_X8
                self.vm.abi.put(self.vm.uc.reg_read(UC_ARM64_REG_X8), '3q', *self.vm.extension.macos_version)
                return 0
            if op == 'physicalMemory' and self.vm.extension:
                return self.vm.heap_limit
            if op in ('processorCount', 'activeProcessorCount') and self.vm.extension:
                return self.vm.extension.guest_cpus
            if getattr(self.vm.extension, 'process_files', False):
                if op == 'arguments':
                    items = (self.nsstring(arg) for arg in self.vm.argv)
                    return self.vm.autorelease(self.objc.array_taking_ownership(items))
                if op == 'environment':
                    return self._new('NSDictionary', self.vm.extension.env.copy(), True)
                if op == 'processIdentifier':
                    return self.vm.extension.pid
                if op == 'processName':
                    return self.nsstring(self.vm.extension.executable.rsplit('/', 1)[-1], True)
            if op == 'environment':
                return self._new('NSDictionary', self.env.copy(), True)
            if op == 'processName':
                argv=getattr(self.vm,'argv',())
                return self.nsstring(argv[0].rsplit('/',1)[-1] if argv else 'Pebble',True)
        if kind == 'NSLocale':
            codes = {'languageCode': 'en', 'countryCode': 'US', 'regionCode': 'US',
                     'localeIdentifier': 'en_US', 'decimalSeparator': '.', 'groupingSeparator': ','}
            if op in codes:
                return self.nsstring(codes[op], True)
            if op in ('scriptCode', 'variantCode'):
                return 0
        if kind == 'NSString':
            if op == 'componentsSeparatedByString:':
                separator = self.string(a)
                require(not separator or v.count(separator) < 65536, 'too many string components')
                items = [self.nsstring(part) for part in (v.split(separator) if separator else [v])]
                return self.vm.autorelease(self.objc.array_taking_ownership(items))
            if op in ('intValue', 'integerValue', 'longLongValue'):
                digits = re.match(r'\s*([+-]?[0-9]+)', v)
                if not digits:
                    return 0
                number = digits[1]
                limit = 1 << (31 if op == 'intValue' else 63)
                magnitude = number.lstrip('+-0')
                value = int(magnitude[:20] or '0') * (-1 if number.startswith('-') else 1)
                return max(-limit, min(limit - 1, value))
            if op == 'stringByReplacingOccurrencesOfString:withString:':
                old, new = self.string(a), self.string(b)
                require(len(v) + v.count(old)*max(0, len(new)-len(old)) <= 4 << 20, 'oversized string replacement')
                return self.nsstring(v.replace(old, new) if old else v, True)
            if op == 'stringByAppendingPathComponent:':
                part = self.string(a)
                return self.nsstring(posixpath.join(v, part.lstrip('/') if v else part), True)
            if op == 'stringByDeletingLastPathComponent':
                return self.nsstring(posixpath.dirname(v.rstrip('/') or v), True)
            if op == 'lastPathComponent':
                return self.nsstring(posixpath.basename(v.rstrip('/')) or ('/' if v else ''), True)
            if op == 'pathExtension':
                return self.nsstring(posixpath.splitext(v)[1][1:], True)
            if op == 'stringByDeletingPathExtension':
                return self.nsstring(posixpath.splitext(v)[0], True)
            if op in ('precomposedStringWithCanonicalMapping', 'decomposedStringWithCanonicalMapping',
                      'precomposedStringWithCompatibilityMapping', 'decomposedStringWithCompatibilityMapping'):
                import unicodedata
                form = 'NF' + ('K' if 'Compatibility' in op else '') + ('C' if op.startswith('pre') else 'D')
                text = unicodedata.normalize(form, v)
                require(len(text) <= 4 << 20, 'oversized normalized string')
                return self.nsstring(text, True)
            if op in ('lowercaseString', 'uppercaseString'):
                return self.nsstring(v.lower() if op == 'lowercaseString' else v.upper(), True)
            if op in ('hasPrefix:', 'hasSuffix:'):
                part = self.string(a)
                return int(bool(part) and (v.startswith(part) if op == 'hasPrefix:' else v.endswith(part)))
            if op == 'substringFromIndex:':
                return self.nsstring(_nsrange(v, a, len(v.encode('utf-16le'))//2 - a), True)
            if op == 'substringToIndex:':
                return self.nsstring(_nsrange(v, 0, a), True)
            if op == 'substringWithRange:':
                return self.nsstring(_nsrange(v, a, b), True)
            if op == 'getCString:maxLength:encoding:':
                encoding = STRING_ENCODINGS.get(c)
                if not a or not b or not encoding:
                    return 0
                try:
                    data = v.encode(encoding)
                except UnicodeError:
                    return 0
                if len(data) >= b:
                    return 0
                self.vm.uc.mem_write(a, data+bytes(1))
                return 1
            if op == 'dataUsingEncoding:':
                encoding = STRING_ENCODINGS.get(a & 0xffffffff)
                require(encoding, 'unsupported NSString encoding')
                try:
                    raw = v.encode(encoding)
                except UnicodeEncodeError:
                    return 0
                return self.vm.obj('NSData', raw, True)
            if op == 'initWithCharacters:length:':
                return self.message(p, 'initWithBytes:length:encoding:', a, b*2, 0x94000100)
            if op == 'initWithBytes:length:encoding:' or (
                    op == 'initWithBytesNoCopy:length:encoding:freeWhenDone:' and not (rest[0] & 255)):
                encoding = STRING_ENCODINGS.get(c & 0xffffffff)
                require(encoding and b <= 32 << 20 and (a or not b), 'invalid NSString input')
                try:
                    data = bytes(self.vm.uc.mem_read(a, b)) if b else b''
                    self.vm.objects[p][1] = data.decode(encoding, 'strict')
                except UnicodeDecodeError:
                    self.vm.ref(p, -1)
                    return 0
                return p
            if op == 'initWithCString:encoding:':
                encoding = {1: 'ascii', 4: 'utf-8', 5: 'latin-1', 30: 'mac-roman'}.get(b)
                require(a and encoding, 'invalid NSString C string')
                try:
                    self.vm.objects[p][1] = self.vm.cstring(a).decode(encoding)
                except UnicodeDecodeError:
                    self.vm.ref(p, -1)
                    return 0
                return p
            if op == 'initWithString:':
                self.vm.objects[p][1] = self.string(a)
                return p
            if op == 'initWithUTF8String:':
                self.vm.objects[p][1] = self.vm.text(a,4<<20)
                return p
            if op == 'length':
                return len(v.encode('utf-16le')) // 2
            if op == 'characterAtIndex:':
                # NSString indexes UTF-16 code units even on a 64-bit guest.
                data = v.encode('utf-16le')
                require(0 <= a < len(data)//2, 'character index out of range')
                return int.from_bytes(data[2*a:2*a+2], 'little')
            if op in ('rangeOfString:', 'rangeOfString:options:'):
                flags = 0 if op == 'rangeOfString:' else b
                require(not flags & ~15, 'unsupported string search options')
                needle = self.string(a)
                if not needle:
                    return self.vm.abi.pair(NS_NOT_FOUND, 0)
                if flags & 1:
                    require(v.isascii() and needle.isascii(), 'non-ASCII case-insensitive search')
                    needle, subject = needle.lower(), v.lower()
                else:
                    subject = v
                index = subject.rfind(needle) if flags & 4 else subject.find(needle)
                if index < 0 or (flags & 8 and index != (len(v)-len(needle) if flags & 4 else 0)):
                    return self.vm.abi.pair(NS_NOT_FOUND, 0)
                return self.vm.abi.pair(len(v[:index].encode('utf-16le'))//2, len(needle.encode('utf-16le'))//2)
            if op in ('UTF8String', 'fileSystemRepresentation', 'cStringUsingEncoding:'):
                codec = ({1: 'ascii', 4: 'utf-8', 5: 'latin-1', 30: 'mac-roman'}.get(a)
                         if op == 'cStringUsingEncoding:' else 'utf-8')
                if not codec:
                    return 0
                try:
                    return self.vm.bytes(v.encode(codec) + b'\0')
                except UnicodeEncodeError:
                    return 0
            if op in ('isEqualToString:', 'isEqual:'):
                return int(self.vm.objects.get(a, [None, None])[:2] == ['NSString', v])
            if op in ('copy', 'copyWithZone:'):
                return self.vm.ref(p, 1)
        if kind in ('NSSet', 'NSMutableSet'):
            if op == 'initWithCapacity:':
                return p
            if op == 'allObjects':
                return self.vm.autorelease(self.objc.array_taking_ownership(
                    [self.vm.ref(item, 1) for item in v]))
            if op in ('member:', 'containsObject:', 'addObject:', 'removeObject:', 'removeAllObjects'):
                def key(obj):
                    item = self.vm.objects.get(obj)
                    return tuple(item[:2]) if item and item[0] in ('NSString','NSNumber') else obj
                found = 0 if op=='removeAllObjects' else next(
                    (item for item in v if key(item) == key(a)), 0)
                if op == 'member:':
                    return found
                if op == 'containsObject:':
                    return int(bool(found))
                require(kind == 'NSMutableSet', 'mutation of immutable set')
                if op == 'addObject:' and not found:
                    require(a and len(v)<65536, 'invalid set insert')
                    v.append(self.vm.ref(a, 1))
                elif op == 'removeObject:' and found:
                    v.remove(found)
                    self.vm.ref(found, -1)
                elif op == 'removeAllObjects':
                    while v:
                        self.vm.ref(v.pop(), -1)
                self.objc.owned_arrays[p] = v
                return 0
        if kind in ('NSMutableDictionary', 'NSMutableArray') and op == 'initWithCapacity:':
            return p
        if kind == 'NSMutableDictionary':
            if op in ('setObject:forKey:', 'setObject:forKeyedSubscript:', 'removeObjectForKey:'):
                key = self.string(a if op == 'removeObjectForKey:' else b)
                item = 0 if op == 'removeObjectForKey:' else a
                require(item or op != 'setObject:forKey:', 'nil dictionary value')
                if item:
                    require(key in v or len(v) < 65536, 'dictionary entry limit')
                    self.vm.ref(item, 1)
                old = v.pop(key, 0)
                if item:
                    v[key] = item
                if old:
                    self.vm.ref(old, -1)
                self.objc.owned_arrays[p] = v.values()
                return 0
            if op == 'removeAllObjects':
                while v:
                    self.vm.ref(v.popitem()[1], -1)
                return 0
            if op in ('copy', 'copyWithZone:'):
                return self._dictionary(v, False)
            kind = 'NSDictionary'
        if kind == 'NSMutableArray':
            if op in ('addObject:', 'setObject:atIndexedSubscript:', 'insertObject:atIndex:'):
                index = len(v) if op == 'addObject:' else b
                require(a and 0 <= index <= len(v) and index < 65536, 'invalid mutable array index')
                if index < len(v) and op == 'setObject:atIndexedSubscript:':
                    old, v[index] = v[index], self.vm.ref(a, 1)
                    self.vm.ref(old, -1)
                else:
                    require(len(v) < 65536, 'oversized mutable array')
                    v.insert(index, self.vm.ref(a, 1))
                self.objc.owned_arrays[p] = v
                return 0
            if op in ('removeObject:', 'removeAllObjects'):
                for i in reversed(range(len(v))):
                    if op == 'removeAllObjects' or a == v[i]:
                        self.vm.ref(v.pop(i), -1)
                return 0
            kind = 'NSArray'
        if kind == 'NSDictionary' and op == 'keyEnumerator':
            require(all(isinstance(key, str) for key in v), 'non-string dictionary enumeration')
            return self._new('NSEnumerator', iter(tuple(v)), True)
        if kind == 'NSEnumerator' and op == 'nextObject':
            key = next(v, None)
            return self.nsstring(key, True) if key is not None else 0
        if kind in ('NSDictionary', 'NSArray', 'NSSet', 'NSMutableSet') and op == 'count':
            return len(v)
        if kind in ('NSArray', 'NSDictionary', 'NSSet', 'NSMutableSet') and op=='countByEnumeratingWithState:objects:count:':
            start=self.vm.abi.get(a)
            n=min(c,max(0,len(v)-start))
            if n:
                items=(v[start:start+n] if kind!='NSDictionary' else
                       [self.nsstring(k, True) for k in list(v)[start:start+n]])
                self.vm.abi.put(b,str(n)+'Q',*items)
                self.vm.abi.put(a,'QQQ',start+n,b,a+24)
            return n
        if kind == 'NSDictionary' and op in ('objectForKey:', 'objectForKeyedSubscript:'):
            key = self.string(a)
            if key in v and isinstance(v[key], int) and v[key] in self.vm.objects:
                return v[key]
            return self.nsstring(v[key], True) if key in v else 0
        if kind == 'NSArray' and op == 'sortedArrayUsingComparator:' and len(v) <= 1:
            # There is no pair to compare in a single-device list.
            return self.vm.autorelease(self.objc.array_taking_ownership([self.vm.ref(x, 1) for x in v]))
        if kind == 'NSArray' and op in ('containsObject:', 'indexOfObject:', 'indexOfObjectIdenticalTo:'):
            def matches(item):
                if item == a:
                    return True
                if op == 'indexOfObjectIdenticalTo:':
                    return False
                left, right = self.vm.objects.get(item), self.vm.objects.get(a)
                return left and right and left[0] in ('NSString', 'NSNumber', 'NSURL') and left[:2] == right[:2]
            found = next((i for i, item in enumerate(v) if matches(item)), NS_NOT_FOUND)
            return int(found != NS_NOT_FOUND) if op == 'containsObject:' else found
        if kind == 'NSArray' and op == 'componentsJoinedByString:':
            separator = self.string(a)
            parts = [self.string(item) for item in v]
            require(sum(map(len, parts)) + len(separator)*max(0, len(parts)-1) <= 4 << 20,
                    'oversized string join')
            return self.nsstring(separator.join(parts), True)
        if kind == 'NSArray' and op in ('firstObject', 'lastObject'):
            return v[0 if op == 'firstObject' else -1] if v else 0
        if kind == 'NSArray' and op in ('objectAtIndex:', 'objectAtIndexedSubscript:'):
            require(0 <= a < len(v), 'invalid NSArray index')
            return v[a]
        if kind == 'NSLock' and op in ('lock', 'tryLock', 'unlock'):
            guard = v['guard']
            scheduler = getattr(self.vm.extension, 'threads', None)
            if scheduler:
                result = scheduler.foundation_lock(p, guard, op)
                if gate := getattr(self.vm, 'native_gate', None):
                    gate.capture_host(p, op, kind, v)
                return result
            if op == 'unlock':
                require(guard.owner, 'unbalanced unlock')
                guard.owner = 0
                return 0
            if op == 'tryLock' and guard.owner:
                return 0
            require(not guard.owner, 'recursive NSLock acquisition')
            guard.owner = 1
            return int(op == 'tryLock')
        if kind == 'NSNumber':
            if op == 'objCType':
                if not hasattr(self, 'number_types'):
                    self.number_types = {}
                enc = 'c' if type(v) is bool else 'd' if isinstance(v, float) else 'i' if -(1<<31) <= v < 1<<31 else 'q'
                if enc not in self.number_types:
                    self.number_types[enc] = self.vm.bytes(enc.encode() + bytes(1))
                return self.number_types[enc]
            if op=='floatValue':return self._return_float(float(v))
            if op=='doubleValue':return self._return_doubles(float(v))
            if op in ('integerValue','longLongValue','intValue','longValue'):return int(v)
            if op in ('unsignedIntegerValue', 'unsignedLongValue', 'unsignedLongLongValue'):
                return int(v) & ((1 << 64)-1)
            if op in ('unsignedIntValue', 'unsignedShortValue', 'unsignedCharValue'):
                return int(v) & {'unsignedIntValue': 0xffffffff, 'unsignedShortValue': 0xffff,
                                 'unsignedCharValue': 0xff}[op]
            if op=='boolValue':return int(bool(v))
        if kind == 'NSDateFormatter':
            if op in ('setDateStyle:', 'setTimeStyle:'):
                require(a in (0,1), 'only noStyle and short style are implemented')
                v['dateStyle' if op == 'setDateStyle:' else 'timeStyle'] = a
                return 0
            if op in ('dateStyle', 'timeStyle'):
                return v[op]
            if op == 'stringFromDate:':
                seconds = self.vm.handle(a, 'NSDate')
                date = (datetime(2001, 1, 1, tzinfo=timezone.utc) +
                        timedelta(seconds=seconds)).astimezone()
                # Mirror short date / time using the Windows process locale.
                parts = []
                if v['dateStyle']:
                    parts.append(date.strftime('%x'))
                if v['timeStyle']:
                    parts.append(date.strftime('%H:%M'))
                return self.nsstring(' '.join(parts), True)
        if kind == 'NSTimer':
            if op == 'invalidate':
                cf_loop.invalidate(self.vm, p, v)
                return 0
            if op == 'isValid':
                return int(v['valid'])
            if op == 'userInfo':
                return v['info']
            if op == 'timeInterval':
                return self._return_doubles(v['interval'])
        if kind == 'NSRunLoop' and op == 'getCFRunLoop':
            return p
        if kind == 'NSRunLoop' and op == 'run':
            return cf_loop.run(self.vm, p)
        if kind == 'NSRunLoop' and op == 'addTimer:forMode:':
            cf_loop.add_timer(self.vm, p, a, self.string(b))
            return 0
        if kind == 'AVAudioEngine':
            if op == 'isRunning':
                return int(v['running'])
            if op == 'attachNode:':
                require(a in self.vm.objects and a not in v['attached'], 'invalid audio node')
                v['attached'].add(self.vm.ref(a, 1))
                return 0
        if kind == 'NSColor' and op == 'CGColor':
            return p
        if kind == 'NSWindow':
            if op in ('convertRectToBacking:', 'convertRectFromBacking:'):
                return self._return_doubles(*self._doubles(4))
            if op in ('convertPointToBacking:', 'convertPointFromBacking:',
                      'convertSizeToBacking:', 'convertSizeFromBacking:'):
                return self._return_doubles(*self._doubles(2))
        if kind in ('NSView', 'NSWindow', 'NSApplication', 'NSMenu', 'NSMenuItem') and op == 'isEqual:':
            return int(a == p)
        if kind in ('NSView', 'NSWindow') and op in (
                'mouseMoved:', 'mouseDown:', 'mouseUp:', 'mouseDragged:', 'rightMouseDown:',
                'rightMouseUp:', 'rightMouseDragged:', 'otherMouseDown:', 'otherMouseUp:',
                'otherMouseDragged:', 'scrollWheel:', 'flagsChanged:'):
            # A content view may pass the same event up to its owning window.
            # Dispatch has already tried guest implementations on that receiver.
            self.vm.handle(a, 'NSEvent')
            return 0
        if kind in ('NSView', 'NSWindow') and op == 'inLiveResize':
            return 0
        if kind in ('NSView', 'NSWindow') and op in ('registerForDraggedTypes:', 'unregisterDraggedTypes'):
            v['dragTypes'] = tuple(self.string(x) for x in self.vm.handle(a, 'NSArray')) if op.endswith(':') else ()
            return 0
        if kind == 'NSAppearance' and op == 'name':
            return self.nsstring(v, True)
        if kind == 'NSWindow':
            if op == 'windowNumber':
                return v['windowNumber']
            if op == 'setRepresentedFilename:':
                v['representedFilename'] = self.string(a) if a else ''
                return 0
            if op == 'representedFilename':
                return self.nsstring(v.get(op, ''), True)
            if op == 'setDocumentEdited:':
                v['documentEdited'] = bool(a)
                return 0
            if op == 'isDocumentEdited':
                return int(v.get('documentEdited', False))
            if op == 'setAppearance:':
                if a:
                    self.vm.handle(a, 'NSAppearance')
                self._set_object(v, 'appearance', a)
                return 0
            if op == 'appearance':
                return v.get('appearance', 0)
            if op in ('frameRectForContentRect:', 'contentRectForFrameRect:'):
                # The virtual NSWindow has no non-client chrome.
                return self._return_doubles(*self._doubles(4))
            if op in ('convertRectToScreen:', 'convertRectFromScreen:'):
                x, y, w, h = self._doubles(4)
                ox, oy = v['frame'][:2]
                sign = 1 if op == 'convertRectToScreen:' else -1
                return self._return_doubles(x+ox*sign, y+oy*sign, w, h)
            if op in ('setFrameTopLeftPoint:', 'setFrameOrigin:'):
                x, y = self._doubles(2)
                w, h = v['frame'][2:]
                v['frame'] = (x, y-h if op == 'setFrameTopLeftPoint:' else y, w, h)
                return 0
            if op in ('setMinSize:', 'setMaxSize:', 'minSize', 'maxSize'):
                # A guest window has no borders or non-client chrome.
                op = {'setMinSize:': 'setContentMinSize:', 'setMaxSize:': 'setContentMaxSize:',
                      'minSize': 'contentMinSize', 'maxSize': 'contentMaxSize'}[op]
            if op in ('setAspectRatio:', 'setContentAspectRatio:', 'setResizeIncrements:',
                      'setContentResizeIncrements:'):
                size = tuple(self._doubles(2))
                require(all(map(math.isfinite, size)) and min(size) >= 0, 'invalid window sizing')
                v['aspectRatio' if 'AspectRatio' in op else 'resizeIncrements'] = size
                return 0
            if op in ('aspectRatio', 'contentAspectRatio'):
                return self._return_doubles(*v.get('aspectRatio', (0., 0.)))
            if op in ('resizeIncrements', 'contentResizeIncrements'):
                return self._return_doubles(*v.get('resizeIncrements', (1., 1.)))
            if op in ('setContentMaxSize:', 'setContentMinSize:'):
                size = tuple(self._doubles(2))
                require(all(map(math.isfinite, size)) and min(size) >= 0, 'invalid content size limit')
                v[op[3].lower()+op[4:-1]] = size
                return 0
            if op in ('contentMaxSize', 'contentMinSize'):
                default = (0., 0.) if op == 'contentMinSize' else (3.402823466e38,)*2
                return self._return_doubles(*v.get(op, default))
            if op in ('setFrame:display:', 'setFrame:display:animate:', 'setContentSize:'):
                frame = tuple(self._doubles(4)) if op.startswith('setFrame:') else (*v['frame'][:2], *self._doubles(2))
                require(all(map(math.isfinite, frame)) and min(frame[2:]) > 0, 'invalid window frame')
                v['frame'] = frame
                view = self.vm.objects.get(v.get('contentView', 0))
                if view and isinstance(view[1], dict):
                    view[1]['frame'] = (0., 0., *frame[2:])
                return 0
            if op == 'setColorSpace:':
                self._set_object(v, 'colorSpace', a, 'NSColorSpace')
                return 0
            if op == 'colorSpace':
                return v.get(op, 0)
            if op=='setBackgroundColor:':
                self._set_object(v,'backgroundColor',a,'NSColor')
                return 0
            if op == 'initWithContentRect:styleMask:backing:defer:':
                frame = self._doubles(4)
                require(all(map(math.isfinite, frame)) and min(frame[2:]) > 0, 'invalid window rectangle')
                v.update(frame=tuple(frame), styleMask=a, backingType=b,
                         deferred=bool(c), alphaValue=1.0)
                return p
            if op in ('setReleasedWhenClosed:','setRestorable:','setOpaque:','setHasShadow:',
                      'setLevel:', 'setIgnoresMouseEvents:', 'setOneShot:', 'setStyleMask:', 'setTabbingMode:',
                      'setHidesOnDeactivate:', 'setCanHide:', 'setMovable:', 'setSharingType:',
                      'setTitlebarAppearsTransparent:', 'setTitleVisibility:',
                      'setExcludedFromWindowsMenu:', 'setAnimationBehavior:', 'setMovableByWindowBackground:'):
                v[op[3].lower()+op[4:-1]]=a
                return 0
            if op in ('makeKeyAndOrderFront:','orderFront:','makeKeyWindow'):
                self._order_window(p, True, key=op!='orderFront:')
                if kind!=self.vm.objects[p][0] or self.vm.extension:return 0
            if op == 'orderFrontRegardless':
                self._order_window(p, True)
                return 0
            if op=='orderBack:':
                self._order_window(p, True, front=False)
                return 0
            if op=='isVisible':return int(v.get('visible',False))
            if op in ('orderOut:','close') and self.vm.extension:
                self._order_window(p, False)
                return 0
            if op=='attachedSheet':return v.get('attachedSheet',0)
            if op in ('ignoresMouseEvents', 'level', 'hasShadow', 'oneShot', 'tabbingMode',
                      'hidesOnDeactivate', 'canHide', 'sharingType', 'animationBehavior'):
                return v.get(op, int(op in ('canHide', 'hasShadow', 'sharingType')))
            if op in ('isMovable', 'isExcludedFromWindowsMenu', 'isMovableByWindowBackground'):
                return v.get(op[2].lower()+op[3:], int(op == 'isMovable'))
            if op in ('performMiniaturize:', 'miniaturize:', 'deminiaturize:'):
                v['miniaturized'] = op != 'deminiaturize:'
                self._order_window(p, not v['miniaturized'])
                return 0
            if op == 'orderWindow:relativeTo:':
                self._order_window(p, a != 0, front=a == 1)
                return 0
            if op == 'windowTitlebarLayoutDirection':
                return 0
            if op == 'standardWindowButton:':
                return 0  # No title bar buttons on an offscreen surface.
            if op in ('isOpaque', 'isReleasedWhenClosed', 'isRestorable'):
                return v.get(op[2].lower()+op[3:], 1)
            if op in ('disableSnapshotRestoration', 'enableSnapshotRestoration'):
                v['snapshotRestoration'] = op.startswith('enable')
                return 0
            if op == 'isOnActiveSpace':
                return 1  # The guest has one virtual desktop.
            if op in ('canBecomeKeyWindow', 'canBecomeMainWindow'):
                return int(bool(v.get('styleMask', 0) & 9))
            if op == 'makeMainWindow':
                for other in self.window_order:
                    if other in self.vm.objects:
                        self.vm.objects[other][1]['mainWindow'] = other == p
                return 0
            if op == 'isMainWindow':
                return int(v.get('mainWindow', False))
            if op == 'occlusionState':
                return 2 if v.get('visible') and not v.get('miniaturized') else 0
            if op=='isZoomed':return int(v.get('zoomed', False))
            if op=='isMiniaturized':return int(v.get('miniaturized', False))
            if op=='isKeyWindow':return int(v.get('keyWindow',False))
            if op=='mouseLocationOutsideOfEventStream' and self.vm.extension:
                return self._return_doubles(*v.get('mouse',(-1.,-1.)))
            if op=='screen':return self._class(self.objc.cls('NSScreen'),'NSScreen','mainScreen')
            if op=='center' and self.vm.extension:
                screen=self._class(self.objc.cls('NSScreen'),'NSScreen','mainScreen')
                _,_,w,h=self.vm.handle(screen,'NSScreen')['frame']
                _,_,width,height=v['frame']
                v['frame']=((w-width)/2,(h-height)/2,width,height)
                return 0
            if op == 'setAlphaValue:':
                alpha = self._doubles(1)[0]
                require(math.isfinite(alpha), 'invalid window alpha')
                v['alphaValue'] = min(1., max(0., alpha))
                return 0
            if op == 'alphaValue':
                return self._return_doubles(v['alphaValue'])
            if op == 'backingScaleFactor':
                # Host coordinates have already been mapped to guest pixels.
                return self._return_doubles(1.)
            if op == 'frame':
                return self._return_doubles(*v['frame'])
            if op in ('styleMask', 'backingType'):
                return v[op]
            if op == 'toggleFullScreen:':
                # The diagnostic HWND stays windowed. Leave styleMask and
                # alpha untouched so Pebble itself retries and reveals the
                # window. No windowDidEnterFullScreen notification is sent.
                require('styleMask' in v, 'fullscreen request before NSWindow initialization')
                if v['styleMask'] & (1 << 14):
                    raise NotImplementedError('cannot transition an existing fullscreen window')
                v['fullscreenRequests'] = v.get('fullscreenRequests', 0) + 1
                if v['fullscreenRequests'] == 1:
                    self.vm.trace.append('NSWindow fullscreen unavailable, staying windowed')
                return 0
            if op == 'setTitle:':
                v['title'] = self.string(a)
                if self.vm.extension and v['title'] not in self.window_titles and len(self.window_titles)<32:
                    self.window_titles.append(v['title'])
                return 0
            if op == 'title':
                return self.nsstring(v['title'], True)
            if op in ('setDelegate:', 'setAcceptsMouseMovedEvents:', 'setCollectionBehavior:'):
                v[op[3].lower()+op[4:-1]] = a
                return 0
            if op == 'setContentView:':
                old = self.vm.objects.get(v.get('contentView', 0))
                new = self.vm.objects.get(a)
                self._set_object(v, 'contentView', a)
                if old and isinstance(old[1], dict):
                    old[1].pop('window', None)
                if new and isinstance(new[1], dict):
                    new[1]['window'] = p
                    if 'frame' in v and self.vm.extension:
                        new[1]['frame']=(0.,0.,*v['frame'][2:])
                return 0
            if op == 'invalidateCursorRectsForView:':
                require(a in self.vm.objects and self.objc.inherits(self.vm.objects[a][0], 'NSView'),
                        'invalid cursor view')
                self.vm.objects[a][1].pop('cursorRects', None)
                return 0
            if op == 'setInitialFirstResponder:':
                require(not a or a in self.vm.objects, 'invalid initial first responder')
                v['initialFirstResponder'] = a
                if not v.get('firstResponder'):
                    v['firstResponder'] = a
                return 0
            if op == 'initialFirstResponder':
                return v.get(op, 0)
            if op == 'makeFirstResponder:':
                if a and a not in self.vm.objects:
                    return 0
                v['firstResponder'] = a
                return 1
            if op in ('contentView', 'delegate', 'acceptsMouseMovedEvents', 'collectionBehavior', 'firstResponder'):
                return v[op]
        if kind in ('NSAttributedString', 'NSMutableAttributedString'):
            if op == 'initWithString:':
                self.vm.objects[p][1] = self.string(a)
                return p
            if op == 'length':
                return len(v.encode('utf-16-le')) // 2
            if op == 'string':
                return self.nsstring(v, True)
        if kind == 'NSTrackingArea' and op == 'initWithRect:options:owner:userInfo:':
            v.update(rect=tuple(self._doubles(4)), options=a, owner=b, userInfo=c)
            return p
        if kind=='NSView':
            if op == 'mouse:inRect:':
                from coregraphics import mouse_in_rect
                return mouse_in_rect(self._doubles(6), False)
            if op == 'isFlipped':
                return 0
            # A guest override may call super after handling an event. This
            # bridge has a single content view and no further pointer target.
            if op in ('convertPoint:fromView:', 'convertPoint:toView:',
                      'convertRect:fromView:', 'convertRect:toView:'):
                # Axis-aligned, unflipped content views use window coordinates.
                here = v.get('frame', (0, 0))
                there = (0, 0)
                if a:
                    other = self.vm.objects[a]
                    require(self.objc.inherits(other[0], 'NSView'), 'invalid source view')
                    there = other[1].get('frame', (0, 0))
                sign = 1 if op.endswith('toView:') else -1
                x, y, *size = self._doubles(4 if op.startswith('convertRect') else 2)
                return self._return_doubles(x+sign*(here[0]-there[0]), y+sign*(here[1]-there[1]), *size)
            if op in ('convertRectToBacking:', 'convertRectFromBacking:'):
                return self._return_doubles(*self._doubles(4))
            if op in ('convertPointToBacking:', 'convertPointFromBacking:',
                      'convertSizeToBacking:', 'convertSizeFromBacking:'):
                return self._return_doubles(*self._doubles(2))
            if op == 'updateTrackingAreas':
                return 0
            if op in ('addTrackingArea:', 'removeTrackingArea:'):
                self.vm.handle(a, 'NSTrackingArea')
                items = v.setdefault('trackingAreas', [])
                if op == 'addTrackingArea:':
                    require(a not in items, 'duplicate tracking area')
                    items.append(self.vm.ref(a, 1))
                elif a in items:
                    items.remove(a)
                    self.vm.ref(a, -1)
                return 0
            if op == 'setWantsLayer:' and a and not v.get('layer'):
                method = self.objc.resolve(p, 'makeBackingLayer')
                if method:
                    from unicorn.arm64_const import UC_ARM64_REG_LR as LR
                    v['wantsLayer'] = 1
                    tid = self.vm.extension.threads.current.ident if self.vm.extension else 0
                    self.layer_returns.setdefault(tid, []).append((p, self.vm.uc.reg_read(LR)))
                    self.vm.uc.reg_write(LR, self.vm.layer_gate)
                    return self.vm.branch(method, p, self.objc.sel('makeBackingLayer'))
            if op in ('initWithFrame:','setFrame:'):
                v['frame']=tuple(self._doubles(4))
                return p if op.startswith('init') else 0
            if op in ('frame','bounds'):
                frame=v.get('frame',(0,0,0,0))
                return self._return_doubles(*(frame if op=='frame' else (0,0,*frame[2:])))
            if op in ('setWantsLayer:','setAutoresizingMask:','setPostsFrameChangedNotifications:',
                      'setLayerContentsRedrawPolicy:', 'setLayerContentsPlacement:',
                      'setAllowedTouchTypes:', 'setAcceptsTouchEvents:', 'setWantsRestingTouches:'):
                v[op[3].lower()+op[4:-1]]=a
                return 0
            if op=='setLayer:':
                self._set_object(v,'layer',a)
                return 0
            if op in ('window','layer','wantsLayer','allowedTouchTypes','acceptsTouchEvents','wantsRestingTouches'):
                return v.get(op,0)
        if kind=='CAMetalLayer':
            if op in ('setMagnificationFilter:', 'setMinificationFilter:'):
                v[op[3].lower()+op[4:-1]] = self.string(a)
                return 0
            if op in ('magnificationFilter', 'minificationFilter'):
                return self.nsstring(v.get(op, 'linear'), True)
            if op == 'setEDRMetadata:' and not a:
                v['EDRMetadata'] = 0
                return 0
            if op in ('setBackgroundColor:', 'setColorspace:'):
                self._set_object(v, 'backgroundColor' if op == 'setBackgroundColor:' else 'colorspace', a)
                return 0
            if op == 'removeAllAnimations':
                v.pop('animations', None)
                return 0
            if op in ('setEdgeAntialiasingMask:', 'setMasksToBounds:', 'setAutoresizingMask:', 'setDelegate:',
                      'setDrawsAsynchronously:', 'setNeedsDisplayOnBoundsChange:'):
                v[op[3].lower()+op[4:-1]] = a
                return 0
            if op=='setDevice:':
                self._set_object(v,'device',a,'MTLDevice')
                return 0
            if op in ('setPixelFormat:','setFramebufferOnly:','setDisplaySyncEnabled:',
                      'setPresentsWithTransaction:','setOpaque:','setMaximumDrawableCount:',
                      'setAllowsNextDrawableTimeout:', 'setWantsExtendedDynamicRangeContent:'):
                v[op[3].lower()+op[4:-1]]=a
                return 0
            if op in ('setFrame:', 'setPosition:', 'setAnchorPoint:', 'setBounds:'):
                values = tuple(self._doubles(2 if op in ('setAnchorPoint:', 'setPosition:') else 4))
                require(all(math.isfinite(x) for x in values), 'invalid layer geometry')
                if op == 'setFrame:':
                    x, y, w, h = values
                    ax, ay = v.get('anchorPoint', (0.5, 0.5))
                    v['position'] = (x + ax*w, y + ay*h)
                    v['bounds'] = (*v.get('bounds', (0., 0.))[:2], w, h)
                else:
                    v[op[3].lower()+op[4:-1]] = values
                return 0
            if op == 'frame':
                x, y = v.get('position', (0., 0.))
                ax, ay = v.get('anchorPoint', (0.5, 0.5))
                _, _, w, h = v.get('bounds', (0., 0., 0., 0.))
                return self._return_doubles(x - ax*w, y - ay*h, w, h)
            if op in ('setDrawableSize:', 'setContentsScale:'):
                values = self._doubles(2 if op == 'setDrawableSize:' else 1)
                if op == 'setDrawableSize:':
                    require(all(math.isfinite(x) and x >= 0 for x in values), 'invalid drawable dimensions')
                v[op[3].lower()+op[4:-1]] = values
                return 0
            if op in v and not op.endswith(':'):
                return self._return_doubles(*v[op]) if isinstance(v[op],(list,tuple)) else v[op]
        return NotImplemented

    def _menu_tree(self, addr, path=()):
        require(addr not in path and len(path) < 32, 'cycle or excessive menu depth')
        menu = self.vm.handle(addr, 'NSMenu')
        tree = dict(title=menu['title'], items=[])
        for ptr in menu['items']:
            item = self.vm.handle(ptr, 'NSMenuItem')
            entry = dict(title=item['title'], key=item['keyEquivalent'], separator=item['separator'],
                         action=self.vm.text(item['action']) if item['action'] else None)
            if item['submenu']:
                entry['submenu'] = self._menu_tree(item['submenu'], path + (addr,))
            tree['items'].append(entry)
        return tree

    def snapshot(self):
        if not self.application:
            return {'sharedApplication': False}
        state = self.vm.objects[self.application][1]
        info = {'sharedApplication': True, **state}
        if state['mainMenu']:
            info['menu'] = self._menu_tree(state['mainMenu'])
        return info

    @contextmanager
    def native_menu(self, title='Pebble'):
        """Real, unattached Win32 HMENU. The owner must detach before context exit."""
        import ctypes as ct
        from ctypes import wintypes as wt
        user = ct.WinDLL('user32', use_last_error=True)
        def fn(name, result, *args):
            f = getattr(user, name)
            f.restype = result
            f.argtypes = list(args)
            return f
        create = fn('CreateMenu', wt.HMENU)
        popup = fn('CreatePopupMenu', wt.HMENU)
        append = fn('AppendMenuW', wt.BOOL, wt.HMENU, wt.UINT, ct.c_size_t, wt.LPCWSTR)
        destroy = fn('DestroyMenu', wt.BOOL, wt.HMENU)
        commands = {}
        def build(node, root=False):
            h = create() if root else popup()
            if not h:
                raise ct.WinError(ct.get_last_error())
            try:
                for item in node['items']:
                    child = item.get('submenu')
                    ident = 0
                    label = item['title']
                    if root and not label:
                        label = title
                    label = label.replace('&', '&&')
                    if item['key']:
                        label += '\tCtrl+' + item['key'].upper()
                    if child:
                        ident = build(child)
                    elif not item['separator']:
                        ident = len(commands) + 1
                        commands[ident] = item['action']
                    flags = 0x10 if child else (0x800 if item['separator'] else 0)
                    if not append(h, flags, ident, label):
                        error = ct.get_last_error()
                        if child:
                            destroy(ident)
                        raise ct.WinError(error)
                return h
            except BaseException:
                destroy(h)
                raise
        data = self.snapshot()
        require('menu' in data, 'NSApplication has no main menu')
        handle = build(data['menu'], root=True)
        try:
            yield handle, commands
        finally:
            destroy(handle)
