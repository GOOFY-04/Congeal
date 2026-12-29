"""Bounded in-memory files shared by Darwin descriptors and stdio streams."""
import io
import posixpath

WRONLY, RDWR, APPEND = 1, 2, 8
CREAT, TRUNC, EXCL = 0x200, 0x400, 0x800
CLOEXEC = 0x1000000
MAX_SIZE = 16 << 20
MODES = {'r': 0, 'w': WRONLY | CREAT | TRUNC, 'a': WRONLY | CREAT | APPEND,
         'r+': RDWR, 'w+': RDWR | CREAT | TRUNC, 'a+': RDWR | CREAT | APPEND}


def guest_writer_open(system, guest):
    data = system.files.get(guest)
    return (any(writable and (path == guest or isinstance(stream, MemoryFile) and stream.data is data)
                for stream, writable, path, _ in system.streams.values())
            or any(isinstance(stream, MemoryFile) and stream.writable() and stream.data is data
                   for stream in getattr(system, 'fds', {}).values()))


class FileData(bytearray):
    """Virtual inode attributes follow rename and existing open handles."""
    mode = 0o644
    links = 1
    inode = None


def inode_for(system, path):
    if path not in system.inodes:
        system.inodes[path] = next(system.inode_ids)
    return system.inodes[path]


def file_data(system, path):
    """Promote raw cache and Foundation bytes once, before they can be shared."""
    data = system.files[path]
    if not isinstance(data, FileData):
        system.files[path] = data = FileData(data)
    if data.inode is None:
        data.inode = inode_for(system, path)
    return data


def remove_name(system, path):
    data = system.files.pop(path)
    if isinstance(data, FileData):
        data.links -= 1
    system.inodes.pop(path, None)


def change_name(system, src, dst, *, link):
    """Link or rename a virtual file without exposing host filesystem objects."""
    roots = ('/tmp/', system.env['HOME']+'/')
    if src in system.dirs:
        return system.fail(1 if link else 21)
    if src in system.readonly or not src.startswith(roots):
        return system.fail(13)
    if src not in system.files:
        return system.fail(2)
    if link and (dst in system.dirs or dst in system.files or dst in system.readonly):
        return system.fail(17)
    if dst in system.readonly or not dst.startswith(roots):
        return system.fail(13)
    if dst in system.dirs:
        return system.fail(21)
    if posixpath.dirname(dst) not in system.dirs:
        return system.fail(2)
    data = file_data(system, src)
    if link:
        if data.links >= 32767:
            return system.fail(31)
        data.links += 1
        system.hard_links += 1
    else:
        if system.files.get(dst) is data:
            return 0
        if dst in system.files:
            remove_name(system, dst)
        del system.files[src]
        system.inodes.pop(src, None)
    system.files[dst] = data
    system.inodes[dst] = data.inode
    return 0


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
    data = file_data(system, path)
    needed = (0o400, 0o200, 0o600)[flags & 3]
    if data.mode & needed != needed:
        return system.fail(13, None)
    if flags & TRUNC:
        data.clear()
    return MemoryFile(data, flags)
