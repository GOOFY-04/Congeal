"""A private guest file with its application identity and a checksum."""
import hashlib
import posixpath
import struct

from bundle import _regular
from image import require
from memory_file import FileData, MAX_SIZE, guest_writer_open

ROOT = 'Library/Application Support/'
MAGIC = b'CGSF\x01'
HEADER = struct.Struct('<5s32sHI')
MAX_PATH = 1024
MAX_BYTES = HEADER.size + MAX_PATH + MAX_SIZE + 32


def filename(value):
    require(isinstance(value, str) and value and len(value.encode()) <= 255 and value not in ('.', '..')
            and not any(ord(c) < 32 or c in '/\\:' for c in value), 'invalid guest save name')
    return value


def relative(value):
    require(0 < len(value.encode()) <= MAX_PATH and 1 <= value.count('/') <= 23, 'invalid save location')
    for part in value.split('/'):
        filename(part)
    return value


def root(system):
    return posixpath.join(system.env['HOME'], ROOT)


def details(raw, data):
    return dict(bytes=len(data), sha256=hashlib.sha256(data).hexdigest(),
                snapshotSha256=hashlib.sha256(raw).hexdigest())


def export(system, identity, name, output):
    filename(name)
    prefix = root(system)
    paths = [path for path in system.files if path.startswith(prefix) and posixpath.basename(path) == name]
    require(len(paths) == 1, 'expected one matching guest save in Application Support')
    guest = paths[0]
    key = relative(guest[len(prefix):]).encode()
    data = system.files[guest]
    require(0 < len(data) <= MAX_SIZE and guest not in system.readonly and not guest_writer_open(system, guest),
            'empty, oversized or writable guest save')
    raw = bytearray(HEADER.pack(MAGIC, bytes.fromhex(identity), len(key), len(data)))
    raw.extend(key)
    raw.extend(data)
    raw.extend(hashlib.sha256(raw).digest())
    with output.open('xb') as f:
        f.write(raw)
    return details(raw, data)


def read(path, identity):
    require(path.is_file() and _regular(path) and path.stat().st_nlink == 1,
            'expected an unaliased regular save snapshot')
    with path.open('rb') as f:
        raw = f.read(MAX_BYTES + 1)
    require(HEADER.size+32 < len(raw) <= MAX_BYTES, 'invalid save snapshot size')
    magic, app, length, size = HEADER.unpack_from(raw)
    end = HEADER.size + length
    require(magic == MAGIC and app.hex() == identity and 0 < length <= MAX_PATH and
            0 < size <= MAX_SIZE and end+size+32 == len(raw) and
            hashlib.sha256(memoryview(raw)[:-32]).digest() == raw[-32:], 'incompatible or damaged save snapshot')
    key = relative(raw[HEADER.size:end].decode('utf-8'))
    data = memoryview(raw)[end:-32]
    return key, data, details(raw, data)


def restore(system, identity, path):
    key, data, meta = read(path, identity)
    guest = root(system) + key
    require(guest not in system.dirs and guest not in system.files and guest not in system.readonly,
            'guest save already exists')
    parents = []
    directory = posixpath.dirname(guest)
    while directory not in system.dirs:
        require(directory and directory != '/' and directory not in system.readonly and
                directory not in system.files, 'guest save parent is unavailable')
        parents.append(directory)
        directory = posixpath.dirname(directory)
    system.files[guest] = FileData(data)
    system.dirs.update(parents)
    return meta
