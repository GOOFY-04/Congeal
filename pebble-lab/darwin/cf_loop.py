"""Main-thread AppKit pump for default-mode Core Foundation block sources."""
import math
import time
import clocks
import run_sources
from unicorn.arm64_const import UC_ARM64_REG_LR as LR, UC_ARM64_REG_X0 as X0
from guest_errors import EventLoopReady
from image import require

FUNCTIONS = set("""
CFRunLoopObserverCreateWithHandler CFRunLoopAddObserver CFRunLoopRemoveObserver
CFRunLoopTimerCreateWithHandler CFRunLoopAddTimer CFRunLoopTimerInvalidate
CFRunLoopRemoveTimer CFRunLoopObserverInvalidate
""".split())
OBSERVER = 'CFRunLoopObserver'
TIMER = 'CFRunLoopTimer'
BEFORE_WAITING = 1 << 5
MODES = ('kCFRunLoopCommonModes', 'kCFRunLoopDefaultMode')


def current(system, main=False):
    thread = system.threads.main if main else system.threads.current
    if not hasattr(thread, 'cf_run_loop'):
        thread.cf_run_loop = system.vm.obj('NSRunLoop', dict(timers={}, owner=thread.ident))
    return thread.cf_run_loop


def selector_timer(vm, seconds, target, selector, info, repeat):
    interval = seconds if seconds > 0 else .0001
    op = vm.objc.selector_name(selector)
    return dict(valid=True, order=0, interval=interval if repeat else 0., repeat=bool(repeat),
                registrations=set(), deadline=time.monotonic()+interval, op=op,
                target=vm.ref(target, 1), info=vm.ref(info, 1))


def add_timer(vm, loop, ptr, mode):
    state = vm.handle(loop, 'NSRunLoop')
    source = vm.handle(ptr, 'NSTimer')
    require(mode in MODES, 'unsupported run-loop mode')
    if source['valid'] and (loop, mode) not in source['registrations']:
        require(all(p == loop for p, _ in source['registrations']), 'timer belongs to another loop')
        source['registrations'].add((loop, mode))
        state.setdefault('sources', {})[(vm.ref(ptr, 1), mode)] = 'NSTimer'


def remove(vm, ptr, source, loop, mode):
    state = vm.handle(loop, 'NSRunLoop')
    key = (ptr, mode)
    if key in state.get('sources', {}):
        del state['sources'][key]
        source['registrations'].remove((loop, mode))
        vm.ref(ptr, -1)


def invalidate(vm, ptr, source):
    source['valid'] = False
    for loop, mode in tuple(source['registrations']):
        remove(vm, ptr, source, loop, mode)


def call(system, name, a, b, c, d, e):
    vm = system.vm
    kind = OBSERVER if 'Observer' in name else TIMER
    if name.endswith('CreateWithHandler'):
        require(not a, 'custom CFRunLoop allocator')
        if kind == OBSERVER:
            require(b == BEFORE_WAITING, 'unsupported observer activities')
            options = dict(repeat=bool(c & 255), order=d, deadline=None)
            handler = e
        else:
            fire, interval = vm.kit._doubles(2)
            require(math.isfinite(fire) and interval == 0 and not b, 'unsupported timer')
            options = dict(repeat=False, order=c, deadline=time.monotonic() +
                           max(0., fire - (time.time() - 978307200)))
            handler = d
        require(handler, 'missing run-loop handler')
        if options['order'] >= 1 << 63:
            options['order'] -= 1 << 64
        return vm.callbacks.copy_then(handler, lambda block: vm.obj(
            kind, dict(options, block=block, valid=True, registrations=set())))
    if name.endswith('Invalidate'):
        invalidate(vm, a, vm.handle(a, kind))
        return 0
    loop, source = vm.handle(a, 'NSRunLoop'), vm.handle(b, kind)
    mode = vm.handle(c, 'NSString')
    require(mode in MODES, 'unsupported run-loop mode')
    if 'Remove' in name:
        remove(vm, b, source, a, mode)
    elif source['valid'] and (a, mode) not in source['registrations']:
        require(not source['registrations'] or all(p == a for p, _ in source['registrations']),
                'source belongs to another run loop')
        vm.ref(b, 1)
        source['registrations'].add((a, mode))
        loop.setdefault('sources', {})[(b, mode)] = kind
    return 0


def poll_event(vm, app, mask, dequeue):
    """Nonblocking NSApplication poll for scheduled keys or local window events. Peek retains queue order."""
    system = vm.extension
    for index, (when, down, code, text) in enumerate(getattr(system, 'key_events', ())):
        if when > vm.encoder.presented:
            break
        kind = 10 if down else 11
        if not mask & (1 << kind):
            continue
        window = vm.kit.message(app, 'keyWindow')
        if not window:
            return 0
        event = key_event(vm, window, down, code, text, 0)
        if dequeue:
            system.key_events.pop(index)
            system.keys_sent += 1
        return event
    preview = getattr(system, 'drawable_preview', None)
    if preview and preview.window and preview.window.events:
        data = preview.take_event(vm.kit.message(app, 'keyWindow'), mask, dequeue)
        if data:
            data['timestamp'] = clocks.uptime_ns()/1e9
            return vm.obj('NSEvent', data, True)
    return 0


def key_event(vm, window, down, code, text, flags):
    return vm.obj('NSEvent', dict(window=window, keyCode=code, type=10 if down else 11,
                                  timestamp=clocks.uptime_ns() / 1e9, characters=text,
                                  charactersIgnoringModifiers=text, modifierFlags=flags), True)


def dispatch_event(vm, event):
    """Run application-local filters before sending an event to a responder."""
    monitors = getattr(vm.kit, 'event_monitors', None)
    if not monitors:
        return _respond(vm, event)
    # Snapshot the order, skip monitors removed during delivery and let the
    # active callback finish even if it removes itself. All blocks and return
    # PCs stay inside the ARM64 emulator, including across thread switches.
    remaining = iter(tuple(monitors.items()))

    def advance(ptr):
        if not ptr:
            return 0
        kind = vm.handle(ptr, 'NSEvent')['type']
        require(0 <= kind < 64, 'invalid monitored event type')
        for token, entry in remaining:
            if monitors.get(token) is not entry or not entry[0] & (1 << kind):
                continue
            block, status = vm.callbacks.copy_block(entry[1])
            require(status == 0, 'expected retained event handler')
            pc = vm.abi.get(block+16)
            def delivered():
                result = vm.uc.reg_read(X0)
                vm.callbacks.discard_handlers([block])
                return advance(result)
            return run_sources.invoke(vm, pc, (block, ptr), delivered)
        return _respond(vm, ptr)
    return advance(event)


def _respond(vm, event):
    from mtk_frames import EVENT_TYPE
    data = vm.handle(event, 'NSEvent')
    window = data['window']
    kind = data['type']
    op = next((op for op, n in EVENT_TYPE.items() if n == kind), None)
    require(op, 'unsupported application input')
    view = vm.kit.message(window, 'firstResponder') if kind in (10, 11, 12) else 0
    view = view or vm.kit.message(window, 'contentView')
    addr = vm.objc.resolve(view, op)
    if not addr and kind not in (10, 11):
        preview = getattr(vm.extension, 'drawable_preview', None)
        if preview:
            preview.stats['unhandledEvents'] += 1
        return 0
    require(addr, 'no guest key responder')
    return vm.branch(addr, view, vm.objc.sel(op), event)


def deliver_event(vm, loop, app):
    pool = vm.service('objc_autoreleasePoolPush', *([0]*8))
    event = poll_event(vm, app, -1, True)
    if not event:
        vm.service('objc_autoreleasePoolPop', pool, *([0]*7))
        return False
    loop['callback'] = ('input', pool)
    if dispatch_event(vm, event) is not None:
        # No responder for this event. Resume the loop to drain the pool.
        vm.branch(vm.event_gate)
    return True


def run(vm, ptr):
    require(ptr == current(vm.extension, True), 'non-main NSRunLoop.run')
    state = vm.handle(ptr, 'NSRunLoop')
    require('returnAddress' not in state and 'callback' not in state, 'nested NSRunLoop.run')
    if not state.get('sources'):
        return 0
    state['returnAddress'] = vm.uc.reg_read(LR)
    return vm.branch(vm.event_gate)


def activate_window(vm, loop, app, state, preview):
    """Deliver initial focus for a guest key window on its main event loop."""
    if not state.get('running') or state.get('hidden') or state.get('activationPolicy') == 2:
        return False
    # AppKit owns focus. A client can wait for activation before asking for
    # its first drawable, and the host HWND only exists after that request.
    win = getattr(preview, 'window', None)
    attached = getattr(win, 'guest', 0) if getattr(win, 'hwnd', None) else 0
    for window in (attached, *getattr(vm.kit, 'window_order', ())):
        if window and window in vm.objects:
            info = vm.objects[window][1]
            if info.get('visible') and info.get('keyWindow') and not info.get('miniaturized'):
                break
    else:
        return False
    # The presentation thread may differ from the owner. Enter guest code
    # only here. Resume at the event gate after each delegate and observer.
    if 'activation' not in loop:
        loop['activation'] = [
            (app, 'NSApplicationDidBecomeActiveNotification', 'applicationDidBecomeActive:'),
            (window, 'NSWindowDidBecomeMainNotification', 'windowDidBecomeMain:'),
            (window, 'NSWindowDidBecomeKeyNotification', 'windowDidBecomeKey:')]
    while loop['activation']:
        sender, name, action = loop['activation'].pop(0)
        if sender not in (app, window):
            continue
        if sender == app:
            state['active'] = True
        center = getattr(vm.kit, 'singletons', {}).get('NSNotificationCenter', 0)
        observers = vm.objects[center][1] if center else {}
        pool = vm.service('objc_autoreleasePoolPush', *([0]*8))
        delegate = vm.objects[sender][1].get('delegate', 0)
        if vm.kit.post_notification(observers, name, sender, delegate=delegate, action=action) is None:
            loop['callback'] = ('input', pool)
            return True
        vm.service('objc_autoreleasePoolPop', pool, *([0]*7))
    return False


def pump(vm):
    """Resume guest code from the import gate, never re-enter the CPU emulator."""
    system = vm.extension
    require(system.threads.current is system.threads.main, 'application loop outside main thread')
    loop = vm.handle(current(system), 'NSRunLoop')
    app = vm.kit.application
    state = vm.objects[app][1] if app else {}
    stage = loop.pop('callback', None)
    vm.uc.reg_write(LR, vm.event_gate)
    if isinstance(stage, int):
        vm.ref(stage, -1)
    elif isinstance(stage, tuple) and stage[0] == 'input':
        vm.service('objc_autoreleasePoolPop', stage[1], *([0]*7))
    if stage == 'willTerminate':
        state['running'] = False
        vm.exit_status = 0
        vm.uc.emu_stop()
        return 0
    if state.get('terminationRequested'):
        delegate = state.get('delegate', 0)
        if stage == 'shouldTerminate':
            answer = vm.uc.reg_read(X0)
            require(answer in (0, 1), 'deferred termination is unsupported')
            if not answer:
                state['terminationRequested'] = False
        elif delegate:
            op = 'applicationShouldTerminate:'
            addr = vm.objc.resolve(delegate, op)
            if addr:
                loop['callback'] = 'shouldTerminate'
                return vm.branch(addr, delegate, vm.objc.sel(op), app)
        if state.get('terminationRequested'):
            op = 'applicationWillTerminate:'
            addr = vm.objc.resolve(delegate, op) if delegate else 0
            loop['callback'] = 'willTerminate'
            if addr:
                note = vm.obj('NSNotification', dict(name='NSApplicationWillTerminateNotification',
                                                       object=app, userInfo=0))
                return vm.branch(addr, delegate, vm.objc.sel(op), note)
            return vm.branch(vm.event_gate)
    preview = getattr(system, 'drawable_preview', None)
    if loop.get('activation') != [] and activate_window(vm, loop, app, state, preview):
        return None
    if ((getattr(system, 'key_events', None) and system.key_events[0][0] <= vm.encoder.presented)
            or (preview and preview.keyboard and preview.window and preview.window.events)):
        if deliver_event(vm, loop, app):
            return None
    if loop.get('custom') and (ready := run_sources.pending(vm, loop)):
        loop['callback'], perform, info = ready
        return vm.branch(perform, info)
    sources = {ptr: kind for (ptr, _), kind in loop.get('sources', {}).items()}
    timers = sorted((vm.handle(p, k)['deadline'], vm.handle(p, k)['order'], p)
                    for p, k in sources.items() if k in (TIMER, 'NSTimer'))
    if timers and timers[0][0] <= time.monotonic():
        ptr = timers[0][2]
        args = ()
    else:
        if 'cycle' not in loop:
            loop['cycle'] = [p for p, k in sources.items() if k == OBSERVER]
            loop['cycle'].sort(key=lambda p: vm.handle(p, OBSERVER)['order'])
        cycle = loop['cycle']
        while cycle and cycle[0] not in sources:
            cycle.pop(0)
        if not cycle:
            del loop['cycle']
            if loop.pop('wake', False):
                return vm.branch(vm.event_gate)
            if 'returnAddress' in loop and not sources:
                vm.uc.reg_write(LR, loop.pop('returnAddress'))
                return 0
            deadline = timers[0][0] if timers else None
            # A live swapchain is an external event source. Let other guest
            # threads run and revisit AppKit on the next window poll, even
            # when an observer is waiting for a worker to wake the loop.
            if (preview and preview.window and getattr(preview.window, 'hwnd', None)
                    and state.get('running')):
                poll = time.monotonic() + .025
                deadline = min(poll, deadline) if deadline is not None else poll
            if loop.get('custom') and any(not t.exited and t is not system.threads.main
                                          for t in system.threads.threads.values()):
                poll = time.monotonic() + .005
                deadline = min(poll, deadline) if deadline is not None else poll
            if deadline is not None:
                system.threads.pause('sleep', deadline)
                return 0
            raise EventLoopReady('NSApplication.run waiting for an external input source')
        ptr, args = cycle.pop(0), (BEFORE_WAITING,)
    source = vm.handle(ptr, sources[ptr])
    loop['callback'] = vm.ref(ptr, 1)
    if not source['repeat']:
        invalidate(vm, ptr, source)
    if sources[ptr] == 'NSTimer':
        if source['repeat']:
            interval = source['interval']
            now = time.monotonic()
            source['deadline'] = now + interval - (now-source['deadline']) % interval
        receiver, op = source['target'], source['op']
        addr = vm.objc.resolve(receiver, op)
        require(addr, 'missing guest timer selector ' + op)
        return vm.branch(addr, receiver, vm.objc.sel(op), ptr)
    block = source['block']
    return vm.branch(vm.abi.get(block+16), block, ptr, *args)
