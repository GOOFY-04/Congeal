"""Validate raw attachment bytes and shader reads of the deferred-pass fixture."""
import struct

from image import require

WIDTH, HEIGHT = 64, 8
PIXELS = WIDTH * HEIGHT
READS = PIXELS * 28
SIZE = READS + PIXELS * 80
LAYOUT = (('rgba16Float', 8), ('rgba16Unorm', 8), ('rgb10a2Unorm', 4), ('rgba8Unorm', 4), ('depth32Float', 4))


def _bits(value):
    return struct.unpack('<I', struct.pack('<f', value))[0]


def _normalized(value, scale):
    return round(min(value, 1) * scale)


def validate(data, version):
    """Check against a CPU reference, separately for each device and dialect."""
    require(len(data) == SIZE and version in (230, 300), 'invalid deferred input or language')
    half = packed = 0
    max_error = 0
    for i in range(PIXELS):
        y, x = divmod(i, WIDTH)
        active = 7 <= x < 57 and 1 <= y < 7
        t = (x % 8) * .25
        hdr = (t-.5, 2+y, 16*t, int(version == 300)) if active else (0,)*4
        z = .25 if active else .5
        require(data[8*i:8*i+8] == struct.pack('<4e', *hdr), 'wrong RGBA16Float clear, draw or dialect')
        normal = list(struct.unpack_from('<4H', data, PIXELS*8 + 8*i))
        word = struct.unpack_from('<I', data, PIXELS*16 + 4*i)[0]
        rgb = [(word >> shift) & 1023 for shift in (0, 10, 20)] + [word >> 30]
        color = list(struct.unpack_from('<4B', data, PIXELS*20 + 4*i))
        require(data[PIXELS*24 + 4*i:PIXELS*24 + 4*i+4] == struct.pack('<f', z), 'wrong depth')
        # Exactly 0.5 lies halfway between adjacent representable codes.
        # Only that lane and only the two neighboring codes may differ.
        norm_ref = [16384, 49151, _normalized(t, 65535), 65535] if active else [0]*4
        rgb_ref = [1023, _normalized(t, 1023), 256, 2] if active else [0]*4
        if active and t == .5:
            if normal[2] == 32767:
                norm_ref[2] = 32767
                half += 1
            if rgb[1] == 511:
                rgb_ref[1] = 511
                packed += 1
        require(normal == norm_ref and rgb == rgb_ref, 'wrong normalized attachment')
        require(color == ([191, 64, 0, 255] if active else [0]*4), 'wrong RGBA8Unorm')
        offset = READS + 80*i
        # Validate the dependent read against the actual stored codes.
        expected = struct.pack('<18f', *hdr, *normal, *rgb, *color, z, sum(hdr[:3]))
        require(data[offset:offset+72] == expected and data[offset+76:offset+80] == struct.pack('<f', version),
                'incorrect texture read, HDR sum or compute dialect')
        value = struct.unpack_from('<I', data, offset+72)[0]
        delta = abs(value - _bits(hdr[2] / (hdr[2]+1.0)))
        require(delta <= int(hdr[2] != 0), 'tone curve differs by more than one ULP')
        max_error = max(delta, max_error)
    return dict(rgba16LowerTies=half, rgb10a2LowerTies=packed, maxCurveErrorUlp=max_error)


def compare(native, translated, capped):
    reports = [validate(data, version) for data, version in ((native, 300), (translated, 300), (capped, 230))]
    offset, mismatches = 0, {}
    for name, width in LAYOUT:
        mismatches[name] = sum(native[j:j+width] != translated[j:j+width]
                               for j in range(offset, offset + width*PIXELS, width))
        offset += width*PIXELS
    curves = range(READS+72, SIZE, 80)
    diff = [abs(struct.unpack_from('<I', native, j)[0]-struct.unpack_from('<I', translated, j)[0]) for j in curves]
    return dict(pixels=PIXELS, rawBytes=READS, computeBytes=SIZE-READS, byteIdentical=native == translated,
                attachmentDifferences=mismatches, curveDifferences=sum(bool(d) for d in diff),
                maxCurveDistanceUlp=max(diff), differingBytes=sum(a != b for a, b in zip(native, translated)),
                native=reports[0], translated=reports[1], capped=reports[2])
