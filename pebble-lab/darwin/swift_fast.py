"""Single-CPU Swift import helpers. Never edit instructions in the application."""
from collections.abc import MutableMapping
from runtime import GATE, HEAP, require

# One marker per aligned object in the first 512 MiB of the guest arena.
# An ordinary buffer with a coincidental 3 in word 1 must not pass as an object.
MARKERS = 0x20000000000  # past the entire Metal map_ptr interval
LIMIT = 512 << 20


class StrongCounts(MutableMapping):
    """The Swift object header is the single source of truth for strong counts."""
    def __init__(self, abi):
        self.abi = abi
        self.live = set()
        abi.uc.mem_map(MARKERS, LIMIT // 16, 1)

    def __contains__(self, p):
        return p in self.live

    def __getitem__(self, p):
        if p not in self.live:
            raise KeyError(p)
        return (self.abi.get(p+8) >> 33) + 1

    def __setitem__(self, p, count):
        require(1 <= count <= 1 << 31, 'Swift strong count overflow')
        if p not in self.live:
            self.live.add(p)
            if HEAP <= p < HEAP+LIMIT and not p & 15:
                self.abi.put(MARKERS+((p-HEAP)>>4), 'B', 1)
        self.abi.put(p+8, 'Q', ((count-1)<<33)|3)

    def __delitem__(self, p):
        self.live.remove(p)
        if HEAP <= p < HEAP+LIMIT and not p & 15:
            self.abi.put(MARKERS+((p-HEAP)>>4), 'B', 0)

    def __iter__(self):
        return iter(self.live)

    def __len__(self):
        return len(self.live)


def install(abi, stubs):
    # Tail calls to the normal import preserve the original arguments and LR.
    def helper(name, pc, words):
        key = '_swift_'+name
        delta = (stubs[key]-pc)//4-len(words)
        require(-2**25 <= delta < 2**25, 'import branch range')
        abi.put(pc, str(len(words)+1)+'I', *words, 0x14000000|(delta&0x3ffffff))
        stubs[key] = pc

    require(HEAP == 2 << 32 and LIMIT == 1 << 29, 'ARC arena base')
    abi.vm.swift = StrongCounts(abi)
    for i, name in enumerate(('retain', 'release')):
        helper(name, GATE+0x8100+i*128, [
            0xb4000260,                         # cbz x0, ret
            0xd35dfc09, 0xf100413f, 0x54000221, # lsr #29 / cmp #16 / b.ne slow
            0xf2400c1f, 0x540001e1,             # tst x0, #15 / b.ne slow
            0xd2c04009, 0xd344700a,             # mov x9, MARKERS / ubfx x10,x0,#4,#25
            0x386a6929, 0x34000169,             # ldrb w9,[x9,x10] / cbz w9,slow
            0xf9400409, 0xd280006a, 0xca0a012a, # ldr x9,[x0,#8] / mov #3 / eor
            0xd361814a, 0xb50000ca,             # lsl #31 / cbnz (special header)
            0xd2c0004a,                         # mov x10, #1<<33
            0xeb0a0129 if i else 0xab0a0129,    # subs or adds x9,x9,x10
            0x54000063 if i else 0x54000062,    # b.cc last release / b.cs overflow
            0xf9000409, 0xd65f03c0])            # str x9,[x0,#8] / ret

    # A read without a paired endAccess must still conflict with a tracked
    # write. Mirror active write addresses on the import page, read-only to
    # the guest. Tracked accesses and conflicts use the original checked path.
    pc = GATE+0x8200
    abi.writer_table = pc+64
    helper('beginAccess', pc, [
        0x37280162, 0x100001e9, 0xf940012a, # tbnz w2,#5,slow / adr x9,table / ldr x10,[x9]
        0xb40000ca, 0xf8408d2b, 0xeb00017f, # cbz x10,end / loop: ldr x11,[x9,#8]! / cmp
        0x540000a0, 0xf100054a, 0x54ffff81, # b.eq slow / subs x10,x10,#1 / b.ne loop
        0xd2800000, 0xd65f03c0])             # end: mov x0,#0 / ret


def sync_writers(abi):
    writers = [p for p, flags in abi.access.values() if flags & 1]
    require(len(writers) <= 256, 'too many simultaneous Swift writes')
    abi.put(abi.writer_table, str(len(writers)+1)+'Q', len(writers), *writers)
