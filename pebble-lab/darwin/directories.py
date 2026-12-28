"""Darwin arm64 directory streams over the indexed guest namespace only."""
import posixpath
import secrets
import struct
from dataclasses import dataclass

FUNCTIONS = {
    'opendir', 'closedir', 'fdopendir', 'readdir', 'readdir_r', 'rewinddir', 'dirfd', 'fchdir',
    'telldir', 'seekdir', 'getattrlistbulk', 'fstatat', 'alphasort', 'scandir', 'mkdtemp', 'rmdir', 'readlink', 'readlinkat',
}


@dataclass
class Cursor:
    fd: int
    entries: list
    index: int = 0


def next_fd(system):
    return next((i for i in range(3, system.nofile[0]) if i not in system.fds and i not in system.dir_fds), None)


def open_fd(system, path):
    if path not in system.dirs:
        return system.fail(20 if path in system.readonly or path in system.files else 2)
    fd = next_fd(system)
    if fd is None:
        return system.fail(24)
    system.dir_fds[fd] = path
    return fd


def _snapshot(system, path):
    prefix = path.rstrip('/') + '/'
    names = {}
    for items, kind in ((system.dirs, 4), (system.readonly, 8), (system.files, 8)):
        for p in items:
            if p.startswith(prefix):
                name = p[len(prefix):]
                if name and '/' not in name:
                    names[name] = kind
    return [('.', 4), ('..', 4), *sorted(names.items())]


def stat(system, path, out):
    folder = path in system.dirs
    if not folder and path not in system.files and path not in system.readonly:
        return system.fail(2)
    if not out:
        return system.fail(14)
    size = system.readonly[path].stat().st_size if path in system.readonly else len(system.files.get(path, b''))
    buf = bytearray(144)
    # Give each path a stable identity inside the process, never a host file ID.
    inode = system.inodes.setdefault(path, len(system.inodes)+2)
    mode = (0o40000 | system.directory_modes.get(path, 0o755) if folder else
            0o100000 | getattr(system.files.get(path), 'mode', 0o644))
    struct.pack_into('<IHHQII', buf, 0, 1, mode, 1, inode, 501, 20)
    struct.pack_into('<qqi', buf, 96, size, (size + 511) // 512, 4096)
    system.vm.uc.mem_write(out, bytes(buf))
    return 0


def _record(system, path, entry, index, kind):
    raw = entry.encode()
    if len(raw) > 1023:
        return None
    path = posixpath.normpath(posixpath.join(path, entry))
    inode = system.inodes.setdefault(path, len(system.inodes)+2)
    size = (21+len(raw)+1+7) & -8
    buf = struct.pack('<QQHHB', inode, index, size, len(raw), kind) + raw
    return buf.ljust(size, bytes(1))


# Darwin packs fixed fields in bit order with 4-byte alignment. The length
# covers padding to the next 8-byte-aligned record. A successful entry
# omits ATTR_CMN_ERROR, even when the caller requests per-entry errors.
_NAME, _TYPE, _MODTIME, _FLAGS = 1, 8, 0x400, 0x40000
_FILEID, _ERROR, _RETURNED = 0x2000000, 0x20000000, 0x80000000
_BULK_REQUIRED = _NAME | _RETURNED
_BULK_SUPPORTED = _BULK_REQUIRED | _TYPE | _MODTIME | _FLAGS | _FILEID | _ERROR
_TOTALSIZE, _DATALENGTH = 2, 0x200


def _bulk_entry(system, path, entry, kind, common, files):
    folder = kind == 4
    full = posixpath.join(path, entry)
    if folder:
        files = 0
    raw = entry.encode() + bytes(1)
    out = bytearray(struct.pack('<6I', 0, common & ~_ERROR, 0, 0, files, 0))
    ref = len(out)
    out.extend(bytes(8))
    if common & _TYPE:
        out.extend(struct.pack('<I', 2 if folder else 1))
    if common & _MODTIME:
        out.extend(bytes(16))  # virtual timestamps, as in stat()
    if common & _FLAGS:
        out.extend(bytes(4))
    if common & _FILEID:
        inode = system.inodes.setdefault(full, len(system.inodes)+2)
        out.extend(struct.pack('<Q', inode))
    if files:
        size = system.readonly[full].stat().st_size if full in system.readonly else len(system.files.get(full, b''))
        for flag in (_TOTALSIZE, _DATALENGTH):
            if files & flag:
                out.extend(struct.pack('<q', size))
    struct.pack_into('<iI', out, ref, len(out)-ref, len(raw))
    out.extend(raw)
    out.extend(bytes(-len(out) % 8))
    struct.pack_into('<I', out, 0, len(out))
    return out


def _bulk(system, fd, attrs, buf, capacity, options):
    if fd not in system.dir_fds:
        return system.fail(20 if fd in system.fds else 9)
    if not attrs or not buf:
        return system.fail(14)
    count, _, common, volume, dirs, files, fork = struct.unpack('<HH5I', system.vm.uc.mem_read(attrs, 24))
    if (options or count != 5 or volume or dirs or fork or files & ~(_TOTALSIZE | _DATALENGTH)
            or common & ~_BULK_SUPPORTED or common & _BULK_REQUIRED != _BULK_REQUIRED):
        return system.fail(22)
    path = system.dir_fds[fd]
    if fd not in system.bulk_cursors:
        system.bulk_cursors[fd] = Cursor(fd, _snapshot(system, path)[2:])
    cur = system.bulk_cursors[fd]
    output, n = bytearray(), 0
    while cur.index+n < len(cur.entries):
        entry, kind = cur.entries[cur.index+n]
        row = _bulk_entry(system, path, entry, kind, common, files)
        if len(output)+len(row) > capacity:
            if not n:
                return system.fail(34)  # ERANGE leaves the cursor in place
            break
        output.extend(row)
        n += 1
    if output:
        system.vm.uc.mem_write(buf, bytes(output))
        cur.index += n
    return n


def call(system, name, a, b, c, d, e=0):
    if name == 'getattrlistbulk':
        return _bulk(system, a, b, c, d, e)
    if name == 'alphasort':
        left, right = (system.vm.cstring(system.get(p)+21) for p in (a, b))
        return (left > right) - (left < right)
    if name == 'scandir':
        if c or (d and d != system.symbols.get('_alphasort')):
            raise NotImplementedError('custom scandir callback')
        path = system.path(a)
        if path not in system.dirs:
            return system.fail(20 if path in system.readonly or path in system.files else 2)
        items = _snapshot(system, path)
        if d:
            items.sort()
        pointers = []
        for index, (entry, kind) in enumerate(items, 1):
            raw = _record(system, path, entry, index, kind)
            ptr = system._malloc(len(raw)) if raw else 0
            if not ptr:
                for item in pointers:
                    system._free(item)
                return system.fail(12 if raw else 63)
            system.vm.uc.mem_write(ptr, raw)
            pointers.append(ptr)
        head = system._malloc(8*len(pointers))
        if not head:
            for item in pointers:
                system._free(item)
            return system.fail(12)
        system.put(head, str(len(pointers))+'Q', *pointers)
        system.put(b, 'Q', head)
        return len(pointers)
    if name in ('mkdtemp', 'rmdir'):
        raw = system.vm.cstring(a)
        path = system.path(a)
        create = name == 'mkdtemp'
        if create and not raw.endswith(b'XXXXXX'):
            return system.fail(22, 0)
        if not path.startswith(('/tmp/', system.env['HOME'] + '/')):
            return system.fail(13, 0 if create else -1)
        if create:
            if posixpath.dirname(path) not in system.dirs:
                return system.fail(2, 0)
            for _ in range(128):
                suffix = secrets.token_hex(3)
                candidate = path[:-6]+suffix
                if all(candidate not in items for items in (system.dirs, system.files, system.readonly)):
                    system.vm.uc.mem_write(a+len(raw)-6, suffix.encode())
                    system.dirs.add(candidate)
                    return a
            return system.fail(17, 0)
        if path not in system.dirs:
            return system.fail(20 if path in system.files or path in system.readonly else 2)
        if path == system.cwd or path in system.dir_fds.values():
            return system.fail(16)
        if len(_snapshot(system, path)) > 2:
            return system.fail(66)
        system.dirs.remove(path)
        system.directory_modes.pop(path, None)
        system.inodes.pop(path, None)
        return 0
    if name in ('readlink', 'readlinkat'):
        path = system.vm.text(a if name == 'readlink' else b)
        if not path.startswith('/'):
            base = system.cwd if name == 'readlink' or a & 0xffffffff == 0xfffffffe else system.dir_fds.get(a)
            if not base:
                return system.fail(9)
            path = posixpath.join(base, path)
        path = posixpath.normpath(path)
        exists = path in system.dirs or path in system.files or path in system.readonly
        # The bundle index excludes symlinks and junctions.
        return system.fail(22 if exists else 2)
    if name == 'fstatat':
        path = system.vm.text(b)
        if (d & 0xffffffff) & ~0x20:  # AT_SYMLINK_NOFOLLOW
            return system.fail(22)
        if not path.startswith('/'):
            base = system.cwd if a & 0xffffffff == 0xfffffffe else system.dir_fds.get(a)
            if not base:
                return system.fail(9)
            path = posixpath.join(base, path)
        return stat(system, posixpath.normpath(path), c)
    if name == 'fchdir':
        if a not in system.dir_fds:
            return system.fail(20 if a in system.fds else 9)
        system.cwd = system.dir_fds[a]
        return 0
    cursors = system.dir_streams
    if name in ('opendir', 'fdopendir'):
        fd = a
        if name == 'opendir':
            fd = open_fd(system, system.path(a))
            if fd < 0:
                return 0
        elif fd not in system.dir_fds or any(s.fd == fd for s in cursors.values()):
            return system.fail(20 if fd in system.fds else 9, 0)
        ptr = system._malloc(16 + 1048)
        if not ptr:
            if name == 'opendir':
                del system.dir_fds[fd]
            return system.fail(12, 0)
        cursors[ptr] = Cursor(fd, _snapshot(system, system.dir_fds[fd]))
        return ptr
    cur = cursors.get(a)
    if not cur:
        return 9 if name == 'readdir_r' else system.fail(9, 0 if name == 'readdir' else -1)
    if name == 'dirfd':
        return cur.fd
    if name == 'closedir':
        del cursors[a], system.dir_fds[cur.fd]
        system.bulk_cursors.pop(cur.fd, None)
        system.fd_flags.pop(cur.fd, None)
        system._free(a)
        return 0
    if name == 'rewinddir':
        cur.entries = _snapshot(system, system.dir_fds[cur.fd])
        cur.index = 0
        return 0
    if name == 'telldir':
        return cur.index
    if name == 'seekdir':
        if b <= len(cur.entries):
            cur.index = b
        return 0
    reentrant = name == 'readdir_r'
    if reentrant:
        if not b or not c:
            return 22
        system.put(c, 'Q', 0)
    if cur.index >= len(cur.entries):
        return 0
    entry, kind = cur.entries[cur.index]
    cur.index += 1
    raw = _record(system, system.dir_fds[cur.fd], entry, cur.index, kind)
    if not raw:
        return 63 if reentrant else system.fail(63, 0)
    ptr = b if reentrant else a+16
    system.vm.uc.mem_write(ptr, raw)
    if reentrant:
        system.put(c, 'Q', ptr)
        return 0
    return ptr
