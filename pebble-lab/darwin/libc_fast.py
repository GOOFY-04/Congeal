"""ARM64 libc short compares for LibSystem. Use only trusted inputs."""

import struct
from runtime import GATE, RETURN, require


def install(vm, stubs):
    """Bind bounded byte loops outside the Python hook. Fast calls skip host event counters."""
    # Swift helper code and its write-tracking table end below offset 0x9000.
    entry = GATE + 0x9000
    require(max(vm.imports) < GATE + 0x8000, 'libc fast path import overlap')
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
