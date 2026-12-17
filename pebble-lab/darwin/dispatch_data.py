"""Bounded immutable Dispatch data backed exclusively by guest memory."""
from dataclasses import dataclass
from image import require


FUNCTIONS = frozenset('''
    dispatch_data_create dispatch_data_get_size dispatch_data_create_map
    dispatch_data_create_concat dispatch_data_create_subrange
    dispatch_get_global_queue dispatch_retain dispatch_release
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
        self.empty = self.free_token = 0
        self.queues = {}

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
        system.borrowed[addr] = size
        self.live += size
        self.peak = max(self.peak, self.live)
        return ptr

    def destroy(self, region):
        if region.root:
            self.vm.ref(region.root, -1)
        elif region.size:
            del self.system.borrowed[region.address]
            self.system._free(region.address)
            self.live -= region.size

    def call(self, name, a, b, c, d, *rest):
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
                                                     'OS_dispatch_group'),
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
