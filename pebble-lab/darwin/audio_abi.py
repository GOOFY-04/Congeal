"""Guest AVAudioSourceNode graph with an explicit, offline-only pull endpoint.

No audio device, timer or worker thread is opened. All block callbacks and
their copy/dispose helpers execute on the guest CPU between top-level calls.
"""
import math
import struct
from image import require
from lock_owners import LockOwners
from unicorn.arm64_const import (
    UC_ARM64_REG_X20 as SELF, UC_ARM64_REG_X8 as RESULT,
    UC_ARM64_REG_X2 as X2, UC_ARM64_REG_D0 as D0, UC_ARM64_REG_D1 as D1,
)

LIST = '9CoreAudio013UnsafeMutableB17BufferListPointerV'
PREFIX = '$s' + LIST
RATE = 48000.0
LIMIT = 4096


def bits(d):
    return int.from_bytes(struct.pack('<d', d), 'little')


class AudioABI:
    functions = (PREFIX+'Ma', PREFIX+'yACSpySo0beF0VGcfC', PREFIX+'5countSivg',
                 PREFIX+'ySo0bE0VSicir', 'lab_audio_resume', '__sincos_stret',
                 'os_unfair_lock_lock', 'os_unfair_lock_trylock', 'os_unfair_lock_unlock', '$s6Darwin5noErrs5Int32Vvg')

    def __init__(self, vm):
        self.vm = vm
        vm.abi.layout[LIST] = (8, 8, 7, 0)
        # Recipe initializer tuples: (String, Double, Double, Double) and
        # (String, OscType, Double). The Swift String owns the only reference.
        tuples = {'SS_S3dt': 40}
        for ty in vm.abi.local_descriptors.values():
            if ty.startswith('6Pebble7OscType33_') and ty.endswith('LLO'):
                tuples['SS_'+ty+'Sdt'] = 32
        for ty, size in tuples.items():
            vm.abi.layout[ty] = (size, size, 0x30007, 0)
            vm.abi.ref_offsets[ty] = (8,)
        self.locks = {}
        self.yields = set()
        self.blocks = []
        self.workspace = 0

    def _new(self, kind, value):
        p = self.vm.objc.alloc_instance(self.vm.objc.cls(kind))
        self.vm.objects[p][1] = value
        return p

    def message(self, p, op, args):
        vm = self.vm
        kind, state, _ = vm.objects.get(p, (None, None, None))
        a, b, c = (tuple(args)+(0, 0, 0))[:3]
        if kind == 'AVAudioEngine':
            if op in ('outputNode', 'mainMixerNode'):
                if op not in state:
                    node = 'AVAudioOutputNode' if op == 'outputNode' else 'AVAudioMixerNode'
                    state[op] = self._new(node, {'engine':p})
                return state[op]
            if op == 'connect:to:format:':
                require(a in state['attached'] and vm.handle(a, 'AVAudioSourceNode')
                        and state.get('mainMixerNode') == b, 'invalid audio graph')
                require(vm.handle(c, 'AVAudioFormat') == (RATE, 2), 'unsupported render format')
                require('source' not in state, 'only one source is supported')
                state.update(source=a, format=vm.ref(c, 1), frames=0)
                return 0
            if op == 'startAndReturnError:':
                # NSFeatureUnsupportedError. Never tell the guest that a
                # real-time engine started when only offline pulls are possible.
                reason = 'AVAudioEngine: only offline rendering is available'
                if a:
                    error = self._new('NSError', dict(domain='NSCocoaErrorDomain',
                                                       code=3328, reason=reason))
                    vm.abi.put(a, 'Q', vm.autorelease(error))
                vm.trace.append(reason)
                return 0
        if kind == 'AVAudioOutputNode' and op == 'outputFormatForBus:':
            require(a == 0, 'invalid output bus')
            if 'format' not in state:
                state['format'] = self._new('AVAudioFormat', (RATE, 2))
            return state['format']
        if kind == 'AVAudioFormat':
            if op == 'initStandardFormatWithSampleRate:channels:':
                if vm.uc.reg_read(D0) != bits(RATE) or (a & 0xffffffff) != 2:
                    vm.ref(p, -1)
                    return 0
                vm.objects[p][1] = (RATE, 2)
                return p
            if op == 'sampleRate':
                vm.uc.reg_write(D0, bits(state[0]))
                return 0
        if kind == 'AVAudioSourceNode' and op == 'initWithRenderBlock:':
            require(state is None and a in vm.callbacks.copies, 'expected heap audio block')
            block = vm.callbacks.call('_Block_copy', a, 0, 0, 0)
            vm.objects[p][1] = block
            self.blocks.append(block)
            return p
        return NotImplemented

    def call(self, name, a, b, c, d, *rest):
        vm = self.vm
        uc, abi = vm.uc, vm.abi
        if name == '$s6Darwin5noErrs5Int32Vvg':
            return 0
        if name == '__sincos_stret':
            val, = struct.unpack('<d', uc.reg_read(D0).to_bytes(8, 'little'))
            uc.reg_write(D0, bits(math.sin(val)))
            uc.reg_write(D1, bits(math.cos(val)))
            return None
        if name in ('os_unfair_lock_lock', 'os_unfair_lock_trylock', 'os_unfair_lock_unlock'):
            threads = getattr(getattr(self.vm, 'extension', None), 'threads', None)
            ident = threads.current.ident if threads else 1
            owner = self.locks.get(a)
            require(a and not a % 4 and abi.get(a, 'I') == int(owner is not None),
                    'invalid os_unfair_lock')
            if name == 'os_unfair_lock_unlock':
                require(owner == ident, 'unowned os_unfair_lock')
                # A blocked SVC resumes at RET. Hand off ownership before
                # making that thread runnable, without an unlocked interval.
                if threads:
                    waiting = (t for t in threads.threads.values() if t.wait == ('unfair', a))
                    waiter = next(waiting, None)
                    if waiter is not None:
                        # The guest word stays locked. Only the last waiter
                        # can safely release it without revisiting this queue.
                        # All native lanes are parked during the transfer.
                        if isinstance(self.locks, LockOwners) and next(waiting, None) is None:
                            del self.locks[a]
                            self.locks.assign_uncontested(a, waiter.ident)
                        else:
                            self.locks[a] = waiter.ident
                        waiter.wait = ()
                        threads.ready.append(waiter)
                        return 0
                del self.locks[a]
                abi.put(a, 'I', 0)
                return 0
            if owner is not None:
                if name == 'os_unfair_lock_trylock':
                    return 0
                require(threads and owner != ident, 'recursive os_unfair_lock')
                threads.pause('unfair', a)
                return 0
            self.locks[a] = ident
            abi.put(a, 'I', 1)
            return int(name == 'os_unfair_lock_trylock')
        if name == PREFIX+'Ma':
            return abi.pair(abi.meta(LIST), 0)
        if name == PREFIX+'yACSpySo0beF0VGcfC':
            abi.put(uc.reg_read(RESULT), 'Q', a)
            return 0
        if name == PREFIX+'5countSivg':
            return abi.get(abi.get(uc.reg_read(SELF)), 'I')
        if name == PREFIX+'ySo0bE0VSicir':
            base = abi.get(uc.reg_read(SELF))
            require(b < abi.get(base, 'I') and a not in self.yields, 'invalid AudioBuffer index')
            self.yields.add(a)
            # Swift _read yields AudioBuffer (two words) in x1/x2 and the
            # continuation in x0. Its backing memory stays guest-owned.
            ptr = base + 8 + b*16
            uc.reg_write(X2, abi.get(ptr+8))
            return abi.pair(abi.symbols['_lab_audio_resume'], abi.get(ptr))
        if name == 'lab_audio_resume':
            require(a in self.yields, 'invalid audio continuation')
            self.yields.remove(a)
            return 0
        raise NotImplementedError(name)

    def render_offline(self, engine, frames):
        """Pull planar stereo float samples between top-level guest calls."""
        vm = self.vm
        graph = vm.handle(engine, 'AVAudioEngine')
        require(0 < frames <= LIMIT and 'source' in graph, 'invalid offline audio pull')
        block = vm.handle(graph['source'], 'AVAudioSourceNode')
        require(block in vm.callbacks.copies, 'audio callback released')
        if not self.workspace:
            self.workspace = vm.alloc(128 + 8*LIMIT)
        stamp = self.workspace
        buffers, silent = stamp+64, stamp+112
        channels = (stamp+128, stamp+128+4*LIMIT)
        vm.uc.mem_write(stamp, bytes(128))
        vm.abi.put(stamp, 'd', graph['frames'])
        vm.abi.put(stamp+52, 'I', 1)  # kAudioTimeStampSampleTimeValid
        vm.abi.put(buffers, 'I', 2)
        for i, data in enumerate(channels):
            vm.abi.put(buffers+8+i*16, 'IIQ', 1, frames*4, data)
            vm.uc.mem_write(data, struct.pack('<f', math.nan)*frames)
        status = vm.call(vm.abi.get(block+16), block, silent, stamp, frames, buffers)
        require(not (status & 0xffffffff), 'audio render block returned an error')
        result = tuple(struct.unpack('<%df' % frames, vm.uc.mem_read(p, frames*4))
                       for p in channels)
        require(all(math.isfinite(x) for ch in result for x in ch), 'invalid audio samples')
        graph['frames'] += frames
        return result

    def close(self):
        while self.blocks:
            block = self.blocks.pop()
            if block in self.vm.callbacks.copies:
                self.vm.call(self.vm.abi.symbols['__Block_release'], block)
