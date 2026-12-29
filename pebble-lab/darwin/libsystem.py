"""Small Darwin C/C++ ABI for translated ARM64 Mach-O startup.

Arena objects live until VM teardown. No forwarding of host files, process
environment, subprocesses or network traffic.
"""

import ctypes as ct
import io
from itertools import count
import os
from datetime import datetime, timedelta
import posixpath
import re
import struct
import time
from bisect import bisect_left, insort
from image import require
from threads import Threads
import clocks
import posix_abi
import local_streams
import dyld_images
import directories
import corefoundation
import gpu_registry
from memory_file import (MemoryFile, open_memory, file_data, change_name, remove_name,
                         MODES, MAX_SIZE, CLOEXEC, APPEND)
from unicorn.arm64_const import (
    UC_ARM64_REG_SP as SP,
    UC_ARM64_REG_X19 as X19,
    UC_ARM64_REG_FP as FP,
    UC_ARM64_REG_LR as LR,
    UC_ARM64_REG_D8 as D8,
)

# The translated guest only ever exchanges jmp_buf with this pair of calls.
PRESERVED = (*range(X19, X19 + 10), FP, LR, SP, *range(D8, D8 + 8))


class PipeEnd(io.RawIOBase):
    """One endpoint of a bounded in-process pipe used by guest event loops."""
    def __init__(self, buffer, writer):
        self.buffer = buffer
        self.writer = writer
        self.flags = int(writer)
        self.peer = None

    def deliver(self, system):
        for t in system.threads.threads.values():
            if t.wait[:2] != ('pipe', self):
                continue
            if not self.buffer and not self.peer.closed:
                break
            address, count = t.wait[2:]
            size = min(count, len(self.buffer))
            if size:
                system.vm.uc.mem_write(address, bytes(self.buffer[:size]))
                del self.buffer[:size]
            t.resume_value = size
            t.wait = ()
            system.threads.ready.append(t)


class CharacterInput(io.RawIOBase):
    """A read-only virtual character device. No Windows handle or file."""

    def __init__(self, path):
        self.path = path

    def readable(self):
        return True

    def read(self, size=-1):
        require(0 <= size <= 64 << 20, 'unbounded device read')
        if self.path == '/dev/null':
            return b''
        return bytes(size) if self.path == '/dev/zero' else os.urandom(size)


class FreeSpans:
    """Best fit, then lowest address. Bound the cost of inserting into a fragmented arena."""

    LIMIT = 512

    def __init__(self):
        self.blocks = []
        self.ends = []

    def find(self, size):
        if not self.ends:
            return
        key = (size, 0)
        i = bisect_left(self.ends, key)
        if i < len(self.blocks):
            block = self.blocks[i]
            return block[bisect_left(block, key)]

    def take(self, size, alignment=16):
        """Remove the same span find() would select without searching for it twice."""
        ends = self.ends
        if not ends or ends[-1][0] < size:
            return
        key = (size, 0)
        i = bisect_left(ends, key)
        block = self.blocks[i]
        j = bisect_left(block, key)
        # Preserve the original choice on over-aligned requests. The first
        # candidate stays free if the second search cannot find a fit.
        if alignment != 16 and block[j][1] % alignment:
            key = (size + alignment - 16, 0)
            if ends[-1] < key:
                return
            i = bisect_left(ends, key)
            block = self.blocks[i]
            j = bisect_left(block, key)
        return self._pop(i, block, j)

    def add(self, key):
        if not self.blocks:
            self.blocks.append([key])
            self.ends.append(key)
            return
        if key > self.ends[-1]:
            i = len(self.ends) - 1
            block = self.blocks[i]
            block.append(key)
            self.ends[i] = key
        else:
            i = bisect_left(self.ends, key)
            block = self.blocks[i]
            insort(block, key)
        if len(block) > self.LIMIT:
            split = len(block) // 2
            left = block[:split]
            del block[:split]
            self.blocks.insert(i, left)
            self.ends.insert(i, left[-1])

    def remove(self, key):
        i = bisect_left(self.ends, key)
        require(i < len(self.blocks), 'guest free span index mismatch')
        block = self.blocks[i]
        j = bisect_left(block, key)
        require(j < len(block) and block[j] == key, 'guest free span index mismatch')
        self._pop(i, block, j)

    def _pop(self, i, block, j):
        item = block.pop(j)
        if not block:
            del self.blocks[i], self.ends[i]
            return item
        if j == len(block):
            self.ends[i] = block[-1]
        if len(block) < self.LIMIT // 4 and len(self.blocks) > 1:
            left = min(i, len(self.blocks) - 2)
            if len(self.blocks[left]) + len(self.blocks[left + 1]) <= self.LIMIT:
                self.blocks[left].extend(self.blocks.pop(left + 1))
                del self.ends[left]
        return item


class LibSystem:
    single_map_limit = 512 << 20
    functions = (
        set(
            """
        __cxa_atexit atexit _tlv_atexit pthread_atfork __cxa_guard_acquire __cxa_guard_release __cxa_guard_abort setjmp longjmp _setjmp _longjmp sigsetjmp siglongjmp
        malloc calloc free _Znwm _Znam _ZdlPv _ZdaPv __error getuid getcwd getenv setenv unsetenv
        __memcpy_chk __memset_chk __strcat_chk __strcpy_chk realloc memchr strcpy strncpy strcat strchr strrchr
        strncmp strstr strtol strtoll strtoul strtoull strtoll_l strtoull_l time
        objc_storeWeak objc_loadWeak objc_loadWeakRetained objc_initWeak objc_destroyWeak objc_copyWeak objc_moveWeak
        objc_storeStrong objc_retainAutorelease objc_retainAutoreleaseReturnValue
        objc_unsafeClaimAutoreleasedReturnValue objc_opt_new objc_alloc_init objc_opt_respondsToSelector
        stat lstat mkdir chdir fopen fopen$DARWIN_EXTSN fclose fread fwrite fseek ftell fseeko ftello rewind
        flockfile ftrylockfile funlockfile __srget fgetpos fsetpos fgets
        _availability_version_check __assert_rtn
        feof ferror fputs putc fputc fputwc fflush remove rename link unlink fsync ftruncate chmod
        vsnprintf snprintf snprintf_l vsnprintf_l sprintf __sprintf_chk fprintf NSLog
        localtime localtime_r gmtime gmtime_r tzset strftime strftime_l mktime difftime sysctl sysctlbyname popen system strerror strerror_r
        pthread_jit_write_protect_np sys_icache_invalidate
        open close dup flock pipe write mmap munmap mprotect posix_madvise madvise vm_allocate vm_deallocate read fdopen dlopen dlsym dlclose dlerror
        IOServiceMatching IOServiceGetMatchingServices IOIteratorNext IOObjectRelease IODisplayCreateInfoDictionary
        alcIsExtensionPresent alcOpenDevice AudioComponentFindNext AudioComponentInstanceDispose
        AudioOutputUnitStop AudioUnitUninitialize AudioOutputUnitStart AudioUnitInitialize
        AudioHardwareAddPropertyListener AudioHardwareRemovePropertyListener AudioHardwareGetProperty AudioHardwareGetPropertyInfo
        AudioObjectAddPropertyListener AudioObjectRemovePropertyListener AudioObjectGetPropertyData AudioObjectGetPropertyDataSize
        IORegistryEntryGetChildIterator IORegistryEntryCreateCFProperties IORegistryEntryGetRegistryEntryID
        KextManagerCreateURLForBundleIdentifier KextManagerCopyLoadedKextInfo
        IORegistryEntrySearchCFProperty IORegistryEntryFromPath IORegistryEntryCreateCFProperty IOMasterPort IOMainPort IOServiceGetMatchingService IORegistryEntryIDMatching
        dispatch_time dispatch_walltime dispatch_semaphore_create dispatch_semaphore_signal dispatch_semaphore_wait
    """.split()
        )
        | Threads.functions
        | dyld_images.FUNCTIONS
        | directories.FUNCTIONS
        | posix_abi.FUNCTIONS
        | corefoundation.FUNCTIONS
    )

    def __init__(self, cwd='/', resources=None, *, fast_compares=True, timed_slices=False):
        require(cwd.startswith('/'), 'absolute guest working directory')
        self.fast_compares = fast_compares
        self.timed_slices = timed_slices
        self.cwd = cwd
        self.macos_version = (13, 0, 0)
        marker = cwd.find('.app/Contents')
        self.bundle = cwd[:marker+4] if marker >= 0 else None
        self.bundle_info = {}
        self.guest_cpus = 1
        self.utf8_strings = {}
        self.owned_dicts = set()
        self.pointer_dicts = set()
        self.env = {'HOME': '/Users/guest', 'TMPDIR': '/tmp/', 'LANG': 'en_US.UTF-8'}
        self.atexit = []
        self.cpu_start_ns = time.process_time_ns()
        self.atfork = []
        self.image_names = {}
        self.hash_contexts = {}
        self.guards = set()
        self.dirs = {'/', '/Users', '/Users/guest', '/tmp', cwd, posixpath.dirname(cwd)}
        self.dirs.update('/Users/guest/' + suffix for suffix in (
            'Library', 'Library/Caches', 'Library/Application Support', 'Documents', 'Downloads'))
        self.files = {}
        self.directory_modes = {}
        self.readonly = {}
        for name, path in (resources or {}).items():
            require(name.startswith('/') and path.is_file(), 'invalid resource')
            self.readonly[name] = path.resolve()
            parent = posixpath.dirname(name)
            while parent and parent != '/':
                self.dirs.add(parent)
                if parent == posixpath.dirname(parent):
                    break
                parent = posixpath.dirname(parent)
        self.streams = {}
        self.file_locks = {}
        self.advisory_locks = {}
        self.read_window = None
        self.last_small_read = 0
        self.pushback = {}
        self.paths = []
        self.fds = {}
        self.loopback = None
        self.dir_fds, self.dir_streams, self.inodes = {}, {}, {}
        self.inode_ids = count(2)
        self.hard_links = 0
        self.bulk_cursors = {}
        self.nofile = (256, 4096)  # (soft, hard), guest descriptors only
        self.stream_fds = {}
        self.fd_flags = {}
        self.mapped = {}
        self.anonymous_maps = set()
        self.reservations = set()  # PROT_NONE initially has no Unicorn backing
        self.reserved_peak = 0
        self.sparse = None
        self.large_file_maps = set()
        self.guest_jit = False
        self.jit_ranges = set()
        self.jit_spans = None
        self.jit_batches = self.jit_fallbacks = 0
        self.jit_maps = self.jit_flushes = 0
        self.borrowed = {}
        self.map_free = []
        self.map_limit = 512 << 20
        self.map_end = 0x600000000
        self.vm_region_limit = None
        self.file_map_limit = 2 << 30
        self.large_read_bytes = 0
        self.map_live = self.map_peak = 0
        self.iterators = set()
        self.gpu_iterators = {}
        self.gpu_ports = {}
        self.handles = {}
        self.zones = {}
        self.zone_allocations = {}
        self.default_zone = 0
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

    def _malloc(self, n, zero=False, alignment=16):
        if n < 1:
            n = 1
        vm = self.vm
        if n > vm.allocation_limit:
            raise ValueError('invalid guest allocation size')
        size = (n + 15) & -16
        fit = self.spans.take(size, alignment)
        if fit:
            length, p = fit
            del self.by_start[p], self.by_end[p + length]
            if alignment != 16 and (padding := (-p) % alignment):
                self._insert_span(p, padding)
                p += padding
                length -= padding
            if length > size:
                self._insert_span(p + size, length - size)
            self.reused_bytes += n
            if zero:
                vm.copy_memory(p, 0, n, True)
        else:
            p = vm.alloc(size) if alignment == 16 else vm.alloc(size, alignment)
        self.live[p] = size
        vm.sizes[p] = n
        return p

    def _free(self, p):
        if not p:
            return 0
        if p in self.borrowed:
            raise ValueError('free while borrowed by Metal')
        size = self.live.pop(p, None)
        if size is None:
            raise ValueError('invalid guest free')
        if self.zone_allocations:
            self.zone_allocations.pop(p, None)
        del self.vm.sizes[p]
        left = self.by_end.get(p)
        right = self.by_start.get(p + size)
        # Extending the largest free span cannot move it earlier in
        # (size, address) order. A long run of adjacent frees therefore
        # needs no sorted insertion, removal or block split.
        if (left or right) and not (left and right):
            length = left or right
            start = p - left if left else p + size
            if self.spans.ends[-1] == (length, start):
                del self.by_start[start], self.by_end[start + length]
                if left:
                    p = start
                size += length
                self.by_start[p] = self.by_end[p + size] = size
                self.spans.ends[-1] = self.spans.blocks[-1][-1] = (size, p)
                return 0
        if left:
            p -= left
            self._remove_span(p, left)
            size += left
        if right:
            self._remove_span(p + size, right)
            size += right
        self._insert_span(p, size)
        return 0

    def close(self):
        self.finish_read_window()
        for stream, *_ in self.streams.values():
            stream.close()
        self.streams.clear()
        self.file_locks.clear()
        self.advisory_locks.clear()
        self.pushback.clear()
        for stream in self.fds.values():
            stream.close()
        self.fds.clear()
        self.dir_fds.clear()
        self.bulk_cursors.clear()
        self.dir_streams.clear()
        self.stream_fds.clear()
        self.fd_flags.clear()

    def attach(self, vm):
        self.vm = vm
        self.get, self.put = vm.abi.get, vm.abi.put
        self.threads = Threads(vm, vm.alloc(4))
        self.threads.publish_tsd = True
        self.tm = vm.alloc(56)
        self.stderr = vm.alloc(160)
        self.stdin = vm.alloc(160)
        self.streams[self.stdin] = [io.BytesIO(vm.stdin), False, '', False]

    @property
    def errno(self):
        return self.threads.current.errno

    def bind(self, stubs):
        vm = self.vm
        if self.fast_compares:
            from libc_fast import install
            install(vm, stubs)
        self.symbols = dict(stubs)
        imports = set(getattr(getattr(vm, 'image', None), 'binds', {}).values())
        if '_kCFCoreFoundationVersionNumber' in imports:
            # Guest API generation markers, independent of the host OS.
            version = {13: 1953.0, 14: 2048.0}[self.macos_version[0]]
            stubs['_kCFCoreFoundationVersionNumber'] = vm.bytes(struct.pack('<d', version))
        for key, value in (('_vm_page_size', 16384), ('_vm_page_mask', 16383)):
            if key in imports:
                stubs[key] = vm.bytes(struct.pack('<Q', value))
        for key in ('kCFURLVolumeIsEjectableKey', 'kCFURLVolumeIsLocalKey', 'kCFURLVolumeLocalizedNameKey',
                    'kLSSharedFileListFavoriteItems'):
            if '_' + key in imports:
                stubs['_' + key] = vm.bytes(struct.pack('<Q', vm.obj('NSString', key)))
        if '_sys_signame' in imports:
            signals = ('0 HUP INT QUIT ILL TRAP ABRT EMT FPE KILL BUS SEGV SYS PIPE ALRM TERM URG STOP TSTP '
                       'CONT CHLD TTIN TTOU IO XCPU XFSZ VTALRM PROF WINCH INFO USR1 USR2').split()
            stubs['_sys_signame'] = vm.bytes(struct.pack('<32Q', *(vm.bytes(x.encode()+bytes(1)) for x in signals)))
        if '__os_log_default' in imports:
            stubs['__os_log_default'] = vm.obj('OS_os_log', ('', ''))
        self.environ_ptr = stubs['_environ'] = vm.alloc(8)
        self.optind = stubs['_optind'] = vm.bytes(struct.pack('<I', 1))
        self.optarg = stubs['_optarg'] = vm.alloc(8)
        self.optpos = 0
        locale = self.runes = stubs['__DefaultRuneLocale'] = vm.bytes(posix_abi.rune_locale())
        stubs['__CurrentRuneLocale'] = vm.bytes(struct.pack('<Q', locale))
        for name, p in [('___stdoutp', vm.stdout_file), ('___stderrp', self.stderr), ('___stdinp', self.stdin)]:
            stubs[name] = vm.bytes(struct.pack('<Q', p))
        stubs['___CFConstantStringClassReference'] = vm.objc.cls('NSString')
        stubs['_kCFAllocatorDefault'] = vm.alloc(8)
        stubs['_kIOMasterPortDefault'] = stubs['_kIOMainPortDefault'] = vm.alloc(4)
        stubs['_mach_task_self_'] = vm.bytes(struct.pack('<I', 0x101))
        # Darwin arm64 exposes fenv_t objects directly, in FPSR, FPCR order.
        stubs['__FE_DFL_ENV'] = vm.bytes(struct.pack('<QQ', 0, 0))
        stubs['__FE_DFL_DISABLE_DENORMS_ENV'] = vm.bytes(struct.pack('<QQ', 0, 1 << 24))
        stubs['_bootstrap_port'] = vm.alloc(4)  # MACH_PORT_NULL
        for value in (True, False):
            symbol = '_kCFBoolean' + str(value)
            boolean = vm.obj('NSNumber', value)
            stubs[symbol] = vm.bytes(struct.pack('<Q', boolean))
            stubs['__' + symbol] = boolean
        self.cf_array_callbacks = stubs['_kCFTypeArrayCallBacks'] = vm.alloc(40)
        if {'_tzname', '_timezone', '_daylight'}.intersection(imports):
            stubs['_timezone'] = vm.bytes(struct.pack('<q', time.timezone))
            stubs['_daylight'] = vm.bytes(struct.pack('<i', time.daylight))
            zones = [vm.bytes(z.encode('utf-8') + bytes(1)) for z in time.tzname]
            stubs['_tzname'] = vm.bytes(struct.pack('<QQ', *zones))
        self.cf_callbacks = tuple(vm.alloc(64) for _ in range(2))
        stubs['_kCFTypeDictionaryKeyCallBacks'], stubs['_kCFTypeDictionaryValueCallBacks'] = self.cf_callbacks
        self.null_allocator = vm.alloc(16)
        stubs['_kCFAllocatorNull'] = vm.bytes(struct.pack('<Q', self.null_allocator))
        for name in (
            'NSDeviceRGBColorSpace',
            'kCFLocaleCountryCode', 'kCFLocaleLanguageCode', 'kCFLocaleScriptCode',
            'NSDefaultRunLoopMode',
            'NSWindowDidBecomeKeyNotification',
            'NSWindowDidResizeNotification',
            'NSWindowDidUpdateNotification',
            'NSWindowWillCloseNotification',
            'NSWindowDidMoveNotification',
            'NSWindowDidResignKeyNotification',
            'NSApplicationDidBecomeActiveNotification',
            'NSTextInputContextKeyboardSelectionDidChangeNotification',
            'NSAccessibilityAnnouncementRequestedNotification',
            'NSAccessibilityLayoutChangedNotification',
        ):
            if '_' + name not in stubs:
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
        self._constant_objects()

    def _constant_objects(self):
        # Clang's arm64 constant literals. Decode numbers before containers
        # so keys and scalar values are independent of section order.
        vm = self.vm
        for (_, name), (addr, n) in vm.image.sections.items():
            if name not in ('__objc_intobj', '__objc_floatobj', '__objc_doubleobj'):
                continue
            stride = 24 if name == '__objc_intobj' else 16
            require(n % stride == 0, 'invalid constant number section')
            for p in range(addr, addr+n, stride):
                if stride == 24:
                    encoding = self.get(self.get(p+8), 'B')
                    fmt = {'c': 'b', 's': 'h', 'i': 'i', 'l': 'q', 'q': 'q', 'b': '?'}
                    letter = chr(encoding)
                    require(letter.lower() in fmt, 'invalid constant integer encoding')
                    code = fmt[letter.lower()]
                    value = self.get(p+16, code.upper() if letter.isupper() else code)
                else:
                    value = self.get(p+8, 'f' if name == '__objc_floatobj' else 'd')
                vm.objects[p] = ['NSNumber', value, 1]
        for (_, name), (addr, n) in vm.image.sections.items():
            if name not in ('__objc_dictobj', '__objc_arrayobj'):
                continue
            stride = 40 if name == '__objc_dictobj' else 24
            require(n % stride == 0, 'invalid constant collection section')
            for p in range(addr, addr+n, stride):
                off = p+16 if stride == 40 else p+8
                count, entries = self.get(off), self.get(off+8)
                require(count <= 65536, 'oversized constant collection')
                if stride == 40:
                    values = self.get(p+32)
                    value = {vm.handle(self.get(entries+8*i), 'NSString'): self.get(values+8*i)
                             for i in range(count)}
                    vm.objects[p] = ['NSDictionary', value, 1]
                else:
                    vm.objects[p] = ['NSArray', [self.get(entries+8*i) for i in range(count)], 1]

    def fail(self, n, ret=-1):
        self.put(self.errno, 'I', n)
        return ret

    def _write_calendar(self, seconds, p, local):
        try:
            t = (time.localtime if local else time.gmtime)(seconds)
        except (OSError, OverflowError, ValueError):
            # The Windows CRT rejects pre-epoch dates and years above
            # 3000. Preserve Gregorian dates with the standard UTC offset
            # when the host has no daylight-saving rules for this range.
            try:
                stamp = datetime(1970, 1, 1) + timedelta(seconds=seconds - (time.timezone if local else 0))
            except OverflowError:
                return self.fail(84, 0)  # EOVERFLOW
            t = time.struct_time((*stamp.timetuple()[:8], 0))
        offset = -(time.altzone if t.tm_isdst else time.timezone) if local else 0
        zone = 'UTC' if not offset else time.tzname[t.tm_isdst]
        if not hasattr(self, 'zone_names'):
            self.zone_names = {}
        if zone not in self.zone_names:
            self.zone_names[zone] = self.vm.bytes(zone.encode() + bytes(1))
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
            self.zone_names[zone],
        )
        return p

    def _release_map(self, vm, a, length):
        i = bisect_left(self.map_free, (a,))
        if i and sum(self.map_free[i-1]) == a:
            i -= 1
            a, n = self.map_free.pop(i)
            length += n
        if i < len(self.map_free) and self.map_free[i][0] == a + length:
            length += self.map_free.pop(i)[1]
        if a + length == vm.page:
            vm.page = a
        else:
            self.map_free.insert(i, (a, length))

    def _large_file_range(self, size, prot, flags, fd, offset):
        # Only an existing read-only mount can exceed the ordinary per-map
        # cap. The aggregate, page-rounded guest budget still applies.
        if prot != 1 or flags not in (1, 2) or size > self.file_map_limit or offset < 0:
            return False
        stream = self.fds.get(fd)
        if not isinstance(stream, io.BufferedReader) or stream.closed or stream.writable():
            return False
        if not any(os.fspath(path) == stream.name for path in self.readonly.values()):
            return False
        try:
            return size <= os.fstat(stream.fileno()).st_size - offset
        except OSError:
            return False

    def _stream_mount(self, stream, dest, size, token=None):
        """Fill an existing writable guest range with bounded host reads."""
        # Large transfers require an explicitly expanded vm_allocate budget.
        # The default 64 MiB read and fread caps are unchanged.
        require(self.vm_region_limit and self.vm_region_limit > self.single_map_limit
                and 0 < size <= self.vm_region_limit and isinstance(stream, io.BufferedReader)
                and not stream.closed and not stream.writable()
                and any(os.fspath(p) == stream.name for p in self.readonly.values()),
                'oversized read outside mounted file')
        limit = dest + size
        require(0 < dest < limit <= 1 << 64 and
                (self._covered(dest, limit, anonymous=True) or
                 any(base <= dest and limit <= base + length for base, length in self.live.items())),
                'large read needs a single allocation or anonymous mapping')
        cursor = dest
        for low, high, prot in sorted(self.vm.uc.mem_regions()):
            if low <= cursor <= high and prot & 2:
                cursor = high + 1
                if cursor >= limit:
                    break
        require(cursor >= limit, 'large read destination is not writable')
        done = 0
        while done < size:
            n = min(size - done, 1 << 20)
            chunk = stream.read(n) if token is None else self.read_bytes(token, n)
            if not chunk:
                break
            self.vm.uc.mem_write(dest + done, chunk)
            done += len(chunk)
        self.large_read_bytes += done
        return done

    def _reserved(self, lo, hi):
        return any(lo < p+self.mapped[p] and p < hi for p in self.reservations)

    def _backing(self, start, end):
        # Only callers that validated the entire logical guest mapping may
        # use these ranges. Return half-open spans, including any holes.
        cursor = start
        for lo, last, _ in sorted(self.vm.uc.mem_regions()):
            if last < start:
                continue
            if lo >= end:
                break
            if lo > cursor:
                yield cursor, lo, False
            cursor = min(end, last+1)
            yield max(lo, start), cursor, True
        if cursor < end:
            yield cursor, end, False

    def _discard(self, start, end):
        if self._reserved(start, end):
            for lo, hi, mapped in self._backing(start, end):
                if mapped:
                    self.vm.uc.mem_unmap(lo, hi-lo)
        else:
            self.vm.uc.mem_unmap(start, end-start)

    def _covered(self, start, end, anonymous=False):
        """Validate a gap-free interval. Adjacent reservations keep independent lifetimes."""
        allowed = self.anonymous_maps if anonymous else self.mapped
        if end <= start:
            return False
        base = start if start in allowed else next(
            (p for p in allowed if p < start < p+self.mapped[p]), None)
        while base is not None:
            nxt = base + self.mapped[base]
            if nxt >= end:
                return True
            if nxt not in allowed or nxt <= base:
                return False
            base = nxt
        return False

    def path(self, addr):
        p = posixpath.normpath(posixpath.join(self.cwd, self.vm.text(addr)))
        if len(self.paths) < 256:
            self.paths.append(p)
        return p

    def finish_read_window(self):
        # The native bridge only advances a cursor within peeked bytes.
        # Every Python operation that can move the stream (including the
        # descriptor returned by fileno) must first observe that advance.
        if self.read_window is None:
            return
        state, stream, data = self.read_window
        self.read_window = None
        used = state.file_used
        state.file_token = state.file_size = state.file_used = 0
        state.file_data = None
        require(used <= len(data), 'invalid native stream offset')
        if used:
            stream.seek(used, 1)

    def offer_read_window(self, token, stream):
        # Avoid read-ahead on one-off header reads. Only file-backed,
        # read-only buffered inputs can provide this process-wide window.
        if token in self.file_locks:
            return
        if self.last_small_read != token:
            self.last_small_read = token
            return
        gate = getattr(self.vm, 'native_gate', None)
        if not gate or not gate.short_writes or type(stream) is not io.BufferedReader:
            return
        if not isinstance(stream.raw, io.FileIO) or token in self.pushback:
            return
        try:
            data = stream.peek(1)[:65536]
        except OSError:
            return
        if data:
            state = gate.state
            self.read_window = state, stream, data
            state.file_data = data
            state.file_size = len(data)
            state.file_used = 0
            state.file_token = token

    def stream_busy(self, name, a, b, c, d):
        if name in ('fread', 'fwrite'):
            token = d
        elif name in ('ungetc', 'fputs', 'fputc', 'putc', 'fputwc'):
            token = b
        elif name == 'fgets':
            token = c
        elif name in ('printf', 'vprintf', 'puts', 'putchar'):
            token = self.vm.stdout_file
        elif name in ('getc', 'fgetc', '__srget', 'fseek', 'ftell', 'fseeko', 'ftello',
                      'fsetpos', 'fgetpos', 'rewind', 'feof', 'ferror', 'fprintf',
                      'vfprintf', 'fflush', 'fileno'):
            token = a
        else:
            return False
        lock = self.file_locks.get(token)
        if not lock or lock[0] == self.threads.current.ident:
            return False
        # No I/O or argument mutation yet. Retry this call on the original
        # guest thread, since its stack may hold variadic arguments.
        self.threads.pause('file_access', token, self.symbols['_'+name])
        return True

    def file_lock(self, name, token):
        require(token and (token in self.streams or token in (self.vm.stdout_file, self.stderr)),
                'invalid guest FILE lock')
        threads = self.threads
        ident = threads.current.ident
        owner, depth = self.file_locks.get(token, (None, 0))
        if name == 'funlockfile':
            require(owner == ident, 'guest FILE lock not owned by caller')
            if depth > 1:
                self.file_locks[token] = ident, depth-1
                return 0
            del self.file_locks[token]
            for waiter in threads.threads.values():
                if waiter.wait == ('file_lock', token):
                    self.file_locks[token] = waiter.ident, 1
                    waiter.wait = ()
                    threads.ready.append(waiter)
                    break
                if waiter.wait[:2] == ('file_access', token):
                    waiter.wait = ()
                    threads.ready.append(waiter)
        elif owner is None or owner == ident:
            self.file_locks[token] = ident, depth+1
        elif name == 'ftrylockfile':
            return 1
        else:
            threads.pause('file_lock', token)
        return 0

    def stream(self, p):
        if p == self.vm.stdout_file:
            return self.vm.stdout
        if p == self.stderr:
            return self.vm.stderr
        return self.streams[p][0]

    def read_bytes(self, p, count):
        stream = self.stream(p)
        if count and p in self.pushback:
            return self.pushback.pop(p) + stream.read(count-1)
        return stream.read(count)

    def feed_stdin(self, data):
        self.set_stdin(io.BytesIO(data))

    def set_stdin(self, stream):
        # The FILE pointer, libc read and direct Darwin read must share a cursor.
        self.pushback.pop(self.stdin, None)
        self.vm.stdin_stream = stream
        self.streams[self.stdin] = [stream, False, '', False]

    def put_bytes(self, p, raw):
        stream = self.stream(p)
        if isinstance(stream, bytearray):
            require(len(stream) + len(raw) <= 1 << 20, 'console output limit')
            stream.extend(raw)
        else:
            require(self.streams[p][1] and stream.tell() + len(raw) <= 16 << 20, 'guest write limit')
            stream.write(raw)

    def format(self, fmt, ap, *, objective_c=False):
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
            if t == '@':
                addr = arg()
                if addr and addr in self.vm.objects and self.vm.objects[addr][0] == 'NSError':
                    err = self.vm.handle(addr, 'NSError')
                    value = str(err.get('reason', err.get('localizedDescription', 'NSError')))
                else:
                    value = self.vm.handle(addr, 'NSString') if addr else '(null)'
                t = 's'
            elif t == 's':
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
        if objective_c:
            pat = pat.replace('[scdioux', '[@scdioux')
        else:
            fmt = self.vm.text(fmt)
        require('%' not in re.sub(pat, '', fmt), 'unsupported printf format')
        return re.sub(pat, replace, fmt).encode()

    def _before_jit_change(self):
        profile = getattr(self.threads, 'block_profile', None)
        if profile is not None:
            profile.before_jit_change()
        self.jit_spans = None

    def protect_jit(self, writable):
        # Only one ARM64 context executes at a time. Reapply its permissions
        # at a cooperative thread switch. No Windows executable mapping.
        if not self.jit_ranges:
            return
        if self.jit_spans is None:
            from unicorn.unicorn_py3.unicorn import uclib
            self.jit_batch = getattr(uclib, 'congeal_jit_ranges_v1', None)
            spans = [(p, self.mapped[p]) for p in sorted(self.jit_ranges)]
            self.jit_spans = (ct.c_uint64 * (2*len(spans)))(*(x for pair in spans for x in pair))
            if self.jit_batch:
                self.jit_batch.argtypes = [ct.c_void_p, ct.POINTER(ct.c_uint64), ct.c_uint32, ct.c_int]
                self.jit_batch.restype = ct.c_int
        if self.jit_batch and self.jit_batch(self.vm.uc._uch, self.jit_spans, len(self.jit_ranges), writable):
            self.jit_batches += 1
            return
        self.jit_fallbacks += 1
        for base in self.jit_ranges:
            self.vm.uc.mem_protect(base, self.mapped[base], 3 if writable else 5)

    def call(self, name, a, b, c, d, e, f, g, h, *, vm_request=False):
        if self.read_window is not None and name in (
                'fread', 'fwrite', 'getc', 'fgetc', 'ungetc', 'ftell', 'ftello', 'fseek', 'fseeko',
                'flockfile', 'ftrylockfile', 'funlockfile', '__srget', 'fgets', 'fgetpos', 'fsetpos',
                'rewind', 'fileno', 'fclose', 'close', 'read', 'lseek', 'pread', 'mmap'):
            self.finish_read_window()
        if name in ('flockfile', 'ftrylockfile', 'funlockfile'):
            return self.file_lock(name, a)
        if self.file_locks and self.stream_busy(name, a, b, c, d):
            return None
        if name in corefoundation.FUNCTIONS:
            return corefoundation.call(self, name, a, b, c, d, e, f, g, h)
        if name in directories.FUNCTIONS:
            return directories.call(self, name, a, b, c, d, e)
        if name in dyld_images.FUNCTIONS:
            return dyld_images.call(self, name, a, b, c, d)
        if self.loopback and (name in local_streams.CALLS or
                              (name in ('read', 'write') and self.loopback.endpoint(a))):
            return self.loopback.call(name, a, b, c, 0 if name in ('read', 'write') else d, e, f, g, h)
        if name in posix_abi.FUNCTIONS:
            return posix_abi.call(self, name, a, b, c, d, e, f, g, h)
        vm = self.vm
        text, read, write = vm.text, vm.uc.mem_read, vm.uc.mem_write
        if name == '_availability_version_check':
            # dyld_build_version_t contains a platform ID and a packed version.
            # A macOS guest uses the first macOS entry. Other platforms do not
            # impose a version requirement on this process.
            count = a & 0xffffffff
            require(count <= 64 and (not count or 0 < b <= (1 << 64)-8*count),
                    'invalid platform version table')
            major, minor, patch = self.macos_version
            for i in range(count):
                platform, version = struct.unpack('<II', read(b+8*i, 8))
                if platform == 1:
                    return int(version <= (major << 16 | minor << 8 | patch))
            return 1
        if name == '__assert_rtn':
            # The guest may include paths and application data in the assertion.
            raise RuntimeError('guest assertion failed')
        if name in ('setjmp', '_setjmp', 'sigsetjmp'):
            self.put(a, 'Q' * len(PRESERVED), *vm.uc.reg_read_batch(PRESERVED))
            if name == 'sigsetjmp':
                self.put(a + 8*len(PRESERVED), 'II', int(bool(b & 0xffffffff)), self.threads.current.signal_mask)
            return 0
        if name in ('longjmp', '_longjmp', 'siglongjmp'):
            if name == 'siglongjmp':
                save, mask = struct.unpack('<II', read(a + 8*len(PRESERVED), 8))
                if save:
                    self.threads.current.signal_mask = mask & ~((1 << 8) | (1 << 16))
            values = struct.unpack('<' + 'Q' * len(PRESERVED), read(a, len(PRESERVED) * 8))
            for reg, value in zip(PRESERVED, values):
                vm.uc.reg_write(reg, value)
            return (b & 0xFFFFFFFF) or 1
        if name == 'pthread_atfork':
            for fn in (a, b, c):
                if fn and (fn % 4 or not any(s.prot & 4 and s.address <= fn < s.address + s.filesz
                                             for s in vm.image.segments)):
                    return 22
            if len(self.atfork) >= 1024:
                return 12
            self.atfork.append((a, b, c))
            return 0
        if name in ('__cxa_atexit', 'atexit', '_tlv_atexit'):
            require(
                any(s.address <= a < s.address + s.filesz and s.prot & 4 for s in vm.image.segments),
                'invalid C++ destructor',
            )
            if name == '_tlv_atexit':
                self.threads.current.tlv_destructors.append((a, b))
            else:
                self.atexit.append((a, b, c) if name == '__cxa_atexit' else (a, 0, 0))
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
            require(a not in self.borrowed, 'realloc while borrowed')
            p = self._malloc(b)
            if not p:
                return 0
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
        if name == 'tzset':
            # The guest follows the fixed localtime policy below. Never
            # change the host process timezone or read the host environment.
            return 0
        if name in ('localtime', 'localtime_r', 'gmtime', 'gmtime_r'):
            return self._write_calendar(self.get(a, 'q'), b if name.endswith('_r') else self.tm,
                                        name.startswith('localtime'))
        if name in ('strftime', 'strftime_l'):
            sec, minute, hour, day, mon, y, wd, yd, dst = struct.unpack('<9i', read(d, 36))
            parts = (y + 1900, mon + 1, day, hour, minute, sec, (wd+6) % 7, yd+1, dst)
            fmt = text(c).replace('%e', f'{day:2d}').replace('%T', '%H:%M:%S').replace('%F', '%Y-%m-%d')
            try:
                data = time.strftime(fmt, parts).encode()
            except ValueError:
                return 0
            if len(data) >= b:
                return 0
            write(a, data+b'\0')
            return len(data)
        if name == 'difftime':
            from unicorn.arm64_const import UC_ARM64_REG_D0
            end, start = struct.unpack('<qq', struct.pack('<QQ', a, b))
            vm.uc.reg_write(UC_ARM64_REG_D0, struct.unpack('<Q', struct.pack('<d', end-start))[0])
            return 0
        if name == 'mktime':
            s, m, h, day, mon, y, wd, yd, dst = struct.unpack('<9i', read(a, 36))
            try:
                stamp = int(time.mktime((y + 1900, mon + 1, day, h, m, s, (wd + 6) % 7, yd + 1, dst)))
            except (OSError, OverflowError, ValueError):
                years, month = divmod(mon, 12)
                try:
                    base = datetime(y+1900+years, month+1, 1)
                    when = base + timedelta(days=day-1, hours=h, minutes=m, seconds=s)
                except (ValueError, OverflowError):
                    return self.fail(84)
                stamp = int((when-datetime(1970, 1, 1)).total_seconds()) + time.timezone
            # mktime normalizes its input struct in place. In particular Mono
            # compares tm_gmtoff here with later localtime values to find DST.
            if not self._write_calendar(stamp, a, True):
                return -1
            return stamp
        if name == 'getuid':
            return 501
        if name == 'dispatch_time':
            return clocks.dispatch_time(a, b)
        if name == 'dispatch_walltime':
            when = None
            if a:
                sec, ns = struct.unpack('<qq', read(a, 16))
                require(0 <= ns < 1_000_000_000, 'invalid timespec nanoseconds')
                when = sec * 1_000_000_000 + ns
            return clocks.dispatch_walltime(when, b)
        if name == 'dispatch_semaphore_create':
            if a >> 63:
                return 0
            return vm.obj('OS_dispatch_semaphore', dict(count=a))
        if name in ('dispatch_semaphore_signal', 'dispatch_semaphore_wait'):
            state = vm.handle(a, 'OS_dispatch_semaphore')
            if name == 'dispatch_semaphore_signal':
                if self.threads.signal_semaphore(a):
                    return 1
                require(state['count'] < (1 << 63) - 1, 'unbalanced semaphore signal')
                state['count'] += 1
            elif state['count']:
                state['count'] -= 1
            else:
                return self.threads.wait_semaphore(a, clocks.semaphore_expiry(b))
            return 0
        if name == 'dlerror':
            t = self.threads.current
            err, t.dlerror = getattr(t, 'dlerror', 0), 0
            return err
        if name == 'dlopen':
            path = text(a) if a else ''
            images = getattr(vm.image, 'images', [vm.image])
            # An importer lists the requested library too. Prefer the real
            # provider over the system-import fallback, even for grandchildren.
            img = next((i for i in images if i.install_name == path), None) if path else images[0]
            if img is None and path.startswith('/'):
                img = getattr(self, 'preloads', {}).get(posixpath.normpath(path))
            if img is None and path in ('/usr/lib/libc.dylib', '/usr/lib/libSystem.B.dylib', '/usr/lib/libSystem.dylib'):
                # These handles expose only registered guest imports. A
                # same-named export in the calling app is not libc.
                img = self
            if img is None:
                img = next((i for i in images if path in i.libs), None)
            if img is not None:
                p = vm.alloc(8)
                self.handles[p] = img
                return p
            vm.trace.append('unavailable guest library ' + path)
            self.threads.current.dlerror = vm.bytes(b'guest library not found\0')
            return 0
        if name == 'dlsym':
            key = '_' + text(b)
            if a in self.handles:
                if self.handles[a] is self:
                    return self.symbols.get(key, 0) if key[1:] in self.functions else 0
                return self.handles[a].exports.get(key, self.symbols.get(key, 0))
            if a == (1 << 64) - 2:
                return next((img.exports[key] for img in getattr(vm.image, 'images', [vm.image])
                             if key in img.exports), self.symbols.get(key, 0))
            return 0
        if name == 'dlclose':
            return 0 if self.handles.pop(a, None) else -1
        if name in gpu_registry.FUNCTIONS or name == 'IORegistryEntryCreateCFProperty':
            return gpu_registry.call(self, name, a, b, c, d, e)
        if name == 'IOServiceMatching':
            match = vm.obj('NSDictionary', dict(IOProviderClass=vm.obj('NSString', text(a))))
            self.owned_dicts.add(match)
            return match
        if name in ('IOMasterPort', 'IOMainPort'):
            self.put(b, 'I', 0)
            return 0
        if name == 'IORegistryEntryIDMatching':
            return vm.obj('NSDictionary', dict(IORegistryEntryID=a))
        if name in ('alcIsExtensionPresent', 'alcOpenDevice', 'AudioComponentFindNext'):
            return 0  # No audio hardware or audio units in this runtime.
        if name in ('AudioOutputUnitStop', 'AudioUnitUninitialize', 'AudioComponentInstanceDispose',
                    'AudioOutputUnitStart', 'AudioUnitInitialize'):
            return -50  # paramErr, no valid instance was allocated.
        if name.startswith(('AudioHardware', 'AudioObject')):
            # kAudioHardwareNotRunningError ('stop') when the HAL is unavailable.
            return 0x73746f70
        if name == 'KextManagerCopyLoadedKextInfo':
            return vm.obj('NSDictionary', {})  # No macOS kernel extensions are loaded.
        if name in ('IORegistryEntryFromPath', 'IODisplayCreateInfoDictionary', 'KextManagerCreateURLForBundleIdentifier'):
            return 0  # No host registry is exposed.
        if name == 'IOServiceGetMatchingService':
            vm.handle(b, 'NSDictionary')
            vm.ref(b, -1)
            return 0
        if name == 'IOServiceGetMatchingServices':
            match = vm.handle(b, 'NSDictionary')
            provider = match.get('IOProviderClass')
            gpu = (getattr(self, 'experimental_family', 0) == 7 and provider
                   and vm.handle(provider, 'NSString') == 'AppleARMIODevice')
            vm.ref(b, -1)
            self.put(c, 'I', gpu_registry.iterator(self, 'platform' if gpu else None))
            return 0
        if name == 'IOIteratorNext':
            return gpu_registry.advance(self, a)
        if name == 'IOObjectRelease':
            if self.gpu_ports.pop(a, None):
                return 0
            self.gpu_iterators.pop(a, None)
            if a not in self.iterators:
                return 0xe00002c2  # kIOReturnBadArgument
            self.iterators.remove(a)
            return 0
        if name == 'strerror_r':
            import os
            msg = {12: 'Cannot allocate memory', 22: 'Invalid argument',
                   46: 'Protocol family not supported', 78: 'Function not implemented'}.get(a)
            data = (msg or os.strerror(a)).encode()
            if c:
                write(b, data[:c-1]+b'\0')
            return 34 if len(data) >= c else 0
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
                    (1, 2): 'kern.osrelease',
                    (6, 1): 'hw.machine',
                    (6, 2): 'hw.model',
                    (6, 3): 'hw.ncpu',
                    (6, 7): 'hw.pagesize',
                    (6, 24): 'hw.memsize',
                    (6, 25): 'hw.activecpu',
                }.get(mib)
                b, c, d = c, d, e
            else:
                key = text(a)
            if d:
                return self.fail(1)
            # Guest-visible topology is independent of the cooperative scheduler.
            props = {
                'kern.osrelease': '%d.0.0' % (self.macos_version[0]+9),
                'hw.cachelinesize': 128,
                'kern.osproductversion': '%d.%d' % self.macos_version[:2],
                'hw.model': 'Congeal (Windows x64)',
                'hw.machine': 'arm64',
                'hw.memsize': vm.heap_limit,
                'machdep.cpu.brand_string': 'Translated ARM64',
                'hw.ncpu': self.guest_cpus,
                'hw.logicalcpu': self.guest_cpus,
                'hw.physicalcpu': self.guest_cpus,
                'hw.logicalcpu_max': self.guest_cpus,
                'hw.physicalcpu_max': self.guest_cpus,
                'hw.activecpu': self.guest_cpus,
                'hw.nperflevels': 1,
                'hw.perflevel0.logicalcpu': self.guest_cpus,
                'hw.perflevel0.physicalcpu': self.guest_cpus,
                'hw.pagesize': 16384,
                'hw.optional.arm64': 1,
                'hw.optional.neon': 1,
            }
            if key == 'hw.targettype' and getattr(self, 'experimental_family', 0) == 7:
                props[key] = vm.adapter_name or 'Congeal'
            value = props.get(key)
            if value is None:
                return self.fail(2)
            raw = value.encode() + b'\0' if isinstance(value, str) else struct.pack(
                '<Q' if key in ('hw.memsize', 'hw.cachelinesize') else '<I', value)
            size = self.get(c)
            self.put(c, 'Q', len(raw))
            if b and size < len(raw):
                return self.fail(12)
            if b:
                write(b, raw)
            return 0
        if name == 'open':
            path = self.path(a)
            if path in self.dirs and not (b & ~0x1100000):  # O_DIRECTORY | O_CLOEXEC
                return directories.open_fd(self, path)
            device = path in ('/dev/urandom', '/dev/random', '/dev/null', '/dev/zero')
            fd = directories.next_fd(self)
            if fd is None:
                return self.fail(24)
            if device or path in self.readonly:
                if b & ~CLOEXEC:
                    return self.fail(13)
                stream = CharacterInput(path) if device else self.readonly[path].open('rb')
            else:
                stream = open_memory(self, path, b)
                if stream is None:
                    return -1
            self.fds[fd] = stream
            self.fd_flags[fd] = int(bool(b & CLOEXEC))
            return fd
        if name == 'pipe':
            if not a:
                return self.fail(14)
            left = directories.next_fd(self)
            if left is None:
                return self.fail(24)
            buf = bytearray()
            self.fds[left] = reader = PipeEnd(buf, False)
            right = directories.next_fd(self)
            if right is None:
                self.fds.pop(left).close()
                return self.fail(24)
            self.fds[right] = writer = PipeEnd(buf, True)
            reader.peer, writer.peer = writer, reader
            write(a, struct.pack('<ii', left, right))
            return 0
        if name == 'write':
            if a in (1, 2):
                size, err = vm.syscall(4, a, b, c, d, e, f, g, h)
                return self.fail(err) if err else size
            stream = self.fds.get(a)
            if isinstance(stream, MemoryFile):
                if not stream.writable():
                    return self.fail(9)
                if not c:
                    return 0
                start = len(stream.data) if stream.flags & APPEND else stream.tell()
                if start+c > MAX_SIZE:
                    return self.fail(27)
                return stream.write(read(b, c))
            if not isinstance(stream, PipeEnd) or not stream.writer:
                return self.fail(9)
            if not c:
                return 0
            if stream.peer.closed:
                return self.fail(32)
            n = min(c, (64 << 10)-len(stream.buffer))
            if not n:
                return self.fail(35)
            stream.buffer.extend(read(b, n))
            stream.peer.deliver(self)
            return n
        if name in ('fsync', 'ftruncate'):
            stream = self.fds.get(a)
            if not isinstance(stream, MemoryFile) or not stream.writable():
                return self.fail(9)
            if name == 'ftruncate':
                if b >= 1 << 63:
                    return self.fail(22)
                if b > MAX_SIZE:
                    return self.fail(27)
                stream.truncate(b)
            return 0
        if name == 'flock':
            stream = self.fds.get(a)
            if stream is None:
                return self.fail(9)
            if isinstance(stream, (PipeEnd, CharacterInput, local_streams.Endpoint)):
                return self.fail(45)
            mode = b & ~4
            if mode == 8:
                self.advisory_locks.pop(stream, None)
                return 0
            if mode not in (1, 2):
                return self.fail(22)
            # Names of readonly host files are only internal identity keys.
            # No host locks or guest-dependent paths leave the virtual FS.
            key = ('memory', id(stream.data)) if isinstance(stream, MemoryFile) else ('file', stream.name)
            if any(other is not stream and k == key and (mode == 2 or m == 2)
                   for other, (k, m) in self.advisory_locks.items()):
                require(b & 4, 'blocking guest flock contention')
                return self.fail(35)
            self.advisory_locks[stream] = key, mode
            return 0
        if name == 'dup':
            # Share the guest open-file description, including its cursor.
            # Never duplicate a host descriptor or a host stdio stream.
            if a not in self.fds and a not in self.dir_fds:
                return self.fail(9)
            if isinstance(self.fds.get(a), local_streams.Endpoint):
                return self.fail(45)
            fd = directories.next_fd(self)
            if fd is None:
                return self.fail(24)
            table = self.dir_fds if a in self.dir_fds else self.fds
            table[fd] = table[a]
            self.fd_flags.pop(fd, None)
            return fd
        if name == 'close':
            if a in self.dir_fds:
                if any(cur.fd == a for cur in self.dir_streams.values()):
                    return self.fail(9)
                self.fd_flags.pop(a, None)
                del self.dir_fds[a]
                self.bulk_cursors.pop(a, None)
                return 0
            if a not in self.fds:
                return self.fail(9)
            if self.file_locks and any(ptr in self.file_locks and fd == a for ptr, fd in self.stream_fds.items()):
                return self.fail(16)
            self.fd_flags.pop(a, None)
            stream = self.fds.pop(a)
            for ptr, fd in list(self.stream_fds.items()):
                if fd == a:
                    del self.stream_fds[ptr]
                    self.streams.pop(ptr, None)
                    self.pushback.pop(ptr, None)
            if any(other is stream for other in self.fds.values()):
                return 0
            self.advisory_locks.pop(stream, None)
            stream.close()
            if isinstance(stream, PipeEnd) and stream.writer:
                stream.peer.deliver(self)
            return 0
        if name == 'read':
            if a == 0 and hasattr(vm, 'stdin_stream'):
                return vm.syscall(3, 0, b, c, 0)[0]
            if a not in self.fds:
                return self.fail(9)
            stream = self.fds[a]
            if c > 64 << 20:
                return self._stream_mount(stream, b, c)
            if isinstance(stream, MemoryFile) and not stream.readable():
                return self.fail(9)
            if isinstance(stream, PipeEnd):
                if stream.writer:
                    return self.fail(9)
                if not c or not stream.buffer and stream.peer.closed:
                    return 0
                if not stream.buffer:
                    if stream.flags & 4:
                        return self.fail(35)
                    self.threads.pause('pipe', stream, b, c)
                    return 0
                raw = bytes(stream.buffer[:c])
                del stream.buffer[:len(raw)]
            else:
                raw = stream.read(c)
            if raw:
                write(b, raw)
            return len(raw)
        if name == 'fdopen':
            if a not in self.fds or isinstance(self.fds[a], (PipeEnd, local_streams.Endpoint)):
                return self.fail(9, 0)
            mode = text(b).replace('b', '')
            if mode not in MODES or a in self.stream_fds.values():
                return self.fail(22, 0)
            stream = self.fds[a]
            if mode != 'r' and not (isinstance(stream, MemoryFile) and stream.writable()):
                return self.fail(13, 0)
            if isinstance(stream, MemoryFile):
                if (mode.startswith('r') or '+' in mode) and not stream.readable():
                    return self.fail(9, 0)
                if mode.startswith('a'):
                    stream.flags |= APPEND
            handle = vm.alloc(160)
            self.streams[handle] = [stream, mode != 'r', '', False]
            self.stream_fds[handle] = a
            return handle
        if name == 'pthread_jit_write_protect_np':
            require(self.guest_jit, 'guest JIT requires --guest-jit')
            current = self.threads.current
            writable = not (a & 0xffffffff)
            if current.jit_write != writable:
                self.protect_jit(writable)
                current.jit_write = writable
            return 0
        if name == 'sys_icache_invalidate':
            if b:
                require(self.guest_jit and any(p <= a and a+b <= p+self.mapped[p] for p in self.jit_ranges),
                        'instruction cache range outside guest JIT')
                vm.uc.ctl_remove_cache(a, a+b)
                self.jit_flushes += 1
            return 0
        if name == 'mprotect':
            # Only guest-private mmap spans can change here. Never change
            # the image, JIT, allocator, stacks or in-flight Metal aliases.
            prot = c & 0xffffffff
            if a % 16384 or prot & ~7:
                return self.fail(22)
            if prot & 4:
                return self.fail(13)
            if not b:
                return 0
            length = (b + 16383) & -16384
            end = a + length
            if self.sparse and self.sparse.contains(a, length):
                return self.sparse.change(a, length, prot)
            if not self._covered(a, end):
                return self.fail(12)
            if prot & 2 and any(a < p+self.mapped[p] and p < end for p in self.large_file_maps):
                return self.fail(13)
            if any(a < p+self.mapped[p] and p < end for p in self.jit_ranges):
                return self.fail(13)
            if any(a < p+n and p < end for p, n in self.borrowed.items()):
                return self.fail(16)
            if self._reserved(a, end):
                # A large reservation counts against --map-mib from the
                # outset. Only a bounded activation materializes new pages.
                spans = list(self._backing(a, end))
                if prot and sum(y-x for x,y,present in spans if not present) > self.single_map_limit:
                    return self.fail(12)
                for x, y, present in spans:
                    if present:
                        vm.uc.mem_protect(x, y-x, prot)
                    elif prot:
                        vm.uc.mem_map(x, y-x, prot)
            else:
                vm.uc.mem_protect(a, length, prot)
            return 0
        if name == 'madvise' and self.sparse and self.sparse.contains(a, b):
            return self.sparse.advise(a, b, c)
        if name in ('posix_madvise', 'madvise'):
            # Anonymous/private guest mappings are already resident copies.
            # Only accept advisory access patterns, never discard guest data.
            error = 0
            if a % 16384 or c not in (0, 1, 2, 3, 4):
                error = 22
            elif not any(start <= a and a+b <= start+n for start, n in self.mapped.items()):
                error = 12
            if name == 'posix_madvise':
                return error
            return self.fail(error) if error else 0
        if name in ('vm_allocate', 'vm_deallocate'):
            # Only the guest task port and non-executable private VM are mapped.
            if (a & 0xffffffff) != 0x101:
                return 4  # KERN_INVALID_ARGUMENT
            if name == 'vm_deallocate':
                return 0 if not c or self.call('munmap', b, c, 0, 0, 0, 0, 0, 0) == 0 else 1
            if not b or (d & 0xffffffff) != 1:  # VM_FLAGS_ANYWHERE
                return 4
            address = LibSystem.call(self, 'mmap', 0, c, 3, 0x1002, 0, 0, 0, 0,
                                     vm_request=True) if c else 0
            if address < 0:
                return 3  # KERN_NO_SPACE
            try:
                self.put(b, 'Q', address)
            except Exception:
                if address:
                    self.call('munmap', address, c, 0, 0, 0, 0, 0, 0)
                raise
            return 0
        if name == 'mmap':
            # MAP_JIT only applies to anonymous private mappings. Guest code
            # remains ARM64 data, executed solely by the translator.
            c, d = c & 0xffffffff, d & 0xffffffff
            # Some allocators also mark their non-executable data and
            # guard-page reservations MAP_JIT. Keep those NX permanently.
            if d == 0x1042 and self.sparse:  # MAP_ANON | MAP_NORESERVE | MAP_PRIVATE
                return self.sparse.reserve(b, c)
            jit = d == 0x1802 and c == 7
            if d == 0x1802 and c in (0, 1, 2, 3):
                d = 0x1002
            if jit and not self.guest_jit:
                return self.fail(13)
            if jit:
                d = 0x1002
            if d == 0x1012:  # MAP_ANON | MAP_PRIVATE | MAP_FIXED
                # A collector can discard and later recommit pages *inside*
                # adjacent anonymous reservations. Never replace code, file
                # mappings, borrowed GPU storage or unrelated guest memory.
                if a % 16384 or not 0 < b <= min(self.single_map_limit, self.map_limit) or c & ~3:
                    return self.fail(22)
                length = (b+16383) & -16384
                if not self._covered(a, a+length, anonymous=True):
                    return self.fail(12)
                if any(a < p+n and p < a+length for p, n in self.borrowed.items()):
                    return self.fail(16)
                self._discard(a, a+length)
                vm.uc.mem_map(a, length, c)
                return a
            # Non-fixed addresses are placement hints. The bounded arena
            # chooses an available address and never overwrites a mapping.
            if vm_request and b > (self.vm_region_limit or self.single_map_limit):
                return self.fail(22)
            large = b > self.single_map_limit and not vm_request
            if not 0 < b <= self.map_limit or (c & ~3 and not jit) or d not in (1, 2, 0x1002):
                return self.fail(22)
            # A partial protection change can make the engine copy the
            # entire surrounding RAM region. For anonymous PROT_NONE arenas
            # keep untouched pages absent until their first activation.
            # Charge the full mapping up front, including the holes.
            reserve = (large or b >= 1 << 20) and d == 0x1002 and c == 0 and not jit
            if large and not reserve and not self._large_file_range(b, c, d, e, f):
                return self.fail(22)
            length = (b + 16383) & ~16383
            if self.map_live + length > self.map_limit or len(self.mapped) >= 16384:
                if getattr(self, 'dispatch_data', None):
                    self.dispatch_data.pressure(4)
                return self.fail(12)
            if d != 0x1002 and e not in self.fds:
                return self.fail(9)
            if d != 0x1002 and isinstance(self.fds[e], local_streams.Endpoint):
                return self.fail(19)
            if d != 0x1002 and isinstance(self.fds[e], MemoryFile):
                if not self.fds[e].readable() or (d == 1 and c & 2):
                    return self.fail(13)
            if d != 0x1002 and isinstance(self.fds[e], CharacterInput):
                if self.fds[e].path != '/dev/zero':
                    return self.fail(19)
                d = 0x1002
            # Prefer a previously unmapped span. Only the live mappings count
            # toward the budget, even after many allocation/free cycles.
            best = min(((n, i) for i, (_, n) in enumerate(self.map_free) if n >= length),
                       default=None)
            if best:
                n, i = best
                base, _ = self.map_free.pop(i)
                if n > length:
                    self.map_free.insert(i, (base + length, n - length))
            else:
                base = vm.page
                if base + length > self.map_end:  # start of the Metal mapping arena
                    return self.fail(12)
                vm.page += length
            if jit:
                c = 3 if self.threads.current.jit_write else 5
                self._before_jit_change()
                self.jit_ranges.add(base)
                self.jit_maps += 1
            # Populate a large snapshot during the host call, then seal it
            # once. Reprotecting the arena on every 1 MiB write is expensive.
            if reserve:
                self.reservations.add(base)
                self.reserved_peak = max(self.reserved_peak, length)
            else:
                vm.uc.mem_map(base, length, 3 if large else c)
            if d != 0x1002:
                file = self.fds[e]
                try:
                    pos = file.tell()
                    try:
                        file.seek(f)
                        for i in range(0, b, 1 << 20):
                            chunk = min(1 << 20, b - i)
                            data = file.read(chunk)
                            if large and len(data) != chunk:
                                raise OSError('short read of mapped file')
                            if not data:
                                break
                            write(base + i, data)
                    finally:
                        file.seek(pos)
                except (OSError, ValueError, OverflowError):
                    vm.uc.mem_unmap(base, length)
                    self._release_map(vm, base, length)
                    return self.fail(5)  # EIO
                if large:
                    vm.uc.mem_protect(base, length, 1)
                    self.large_file_maps.add(base)
            self.mapped[base] = length
            if not jit and d == 0x1002:
                self.anonymous_maps.add(base)
            self.map_live += length
            self.map_peak = max(self.map_peak, self.map_live)
            if getattr(self, 'dispatch_data', None) and self.map_live >= self.map_limit * 7 // 8:
                self.dispatch_data.pressure(2)
            return base
        if name == 'munmap':
            length = (b + 16383) & -16384
            if self.sparse and self.sparse.contains(a, length):
                return self.sparse.change(a, length)
            if a % 16384 or b == 0:
                return self.fail(22)
            start = a if a in self.mapped else next(
                (p for p, n in self.mapped.items() if p < a < p+n), None)
            if start is None or a + length > start + self.mapped[start]:
                return self.fail(22)
            if any(a < p+n and p < a+length for p,n in self.borrowed.items()):
                return self.fail(16)  # EBUSY
            jit = start in self.jit_ranges
            if jit:
                self._before_jit_change()
                self.jit_ranges.remove(start)
            self._discard(a, a+length)
            for group in (self.anonymous_maps, self.large_file_maps, self.reservations):
                if start in group:
                    group.remove(start)
                    if start < a:
                        group.add(start)
                    if a+length < start+self.mapped[start]:
                        group.add(a+length)
            end = start + self.mapped.pop(start)
            if start < a:
                self.mapped[start] = a - start
                if jit:
                    self.jit_ranges.add(start)
            if a + length < end:
                self.mapped[a + length] = end - (a + length)
                if jit:
                    self.jit_ranges.add(a + length)
            self.map_live -= length
            self._release_map(vm, a, length)
            if getattr(self, 'dispatch_data', None) and self.map_live < self.map_limit * 3 // 4:
                self.dispatch_data.pressure(1)
            return 0
        if name == 'NSLog':
            line = self.format(vm.handle(a, 'NSString'), vm.uc.reg_read(SP), objective_c=True)
            self.put_bytes(self.stderr, line+b'\n')
            return 0
        if name in ('vsnprintf', 'snprintf', 'snprintf_l', 'vsnprintf_l', 'sprintf', '__sprintf_chk', 'fprintf'):
            ap = vm.uc.reg_read(SP)
            if name.endswith('_l'):  # Guest locale is always C.
                name, c, d = name[:-2], d, e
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
        if name == 'chmod':
            path = self.path(a)
            if path not in self.files and path not in self.dirs and path not in self.readonly:
                return self.fail(2)
            if path in self.readonly or not path.startswith(('/tmp/', self.env['HOME']+'/')):
                return self.fail(13)
            if path in self.dirs:
                self.directory_modes[path] = b & 0o777
            else:
                file_data(self, path).mode = b & 0o777
            return 0
        if name in ('link', 'rename'):
            return change_name(self, self.path(a), self.path(b), link=name == 'link')
        if name in ('stat', 'lstat', 'mkdir', 'chdir', 'fopen', 'fopen$DARWIN_EXTSN', 'remove', 'unlink'):
            path = self.path(a)
            isdir = path in self.dirs
            exists = isdir or path in self.files or path in self.readonly
            writable = path.startswith(('/Users/guest/', '/tmp/')) and path not in self.readonly
            # Indexed guest files and in-memory files have no symlinks.
            if name in ('stat', 'lstat'):
                return directories.stat(self, path, b)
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
            if name in ('remove', 'unlink'):
                if path not in self.files:
                    return self.fail(2)
                if not writable:
                    return self.fail(13)
                remove_name(self, path)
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
                stream = open_memory(self, path, MODES[mode])
                if stream is None:
                    return 0
                if mode.startswith('a'):
                    stream.seek(0, 2)
            handle = vm.alloc(160)
            self.streams[handle] = [stream, mode != 'r', path, False]
            return handle
        if name == 'fflush':
            # In-memory descriptor and stream writes are immediately visible.
            return 0
        if name == 'fclose':
            if a not in self.streams:
                return self.fail(9)
            if a in self.file_locks:
                return self.fail(16)
            self.pushback.pop(a, None)
            stream = self.streams.pop(a)[0]
            if a in self.stream_fds:
                fd = self.stream_fds.pop(a)
                self.fd_flags.pop(fd, None)
                self.fds.pop(fd)
            if not any(other is stream for other in self.fds.values()):
                self.advisory_locks.pop(stream, None)
                stream.close()
            return 0
        if name == '__srget':
            # Darwin's inline getc decremented FILE._r before calling us.
            # No bytes are advertised to the guest outside the native gate.
            require(a in self.streams, 'invalid guest FILE refill')
            self.put(a+8, 'i', 0)
            return posix_abi.call(self, 'fgetc', a, b, c, d, e, f, g, h)
        if name == 'fgets':
            count = ct.c_int32(b).value
            if count <= 0:
                return self.fail(22, 0)
            require(count <= 16 << 20 and c in self.streams, 'invalid fgets request')
            data = bytearray()
            stream = self.stream(c)
            if not stream.readable():
                return self.fail(9, 0)
            if count > 1 and c in self.pushback:
                data.extend(self.pushback.pop(c))
            if len(data) < count-1 and not data.endswith(b'\n'):
                data.extend(stream.readline(count-1-len(data)))
            if len(data) < count-1 and not data.endswith(b'\n'):
                self.streams[c][3] = True
                if not data:
                    return 0
            write(a, bytes(data)+b'\0')
            return a
        if name in ('fgetpos', 'fsetpos'):
            if a not in self.streams:
                return self.fail(9)
            stream = self.stream(a)
            if not stream.seekable():
                return self.fail(29)
            if name == 'fgetpos':
                self.put(b, 'q', stream.tell() - int(a in self.pushback))
                return 0
            name, b, c = 'fseeko', self.get(b, 'Q'), 0
        if name in ('ftell', 'ftello'):
            return self.stream(a).tell() - int(a in self.pushback)
        if name in ('fseek', 'fseeko', 'rewind'):
            if name == 'rewind':
                b = c = 0
            try:
                offset = b - (1 << 64) if b >> 63 else b
                self.stream(a).seek(offset-int(c == 1 and a in self.pushback), c)
                self.pushback.pop(a, None)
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
            if name == 'fread' and b*c > 64 << 20:
                n = self._stream_mount(self.stream(d), a, b*c, d)
                if n < b*c:
                    self.streams[d][3] = True
                return n // b
            require(b * c <= 64 << 20, 'oversized stream transfer')
            if name == 'fwrite':
                stream = self.stream(d)
                if isinstance(stream, MemoryFile):
                    if not self.streams[d][1]:
                        return self.fail(9, 0)
                    start = len(stream.data) if stream.flags & APPEND else stream.tell()
                    if start + b*c > MAX_SIZE:
                        return self.fail(27, 0)
                self.put_bytes(d, bytes(read(a, b * c)))
                return c
            stream = self.stream(d)
            if isinstance(stream, MemoryFile) and not stream.readable():
                return self.fail(9, 0)
            raw = self.read_bytes(d, b*c)
            if 0 < len(raw) < b*c and getattr(stream, 'line_buffered', False):
                # A descriptor read may end at a line boundary. fread must
                # keep filling the request until it sees EOF or an error.
                data = bytearray(raw)
                while len(data) < b*c and (chunk := stream.read(b*c-len(data))):
                    data.extend(chunk)
                raw = bytes(data)
            if raw:
                write(a, raw)
            if len(raw) < b * c:
                self.streams[d][3] = True
            elif b*c <= 128 and not self.streams[d][1]:
                self.offer_read_window(d, stream)
            return len(raw) // b
        if name == 'fputwc':
            ch = a & 0xffffffff
            if ch > 0x10ffff or 0xd800 <= ch <= 0xdfff:
                return self.fail(92, 0xffffffff)
            self.put_bytes(b, chr(ch).encode('utf-8'))
            return ch
        if name in ('fputs', 'fputc', 'putc'):
            self.put_bytes(b, text(a).encode() if name == 'fputs' else bytes([a & 255]))
            return 0 if name == 'fputs' else a & 255
        if name == 'getcwd':
            raw = self.cwd.encode() + b'\0'
            if b and b < len(raw):
                return self.fail(34, 0)
            if not a:
                # A null destination transfers ownership to the caller.
                a = self._malloc(b or len(raw))
            elif not b:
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
        if name in ('__strcat_chk', '__strcpy_chk'):
            prefix = len(vm.cstring(a)) if name == '__strcat_chk' else 0
            data = vm.cstring(b) + b'\0'
            require(prefix + len(data) <= c, 'checked string exceeds destination')
            write(a + prefix, data)
            return a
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
        if name in ('strtol', 'strtoll', 'strtoul', 'strtoull', 'strtoll_l', 'strtoull_l'):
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
            if name.startswith('strtou'):
                if abs(value) >= 1 << 64:
                    self.put(self.errno, 'I', 34)
                    return (1 << 64) - 1
                return value & ((1 << 64) - 1)
            if not -(1 << 63) <= value < 1 << 63:
                self.put(self.errno, 'I', 34)
            return min(max(value, -(1 << 63)), (1 << 63) - 1)
        if name in ('objc_storeWeak', 'objc_initWeak', 'objc_destroyWeak'):
            return vm.objc.store_weak(a, 0 if name == 'objc_destroyWeak' else b)
        if name in ('objc_loadWeak', 'objc_loadWeakRetained'):
            value = vm.ref(vm.objc.weak_slots.get(a, 0), 1)
            return vm.autorelease(value) if name == 'objc_loadWeak' else value
        if name in ('objc_copyWeak', 'objc_moveWeak'):
            vm.objc.store_weak(a, vm.objc.weak_slots.get(b, 0))
            if name == 'objc_moveWeak':
                vm.objc.store_weak(b, 0)
            return 0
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
            # The optimized import omits _cmd. Restore the normal method
            # signature before redirecting to an overridden guest IMP.
            imp = vm.objc.resolve(a, 'respondsToSelector:')
            if imp:
                return vm.branch(imp, a, vm.objc.sel('respondsToSelector:'), b)
            return vm.objc.responds(a, b)
        if name in ('objc_opt_new', 'objc_alloc_init'):
            p = vm.service('objc_alloc', a, 0, 0, 0, 0, 0, 0, 0)
            return vm.dispatch(False, p, vm.objc.sel('init'), 0, 0, 0, 0, 0, 0)
        raise NotImplementedError(name)
