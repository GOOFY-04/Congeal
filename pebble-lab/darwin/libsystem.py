"""Small Darwin C/C++ ABI for translated ARM64 Mach-O startup.

Arena objects live until VM teardown. No forwarding of host files, process
environment, subprocesses or network traffic.
"""

import io
import posixpath
import re
import struct
import time
from bisect import bisect_left, insort
from image import require
from threads import Threads
from unicorn.arm64_const import (
    UC_ARM64_REG_SP as SP,
    UC_ARM64_REG_X19 as X19,
    UC_ARM64_REG_FP as FP,
    UC_ARM64_REG_LR as LR,
    UC_ARM64_REG_D8 as D8,
)

# The translated guest only ever exchanges jmp_buf with this pair of calls.
PRESERVED = (*range(X19, X19 + 10), FP, LR, SP, *range(D8, D8 + 8))


class FreeSpans:
    """Best fit, then lowest address. Bound the cost of inserting into a fragmented arena."""

    LIMIT = 512

    def __init__(self):
        self.blocks = []
        self.ends = []

    def find(self, size):
        key = (size, 0)
        i = bisect_left(self.ends, key)
        if i < len(self.blocks):
            block = self.blocks[i]
            return block[bisect_left(block, key)]

    def add(self, key):
        if not self.blocks:
            self.blocks.append([key])
            self.ends.append(key)
            return
        i = min(bisect_left(self.ends, key), len(self.blocks) - 1)
        block = self.blocks[i]
        insort(block, key)
        self.ends[i] = block[-1]
        if len(block) > self.LIMIT:
            split = len(block) // 2
            left = block[:split]
            del block[:split]
            self.blocks.insert(i, left)
            self.ends.insert(i, left[-1])

    def remove(self, key):
        i = bisect_left(self.ends, key)
        block = self.blocks[i]
        j = bisect_left(block, key)
        require(block[j] == key, 'guest free span index mismatch')
        block.pop(j)
        if not block:
            del self.blocks[i], self.ends[i]
            return
        self.ends[i] = block[-1]
        if len(block) < self.LIMIT // 4 and len(self.blocks) > 1:
            left = min(i, len(self.blocks) - 2)
            if len(self.blocks[left]) + len(self.blocks[left + 1]) <= self.LIMIT:
                self.blocks[left].extend(self.blocks.pop(left + 1))
                del self.ends[left]


class LibSystem:
    functions = (
        set(
            """
        __cxa_atexit __cxa_guard_acquire __cxa_guard_release __cxa_guard_abort setjmp longjmp
        malloc calloc free _Znwm _Znam _ZdlPv _ZdaPv __error getuid getcwd getenv setenv unsetenv
        __memcpy_chk __memset_chk realloc memchr strcpy strncpy strcat strchr strrchr
        strncmp strstr strtol atof time
        objc_storeStrong objc_retainAutorelease objc_retainAutoreleaseReturnValue
        objc_unsafeClaimAutoreleasedReturnValue objc_opt_new objc_alloc_init objc_opt_respondsToSelector
        stat mkdir chdir fopen fclose fread fwrite fseek ftell fseeko ftello
        feof ferror fputs fputc fflush remove rename
        vsnprintf snprintf sprintf __sprintf_chk fprintf
        localtime_r gmtime mktime sysctl sysctlbyname popen system strerror
        open close mmap munmap read fdopen dlopen dlsym dlclose
        IOServiceMatching IOServiceGetMatchingServices IOIteratorNext IOObjectRelease
        dispatch_semaphore_create dispatch_semaphore_signal dispatch_semaphore_wait
    """.split()
        )
        | Threads.functions
    )

    def __init__(self, cwd='/', resources=None, *, fast_compares=True, timed_slices=False):
        require(cwd.startswith('/'), 'absolute guest working directory')
        self.fast_compares = fast_compares
        self.timed_slices = timed_slices
        self.cwd = cwd
        self.env = {'HOME': '/Users/guest', 'TMPDIR': '/tmp/', 'LANG': 'en_US.UTF-8'}
        self.atexit = []
        self.guards = set()
        self.dirs = {'/', '/Users', '/Users/guest', '/tmp', cwd, posixpath.dirname(cwd)}
        self.files = {}
        self.readonly = {}
        for name, path in (resources or {}).items():
            require(name.startswith('/') and path.is_file(), 'invalid resource')
            self.readonly[name] = path.resolve()
        self.streams = {}
        self.paths = []
        self.fds = {}
        self.mapped = {}
        self.iterators = set()
        self.handles = {}
        # Only guest malloc/new allocations enter this pool. Framework objects
        # and ABI bookkeeping keep their original arena lifetime.
        self.live = {}
        self.spans = FreeSpans()
        self.by_start = {}
        self.by_end = {}
        self.reused_bytes = 0
        # These C and C++ entry points take a single integer argument.
        self.unary_imports = dict.fromkeys(('malloc', '_Znwm', '_Znam'), self._malloc)
        self.unary_imports.update(dict.fromkeys(('free', '_ZdlPv', '_ZdaPv'), self._free))

    @property
    def free_by_size(self):
        return [item for block in self.spans.blocks for item in block]

    def _insert_span(self, p, size):
        self.by_start[p] = size
        self.by_end[p + size] = size
        self.spans.add((size, p))

    def _remove_span(self, p, size):
        del self.by_start[p]
        del self.by_end[p + size]
        self.spans.remove((size, p))

    def _malloc(self, n, zero=False):
        n = max(1, n)
        vm = self.vm
        require(n <= vm.allocation_limit, 'invalid guest allocation size')
        size = (n + 15) & -16
        fit = self.spans.find(size)
        if fit:
            length, p = fit
            self._remove_span(p, length)
            if length > size:
                self._insert_span(p + size, length - size)
            self.reused_bytes += n
            if zero:
                vm.copy_memory(p, 0, n, True)
        else:
            p = vm.alloc(size)
        self.live[p] = size
        vm.sizes[p] = n
        return p

    def _free(self, p):
        if not p:
            return 0
        require(p in self.live, 'invalid guest free')
        size = self.live.pop(p)
        del self.vm.sizes[p]
        left = self.by_end.get(p)
        if left:
            p -= left
            self._remove_span(p, left)
            size += left
        right = self.by_start.get(p + size)
        if right:
            self._remove_span(p + size, right)
            size += right
        self._insert_span(p, size)
        return 0

    def close(self):
        for stream, *_ in self.streams.values():
            stream.close()
        self.streams.clear()
        for stream in self.fds.values():
            stream.close()
        self.fds.clear()

    def attach(self, vm):
        self.vm = vm
        self.get, self.put = vm.abi.get, vm.abi.put
        self.threads = Threads(vm, vm.alloc(4))
        self.tm = vm.alloc(56)
        self.stderr = vm.alloc(160)

    @property
    def errno(self):
        return self.threads.current.errno

    def bind(self, stubs):
        vm = self.vm
        if self.fast_compares:
            from libc_fast import install
            install(vm, stubs)
        self.symbols = dict(stubs)
        for name, p in [('___stdoutp', vm.stdout_file), ('___stderrp', self.stderr)]:
            stubs[name] = vm.bytes(struct.pack('<Q', p))
        stubs['___CFConstantStringClassReference'] = vm.objc.cls('NSString')
        stubs['_kCFAllocatorDefault'] = vm.alloc(8)
        for name in (
            'NSDeviceRGBColorSpace',
            'NSDefaultRunLoopMode',
            'NSWindowDidBecomeKeyNotification',
            'NSWindowDidResizeNotification',
            'NSWindowDidUpdateNotification',
        ):
            stubs['_' + name] = vm.bytes(struct.pack('<Q', vm.kit.nsstring(name)))

    def register(self):
        vm = self.vm
        for (_, name), (addr, n) in vm.image.sections.items():
            if name != '__cfstring':
                continue
            require(n % 32 == 0, 'CFString section size')
            for p in range(addr, addr + n, 32):
                flags, raw, count = self.get(p + 8, 'I'), self.get(p + 16), self.get(p + 24)
                require(count <= 1 << 20 and flags in (0x7C8, 0x7D0), 'unknown CFString storage')
                wide = flags == 0x7D0
                data = bytes(vm.uc.mem_read(raw, count * (2 if wide else 1)))
                vm.objects[p] = ['NSString', data.decode('utf-16-le' if wide else 'utf-8'), 1]

    def fail(self, n, ret=-1):
        self.put(self.errno, 'I', n)
        return ret

    def path(self, addr):
        p = posixpath.normpath(posixpath.join(self.cwd, self.vm.text(addr)))
        if len(self.paths) < 256:
            self.paths.append(p)
        return p

    def stream(self, p):
        if p == self.vm.stdout_file:
            return self.vm.stdout
        if p == self.stderr:
            return self.vm.stderr
        return self.streams[p][0]

    def put_bytes(self, p, raw):
        stream = self.stream(p)
        if isinstance(stream, bytearray):
            require(len(stream) + len(raw) <= 1 << 20, 'console output limit')
            stream.extend(raw)
        else:
            require(self.streams[p][1] and stream.tell() + len(raw) <= 16 << 20, 'guest write limit')
            stream.write(raw)

    def format(self, fmt, ap):
        # Darwin ARM64 passes anonymous arguments in eight-byte stack slots.
        def arg(code='Q'):
            nonlocal ap
            value = self.get(ap, code)
            ap += 8
            return value

        def replace(match):
            if match[0] == '%%':
                return '%'
            flags, width, prec, size, t = match.groups()
            if width == '*':
                width = str(arg('i'))
            if prec == '.*':
                prec = '.' + str(arg('i'))
            require(abs(int(width or 0)) <= 65536 and int(prec[1:] or 0) <= 1024, 'format too large')
            if t == 's':
                addr = arg()
                value = self.vm.text(addr) if addr else '(null)'
            elif t == 'p':
                return hex(arg())
            elif t in 'feEgGF':
                value = arg('d')
            else:
                code = 'q' if size in ('l', 'll', 'z', 't', 'j') else 'i'
                value = arg(code if t in 'di' else code.upper())
            return ('%' + flags + width + prec + t) % value

        pat = r'%%|%([-+ #0]*)(\d+|\*|)(\.(?:\d+|\*)|)(hh|ll|[lzthj]|)([scdiouxXpfeEgGF])'
        fmt = self.vm.text(fmt)
        require('%' not in re.sub(pat, '', fmt), 'unsupported printf format ' + fmt)
        return re.sub(pat, replace, fmt).encode()

    def call(self, name, a, b, c, d, e, f, g, h):
        vm = self.vm
        text, read, write = vm.text, vm.uc.mem_read, vm.uc.mem_write
        if name == 'setjmp':
            self.put(a, 'Q' * len(PRESERVED), *vm.uc.reg_read_batch(PRESERVED))
            return 0
        if name == 'longjmp':
            values = struct.unpack('<' + 'Q' * len(PRESERVED), read(a, len(PRESERVED) * 8))
            for reg, value in zip(PRESERVED, values):
                vm.uc.reg_write(reg, value)
            return (b & 0xFFFFFFFF) or 1
        if name == '__cxa_atexit':
            require(
                any(s.address <= a < s.address + s.filesz and s.prot & 4 for s in vm.image.segments),
                'invalid C++ destructor',
            )
            self.atexit.append((a, b, c))
            return 0
        if name.startswith('__cxa_guard_'):
            if name.endswith('acquire'):
                if self.get(a, 'B'):
                    return 0
                require(a not in self.guards, 'recursive static initialization')
                self.guards.add(a)
                return 1
            self.guards.remove(a)
            if name.endswith('release'):
                self.put(a, 'B', 1)
            return 0
        if name in self.unary_imports:
            return self.unary_imports[name](a)
        if name == 'calloc':
            return self._malloc(a * b, zero=True)
        if name == 'realloc':
            require(not a or a in self.live, 'invalid guest realloc')
            p = self._malloc(b)
            if a and b:
                vm.copy_memory(p, a, min(vm.sizes[a], b))
            self._free(a)
            return p
        if name in ('__memcpy_chk', '__memset_chk'):
            require(c <= d, 'checked copy overflow')
            return vm.service(name[2:-4], a, b, c, d, e, f, g, h)
        if name == '__error':
            return self.errno
        if name == 'time':
            now = int(time.time())
            if a:
                self.put(a, 'Q', now)
            return now
        if name in ('localtime_r', 'gmtime'):
            t = (time.localtime if name == 'localtime_r' else time.gmtime)(self.get(a, 'q'))
            p = b if name == 'localtime_r' else self.tm
            offset = 0 if name == 'gmtime' else -(time.altzone if t.tm_isdst else time.timezone)
            self.put(
                p,
                '9i4xqQ',
                t.tm_sec,
                t.tm_min,
                t.tm_hour,
                t.tm_mday,
                t.tm_mon - 1,
                t.tm_year - 1900,
                (t.tm_wday + 1) % 7,
                t.tm_yday - 1,
                t.tm_isdst,
                offset,
                vm.bytes(('UTC' if not offset else time.tzname[t.tm_isdst]).encode() + bytes(1)),
            )
            return p
        if name == 'mktime':
            s, m, h, day, mon, y, wd, yd, dst = struct.unpack('<9i', read(a, 36))
            return int(time.mktime((y + 1900, mon + 1, day, h, m, s, (wd + 6) % 7, yd + 1, dst)))
        if name == 'getuid':
            return 501
        if name == 'dispatch_semaphore_create':
            if a >> 63:
                return 0
            return vm.obj('OS_dispatch_semaphore', dict(count=a))
        if name in ('dispatch_semaphore_signal', 'dispatch_semaphore_wait'):
            state = vm.handle(a, 'OS_dispatch_semaphore')
            if name == 'dispatch_semaphore_signal':
                if self.threads.wake(('semaphore', a)):
                    return 1
                state['count'] += 1
            elif state['count']:
                state['count'] -= 1
            elif not b:
                return 49
            elif b == (1 << 64) - 1:
                self.threads.pause('semaphore', a)
            else:
                raise NotImplementedError('timed semaphore wait')
            return 0
        if name == 'dlopen':
            path = text(a) if a else ''
            for img in vm.image.images:
                if not path or path == img.install_name or path in img.libs:
                    p = vm.alloc(8)
                    self.handles[p] = img
                    return p
            vm.trace.append('unavailable guest library ' + path)
            return 0
        if name == 'dlsym':
            key = '_' + text(b)
            if a in self.handles:
                return self.handles[a].exports.get(key, self.symbols.get(key, 0))
            if a == (1 << 64) - 2:
                return self.symbols.get(key, 0)
            return 0
        if name == 'dlclose':
            return 0 if self.handles.pop(a, None) else -1
        # There is no Darwin IORegistry or Apple performance counter provider
        # on Windows. Allow the caller to enumerate the empty result.
        if name == 'IOServiceMatching':
            return vm.obj('NSDictionary', dict(IOProviderClass=text(a)))
        if name == 'IOServiceGetMatchingServices':
            vm.handle(b, 'NSDictionary')
            vm.ref(b, -1)
            token = next(i for i in range(1, 4096) if i not in self.iterators)
            self.iterators.add(token)
            self.put(c, 'I', token)
            return 0
        if name == 'IOIteratorNext':
            require(a in self.iterators, 'invalid iterator')
            return 0
        if name == 'IOObjectRelease':
            self.iterators.remove(a)
            return 0
        if name == 'strerror':
            import os

            return vm.bytes(os.strerror(a).encode() + b'\0')
        if name in ('popen', 'system'):
            vm.trace.append('subprocess denied: ' + text(a)[:100] if a else 'no shell')
            return self.fail(1, 0 if name == 'popen' or not a else -1)
        if name in ('sysctl', 'sysctlbyname'):
            if name == 'sysctl':
                if b != 2:
                    return self.fail(2)
                mib = struct.unpack('<2I', read(a, 8))
                key = {
                    (6, 1): 'hw.machine',
                    (6, 2): 'hw.model',
                    (6, 3): 'hw.ncpu',
                    (6, 7): 'hw.pagesize',
                    (6, 25): 'hw.activecpu',
                }.get(mib)
                b, c, d = c, d, e
            else:
                key = text(a)
            if d:
                return self.fail(1)
            # Only one translated CPU context can execute at any instant.
            props = {
                'hw.model': 'ReverseMolten (Windows x64)',
                'hw.machine': 'arm64',
                'machdep.cpu.brand_string': 'Translated ARM64',
                'hw.ncpu': 1,
                'hw.logicalcpu': 1,
                'hw.physicalcpu': 1,
                'hw.activecpu': 1,
                'hw.pagesize': 16384,
                'hw.optional.arm64': 1,
                'hw.optional.neon': 1,
            }
            value = props.get(key)
            if value is None:
                return self.fail(2)
            raw = value.encode() + b'\0' if isinstance(value, str) else struct.pack('<I', value)
            size = self.get(c)
            self.put(c, 'Q', len(raw))
            if b and size < len(raw):
                return self.fail(12)
            if b:
                write(b, raw)
            return 0
        if name == 'open':
            path = self.path(a)
            if path not in self.readonly:
                return self.fail(2)
            if b:
                return self.fail(13)
            fd = next(n for n in range(3, 256) if n not in self.fds)
            self.fds[fd] = self.readonly[path].open('rb')
            return fd
        if name == 'close':
            if a not in self.fds:
                return self.fail(9)
            self.fds.pop(a).close()
            return 0
        if name == 'read':
            if a not in self.fds:
                return self.fail(9)
            require(c <= 64 << 20, 'oversized read')
            raw = self.fds[a].read(c)
            if raw:
                write(b, raw)
            return len(raw)
        if name == 'fdopen':
            if a not in self.fds:
                return self.fail(9, 0)
            if text(b) not in ('r', 'rb'):
                return self.fail(13, 0)
            handle = vm.alloc(160)
            self.streams[handle] = [self.fds.pop(a), False, '', False]
            return handle
        if name == 'mmap':
            # Map a guest-private copy. Changes never reach the resource.
            if a or not 0 < b <= 256 << 20 or c & ~3 or d not in (1, 2, 0x1002):
                return self.fail(22)
            length = (b + 16383) & ~16383
            base = vm.page
            if base + length > 0x520000000:
                return self.fail(12)
            if d != 0x1002 and e not in self.fds:
                return self.fail(9)
            vm.uc.mem_map(base, length, c)
            vm.page += length
            if d != 0x1002:
                file = self.fds[e]
                pos = file.tell()
                file.seek(f)
                for i in range(0, b, 1 << 20):
                    data = file.read(min(1 << 20, b - i))
                    if not data:
                        break
                    write(base + i, data)
                file.seek(pos)
            self.mapped[base] = length
            return base
        if name == 'munmap':
            if self.mapped.get(a) != (b + 16383) & ~16383:
                return self.fail(22)
            vm.uc.mem_unmap(a, self.mapped.pop(a))
            return 0
        if name in ('vsnprintf', 'snprintf', 'sprintf', '__sprintf_chk', 'fprintf'):
            ap = vm.uc.reg_read(SP)
            if name == 'fprintf':
                raw = self.format(b, ap)
                self.put_bytes(a, raw)
                return len(raw)
            if name == '__sprintf_chk':
                b, c = c, d
            if name == 'sprintf':
                b, c = 4096, b
            raw = self.format(c, d if name == 'vsnprintf' else ap)
            if b:
                write(a, raw[: b - 1] + b'\0')
            return len(raw)
        if name in ('stat', 'mkdir', 'chdir', 'fopen', 'remove', 'rename'):
            path = self.path(a)
            isdir = path in self.dirs
            exists = isdir or path in self.files or path in self.readonly
            writable = path.startswith(('/Users/guest/', '/tmp/')) and path not in self.readonly
            if name == 'stat':
                if not exists:
                    return self.fail(2)
                size = (
                    self.readonly[path].stat().st_size
                    if path in self.readonly
                    else len(self.files.get(path, b''))
                )
                buf = bytearray(144)
                struct.pack_into('<IHHQII', buf, 0, 1, 0o40755 if isdir else 0o100644, 1, 2, 501, 20)
                struct.pack_into('<qqi', buf, 96, size, (size + 511) // 512, 4096)
                write(b, bytes(buf))
                return 0
            if name == 'mkdir':
                if exists:
                    return self.fail(17)
                if not writable:
                    return self.fail(13)
                if posixpath.dirname(path) not in self.dirs:
                    return self.fail(2)
                self.dirs.add(path)
                return 0
            if name == 'chdir':
                if not isdir:
                    return self.fail(2)
                self.cwd = path
                return 0
            if name in ('remove', 'rename'):
                if path not in self.files:
                    return self.fail(2)
                if name == 'rename':
                    dest = self.path(b)
                    if not dest.startswith(('/Users/guest/', '/tmp/')):
                        return self.fail(13)
                    self.files[dest] = self.files.pop(path)
                else:
                    del self.files[path]
                return 0
            mode = text(b).replace('b', '')
            require(mode in ('r', 'w', 'a', 'r+', 'w+', 'a+'), 'file mode ' + mode)
            if mode.startswith('r') and not exists:
                return self.fail(2, 0)
            if isdir or (mode != 'r' and not writable):
                return self.fail(13, 0)
            if path in self.readonly:
                stream = self.readonly[path].open('rb')
            else:
                if mode.startswith('w') or path not in self.files:
                    self.files[path] = b''
                stream = io.BytesIO(b'' if mode.startswith('w') else self.files.get(path, b''))
                if mode.startswith('a'):
                    stream.seek(0, 2)
            handle = vm.alloc(160)
            self.streams[handle] = [stream, mode != 'r', path, False]
            return handle
        if name == 'fflush':
            for ptr, (stream, writable, path, _) in self.streams.items():
                if writable and a in (0, ptr):
                    self.files[path] = stream.getvalue()
            return 0
        if name == 'fclose':
            stream, writable, path, _ = self.streams.pop(a)
            if writable:
                self.files[path] = stream.getvalue()
            stream.close()
            return 0
        if name in ('ftell', 'ftello'):
            return self.stream(a).tell()
        if name in ('fseek', 'fseeko'):
            try:
                self.stream(a).seek(b - (1 << 64) if b >> 63 else b, c)
            except (OSError, ValueError):
                return self.fail(22)
            self.streams[a][3] = False
            return 0
        if name == 'feof':
            return int(self.streams[a][3])
        if name == 'ferror':
            return 0
        if name in ('fread', 'fwrite'):
            if not b or not c:
                return 0
            require(b * c <= 64 << 20, 'oversized stream transfer')
            if name == 'fwrite':
                self.put_bytes(d, bytes(read(a, b * c)))
                return c
            raw = self.stream(d).read(b * c)
            if raw:
                write(a, raw)
            if len(raw) < b * c:
                self.streams[d][3] = True
            return len(raw) // b
        if name in ('fputs', 'fputc'):
            self.put_bytes(b, text(a).encode() if name == 'fputs' else bytes([a & 255]))
            return 0 if name == 'fputs' else a & 255
        if name == 'getcwd':
            raw = self.cwd.encode() + b'\0'
            if b and b < len(raw):
                return self.fail(34, 0)
            if not a:
                return vm.bytes(raw)
            if not b:
                return self.fail(22, 0)
            write(a, raw)
            return a
        if name == 'getenv':
            val = self.env.get(text(a))
            return 0 if val is None else vm.bytes(val.encode() + b'\0')
        if name == 'setenv':
            if c or text(a) not in self.env:
                self.env[text(a)] = text(b)
            return 0
        if name == 'unsetenv':
            self.env.pop(text(a), None)
            return 0
        if name in Threads.functions:
            return self.threads.call(name, a, b, c, d)
        if name == 'memchr':
            require(c <= 64 << 20, 'oversized memchr')
            i = bytes(read(a, c)).find(bytes([b & 255]))
            return 0 if i < 0 else a + i
        if name in ('strcpy', 'strcat', 'strncpy'):
            data = vm.cstring(b) + b'\0'
            if name == 'strncpy':
                require(c <= 1 << 20, 'oversized strncpy')
                data = data[:c].ljust(c, b'\0')
            if data:
                write(a + (len(vm.cstring(a)) if name == 'strcat' else 0), data)
            return a
        if name in ('strchr', 'strrchr', 'strstr'):
            s = vm.cstring(a) + b'\0'
            t = vm.cstring(b) if name == 'strstr' else bytes([b & 255])
            i = s.rfind(t) if name == 'strrchr' else s.find(t)
            return 0 if i < 0 else a + i
        if name == 'strncmp':
            require(c <= 1 << 20, 'oversized strncmp')
            for i in range(c):
                x, y = self.get(a + i, 'B'), self.get(b + i, 'B')
                if x != y or not x:
                    return x - y
            return 0
        if name == 'strtol':
            s = text(a)
            i = len(s) - len(s.lstrip())
            sign = -1 if s[i : i + 1] == '-' else 1
            if s[i : i + 1] in ('-', '+'):
                i += 1
            if c in (0, 16) and s[i : i + 2].lower() == '0x':
                c, i = 16, i + 2
            if not c:
                c = 8 if s[i : i + 1] == '0' else 10
            require(2 <= c <= 36, 'strtol base')
            j = i
            while i < len(s) and s[i].lower() in '0123456789abcdefghijklmnopqrstuvwxyz'[:c]:
                i += 1
            if b:
                self.put(b, 'Q', a + (i if i > j else 0))
            value = sign * int(s[j:i], c) if i > j else 0
            if not -(1 << 63) <= value < 1 << 63:
                self.put(self.errno, 'I', 34)
            return min(max(value, -(1 << 63)), (1 << 63) - 1)
        if name == 'atof':
            return vm.kit._return_doubles(float(text(a)))
        if name == 'objc_storeStrong':
            old = self.get(a)
            self.put(a, 'Q', vm.ref(b, 1))
            vm.ref(old, -1)
            return 0
        if name.startswith('objc_retainAutorelease'):
            return vm.autorelease(vm.ref(a, 1))
        if name == 'objc_unsafeClaimAutoreleasedReturnValue':
            return a
        if name == 'objc_opt_respondsToSelector':
            if not a:
                return 0
            sel = text(b)
            if vm.objc.resolve(a, sel):
                return 1
            kind, value, _ = vm.objects[a]
            if kind == 'Class' and value == 'NSCursor':
                return int(
                    sel in getattr(vm.kit, 'cursors', {}) or sel in ('hide', 'unhide', 'arrowCursor')
                )
            if sel in ('class', 'retain', 'release', 'autorelease'):
                return 1
            raise NotImplementedError('respondsToSelector ' + kind + ' ' + sel)
        if name in ('objc_opt_new', 'objc_alloc_init'):
            p = vm.service('objc_alloc', a, 0, 0, 0, 0, 0, 0, 0)
            return vm.dispatch(False, p, vm.objc.sel('init'), 0, 0, 0, 0, 0, 0)
        raise NotImplementedError(name)
