"""In-process Metal shared events. Guest blocks only run on guest workers."""
import ctypes as ct

from image import require

SHARED = 'MTLSharedEvent'
LISTENER = 'MTLSharedEventListener'
CPU_WAIT = 'waitUntilSignaledValue:timeoutMS:'
NOTIFY = 'notifyListener:atValue:block:'
QUEUE = 'OS_dispatch_queue'
EXPORTS = ('rm_shared_event_value', 'rm_shared_event_signal', 'rm_shared_event_wait')


def available(vm):
    lib = getattr(getattr(vm, 'metal', None), 'lib', None)
    return all(hasattr(lib, name) for name in EXPORTS)


def bind(vm):
    if not available(vm):
        raise NotImplementedError('rebuild the Metal backend for shared events')
    ptr, value = ct.c_void_p, ct.c_uint64
    lib = vm.metal.lib
    for name, result, args in (
        (EXPORTS[0], ct.c_bool, [ptr, ct.POINTER(value)]),
        (EXPORTS[1], ct.c_bool, [ptr, value]),
        (EXPORTS[2], ct.c_int32, [ptr, value, value]),
    ):
        fn = getattr(lib, name)
        fn.restype, fn.argtypes = result, args


def listener(vm, ptr, kind, state, op, args):
    if not getattr(vm.extension, 'queues', None):
        return NotImplemented
    if kind == 'Class':
        if state != LISTENER or op not in ('alloc', 'new'):
            return NotImplemented
        ptr = vm.objc.alloc_instance(ptr)
        if op == 'alloc':
            return ptr
        op, state = 'init', None
    if op == 'dispatchQueue':
        return state
    if op not in ('init', 'initWithDispatchQueue:'):
        return NotImplemented
    require(state is None, 'shared event listener already initialized')
    if op == 'init':
        queue = vm.extension.queues.dispatch('dispatch_queue_create', 0, 0)
    else:
        require(vm.handle(args[0], QUEUE).get('dispatch'), 'expected a C dispatch queue')
        queue = vm.ref(args[0], 1)
    vm.objects[ptr][1] = queue
    vm.objc.owned_arrays[ptr] = (queue,)
    return ptr


def value(vm, native):
    result = ct.c_uint64()
    vm.metal.checked(vm.metal.lib.rm_shared_event_value(native, ct.byref(result)))
    return result.value


def publish(enc, ptr, state, expected):
    """Confirm native advancement before making a CPU waiter or listener runnable."""
    vm = enc.vm
    current = value(vm, enc.events[ptr])
    require(current >= max(expected, state['completed']), 'missing shared event signal')
    state['completed'] = current
    queues = getattr(vm.extension, 'queues', None)
    if queues is None:
        return
    queues.threads.signal_shared_event(ptr, current)
    waiting, state['notifications'] = state.get('notifications', ()), []
    for target, queue, block in waiting:
        if current < target:
            state['notifications'].append((target, queue, block))
        else:
            if queues.submit_event(queue, block, ptr, current):
                # A commit can also redirect the PC to a completed handler.
                # Stop at the trap's final PC without replacing it with LR.
                queues.threads.reschedule()
            enc.event_notifications += 1


def message(enc, ptr, state, op, args):
    vm = enc.vm
    native = enc.events[ptr]
    if op == 'signaledValue':
        return value(vm, native)
    if op == 'setSignaledValue:':
        vm.metal.checked(vm.metal.lib.rm_shared_event_signal(native, args[0]))
        enc.event_host_signals += 1
        publish(enc, ptr, state, args[0])
        return 0
    queues = getattr(vm.extension, 'queues', None)
    if queues is None:
        return NotImplemented
    if op == CPU_WAIT:
        target, timeout_ms = args[:2]
        # The only signal that could still arrive is from another guest
        # context. A blocking host wait would prevent that context running.
        reached = vm.metal.lib.rm_shared_event_wait(native, target, 0)
        require(reached in (0, 1), 'shared event polling failed')
        enc.event_host_waits += 1
        return reached or queues.threads.wait_shared_event(ptr, target, timeout_ms)
    if op == NOTIFY:
        obj, target, block = args[:3]
        queue = vm.handle(obj, LISTENER)
        require(block and queue, 'missing shared event queue or block')
        queues.reserve_event(queue)
        vm.ref(ptr, 1)

        def registered(copied):
            state.setdefault('notifications', []).append((target, queue, copied))
            publish(enc, ptr, state, state['completed'])
            vm.ref(ptr, -1)
            return 0
        return vm.callbacks.copy_then(block, registered)
    return NotImplemented
