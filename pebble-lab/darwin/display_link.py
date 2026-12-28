"""A single virtual 60 Hz CoreVideo output on the guest scheduler."""

import struct
import time
import clocks
from image import require
from unicorn.arm64_const import UC_ARM64_REG_LR as LR

RATE = 60
PERIOD = 1_000_000_000 // RATE


def _timestamp(tick, host):
    # CVTimeStamp includes a 24-byte SMPTETime. Advertise video, host,
    # refresh period and rate scalar only. Host time shares mach_absolute_time.
    return struct.pack('<IiqQdq24xQQ', 0, RATE, tick, host, 1., 1, 0x1b, 0)


def _tick(vm):
    threads = vm.extension.threads
    worker = threads.current
    ptr = getattr(worker, 'display_link', 0)
    state = vm.handle(ptr, 'CVDisplayLink')
    require(state['worker'] is worker, 'foreign display link tick')
    if not state['running']:
        vm.uc.reg_write(LR, state.pop('stop'))
        state['worker'] = None
        vm.ref(ptr, -1)
        return 0
    state.setdefault('stop', vm.uc.reg_read(LR))
    vm.uc.reg_write(LR, vm.display_gate)
    now = clocks.uptime_ns()
    remaining = state['deadline']-now
    if remaining > 0:
        threads.pause('sleep', time.monotonic()+remaining/1e9)
        return 0
    # Skip missed refreshes while a guest thread was busy.
    count = 1 + (-remaining // PERIOD)
    state['deadline'] += count*PERIOD
    tick = state['deadline']//PERIOD
    data = state['data']
    vm.uc.mem_write(data, _timestamp(tick-1, now) + _timestamp(tick, state['deadline']) + bytes(8))
    state['ticks'] += 1
    return vm.branch(state['callback'], ptr, data, data+80, 0, data+160, state['context'])


def call(vm, name, a, b, c):
    if name == 'lab_display_tick':
        return _tick(vm)
    if name in ('CVDisplayLinkCreateWithCGDisplay', 'CVDisplayLinkCreateWithActiveCGDisplays'):
        display, dest = (a, b) if name.endswith('CGDisplay') else (1, a)
        if not dest or display != 1:
            return -6661
        ptr = vm.obj('CVDisplayLink', dict(running=False, callback=0, context=0,
                                         ticks=0, data=vm.alloc(168), worker=None))
        vm.abi.put(dest, 'Q', ptr)
        return 0
    if name == 'CVDisplayLinkRelease':
        if a:
            vm.ref(a, -1)
        return 0
    state = vm.handle(a, 'CVDisplayLink')
    if name == 'CVDisplayLinkRetain':
        return vm.ref(a, 1)
    if name == 'CVDisplayLinkSetCurrentCGDisplay':
        return 0 if b == 1 else -6670
    if name == 'CVDisplayLinkGetNominalOutputVideoRefreshPeriod':
        return vm.abi.pair(1, RATE)
    if name == 'CVDisplayLinkGetActualOutputVideoRefreshPeriod':
        return vm.kit._return_doubles(1./RATE if state['ticks'] else 0.)
    if name == 'CVDisplayLinkIsRunning':
        return int(state['running'])
    if name == 'CVDisplayLinkSetOutputCallback':
        if not b or b % 4:
            return -6661
        state.update(callback=b, context=c)
        return 0
    if name == 'CVDisplayLinkStart':
        if state['running']:
            return -6671
        if not state['callback']:
            return -6673
        if state['worker'] is None:
            worker = vm.extension.threads.start(vm.display_gate, 0)
            if worker is None:
                return -6662
            worker.detached = True
            worker.display_link = vm.ref(a, 1)
            state['worker'] = worker
        state.update(running=True, deadline=clocks.uptime_ns()+PERIOD)
        return 0
    if name == 'CVDisplayLinkStop':
        if not state['running']:
            return -6672
        state['running'] = False
        return 0
    raise NotImplementedError(name)
