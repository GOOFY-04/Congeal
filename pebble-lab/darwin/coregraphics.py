"""Limited ImageIO and CoreGraphics bridge for Pebble's original decodePNG.
The guest still owns RGBAImage allocation and converts back to straight alpha.
"""
import io, struct
from image import require
from unicorn.arm64_const import UC_ARM64_REG_X20 as SELF, UC_ARM64_REG_D0 as D0

DRAW = '$sSo12CGContextRefa12CoreGraphicsE4draw_2in8byTilingySo07CGImageB0a_So6CGRectVSbtF'

def mouse_in_rect(coords, flipped):
    x, y, left, base, width, height = coords
    vertical = base <= y < base+height if flipped else base < y <= base+height
    return int(left <= x < left+width and vertical)


class CoreGraphics:
    functions = frozenset(('CVDisplayLinkCreateWithActiveCGDisplays', 'CVDisplayLinkCreateWithCGDisplay',
                           'CVDisplayLinkGetNominalOutputVideoRefreshPeriod', 'CVDisplayLinkGetActualOutputVideoRefreshPeriod',
                           'CVDisplayLinkSetCurrentCGDisplay', 'CVDisplayLinkSetOutputCallback',
                           'CVDisplayLinkStart', 'CVDisplayLinkStop', 'CVDisplayLinkIsRunning',
                           'CVDisplayLinkRetain', 'CVDisplayLinkRelease', 'lab_display_tick',
                           'NSUnionRect', 'NSIntersectionRect', 'NSIntersectsRect', 'NSIsEmptyRect',
                           'CGAssociateMouseAndMouseCursorPosition', 'NSEqualRects', 'NSPointInRect', 'NSMouseInRect',
                           'CGDisplayRegisterReconfigurationCallback', 'CGDisplayRemoveReconfigurationCallback',
                           'CGEventSourceCreate', 'CGEventSourceSetLocalEventsSuppressionInterval',
                           'CGEventSourceKeyState', 'CGEventSourceButtonState', 'CGEventSourceFlagsState',
                           'CGEventCreate', 'CGEventCreateMouseEvent', 'CGEventGetLocation', 'CGWarpMouseCursorPosition', 'CGDisplayMoveCursorToPoint',
                           'CGDisplayBounds', 'CGDisplayScreenSize', 'CGDisplayHideCursor', 'CGDisplayShowCursor', 'CGCursorIsVisible',
                           'CGDirectDisplayCopyCurrentMetalDevice', 'CGGetActiveDisplayList', 'CGDisplayIsBuiltin', 'CGDisplayIOServicePort',
                           'CGDisplayCopyDisplayMode', 'CGDisplayCopyAllDisplayModes', 'CGDisplayModeRelease',
                           'CGDisplayModeGetWidth', 'CGDisplayModeGetHeight', 'CGDisplayModeGetPixelWidth',
                           'CGDisplayModeGetPixelHeight', 'CGDisplayModeCopyPixelEncoding', 'CGGetLastMouseDelta',
                           'CGMainDisplayID', 'CGRequestScreenCaptureAccess', 'CGPreflightScreenCaptureAccess',
                           'CGImageSourceCreateWithData', 'CGImageSourceCreateImageAtIndex',
                           'CGImageGetWidth', 'CGImageGetHeight', 'CGColorSpaceCreateDeviceRGB',
                           'CGColorCreate', 'CGColorRetain', 'CGColorRelease',
                           'CGColorSpaceCreateWithName', 'CGColorSpaceRelease', 'CGColorSpaceRetain',
                           'CGBitmapContextCreate', 'CGContextSetInterpolationQuality', DRAW))
    def __init__(self, vm):
        self.vm = vm
        self.images = []
        self.associated = True
        self.display_observers = set()
        self.cursor = (0., 0.)
        self.cursor_moved = False

    def call(self, name, a, b, c, d, e, f, g, h):
        vm = self.vm
        if name.startswith('CVDisplayLink') or name == 'lab_display_tick':
            from display_link import call
            return call(vm, name, a, b, c)
        if name == 'NSIsEmptyRect':
            _, _, w, h = vm.kit._doubles(4)
            return int(w <= 0 or h <= 0)
        if name in ('NSUnionRect', 'NSIntersectionRect', 'NSIntersectsRect'):
            x, y, w, h, u, v, s, t = vm.kit._doubles(8)
            dest = vm.kit._return_doubles
            if name == 'NSUnionRect':
                if w <= 0 or h <= 0:
                    return dest(u, v, s, t) if s > 0 and t > 0 else dest(0., 0., 0., 0.)
                if s <= 0 or t <= 0:
                    return dest(x, y, w, h)
                l, btm = min(x, u), min(y, v)
                return dest(l, btm, max(x+w, u+s)-l, max(y+h, v+t)-btm)
            l, btm = max(x, u), max(y, v)
            width, height = min(x+w, u+s)-l, min(y+h, v+t)-btm
            hit = width > 0 and height > 0
            if name == 'NSIntersectsRect':
                return int(hit)
            return dest(l, btm, width, height) if hit else dest(0., 0., 0., 0.)
        if name == 'NSEqualRects':
            values = vm.kit._doubles(8)
            return int(values[:4] == values[4:])
        if name in ('NSPointInRect', 'NSMouseInRect'):
            return mouse_in_rect(vm.kit._doubles(6), name == 'NSPointInRect' or a)
        if name in ('CGPreflightScreenCaptureAccess', 'CGRequestScreenCaptureAccess'):
            return 0  # No guest access to the host desktop.
        if name == 'CGEventSourceCreate':
            return vm.obj('CGEventSource', dict(state=a, suppression=0.25))
        if name == 'CGEventSourceSetLocalEventsSuppressionInterval':
            vm.handle(a, 'CGEventSource')['suppression'] = struct.unpack('<d', struct.pack('<Q', vm.uc.reg_read(D0)))[0]
            return 0
        if name in ('CGEventSourceKeyState', 'CGEventSourceButtonState', 'CGEventSourceFlagsState'):
            preview = getattr(vm.extension, 'drawable_preview', None)
            if not preview:
                return 0
            if name == 'CGEventSourceKeyState':
                return int(b in preview.keys)
            if name == 'CGEventSourceButtonState':
                return int(b < 32 and preview.buttons & (1 << b) != 0)
            return preview.flags
        if name in ('CGEventCreate', 'CGEventCreateMouseEvent'):
            import clocks
            if a:
                vm.handle(a, 'CGEventSource')
            # CGPoint is a homogeneous pair in d0/d1 on ARM64. Constructing
            # an event neither posts it nor moves the virtual or host cursor.
            point, event_type, button = self.cursor, 0, 0
            if name == 'CGEventCreateMouseEvent':
                event_type, button = b & 0xffffffff, c & 0xffffffff
                if event_type not in (1, 2, 3, 4, 5, 6, 7, 25, 26, 27):
                    return 0
                point = tuple(vm.kit._doubles(2))
            return vm.obj('CGEvent', dict(point=point, type=event_type, buttonNumber=button,
                                           timestamp=clocks.uptime_ns() / 1e9))
        if name == 'CGEventGetLocation':
            return vm.kit._return_doubles(*vm.handle(a, 'CGEvent')['point'])
        if name in ('CGWarpMouseCursorPosition', 'CGDisplayMoveCursorToPoint'):
            # Only the virtual primary display exists. Keep Quartz's top-left origin.
            if name == 'CGDisplayMoveCursorToPoint' and a & 0xffffffff != 1:
                return 1001
            self.cursor = tuple(struct.unpack('<d', struct.pack('<Q', vm.uc.reg_read(D0+i)))[0] for i in range(2))
            self.cursor_moved = True
            return 0
        if name == 'CGCursorIsVisible':
            return int(vm.kit.cursor_hides == 0)
        if name in ('CGDisplayHideCursor', 'CGDisplayShowCursor'):
            vm.kit.cursor_hides = max(0, vm.kit.cursor_hides + (1 if name == 'CGDisplayHideCursor' else -1))
            return 0
        if name == 'CGGetActiveDisplayList':
            if not c:
                return 1001
            if b and a:
                vm.abi.put(b, 'I', 1)
            vm.abi.put(c, 'I', int(bool(a or not b)))
            return 0
        if name in ('CGDisplayIsBuiltin', 'CGDisplayIOServicePort'):
            return 0  # Windows output has no guest IOKit display service.
        if name == 'CGGetLastMouseDelta':
            if a:
                vm.abi.put(a, 'i', 0)
            if b:
                vm.abi.put(b, 'i', 0)
            return 0
        if name in ('CGDisplayCopyDisplayMode', 'CGDisplayCopyAllDisplayModes'):
            if a != 1:
                return 0
            screen = vm.kit._class(vm.objc.cls('NSScreen'), 'NSScreen', 'mainScreen')
            mode = vm.obj('CGDisplayMode', vm.handle(screen, 'NSScreen')['frame'][2:])
            if name == 'CGDisplayCopyDisplayMode':
                return mode
            return vm.objc.array_taking_ownership([mode])
        if name == 'CGDisplayModeRelease':
            vm.ref(a, -1)
            return 0
        if name == 'CGDisplayModeCopyPixelEncoding':
            return vm.obj('NSString', '--------RRRRRRRRGGGGGGGGBBBBBBBB')
        if name.startswith('CGDisplayModeGet'):
            return int(vm.handle(a, 'CGDisplayMode')[int(name.endswith('Height'))])
        if name == 'CGDisplayScreenSize':
            # The virtual output uses a fixed 96 dpi and does not forward EDID.
            ptr = vm.kit._class(vm.objc.cls('NSScreen'), 'NSScreen', 'mainScreen')
            w, h = vm.handle(ptr, 'NSScreen')['frame'][2:]
            return vm.kit._return_doubles(w*25.4/96, h*25.4/96) if a == 1 else vm.kit._return_doubles(0., 0.)
        if name == 'CGDisplayBounds':
            screen = vm.kit._class(vm.objc.cls('NSScreen'), 'NSScreen', 'mainScreen')
            for i, value in enumerate(vm.handle(screen, 'NSScreen')['frame']):
                vm.uc.reg_write(D0+i, struct.unpack('<Q', struct.pack('<d', value))[0])
            return 0
        if name == 'CGDirectDisplayCopyCurrentMetalDevice':
            if (a & 0xffffffff) != 1:
                return 0
            return vm.service('MTLCreateSystemDefaultDevice', 0, 0, 0, 0, 0, 0, 0, 0)
        if name == 'CGMainDisplayID':
            return 1
        if name == 'CGDisplayRegisterReconfigurationCallback':
            require(a, 'invalid display reconfiguration callback')
            self.display_observers.add((a,b))
            return 0
        if name == 'CGDisplayRemoveReconfigurationCallback':
            self.display_observers.discard((a,b))
            return 0
        if name == 'CGAssociateMouseAndMouseCursorPosition':
            require(a in (0,1), 'invalid cursor association')
            self.associated = bool(a)
            return 0
        if name == 'CGImageSourceCreateWithData':
            require(not b, 'unsupported ImageIO options')
            data = vm.handle(a, 'NSData')
            require(len(data) <= 32 << 20, 'oversized encoded image')
            if not data.startswith(b'\x89PNG\r\n\x1a\n'): return 0
            return vm.obj('CGImageSource', data)
        if name == 'CGImageSourceCreateImageAtIndex':
            from PIL import Image, UnidentifiedImageError
            require(not c, 'unsupported ImageIO decode options')
            if b: return 0
            raw = vm.handle(a, 'CGImageSource')
            try:
                with Image.open(io.BytesIO(raw), formats=['PNG']) as img:
                    w, h = img.size
                    if not (0 < w <= 4096 and 0 < h <= 8192 and w*h <= 1 << 24): return 0
                    # Pillow RGBa stores premultiplied components, as requested
                    # by the guest via kCGImageAlphaPremultipliedLast.
                    pixels = img.convert('RGBA').convert('RGBa').tobytes()
            except (OSError, UnidentifiedImageError, Image.DecompressionBombError):
                return 0
            return vm.obj('CGImage', (w, h, pixels))
        if name in ('CGImageGetWidth', 'CGImageGetHeight'):
            return vm.handle(a, 'CGImage')[int(name.endswith('Height'))]
        if name == 'CGColorCreate':
            import math
            space = vm.handle(a, 'CGColorSpace')
            require(space in ('DeviceRGB', 'kCGColorSpaceSRGB', 'kCGColorSpaceExtendedSRGB'),
                    'only RGB color spaces are supported')
            rgba = struct.unpack('<4d', vm.uc.mem_read(b, 32))
            require(all(map(math.isfinite, rgba)), 'invalid RGB color')
            return vm.obj('NSColor', rgba)
        if name in ('CGColorRetain', 'CGColorRelease'):
            if not a:
                return 0
            vm.handle(a, 'NSColor')
            vm.ref(a, 1 if name == 'CGColorRetain' else -1)
            return a if name == 'CGColorRetain' else 0
        if name == 'CGColorSpaceCreateWithName':
            space = vm.handle(a, 'NSString')
            return vm.obj('CGColorSpace', space) if space in ('kCGColorSpaceSRGB', 'kCGColorSpaceExtendedSRGB') else 0
        if name in ('CGColorSpaceRelease', 'CGColorSpaceRetain'):
            if not a:
                return 0
            vm.handle(a, 'CGColorSpace')
            vm.ref(a, 1 if name == 'CGColorSpaceRetain' else -1)
            return a if name == 'CGColorSpaceRetain' else 0
        if name == 'CGColorSpaceCreateDeviceRGB': return vm.obj('CGColorSpace', 'DeviceRGB')
        if name == 'CGBitmapContextCreate':
            require(vm.handle(f, 'CGColorSpace') == 'DeviceRGB' and g == 0x4001 and d == 8,
                    'unsupported bitmap format')
            require(0 < b <= 4096 and 0 < c <= 8192 and b*4 == e and e*c <= 64 << 20, 'bitmap size')
            require(vm.sizes.get(a-32, 0) >= 32+e*c, 'expected native [UInt8] target')
            return vm.obj('CGContext', dict(addr=a, width=b, height=c, quality=0))
        if name == 'CGContextSetInterpolationQuality':
            require(b == 1, 'only no-interpolation is supported')
            vm.handle(a, 'CGContext')['quality'] = b
            return 0
        if name == DRAW:
            ctx = vm.handle(vm.uc.reg_read(SELF), 'CGContext')
            w, h, data = vm.handle(a, 'CGImage')
            rect = tuple(struct.unpack('<d', struct.pack('<Q', vm.uc.reg_read(D0+i)))[0] for i in range(4))
            if (b & 255 or rect != (0, 0, w, h) or ctx['quality'] != 1 or
                    (ctx['width'], ctx['height']) != (w, h)):
                raise NotImplementedError('scaled, cropped or tiled CGImage')
            vm.uc.mem_write(ctx['addr'], data)
            self.images.append((w, h))
            vm.trace.append('CGContext.draw %dx%d' % (w, h))
            return 0
        raise NotImplementedError(name)
