"""Paired ARM64 dispatch timings for two trusted Windows Unicorn builds.

Only one worker executes at a time. The measured interval includes the first
translation and the real scheduler. VM construction and explicit GC are outside it.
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
CASES = ('loop', 'direct', 'blr', 'rotate-96', 'stride-64k', 'stub', 'release-nil')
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


def trial(name, count, read):
    from guest_scheduler import CODE, LEFT, RETURN, X0, SchedulerGuest
    from unicorn.arm64_const import UC_CPU_ARM64_MAX, UC_ARM64_REG_PC

    vm = SchedulerGuest(native=True, cpu_model=UC_CPU_ARM64_MAX)
    vm.abi.functions = set()
    uc = vm.uc
    if uc.ctl_get_cpu_model() != UC_CPU_ARM64_MAX:
        raise RuntimeError('expected ARM64 MAX CPU model')
    base, entry = 0x100000, CODE+640
    regs = [(X0, 0), (X0+24, RETURN)]
    if name in ('rotate-96', 'stride-64k'):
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
        target = vm.stubs['_objc_release'] if name == 'release-nil' else base
        callee = base
        if name in ('stub', 'release-nil'):
            # Model a cross-page BL into an immutable LDR / BR trampoline.
            callee = base+4096
            uc.mem_write(callee, struct.pack('<2I', 0xF94000B0, 0xD61F0200))
            uc.mem_write(LEFT, struct.pack('<Q', target))
        branch = 0x94000000 | ((callee-entry)//4 & 0x3FFFFFF)
        op = {'loop': 0x91000400, 'blr': 0xD63F0060}.get(name, branch)
        vm.code(640, op, 0xF10006F7, 0x54FFFFC1, 0xD65F0300)
        regs += [(X0+3, base), (X0+5, LEFT), (X0+23, count)]
        calls, expected = count, 0 if name == 'release-nil' else count
    uc.reg_write_batch(regs)
    start = read()
    vm.scheduler.run(entry, RETURN, 30_000_000)
    cycles = read()-start
    if (cycles <= 0 or uc.reg_read(UC_ARM64_REG_PC) != RETURN or uc.reg_read(X0) != expected
            or uc.reg_read(X0+23) or vm.scheduler.block_visits <= 0
            or vm.events['objc_release'] != (calls if name == 'release-nil' else 0)):
        raise RuntimeError(f'unexpected {name} CPU state or import count')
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
    parser.add_argument('--cases', choices=CASES, nargs='+', default=CASES)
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
