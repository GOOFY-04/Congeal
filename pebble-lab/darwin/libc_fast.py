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
    def emit(index, key, code, *, slots=1):
        if key not in stubs:
            return
        pc, original = GATE + 0x9600 + index*0x100, stubs[key]
        require(GATE <= original < GATE+0x8000 and pc + slots*256 <= GATE+0xb000 and len(code) < slots*64,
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
    # Search the first 256 bytes in place even when the remaining range
    # is large. A miss tail-calls the checked service with the original args.
    emit(12, '_memchr', [
        0xD2A08009, 0xEB09005F, 0x54000228,  # enforce 64 MiB before touching memory
        0xB4000182, 0x53001C2A, 0xD2800009,  # zero size / uxtb w10,w1 / offset
        0x3869680B, 0x6B0B015F, 0x54000120,  # load one byte / compare / found
        0x91000529, 0xEB02013F, 0x54000080,  # advance / end of requested range
        0xF104013F, 0x54FFFF23, 0x14000005,  # loop up to 256 bytes / fallback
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

    # The scheduler publishes one errno address per guest thread at TSD[1].
    emit(14, '___error', [
        0xD53BD069, 0xB4000069, 0xF9400520, 0xD65F03C0,  # TPIDRRO_EL0 / fallback before startup / errno
    ])
    emit(15, '_strchr', [
        0xB40001E0, 0x53001C2A, 0xD2800009,  # fallback for null / unsigned char / offset
        0x3869680B, 0x6B0A017F, 0x54000100,  # compare before testing NUL
        0x340000AB, 0x91000529, 0xF104013F, 0x54FFFF43,  # absent / advance up to 256 bytes
        0x14000005, 0xD2800000, 0xD65F03C0,  # fallback / return NULL
        0x8B090000, 0xD65F03C0,              # return x0+x9
    ])

    # Exactly representable numerator and power of ten, rounded once by FDIV.
    # Accept a complete signed decimal with 1..15 digits and a leading digit.
    # Exponents, suffixes, special values and non-default rounding use _floating.
    for index, name in enumerate(('_strtod', '_strtod_l', '_strtold', '_strtold_l'), 16):
        emit(index, name, [
            0xB4000680, 0xAA0003E9, 0xD280000A, 0xD280002B, 0xD280014C,  # cursor, n=0, d=1, base=10
            0x3940012D, 0x7100B5BF, 0x1A9F17EE,  # first byte / compare '-' / negative flag
            0x54000060, 0x7100ADBF, 0x54000041, 0x38401D2D,  # consume optional sign
            0x5100C1AD, 0x710025BF, 0x540004C8, 0x528001EF,  # require digit / 15 digits left
            0x9B0C354A, 0x38401D2D, 0x3400026D,  # integer digit / next / NUL
            0x7100B9BF, 0x540000E0, 0x5100C1AD, 0x710025BF, 0x540003A8,  # '.' or digit
            0x710005EF, 0x54FFFEE1, 0x1400001A,  # loop or tail-call fallback
            0x38401D2D, 0x3400012D, 0x5100C1AD, 0x710025BF, 0x540002A8,  # fraction digit
            0x710005EF, 0x54000260, 0x9B0C354A, 0x9B0C7D6B, 0x17FFFFF7,  # n=n*10+c / d*=10
            0xD53B4410, 0xF26A061F, 0x540001A1, 0xF278121F, 0x54000161,  # default rounding, no traps
            0xD53B4430, 0x9E630140, 0x9E630161, 0x1E611800, 0xD51B4430,  # save FPSR / d0=n/d / restore
            0x3400004E, 0x1E614000, 0xB4000041, 0xF9000029, 0xD65F03C0,  # sign / optional endptr / ret
        ])

    # ARM64 sscanf for space-separated %s fields and an optional final %c.
    # Validate the complete format and bound the input before writing. Keep
    # the original arguments intact for unsupported formats and overlapping
    # buffers. Darwin passes all variadic destinations on the stack.
    emit(20, '_sscanf', [
        0xB4000B40, 0xB4000B21, 0xAA0103E9, 0xD280000A,  # check pointers / format cursor / count
        0xD280000B, 0x3840152C, 0x7100959F, 0x54000A61,  # no final char / require '%'
        0x3840152C, 0x7101CD9F, 0x54000121, 0x9100054A,  # consume 's' or try 'c'
        0x3840152C, 0x3400018C, 0xF100215F, 0x54000962,  # end or at most eight fields
        0x7100819F, 0x54FFFE80, 0x14000048, 0xB40008EA,  # require one separating space
        0x71018D9F, 0x540008A1, 0x3940012C, 0x3500086C,  # optional 'c' only at the end
        0xD280002B, 0xD2800009, 0x3869680C, 0x340000AC,  # flag 'c' / find input NUL
        0x91000529, 0xF104013F, 0x54FFFF83, 0x1400003B,  # at most 255 data bytes
        0x8B090011, 0x8B0B014E, 0xD280000D, 0xF86D7BEF,  # input end / field count / first dest
        0x910003F0, 0xCB1001F0, 0x91040210, 0xF105021F,  # avoid overlap with varargs slots
        0x54000643, 0xF14005FF, 0x54000603, 0xB10401F0,  # check low pointers and wrap
        0x540005C2, 0xCB0001F0, 0x91040210, 0xF108021F,  # avoid overlap with input
        0x54000543, 0x910005AD, 0xEB0E01BF, 0x54FFFE03,  # next stack argument
        0xAA0003E9, 0xD280000C, 0xEB0A019F, 0x54000043,  # input cursor / fields written
        0xB40003EB, 0xEB11013F, 0x540003A2, 0x3940012D,  # done or skip whitespace
        0x3400036D, 0x710081BF, 0x54000080, 0x510025AE,  # end / space / ASCII controls
        0x710011DF, 0x54000068, 0x91000529, 0x17FFFFF6,  # skip TAB..CR or start word
        0xF86C7BEF, 0xEB0A019F, 0x540001E0, 0x380015ED,  # load destination / optional char / copy
        0x91000529, 0xEB11013F, 0x54000102, 0x3940012D,  # check end before next byte
        0x340000CD, 0x710081BF, 0x54000080, 0x510025AE,  # NUL / space / ASCII controls
        0x710011DF, 0x54FFFEC8, 0x390001FF, 0x9100058C,  # loop / terminate / count
        0x17FFFFE2, 0x390001ED, 0x9100058C, 0xF100019F,  # next field or final char
        0xDA9F1180, 0xD65F03C0,  # return count or EOF
    ], slots=2)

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


def _install_bsearch(vm, stubs):
    """Keep a comparator loop inside the guest. The import owns bounds and nesting."""
    vm.extension.bsearch_loop = 0
    if '_bsearch' not in stubs or '_lab_compare_done' not in stubs:
        return
    pc, done = GATE + 0xC000, stubs['_lab_compare_done']
    # x19..x23 hold key, base, high, stride and the original comparator.
    # x24..x26 hold low, mid and the candidate across the guest call.
    code = [
        0xA9BB7BFD,  # stp x29,x30,[sp,#-80]!
        0x910003FD,  # mov x29,sp
        0xA90153F3,  # stp x19,x20,[sp,#16]
        0xA9025BF5,  # stp x21,x22,[sp,#32]
        0xA90363F7,  # stp x23,x24,[sp,#48]
        0xA9046BF9,  # stp x25,x26,[sp,#64]
        0xAA0003F3,  # mov x19,x0
        0xAA0103F4,  # mov x20,x1
        0xAA0203F5,  # mov x21,x2
        0xAA0303F6,  # mov x22,x3
        0xAA0403F7,  # mov x23,x4
        0xAA1F03F8,  # mov x24,xzr
        0x8B150319,  # loop: add x25,x24,x21
        0xD341FF39,  # lsr x25,x25,#1
        0x9B16533A,  # madd x26,x25,x22,x20
        0xAA1303E0,  # mov x0,x19
        0xAA1A03E1,  # mov x1,x26
        0xD63F02E0,  # blr x23
        0x7100001F,  # cmp w0,#0 (int, ignore upper bits)
        0x540000E0,  # b.eq found
        0x9A95B335,  # csel x21,x25,x21,lt
        0x9A99D718,  # csinc x24,x24,x25,le
        0xEB15031F,  # cmp x24,x21
        0x54FFFEA3,  # b.lo loop
        0xAA1F03E0,  # mov x0,xzr
        0x14000002,  # b finish
        0xAA1A03E0,  # found: mov x0,x26
        0xA9446BF9,  # finish: ldp x25,x26,[sp,#64]
        0xA94363F7,  # ldp x23,x24,[sp,#48]
        0xA9425BF5,  # ldp x21,x22,[sp,#32]
        0xA94153F3,  # ldp x19,x20,[sp,#16]
        0xA8C57BFD,  # ldp x29,x30,[sp],#80
    ]
    require(GATE <= done < GATE + 0x8000 and pc + 4 * (len(code) + 1) < RETURN,
            'bsearch helper collision')
    code.append(0x14000000 | (((done - pc) // 4 - len(code)) & 0x3FFFFFF))
    vm.uc.mem_write(pc, struct.pack('<%dI' % len(code), *code))
    vm.extension.bsearch_loop = pc


def install(vm, stubs):
    """Bind bounded byte loops outside the Python hook. Fast calls skip host event counters."""
    # Swift helper code and its write-tracking table end below offset 0x9000.
    entry = GATE + 0x9000
    require(max(vm.imports) < GATE + 0x8000, 'libc fast path import overlap')
    _install_stack_check(vm, stubs)
    _install_bsearch(vm, stubs)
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
