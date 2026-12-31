"""Compare AArch64 memory accesses in an isolated engine with Unicorn 2.1.4.

Each DLL runs in its own process. Record observable exception, callback,
register and memory state, including partial writes and retry behavior.
"""
import ctypes as ct
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
CODE, DATA = 0x10000, 0x40000
MASK = (1 << 64) - 1


def pair(load, first, second, base, index, delta):
    # 0=non-temporal, 1=post-index, 2=offset, 3=pre-index. Units of 16.
    return (0xac000000 | index << 23 | load << 22 | (delta & 127) << 15 |
            second << 10 | base << 5 | first)


def machine(page=1024, big=False):
    uc = u.Uc(u.UC_ARCH_ARM64, u.UC_MODE_BIG_ENDIAN if big else u.UC_MODE_ARM)
    if page != 1024:
        uc.ctl_set_page_size(page)
    uc.ctl_set_cpu_model(a.UC_CPU_ARM64_MAX)
    if uc.ctl_get_page_size() != page:
        raise RuntimeError('unexpected page size')
    uc.mem_map(CODE, 0x4000, u.UC_PROT_READ | u.UC_PROT_EXEC)
    return uc


def run(uc, pc, count=1):
    try:
        uc.emu_start(pc, pc + count * 4)
    except u.UcError as exc:
        return exc.errno
    return 0


def reg(n):
    return a.UC_ARM64_REG_SP if n == 31 else a.UC_ARM64_REG_X0 + n


def q(n):
    return a.UC_ARM64_REG_Q0 + n


def pattern(length, seed=0):
    return bytes((i * 117 + (i >> 8) + seed) & 255 for i in range(length))


def ordinary(record, page, big=False, external=False):
    uc = machine(page, big)
    raw = pattern(page * 4, 13)
    if external:
        buf = ct.create_string_buffer(len(raw))
        uc.mem_map_ptr(DATA, len(raw), 3, ct.addressof(buf))
    else:
        uc.mem_map(DATA, len(raw), 3)
    uc.mem_write(DATA, raw)
    mid = DATA + page * 2
    pc = CODE
    # Exercise hot entries as well as the first translation, including
    # every way the 32 bytes can straddle a guest page.
    for load in (True, False):
        for mode, delta in ((0, -3), (1, 4), (1, -2), (2, -64), (2, 63), (3, -3), (3, 2)):
            for rn, t, t2 in ((10, 31, 0), (31, 13, 22), (9, 27, 27)):
                uc.mem_write(pc, struct.pack('<I', pair(load, t, t2, rn, mode, delta)))
                for dist in (*range(-33, 2), 7, 31, 64):
                    addr = mid + dist
                    start = addr if mode == 1 else addr - delta * 16
                    uc.reg_write(reg(rn), start)
                    uc.reg_write(q(t), int.from_bytes(pattern(16, dist + 11), 'little'))
                    uc.reg_write(q(t2), int.from_bytes(pattern(16, dist + 142), 'little'))
                    before = bytes(uc.mem_read(addr - 2, 36))
                    dest = b''.join(uc.reg_read(q(i)).to_bytes(16, 'little') for i in (t, t2))
                    status = run(uc, pc)
                    post = uc.reg_read(reg(rn))
                    observed = bytes(uc.mem_read(addr - 2, 36))
                    out = b''.join(uc.reg_read(q(i)).to_bytes(16, 'little') for i in (t, t2))
                    if (status or uc.reg_read(a.UC_ARM64_REG_PC) != pc + 4 or
                            post != start + (delta * 16 if mode & 1 else 0)):
                        raise RuntimeError(f'writeback or execution error at {pc:x}, {dist}')
                    if not big:
                        expect = before[2:-2] if t != t2 else before[18:-2] * 2
                        if load and (out != expect or observed != before):
                            raise RuntimeError('load mismatch or modified source')
                        if not load and (out != dest or observed != before[:2] + dest + before[-2:]):
                            raise RuntimeError('store mismatch or modified guard bytes')
                    record('ordinary', [pc, dist, post, out.hex(), observed.hex()])
                pc += 4
    if external and buf.raw != bytes(uc.mem_read(DATA, len(raw))):
        raise RuntimeError('external mapping did not retain writes')


def integer_pair(load, width, first, second, base, mode, delta):
    return ((0xa8000000 if width == 8 else 0x28000000) | mode << 23 | load << 22 |
            (delta & 127) << 15 | second << 10 | base << 5 | first)


def integer_pairs(record, page, big=False, external=False):
    uc = machine(page, big)
    size = page*4
    if external:
        buf = ct.create_string_buffer(size)
        uc.mem_map_ptr(DATA, size, 3, ct.addressof(buf))
    else:
        uc.mem_map(DATA, size, 3)
    uc.mem_write(DATA, pattern(size, 143))
    mid = DATA+page*2
    pc = CODE
    order = 'big' if big else 'little'
    keys = [*range(a.UC_ARM64_REG_X0, a.UC_ARM64_REG_X0+29),
            a.UC_ARM64_REG_FP, a.UC_ARM64_REG_LR, a.UC_ARM64_REG_SP]
    for width in (4, 8):
        for load in (True, False):
            for mode, delta in ((0, -1), (1, 3), (1, -3), (2, 63), (2, -64), (3, -6), (3, 2)):
                for rn, t, t2 in ((31, 29, 30), (11, 4, 19), (9, 31, 0), (7, 5, 31), (3, 1, 1)):
                    insn = integer_pair(load, width, t, t2, rn, mode, delta)
                    uc.mem_write(pc, struct.pack('<I', insn))
                    for d in [*range(-2*width-1, 2), 32, 96]:
                        addr = mid+d
                        start = addr if mode == 1 else addr-width*delta
                        for k in (t, t2):
                            if k != 31:
                                uc.reg_write(keys[k], (0xf1e2000000001111*(k+1)+addr) & MASK)
                        uc.reg_write(keys[rn], start)
                        before = bytes(uc.mem_read(addr-1, 2*width+2))
                        expected = before
                        if not load:
                            def word(k):
                                v = 0 if k == 31 else uc.reg_read(keys[k])
                                return (v & ((1 << (8*width))-1)).to_bytes(width, order)
                            expected = before[:1]+word(t)+word(t2)+before[-1:]
                        status = run(uc, pc)
                        after = bytes(uc.mem_read(addr-1, 2*width+2))
                        result = [uc.reg_read(keys[k]) for k in (t, t2, rn)]
                        final = start + (width*delta if mode in (1, 3) else 0)
                        if status or result[-1] != final or after != expected:
                            raise RuntimeError(f'bad integer pair {insn:x} {page} {d} {status}')
                        for i, k in enumerate((t, t2)):
                            if load and k != 31 and t != t2:
                                raw = before[1+i*width:1+(i+1)*width]
                                if result[i] != int.from_bytes(raw, order):
                                    raise RuntimeError(f'wrong load {insn:x} {d} word {i}')
                        record(f'integer-pair-{width}-{load}-{mode}', [result, after.hex()])
                    pc += 4


def integer_boundary(record, load, width, kind, dist):
    uc = machine()
    end = DATA+1024
    uc.mem_map(DATA, 1024, 3)
    uc.mem_write(DATA, pattern(1024, 51))
    events = []
    if kind == 'protected':
        uc.mem_map(end, 1024, u.UC_PROT_WRITE if load else u.UC_PROT_READ)
    if kind == 'mmio':
        def read_cb(vm, off, size, _):
            events.append(['read', off, size])
            return 27+off
        def write_cb(vm, off, size, value, _):
            events.append(['write', off, size, value & MASK])
        uc.mmio_map(end, 1024, read_cb, None, write_cb, None)

    def access(vm, op, addr, size, value, _):
        events.append([op, addr, size, value & MASK, vm.reg_read(a.UC_ARM64_REG_PC),
                       vm.reg_read(reg(11)), vm.reg_read(reg(4)), vm.reg_read(reg(5))])
        if kind == 'map':
            vm.mem_map(end, 1024, 3)
            return True
        if kind == 'stop':
            vm.emu_stop()
        return False

    if kind != 'plain':
        uc.hook_add(u.UC_HOOK_MEM_INVALID, access)
    if kind in ('observe', 'stop'):
        uc.mem_map(end, 1024, 3)
        uc.hook_add(u.UC_HOOK_MEM_READ if load else u.UC_HOOK_MEM_WRITE, access)
    addr = end-dist
    values = [0xf123456789abcd00, 0xa1f3445d67eb8980]
    uc.reg_write_batch([(reg(11), addr), (reg(4), values[0]), (reg(5), values[1])])
    code = (0xd28000a2, integer_pair(load, width, 4, 5, 11, 1, 2), 0xd28000e2)
    uc.mem_write(CODE, struct.pack('<III', *code))
    status = run(uc, CODE, 3)
    regs = list(uc.reg_read_batch([a.UC_ARM64_REG_PC, reg(2), reg(11), reg(4), reg(5)]))
    if kind in ('plain', 'invalid', 'protected'):
        if (not status or regs[:3] != [CODE+4, 5, addr] or regs[3:] != values):
            raise RuntimeError(f'integer pair fault {kind} {width} {dist} {load} {status} {regs}')
    elif kind != 'stop' and (status or regs[:3] != [CODE+12, 7, addr+2*width]):
        raise RuntimeError(f'integer pair continuation {kind} {width} {dist} {load}')
    record(f'integer-{kind}-{load}-{width}', [status, regs, events, uc.mem_read(end-24, 24).hex()])


def boundary(record, load, kind, dist):
    page = 1024
    uc = machine(page)
    end = DATA + page
    events = []
    uc.mem_map(DATA, page, 3)
    uc.mem_write(DATA, pattern(page, 71))
    hooked = kind in ('hooks', 'stop')
    repair = kind in ('map', 'permit')
    mapped = kind not in ('unmapped', 'map')
    if kind == 'mmio':
        def read_cb(vm, offset, size, _):
            events.append(['r', offset, size])
            return int.from_bytes(pattern(size, offset + 41), 'little')

        def write_cb(vm, offset, size, value, _):
            events.append(['w', offset, size, value & MASK])

        uc.mmio_map(end, page, read_cb, None, write_cb, None)
    elif mapped:
        prot = (2 if load else 1) if kind in ('protected', 'permit') else 3
        uc.mem_map(end, page, prot)
        uc.mem_write(end, pattern(page, 55))

    def access(vm, op, addr, size, value, _):
        nonlocal mapped
        events.append([op, addr, size, value & MASK, vm.reg_read(a.UC_ARM64_REG_PC),
                       vm.reg_read(reg(11)), vm.reg_read(q(31)), vm.reg_read(q(7))])
        if kind == 'stop' and len(events) == 2:
            vm.emu_stop()
        if repair and not mapped:
            vm.mem_map(end, page, 3)
            mapped = True
        elif repair:
            vm.mem_protect(end, page, 3)
        return repair

    uc.hook_add(u.UC_HOOK_MEM_INVALID, access)
    if hooked:
        uc.hook_add(u.UC_HOOK_MEM_READ | u.UC_HOOK_MEM_WRITE, access)
    addr = end - dist
    uc.reg_write(reg(11), addr)
    uc.reg_write(q(31), int.from_bytes(pattern(16, 23), 'little'))
    uc.reg_write(q(7), int.from_bytes(pattern(16, 165), 'little'))
    # A preceding instruction makes a fault restored to the TB start visible.
    uc.mem_write(CODE, struct.pack('<III', 0xd28000a2, pair(load, 31, 7, 11, 1, 2), 0xd28000e2))
    status = run(uc, CODE, 3)
    state = [status, uc.reg_read(a.UC_ARM64_REG_PC), uc.reg_read(reg(2)),
             uc.reg_read(reg(11)), uc.reg_read(q(31)), uc.reg_read(q(7)),
             uc.mem_read(end - 40, 40).hex(), events]
    if mapped and kind != 'mmio':
        state.append(uc.mem_read(end, 40).hex())
    if kind in ('unmapped', 'protected') and (not status or not events or state[3] != addr):
        raise RuntimeError(f'missing fault or unexpected writeback {kind} {load} {dist}')
    if kind in ('hooks', 'map', 'permit', 'mmio') and (status or not events or state[3] != addr + 32):
        raise RuntimeError(f'missing callback or failed access {kind} {load} {dist}')
    if kind in ('protected', 'unmapped'):
        expected = ((u.UC_ERR_READ_PROT if load else u.UC_ERR_WRITE_PROT) if mapped else
                    (u.UC_ERR_READ_UNMAPPED if load else u.UC_ERR_WRITE_UNMAPPED))
        if status != expected or state[1:4] != [CODE + 4, 5, addr]:
            raise RuntimeError(f'fault state {kind} {load} {dist}')
    if repair:
        original = pattern(page, 71)[-40:] + (pattern(40, 55) if kind == 'permit' else bytes(40))
        written = pattern(16, 23) + pattern(16, 165)
        at = 40 - dist
        expected = original if load else original[:at] + written + original[at + 32:]
        result = state[4].to_bytes(16, 'little') + state[5].to_bytes(16, 'little')
        if (bytes.fromhex(state[6] + state[8]) != expected or result != expected[at:at + 32] or
                state[1:3] != [CODE + 12, 7]):
            raise RuntimeError(f'wrong retry result {kind} {load} {dist}')
    record(f'{kind}-{load}-{dist}', state)


def change_mapping(record):
    # Warm a translation, then protect it, replace it or write instructions
    # into it. The second access must observe the latest permissions.
    for load in (True, False):
        for change in ('replace', 'protect', 'snapshot', 'executable', 'write-only'):
            uc = machine()
            page = uc.ctl_get_page_size()
            uc.mem_map(DATA, page, 3)
            raw = pattern(page, 29)
            uc.mem_write(DATA, raw)
            uc.reg_write(reg(11), DATA)
            uc.mem_write(CODE, struct.pack('<III', pair(load, 5, 21, 11, 2, 0),
                                           0xf9400163, 0xf9000164))
            uc.reg_write(q(5), 1)
            uc.reg_write(q(21), 2)
            if run(uc, CODE):
                raise RuntimeError('warmup')
            if change == 'protect':
                uc.mem_protect(DATA, page, 2 if load else 1)
                status = run(uc, CODE)
                if status != (u.UC_ERR_READ_PROT if load else u.UC_ERR_WRITE_PROT):
                    raise RuntimeError('permission change missed')
            elif change == 'replace':
                uc.mem_unmap(DATA, page)
                uc.mem_map(DATA, page, 3)
                uc.mem_write(DATA, pattern(page, 239))
                status = run(uc, CODE)
                if status:
                    raise RuntimeError('remapped access failed')
            elif change == 'write-only':
                uc.mem_protect(DATA, page, 2)
                uc.reg_write(reg(4), 42)
                if run(uc, CODE + 8):
                    raise RuntimeError('write to write-only memory failed')
                status = run(uc, CODE + 4)
                if status != u.UC_ERR_READ_PROT:
                    raise RuntimeError('write-only read missed')
            elif change == 'snapshot':
                uc.ctl(u.UC_CTL_CONTEXT_MODE, u.UC_CTL_IO_WRITE,
                       ct.c_int(u.UC_CTL_CONTEXT_CPU | u.UC_CTL_CONTEXT_MEMORY))
                state = uc.context_save()
                before = bytes(uc.mem_read(DATA, 32))
                uc.reg_write(reg(4), 42)
                uc.reg_write(q(5), 128)
                status = run(uc, CODE + 8) or run(uc, CODE)
                if status or before == uc.mem_read(DATA, 32):
                    raise RuntimeError('snapshot write did not happen')
                uc.context_restore(state)
                if before != uc.mem_read(DATA, 32):
                    raise RuntimeError('snapshot changed')
            else:
                uc.mem_protect(DATA, page, 7)
                uc.mem_write(DATA, struct.pack('<I', 0xd2800022))  # mov x2,#1
                if run(uc, DATA) or uc.reg_read(reg(2)) != 1:
                    raise RuntimeError('first instruction')
                # Change exactly the instruction that was just translated.
                uc.reg_write(reg(4), 0xd2800042)  # mov x2,#2
                uc.reg_write(q(5), 0xd2800042)
                status = run(uc, CODE + 8 if load else CODE) or run(uc, DATA)
                if status or uc.reg_read(reg(2)) != 2:
                    raise RuntimeError('stale translated code')
            record(change, [load, status, uc.reg_read(q(5)), uc.reg_read(q(21)),
                            uc.mem_read(DATA, 32).hex()])


def frame_addresses(record):
    """Retain an FP/SP stream through conflicting pages and TLB invalidation."""
    for page in (1024, 4096):
        for rn, base in ((29, a.UC_ARM64_REG_FP), (31, a.UC_ARM64_REG_SP)):
            uc = machine(page)
            # The second pair collides with the first at the default table size.
            other = DATA + page*256
            for d in (DATA, other):
                uc.mem_map(d, page*2, 3)
            for n in range(4):
                width = 1 << n
                words = [0x39000004 | n << 30 | rn << 5, 0x39400003 | n << 30 | rn << 5]
                pc = CODE + n*16
                uc.mem_write(pc, struct.pack('<II', *words))
                for i in range(3):
                    for offset in range(-16, 17):
                        for d in (other, DATA):
                            address = d+page+offset
                            value = 0x83e4c596a7786192 ^ (offset & 255) ^ i ^ (d == DATA)
                            uc.reg_write(reg(4), value)
                            uc.reg_write(base, address)
                            uc.mem_write(address-8, b'\x55'*24)
                            status = run(uc, pc, 2)
                            loaded = uc.reg_read(reg(3))
                            raw = uc.mem_read(address-8, 24)
                            expected = value.to_bytes(8, 'little')[:width]
                            if (status or loaded != int.from_bytes(expected, 'little') or
                                    raw != b'\x55'*8 + expected + b'\x55'*(16-width)):
                                raise RuntimeError('frame alias')
                            record('frame-words', [status, loaded, raw.hex()])
            # Same code and same address with changed protection and backing.
            uc.reg_write(base, DATA)
            uc.reg_write(reg(4), 123456)
            for i in range(3):
                if run(uc, pc, 2) or uc.reg_read(reg(3)) != 123456:
                    raise RuntimeError('bad FP/SP write')
                uc.mem_protect(DATA, 2*page, 1)
                uc.reg_write(reg(4), 123457)
                status = run(uc, pc, 2)
                if status != u.UC_ERR_WRITE_PROT or uc.mem_read(DATA, 8) != struct.pack('<Q', 123456):
                    raise RuntimeError('protected frame')
                record('frame-protection', [status, uc.reg_read(a.UC_ARM64_REG_PC)])
                uc.mem_unmap(DATA, 2*page)
                status = run(uc, pc+4)
                if status != u.UC_ERR_READ_UNMAPPED:
                    raise RuntimeError('unmapped frame')
                uc.mem_map(DATA, 2*page, 3)
                uc.mem_write(DATA, struct.pack('<Q', 99+i))
                if run(uc, pc+4) or uc.reg_read(reg(3)) != 99+i:
                    raise RuntimeError('replaced frame')
                record('frame-replace', [status, uc.reg_read(reg(3))])
                uc.reg_write(reg(4), 123456)


def scalar(record):
    uc = machine()
    page = uc.ctl_get_page_size()
    uc.mem_map(DATA, page * 2, 3)
    pc = CODE
    for n in range(4):
        width = 1 << n
        # STR{B,H,_,_} [x11], LDR{B,H,_,_} [x11]
        uc.mem_write(pc, struct.pack('<II', 0x39000164 | n << 30, 0x39400163 | n << 30))
        for offset in range(-16, 17):
            address = DATA + page + offset
            value = 0xfedcba9876543210 ^ (offset & 255)
            uc.reg_write(reg(4), value)
            uc.reg_write(reg(11), address)
            uc.mem_write(address - 8, b'\xaa' * 24)
            if run(uc, pc, 2):
                raise RuntimeError('scalar access')
            read = uc.reg_read(reg(3))
            raw = uc.mem_read(address - 8, 24)
            expected = value.to_bytes(8, 'little')[:width]
            if read != int.from_bytes(expected, 'little') or raw != b'\xaa' * 8 + expected + b'\xaa' * (16 - width):
                raise RuntimeError('scalar memory or register')
            record('scalar', [n, offset, read, raw.hex()])
        pc += 8


def exit_positions(record):
    # Stop on a scalar access after an arithmetic chain. Ensure live integer
    # registers, flags, post-index writeback and resume PC match the wheel.
    for load in (False, True):
        for width in range(4):
            for stop_at in (1, 2, 7, 12):
                for redirect in (False, True):
                    uc = machine()
                    uc.mem_map(DATA, 1024, 3)
                    uc.mem_write(DATA, pattern(256, 23))
                    words = []
                    # ADDS X3,X3,#1, ADD X4,X4,X3, LDR/STR [X11],#8
                    access = (0x38408565 if load else 0x38008564) | (width << 30)
                    for _ in range(12):
                        words.extend((0xb1000463, 0x8b030084, access))
                    words.append(0xd2800de6)  # mov x6,#111, must not execute on stop
                    uc.mem_write(CODE, struct.pack(f'<{len(words)}I', *words))
                    uc.reg_write(reg(11), DATA)
                    uc.reg_write(reg(3), MASK - 3)
                    uc.reg_write(reg(4), 3)
                    uc.reg_write(reg(5), 91)
                    events = []

                    def state():
                        regs = [a.UC_ARM64_REG_PC, a.UC_ARM64_REG_NZCV, *map(reg, (3, 4, 5, 6, 11))]
                        return [uc.reg_read(n) for n in regs]

                    def stop(vm, kind, addr, size, value, _):
                        events.append([kind, addr, size, value & MASK, *state()])
                        if len(events) == stop_at:
                            if redirect:
                                vm.reg_write(a.UC_ARM64_REG_PC, CODE + 0x200)
                            vm.emu_stop()

                    uc.hook_add(u.UC_HOOK_MEM_READ if load else u.UC_HOOK_MEM_WRITE, stop)
                    status = run(uc, CODE, len(words))
                    stopped = state()
                    if status or len(events) != stop_at or stopped[5] or stopped[2] != (MASK-3+stop_at) & MASK:
                        raise RuntimeError('lost exit or wrong live registers')
                    if redirect and stopped[0] != CODE + 0x200:
                        raise RuntimeError('lost explicit PC')
                    # Resume at the instruction after the interrupted access.
                    remaining = len(words) - 3 * stop_at
                    status = run(uc, CODE + 12 * stop_at, remaining)
                    if status or uc.reg_read(reg(6)) != 111:
                        raise RuntimeError('failed to resume after access')
                    record('scalar-stop', [load, width, stop_at, redirect, events, stopped, state(),
                                           uc.mem_read(DATA, 128).hex()])


def mixed_width(record):
    # Interleave GPR, D-register, Q-register and scalar SIMD memory operations.
    # First reduce a generated instruction stream to a byte-model state.
    import random
    rng = random.Random(65020)
    uc = machine()
    for base in (DATA, 0x180004000, 0x1c0004000):
        uc.mem_map(base, 4096, 3)
    regs = [reg(i) for i in range(10)] + [q(i) for i in range(32)]
    start = {r: rng.getrandbits(64 if r in regs[:10] else 128) for r in regs}
    for r, val in start.items():
        uc.reg_write(r, val)
    pages = [DATA, 0x180004000, 0x1c0004000]
    model = [bytearray(pattern(4096, i * 19)) for i in range(3)]
    for i, base in enumerate(pages):
        uc.mem_write(base, bytes(model[i]))
    # Generate an aligned or unaligned access in the middle two pages,
    # keeping base registers disjoint from all result registers.
    for block in range(48):
        pc = CODE + block * 256
        words = []
        offsets = [rng.choice((1024, 2048, 3072)) + rng.randrange(-32, 16) for _ in pages]
        for i, base in enumerate(pages):
            uc.reg_write(reg(i + 11), base + offsets[i])
        for _ in range(49):
            i = rng.randrange(3)
            rn = i + 11
            load = rng.randrange(2)
            size = rng.randrange(5)
            width = 1 << size
            vector = size == 4 or rng.choice((False, True))
            if size >= 2 and rng.randrange(3) == 0:
                rt, rt2 = rng.sample(range(32 if vector else 10), 2)
                delta = rng.randrange(-9, 10)
                opcode = (0x2d000000 | ((size - 2) << 30) if vector else
                          0x29000000 | ((size - 2) << 31))
                word = (opcode | load << 22 | (delta & 127) << 15 |
                        rt2 << 10 | rn << 5 | rt)
                at = offsets[i] + delta * width
                targets = [rt, rt2]
            else:
                rt = rng.randrange(32 if vector else 10)
                delta = rng.randrange(-60, 61)
                opcode = (0x3c000000 if vector else 0x38000000)
                word = (opcode | (size & 3) << 30 | (size >> 2) << 23 |
                        load << 22 | (delta & 511) << 12 | rn << 5 | rt)
                at = offsets[i] + delta
                targets = [rt]
            words.append(word)
            for target in targets:
                r = q(target) if vector else reg(target)
                if load:
                    start[r] = int.from_bytes(model[i][at:at + width], 'little')
                else:
                    model[i][at:at + width] = start[r].to_bytes(16, 'little')[:width]
                at += width
        uc.mem_write(pc, struct.pack(f'<{len(words)}I', *words))
        if run(uc, pc, len(words)):
            raise RuntimeError(f'mixed access error in block {block}')
        if any(uc.reg_read(r) != start[r] for r in regs):
            raise RuntimeError(f'mixed register mismatch in block {block}')
        if any(uc.mem_read(base, 4096) != model[i] for i, base in enumerate(pages)):
            raise RuntimeError(f'mixed memory mismatch in block {block}')
        record('mixed', [block, list(start.values()), hashlib.sha256(b''.join(model)).hexdigest()])


def observer_changes(record):
    uc = machine()
    uc.mem_map(DATA, 1024, 3)
    uc.mem_write(CODE, struct.pack('<7I', pair(False, 17, 7, 11, 2, 0),
                                   pair(True, 17, 7, 11, 2, 0), 0xf9000164, 0xf9400163,
                                   integer_pair(False, 8, 4, 7, 11, 2, 3),
                                   integer_pair(True, 8, 6, 7, 11, 2, 3), 0xd65f03c0))
    uc.reg_write(reg(11), DATA)
    uc.reg_write(a.UC_ARM64_REG_LR, CODE + 64)
    uc.reg_write(q(17), 0xd2800022)
    uc.reg_write(reg(4), 0xd2800022)
    events = []

    def observe(vm, op, addr, size, value, _):
        events.append([op, addr, size, value & MASK])

    def access():
        uc.emu_start(CODE, CODE + 64)

    access()
    access()
    handle = uc.hook_add(u.UC_HOOK_MEM_READ | u.UC_HOOK_MEM_WRITE, observe)
    access()
    uc.hook_del(handle)
    access()
    if len(events) != 14 or [event[1] for event in events[-4:]] != [DATA+24, DATA+32]*2:
        raise RuntimeError(f'installed or removed hooks missed after warmup, {len(events)} events')
    record('observers', events)
    for value in (1, 2, 3):
        uc.mem_protect(DATA, 1024, 3)
        insn = 0xd2800002 | value << 5
        uc.reg_write(q(17), insn)
        uc.reg_write(reg(4), insn)
        access()
        uc.mem_protect(DATA, 1024, 7)
        if run(uc, DATA) or uc.reg_read(reg(2)) != value:
            raise RuntimeError('stale instructions after a write/execute transition')
        record('write-exec', [value])


def dense_ram(record):
    """Drive direct RAM across the 1 KiB I/O slot boundary repeatedly."""
    uc = machine()
    page = 1024
    start = 0x200000
    stride = 2*page
    addresses = [start+i*stride for i in range(1610)]
    uc.mem_write(CODE, struct.pack('<II', 0xf9400001, 0xf9000002))
    storage = (ct.c_uint64*128)()
    ptr = ct.addressof(storage)

    def probe(slot, expected):
        vmaddr = addresses[slot]
        value = expected+3
        uc.reg_write(reg(0), vmaddr)
        uc.reg_write(reg(2), value)
        if run(uc, CODE, 2) or uc.reg_read(reg(1)) != expected:
            raise RuntimeError('wrong load from large direct RAM table')
        if struct.unpack('<Q', uc.mem_read(vmaddr, 8))[0] != value:
            raise RuntimeError('wrong store in large direct RAM table')
        record('dense-slots', [slot, expected, value])

    for i, addr in enumerate(addresses):
        uc.mem_map(addr, page, 3)
        uc.mem_write(addr, struct.pack('<Q', i))
    for i in (0, 1, 1020, 1021, 1022, 1023, 1024, 1025, 1535, 1609):
        probe(i, i)
    for i in (0, 1022, 1023, 1289, 1024, 1609):
        addr = addresses[i]
        uc.mem_unmap(addr, page)
        uc.reg_write(reg(0), addr)
        if run(uc, CODE) != u.UC_ERR_READ_UNMAPPED:
            raise RuntimeError('stale read from removed direct RAM slot')
        storage[0] = i+88
        uc.mem_map_ptr(addr, page, 3, ptr)
        probe(i, i+88)
        if storage[0] != i+91:
            raise RuntimeError('wrong external mapping under slot pressure')
        uc.mem_protect(addr, page, 1)
        if run(uc, CODE+4) != u.UC_ERR_WRITE_PROT:
            raise RuntimeError('missing read-only fault on high direct slot')
        uc.mem_unmap(addr, page)
        uc.mem_map(addr, page, 3)
        probe(i, 0)
    for addr in reversed(addresses[990:]):
        uc.mem_unmap(addr, page)
    for i in (0, 1, 3, 512, 989):
        probe(i, (3 if i == 0 else 4 if i == 1 else i))


def bounded_regions(record):
    """Compare a snapshot of intersections with a full sorted enumeration."""
    import random
    sys.path.insert(0, str(ROOT/'pebble-lab/darwin'))
    import guest_regions as regions
    if not regions._query:
        return  # Older engine candidates have no range API.
    for page in (1024, 4096, 16384):
        uc = machine(page)
        rng = random.Random(page)
        low = 128*page
        high = low+300*page
        for i in range(97):
            uc.mem_map(low+3*i*page, page*(1+i % 2), i % 8)

        def check(lo, hi):
            expected = sorted(x for x in uc.mem_regions() if x[0] < hi and x[1] >= lo and lo < hi)
            actual = regions.intersecting(uc, lo, hi)
            if actual != expected:
                raise RuntimeError('invalid mapping range snapshot')
            record('mapping-range', [page, lo, hi, len(actual)])

        for addr in (0, CODE, low, low+page, low+3*page, high, (1 << 64)-1):
            for delta in (0, 1, page, 3*page, 24*page, 25*page, 26*page, 300*page):
                check(addr, addr+delta)
        rows = regions.intersecting(uc, low, high)
        for i in range(384):
            a, b = sorted(rng.sample(range(low-page, high+page), 2))
            if i % 7 == 0:
                uc.mem_protect(rows[i % len(rows)][0], page, i % 8)
            check(a, b)
        for a, b, _ in rows:
            uc.mem_unmap(a, b-a+1)
            check(a, b+1)
        check(0, 1 << 64)


def jump_cache_clear(record):
    """Populate every 16-slot group, then flush very sparse refills too."""
    for page in (1024, 4096):
        uc = machine(page)
        length = 256*page
        uc.mem_map(DATA, length, 5)
        uc.reg_write(a.UC_ARM64_REG_LR, CODE+64)
        offsets = [p*page+s*64 for p in range(256) for s in range(16)]
        sparse = [offsets[k] for k in (0, 1, 62, 63, 64, 127, 193, 2048, 4094, 4095)]

        def publish(round_index):
            raw = bytearray(length)
            for i, delta in enumerate(offsets):
                value = i+round_index*4096
                struct.pack_into('<II', raw, delta, 0xd2800000 | value<<5, 0xd65f03c0)
            uc.mem_write(DATA, bytes(raw))

        def verify(round_index, subset):
            for delta in subset:
                uc.emu_start(DATA+delta, CODE+64)
                got = uc.reg_read(reg(0))
                expected = round_index*4096 + (delta//page)*16 + (delta % page)//64
                if got != expected or uc.reg_read(a.UC_ARM64_REG_PC) != CODE+64:
                    raise RuntimeError('stale instruction after jump cache reset')
                record('jump-clear', [page, delta, got])

        publish(0)
        verify(0, offsets)
        uc.ctl_flush_tb()
        publish(1)
        verify(1, sparse)
        uc.ctl_flush_tb()
        publish(2)
        verify(2, reversed(sparse))
        uc.mem_unmap(DATA, length)
        uc.mem_map(DATA, length, 5)
        publish(3)
        verify(3, reversed(offsets))


def branch_state(record):
    """Cross-page BLR/RET with register changes and alternate CPU contexts."""
    for page in (1024, 4096):
        for big in (False, True):
            uc = machine(page, big)
            uc.mem_map(DATA, page*2, 5)
            # BLR x3 / ADD x0, x0, x5 / B end. First instruction of
            # each target is a BTI landing pad. Branch type need not be zero.
            uc.mem_write(CODE, struct.pack('<3I', 0xD63F0060, 0x8B050000, 0x14000001))
            for j in range(2):
                uc.mem_write(DATA+j*page, struct.pack('<3I', 0xD503245F,
                             0x91000000 | ((j+3) << 10), 0xD65F03C0))
            contexts = []
            for j in range(2):
                uc.reg_write(reg(3), DATA+j*page)
                uc.reg_write(reg(5), 31+j)
                uc.reg_write(a.UC_ARM64_REG_NZCV, (3+j)<<28)
                contexts.append(uc.context_save())
            for k in range(96):
                j = (k ^ k>>1) & 1
                uc.context_restore(contexts[j])
                uc.reg_write(reg(0), 400+k)
                if run(uc, CODE, 3):
                    raise RuntimeError('lost branch after context switch')
                row = [uc.reg_read(r) for r in
                       (reg(0), reg(5), a.UC_ARM64_REG_LR, a.UC_ARM64_REG_NZCV, a.UC_ARM64_REG_PC)]
                if row != [434+k+2*j, 31+j, CODE+4, (3+j)<<28, CODE+12]:
                    raise RuntimeError('wrong cached branch context')
                record('branch-context', row)


def dynamic_aliases(record):
    """Different landing types and PC tags can share an indirect branch slot."""
    for page in (1024, 4096):
        for big in (False, True):
            uc = machine(page, big)
            # Bits 26 and above do not affect the default folded word index.
            # Use two addresses with identical index bits but distinct code.
            targets = (DATA, DATA+(1 << 26))
            for j, p in enumerate(targets):
                uc.mem_map(p, page, 5)
                # bti jc / add x0,x0,#n / ret
                uc.mem_write(p, struct.pack('<3I', 0xd50324df, 0x91000000 | (31+j)<<10, 0xd65f03c0))
            # Same targets reached via BR, BLR and RET, changing the BTI
            # state at the landing pad. Only BLR replaces the link register.
            ops = (0xd61f0060, 0xd63f0060, 0xd65f0060)
            for k, op in enumerate(ops):
                uc.mem_write(CODE+16*k, struct.pack('<2I', op, 0x14000001))
            for i in range(96):
                k, j = i % 3, (i // 2) & 1
                caller = CODE+16*k
                link = caller+4 if k == 1 else CODE+128
                uc.reg_write(reg(0), i)
                uc.reg_write(reg(3), targets[j])
                uc.reg_write(a.UC_ARM64_REG_LR, CODE+128)
                uc.emu_start(caller, caller+8 if k == 1 else CODE+128)
                result = [uc.reg_read(r) for r in (reg(0), a.UC_ARM64_REG_LR, reg(3), a.UC_ARM64_REG_PC)]
                if result != [i+31+j, link, targets[j], caller+8 if k == 1 else CODE+128]:
                    raise RuntimeError('wrong cached target or return address')
                record('dynamic-alias', result)


def fixed_targets(record):
    """A cross-page BL must notice target eviction, faults, stops and remaps."""
    for page in (1024, 4096):
        for big in (False, True):
            uc = machine(page, big)
            uc.mem_map(DATA, page, 5)
            branch = 0x94000000 | ((DATA-CODE)//4)
            uc.mem_write(CODE, struct.pack('<3I', branch, 0x91000400, 0x14000001))

            def target(value):
                uc.mem_write(DATA, struct.pack('<2I', 0x91000000 | (value<<10), 0xd65f03c0))

            def execute(value):
                uc.reg_write(reg(0), 10)
                if run(uc, CODE, 3) or uc.reg_read(reg(0)) != value+11:
                    raise RuntimeError('stale fixed call target')
                record('fixed-target', [page, big, value, uc.reg_read(a.UC_ARM64_REG_LR)])

            target(3)
            for i in range(48):
                if i % 4 == 0:
                    target(i+4)
                    uc.ctl_remove_cache(DATA, DATA+8)
                execute((i//4)*4 + 4)
            uc.mem_unmap(DATA, page)
            if run(uc, CODE, 3) != u.UC_ERR_FETCH_UNMAPPED or uc.reg_read(a.UC_ARM64_REG_PC) != DATA:
                raise RuntimeError('fixed call did not fault on unmapped page')
            uc.mem_map(DATA, page, 5)
            target(29)
            execute(29)
            visits = []

            def observe(engine, pc, size, _):
                visits.append(pc)
                if pc == DATA:
                    engine.emu_stop()

            hook = uc.hook_add(u.UC_HOOK_CODE, observe)
            uc.ctl_remove_cache(CODE, CODE+12)
            uc.ctl_remove_cache(DATA, DATA+8)
            uc.reg_write(reg(0), 100)
            if run(uc, CODE, 3) or visits != [CODE, DATA] or uc.reg_read(reg(0)) != 100:
                raise RuntimeError('missed stop before fixed target')
            uc.hook_del(hook)
            uc.ctl_remove_cache(CODE, CODE+12)
            uc.ctl_remove_cache(DATA, DATA+8)
            uc.emu_start(CODE, CODE+12, count=1)
            if uc.reg_read(a.UC_ARM64_REG_PC) != DATA:
                raise RuntimeError('wrong fixed branch single-step PC')
            record('fixed-observer', [page, big, visits, uc.reg_read(reg(0))])


def batched_permissions(record):
    """The optional helper must switch every listed mapping or leave all unchanged."""
    from unicorn.unicorn_py3.unicorn import uclib
    batch = uclib.congeal_jit_ranges_v1
    batch.argtypes = [ct.c_void_p, ct.POINTER(ct.c_uint64), ct.c_uint32, ct.c_int]
    batch.restype = ct.c_int
    for page in (1024, 4096, 16384):
        uc = machine(page)
        spans = [(DATA+page*i*4, page*2) for i in range(12)]
        for base, size in reversed(spans):
            uc.mem_map(base, size, 5)
        other = DATA+page*60
        external = ct.create_string_buffer(page)
        uc.mem_map_ptr(other, page, 3, ct.addressof(external))
        uc.mem_protect(other, page, 5)
        uc.mem_write(CODE, struct.pack('<II', 0xb9000001, 0xb9400002))

        def switch(ranges, flag, accepted):
            pairs = (ct.c_uint64 * (len(ranges)*2))(*(x for span in ranges for x in span))
            status = batch(uc._uch, pairs, len(ranges), flag)
            if status != int(accepted):
                raise RuntimeError(f'unexpected batch result {page}, {len(ranges)}, {flag}, {status}')

        def confirm(mode):
            table = dict((start, (end+1-start, prot)) for start, end, prot in uc.mem_regions())
            if any(table[addr] != (length, mode) for addr, length in spans):
                raise RuntimeError('a permission batch leaked a partial change')
            if table[other] != (page, 5):
                raise RuntimeError('permission change escaped the selected mappings')

        for bad in ([], spans[::-1], spans+[spans[-1]], spans+[(other, page)],
                    spans+[(other+page, page)], spans+[(MASK-255, page)],
                    spans[:-1]+[(spans[-1][0], page)], [(DATA, 0)], spans*22):
            switch(bad, 1, False)
            confirm(5)
        switch(spans, 2, False)
        switch(spans, 0, False)
        uc.reg_write(a.UC_ARM64_REG_PC, spans[-1][0]+4)
        switch(spans, 1, False)
        confirm(5)
        uc.reg_write(a.UC_ARM64_REG_PC, CODE)
        for generation in range(5):
            switch(spans, 1, True)
            confirm(3)
            for i, (base, size) in enumerate(spans):
                ptr = base+size-4
                if run(uc, ptr) != u.UC_ERR_FETCH_PROT:
                    raise RuntimeError('guest JIT page executable while writable')
                value = generation*32+i+1
                instr = 0x52800003 | (value << 5)
                uc.reg_write(reg(0), ptr)
                uc.reg_write(reg(1), instr)
                if run(uc, CODE) or run(uc, CODE+4) or uc.reg_read(reg(2)) != instr:
                    raise RuntimeError('write missed after JIT transition')
                uc.ctl_remove_cache(ptr, ptr+4)
            switch(spans, 0, True)
            confirm(5)
            for i, (base, size) in enumerate(spans):
                ptr = base+size-4
                uc.reg_write(reg(0), ptr)
                uc.reg_write(reg(1), 0)
                result = run(uc, CODE)
                if result != u.UC_ERR_WRITE_PROT or run(uc, ptr) or uc.reg_read(reg(3)) != generation*32+i+1:
                    raise RuntimeError('stale permissions or code after publishing JIT range')
                record('jit-permissions', [page, generation, i, result])
            uc.reg_write(a.UC_ARM64_REG_PC, CODE)
            if generation == 2:
                # A changed topology must never leave a saved section pointer in use.
                for base, size in spans[::2]:
                    uc.mem_unmap(base, size)
                    uc.mem_map(base, size, 5)


def repeated_permissions(record):
    """Alternate RW and RX in complete, split, adjacent and external mappings."""
    for page in (1024, 4096, 16384):
        for kind in ('owned', 'adjacent', 'split', 'external'):
            uc = machine(page)
            if kind == 'external':
                buf = ct.create_string_buffer(4*page)
                uc.mem_map_ptr(DATA, 4*page, 3, ct.addressof(buf))
            elif kind == 'adjacent':
                for i in (2, 0, 3, 1):
                    uc.mem_map(DATA+i*page, page, 3)
            else:
                uc.mem_map(DATA, 4*page, 3)
            # str w1,[x0] / ldr w2,[x0]
            uc.mem_write(CODE, struct.pack('<2I', 0xb9000001, 0xb9400002))
            lo, size = (DATA+page, 2*page) if kind == 'split' else (DATA, 4*page)
            for i in range(12):
                uc.mem_protect(lo, size, 3)
                sites = [lo, lo+size-4]
                if kind == 'split':
                    sites.extend([DATA, DATA+4*page-4])
                for j, pc in enumerate(sites):
                    value = 12*i+j+1
                    instruction = 0x52800003 | (value << 5)  # mov w3,#imm
                    uc.reg_write(reg(0), pc)
                    uc.reg_write(reg(1), instruction)
                    if run(uc, CODE) or run(uc, CODE+4) or uc.reg_read(reg(2)) != instruction:
                        raise RuntimeError('write after restoring guest JIT permissions')
                uc.ctl_remove_cache(lo, lo+size)
                uc.mem_protect(lo, size, 5)
                for j, pc in enumerate(sites):
                    inside = lo <= pc < lo+size
                    uc.reg_write(reg(0), pc)
                    uc.reg_write(reg(1), 0)
                    status = run(uc, CODE)
                    if status != (u.UC_ERR_WRITE_PROT if inside else 0):
                        raise RuntimeError('write permission changed on the wrong range')
                    if inside and (run(uc, pc) or uc.reg_read(reg(3)) != 12*i+j+1):
                        raise RuntimeError('wrong instruction after JIT permission change')
                    record('permissions', [page, kind, i, j, status, uc.mem_read(pc, 4).hex()])
                if i == 5 and kind == 'adjacent':
                    uc.mem_unmap(DATA+3*page, page)
                    uc.mem_map(DATA+3*page, page, 3)


def rewritten_mappings(record):
    """One removal request must cover every separately backed code mapping."""
    for page in (1024, 4096):
        for big in (False, True):
            for order in ((0, 1, 2), (2, 1, 0)):
                uc = machine(page, big)
                targets = [DATA + i*page + 32 + 4*i for i in range(3)]
                # Allocate unrelated data in between to force noncontiguous
                # backing, including on hosts with large RAM alignment.
                for i in order:
                    uc.mem_map(DATA + i*page, page, 5)
                    uc.mem_map(DATA + (10 + 2*i)*page, page, 3)
                uc.reg_write(a.UC_ARM64_REG_LR, CODE+128)
                for generation in range(5):
                    for i, pc in enumerate(targets):
                        # mov x0,#imm / ret
                        imm = 200 + generation*10 + i
                        uc.mem_write(pc, struct.pack('<2I', 0xd2800000 | (imm << 5), 0xd65f03c0))
                    if generation:
                        uc.ctl_remove_cache(targets[0], targets[-1]+8)
                    for i, pc in enumerate(targets):
                        uc.reg_write(reg(0), 0)
                        uc.emu_start(pc, CODE+128)
                        result = uc.reg_read(reg(0))
                        if result != 200 + generation*10 + i:
                            raise RuntimeError('stale block after cross-mapping invalidation')
                        record('rewritten-mappings', [page, big, generation, i, result])


def changing_stub_targets(record):
    """Exercise a Mach-O style BL / LDR / BR x16 / RET across code pages."""
    for page in (1024, 4096):
        for big in (False, True):
            uc = machine(page, big)
            stub = CODE + 4096
            slot = DATA + page*3
            uc.mem_map(DATA, page*3, 5)
            uc.mem_map(slot, page, 3)
            # bl stub / add x0,x0,#1 / b end. One indirect branch site
            # sees both repeated and changing destinations loaded from RAM.
            uc.mem_write(CODE, struct.pack('<3I', 0x94000000 | ((stub-CODE)//4),
                                           0x91000400, 0x14000001))
            uc.mem_write(stub, struct.pack('<2I', 0xF9400070, 0xD61F0200))  # ldr x16,[x3]; br x16
            uc.reg_write(reg(3), slot)

            def write_target(addr, add):
                uc.mem_write(addr, struct.pack('<3I', 0xD503245F, 0x91000000 | (add<<10), 0xD65F03C0))

            def execute(addr, add):
                uc.mem_write(slot, addr.to_bytes(8, 'big' if big else 'little'))
                uc.reg_write(reg(0), 11)
                if run(uc, CODE, 3):
                    raise RuntimeError('indirect trampoline failed')
                observed = [uc.reg_read(reg(i)) for i in (0, 3, 16)] + [uc.reg_read(a.UC_ARM64_REG_LR)]
                if observed != [12+add, slot, addr, CODE+4]:
                    raise RuntimeError('stale indirect trampoline target')
                record('stub-target', observed)

            for i in range(3):
                write_target(DATA+i*page, 4+i)
            for i in (0, 0, 0, 1, 0, 2, 2, 1)*12:
                execute(DATA+i*page, 4+i)
            victim = DATA+page
            write_target(victim, 31)
            uc.ctl_remove_cache(victim, victim+12)
            execute(victim, 31)
            uc.mem_unmap(victim, page)
            if run(uc, CODE, 3) != u.UC_ERR_FETCH_UNMAPPED or uc.reg_read(a.UC_ARM64_REG_PC) != victim:
                raise RuntimeError('trampoline missed unmapped target')
            uc.mem_map(victim, page, 5)
            write_target(victim, 71)
            execute(victim, 71)
            uc.ctl_flush_tb()
            execute(victim, 71)
            # As with the fixed-target test, emit counted blocks afresh.
            uc.ctl_flush_tb()
            uc.emu_start(CODE, CODE+12, count=3)
            if uc.reg_read(a.UC_ARM64_REG_PC) != victim:
                raise RuntimeError('trampoline lost instruction boundary')


def jump_targets(record):
    """Exercise indirect calls and returns with repeated low address bits."""
    for page in (1024, 4096):
        uc = machine(page)
        # blr x3 / add x0,x0,#1 / b end
        uc.mem_write(CODE, struct.pack('<3I', 0xD63F0060, 0x91000400, 0x14000001))
        targets = [DATA + j * page + k * 8 for j in range(33) for k in (0, 1, 16, 32, 64, 127)]
        uc.mem_map(DATA, page*33, 5)

        def publish(p, n):
            # add x0,x0,#n / ret
            uc.mem_write(p, struct.pack('<2I', 0x91000000 | n << 10, 0xD65F03C0))

        def hit(p, n):
            uc.reg_write(reg(0), 7)
            uc.reg_write(reg(3), p)
            if run(uc, CODE, 3) or uc.reg_read(reg(0)) != 8+n:
                raise RuntimeError('wrong ARM64 target after indirect call')
            record('branch-target', [page, p, uc.reg_read(reg(0)), uc.reg_read(a.UC_ARM64_REG_LR)])

        for n, p in enumerate(targets):
            publish(p, n)
        for n, p in enumerate(targets):
            hit(p, n)
        for n, p in reversed(list(enumerate(targets))):
            hit(p, n)
            if n % 3 == 0:
                publish(p, 999-n)
                uc.ctl_remove_cache(p, p+8)
                hit(p, 999-n)
        for n, p in enumerate(targets):
            hit(p, n if n % 3 else 999-n)
        uc.mem_unmap(DATA, page)
        uc.mem_map(DATA, page, 5)
        for n, p in enumerate(targets[:6]):
            publish(p, n+42)
            hit(p, n+42)


def registered_text(record):
    """Exercise linked branches with mutations, revoked access and replacement."""
    from unicorn.unicorn_py3.unicorn import uclib
    register = uclib.congeal_link_text_v1
    register.argtypes = [ct.c_void_p, ct.c_uint64, ct.c_uint64]
    register.restype = ct.c_int
    for page in (1024, 4096):
        for variant in ('rewrite', 'unmap', 'protect', 'partial', 'evict'):
            uc = machine(page)
            dest = CODE + 8192
            # B target / ADD x0, #1 / B end
            uc.mem_write(CODE, struct.pack('<3I', 0x14000800, 0x91000400, 0x14000001))

            def publish(amount):
                uc.mem_write(dest, struct.pack('<2I', 0x91000000 | amount << 10, 0x17fff800))

            def execute(amount):
                uc.reg_write(reg(0), 30)
                if run(uc, CODE, 3) or uc.reg_read(reg(0)) != amount + 31:
                    raise RuntimeError('wrong registered text result ' + variant)
                record('linked-text', [page, variant, amount])

            publish(7)
            if (register(uc._uch, CODE, 8192) or register(uc._uch, CODE, 0)
                    or not register(uc._uch, CODE, 16384) or register(uc._uch, CODE, 16384)):
                raise RuntimeError('wrong registered text layout')
            for _ in range(8):
                execute(7)
            if variant in ('unmap', 'partial'):
                uc.mem_unmap(dest, page)
                if variant == 'unmap' and run(uc, CODE, 3) != u.UC_ERR_FETCH_UNMAPPED:
                    raise RuntimeError('linked target survived unmap')
                uc.mem_map(dest, page, 5)
            elif variant == 'protect':
                uc.mem_protect(CODE, 16384, 1)
                if run(uc, CODE, 3) != u.UC_ERR_FETCH_PROT:
                    raise RuntimeError('linked target survived execute permission revocation')
                uc.mem_protect(CODE, 16384, 5)
            elif variant == 'evict':
                uc.ctl_remove_cache(dest, dest+8)
                execute(7)
            publish(13)
            execute(13)
            execute(13)
        uc = machine(page)
        uc.mem_map(DATA, 16384, 3)
        if register(uc._uch, DATA, 16384):
            raise RuntimeError('accepted writable memory for linking')
        uc.mem_unmap(DATA, 16384)
        storage = ct.create_string_buffer(16384)
        uc.mem_map_ptr(DATA, 16384, 5, ct.addressof(storage))
        if register(uc._uch, DATA, 16384):
            raise RuntimeError('accepted external memory for linking')


def indirect_text(record):
    """Use the same BLR and RET for distinct callees before and after a change."""
    from unicorn.unicorn_py3.unicorn import uclib
    register = uclib.congeal_link_text_v1
    register.argtypes = [ct.c_void_p, ct.c_uint64, ct.c_uint64]
    register.restype = ct.c_int
    first, second, other = CODE + 8192, CODE + 12288, DATA
    for page in (1024, 4096):
        for action in ('rewrite', 'unmap', 'protect', 'evict', 'flush', 'foreign', 'observer'):
            uc = machine(page)
            uc.mem_map(other, 4096, 5)
            # BLR x1 / ADD x0, x0, #1 / B end
            uc.mem_write(CODE, struct.pack('<3I', 0xd63f0020, 0x91000400, 0x14000001))

            def publish(pc, amount):
                uc.mem_write(pc, struct.pack('<2I', 0x91000000 | amount << 10, 0xd65f03c0))

            def check(pc, amount):
                uc.reg_write(reg(1), pc)
                uc.reg_write(reg(0), 50)
                if (run(uc, CODE, 3) or uc.reg_read(reg(0)) != 51 + amount or
                        uc.reg_read(a.UC_ARM64_REG_LR) != CODE+4):
                    raise RuntimeError('wrong indirect text result ' + action)
                record('indirect-text', [page, action, pc, amount])

            publish(first, 3)
            publish(second, 5)
            publish(other, 7)
            if not register(uc._uch, CODE, 16384):
                raise RuntimeError('could not register indirect branch fixture')
            if action == 'foreign':
                check(other, 7)
            for _ in range(4):
                check(first, 3)
                check(second, 5)
                check(other, 7)
                check(first, 3)
            if action == 'unmap':
                uc.mem_unmap(first, page)
                if run(uc, CODE, 3) != u.UC_ERR_FETCH_UNMAPPED:
                    raise RuntimeError('indirect target survived unmap')
                uc.mem_map(first, page, 5)
            elif action == 'protect':
                uc.mem_protect(first, page, 1)
                if run(uc, CODE, 3) != u.UC_ERR_FETCH_PROT:
                    raise RuntimeError('indirect target survived revocation')
                uc.mem_protect(first, page, 5)
            elif action == 'evict':
                uc.ctl_remove_cache(first, first+8)
                check(first, 3)
                uc.ctl_remove_cache(CODE, CODE+4)
                check(second, 5)
                check(first, 3)
            elif action == 'flush':
                uc.ctl_flush_tb()
                check(second, 5)
                check(first, 3)
            elif action == 'observer':
                seen = []

                def observe(cpu, address, size, data):
                    seen.append(address)
                    if address == first:
                        cpu.emu_stop()

                hook = uc.hook_add(u.UC_HOOK_CODE, observe)
                uc.ctl_flush_tb()
                if run(uc, CODE, 3) or seen != [CODE, first] or uc.reg_read(reg(0)) != 54:
                    raise RuntimeError('indirect call skipped observation or stop')
                uc.hook_del(hook)
                uc.ctl_flush_tb()
                check(first, 3)
            publish(first, 11)
            check(first, 11)
            check(second, 5)
            check(first, 11)


def private_stack_updates(record):
    from unicorn.unicorn_py3.unicorn import uclib
    fn = uclib.congeal_publish_bounds_v1
    fn.argtypes = [ct.c_void_p, ct.c_uint64, ct.c_uint64]
    fn.restype = ct.c_int
    generation = uclib.congeal_generation_v1
    generation.argtypes, generation.restype = [ct.c_void_p], ct.c_uint64
    hint = uclib.congeal_generation_hint_v1
    hint.argtypes, hint.restype = [ct.c_void_p], ct.c_uint64
    gate = 0x400000000
    cell = gate+0xb000
    for page in (1024, 4096, 16384):
        uc = machine(page)
        # ldp x1,x2,[x0] / str x1,[x0]
        uc.mem_write(CODE, struct.pack('<II', 0xa9400801, 0xf9000001))
        uc.reg_write(reg(0), cell)

        def update(lo, hi, accepted):
            if fn(uc._uch, lo, hi) != int(accepted):
                raise RuntimeError('incorrect stack mapping eligibility')

        update(DATA, DATA+page, False)
        uc.mem_map(gate, 65536, 5)
        current = generation(uc._uch)
        seen = []
        def observe(vm, addr, size, _):
            seen.append((generation(vm._uch), hint(vm._uch)))
        hook = uc.hook_add(u.UC_HOOK_CODE, observe, begin=CODE, end=CODE)
        if not current or run(uc, CODE) or seen != [(0, current)]:
            raise RuntimeError('generation hint admitted a live parent or missed a warm generation')
        uc.hook_del(hook)
        update(DATA, DATA, False)
        update(DATA+page, DATA, False)
        update(DATA+1, DATA+page, False)
        for i in range(8):
            lo = DATA+i*page
            hi = lo+2*page
            update(lo, hi, True)
            if generation(uc._uch) != current or run(uc, CODE) or (
                    uc.reg_read(reg(1)), uc.reg_read(reg(2))) != (lo, hi):
                raise RuntimeError('stale guest stack interval')
            if run(uc, CODE+4) != u.UC_ERR_WRITE_PROT:
                raise RuntimeError('guest modified stack bounds')
            record('private-stack-update', [page, i])
        # The low word can itself be executed on this RX page. Warm a
        # MOVZ x0, #1, then publish MOVZ x0, #2 at the same guest address.
        # An idle-page shortcut must not leave a stale translation behind.
        for value in (1, 2):
            update(0xd2800000 | (value << 5), 1 << 32, True)
            if run(uc, cell) or uc.reg_read(reg(0)) != value:
                raise RuntimeError('stack publication retained a stale code block')
        uc.mem_protect(gate, 65536, 3)
        update(DATA, DATA+page, False)
        uc.mem_unmap(gate, 65536)
        buf = ct.create_string_buffer(65536)
        uc.mem_map_ptr(gate, 65536, 5, ct.addressof(buf))
        update(DATA, DATA+page, False)
        if any(buf.raw):
            raise RuntimeError('external memory was changed')


def mapping_churn(record):
    """Exercise disjoint RAM, external buffers, partial splits and reused holes."""
    for page in (1024, 4096):
        uc = machine(page)
        # ldr x1,[x0] / str x2,[x0,#8]
        uc.mem_write(CODE, struct.pack('<II', 0xf9400001, 0xf9000402))
        active = {}
        for step in range(4):
            for i in range(96):
                k = (37*i + step) % 96
                base = DATA + k*16*page
                if base in active:
                    continue
                size = page*(3+(k*5+step)%11)
                raw = ct.create_string_buffer(size) if (k+step)%3 == 1 else None
                if raw is None:
                    uc.mem_map(base, size, 3)
                else:
                    uc.mem_map_ptr(base, size, 3, ct.addressof(raw))
                # Splits must preserve the two live neighbours.
                words = (step << 20) + k
                for p in (base, base+size-16):
                    uc.mem_write(p, struct.pack('<Q', words))
                uc.mem_protect(base+page, page, 1)
                active[base] = size, words, raw
            for base, (size, words, raw) in sorted(active.items()):
                uc.reg_write(reg(2), words+step+1)
                for p in (base, base+size-16):
                    uc.reg_write(reg(0), p)
                    if run(uc, CODE, 2) or uc.reg_read(reg(1)) != words:
                        raise RuntimeError('ordinary RAM crossed a neighbouring mapping')
                    got = struct.unpack('<QQ', uc.mem_read(p, 16))
                    if got != (words, words+step+1):
                        raise RuntimeError('store to wrong RAM block')
                    if raw is not None and bytes(raw[p-base:p-base+16]) != struct.pack('<QQ', *got):
                        raise RuntimeError('lost external mapping')
                uc.reg_write(reg(0), base+page)
                if run(uc, CODE+4) != u.UC_ERR_WRITE_PROT:
                    raise RuntimeError('read-only split lost protection')
                record('mapping-churn', [page, step, base, size, got])
            for i, base in enumerate(sorted(active)):
                if (i+step) % 3 == 0 or step == 3:
                    uc.mem_unmap(base, active[base][0])
                    del active[base]
        if list(uc.mem_regions()) != [(CODE, CODE+0x3fff, 5)]:
            raise RuntimeError('mapping retained after churn')


def range_reuse(record):
    """Check stale translations, large leaf holes and moving section numbers."""
    for page in (1024, 4096, 16384):
        uc = machine(page)
        uc.mem_write(CODE, struct.pack('<II', 0xf9400001, 0xf9000002))
        slot = page * 512
        start = 16 * slot
        last = start + slot - page
        anchor = start - 2*page
        uc.mem_map(anchor, page, 3)
        upper = start + slot
        uc.mem_map(upper, page, 3)
        uc.mem_write(upper, struct.pack('<Q', 0x5555))

        def load(p, expected):
            uc.reg_write(reg(0), p)
            uc.reg_write(reg(1), 0x1111)
            err = run(uc, CODE)
            got = uc.reg_read(reg(1))
            if expected is None:
                if err != u.UC_ERR_READ_UNMAPPED:
                    raise RuntimeError('hole resolved to a previous mapping')
            elif err or got != expected:
                raise RuntimeError(f'wrong mapping at {p:#x}, expected {expected}, got {got} (err={err})')
            record('range-reuse', [page, p, err, got])

        for cycle in range(3):
            # Map an entire second-level slot, touch both ends and remove
            # it while another section is still live beyond the slot.
            raw = ct.create_string_buffer(slot)
            uc.mem_map_ptr(start, slot, 3, ct.addressof(raw))
            for i, p in enumerate((start, last)):
                uc.mem_write(p, struct.pack('<Q', 100 + cycle*2 + i))
                load(p, 100 + cycle*2 + i)
            uc.mem_map(start+2*slot, page, 3)
            uc.mem_write(start+2*slot, struct.pack('<Q', 0x7777))
            uc.mem_unmap(start, slot)
            load(start+2*slot, 0x7777)
            for p in (last, start, start+page*255):
                load(p, None)
                uc.mem_map(p, page, 3)
                uc.mem_write(p, struct.pack('<Q', 42+cycle))
                load(p, 42+cycle)
                uc.mem_protect(p, page, 1)
                uc.reg_write(reg(2), 1234)
                if run(uc, CODE+4) != u.UC_ERR_WRITE_PROT:
                    raise RuntimeError('writable stale translation')
                uc.mem_protect(p, page, 3)
                if run(uc, CODE+4):
                    raise RuntimeError('failed to restore write access')
                load(p, 1234)
                uc.mem_unmap(p, page)
                load(p, None)
                load(upper, 0x5555)
            uc.mem_unmap(start+2*slot, page)
            load(start+2*slot, None)
            if struct.unpack_from('<Q', raw, 0)[0] != 100+cycle*2:
                raise RuntimeError('released external buffer overwritten')

        # A compacted MMIO view must fall back to the general update path.
        def mmread(vm, offset, size, user):
            # A 64-bit load may be split into two 32-bit reads.
            return (0x1234 >> (8 * offset)) & ((1 << (8 * size)) - 1)

        uc.mmio_map(start, page, mmread, None, None, None)
        load(start, 0x1234)
        uc.mem_map(start+page, page, 3)
        load(start+page, 0)
        uc.mem_unmap(start, page)
        load(start, None)
        load(start+page, 0)
        # Allocate sparse nodes, including enough churn to cross the
        # incremental tree's rebuild threshold.
        for i in range(540):
            p = start + (8+i) * slot
            uc.mem_map(p, page, 3)
            if i % 31 == 0:
                load(p, 0)
                load(upper, 0x5555)
            uc.mem_unmap(p, page)
        load(start+page, 0)
        load(upper, 0x5555)


def exercise(local):
    global u, a
    sys.path.insert(0, str(ROOT/'pebble-lab/build/deps'))
    import unicorn as u
    from unicorn import arm64_const as a
    from unicorn.unicorn_py3.unicorn import uclib
    selected = Path(os.environ['LIBUNICORN_PATH']) if local else Path(u.__file__).parent/'lib'
    dll = selected/'unicorn.dll'
    if u.__version__ != '2.1.4' or not dll.samefile(uclib._name):
        raise RuntimeError('wrong engine')
    hashes = {}
    count = 0

    independent = 0

    def check_only(_group, _values):
        nonlocal independent
        independent += 1

    def record(group, values):
        nonlocal count
        count += 1
        hashes.setdefault(group, hashlib.sha256()).update(json.dumps(values).encode() + b'\n')

    for config in ((1024,), (4096,), (1024, True), (1024, False, True)):
        ordinary(record, *config)
        integer_pairs(record, *config)
    for width in (4, 8):
        for load in (False, True):
            for kind in ('plain', 'invalid', 'protected', 'mmio', 'map', 'observe', 'stop'):
                for dist in (0, width, width+1, 2*width-1):
                    # The wheel may not enforce split read protection.
                    if kind != 'protected' or not load or dist % width == 0:
                        integer_boundary(record, load, width, kind, dist)
                    elif local:
                        integer_boundary(check_only, load, width, kind, dist)
    scalar(record)
    frame_addresses(record)
    mapping_churn(record)
    range_reuse(record)
    jump_targets(record)
    changing_stub_targets(record)
    fixed_targets(record)
    branch_state(record)
    jump_cache_clear(record)
    dynamic_aliases(record)
    exit_positions(record)
    mixed_width(record)
    for load in (True, False):
        for kind in ('unmapped', 'protected', 'map', 'permit', 'mmio', 'hooks', 'stop'):
            for dist in range(32):
                # The wheel can miss a split read protection check, and can
                # drop the first write after a page was made writable.
                # Check these cases on the candidate with an independent oracle.
                oracle = ((load and dist % 8 and kind in ('protected', 'permit')) or
                          (not load and kind == 'permit'))
                if not oracle or local:
                    boundary(record if not oracle else check_only, load, kind, dist)
    if local:
        dense_ram(check_only)
        bounded_regions(check_only)
        private_stack_updates(check_only)
        registered_text(check_only)
        indirect_text(check_only)
        batched_permissions(check_only)
        repeated_permissions(check_only)
        rewritten_mappings(check_only)
        change_mapping(check_only)
        observer_changes(check_only)
    print(json.dumps([hashlib.sha256(dll.read_bytes()).hexdigest(), count, independent,
                      {k: v.hexdigest() for k, v in hashes.items()}]))


def compare(directory):
    def invoke(local):
        env = os.environ.copy()
        env.pop('LIBUNICORN_PATH', None)
        if local:
            env['LIBUNICORN_PATH'] = str(directory.resolve(strict=True))
        out = subprocess.run([sys.executable, '-I', '-B', __file__, '--local' if local else '--wheel'],
                             capture_output=True, env=env, cwd=ROOT, timeout=120)
        if out.returncode:
            message = out.stderr.decode(errors='replace').strip().splitlines()
            raise SystemExit('FAIL memory test ' + (message[-1] if message else str(out.returncode)))
        return json.loads(out.stdout)

    wheel, ref_count, _, reference = invoke(False)
    candidate, count, independent, result = invoke(True)
    if wheel == candidate or count != ref_count or not independent:
        raise SystemExit('FAIL memory test engine identity or sample count')
    failed = [k for k in reference.keys() | result.keys() if reference.get(k) != result.get(k)]
    if failed:
        raise SystemExit('FAIL memory comparisons ' + ', '.join(sorted(failed)[:8]))
    print(f'PASS {count} memory comparisons and {independent} independent cases')


if __name__ == '__main__':
    if sys.argv[1:] in (['--wheel'], ['--local']):
        exercise(sys.argv[1] == '--local')
    elif len(sys.argv) == 2:
        compare(Path(sys.argv[1]))
    else:
        raise SystemExit('supply a directory containing the alternative Unicorn DLL')
