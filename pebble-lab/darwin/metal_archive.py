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


def _records(data):
    """Read complete records only after inspect_archive verified all bitcode."""
    pos, _, pub, pubsize, private, privsize, air, _ = get(data, 24, '8Q')
    cursor = pos+4
    for _ in range(get(data, pos, 'I')[0]):
        length, = get(data, cursor, 'I')
        tags = _tags(span(data, cursor+4, length-4))
        cursor += length

        def metadata(offset, base, limit):
            n, = get(data, base+offset, 'I')
            require(8 <= n <= limit-offset, 'invalid function metadata')
            section = span(data, base+offset, n)
            _tags(section[4:])
            return section

        a, b, c = get(tags[b'OFFT'], 0, '3Q')
        module = span(data, air+c, get(tags[b'MDSZ'], 0, 'Q')[0])
        yield (tags[b'NAME'][:-1].decode('utf8'), tags, metadata(a, pub, pubsize),
               metadata(b, private, privsize), module)


def vertex_modules(data):
    """Map a validated vertex library's symbol digests to its actual AIR hashes."""
    return {sha256(name.encode()).hexdigest(): t[b'HASH']
            for name, t, _, _, _ in _records(data) if t[b'TYPE'] == b'\0'}


def isolate_fragments(data, table, partners, version, fast):
    """Remove the compilation partners from an isolated cross-library archive.

    The archive's executable entries and metadata are copied verbatim except
    for offsets and the system archive's optional reflection table references.
    All selected AIR modules retain their original SHA-256 and byte content.
    """
    require(table and all(stage == 1 for stage in table.values()), 'expected fragment-only source')
    _, entries = inspect_archive(data, version, fast)
    require(all(entries.get(name) == stage for name, stage in table.items()), 'missing fragment entry')
    _, n, pub, _, _, _, _, _ = get(data, 24, '8Q')
    header = _tags(span(data, 92+n, pub-92-n))
    require(set(header) <= {b'HSRP', b'HDYN', b'RLST', b'SLST', b'UUID'}, 'unsupported linked header')
    if b'HDYN' in header:
        require(len(header[b'HDYN']) == 16, 'invalid dynamic library information')
        dynamic = _tags(span(data, *get(header[b'HDYN'], 0, '2Q')))
        require(dynamic == {b'NAME': b'\0'}, 'linked dynamic libraries require offline compilation')
    saved, public, private, modules = (bytearray() for _ in range(4))
    seen = set()
    for name, tags, a, b, module in _records(data):
        if name not in table:
            key = sha256(name.encode()).hexdigest(), tags[b'HASH']
            require(tags[b'TYPE'] == b'\0' and any(key in choices for choices in partners.values()),
                    'unknown vertex compilation partner')
            seen.add(key)
            continue
        require(set(tags) <= {b'NAME', b'TYPE', b'HASH', b'VERS', b'OFFT', b'MDSZ', b'RFLT'},
                'unsupported linked fragment tags')
        tags.pop(b'RFLT', None)
        tags[b'OFFT'] = struct.pack('<3Q', len(public), len(private), len(modules))
        body = b''.join(k+struct.pack('<H', len(v))+v for k, v in tags.items())+b'ENDT'
        saved.extend(struct.pack('<I', len(body)+4)+body)
        public.extend(a)
        private.extend(b)
        modules.extend(module)
    require(seen and all(seen & choices for choices in partners.values()), 'missing vertex compilation partner')
    offset = 92+len(saved)+4
    p = offset+len(public)
    q = p+len(private)
    header = data[:16] + struct.pack('<9Q', q+len(modules), 88, len(saved), offset, len(public),
                                    p, len(private), q, len(modules))
    result = header + struct.pack('<I', len(table)) + saved + b'ENDT' + public + private + modules
    require(inspect_archive(result, version, fast)[1] == table, 'inconsistent fragment library')
    return result
