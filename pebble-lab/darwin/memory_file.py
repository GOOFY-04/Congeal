"""Bounded in-memory files shared by Darwin descriptors and stdio streams."""
import io
import posixpath

WRONLY, RDWR, APPEND = 1, 2, 8
CREAT, TRUNC, EXCL = 0x200, 0x400, 0x800
CLOEXEC = 0x1000000
MAX_SIZE = 16 << 20
MODES = {'r': 0, 'w': WRONLY | CREAT | TRUNC, 'a': WRONLY | CREAT | APPEND,
         'r+': RDWR, 'w+': RDWR | CREAT | TRUNC, 'a+': RDWR | CREAT | APPEND}


class FileData(bytearray):
    """Virtual inode attributes follow rename and existing open handles."""
    mode = 0o644


class MemoryFile(io.RawIOBase):
    """Keep an independent offset and a shared inode even after unlink."""
    def __init__(self, data, flags):
        self.data = data
        self.flags = flags & (3 | APPEND)
        self.offset = 0

    def readable(self):
        return self.flags & 3 != WRONLY

    def writable(self):
        return bool(self.flags & 3)

    def seekable(self):
        return True

    def tell(self):
        return self.offset

    def seek(self, offset, whence=0):
        if whence not in (0, 1, 2):
            raise ValueError('invalid seek origin')
        new = (0, self.offset, len(self.data))[whence] + offset
        if not 0 <= new < 1 << 63:
            raise ValueError('invalid seek')
        self.offset = new
        return new

    def read(self, size=-1):
        if not self.readable():
            raise io.UnsupportedOperation('write-only file')
        end = len(self.data) if size < 0 else self.offset+size
        result = bytes(self.data[self.offset:end])
        self.offset += len(result)
        return result

    def write(self, data):
        if not self.writable():
            raise io.UnsupportedOperation('read-only file')
        if not data:
            return 0
        start = len(self.data) if self.flags & APPEND else self.offset
        end = start + len(data)
        if end > MAX_SIZE:
            raise OSError('guest file size limit')
        if start > len(self.data):
            self.data.extend(bytes(start-len(self.data)))
        self.data[start:end] = data
        self.offset = end
        return len(data)

    def truncate(self, size=None):
        size = self.offset if size is None else size
        if not self.writable() or not 0 <= size <= MAX_SIZE:
            raise OSError('invalid guest truncate')
        if size > len(self.data):
            self.data.extend(bytes(size-len(self.data)))
        else:
            del self.data[size:]
        return size


def open_memory(system, path, flags):
    """Return a virtual open file or set Darwin errno. Never open a host path."""
    if flags & ~(3 | APPEND | CREAT | TRUNC | EXCL | CLOEXEC | 0x100) or flags & 3 == 3:
        return system.fail(22, None)
    if path in system.dirs:
        return system.fail(21, None)
    if path in system.readonly or not path.startswith(('/tmp/', system.env['HOME']+'/')):
        return system.fail(13 if flags & (CREAT | TRUNC | 3) else 2, None)
    if flags & TRUNC and not flags & 3:
        return system.fail(22, None)
    if path not in system.files:
        if not flags & CREAT or posixpath.dirname(path) not in system.dirs:
            return system.fail(2, None)
        system.files[path] = FileData()
    elif flags & CREAT and flags & EXCL:
        return system.fail(17, None)
    data = system.files[path]
    if not isinstance(data, FileData):
        system.files[path] = data = FileData(data)
    needed = (0o400, 0o200, 0o600)[flags & 3]
    if data.mode & needed != needed:
        return system.fail(13, None)
    if flags & TRUNC:
        data.clear()
    return MemoryFile(data, flags)
