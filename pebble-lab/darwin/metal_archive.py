"""Read the portable AIR library in a trusted macOS Metal pipeline archive.

This parser accepts the observed archive layout only. It does not load the
native GPU executable or retarget, specialize or rewrite any shader.
"""
from hashlib import sha256
import re
import struct

from image import get, require, span
from msl import _valid_library

MAX_ARCHIVE = 96 << 20
TARGET_PATTERN = rb'air64_v[1-9][0-9]{0,2}-apple-macosx[1-9][0-9]?\.[0-9]{1,2}\.[0-9]{1,2}'


def portable_slice(raw):
    require(len(raw) <= MAX_ARCHIVE and raw[:4] == b'\xcb\xfe\xba\xbe', 'invalid Metal binary archive')
    count, = struct.unpack('>I', span(raw, 4, 4))
    require(1 <= count <= 16, 'invalid Metal slice count')
    regions, slices = [], []
    for i in range(count):
        cpu, _, offset, size, align = struct.unpack('>5I', span(raw, 8 + i*20, 20))
        require(align <= 24 and not offset % (1 << align) and offset >= 8+count*20
                and 0 < size <= len(raw)-offset, 'invalid Metal slice bounds')
        require(all(end <= offset or offset+size <= start for start, end in regions),
                'overlapping Metal slices')
        regions.append((offset, offset+size))
        if cpu == 0x01000017:
            slices.append((offset, size))
    require(len(slices) == 1, 'expected one portable AIR slice')
    data = span(raw, *slices[0])
    require(_valid_library(data), 'invalid archived Metal library')
    return data


def _tags(block):
    cursor = 0
    tags = {}
    require(block.endswith(b'ENDT'), 'unterminated archived function')
    while cursor < len(block)-4:
        key = span(block, cursor, 4)
        size, = get(block, cursor+4, 'H')
        require(key != b'ENDT' and key not in tags and len(tags) < 32, 'invalid archive tag')
        tags[key] = span(block, cursor+6, size)
        cursor += size+6
    require(cursor == len(block)-4, 'invalid archive tag bounds')
    return tags


def _module(module, fast):
    # Apple wraps the LLVM module in a 20-byte header and pads to 16 bytes.
    magic, version, offset, size, _ = get(module, 0, '5I')
    require(magic == 0x0b17c0de and not version and offset == 20 and 4 <= size
            and 0 <= len(module)-offset-size < 16 and module[20:24] == b'BC\xc0\xde',
            'invalid AIR module wrapper')
    ir = span(module, offset, size)
    flags = [b'air.compile.fast_math_' + v in ir for v in (b'enable', b'disable')]
    require(flags == [fast, not fast], 'Metal math mode mismatch')
    require(b'air.linked_constants_signature' not in ir, 'archive contains specialized constants')
    targets = re.findall(TARGET_PATTERN, ir)
    require(len(targets) == 1, 'expected one versioned AIR target')
    return targets[0].decode('ascii')


def inspect_archive(data, version, fast):
    """Validate all entry points, mapped modules, hashes and the observed target."""
    require(_valid_library(data) and data[4:12] == bytes.fromhex('0180020009000081'),
            'unsupported archived Metal library')
    pos, size, pub, publen, private, privlen, air, airlen = get(data, 24, '8Q')
    require(pos == 88 and size >= 22 and pos+4+size <= pub and pub+publen == private
            and private+privlen == air and air+airlen <= len(data), 'invalid archived library ranges')
    count, = get(data, pos, 'I')
    require(1 <= count <= 1024, 'invalid archived function count')
    dialect = struct.pack('<2H', *map(int, version.split('.')))
    entries, targets = {}, set()
    cursor, next_air = pos+4, 0
    for _ in range(count):
        length, = get(data, cursor, 'I')
        require(22 <= length <= pos+4+size-cursor, 'invalid archived function length')
        tags = _tags(span(data, cursor+4, length-4))
        cursor += length
        require({b'NAME', b'TYPE', b'HASH', b'VERS', b'OFFT', b'MDSZ'} <= tags.keys(),
                'missing archived function fields')
        name = tags[b'NAME']
        require(2 <= len(name) <= 4096 and name.endswith(b'\0') and b'\0' not in name[:-1],
                'invalid archived function name')
        name = name[:-1].decode('utf8')
        require(name not in entries and tags[b'TYPE'] in (b'\0', b'\1', b'\2') and b'CNST' not in tags,
                'unsupported or duplicate archived function')
        entries[name] = tags[b'TYPE'][0]
        require(len(tags[b'VERS']) == 8 and tags[b'VERS'][4:] == dialect, 'Metal language mismatch')
        require(len(tags[b'OFFT']) == 24 and len(tags[b'MDSZ']) == 8, 'invalid archive offsets')
        a, b, c = get(tags[b'OFFT'], 0, '3Q')
        n, = get(tags[b'MDSZ'], 0, 'Q')
        require(a < publen and b < privlen and c == next_air and 0 < n <= airlen-c,
                'invalid archived module range')
        module = span(data, air+c, n)
        require(sha256(module).digest() == tags[b'HASH'], 'archived AIR hash mismatch')
        targets.add(_module(module, fast))
        next_air += n
    require(cursor == pos+4+size and next_air == airlen and len(targets) == 1,
            'inconsistent archived Metal library')
    return targets.pop(), entries
