"""NSThread target/selector entry points backed by the guest pthread scheduler."""
from image import require


def current(kit, worker):
    if not getattr(worker, 'ns_thread', 0):
        worker.ns_thread = kit._new('NSThread', dict(worker=worker, stack=worker.size))
    return worker.ns_thread


def start(kit, ptr, state):
    vm = kit.vm
    scheduler = vm.extension.threads
    require(not state.get('worker'), 'NSThread already started')
    imp = vm.objc.resolve(ptr, 'main')
    if imp:
        receiver, args = ptr, (vm.objc.sel('main'),)
    else:
        receiver, args = target(kit, state)
        imp = vm.objc.resolve(receiver, vm.objc.selector_name(args[0]))
        require(imp, 'NSThread target not implemented by the guest')
    worker = scheduler.start(imp, receiver, state.get('stack', 512 << 10), large_stack=True)
    require(worker, 'guest thread or stack budget exhausted')
    state['worker'] = worker
    worker.initial_args = args
    worker.ns_thread = vm.ref(ptr, 1)
    worker.detached = True
    worker.thread_name = state.get('name', '').encode()[:63]
    scheduler.reschedule()
    return 0


def target(kit, state):
    receiver, sel, arg = state.get('invocation', (0, 0, 0))
    require(receiver and sel, 'NSThread has no target')
    return receiver, (sel, arg)


def send(kit, ptr, state, op, a, b, c):
    vm = kit.vm
    if op == 'initWithTarget:selector:object:':
        require(a and b and 'invocation' not in state, 'invalid NSThread target')
        vm.objc.selector_name(b)
        state['invocation'] = (vm.ref(a, 1), b, vm.ref(c, 1))
        vm.objc.owned_arrays[ptr] = (a, c)
        return ptr
    worker = state.get('worker')
    if op == 'setStackSize:':
        require(not worker and a <= 128 << 20, 'invalid NSThread stack size')
        state['stack'] = ((a+16383) & -16384) or 512 << 10
        return 0
    if op == 'stackSize':
        return state.get('stack', 512 << 10)
    if op == 'setName:':
        state['name'] = kit.string(a) if a else ''
        if worker:
            worker.thread_name = state['name'].encode()[:63]
        return 0
    if op == 'name':
        return kit.nsstring(state['name'], True) if state.get('name') else 0
    if op == 'isMainThread':
        return int(worker is vm.extension.threads.main)
    if op == 'isExecuting':
        return int(bool(worker and not worker.exited))
    if op == 'isFinished':
        return int(bool(worker and worker.exited))
    if op == 'isCancelled':
        return int(state.get('cancelled', False))
    if op == 'cancel':
        state['cancelled'] = True
        return 0
    if op == 'start':
        return start(kit, ptr, state)
    if op == 'main' and 'invocation' in state:
        receiver, args = target(kit, state)
        address = vm.objc.resolve(receiver, vm.objc.selector_name(args[0]))
        require(address, 'missing guest thread target')
        return vm.branch(address, receiver, *args)
    if op == 'threadDictionary':
        if 'dictionary' not in state:
            state['dictionary'] = kit._new('NSMutableDictionary')
            vm.objc.owned_arrays[ptr] = (*vm.objc.owned_arrays.get(ptr, ()), state['dictionary'])
        return state['dictionary']
    return NotImplemented
