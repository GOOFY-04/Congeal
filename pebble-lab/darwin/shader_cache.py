"""Opt-in persistence for Godot's guest-generated Metal shader variants.

Use a single bounded local container per executable and runtime identity.
A guest path is never interpreted as a host filename.
"""
import hashlib
import os
from pathlib import Path
import posixpath
import re
import struct
import tempfile

from image import require

MAGIC = b'CGSC\x01'
MAX_SIZE = 128 << 20
MAX_ITEMS = 4096
MAX_ITEM = 16 << 20
# Limit the scope to the Godot shader cache under guest application data.
NAME = re.compile(r'/Users/guest/Library/Application Support/(?:[^/\\:\x00-\x1f]+/){1,8}'
                  r'shader_cache/[A-Za-z0-9_]+/[a-f0-9]{64}/[a-f0-9]{40}\.metal\.cache')


def valid(path):
    return (len(path) <= 1024 and NAME.fullmatch(path) is not None and
            posixpath.normpath(path) == path and len(path.encode()) <= 2048)


class ShaderCache:
    def __init__(self, directory, identity):
        from msl import local_directory
        root = local_directory(str(Path(directory).absolute()), '--godot-shader-cache')
        require(not any(p.suffix.lower() == '.app' for p in (root, *root.parents)), 'cache inside bundle')
        root.mkdir(parents=True, exist_ok=True)
        self.identity = hashlib.sha256(identity).digest()
        self.path = root / (self.identity.hex() + '.cgsc')
        self.stats = dict(loaded=0, saved=0, invalid=False, skipped=0)

    def load(self, system):
        if not self.path.exists():
            return
        try:
            require(not self.path.is_symlink() and self.path.is_file() and
                    self.path.stat().st_nlink == 1, 'invalid shader cache')
            with self.path.open('rb') as f:
                raw = f.read(MAX_SIZE+1)
            require(len(raw) <= MAX_SIZE and raw.startswith(MAGIC + self.identity) and
                    hashlib.sha256(raw[:-32]).digest() == raw[-32:], 'corrupt shader cache')
            data = memoryview(raw)[:-32]
            pos = len(MAGIC) + 32
            result = {}
            while pos < len(data):
                n, size = struct.unpack_from('<HI', data, pos)
                pos += 6
                require(len(result) < MAX_ITEMS and 0 < size <= MAX_ITEM and
                        pos+n+size <= len(data), 'invalid cache entry')
                key = bytes(data[pos:pos+n]).decode('utf-8')
                require(valid(key) and key not in result and key not in system.readonly and
                        key not in system.files, 'invalid shader path')
                pos += n
                result[key] = bytes(data[pos:pos+size])
                pos += size
        except (OSError, ValueError, struct.error):
            self.stats['invalid'] = True
            return
        for path, value in result.items():
            system.files[path] = value
            parent = posixpath.dirname(path)
            while parent != '/':
                system.dirs.add(parent)
                parent = posixpath.dirname(parent)
        self.stats['loaded'] = len(result)

    def save(self, system):
        data = bytearray(MAGIC + self.identity)
        count = 0
        for key in sorted(system.files):
            if not valid(key):
                continue
            name = key.encode()
            content = system.files[key]
            if (not content or len(content) > MAX_ITEM or count >= MAX_ITEMS or
                    len(data) + len(content) + len(name) + 38 > MAX_SIZE):
                self.stats['skipped'] += 1
                continue
            data += struct.pack('<HI', len(name), len(content)) + name
            data += content
            count += 1
        if not count:
            return
        data += hashlib.sha256(data).digest()
        temp = None
        try:
            with tempfile.NamedTemporaryFile(dir=self.path.parent, delete=False) as f:
                temp = Path(f.name)
                f.write(data)
            if self.path.is_symlink() or (self.path.exists() and
                    (not self.path.is_file() or self.path.stat().st_nlink != 1)):
                raise OSError('unexpected shader cache alias')
            os.replace(temp, self.path)
            self.stats['saved'] = count
        except OSError:
            self.stats['invalid'] = True
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)
