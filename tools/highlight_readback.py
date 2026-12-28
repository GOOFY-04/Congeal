"""Independent expected values for dual_highlights.m, with no GPU or image libraries."""
import struct

from image import require

W, H = 256, 16
PIXELS = W*H
SIZE = PIXELS*16
PIN = '39f7cb044cac32e582611c3df24ea744a073b21e07a5cd81b821e4df8cbbf4b0'
PASSES = ((0, b'ramp', 115), (2, b'linear_out', 81), (3, b'encode_out', 80))


def encode(value):
    x = max(value, 0.)
    x /= 1+x
    s = 12.92*x if x <= 0.0031308 else 1.055*x**(1/2.4)-0.055
    return round(255*s)


def reference(version):
    require(version in (230, 300), 'unexpected shader version')
    hdr, bgra = bytearray(), bytearray()
    for y in range(H):
        for x in range(W):
            v = (x-2)*(1 << y)/8192
            r, g, b = v, v/2, v/4
            hdr.extend(struct.pack('<4e', r, g, b, float(version == 300)))
            bgra.extend((encode(b), encode(g), encode(r), 255 if version == 300 else 0))
    return bytes(hdr + bgra + bgra)


def delta(a, b):
    require(len(a) == len(b) == SIZE, 'wrong highlight results length')
    require(a[:8*PIXELS] == b[:8*PIXELS], 'HDR ramp or language marker mismatch')
    rows = {}
    for name, start in [('hardwareSRGB', 8*PIXELS), ('explicitSRGB', 12*PIXELS)]:
        rgb = []
        for base in range(start, start+4*PIXELS, 4):
            require(a[base+3] == b[base+3], 'unexpected alpha conversion')
            rgb.extend(v-u for u, v in zip(a[base:base+3], b[base:base+3]))
        rows[name] = dict(different=sum(x != 0 for x in rgb), brighter=sum(x > 0 for x in rgb),
                          darker=sum(x < 0 for x in rgb), maxDelta=max(map(abs, rgb)),
                          meanDelta=sum(rgb)/len(rgb))
    return rows


def validate(data, version):
    result = delta(reference(version), data)
    require(all(row['maxDelta'] <= 1 for row in result.values()), 'highlight error exceeds one code')
    return result


def compare(apple, translated, capped):
    native = validate(apple, 300)
    windows = validate(translated, 300)
    control = validate(capped, 230)
    difference = delta(apple, translated)
    require(all(row['maxDelta'] <= 1 for row in difference.values()), 'highlight paths diverged')
    return dict(pixels=PIXELS, native=native, translated=windows, control=control,
                nativeToTranslated=difference, byteIdentical=apple == translated)
