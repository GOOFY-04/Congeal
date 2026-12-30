"""Small, process-local Darwin services for command line guests.

Virtual paths and clocks below belong to the guest. No host environment,
account information, subprocess or network interface is forwarded.
"""
import hashlib
import ctypes as ct
import math
import os
import re
import struct
import time

from image import require
import clocks
import accelerate
import directories
from memory_file import MemoryFile
from local_streams import Endpoint, CALLS as STREAM_CALLS

FUNCTIONS = STREAM_CALLS | accelerate.FUNCTIONS | set("""
uuid_generate uuid_generate_random uuid_clear uuid_copy uuid_is_null uuid_compare
uuid_parse uuid_unparse uuid_unparse_lower uuid_unparse_upper
CCRandomGenerateBytes arc4random arc4random_buf rand srand random srandom SecTrustCopyAnchorCertificates
clGetPlatformIDs MPSSupportsMTLDevice _dyld_find_unwind_sections
sigaction signal sigaltstack sigprocmask pthread_sigmask sigpending sbrk OSAtomicCompareAndSwap32Barrier OSAtomicCompareAndSwap64Barrier
os_log_create os_log_type_enabled os_signpost_enabled os_signpost_id_make_with_pointer
_os_log_impl _os_signpost_emit_with_name_impl
CC_MD5 CC_SHA1 CC_SHA256 CC_SHA512 strncat __strncat_chk div ldiv abs labs
CC_MD5_Init CC_MD5_Update CC_MD5_Final CC_SHA1_Init CC_SHA1_Update CC_SHA1_Final
CC_SHA256_Init CC_SHA256_Update CC_SHA256_Final
NSSearchPathForDirectoriesInDomains NSHomeDirectory NSTemporaryDirectory NSUserName NSFullUserName listxattr getxattr _tlv_bootstrap
_NSGetEnviron _NSGetArgv _NSGetArgc getprogname
CFPreferencesCopyAppValue CFPreferencesGetAppBooleanValue CFPreferencesGetAppIntegerValue
proc_pidpath _NSGetExecutablePath access isatty tcgetattr tcsetattr ioctl fileno getc fgetc ungetc realpath realpath$DARWIN_EXTSN
lseek pread fstat fcntl poll bsearch qsort lab_compare_done getopt_long
wcslen wmemchr wmemcmp wmemcpy wmemset mbstowcs wcstombs
wcscpy wcsncpy wcscmp wcsncmp wcscoll wcscoll_l wcschr wcsrchr
clock clock_gettime clock_gettime_nsec_np clock_getres mach_timebase_info mach_absolute_time mach_continuous_time
mach_thread_self mach_host_self mach_port_deallocate host_statistics host_processor_info
host_get_clock_service clock_get_time host_page_size host_statistics64 task_set_exception_ports task_get_exception_ports
geteuid getegid getgid getpwuid_r getppid sysconf getrlimit setrlimit getrusage getpagesize kqueue uname gethostname getentropy task_info
malloc_create_zone malloc_destroy_zone malloc_default_zone malloc_set_zone_name malloc_zone_malloc
malloc_zone_free malloc_zone_realloc malloc_zone_calloc malloc_zone_size malloc_zone_valloc
posix_memalign aligned_alloc backtrace dladdr
mbtowc mbtowc_l mbrtowc mbrtowc_l mbrlen_l btowc_l wctob_l mbsrtowcs_l mbsnrtowcs_l
wcsrtombs_l wcsnrtombs_l
wctomb wcrtomb_l ___mb_cur_max ___mb_cur_max_l
__tolower __toupper ___tolower_l ___toupper_l __maskrune_l
newlocale freelocale setlocale nl_langinfo nl_langinfo_l localeconv localeconv_l strcasecmp strncasecmp strcasecmp_l strncasecmp_l strcoll_l strxfrm_l asprintf_l
strcspn strspn strnlen strtok strtok_r strpbrk strdup strndup strlcpy strlcat __strlcpy_chk __strlcat_chk
strtod strtof strtold strtod_l strtof_l strtold_l atof atoi atol atoll
asprintf vasprintf vasprintf_l sscanf
__strncpy_chk __memmove_chk vfprintf vprintf printf puts putchar
""".split())


_FLOAT = re.compile(
    rb'\s*([+-]?(?:0x(?:[0-9a-f]+(?:\.[0-9a-f]*)?|\.[0-9a-f]+)(?:p[+-]?\d+)?'
    rb'|(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?|inf(?:inity)?|nan(?:\(\w*\))?))', re.I)


def _floating(system, name, p, end):
    from unicorn.arm64_const import UC_ARM64_REG_S0 as S0, UC_ARM64_REG_D0 as D0
    vm = system.vm
    match = _FLOAT.match(vm.cstring(p))
    if end and name != 'atof':
        system.put(end, 'Q', p + (match.end() if match else 0))
    word = match[1].decode('ascii').lower() if match else '0'
    token = word.lstrip('+-')
    single = name in ('strtof', 'strtof_l')
    if token.startswith('nan'):
        result = math.copysign(math.nan, -1 if word.startswith('-') else 1)
    elif token.startswith('inf'):
        result = float(word)
    else:
        is_hex = token.startswith('0x')
        try:
            result = float.fromhex(word) if is_hex else float(word)
        except OverflowError:
            result = -math.inf if word.startswith('-') else math.inf
        if single:
            result = ct.c_float(result).value
        significand = token.partition('p' if is_hex else 'e')[0]
        if not math.isfinite(result) or (abs(result) < (2**-126 if single else 2**-1022)
                                         and any(ch in '123456789abcdef' for ch in significand)):
            system.put(system.errno, 'I', 34)  # ERANGE
    vm.uc.reg_write(S0 if single else D0, int.from_bytes(
        struct.pack('<f' if single else '<d', result), 'little'))
    return None


def rune_locale():
    """Inlined Darwin ctype.h reads three 256-element tables at byte 60."""
    data = bytearray(3208)
    struct.pack_into('<8s32sQQi', data, 0, b'RuneMagA', b'NONE', 0, 0, -1)
    for i in range(256):
        c = bytes([i])
        graph, printable = 32 < i < 127, 32 <= i < 127
        xdigit = c in b'0123456789abcdefABCDEF'
        flags = (c.isalpha(), i < 32 or i == 127, c.isdigit(), graph, c.islower(),
                 graph and not c.isalnum(), c.isspace(), c.isupper(), xdigit,
                 i in (9, 32), printable)
        mask = sum(bit << (8+n) for n, bit in enumerate(flags))
        if xdigit:
            mask |= int(c, 16)
        for n, value in enumerate((mask, c.lower()[0], c.upper()[0])):
            struct.pack_into('<I', data, 60 + n*1024 + i*4, value)
    return bytes(data)


def _getopt(sys, argc, argv, spec, table, longindex):
    """Parse a Darwin struct option array without exposing host arguments."""
    vm, get, put = sys.vm, sys.get, sys.put
    require(argc <= 65536, 'option count')
    i = get(sys.optind, 'i')
    if i <= 0:
        i, sys.optpos = 1, 0
    put(sys.optarg, 'Q', 0)
    if i >= argc:
        return -1
    addr = get(argv + 8*i)
    token = vm.cstring(addr)
    short = vm.cstring(spec).lstrip(b'+-')
    if token == b'-' or not token.startswith(b'-'):
        return -1
    if token == b'--':
        put(sys.optind, 'I', i+1)
        return -1
    param = flag = 0
    if token.startswith(b'--'):
        key, sep, _ = token[2:].partition(b'=')
        i += 1
        put(sys.optind, 'I', i)
        matches = []
        for n in range(1024):
            row = table + n*32
            name = get(row)
            if not name:
                break
            label = vm.cstring(name)
            if label == key:
                matches = [(n, row)]
                break
            if label.startswith(key):
                matches.append((n, row))
        if len(matches) != 1 or not key:
            return ord('?')
        index, row = matches[0]
        has, flag, result = get(row+8, 'i'), get(row+16), get(row+24, 'i')
        require(has in (0,1,2), 'invalid option argument kind')
        if longindex:
            put(longindex, 'i', index)
        if sep:
            if not has:
                return ord('?')
            param = addr + len(key) + 3
    else:
        pos = sys.optpos or 1
        require(pos < len(token), 'invalid option cursor')
        result = token[pos]
        at = short.find(bytes([result]))
        has = 0 if at == -1 else (2 if short[at+1:at+3] == b'::' else int(short[at+1:at+2] == b':'))
        sys.optpos = 0 if has or pos+1 >= len(token) else pos+1
        i += int(not sys.optpos)
        put(sys.optind, 'I', i)
        if at == -1 or result == ord(':'):
            return ord('?')
        if has and pos+1 < len(token):
            param = addr + pos + 1
    if has == 1 and not param:
        if i >= argc:
            return ord(':') if short.startswith(b':') else ord('?')
        param = get(argv + i*8)
        i += 1
    put(sys.optarg, 'Q', param)
    put(sys.optind, 'I', i)
    if flag:
        put(flag, 'i', result)
        return 0
    return result


def _search(key, base, count, stride):
    low, high = 0, count
    while low < high:
        mid = (low + high) // 2
        ptr = base + mid * stride
        cmp = yield key, ptr
        if cmp == 0:
            return ptr
        if cmp < 0:
            high = mid
        else:
            low = mid + 1
    return 0


def _sort(vm, base, count, stride):
    # Sort indices while all comparator pointers still address array members.
    order = list(range(count))
    width = 1
    while width < count:
        for start in range(0, count, 2*width):
            i, j = start, min(count, start + width)
            limit, end = j, min(count, start + 2*width)
            merged = []
            while i < limit and j < end:
                cmp = yield base + order[i]*stride, base + order[j]*stride
                if cmp <= 0:
                    merged.append(order[i])
                    i += 1
                else:
                    merged.append(order[j])
                    j += 1
            order[start:end] = merged + order[i:limit] + order[j:end]
        width *= 2
    if count > 1:
        raw = bytes(vm.uc.mem_read(base, count * stride))
        vm.uc.mem_write(base, b''.join(raw[i*stride:(i+1)*stride] for i in order))
    return 0


def _compare(system, name, a, b, c, d, e):
    from unicorn.arm64_const import UC_ARM64_REG_LR as LR, UC_ARM64_REG_SP as SP
    vm = system.vm
    thread = system.threads.current
    stack = thread.comparisons
    if name != 'lab_compare_done':
        count, size, cb = (c, d, e) if name == 'bsearch' else (b, c, d)
        require(size and count * size <= 128 << 20 and len(stack) < 32, 'comparison range')
        if name == 'qsort':
            require(count <= 1 << 20, 'sort element limit')
        elif count:
            require(cb and not cb % 4, 'invalid guest branch')
        if (name == 'bsearch' and count > 1 and b + count * size <= 1 << 64
                and (loop := getattr(system, 'bsearch_loop', 0))):
            sp = vm.uc.reg_read(SP)
            if not sp % 16 and thread.stack + 80 <= sp <= thread.stack + thread.size:
                # Keep this thread's nesting limit across guest calls and preemption.
                # The gate runs the original comparator and returns the final pointer.
                stack.append((None, cb, vm.uc.reg_read(LR)))
                return vm.branch(loop, a, b, c, d, e)
        gen = _search(a, b, c, d) if name == 'bsearch' else _sort(vm, a, b, c)
        stack.append((gen, cb, vm.uc.reg_read(LR)))
        result = None
    else:
        require(stack, 'missing comparison callback')
        if stack[-1][0] is None:
            vm.uc.reg_write(LR, stack.pop()[2])
            return a
        result = (a & 0x7fffffff) - (a & 0x80000000)
    gen, cb, lr = stack[-1]
    try:
        left, right = gen.send(result)
    except StopIteration as done:
        stack.pop()
        vm.uc.reg_write(LR, lr)
        return done.value
    vm.uc.reg_write(LR, system.symbols['_lab_compare_done'])
    return vm.branch(cb, left, right)


def _scan_integers(system, data, fmt, ap):
    """Small ARM64 sscanf subset. All destination pointers are guest stack arguments."""
    parts = re.findall(rb'%%|%[0-9]{0,4}(?:(?:h{0,2}|l{1,2}|z)[duxX]|[sc])|\s+|[^%\s]+', fmt)
    require(b''.join(parts) == fmt and len(parts) <= 128, 'unsupported sscanf format')
    pos = written = 0
    for token in parts:
        if token.isspace():
            pos = re.compile(rb'\s*').match(data, pos).end()
        elif token.startswith(b'%') and token != b'%%':
            kind = token[-1:]
            if kind != b'c':
                pos = re.compile(rb'\s*').match(data, pos).end()
            if pos == len(data):
                return written or -1
            if kind in (b's', b'c'):
                width = int(token[1:-1] or (1 if kind == b'c' else 4096))
                require(0 < width <= 4096, 'invalid sscanf width')
                if kind == b'c':
                    result = data[pos:pos+width]
                    if len(result) != width:
                        return written or -1
                else:
                    result = re.compile(rb'\S+').match(data, pos, pos+width)[0]
                    require(token[1:-1] or len(result) < 4096, 'oversized sscanf string')
                dest = system.get(ap+8*written)
                require(dest and dest <= (1 << 64)-len(result)-1, 'invalid sscanf destination')
                system.vm.uc.mem_write(dest, result + (bytes(1) if kind == b's' else b''))
                pos += len(result)
                written += 1
                continue
            base = 16 if kind in (b'x', b'X') else 10
            pattern = rb'[+-]?(?:0[xX])?[0-9a-fA-F]+' if base == 16 else rb'[+-]?[0-9]+'
            digits = token[1:-1].rstrip(b'hlz')
            size = {b'': 4, b'h': 2, b'hh': 1, b'l': 8, b'll': 8, b'z': 8}[token[len(digits)+1:-1]]
            width = int(digits or 4096)
            require(0 < width <= 4096, 'invalid sscanf width')
            match = re.compile(pattern).match(data, pos, pos+width)
            if not match:
                return written
            require(match.end()-pos <= 64, 'oversized sscanf integer')
            value = int(match[0], base)
            dest = system.get(ap+8*written)
            require(dest and dest <= (1 << 64)-size, 'invalid sscanf destination')
            system.put(dest, {8: 'Q', 4: 'I', 2: 'H', 1: 'B'}[size], value & ((1 << (8 * size)) - 1))
            written += 1
            pos = match.end()
        else:
            literal = b'%' if token == b'%%' else token
            if not data.startswith(literal, pos):
                return written or (-1 if pos == len(data) else 0)
            pos += len(literal)
    return written


def call(system, name, a, b, c, d, e, f, g, h):
    if name in accelerate.FUNCTIONS:
        return accelerate.call(system.vm, name, a, b, c, d, e, f, g, h)
    from unicorn.arm64_const import UC_ARM64_REG_SP as SP
    vm = system.vm
    text, read, write = vm.text, vm.uc.mem_read, vm.uc.mem_write
    if name in ('abs', 'labs', 'div', 'ldiv'):
        width = 64 if name.startswith('l') else 32
        signed = ct.c_int64 if width == 64 else ct.c_int32
        x, y = signed(a).value, signed(b).value
        if name.endswith('abs'):
            return abs(x)
        require(y and not (x == -(1 << (width-1)) and y == -1), 'undefined integer division')
        quotient = (abs(x) // abs(y)) * (-1 if (x < 0) != (y < 0) else 1)
        remainder = x - quotient*y
        if width == 32:
            return (quotient & 0xffffffff) | ((remainder & 0xffffffff) << 32)
        from unicorn.arm64_const import UC_ARM64_REG_X1 as X1
        vm.uc.reg_write(X1, remainder & ((1 << 64)-1))
        return quotient
    if name == 'sscanf':
        return _scan_integers(system, vm.cstring(a), vm.cstring(b, 4096), vm.uc.reg_read(SP))
    if name in ('OSAtomicCompareAndSwap32Barrier', 'OSAtomicCompareAndSwap64Barrier'):
        # All guest threads share one core. A service runs to completion before
        # the next thread can access this word.
        width = 4 if '32' in name else 8
        mask = (1 << (8 * width)) - 1
        if int.from_bytes(read(c, width), 'little') != a & mask:
            return 0
        write(c, (b & mask).to_bytes(width, 'little'))
        return 1
    if name == 'sbrk':
        # The arena owns all growth. Expose its current break to probes only.
        return vm.top if not a else system.fail(12)
    if name == 'sigpending':
        system.put(a, 'I', 0)
        return 0
    if name in ('sigprocmask', 'pthread_sigmask'):
        t = system.threads.current
        old = t.signal_mask
        if b:
            mask = system.get(b, 'I') & ~((1 << 8) | (1 << 16))  # SIGKILL, SIGSTOP
            how = a & 0xffffffff
            if how not in (1, 2, 3):
                return 22 if name == 'pthread_sigmask' else system.fail(22)
            t.signal_mask = {1: old | mask, 2: old & ~mask, 3: mask}[how]
        if c:
            system.put(c, 'I', old)
        return 0
    if name == 'sigaltstack':
        t = system.threads.current
        new = struct.unpack('<QQI', read(a, 20)) if a else None
        if b:
            system.put(b, 'QQI4x', *t.signal_stack)
        if new:
            ptr, size, flags = new
            if flags & ~4:
                return system.fail(22)
            if not flags and size < 32768:
                return system.fail(12)
            t.signal_stack = (0, 0, 4) if flags else (ptr, size, 0)
        return 0
    if name in ('sigaction', 'signal'):
        # Darwin arm64 uses a handler followed by a 32-bit mask and flags.
        # Dispositions are guest-local. Never install a Windows signal handler.
        if not 0 < a < 32 or ((name == 'signal' or b) and a in (9, 17)):
            return system.fail(22)
        if not hasattr(system, 'dispositions'):
            system.dispositions = {}
        previous = system.dispositions.get(a, bytes(16))
        if name == 'signal':
            system.dispositions[a] = struct.pack('<QII', b, 0, 2)  # SA_RESTART
            return struct.unpack_from('<Q', previous)[0]
        action = bytes(read(b, 16)) if b else None
        if c:
            write(c, previous)
        if action is not None:
            system.dispositions[a] = action
        return 0
    if name == 'os_log_create':
        return vm.obj('OS_os_log', (text(a) if a else '', text(b) if b else ''))
    if name in ('os_log_type_enabled', 'os_signpost_enabled', '_os_log_impl', '_os_signpost_emit_with_name_impl'):
        # The isolated guest does not publish logs or signposts to a host collector.
        return 0
    if name == 'os_signpost_id_make_with_pointer':
        return b
    if name in ('atof', 'strtod', 'strtof', 'strtold', 'strtod_l', 'strtof_l', 'strtold_l'):
        return _floating(system, name, a, b)
    if name in ('atoi', 'atol', 'atoll'):
        value = system.call('strtoll', a, 0, 10, 0, 0, 0, 0, 0)
        return ct.c_int32(value).value if name == 'atoi' else value
    if name == 'strndup':
        require(b <= 4 << 20, 'strndup too large')
        length = system.call('strnlen', a, b, 0, 0, 0, 0, 0, 0)
        target = system._malloc(length + 1)
        write(target, bytes(read(a, length)) + b'\0')
        return target
    # No host networking. Let applications handle an unavailable network
    # through the normal Darwin error paths, without inventing any replies.
    if name == 'socket':
        return system.fail(47)  # EAFNOSUPPORT
    if name == 'connect':
        return system.fail(9)   # EBADF, no sockets can be created
    if name == 'getaddrinfo':
        if d:
            system.put(d, 'Q', 0)
        return 2                # EAI_AGAIN
    if name == 'freeaddrinfo':
        require(a == 0, 'unknown address list')
        return 0
    if name in STREAM_CALLS:
        return system.fail(47 if name == 'socketpair' else 9)
    if name == '_dyld_find_unwind_sections':
        for img in getattr(vm.image, 'images', [vm.image]):
            if any(s.address <= a < s.address + s.size for s in img.segments):
                dwarf = img.sections.get(('__TEXT', '__eh_frame'), (0, 0))
                compact = img.sections.get(('__TEXT', '__unwind_info'), (0, 0))
                system.put(b, 'QQQQQ', img.base, *dwarf, *compact)
                return 1
        return 0
    if name == 'clGetPlatformIDs':
        # This host provides Metal through Vulkan. It has no guest OpenCL ICD.
        if (not b and not c) or (b and not a):
            return -30
        if c:
            system.put(c, 'I', 0)
        return -1001  # CL_PLATFORM_NOT_FOUND_KHR
    if name == 'MPSSupportsMTLDevice':
        return 0  # Metal Performance Shaders is a separate framework.
    if name == 'getopt_long':
        return _getopt(system, a, b, c, d, e)
    if name in ('bsearch', 'qsort', 'lab_compare_done'):
        return _compare(system, name, a, b, c, d, e)
    if name == 'poll':
        require(b <= 4096, 'too many guest poll descriptors')
        ready = 0
        for i in range(b):
            p = a+8*i
            fd, events = struct.unpack('<iH', read(p, 6))
            stream = system.fds.get(fd)
            result = 0
            if fd < 0:
                pass
            elif fd in (0, 1, 2):
                result = events & (1 if fd == 0 else 4)
            elif stream is None:
                result = 0x20  # POLLNVAL
            elif isinstance(stream, Endpoint):
                result = stream.ready(events)
            elif hasattr(stream, 'writer'):
                if stream.peer.closed:
                    result = 8 if stream.writer else 0x10  # POLLERR or POLLHUP
                if stream.writer and not result and len(stream.buffer) < 64 << 10:
                    result |= events & 4
                if not stream.writer and stream.buffer:
                    result |= events & 1
            elif isinstance(stream, MemoryFile):
                result = events & (int(stream.readable()) | (int(stream.writable()) << 2))
            else:
                result = events & 1
            system.put(p+6, 'H', result)
            ready += int(bool(result))
        if not ready and c & 0xffffffff:
            if not getattr(system, 'loopback', None):
                raise NotImplementedError('blocking poll on guest descriptors')
            ms = ct.c_int32(c).value
            system.threads.pause('poll', a, b, time.monotonic()+ms/1000 if ms >= 0 else None)
        return ready
    if name == 'fcntl':
        if a not in (0, 1, 2) and a not in system.fds and a not in system.dir_fds:
            return system.fail(9)
        # Darwin F_GETFD / F_SETFD. Variadic arguments start on the
        # guest stack. Never apply the flags to a host file descriptor.
        if b == 1:
            return system.fd_flags.get(a, 0)
        if b == 2:
            system.fd_flags[a] = system.get(vm.uc.reg_read(SP), 'I') & 1
            return 0
        if a in system.fds and hasattr(system.fds[a], 'writer'):
            pipe = system.fds[a]
            if b == 3:
                return pipe.flags
            if b == 4:
                pipe.flags = int(pipe.writer) | (system.get(vm.uc.reg_read(SP), 'I') & 4)
                return 0
        if isinstance(system.fds.get(a), Endpoint):
            if b == 3:
                return system.fds[a].flags
            if b == 4:
                system.fds[a].flags = 2 | (system.get(vm.uc.reg_read(SP), 'I') & 4)
                return 0
        if b == 3 and isinstance(system.fds.get(a), MemoryFile):
            return system.fds[a].flags
        if b == 3:  # F_GETFL. Guest inputs are read-only.
            return int(a in (1, 2))
        return system.fail(22)
    if name == 'fstat':
        if a in system.dir_fds:
            return directories.stat(system, system.dir_fds[a], b)
        if a not in (0, 1, 2) and a not in system.fds:
            return system.fail(9)
        buf = bytearray(144)
        stream = system.fds.get(a)
        regular = stream is not None and stream.seekable()
        inode, links = a+1, 1
        if isinstance(stream, MemoryFile):
            inode, links = stream.data.inode, stream.data.links
            size, mode = len(stream.data), 0o100000 | getattr(stream.data, 'mode', 0o644)
        else:
            size = os.fstat(stream.fileno()).st_size if regular else 0
            mode = 0o100444 if regular else (0o20444 if stream and not hasattr(stream, 'writer') else 0o10600)
        struct.pack_into('<IHHQII', buf, 0, 1, mode, links, inode, 501, 20)
        struct.pack_into('<qqi', buf, 96, size, (size + 511) // 512, 4096)
        write(b, bytes(buf))
        return 0
    if name.startswith('CC_') and name.count('_') == 2:
        # Opaque per-process CommonCrypto handles for streaming digests.
        _, algorithm, op = name.split('_')
        contexts = system.hash_contexts
        if op == 'Init':
            if not a or (len(contexts) >= 4096 and a not in contexts):
                return 0
            contexts[a] = (algorithm, hashlib.new(algorithm.lower(), usedforsecurity=False))
            return 1
        key = b if op == 'Final' else a
        if key not in contexts or contexts[key][0] != algorithm:
            return 0
        digest = contexts[key][1]
        if op == 'Final':
            if not a:
                return 0
            write(a, digest.digest())
            del contexts[key]
            return 1
        length = c & 0xffffffff
        require(length <= 512 << 20, 'oversized digest input')
        for offset in range(0, length, 1 << 20):
            digest.update(read(b+offset, min(length-offset, 1 << 20)))
        return 1
    if name.startswith('CC_'):
        length = b & 0xffffffff
        require(length <= 512 << 20 and c, 'invalid digest input')
        digest = hashlib.new(name[3:].lower(), usedforsecurity=False)
        for offset in range(0, length, 1 << 20):
            digest.update(read(a + offset, min(length-offset, 1 << 20)))
        write(c, digest.digest())
        return c
    if name in ('strncat', '__strncat_chk'):
        length = call(system, 'strnlen', b, c, 0, 0, 0, 0, 0, 0)
        prefix = len(vm.cstring(a))
        require(name == 'strncat' or prefix + length < d, 'checked string exceeds destination')
        write(a + prefix, bytes(read(b, length)) + b'\0')
        return a
    if name == '_NSGetEnviron':
        return system.environ_ptr
    if name in ('_NSGetArgv','_NSGetArgc'):
        return system.argv_ptr if name == '_NSGetArgv' else system.argc_ptr
    if name == 'getprogname':
        return vm.bytes(vm.argv[0].rsplit('/',1)[-1].encode() + b'\0')
    if name.startswith('CFPreferences'):
        # Each process starts with an empty, private defaults domain.
        if name.startswith('CFPreferencesGet') and c:
            write(c, b'\0')
        return 0
    if name == '_tlv_bootstrap':
        t = system.threads.current
        for image in getattr(vm.image, 'images', [vm.image]):
            sections = {k: v for (_, k), v in image.sections.items() if k.startswith('__thread_')}
            base, n = sections.get('__thread_vars', (0, 0))
            if not (base <= a <= base+n-24 and (a-base) % 24 == 0):
                continue
            blocks = [sections[k] for k in ('__thread_data', '__thread_bss') if k in sections]
            require(blocks and not sections.get('__thread_init'), 'unsupported TLS initializer')
            start = min(pos for pos, _ in blocks)
            size = max(pos + length for pos, length in blocks) - start
            offset = system.get(a + 16)
            require(offset < size <= 8 << 20, 'invalid thread local range')
            if base not in t.local_blocks:
                p = vm.alloc(size)
                if '__thread_data' in sections:
                    pos, count = sections['__thread_data']
                    vm.copy_memory(p + pos - start, pos, count)
                t.local_blocks[base] = p
            address = t.local_blocks[base] + offset
            gate = getattr(vm, 'native_gate', None)
            if gate is not None:
                gate.remember_tlv(t, a, offset, address)
            return address
        raise ValueError('invalid thread local descriptor')
    if name in ('NSUserName', 'NSFullUserName'):
        return vm.kit.nsstring('guest', True)
    if name in ('NSHomeDirectory', 'NSTemporaryDirectory'):
        return vm.kit.nsstring('/Users/guest' if name == 'NSHomeDirectory' else '/tmp/', True)
    if name == 'NSSearchPathForDirectoriesInDomains':
        folder = {5: 'Library', 9: 'Documents', 13: 'Library/Caches',
                  14: 'Library/Application Support', 15: 'Downloads'}.get(a)
        paths = []
        if b & 1 and folder:
            path = ('/Users/guest/' if c else '~/') + folder
            paths.append(vm.kit.nsstring(path, True))
        return vm.obj('NSArray', paths, True)
    if name == 'SecTrustCopyAnchorCertificates':
        # An offline guest starts with an empty trust store. Never enumerate
        # host certificates or grant trust to a guest-supplied certificate.
        if not a:
            return -50
        system.put(a, 'Q', vm.objc.array_taking_ownership([]))
        return 0
    if name in ('rand', 'srand', 'random', 'srandom'):
        # Independent, repeatable guest PRNGs for non-security uses. The
        # sequence is implementation-defined. Leave arc4random on OS entropy.
        import random
        field = '_guest_' + name.lstrip('s')
        if not hasattr(system, field):
            setattr(system, field, random.Random(1))
        rng = getattr(system, field)
        if name.startswith('s'):
            rng.seed(a & 0xffffffff)
            return 0
        return rng.getrandbits(31)
    if name == 'arc4random':
        return int.from_bytes(os.urandom(4),'little')
    if name in ('CCRandomGenerateBytes', 'arc4random_buf'):
        require(b <= 1 << 20, 'oversized random buffer')
        if b:
            write(a, os.urandom(b))
        return 0
    if name.startswith('uuid_'):
        import uuid
        if name in ('uuid_generate', 'uuid_generate_random'):
            write(a, uuid.uuid4().bytes)
        elif name == 'uuid_clear':
            write(a, bytes(16))
        elif name == 'uuid_copy':
            write(a, bytes(read(b, 16)))
        elif name == 'uuid_is_null':
            return int(not any(read(a, 16)))
        elif name == 'uuid_compare':
            x, y = read(a, 16), read(b, 16)
            return int(x > y) - int(x < y)
        elif name == 'uuid_parse':
            raw = vm.text(a)
            if not re.fullmatch('[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}', raw):
                return -1
            write(b, uuid.UUID(raw).bytes)
        elif name.startswith('uuid_unparse'):
            raw = str(uuid.UUID(bytes=bytes(read(a, 16))))
            write(b, (raw if name.endswith('_lower') else raw.upper()).encode() + b'\0')
        else:
            raise NotImplementedError(name)
        return 0
    if name == 'backtrace':
        from unicorn.arm64_const import UC_ARM64_REG_FP as FP, UC_ARM64_REG_LR as LR
        thread = system.threads.current
        count = min(ct.c_int32(b).value, 4096)
        if count <= 0:
            return 0
        fp, pc, low = vm.uc.reg_read_batch((FP, LR, SP))
        low = max(thread.stack, low)
        result = []
        while len(result) < count:
            if not any(s.prot & 4 and s.address <= pc < s.address+s.filesz for s in vm.image.segments):
                break
            result.append(pc)
            if fp % 16 or fp < low or fp+16 > thread.stack+thread.size:
                break
            low = fp+16
            fp, pc = struct.unpack('<QQ', read(fp, 16))
        if result:
            system.put(a, 'Q'*len(result), *result)
        return len(result)
    if name == 'dladdr':
        import dyld_images
        for index, image in enumerate(getattr(vm.image, 'images', [vm.image])):
            if not any(s.address <= a < s.address + s.size for s in image.segments):
                continue
            # A dylib install name can contain @rpath. Clients need the
            # resolved guest path to find adjacent resources or plug-ins.
            path = dyld_images.call(system, '_dyld_get_image_name', index)
            symbol = max(((v, k) for k, v in image.symbols.items() if image.base <= v <= a),
                         default=(0, ''))
            system.put(b, '4Q', path, image.base,
                       vm.bytes(symbol[1].encode() + b'\0') if symbol[1] else 0, symbol[0])
            return 1
        return 0
    if name in ('posix_memalign', 'aligned_alloc'):
        align, size = (b, c) if name == 'posix_memalign' else (a, b)
        if align < 8 or align > 65536 or align & (align-1) or (name == 'aligned_alloc' and size % align):
            return 22 if name == 'posix_memalign' else system.fail(22, 0)
        p = system._malloc(size, alignment=max(16, align))
        if name == 'posix_memalign':
            if not p:
                return 12
            system.put(a, 'Q', p)
            return 0
        return p
    if name in ('malloc_create_zone', 'malloc_default_zone'):
        if name == 'malloc_default_zone' and system.default_zone:
            return system.default_zone
        require(len(system.zones) < 64, 'too many malloc zones')
        handle = vm.alloc(256)
        system.zones[handle] = ''
        for idx, method in enumerate(('size', 'malloc', 'calloc', 'valloc', 'free', 'realloc')):
            system.put(handle + 16 + idx * 8, 'Q', system.symbols['_malloc_zone_' + method])
        if name == 'malloc_default_zone':
            system.default_zone = handle
        return handle
    if name.startswith('malloc_'):
        require(a in system.zones, 'unknown allocation zone')
        if name == 'malloc_destroy_zone':
            require(a != system.default_zone, 'cannot destroy default zone')
            for ptr, zone in list(system.zone_allocations.items()):
                if zone == a:
                    system._free(ptr)
            del system.zones[a]
            return 0
        if name == 'malloc_zone_size':
            return system.live.get(b, 0) if system.zone_allocations.get(b, system.default_zone) == a else 0
        if name == 'malloc_set_zone_name':
            system.zones[a] = text(b) if b else ''
            return 0
        if name == 'malloc_zone_valloc':
            p = system._malloc(b, True, 16384)
        else:
            p = system.call(name.removeprefix('malloc_zone_'), b, c, d, e, f, g, h, 0)
        if p:
            system.zone_allocations[p] = a
        return p
    if name == 'proc_pidpath':
        if a != system.pid:
            return system.fail(3, 0)
        if not b or not 1024 <= c <= 4096:
            return system.fail(22, 0)
        path = system.executable.encode()
        if len(path) >= c:
            return system.fail(34, 0)
        write(b, path + b'\0')
        return len(path)
    if name == '_NSGetExecutablePath':
        path = getattr(system, 'executable', vm.argv[0]).encode() + b'\0'
        size = system.get(b, 'I')
        if not a or size < len(path):
            system.put(b, 'I', len(path))
            return -1
        write(a, path)
        return 0
    if name in ('listxattr', 'getxattr'):
        # This virtual filesystem exposes no extended attributes from the host.
        path = system.path(a)
        if path not in system.dirs and path not in system.readonly and path not in system.files:
            return system.fail(2)
        return 0 if name == 'listxattr' else system.fail(93)  # ENOATTR
    if name == 'access':
        path = system.path(a)
        if path not in system.dirs and path not in system.readonly and path not in system.files:
            return system.fail(2)
        mode = getattr(system.files.get(path), 'mode', system.directory_modes.get(path))
        if mode is not None and ((mode >> 6) & b) != (b & 7):
            return system.fail(13)
        if b & 2 and path not in system.files and not path.startswith(('/tmp/', '/Users/guest/')):
            return system.fail(13)
        return 0
    if name in ('realpath', 'realpath$DARWIN_EXTSN'):
        path = system.path(a)
        if path not in system.dirs and path not in system.readonly and path not in system.files:
            return system.fail(2, 0)
        buf = path.encode() + b'\0'
        if len(buf) > 1024:
            return system.fail(63, 0)
        dst = b or system._malloc(len(buf))
        write(dst, buf)
        return dst
    if name in ('wcscmp', 'wcsncmp', 'wcscoll', 'wcscoll_l'):
        limit = c if name == 'wcsncmp' else 1 << 64
        for i in range(min(limit, 1 << 20)):
            x, y = system.get(a+4*i, 'i'), system.get(b+4*i, 'i')
            if x != y or not x:
                return (x > y) - (x < y)
        require(limit <= 1 << 20, 'oversized wide comparison')
        return 0
    if name in ('wcslen', 'wcscpy', 'wcsncpy', 'wcschr', 'wcsrchr'):
        src = b if name in ('wcscpy', 'wcsncpy') else a
        if name == 'wcsncpy':
            require(c <= 1 << 20, 'oversized wide copy')
        limit = c if name == 'wcsncpy' else 1 << 20
        found = 0
        for i in range(limit):
            unit = system.get(src+4*i, 'I')
            if name in ('wcschr', 'wcsrchr') and unit == b & 0xffffffff:
                found = src+4*i
                if name == 'wcschr':
                    return found
            if not unit:
                if name == 'wcslen':
                    return i
                if name in ('wcschr', 'wcsrchr'):
                    return found
                total = c if name == 'wcsncpy' else i+1
                write(a, bytes(read(src, i*4)).ljust(4*total, bytes(1)))
                return a
        require(name == 'wcsncpy', 'unterminated wide string')
        if c:
            write(a, bytes(read(src, c*4)))
        return a
    if name.startswith('wmem'):
        require(c <= 16 << 20, 'wide memory operation too large')
        if name == 'wmemcpy':
            vm.copy_memory(a, b, 4 * c)
        elif name == 'wmemset' and c:
            write(a, struct.pack('<I', b & 0xffffffff) * c)
        elif name == 'wmemchr':
            return next((p for p in range(a, a + 4*c, 4) if system.get(p, 'I') == b & 0xffffffff), 0)
        elif name == 'wmemcmp':
            for i in range(c):
                left, right = system.get(a + 4*i, 'i'), system.get(b + 4*i, 'i')
                if left != right:
                    return 1 if left > right else -1
            return 0
        return a
    if name in ('isatty', 'tcgetattr', 'tcsetattr', 'ioctl'):
        # Captured streams and plain guest files have no terminal device.
        valid = a in (0, 1, 2) or a in system.fds
        return system.fail(25 if valid else 9, 0 if name == 'isatty' else -1)
    if name in ('lseek','pread'):
        if name == 'lseek' and a in system.dir_fds:
            if b or c:
                return system.fail(22)
            system.bulk_cursors.pop(a, None)
            return 0
        if a in (0, 1, 2):
            return system.fail(29)
        if a not in system.fds:
            return system.fail(9)
        file = system.fds[a]
        if not file.seekable():
            return system.fail(29)
        if name == 'lseek':
            if c not in (0, 1, 2):
                return system.fail(22)
            try:
                return file.seek(b if b < 1 << 63 else b - (1 << 64), c)
            except (ValueError, OSError, OverflowError):
                return system.fail(22)
        if isinstance(file, MemoryFile) and not file.readable():
            return system.fail(9)
        if d >= 1 << 63 or c > 64 << 20:
            return system.fail(22)
        saved = file.tell()
        try:
            file.seek(d)
            raw = file.read(c)
            if raw:
                write(b, raw)
            return len(raw)
        finally:
            file.seek(saved)
    if name == 'fileno':
        standard = {system.stdin: 0, vm.stdout_file: 1, system.stderr: 2}
        if a in standard:
            return standard[a]
        if a in system.stream_fds:
            return system.stream_fds[a]
        # Expose a guest descriptor sharing the stream and offset, never
        # the Windows CRT descriptor. In-memory streams have no host file.
        if a not in system.streams or (system.streams[a][2] not in system.readonly
                                       and not isinstance(system.streams[a][0], MemoryFile)):
            return system.fail(9)
        fd = directories.next_fd(system)
        if fd is None:
            return system.fail(24)
        system.fds[fd] = system.streams[a][0]
        system.stream_fds[a] = fd
        return fd
    if name == 'ungetc':
        if (a & 0xffffffff) == 0xffffffff or b not in system.streams or b in system.pushback:
            return -1
        if not system.stream(b).readable():
            return -1
        system.pushback[b] = bytes([a & 255])
        system.streams[b][3] = False
        return a & 255
    if name in ('getc', 'fgetc'):
        raw = system.read_bytes(a, 1)
        if not raw:
            system.streams[a][3] = True
        return raw[0] if raw else -1
    if name in ('printf', 'vprintf', 'puts', 'putchar', 'vfprintf'):
        if name == 'vfprintf':
            payload = system.format(b, c)
        else:
            if name in ('printf', 'vprintf'):
                payload = system.format(a, b if name == 'vprintf' else vm.uc.reg_read(SP))
            elif name == 'puts':
                payload = vm.cstring(a) + b'\n'
            else:
                payload = bytes([a & 255])
            a = vm.stdout_file
        system.put_bytes(a, payload)
        return payload[0] if name == 'putchar' else len(payload)
    if name == 'mach_timebase_info':
        write(a, struct.pack('<II', 1, 1))
        return 0
    if name == 'clock':
        return (time.process_time_ns() - system.cpu_start_ns) // 1000  # Darwin UNIX03 counts microseconds
    if name in ('mach_absolute_time', 'mach_continuous_time'):
        return clocks.uptime_ns()
    if name == 'mach_host_self':
        return 0x201
    if name in ('task_set_exception_ports', 'task_get_exception_ports'):
        # There are no kernel exception listeners or host Mach ports.
        if a != 0x101:
            return 4
        if name == 'task_get_exception_ports':
            if not d:
                return 4
            system.put(d, 'I', 0)
            return 0
        return 0 if c == 0 else 46
    if name == 'host_page_size':
        if a != 0x201 or not b:
            return 4
        system.put(b, 'I', 16384)
        return 0
    if name == 'host_get_clock_service':
        service = b & 0xffffffff
        if a != 0x201 or not c or service not in (0, 1):
            return 4
        system.put(c, 'I', 0x210 + service)
        return 0
    if name == 'clock_get_time':
        if a not in (0x210, 0x211) or not b:
            return 4
        now = clocks.uptime_ns() if a == 0x210 else clocks.realtime_ns()
        sec, ns = divmod(now, 10**9)
        system.put(b, 'II', sec & 0xffffffff, ns)
        return 0
    if name == 'mach_port_deallocate':
        return 0 if a == 0x101 and b in (0, 0x201, 0x210, 0x211, system.threads.current.ident) else 15
    if name in ('host_statistics', 'host_statistics64', 'host_processor_info', 'task_info'):
        return 46  # KERN_NOT_SUPPORTED, no host CPU or VM accounting
    if name == 'mach_thread_self':
        return system.threads.current.ident
    if name in ('clock_gettime', 'clock_gettime_nsec_np', 'clock_getres'):
        a &= 0xffffffff
        fn = {0: clocks.realtime_ns, 4: clocks.uptime_ns, 5: clocks.uptime_ns,
              6: clocks.uptime_ns, 8: clocks.uptime_ns, 9: clocks.uptime_ns,
              12: time.process_time_ns, 16: time.thread_time_ns}.get(a)
        if fn is None:
            return system.fail(22, 0 if name == 'clock_gettime_nsec_np' else -1)
        if name == 'clock_gettime_nsec_np':
            return fn()
        if name == 'clock_getres':
            if b:
                tick = clocks.utc_resolution_ns if a == 0 else clocks.resolution_ns
                if a in (12, 16):
                    label = 'process_time' if a == 12 else 'thread_time'
                    tick = max(1, round(time.get_clock_info(label).resolution * 1e9))
                write(b, struct.pack('<qq', *divmod(tick, 10**9)))
            return 0
        write(b, struct.pack('<qq', *divmod(fn(), 10**9)))
        return 0
    if name == 'uname':
        fields = (b'Darwin', b'guest', b'22.0.0', b'Congeal user mode on Windows', b'arm64')
        write(a, b''.join(item.ljust(256, b'\0') for item in fields))
        return 0
    if name == 'gethostname':
        if b < 6:
            return system.fail(63)
        write(a, b'guest\0')
        return 0
    if name == 'getentropy':
        if b > 256:
            return system.fail(5)
        if b:
            write(a, os.urandom(b))
        return 0
    if name in ('getegid', 'getgid'):
        return 20
    if name == 'geteuid':
        return 501
    if name == 'getpwuid_r':
        # One synthetic account. The caller owns both the 72-byte Darwin
        # passwd struct and the storage for its six strings.
        if not e or not b:
            return 22
        system.put(e, 'Q', 0)
        if a & 0xffffffff != 501:
            return 0
        fields = (b'guest', b'*', b'', b'Guest', system.env['HOME'].encode(), b'/bin/sh')
        raw = bytearray()
        strings = []
        for value in fields:
            strings.append(c + len(raw))
            raw.extend(value + bytes(1))
        if len(raw) > d:
            return 34
        if not c:
            return 22
        write(c, bytes(raw))
        system.put(b, 'QQIIQQQQQQ', *strings[:2], 501, 20, 0, *strings[2:], 0)
        system.put(e, 'Q', b)
        return 0
    if name == 'getppid':
        return getattr(system, 'ppid', 1)
    if name == 'getpagesize':
        return 16384
    if name == 'kqueue':
        # This ABI has no Darwin event ports. selectors.py probes this call
        # and can fall back to poll on virtual process descriptors.
        return system.fail(78)
    if name == 'getrusage':
        who = a & 0xffffffff
        if who not in (0, 0xffffffff):
            return system.fail(22)
        if not b:
            return system.fail(14)
        # Two Darwin timevals and fourteen 64-bit counters. Attribute the
        # translator's aggregate process CPU delta to the guest user time.
        raw = bytearray(144)
        if who == 0:
            micros = max(0, time.process_time_ns() - system.cpu_start_ns)//1000
            struct.pack_into('<qi', raw, 0, *divmod(micros, 1_000_000))
        write(b, bytes(raw))
        return 0
    if name in ('getrlimit', 'setrlimit'):
        # Darwin RLIMIT_NOFILE. Keep guest descriptors independent from
        # Windows handles. Reducing the limit never closes existing files.
        if (a & 0x7fffffff) != 8:
            return system.fail(22)
        if not b:
            return system.fail(14)
        if name == 'getrlimit':
            write(b, struct.pack('<QQ', *system.nofile))
            return 0
        soft, hard = struct.unpack('<QQ', read(b, 16))
        if soft > hard:
            return system.fail(22)
        if hard > system.nofile[1]:
            return system.fail(1)
        system.nofile = (soft, hard)
        return 0
    if name == 'sysconf':
        props = {5: system.nofile[0], 29: 16384, 57: system.guest_cpus, 58: system.guest_cpus, 200: vm.heap_limit // 16384}
        return props[a] if a in props else system.fail(22)
    if name in ('newlocale', 'setlocale'):
        supported = ('', 'C', 'POSIX', 'C.UTF-8', 'en_US.UTF-8')
        if b and text(b) not in supported:
            return system.fail(2, 0)
        if name == 'setlocale':
            if b or not hasattr(system, 'locale_name'):
                system.locale_name = vm.bytes((text(b) or 'en_US.UTF-8').encode() + b'\0' if b else b'C\0')
            return system.locale_name
        # Opaque locale handle, with C numeric and UTF-8 conversion semantics.
        return system._malloc(16, zero=True)
    if name in ('nl_langinfo', 'nl_langinfo_l'):
        # Darwin nl_item IDs. The guest uses UTF-8 text and C numeric conventions.
        value = {0: b'UTF-8', 1: b'%a %b %e %H:%M:%S %Y', 2: b'%m/%d/%y',
                 3: b'%H:%M:%S', 4: b'%I:%M:%S %p', 5: b'AM', 6: b'PM',
                 50: b'.', 51: b''}.get(a & 0xffffffff, b'')
        if not hasattr(system, 'langinfo'):
            system.langinfo = {}
        if value not in system.langinfo:
            system.langinfo[value] = vm.bytes(value + b'\0')
        return system.langinfo[value]
    if name == 'freelocale':
        return system._free(a)
    if name in ('localeconv', 'localeconv_l'):
        if not hasattr(system, 'lconv'):
            dot, empty = vm.bytes(b'.\0'), vm.bytes(b'\0')
            system.lconv = vm.bytes(struct.pack('<10Q', dot, *([empty]*9)) + bytes([127])*16)
        return system.lconv
    if name == '__maskrune_l':
        return system.get(system.runes + 60 + 4*a, 'I') & b if a < 256 else 0
    if name in ('strcasecmp', 'strncasecmp', 'strcasecmp_l', 'strncasecmp_l'):
        # C locale compares ASCII bytes. Never read past the requested
        # length, or the next guest page after a mismatch or terminator.
        n = c if name.startswith('strncasecmp') else 1 << 64
        offset = 0
        while offset < n:
            require(offset < 4 << 20, 'oversized case-insensitive comparison')
            size = min(n-offset, 1024-((a+offset) & 1023), 1024-((b+offset) & 1023))
            left = read(a+offset, size).lower()
            right = read(b+offset, size).lower()
            if left != right or 0 in left:
                for x, y in zip(left, right):
                    if not x or x != y:
                        return x-y
            offset += size
        return 0
    if name == 'strcoll_l':
        left, right = vm.cstring(a), vm.cstring(b)
        return (left > right) - (left < right)
    if name == 'strxfrm_l':
        data = vm.cstring(b)
        if c:
            write(a, (data+b'\0')[:c])
        return len(data)
    if name in ('asprintf_l', 'vasprintf_l', 'asprintf', 'vasprintf'):
        fmt, args = (c, d) if name.endswith('_l') else (b, c)
        data = system.format(fmt, args if name.startswith('v') else vm.uc.reg_read(SP))
        addr = system._malloc(len(data)+1)
        write(addr, data+b'\0')
        system.put(a, 'Q', addr)
        return len(data)
    if name in ('___mb_cur_max', '___mb_cur_max_l'):
        return 4
    if name in ('mbsrtowcs_l', 'mbsnrtowcs_l', 'wcsrtombs_l', 'wcsnrtombs_l', 'mbstowcs', 'wcstombs'):
        restart = name.endswith('_l')
        wide = name.startswith('wcs')
        limit, count = (c, d) if name[3] == 'n' else (1 << 22, c)
        ptr = system.get(b) if restart else b
        consumed = made = 0
        while consumed < min(limit, 1 << 22) and (not a or made < count):
            addr = ptr + consumed*(4 if wide else 1)
            unit = system.get(addr, 'I' if wide else 'B')
            if not unit:
                if a:
                    write(a + made*(1 if wide else 4), bytes(1 if wide else 4))
                    if restart:
                        system.put(b, 'Q', 0)
                return made
            try:
                if wide:
                    size, raw = 1, chr(unit).encode()
                else:
                    size = 1 if unit < 128 else 2 if unit < 224 else 3 if unit < 240 else 4
                    if consumed + size > limit:
                        break
                    raw = struct.pack('<I', ord(bytes(read(addr, size)).decode()))
            except (ValueError, TypeError, OverflowError):
                if a and restart:
                    system.put(b, 'Q', addr)
                return system.fail(92)
            width = len(raw) if wide else 1
            if a:
                if made + width > count:
                    break
                write(a + made*(1 if wide else 4), raw)
            made += width
            consumed += size
        if a and restart:
            system.put(b, 'Q', ptr + consumed*(4 if wide else 1))
        return made
    if name in ('mbtowc', 'mbtowc_l', 'mbrtowc', 'mbrtowc_l', 'mbrlen_l'):
        if name == 'mbrlen_l':
            a, b, c = 0, a, b
        if not b:
            return 0
        if not c:
            return -2 if name.startswith('mbr') else system.fail(92)
        first = read(b, 1)[0]
        width = 1 if first < 128 else 2 if first <= 223 else 3 if first <= 239 else 4
        if width > c:
            return -2 if name.startswith('mbr') else system.fail(92)
        try:
            char = bytes(read(b, width)).decode('utf-8')
        except UnicodeError:
            return system.fail(92)
        if a:
            system.put(a, 'I', ord(char))
        return width if first else 0
    if name in ('wctomb', 'wcrtomb_l'):
        if not a:
            return int(name == 'wcrtomb_l')
        try:
            raw = chr(b & 0xffffffff).encode('utf-8')
        except ValueError:
            return system.fail(92)
        write(a, raw)
        return len(raw)
    if name in ('btowc_l', 'wctob_l'):
        return a if a < 128 else -1
    if name in ('__tolower', '___tolower_l'):
        return a + 32 if 65 <= a <= 90 else a
    if name in ('__toupper', '___toupper_l'):
        return a - 32 if 97 <= a <= 122 else a
    if name in ('strtok', 'strtok_r', 'strpbrk'):
        if name == 'strpbrk':
            delimiters = set(vm.cstring(b))
            return next((a+i for i, x in enumerate(vm.cstring(a)) if x in delimiters), 0)
        start = a or (system.get(c) if name == 'strtok_r' else getattr(system, 'last_token', 0))
        if not start:
            return 0
        data, delimiters = vm.cstring(start), set(vm.cstring(b))
        first = next((i for i, x in enumerate(data) if x not in delimiters), len(data))
        end = next((i for i in range(first, len(data)) if data[i] in delimiters), len(data))
        if end < len(data):
            write(start+end, bytes(1))
        following = start+end+1 if end < len(data) else 0
        if name == 'strtok_r':
            system.put(c, 'Q', following)
        else:
            system.last_token = following
        return start+first if first < end else 0
    if name in ('strcspn', 'strspn'):
        data = vm.cstring(a)
        chars = set(vm.cstring(b))
        return next((i for i, byte in enumerate(data) if (byte in chars) == (name == 'strcspn')), len(data))
    if name == 'strdup':
        raw = vm.cstring(a) + b'\0'
        p = system._malloc(len(raw))
        write(p, raw)
        return p
    if name == 'strnlen':
        require(b <= 64 << 20, 'oversized strnlen')
        offset = 0
        while offset < b:
            block = read(a + offset, min(4096 - ((a+offset) & 4095), b - offset))
            end = block.find(0)
            if end >= 0:
                return offset + end
            offset += len(block)
        return b
    if name in ('strlcpy', 'strlcat', '__strlcpy_chk', '__strlcat_chk', '__strncpy_chk', '__memmove_chk'):
        require(c <= 64 << 20 and (not name.endswith('_chk') or c <= d), 'checked memory operation overflow')
        if name == '__memmove_chk':
            vm.copy_memory(a, b, c)
            return a
        if name == '__strncpy_chk':
            return system.call('strncpy', a, b, c, d, e, f, g, h)
        src = vm.cstring(b)
        length = call(system, 'strnlen', a, c, 0, 0, 0, 0, 0, 0) if 'cat' in name else 0
        if length < c:
            write(a + length, src[:c - length - 1] + b'\0')
        return length + len(src)
    raise NotImplementedError(name)
