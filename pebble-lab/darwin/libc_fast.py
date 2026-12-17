"""ARM64 memory operations, bounded comparisons and stack checks for LibSystem."""

import struct
from runtime import GATE, RETURN, require


def _install_stack_check(vm, stubs):
    key = '___chkstk_darwin'
    if key not in stubs:
        return
    original = stubs[key]
    pc = GATE + 0x9100
    # Keep mutable bounds on a different page to avoid invalidating the translated helper.
    bounds = GATE + 0xB000
    require(GATE <= original < GATE + 0x8000 and bounds + 16 < RETURN, 'stack helper stub collision')

    def load_x17(index, address):
        delta = (address - (pc + 4 * index)) // 4
        require(-(1 << 18) <= delta < 1 << 18, 'stack bounds out of range')
        return 0x58000011 | ((delta & 0x7FFFF) << 5)

    # The stack is already committed. Check base <= SP <= end first, then
    # compare x9 to SP-base without wrapping SP-x9. Clobber only IP0/IP1.
    code = [
        0xD53B4210,  # mrs x16, nzcv
        load_x17(1, bounds + 8),  # ldr x17, end
        0xEB3163FF,  # cmp sp, x17
        0x54000108,  # b.hi slow
        load_x17(4, bounds),  # ldr x17, base
        0xEB3163F1,  # subs x17, sp, x17
        0x540000A3,  # b.lo slow
        0xEB09023F,  # cmp x17, x9
        0x54000063,  # b.lo slow
        0xD51B4210,  # msr nzcv, x16
        0xD65F03C0,  # ret
        0xD51B4210,  # slow: msr nzcv, x16
    ]
    delta = (original - pc) // 4 - len(code)
    code.append(0x14000000 | (delta & 0x3FFFFFF))  # b original
    vm.uc.mem_write(pc, struct.pack('<%dI' % len(code), *code))
    # Until the scheduler publishes a valid interval every call takes the slow path.
    vm.uc.mem_write(bounds, struct.pack('<QQ', (1 << 64) - 1, 0))
    vm.stack_bounds_address = bounds
    stubs[key] = pc


def _install_memory(vm, stubs):
    """Use ordinary guest loads/stores for short copies. Keep guards live.

    No host pointer is derived from a guest register. Both copy directions
    load a complete pair before the store, then handle the last 0..15 bytes
    without crossing the requested range. Bulk copies use the original trap.
    """
    copy = [
        0xF140045F, 0,                         # cmp x2,4096 / b.hi original
        0xB4000222, 0xAA0003E9,               # cbz x2,done / mov x9,x0
        0xCB01000A, 0xEB02015F, 0x540001C3,   # dst-src < len, reverse
        0xF100405F, 0x540000E3,               # cmp x2,16 / b.lo tail
        0xA8C12C2A, 0xA8812D2A,               # forward ldp/stp x10,x11
        0xD1004042, 0xF100405F, 0x54FFFF82,   # advance by 16 and loop
        0xB40000A2, 0x3840142A, 0x3800152A,   # cbz / tail ldrb/strb
        0xF1000442, 0x54FFFFA1, 0xD65F03C0,   # subs / b.ne tail / ret
        0x8B020129, 0x8B020021,               # reverse: dst+=len, src+=len
        0xF100405F, 0x540000E3,
        0xA9FF2C2A, 0xA9BF2D2A,               # reverse ldp/stp x10,x11
        0xD1004042, 0xF100405F, 0x54FFFF82,
        0xB4FFFEC2, 0x385FFC2A, 0x381FFD2A,
        0xF1000442, 0x54FFFFA1, 0xD65F03C0,
    ]
    fill = [
        0xB4000202, 0xAA0003E9,               # cbz x2,done / mov x9,x0
        0x92401C2A, 0xAA0A214A,               # replicate low byte of x1
        0xAA0A414A, 0xAA0A814A,
        0xF100405F, 0x540000C3,
        0xA881292A, 0xD1004042,               # stp x10,x10,[x9],16 / sub
        0xF100405F, 0x54FFFFA2, 0xB4000082,
        0x38001521, 0xF1000442, 0x54FFFFC1, 0xD65F03C0,
    ]
    for i, (key, routine) in enumerate((
        ('_memcpy', copy), ('_memmove', copy),
        ('_memset', [0xF140045F, 0] + fill),
        ('_bzero', [0xF140043F, 0, 0xAA0103E2, 0x2A1F03E1] + fill),
    )):
        if key not in stubs:
            continue
        pc = GATE + 0x9200 + 0x100*i
        target = stubs[key]
        require(GATE <= target < GATE+0x8000 and len(routine)<=64, 'memory helper collision')
        code = routine.copy()
        code[1] = 0x54000008 | ((((target - pc - 4)//4) & 0x7ffff) << 5)
        vm.uc.mem_write(pc, struct.pack('<%dI' % len(code), *code))
        stubs[key] = pc


def _install_scanners(vm, stubs):
    """Keep short byte-set scans and ordinary decimal conversions inside ARM64."""
    def emit(index, key, code):
        if key not in stubs:
            return
        pc, original = GATE + 0x9600 + index*0x100, stubs[key]
        require(GATE <= original < GATE+0x8000 and pc < GATE+0xb000 and len(code) < 64,
                'scanner stub collision')
        # The loops branch here without changing any input registers or LR.
        delta = (original-pc)//4-len(code)
        words = [*code, 0x14000000 | (delta & 0x3ffffff)]
        vm.uc.mem_write(pc, struct.pack('<%dI' % len(words), *words))
        stubs[key] = pc

    # Keep short strings on the translated CPU. Byte loads avoid reading
    # past a terminator into the next page. Use x9..x11 as scratch, leaving
    # x0..x2 unchanged when tail-calling the original checked service.
    emit(11, '_strlen', [
        0xD2800009, 0x3869680A, 0x340000AA,  # x9=0 / ldrb w10,[x0,x9] / cbz done
        0x91000529, 0xF104013F, 0x54FFFF83,  # increment / cmp x9,256 / b.lo loop
        0x14000003, 0xAA0903E0, 0xD65F03C0,  # fallback / return x9
    ])
    emit(12, '_memchr', [
        0xF104005F, 0x540001C8, 0xB4000122,  # cmp x2,256 / b.hi fallback / cbz x2,none
        0x53001C2A, 0xD2800009,              # uxtb w10,w1 / x9=0
        0x3869680B, 0x6B0B015F, 0x540000C0,  # ldrb w11,[x0,x9] / cmp / b.eq found
        0x91000529, 0xEB02013F, 0x54FFFF63,  # increment / cmp x9,x2 / b.lo loop
        0xD2800000, 0xD65F03C0,              # none: return NULL
        0x8B090000, 0xD65F03C0,              # found: return x0+x9
    ])
    emit(13, '_strcmp', [
        0xD2800009, 0x3869680A, 0x3869682B,  # x9=0 / load unsigned bytes
        0x6B0B015F, 0x540000C1, 0x340000AA,  # cmp / b.ne done / cbz w10,done
        0x91000529, 0xF104013F, 0x54FFFF23,  # increment / cmp x9,256 / b.lo loop
        0x14000005,                          # fallback
        0xDA9F23E0, 0x9A9F97E9, 0xAA090000, 0xD65F03C0,  # return -1, 0 or 1
    ])

    for index, name in enumerate(('_strcspn', '_strspn')):
        emit(index, name, [
            0xD2800009, 0x3869680A, 0x340001CA,  # x9=0 / load unsigned byte / done on NUL
            0xD280000B, 0x386B682C,              # x11=0 / load byte from set
            0x3400016C if index else 0x340000EC,  # end of set, stop for strspn
            0x6B0A019F,                          # cmp w12,w10
            0x540000A0 if index else 0x54000120,  # match, stop for strcspn
            0x9100056B, 0xF100417F, 0x54FFFF43,  # advance while x11 < 16
            0x14000007,                          # longer set, use original service
            0x91000529, 0xF104013F, 0x54FFFE63,  # advance while x9 < 256
            0x14000003, 0xAA0903E0, 0xD65F03C0,  # fallback / done, return x9
        ])

    # At most 18 decimal digits fit both signed and unsigned long. Slow
    # path handles leading whitespace, other bases, prefixes and overflow.
    names = ('_strtol', '_strtoll', '_strtoul', '_strtoull', '_strtoll_l', '_strtoull_l',
             '_atoi', '_atol', '_atoll')
    for index, name in enumerate(names, 2):
        decimal = name.startswith('_ato')
        # atoi and its long variants take only x0. Do not consult the unused
        # base or store through an arbitrary x1. Both tails have five words,
        # so all branches to the original service retain the same distance.
        prefix = [] if decimal else [0x34000062, 0x7100285F, 0x540003E1]  # base zero or ten
        sign = [0x7100017F, 0xDA8A0540]  # cmp w11,#0 / cneg x0,x10,ne
        if decimal:
            # Mirror the service's sign extension of the int32 result.
            tail = [0xD503201F, *sign, 0x93407C00 if name == '_atoi' else 0xD503201F]
        else:
            tail = [0xB4000041, 0xF9000029, *sign]  # optional end pointer
        emit(index, name, prefix + [
            0xAA0003E9, 0xD280000A, 0x5280000B, 0xD280014E,  # cursor, value, sign, radix
            0x3940012C, 0x7100B59F, 0x1A9F17EB,  # load, cmp '-', cset w11,eq
            0x54000060, 0x7100AD9F, 0x54000041, 0x38401D2C,  # consume optional sign
            0x5100C18C, 0x7100259F, 0x54000228,  # require at least one digit
            0x3500004C, 0xD503201F if decimal else 0x340001E2,  # base zero with leading zero
            0x9B0E314A, 0x38401D2C, 0x5100C18C,  # multiply-add, advance, subtract '0'
            0x7100259F, 0x540000A8,              # exit on non-digit
            0xCB00012D, 0xF10049BF, 0x540000E2, 0x17FFFFF8,  # limit and loop
            *tail, 0xD65F03C0,                   # ret
        ])


def install(vm, stubs):
    """Bind bounded byte loops outside the Python hook. Fast calls skip host event counters."""
    # Swift helper code and its write-tracking table end below offset 0x9000.
    entry = GATE + 0x9000
    require(max(vm.imports) < GATE + 0x8000, 'libc fast path import overlap')
    _install_stack_check(vm, stubs)
    if getattr(vm.extension, 'fast_memory', False):
        _install_memory(vm, stubs)
        _install_scanners(vm, stubs)
    for i, key in enumerate(('_strncmp', '_memcmp')):
        if key not in stubs:
            continue
        original = stubs[key]
        pc = entry + i * 0x80
        # The Python fallback handles bulk reads and enforces per-import hard limits.
        # The fast path checks lengths before dereferencing even one byte. No vector
        # loads, so a terminator or the last matching byte can be at the end of a map.
        code = [
            0xF104005F,  # cmp x2, #256
            0,  # b.hi original, preserving x0..x2 and LR
            0xB4000102,  # cbz x2, equal
            0x38401409,  # loop: ldrb w9, [x0], #1
            0x3840142A,  # ldrb w10, [x1], #1
            0xEB0A012B,  # subs x11,x9,x10
            0x540000C1,  # b.ne mismatch
            0x34000069 if i == 0 else 0xD503201F,  # cbz w9, equal  / nop
            0xF1000442,  # subs x2,x2,#1
            0x54FFFF41,  # b.ne loop
            0xD2800000,  # equal: mov x0, #0
            0xD65F03C0,  # ret
        ]
        # strncmp returns unsigned-char difference. memcmp mirrors the
        # existing service's exact -1,0,1 using the flags left by subs.
        code.extend(
            [0xAA0B03E0]
            if i == 0
            else [
                0xDA9F23E0,  # csetm x0, lo
                0x9A9F97E9,  # cset x9, hi
                0xAA090000,  # orr x0, x0, x9
            ]
        )
        code.append(0xD65F03C0)
        offset = (original - (pc + 4)) // 4
        require(
            GATE <= original < GATE + 0x8000 and pc + len(code) * 4 < RETURN,
            'libc fast path stub collision',
        )
        require(-(1 << 18) <= offset < 1 << 18, 'branch out of range')
        code[1] = 0x54000008 | ((offset & 0x7FFFF) << 5)
        vm.uc.mem_write(pc, struct.pack('<%dI' % len(code), *code))
        stubs[key] = pc
