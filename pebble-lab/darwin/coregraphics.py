"""Limited ImageIO and CoreGraphics bridge for Pebble's original decodePNG.
The guest still owns RGBAImage allocation and converts back to straight alpha.
"""
import io, struct
from image import require
from unicorn.arm64_const import UC_ARM64_REG_X20 as SELF, UC_ARM64_REG_D0 as D0

DRAW = '$sSo12CGContextRefa12CoreGraphicsE4draw_2in8byTilingySo07CGImageB0a_So6CGRectVSbtF'

class CoreGraphics:
    functions = frozenset(('CGAssociateMouseAndMouseCursorPosition',
                           'CGImageSourceCreateWithData', 'CGImageSourceCreateImageAtIndex',
                           'CGImageGetWidth', 'CGImageGetHeight', 'CGColorSpaceCreateDeviceRGB',
                           'CGBitmapContextCreate', 'CGContextSetInterpolationQuality', DRAW))
    def __init__(self, vm):
        self.vm = vm
        self.images = []
        self.associated = True

    def call(self, name, a, b, c, d, e, f, g, h):
        vm = self.vm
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
