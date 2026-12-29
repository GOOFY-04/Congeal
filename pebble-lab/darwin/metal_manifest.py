"""Trusted, precompiled macOS Metal libraries for exact guest source requests."""
from hashlib import sha256
import json
from pathlib import Path
import re
import struct

from image import get, require, reserved_name, span
from msl import TARGET, TARGET_14, _MAX_METALLIB, _valid_library


def empty_container(version, target):
    """Exact macOS Xcode 16.4 container without a function or an AIR bitstream."""
    # No VERS records exist. Only accept the pinned format and deployment
    # target for an explicitly declared empty result. No caller can obtain
    # code from such a library.
    if (version, target) not in (('3.0', TARGET), ('3.1', TARGET_14)):
        return None
    os_major = 14 if target == TARGET_14 else 13
    header = b'MTLB' + struct.pack('<HHHHI', 0x8001, 2, 7, 0x8100, os_major)
    return header + struct.pack('<9QI4s', 96, 88, 0, 96, 0, 96, 0, 96, 0, 0, b'ENDT')


def check_library(data, version, *, target=TARGET, empty=False):
    """Check the function records and AIR triples produced by the Xcode builder."""
    require(_valid_library(data), 'invalid Metal library')
    if empty:
        require(data == empty_container(version, target), 'invalid empty Metal library')
        return
    position, size = get(data, 24, 'QQ')
    count = get(data, position, 'I')[0]
    require(0 < count <= 65536, 'invalid Metal function count')
    functions = span(data, position + 4, size)
    dialect = struct.pack('<HH', *map(int, version.split('.')))
    offset = 0
    for _ in range(count):
        length = get(functions, offset, 'I')[0]
        record = span(functions, offset, length)
        require(length >= 22 and record[-18:-12] == b'VERS\x08\x00'
                and record.endswith(dialect + b'ENDT'), 'Metal language mismatch')
        offset += length
    require(offset == size, 'invalid Metal function table')
    require(target == TARGET or (target == TARGET_14 and version == '3.1'), 'unsupported offline AIR target')
    require(data.count((target + '.0').encode()) == count, 'AIR target mismatch')


def load(path, expected, *, allow_archive=True, guest_macos=None):
    """Only the host selects the manifest and its digest.

    Source filenames in a manifest are informational and are never opened.
    Version 2 can also bind an exact set of preprocessor definitions.
    Version 3 identifies the portable slice of a macOS pipeline archive.
    It records the actual system compiler target, separate from offline builds.
    """
    cache, target = _load(path, expected, allow_archive=allow_archive)
    if guest_macos is not None and target == TARGET_14:
        require(guest_macos == '14.0', 'AIR target requires macOS 14')
    return cache


def load_archive(path, expected):
    """Return a verified system-compiler archive cache and its AIR target."""
    return _load(path, expected, allow_archive=True, archive_only=True)


def _load(path, expected, *, allow_archive, archive_only=False):
    path = Path(path).resolve(strict=True)
    require(path.is_file() and 0 < path.stat().st_size <= 2 << 20, 'invalid manifest size')
    raw = path.read_bytes()
    require(sha256(raw).hexdigest() == expected.lower(), 'Metal manifest digest mismatch')
    doc = json.loads(raw)
    require(isinstance(doc, dict) and type(doc.get('schema')) is int, 'invalid Metal manifest')
    archived = doc['schema'] == 3
    require(archived or not archive_only, 'expected a system Metal archive manifest')
    if archived:
        from metal_archive import inspect_archive
        require(allow_archive and doc.get('kind') == 'metal-binary-archive'
                and doc.keys() == {'schema', 'target', 'kind', 'libraries'}, 'unsupported Metal archive manifest')
    else:
        require((doc['schema'] in (1, 2) and doc.get('target') == TARGET) or
                (doc['schema'] == 2 and doc.get('target') == TARGET_14), 'unsupported Metal manifest')
    rows = doc.get('libraries')
    require(isinstance(rows, list) and 1 <= len(rows) <= 512, 'invalid Metal manifest entries')
    cache, total = {}, 0
    for row in rows:
        require(isinstance(row, dict), 'invalid Metal manifest row')
        source, library = row.get('sha256'), row.get('librarySha256')
        require(all(isinstance(s, str) and re.fullmatch('[a-f0-9]{64}', s) for s in (source, library)),
                'invalid Metal digest')
        version, fast = row.get('version'), row.get('fastMath')
        require(type(fast) is bool and isinstance(version, str) and re.fullmatch(r'[1-4]\.[0-9]', version),
                'invalid Metal compiler options')
        major, minor = map(int, version.split('.'))
        key = (source, (major << 16) | minor, fast, None)
        if 'macroSha256' in row:
            require(doc['schema'] in (2, 3) and isinstance(row['macroSha256'], str)
                    and re.fullmatch('[a-f0-9]{64}', row['macroSha256']), 'invalid Metal macro digest')
            key += (row['macroSha256'],)
        require(key not in cache, 'duplicate Metal library key')
        name = row.get('file')
        require(isinstance(name, str) and re.fullmatch(r'[a-zA-Z0-9_-][a-zA-Z0-9_.-]{0,200}\.metallib', name),
                'expected a Metal library filename')
        file = path.parent/name
        require(not reserved_name(name) and file.resolve(strict=True) == file and file.is_file(),
                'invalid Metal library path')
        size = file.stat().st_size
        total += size
        require(0 < size <= _MAX_METALLIB and total <= 128 << 20, 'oversized Metal libraries')
        with file.open('rb') as f:
            data = f.read(size + 1)
        require(len(data) == size and sha256(data).hexdigest() == library, 'Metal library digest mismatch')
        if 'empty' in row:
            require(doc['schema'] == 2 and row['empty'] is True, 'invalid empty library declaration')
        if archived:
            target, _ = inspect_archive(data, version, fast)
            require(target == doc['target'], 'Metal archive AIR target mismatch')
        else:
            check_library(data, version, target=doc['target'], empty=row.get('empty', False))
        cache[key] = data
    return cache, doc['target']
