"""Compare ARM64 import paths on synthetic loops, including final CPU state.

This is a local microbenchmark. Timings include emulation and the scheduler.
No application, Metal library, or graphics device is needed.
"""
import argparse
import statistics
import time

from guest_scheduler import CODE, HASH_ARITY, LEFT, RETURN, SWIFT_RUNTIME, SchedulerGuest
from unicorn import arm64_const as arm


def check_path(name, count, native):
    timer = name in ('mach_absolute_time', 'mach_continuous_time')
    lock = name == 'pthread_mutex_trylock'
    vm = SchedulerGuest(native=native, resources=timer or lock)
    vm.heap_size = 8192
    vm._argument_batch()
    vm.allocation_limit = 8192
    vm.sizes = {}
    vm.alloc = lambda n: LEFT
    uc = vm.uc
    registers = ([f'X{i}' for i in range(31)] + [f'Q{i}' for i in range(32)]
                 + ['SP', 'NZCV', 'FPCR', 'FPSR', 'PC'])
    reg = {key: getattr(arm, 'UC_ARM64_REG_' + key) for key in registers}
    for i in range(31):
        uc.reg_write(reg[f'X{i}'], 0x100000003 * (i+1))
    for i in range(32):
        uc.reg_write(reg[f'Q{i}'], int.from_bytes(bytes([i+1])*16, 'little'))
    uc.reg_write(reg['FPSR'], 0x14)
    uc.reg_write(reg['FPCR'], 0x400000)  # Guest rounding control belongs to this CPU.
    uc.reg_write(reg['Q0'], (0xA5A5 << 80) | (0x3F400000 if name == 'cosf' else 0x3FE8000000000000))
    uc.reg_write_batch([(reg['X21'], vm.stubs['_free']), (reg['X22'], vm.stubs['_'+name]),
                        (reg['X23'], count), (reg['X24'], RETURN), (reg['X30'], RETURN)])
    if name == 'objc_msgSend':
        # Model a host service returning a 64-bit result from all argument registers.
        vm.dispatch = lambda super_call, *args: sum(args)
        vm.code(640, 0xD63F02C0, 0xF10006F7, 0x54FFFFC1, 0xD65F0300)
        expected = {name: count}
    elif name in ('objc_retain', 'objc_release'):
        vm.abi.functions = set()
        uc.reg_write(reg['X0'], 0)
        vm.code(640, 0xD63F02C0, 0xF10006F7, 0x54FFFFC1, 0xD65F0300)
        expected = {name: count}
    elif name == 'swift_bridgeObjectRetain' or name in HASH_ARITY:
        from types import SimpleNamespace
        from swift_abi import SwiftABI
        vm.image = SimpleNamespace(symbols={})
        vm.abi = SwiftABI(vm)
        vm.swift = {LEFT: 1}
        uc.reg_write(reg['X0'], LEFT)
        if name in HASH_ARITY:
            uc.reg_write(reg['X1'], 0x80000000ABCD517A)
            uc.reg_write(reg['X2'], 8)
        vm.code(640, 0xD63F02C0, 0xF10006F7, 0x54FFFFC1, 0xD65F0300)
        expected = {name: count}
    elif lock:
        # mov x0,x19 / blr x22 / add x25,x25,x0 / mov x0,x19 /
        # blr x21 / add x25,x25,x0 / subs x23,x23,#1 / b.ne loop / ret x24
        uc.reg_write_batch([(reg['X19'], LEFT), (reg['X21'], vm.stubs['_pthread_mutex_unlock']),
                            (reg['X25'], 0)])
        vm.code(640, 0xAA1303E0, 0xD63F02C0, 0x8B000339, 0xAA1303E0, 0xD63F02A0,
                0x8B000339, 0xF10006F7, 0x54FFFF21, 0xD65F0300)
        expected = {name: count, 'pthread_mutex_unlock': count}
    elif name == 'malloc':
        # mov x0,#17 / blr x22 / blr x21 / subs x23,x23,#1 / b.ne loop / ret x24
        vm.code(640, 0xD2800220, 0xD63F02C0, 0xD63F02A0, 0xF10006F7, 0x54FFFF81, 0xD65F0300)
        expected = {'malloc': count, 'free': count}
    else:
        # blr x22 / subs x23,x23,#1 / b.ne loop / ret x24
        vm.code(640, 0xD63F02C0, 0xF10006F7, 0x54FFFFC1, 0xD65F0300)
        expected = {name: count}
    start = time.perf_counter_ns()
    vm.scheduler.run(CODE + 640, RETURN, 60_000_000)
    end = time.perf_counter_ns()
    elapsed = (end-start) / 1e9
    if timer and not start <= uc.reg_read(reg['X0']) <= end:
        raise AssertionError('guest uptime outside the timed interval')
    if lock and (vm.scheduler.mutex or uc.reg_read(reg['X25'])):
        raise AssertionError('failed lock operation or leaked owner')
    if name == 'swift_bridgeObjectRetain' and (vm.swift != {LEFT: count+1} or uc.reg_read(reg['X0']) != LEFT):
        raise AssertionError('invalid Swift reference count or return')
    if name == 'objc_msgSend':
        # x0 accumulates the seven remaining argument registers on every call.
        expected_result = ((1+35*count) * 0x100000003) & ((1 << 64)-1)
        if uc.reg_read(reg['X0']) != expected_result:
            raise AssertionError('wrong result from Objective-C argument registers')
    if any(vm.events[k] != n for k, n in expected.items()) or vm.extension.live:
        raise AssertionError('missing import, replay or leaked allocation')
    if native:
        calls = (vm.native_gate.math_calls, vm.native_gate.unary_calls,
                 vm.native_gate.objc_calls, vm.native_gate.swift_calls)
        totals = {'malloc': (0, 2*count, 0, 0), 'objc_msgSend': (0, 0, count, 0),
                  'swift_bridgeObjectRetain': (0, 0, 0, count), **dict.fromkeys(HASH_ARITY, (0, 0, 0, count))}
        if name in ('objc_retain', 'objc_release'):
            totals[name] = (0, 0, count, 0)
            if vm.native_gate.nil_arc_calls != count or uc.reg_read(reg['X0']):
                raise AssertionError('unexpected nil ARC import route')
        if timer or lock:
            import clocks
            totals[name] = (0, 0, 0, 0)
            if vm.native_gate.inline:
                if timer and clocks.counter_scale() and vm.native_gate.clock_calls != count:
                    raise AssertionError('uptime loop bypassed the native clock')
                if lock and vm.native_gate.state.lock_calls != 2*(count-1):
                    raise AssertionError('unexpected lock fallback after warmup')
        if calls != totals.get(name, (count, 0, 0, 0)):
            raise AssertionError('unexpected fallback')
    # X0 contains the separately validated timestamp, unique per run.
    return {key: uc.reg_read(r) for key, r in reg.items() if not (timer and key == 'X0')}, elapsed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--count', type=int, default=30_000)
    parser.add_argument('--repeat', type=int, default=3)
    args = parser.parse_args()
    if not 1 <= args.count <= 1_000_000 or not 1 <= args.repeat <= 100:
        parser.error('expected 1..1000000 iterations and 1..100 repetitions')
    hashes = HASH_ARITY if SWIFT_RUNTIME.is_file() else ()
    for name in ('mach_absolute_time', 'mach_continuous_time', 'pthread_mutex_trylock',
                 'cos', 'cosf', 'malloc', 'objc_msgSend', 'objc_retain', 'objc_release', 'swift_bridgeObjectRetain', *hashes):
        elapsed = {False: [], True: []}
        for i in range(args.repeat):
            state = {}
            for native in (bool(i % 2), not bool(i % 2)):
                state[native], value = check_path(name, args.count, native)
                elapsed[native].append(value)
            differences = [k for k in state[False] if state[False][k] != state[True][k]]
            if differences:
                raise AssertionError((name, differences))
        a, b = (statistics.median(elapsed[path]) for path in (False, True))
        print(f'PASS {name} x{args.count} | median of {args.repeat} | '
              f'Python {a:.4f}s | native {b:.4f}s | {a/b:.2f}x')


if __name__ == '__main__':
    main()
