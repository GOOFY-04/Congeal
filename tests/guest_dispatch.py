"""Paired ARM64 dispatch timings for two trusted Windows Unicorn builds.

Only one worker executes at a time. The measured interval includes the first
translation and the real scheduler for guest loops. Mapping tests time host API
calls with live ranges already installed. VM construction and explicit GC are outside it.
"""
import argparse
from contextlib import contextmanager
import ctypes as ct
import gc
import hashlib
import json
import multiprocessing as mp
import os
from pathlib import Path
import statistics
import struct
import sys

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CASES = ('loop', 'direct', 'blr', 'rotate-96', 'stride-64k', 'stub', 'release-nil')
CASES = (*DEFAULT_CASES, 'sync-64', 'sync-768', 'sync-1536', 'rmw-32', 'rmw-64', 'rmw-exclusive', 'snprintf', 'pair-32', 'pair-64', 'pair-stack', 'frame-call',
         'sdot', 'sdot-index', 'udot', 'udot-index', 'text-call', 'text-branch',
         'worker-call', 'worker-branch', 'text-blr', 'text-rotate', 'pages-32', 'pages-512', 'pages-2048', 'tlv', 'cosf', 'message-nil', 'flags-32', 'flags-64',
         'maps-32', 'maps-160', 'maps-384', 'maps-768',
         'maps-1k-1022', 'maps-1k-1024', 'maps-1k-1280', 'maps-1k-1600')
WARMUPS = 4


@contextmanager
def pin_thread(api, preferred):
    """Intersect the requested logical processor with inherited policy."""
    limits = api.allowed()
    if limits is None:
        raise RuntimeError('existing Windows CPU selection, leaving it unchanged')
    group, mask = limits
    allowed = {n: grade for (g, n), (_, grade, available) in api.read().items()
               if g == group and available and mask & (1 << n)}
    if not allowed or (preferred is not None and preferred not in allowed):
        raise RuntimeError('requested processor unavailable')
    number = max(sorted(allowed), key=allowed.get) if preferred is None else preferred
    select = ct.WinDLL('kernel32', use_last_error=True).SetThreadAffinityMask
    select.argtypes, select.restype = (ct.c_void_p, ct.c_size_t), ct.c_size_t
    previous = select(api.thread(), 1 << number)
    if not previous:
        raise ct.WinError(ct.get_last_error())
    try:
        yield group, number
    finally:
        if not select(api.thread(), previous):
            raise ct.WinError(ct.get_last_error())


def counter(thread):
    query = ct.WinDLL('kernel32', use_last_error=True).QueryThreadCycleTime
    query.argtypes, query.restype = (ct.c_void_p, ct.POINTER(ct.c_uint64)), ct.c_int
    value = ct.c_uint64()

    def read():
        if not query(thread, ct.byref(value)):
            raise ct.WinError(ct.get_last_error())
        return value.value

    return read


def mapping_trial(name, count, read):
    """Measure a borrowed buffer lifecycle against disjoint live RAM."""
    import unicorn as u
    from unicorn.arm64_const import UC_CPU_ARM64_MAX

    uc = u.Uc(u.UC_ARCH_ARM64, u.UC_MODE_ARM)
    if not name.startswith('maps-1k-'):
        uc.ctl_set_page_size(4096)
    uc.ctl_set_cpu_model(UC_CPU_ARM64_MAX)
    uc.mem_map(0x10000, 0x4000, 5)
    live = int(name.split('-')[-1])
    for j in range(live):
        uc.mem_map(0x1000000 + j*0x600000, 4096, 3)
    buf = ct.create_string_buffer(65536)
    host = ct.addressof(buf)
    calls = max(16, (count//16384//16)*16)

    def cycle(i):
        addr = (1 << 34) + 0x20000*((i*37) % 15)
        size = 4096*(1+i % 16)
        uc.mem_map_ptr(addr, size, 3, host)
        uc.mem_protect(addr, size, 1)
        uc.mem_protect(addr, size, 3)
        uc.mem_unmap(addr, size)

    for i in range(16):
        cycle(i)
    start = read()
    for i in range(calls):
        cycle(i)
    cycles = read()-start
    if cycles <= 0 or len(list(uc.mem_regions())) != live+1 or any(buf.raw):
        raise RuntimeError('incorrect mapping count or changed external storage')
    return cycles/calls


def sync_trial(name, count, read):
    """Refresh an existing shared view after one mapping change.

    Time only congeal_sync_v2. The initial mapping, parent-side edits and
    content checks are outside the measured interval.
    """
    from guest_shared import workers, INC
    from unicorn.unicorn_py3.unicorn import uclib
    from runtime import GATE
    live = int(name.split('-')[-1])
    vm = workers(2, INC, native=False)
    parallel = vm.scheduler.parallel
    try:
        base = 0x2000000
        for i in range(live):
            vm.uc.mem_map(base + i*8192, 4096, 3)
        shared = parallel.shared
        if not shared.prepare(vm, parallel._imports(vm), 2):
            raise RuntimeError('shared CPU unavailable')
        child = shared.views[0].uc
        if not hasattr(uclib, 'congeal_sync_v2'):
            raise RuntimeError('shared CPU mapping refresh unavailable')
        calls = max(32, count//4096)
        cycles = 0
        for i in range(calls):
            addr = base + ((i*109) % live)*8192
            vm.uc.mem_unmap(addr, 4096)
            vm.uc.mem_map(addr, 4096, 1 if i % 2 else 3)
            marker = struct.pack('<QQ', i, addr)
            vm.uc.mem_write(addr, marker)
            args = child._uch, vm.uc._uch, uclib.congeal_generation_v1(vm.uc._uch), GATE, None, 0
            start = read()
            ok = uclib.congeal_sync_v2(*args)
            cycles += read()-start
            if not ok or child.mem_read(addr, 16) != marker:
                raise RuntimeError('shared CPU mapping refresh failed')
        if cycles <= 0 or sorted(child.mem_regions()) != sorted(vm.uc.mem_regions()):
            raise RuntimeError('unexpected worker memory layout')
        return cycles/calls
    finally:
        parallel.close()


def atomic_trial(name, count, read):
    """One actual shared CPU with private translation and a live RW parent view.

    Pin only this CPU. Contention is measured separately by guest_shared.py.
    """
    from guest_shared import CODE, DATA, RETURN, X0, workers
    from unicorn.arm64_const import UC_ARM64_REG_PC
    # Increment one shared word with LDADDAL or LDAXR / STLXR.
    body = {'rmw-32': (0xb8e10002,), 'rmw-64': (0xf8e10002,),
            'rmw-exclusive': (0xc85ffc02, 0x91000444, 0xc805fc04, 0x35ffffa5)}[name]
    code = (0xd2800021, *body, 0xf1000463,
            0x54000001 | ((-(len(body)+1) & 0x7ffff) << 5), 0xaa0203e0, 0xd65f03c0)
    vm = workers(2, code, native=False)
    parallel = vm.scheduler.parallel
    try:
        if not parallel.shared.prepare(vm, parallel._imports(vm), 2):
            raise RuntimeError('shared CPU unavailable')
        lane = parallel.shared.views[0]
        uc = lane.uc
        from guest_scheduler import LR
        uc.reg_write_batch([(X0, DATA), (X0+3, count), (LR, RETURN)])
        start = read()
        lane.clock.run(uc, CODE+512, RETURN, 30_000_000)
        cycles = read()-start
        if (cycles <= 0 or uc.reg_read(UC_ARM64_REG_PC) != RETURN or uc.reg_read(X0) != count-1
                or uc.reg_read(X0+3) or int.from_bytes(vm.uc.mem_read(DATA, 8), 'little') != count):
            raise RuntimeError('unexpected atomic result')
        return cycles/count, lane.clock.inline, vm.native_gate.inline
    finally:
        parallel.close()


def worker_text_trial(name, count, read):
    """Run a cross-page loop on one resident shared ARM64 engine."""
    from guest_shared import INC, RETURN, X0, workers
    from slice_clock import link_text
    from unicorn.arm64_const import UC_ARM64_REG_PC
    from unicorn.unicorn_py3.unicorn import uclib
    vm = workers(2, INC, native=False)
    parallel = vm.scheduler.parallel
    try:
        base = 0x2000000
        vm.uc.mem_map(base, 65536, 5)
        call = name == 'worker-call'
        forward, back = (0x94001000, 0xd65f03c0) if call else (0x14001000, 0x17fff000)
        vm.uc.mem_write(base, struct.pack('<4I', forward, 0xf10006f7, 0x54ffffc1, 0xd65f0300))
        vm.uc.mem_write(base+16384, struct.pack('<2I', 0x91000400, back))
        if link_text(vm.uc, [(base, 65536)]) != 1:
            raise RuntimeError('parent text registration unavailable')
        if not parallel.shared.prepare(vm, parallel._imports(vm), 2):
            raise RuntimeError('shared CPU unavailable')
        lane = parallel.shared.views[0]
        if hasattr(uclib, 'congeal_worker_text_v1') and lane.linked_text != 1:
            raise RuntimeError('shared text registration failed')
        uc = lane.uc
        uc.reg_write_batch([(X0, 0), (X0+23, count), (X0+24, RETURN)])
        start = read()
        lane.clock.run(uc, base, RETURN, 30_000_000)
        cycles = read()-start
        if (cycles <= 0 or uc.reg_read(UC_ARM64_REG_PC) != RETURN or
                uc.reg_read(X0) != count or uc.reg_read(X0+23)):
            raise RuntimeError('unexpected shared branch result')
        return cycles/count, lane.clock.inline, vm.native_gate.inline
    finally:
        parallel.close()


def trial(name, count, read):
    from guest_scheduler import CODE, LEFT, RETURN, X0, SchedulerGuest
    from unicorn.arm64_const import UC_CPU_ARM64_MAX, UC_ARM64_REG_PC

    if name.startswith('worker-'):
        return worker_text_trial(name, count, read)
    if name.startswith('rmw-'):
        return atomic_trial(name, count, read)
    if name.startswith('sync-'):
        return sync_trial(name, count, read), None, None
    if name.startswith('maps-'):
        return mapping_trial(name, count, read), None, None
    vm = SchedulerGuest(native=True, resources=name in ('tlv', 'snprintf'), cpu_model=UC_CPU_ARM64_MAX)
    vm.abi.functions = set()
    uc = vm.uc
    if uc.ctl_get_cpu_model() != UC_CPU_ARM64_MAX:
        raise RuntimeError('expected ARM64 MAX CPU model')
    base, entry = 0x100000, CODE+640
    regs = [(X0, 0), (X0+24, RETURN)]
    if name in ('sdot', 'sdot-index', 'udot', 'udot-index'):
        from guest_engine import dot_word
        from unicorn.arm64_const import UC_ARM64_REG_Q0 as Q0
        # Four independent accumulators, high and low indexed operands.
        indexed = name.endswith('-index')
        unsigned = name.startswith('u')
        regs += [(X0+23, count), (Q0+4, int.from_bytes(bytes(range(240, 256)), 'little')),
                 (Q0+5, int.from_bytes(bytes(range(16)), 'little'))]
        regs += [(Q0+i, 0) for i in range(4)]
        body = [dot_word(i, 4, 5, 16, unsigned, i if indexed else None) for i in range(4)]
        vm.code(640, *body, 0xF10006F7, 0x54FFFF61, 0xD65F0300)
        calls, expected = 4*count, 0
    elif name in ('flags-32', 'flags-64'):
        # Repeated carry and overflow consumers. A maximum positive
        # signed integer plus one always sets V and a zero minus one
        # always clears C. Include a dependent conditional increment.
        w = 0x80000000 if name == 'flags-64' else 0
        regs += [(X0+23, count), (X0+4, (1 << (63 if w else 31))-1), (X0+5, 0)]
        # ADDS w/x6,w/x4,#1 / CINC x0,x0,vs / SUBS w/x7,w/x5,#1 / CINC x0,x0,cc
        body = [w | 0x31000486, 0x9A807400, w | 0x710004A7, 0x9A802400]*3
        vm.code(640, *body, 0xF10006F7, 0x54FFFE61, 0xD65F0300)
        calls, expected = 6*count, 6*count
    elif name == 'snprintf':
        from guest_scheduler import SP, RIGHT
        vm.heap_size = 4096
        uc.mem_write(CODE+768, b'%s_%d\x00')
        uc.mem_write(LEFT, b'layer\x00')
        uc.mem_write(LEFT+256, struct.pack('<QQ', LEFT, 11))
        regs += [(X0+19, RIGHT), (X0+20, CODE+768), (X0+22, vm.stubs['_snprintf']),
                 (X0+23, count), (SP, LEFT+256)]
        # Restore arguments, call, count down to zero, return via x24.
        vm.code(640, 0xaa1303e0, 0xd2800801, 0xaa1403e2, 0xd63f02c0,
                0xf10006f7, 0x54ffff61, 0xd65f0300)
        calls, expected = count, 8
    elif name == 'frame-call':
        # Repeated leaf calls with a saved frame pointer, mixed 32/64-bit
        # spills, two basic blocks and a return through the saved LR.
        from guest_scheduler import SP
        from guest_memory import integer_pair
        uc.mem_map(base, 8192, 5)
        entry = base
        body = [0x94000004, 0xF10006F7, 0x54FFFFC1, 0xD65F0300,
                integer_pair(False, 8, 29, 30, 31, 3, -6),  # stp x29,x30,[sp,#-48]!
                0x910003FD, 0xF9000BB3, 0x91000413,      # fp = sp, save x19, x19 = x0+1
                0xB9001BB3, 0xF100027F, 0x54000061,      # spill w19, cmp x19,#0, b.ne
                0xD2800000, 0x14000002, 0xB9801BA0,      # zero or ldrsw x0,[fp,#24]
                0xF9400BB3, 0x910003BF,                  # restore x19, sp
                integer_pair(True, 8, 29, 30, 31, 1, 6),  # ldp x29,x30,[sp],#48
                0xD65F03C0]
        uc.mem_write(base, struct.pack(f'<{len(body)}I', *body))
        regs += [(SP, LEFT+512), (X0+19, 99), (X0+23, count)]
        calls, expected = count, count
    elif name.startswith('pair-'):
        # Six stores and loads around a tiny function, or one pair in
        # each direction. Check the loaded data after every timed run.
        from guest_memory import integer_pair
        width = 4 if name == 'pair-32' else 8
        index = 3 if name == 'pair-stack' else 1
        regs += [(X0+3, LEFT+128), (X0+23, count)]
        regs += [(X0+i, i+100) for i in range(4, 4+2*index)]
        body = [integer_pair(False, width, 4+i*2, 5+i*2, 3, 2, 2*i) for i in range(index)]
        body += [integer_pair(True, width, 10+i*2, 11+i*2, 3, 2, 2*i) for i in reversed(range(index))]
        body += [0x8b0a0000, 0xf10006f7, 0x54000001 | ((-(len(body)+2) & 0x7ffff) << 5), 0xd65f0300]
        vm.code(640, *body)
        calls, expected = count, 104*count
    elif name == 'tlv':
        from types import SimpleNamespace
        from guest_scheduler import RIGHT
        vm.image = SimpleNamespace(sections={('__DATA', '__thread_vars'): (LEFT, 24),
                                             ('__DATA', '__thread_bss'): (RIGHT, 64)})
        vm.alloc = lambda n: RIGHT+128
        vm.heap_size = 4096
        uc.mem_write(LEFT+16, struct.pack('<Q', 8))
        # Set the descriptor for each call and accumulate every returned address.
        regs += [(X0+19, LEFT), (X0+22, vm.stubs['__tlv_bootstrap']), (X0+23, count), (X0+25, 0)]
        vm.code(640, 0xAA1303E0, 0xD63F02C0, 0x8B000339, 0xF10006F7, 0x54FFFF81, 0xD65F0300)
        calls, expected = count, RIGHT+136
    elif name == 'cosf':
        from unicorn.arm64_const import UC_ARM64_REG_Q0
        # Restore the same finite input before each call. cosf(0) is exact.
        regs += [(X0+22, vm.stubs['_cosf']), (X0+23, count)]
        vm.code(640, 0x1E2703E0, 0xD63F02C0, 0xF10006F7, 0x54FFFFA1, 0xD65F0300)
        calls, expected = count, 0
    elif name in ('text-call', 'text-branch', 'text-blr', 'text-rotate'):
        # Call or jump to a different page of the same immutable RX region.
        from slice_clock import link_text
        uc.mem_map(base, 65536, 5)
        entry = base
        call = name != 'text-branch'
        forward = {'text-blr': 0xD63F0060, 'text-rotate': 0xD63F0060,
                   'text-call': 0x94001000, 'text-branch': 0x14001000}[name]
        back = 0xD65F03C0 if call else 0x17FFF000
        uc.mem_write(base, struct.pack('<4I', forward, 0xF10006F7, 0x54FFFFC1, 0xD65F0300))
        uc.mem_write(base+16384, struct.pack('<2I', 0x91000400, back))
        regs += [(X0+3, base+16384), (X0+23, count)]
        calls, expected = count, count
        if name == 'text-rotate':
            # BLR alternates two functions. Each returns to the same caller.
            # Toggle the difference bit with EOR x3, x3, x4 before the call.
            uc.mem_write(base, struct.pack('<5I', 0xCA040063, forward, 0xF10006F7,
                                            0x54FFFFA1, 0xD65F0300))
            uc.mem_write(base+24576, struct.pack('<2I', 0x91000C00, back))
            regs += [(X0+4, 8192)]
            expected = 2*count + count % 2
        link_text(uc, [(base, 65536)])
    elif name in ('pages-32', 'pages-512', 'pages-2048'):
        # Touch the first 64-bit word of every 1 KiB page in a power-of-two
        # working set. Check both the running sum and actual writes.
        n = int(name.split('-')[1])
        uc.mem_map(base, n*1024, 3)
        # add x2,x19,x4,lsl #10 / ldr x5,[x2] / add x5,x5,#1 /
        # str x5,[x2] / add x0,x0,x5 / add x4,x4,#1 / and x4,x4,x22 /
        # subs x23,x23,#1 / b.ne loop / ret x24
        vm.code(640, 0x8B042A62, 0xF9400045, 0x910004A5, 0xF9000045, 0x8B050000,
                0x91000484, 0x8A160084, 0xF10006F7, 0x54FFFF01, 0xD65F0300)
        regs += [(X0+4, 0), (X0+19, base), (X0+22, n-1), (X0+23, count)]
        rounds, extra = divmod(count, n)
        calls, expected = count, n*rounds*(rounds+1)//2 + extra*(rounds+1)
    elif name in ('rotate-96', 'stride-64k'):
        n, step = (96, 8) if name == 'rotate-96' else (128, 65536)
        uc.mem_map(base, (n*step+4095) & ~4095, 5)
        targets = [base+i*step for i in range(n)]
        for i, addr in enumerate(targets):
            uc.mem_write(addr, struct.pack('<2I', 0x91000000 | (i+1) << 10, 0xD65F03C0))
        uc.mem_write(LEFT, struct.pack(f'<{n}Q', *targets))
        # Reset pointer and inner count, load next target, BLR, inner and outer loops, RET.
        vm.code(640, 0xAA1303F5, 0xAA1603F4, 0xF84086A3, 0xD63F0060, 0xF1000694,
                0x54FFFFA1, 0xF10006F7, 0x54FFFF21, 0xD65F0300)
        outer = count // n
        regs += [(X0+19, LEFT), (X0+22, n), (X0+23, outer)]
        calls, expected = outer*n, outer*n*(n+1)//2
    else:
        uc.mem_map(base, 8192, 5)
        uc.mem_write(base, struct.pack('<2I', 0x91000400, 0xD65F03C0))  # add x0,#1 / ret
        nil = {'message-nil': '_objc_msgSend', 'release-nil': '_objc_release'}
        target = vm.stubs[nil[name]] if name in nil else base
        callee = base
        if name == 'stub' or name in nil:
            # Model a cross-page BL into an immutable LDR / BR trampoline.
            callee = base+4096
            uc.mem_write(callee, struct.pack('<2I', 0xF94000B0, 0xD61F0200))
            uc.mem_write(LEFT, struct.pack('<Q', target))
        branch = 0x94000000 | ((callee-entry)//4 & 0x3FFFFFF)
        op = {'loop': 0x91000400, 'blr': 0xD63F0060}.get(name, branch)
        vm.code(640, op, 0xF10006F7, 0x54FFFFC1, 0xD65F0300)
        regs += [(X0+3, base), (X0+5, LEFT), (X0+23, count)]
        calls, expected = count, 0 if name in nil else count
    uc.reg_write_batch(regs)
    start = read()
    vm.scheduler.run(entry, RETURN, 30_000_000)
    cycles = read()-start
    if (cycles <= 0 or uc.reg_read(UC_ARM64_REG_PC) != RETURN or uc.reg_read(X0) != expected
            or uc.reg_read(X0+23) or vm.scheduler.block_visits <= 0
            or vm.events['objc_release'] != (calls if name == 'release-nil' else 0)):
        raise RuntimeError(f'unexpected {name} CPU state or import count')
    if name == 'message-nil' and (vm.events['objc_msgSend'] != calls or vm.native_gate.nil_messages != calls
                                  or vm.native_gate.objc_calls != calls):
        raise RuntimeError('incorrect nil message accounting')
    if name == 'snprintf':
        from unicorn.unicorn_py3.unicorn import uclib
        active = vm.native_gate.inline_data and hasattr(uclib, 'congeal_import_cstring_v1')
        if (uc.mem_read(RIGHT, 9) != b'layer_11\0' or vm.events['snprintf'] != calls
                or vm.native_gate.format_calls != (calls if active else 0)):
            raise RuntimeError('incorrect formatting result or call count')
    if name in ('sdot', 'sdot-index', 'udot', 'udot-index'):
        for i in range(4):
            sums = [sum(((240 if unsigned else -16)+4*j+k)*(4*(i if indexed else j)+k)
                        for k in range(4)) for j in range(4)]
            expected_v = struct.pack('<4I', *(s*count & 0xffffffff for s in sums))
            if uc.reg_read(Q0+i) != int.from_bytes(expected_v, 'little'):
                raise RuntimeError('incorrect vector dot product')
    if name == 'frame-call' and (uc.reg_read(SP) != LEFT+512 or uc.reg_read(X0+19) != 99
                                 or struct.unpack('<I', uc.mem_read(LEFT+488, 4))[0] != count):
        raise RuntimeError('incorrect frame state or spill')
    if name.startswith('pair-') and any(uc.reg_read(X0+10+i) != i+104 for i in range(index*2)):
        raise RuntimeError('incorrect pair result')
    if name == 'tlv' and (vm.events['_tlv_bootstrap'] != calls or uc.reg_read(X0+25) != expected*calls
                          or vm.native_gate.state.inline_tlv != (calls-1 if vm.native_gate.inline_data else 0)):
        raise RuntimeError('unexpected TLV result or cache usage')
    if name == 'cosf' and (vm.events['cosf'] != calls or uc.reg_read(UC_ARM64_REG_Q0) != 0x3F800000
                           or vm.native_gate.state.inline_math != (calls if vm.native_gate.inline_fp else 0)):
        raise RuntimeError('unexpected math result or call count')
    if name.startswith('pages-'):
        data = uc.mem_read(base, n*1024)
        if any(struct.unpack_from('<Q', data, i*1024)[0] != rounds+(i < extra) for i in range(n)):
            raise RuntimeError('ARM64 page writes did not match')
    return cycles/calls, vm.scheduler.clock.inline, vm.native_gate.inline


def worker(channel, engine, core):
    if engine:
        os.environ['LIBUNICORN_PATH'] = str(engine)
    else:
        os.environ.pop('LIBUNICORN_PATH', None)
    sys.path.insert(0, str(ROOT/'tests'))
    from guest_compares import u
    from unicorn.unicorn_py3.unicorn import uclib
    from host_cpu import WindowsCPU, high_qos
    dll = (engine or Path(u.__file__).parent/'lib')/'unicorn.dll'
    if u.__version__ != '2.1.4' or not dll.samefile(uclib._name):
        raise RuntimeError('unexpected Unicorn build')
    api = WindowsCPU()
    with channel, high_qos(True) as qos, pin_thread(api, core) as processor:
        read = counter(api.thread())
        channel.send((hashlib.sha256(dll.read_bytes()).hexdigest(), processor, qos))
        while (request := channel.recv()) is not None:
            response = trial(*request, read)
            gc.collect()
            channel.send(response)


def receive(channel):
    if not channel.poll(60):
        raise RuntimeError('ARM64 worker timeout')
    try:
        return channel.recv()
    except (EOFError, OSError) as exc:
        raise RuntimeError('ARM64 worker exited without a result') from exc


@contextmanager
def child(engine, core, *, target=worker, args=()):
    ctx = mp.get_context('spawn')
    parent, client = ctx.Pipe()
    proc = ctx.Process(target=target, args=(client, engine, core, *args))
    proc.start()
    client.close()
    try:
        yield parent
        parent.send(None)
        proc.join(10)
        if proc.exitcode != 0:
            raise RuntimeError('ARM64 worker failed')
    finally:
        parent.close()
        if proc.is_alive():
            proc.terminate()
        proc.join()
        proc.close()


def measure(channels, options):
    builds, cpus, policies = zip(*(receive(c) for c in channels))
    if len(set(builds)) != 2 or len(set(cpus)) != 1 or len(set(policies)) != 1:
        raise RuntimeError('expected distinct builds and identical CPU placement')
    caps, results = [None, None], {}
    for name in options.cases:
        pairs = []
        for index in range(options.pairs+WARMUPS):
            row = [0, 0]
            first = (0, 1, 1, 0, 1, 0, 0, 1)[index % 8]
            for i in (first, 1-first):
                channels[i].send((name, options.iterations))
                row[i], clock, gate = receive(channels[i])
                if clock is None and gate is None and name.startswith(('maps-', 'sync-')):
                    continue
                flags = dict(inlineClock=clock, inlineImports=gate)
                if caps[i] is not None and caps[i] != flags:
                    raise RuntimeError('engine options changed')
                caps[i] = flags
            if index >= WARMUPS:
                pairs.append(row)
        baseline, selected = map(statistics.median, zip(*pairs))
        change = 100*(statistics.median(y/x for x, y in pairs)-1)
        results[name] = dict(reference=baseline, candidate=selected, changePercent=change,
                             fasterPairs=sum(y < x for x, y in pairs), pairs=pairs)
        if not options.json:
            print(f'{name:12} {baseline:10.3f} {selected:10.3f} {change:+7.2f}%'
                  f' {results[name]["fasterPairs"]:3}/{len(pairs)}', flush=True)
    if options.json:
        print(json.dumps(dict(engineSha256=builds, processor=cpus[0], highQoS=policies[0],
                              optimizations=caps, iterations=options.iterations, warmups=WARMUPS,
                              cyclesPerOperation=results), indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('engine', type=Path, help='trusted candidate directory containing unicorn.dll')
    parser.add_argument('--reference', type=Path, help='trusted control directory, defaults to the wheel')
    parser.add_argument('--core', type=int, help='logical processor in this thread group')
    parser.add_argument('--cases', choices=CASES, nargs='+', default=DEFAULT_CASES)
    parser.add_argument('--iterations', type=int, default=2_000_000)
    parser.add_argument('--pairs', type=int, default=20)
    parser.add_argument('--json', action='store_true', help='emit individual pairs with no file paths')
    opts = parser.parse_args()
    if not 1024 <= opts.iterations <= 10_000_000 or opts.pairs not in range(4, 101, 4):
        parser.error('use 1024..10000000 iterations and 4..100 pairs in multiples of four')
    if len(set(opts.cases)) != len(opts.cases):
        parser.error('select each case once')
    if os.name != 'nt' or ct.sizeof(ct.c_void_p) != 8:
        parser.error('requires 64-bit Windows')
    for directory in (opts.engine, opts.reference):
        if directory and not (directory/'unicorn.dll').is_file():
            parser.error('expected unicorn.dll in each selected directory')
    if opts.reference and (opts.reference/'unicorn.dll').samefile(opts.engine/'unicorn.dll'):
        parser.error('choose different ARM64 builds')
    if opts.core is not None and not 0 <= opts.core < 64:
        parser.error('expected a processor index in 0..63')
    if not opts.json:
        print('cycles/op     reference  candidate   paired   faster')
    ref = opts.reference.resolve() if opts.reference else None
    with child(ref, opts.core) as left, child(opts.engine.resolve(), opts.core) as right:
        measure([left, right], opts)


if __name__ == '__main__':
    main()
