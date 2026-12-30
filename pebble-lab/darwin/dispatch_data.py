"""Bounded immutable Dispatch data backed exclusively by guest memory."""
from dataclasses import dataclass
from image import require


FUNCTIONS = frozenset('''
    dispatch_data_create dispatch_data_get_size dispatch_data_create_map
    dispatch_data_create_concat dispatch_data_create_subrange
    dispatch_get_global_queue dispatch_retain dispatch_release
    dispatch_source_create dispatch_source_set_event_handler dispatch_activate dispatch_source_get_data
    dispatch_source_cancel dispatch_source_testcancel notify_register_dispatch notify_cancel notify_is_valid_token
'''.split())
LIMIT = 32 << 20
KIND = 'OS_dispatch_data'


@dataclass(frozen=True)
class Region:
    address: int
    size: int
    root: int = 0


class DispatchData:
    def __init__(self, system):
        self.system = system
        self.vm = system.vm
        self.live = self.peak = 0
        self.allocations = {}
        self.empty = self.free_token = 0
        self.queues = {}
        self.pressure_type = 0
        self.sources = set()
        self.pressure_level = 1
        self.notifications = {}
        self.next_notify = 1

    def _singleton(self, kind, data):
        ptr = self.vm.obj(kind, data)
        self.vm.abi.immortal.add(ptr)
        return ptr

    def _empty(self):
        if not self.empty:
            self.empty = self._singleton(KIND, Region(0, 0))
        return self.empty

    def bind(self, stubs):
        imports = set(self.vm.image.binds.values())
        if '__dispatch_main_q' in imports:
            foundation = self.vm.foundation
            if not foundation.main_queue:
                foundation.main_queue = self._singleton('OS_dispatch_queue', dict(
                    label='com.apple.main-thread', qos=0, concurrent=False))
            stubs['__dispatch_main_q'] = foundation.main_queue
        if '__dispatch_source_type_memorypressure' in imports:
            self.pressure_type = self.vm.alloc(8)
            stubs['__dispatch_source_type_memorypressure'] = self.pressure_type
        if '__dispatch_data_empty' in imports:
            stubs['__dispatch_data_empty'] = self._empty()
        if '__dispatch_data_destructor_free' in imports:
            # A pointer-valued data import. This token is never called.
            self.free_token = self.vm.alloc(8)
            slot = self.vm.alloc(8)
            self.system.put(slot, 'Q', self.free_token)
            stubs['__dispatch_data_destructor_free'] = slot

    def region(self, ptr):
        region = self.vm.handle(ptr, KIND)
        require(isinstance(region, Region), 'invalid Dispatch data')
        return region

    def bytes(self, ptr):
        r = self.region(ptr)
        return bytes(self.vm.uc.mem_read(r.address, r.size)) if r.size else b''

    def _create(self, size, *, take=0, parts=()):
        system = self.system
        require(0 <= size <= LIMIT and self.live + size <= 4*LIMIT, 'Dispatch data size limit')
        if take:
            require(take in system.live and size <= self.vm.sizes[take] and take not in system.borrowed,
                    'invalid Dispatch allocation transfer')
        if not size:
            if take:
                system._free(take)
            return self._empty()
        addr = take or system._malloc(size)
        if not addr:
            return 0
        try:
            dest = addr
            for src, count in parts:
                if count:
                    self.vm.copy_memory(dest, src, count)
                dest += count
            ptr = self.vm.obj(KIND, Region(addr, size))
        except BaseException:
            if not take:
                system._free(addr)
            raise
        system.borrowed[addr] = self.allocations[addr] = size
        self.live += size
        self.peak = max(self.peak, self.live)
        return ptr

    def owns_loans(self, system):
        """All loans must still be our own, ordinary guest allocations."""
        return (self.system is system and self.allocations == system.borrowed
                and all(0 < n <= self.vm.sizes.get(p, 0) <= system.live.get(p, 0)
                        for p, n in self.allocations.items()))

    def destroy(self, region):
        if region.root:
            self.vm.ref(region.root, -1)
        elif region.size:
            del self.system.borrowed[region.address], self.allocations[region.address]
            self.system._free(region.address)
            self.live -= region.size

    def release_source(self, ptr, state):
        self.sources.discard(ptr)
        if state['handler']:
            self.vm.callbacks.discard_handlers([state['handler']])
        self.vm.ref(state['queue'], -1)

    def pressure(self, level):
        # Only guest-budget transitions. Do not observe host memory events.
        if level == self.pressure_level:
            return
        self.pressure_level = level
        for ptr in self.sources:
            state = self.vm.handle(ptr, 'OS_dispatch_source')
            if state['active'] and not state['cancelled'] and state['mask'] & level:
                state['data'] = level
                if state['handler']:
                    callbacks = self.vm.callbacks
                    callbacks.copy_then(state['handler'], callbacks.enqueue_main)

    def call(self, name, a, b, c, d, *rest):
        if name == 'notify_register_dispatch':
            # Keep registrations process-local. No system events, names
            # or endpoints from the host are visible inside the guest.
            if not a or not b or not c or not d or c != self.vm.foundation.main_queue:
                return 1
            if len(self.notifications) >= 128:
                return 1000000
            topic = self.vm.cstring(a, 4096)
            if not topic:
                return 1
            def register(block):
                token = self.next_notify
                self.next_notify += 1
                self.system.put(b, 'I', token)
                self.notifications[token] = (topic, block)
                return 0
            return self.vm.callbacks.copy_then(d, register)
        if name == 'notify_is_valid_token':
            return int(a in self.notifications)
        if name == 'notify_cancel':
            if a not in self.notifications:
                return 2
            self.vm.callbacks.discard_handlers([self.notifications.pop(a)[1]])
            return 0
        if name == 'dispatch_source_create':
            require(self.pressure_type and a == self.pressure_type and not b and c and not c & ~7
                    and d and d == self.vm.foundation.main_queue, 'unsupported Dispatch source')
            require(len(self.sources) < 64, 'too many memory pressure sources')
            obj = self.vm.obj('OS_dispatch_source', dict(queue=self.vm.ref(d, 1), mask=c, handler=0,
                                                        active=False, cancelled=False, data=0))
            self.sources.add(obj)
            return obj
        if name.startswith('dispatch_source_') or name == 'dispatch_activate':
            state = self.vm.handle(a, 'OS_dispatch_source')
            if name == 'dispatch_source_get_data':
                return state['data']
            if name == 'dispatch_source_testcancel':
                return int(state['cancelled'])
            if name == 'dispatch_source_cancel':
                state['cancelled'] = True
                return 0
            if name == 'dispatch_activate':
                state['active'] = True
                return 0
            if name == 'dispatch_source_set_event_handler':
                def assign(block):
                    if state['handler']:
                        self.vm.callbacks.discard_handlers([state['handler']])
                    state['handler'] = block
                    return 0
                return self.vm.callbacks.copy_then(b, assign)
        vm = self.vm
        if name == 'dispatch_get_global_queue':
            if b or a not in (0, 2, (1 << 64)-2, (1 << 64)-32768, 9, 17, 21, 25, 33):
                return 0
            if a not in self.queues:
                queue = self._singleton('OS_dispatch_queue', dict(label='global', qos=a, concurrent=True,
                                                                 dispatch=True, global_queue=True))
                self.queues[a] = queue
            return self.queues[a]
        if name in ('dispatch_retain', 'dispatch_release'):
            require(vm.objects.get(a, [None])[0] in (KIND, 'OS_dispatch_queue', 'OS_dispatch_semaphore',
                                                     'OS_dispatch_group', 'OS_dispatch_source'),
                    'expected Dispatch object')
            vm.ref(a, 1 if name == 'dispatch_retain' else -1)
            return 0
        if name == 'dispatch_data_create':
            # Neither supported destructor submits work to the supplied queue.
            if d and d != self.free_token:
                raise NotImplementedError('custom Dispatch data destructor')
            require(a or not b, 'missing Dispatch data bytes')
            if d:
                return self._create(b, take=a)
            return self._create(b, parts=((a, b),))
        r = self.region(a)
        if name == 'dispatch_data_get_size':
            return r.size
        if name == 'dispatch_data_create_map':
            if b:
                self.system.put(b, 'Q', r.address)
            if c:
                self.system.put(c, 'Q', r.size)
            return vm.ref(a, 1)
        if name == 'dispatch_data_create_subrange':
            if b >= r.size or not c:
                return self._empty()
            if b == 0 and c >= r.size:
                return vm.ref(a, 1)
            # Keep only the original owner, even for many layers of subranges.
            root = r.root or a
            ptr = vm.obj(KIND, Region(r.address+b, min(c, r.size-b), root))
            vm.ref(root, 1)
            return ptr
        if name == 'dispatch_data_create_concat':
            s = self.region(b)
            if not r.size or not s.size:
                return vm.ref(a if r.size else b, 1)
            return self._create(r.size+s.size, parts=((r.address, r.size), (s.address, s.size)))
        raise NotImplementedError('unsupported Dispatch data operation')
