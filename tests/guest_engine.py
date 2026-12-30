"""Compare two Unicorn 2.1.4 engines in separate processes using synthetic AArch64 math."""
import hashlib
import json
import os
from pathlib import Path
import random
import statistics
import struct
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
# fmul v4.8h,v1.8h,v0.h[0] / fadd v5.8h,v4.8h,v2.8h
# fmul v6.8h,v1.8h,v2.8h / fmla v9.4s,v10.4s,v11.s[1]
VECTOR = bytes.fromhex('2490004f 8514424e 261c426e 4911ab4f')
# subs x0,x0,#1 / b.ne loop / ret
PROGRAM = VECTOR*4 + bytes.fromhex('000400f1 e1fdff54 c0035fd6')
# fadd v9.4s,v9.4s,v10.4s / fsub v9.4s,v9.4s,v10.4s /
# fmla v9.4s,v10.4s,v11.4s / fmls v9.4s,v10.4s,v11.4s
ARITHMETIC = bytes.fromhex('29d52a4e 29d5aa4e 49cd2b4e 49cdab4e')
FULL_PROGRAM = ARITHMETIC*4 + bytes.fromhex('000400f1 e1fdff54 c0035fd6')
# Read three 128-bit registers, store FADD, FMUL, FMUL by each indexed
# lane, then two overlapping destination forms and the cumulative FPSR.
HALF_LOOP = bytes.fromhex(
    '2004c1ac 2204c13c 0314414e 041c416e 431081ac 0390024f 4304813c 0390124f '
    '4304813c 0390224f 4304813c 0390324f 4304813c 0398024f 4304813c 0398124f '
    '4304813c 0398224f 4304813c 0398324f 4304813c 0198114f 0014414e 400481ac '
    '23443bd5 438400f8 000400f1 a1fcff54 c0035fd6'
)
# Single-precision fused multiply-add, all indexed lanes and overlapping
# registers. Same input and output layout as HALF_LOOP.
SINGLE_LOOP = bytes.fromhex(
    '2004c1ac 2204c13c 431ca24e 441ca24e 431081ac 0310814f 4304813c 0310a14f '
    '4304813c 0318814f 4304813c 0318a14f 4304813c 0310814f 4304813c 0310a14f '
    '4304813c 0318814f 4304813c 0318a14f 4304813c 0118814f 0018a14f 400481ac '
    '23443bd5 438400f8 000400f1 a1fcff54 c0035fd6'
)


def arithmetic_loop(first, second, operations, alias1, alias0):
    # Reset sticky flags from x4 for each row. Preserve the layout of
    # SINGLE_LOOP, including its two aliased outputs and final FPSR.
    if len(operations) != 8:
        raise ValueError('expected eight results')
    words = [0xD51B4424, 0xACC10420, 0x3CC10422, first, second, 0xAC811043]
    for op in operations:
        words.extend([op, 0x3C810443])  # str q3,[x2],#16
    words.extend([alias1, alias0, 0xAC810440, 0xD53B4423, 0xF8008443, 0xF1000400])
    words.extend([0x54000001 | ((-len(words) & 0x7ffff) << 5), 0xD65F03C0])
    return struct.pack(f'<{len(words)}I', *words)


# Add and subtract, multiply, FMLA and FMLS from two full registers. Also
# cover indexed multiplication, indexed subtract and destination aliases.
FULL_LOOP = arithmetic_loop(
    0x4E21D403, 0x4EA1D404,
    [0x4E22CC03, 0x4EA1CC03, 0x6E21DC03, 0x4E21D403, 0x4EA1D403, 0x4E21CC03, 0x4EA2CC23, 0x4E22D403],
    0x4E21CC01, 0x4EA1CC00)
INDEX_LOOP = arithmetic_loop(
    0x4EA1D403, 0x6E21DC04,
    [0x4F819003, 0x4FA19003, 0x4F819803, 0x4FA19803, 0x4F815003, 0x4FA15003, 0x4F815803, 0x4FA15803],
    0x4F819001, 0x4FA15800)


def pairs(code):
    """Set Q=0 only on FP32 AdvSIMD arithmetic. Keep full-width loads and stores."""
    words = struct.unpack('<%dI' % (len(code)//4), code)
    return struct.pack('<%dI' % len(words), *(
        op & ~(1 << 30) if op >> 24 in (0x4e, 0x4f, 0x6e) else op for op in words))


PAIR_PROGRAM = pairs(FULL_PROGRAM)
PAIR_FULL = pairs(FULL_LOOP)
PAIR_INDEX = pairs(INDEX_LOOP)

# Scalar FRINTN/P/M/Z/A and FRINTI using FPCR. None should raise inexact.
# A second sequence checks FRINTX with FPCR after an explicit rounding mode.
ROUND_LOOP = arithmetic_loop(
    0x1E244003, 0x1E24C004,
    [0x1E254003, 0x1E25C003, 0x1E264003, 0x1E27C003, 0x1E264023, 0x1E244023, 0x1E254043, 0x1E25C043],
    0x1E264021, 0x1E244000)
EXACT_LOOP = arithmetic_loop(
    0x1E264003, 0x1E274004,
    [0x1E254023, 0x1E274023, 0x1E244043, 0x1E274043, 0x1E24C003, 0x1E274003, 0x1E25C023, 0x1E274023],
    0x1E27C021, 0x1E274000)
ROUND_PROGRAM = struct.pack('<4I', 0x1E264149, 0x1E244169, 0x1E25C149, 0x1E254169)*4 + bytes.fromhex(
    '000400f1 e1fdff54 c0035fd6')


# SCVTF/UCVTF from SIMD registers, including scalar, 2S and 4S forms,
# fixed-point inputs and overwriting the source register.
INT_SIMD_LOOP = arithmetic_loop(
    0x5E21D803, 0x7E21D804,
    [0x4E21D803, 0x6E21D803, 0x0E21D823, 0x2E21D823, 0x5F20E403, 0x7F20E403, 0x4F20E443, 0x6F20E443],
    0x6E21D821, 0x5E21D800)
INT_SIMD_PROGRAM = struct.pack('<4I', 0x5E21D949, 0x7E21D969, 0x4E21D949, 0x6E21D969)*4 + bytes.fromhex(
    '000400f1 e1fdff54 c0035fd6')


def indexed(dst, src, scalar, lane, subtract=False):
    """FMLA/FMLS Vd.4S,Vn.4S,Vm.S[lane]."""
    return (0x4F801000 | dst | (src << 5) | (scalar << 16) | ((lane & 1) << 21) |
            ((lane >> 1) << 11) | (int(subtract) << 14))


def adjacent_loop():
    # Reuse the 200-byte row layout. Include a destination used by the
    # next instruction, self-aliases, a shared indexed source, high registers,
    # and independent pairs with different lanes and signs.
    words = [0xD51B4424, 0xACC10420, 0x3CC10422,
             0x4EA01C03, 0x4EA11C24, 0x4EA21C5F]  # mov v3,v0 / v4,v1 / v31,v2
    for pair in (((3, 1, 31, 0), (4, 0, 31, 1, True)),
                 ((3, 3, 4, 2, True), (4, 4, 4, 3)),
                 ((3, 0, 2, 3), (4, 3, 1, 2)),
                 ((3, 1, 2, 1), (4, 0, 3, 0, True)),
                 ((3, 3, 3, 0), (3, 0, 1, 3, True)),
                 ((3, 0, 0, 0), (4, 1, 1, 1))):
        words.extend([indexed(*op) for op in pair])
        words.append(0xAC811043)  # stp q3,q4,[x2],#32
    words.extend([0xD53B4423, 0xF8008443, 0xF1000400])
    words.extend([0x54000001 | ((-len(words) & 0x7ffff) << 5), 0xD65F03C0])
    return struct.pack(f'<{len(words)}I', *words)


DUAL = struct.pack('<4I', *(indexed(dst, 10, 11, lane) for lane, dst in enumerate((4, 5, 6, 9))))
DUAL_PROGRAM = DUAL*4 + bytes.fromhex('000400f1 e1fdff54 c0035fd6')


def quartet_loop():
    # Four independent accumulators, one shared vector and four indexed
    # operands. Then test a read across the two pairs and a repeated write.
    words = [0xD51B4424, 0xACC10420, 0x3CC10422]
    def move(dst, src):
        words.append(0x4EA01C00 | src << 16 | src << 5 | dst)
    for reg, src in ((31, 1), (3, 2), (4, 0), (5, 1), (6, 2)):
        move(reg, src)
    for group in (
        ((3, 0, 1, 3), (4, 0, 2, 1, True), (5, 0, 31, 2), (6, 0, 0, 0, True)),
        ((3, 1, 2, 1), (4, 1, 4, 2), (5, 1, 3, 0), (6, 1, 31, 3)),
        ((3, 2, 1, 2), (4, 2, 0, 2), (5, 2, 1, 2), (4, 2, 0, 2, True)),
    ):
        words.extend(indexed(*args) for args in group)
        words.extend((0xAC811043, 0xAC811845))  # stp q3,q4 and q5,q6
    words.extend((0xD53B4423, 0xF8008443, 0xF1000400))
    words.extend((0x54000001 | ((-len(words) & 0x7ffff) << 5), 0xD65F03C0))
    return struct.pack(f'<{len(words)}I', *words)


def row_ops(first=0, second=1, scalar=2, variant=''):
    # Reuse four signed indexed inputs across two distinct source vectors.
    left = [indexed(4+j, first, scalar, j, bool(j & 1)) for j in range(4)]
    right = [indexed(8+j, second, scalar, j, bool(j & 1)) for j in range(4)]
    if variant == 'read':
        right = [indexed(8+j, 5, scalar, j, bool(j & 1)) for j in range(4)]
    elif variant == 'overwrite':
        right[2] = indexed(5, second, scalar, 2)
    elif variant == 'lane':
        right[2] = indexed(10, second, scalar, 1)
    elif variant == 'sign':
        right[2] = indexed(10, second, scalar, 2, True)
    elif variant == 'scalar':
        left[-1] = indexed(7, first, 7, 3, True)
        right[-1] = indexed(11, second, 7, 3, True)
    elif variant == 'gap':
        left.append(0x4ea21c41)  # mov v1.16b,v2.16b
    return left + right


def row_loop():
    words = [0xD51B4424, 0xACC10420, 0x3CC10422]
    for reg in range(4, 12):
        src = reg % 3
        words.append(0x4EA01C00 | src << 16 | src << 5 | reg)
    words.extend(row_ops())
    for reg in range(4, 12, 2):
        words.append(0xAC810040 | (reg+1) << 10 | reg)
    # A second row reading a preceding destination must execute in order.
    words.extend(row_ops(variant='read'))
    words.extend((0xAC812448, 0xAC812c4a, 0xD53B4423, 0xF8008443, 0xF1000400))
    words.extend((0x54000001 | ((-len(words) & 0x7ffff) << 5), 0xD65F03C0))
    return struct.pack(f'<{len(words)}I', *words)


def row_boundaries(u, a, digest):
    # Tests every observable cut between the two rows and within each.
    for split in range(1, 8):
        for mode in ('stop', 'count', 'page', 'hook'):
            uc = u.Uc(u.UC_ARCH_ARM64, u.UC_MODE_ARM)
            uc.ctl_set_cpu_model(a.UC_CPU_ARM64_MAX)
            uc.mem_map(0x10000, 0x3000, 5)
            base = 0x11000 - split*4 if mode == 'page' else 0x10000
            uc.mem_write(base, struct.pack('<8I', *row_ops()))
            uc.reg_write(a.UC_ARM64_REG_FPSR, 16)
            for j in range(3):
                value = struct.pack('<4f', *([j+1]*4))
                uc.reg_write(a.UC_ARM64_REG_Q0+j, int.from_bytes(value, 'little'))

            def snapshot(step):
                for i in range(8):
                    x = (3 + 3*(i//4)) * (-1 if i & 1 else 1) if i < step else 0
                    expected = int.from_bytes(struct.pack('<4f', *([x]*4)), 'little')
                    if uc.reg_read(a.UC_ARM64_REG_Q4+i) != expected:
                        raise RuntimeError('incorrect result at an indexed FMA boundary')
                digest.update(bytes([step]))

            if mode == 'hook':
                uc.hook_add(u.UC_HOOK_CODE, lambda _, pc, size, data: snapshot((pc-base)//4))
            if mode in ('stop', 'count'):
                uc.emu_start(base, base+(split*4 if mode == 'stop' else 32), count=split if mode == 'count' else 0)
                snapshot(split)
                uc.emu_start(base+split*4, base+32, count=8-split if mode == 'count' else 0)
            else:
                uc.emu_start(base, base+32)
            snapshot(8)

    uc = u.Uc(u.UC_ARCH_ARM64, u.UC_MODE_ARM)
    uc.ctl_set_cpu_model(a.UC_CPU_ARM64_MAX)
    uc.mem_map(0x10000, 0x3000, 5)
    for n, variant in enumerate(('', 'read', 'scalar', 'overwrite', 'sign', 'lane', 'gap')):
        pc = 0x10000 + n*256
        ops = row_ops(variant=variant)
        uc.mem_write(pc, struct.pack(f'<{len(ops)}I', *ops))
        for mag in (0., 2.**-61, 2.**-60, 1.0, 2.**60, 2.**61):
            uc.reg_write(a.UC_ARM64_REG_FPSR, 16)
            for i in range(12):
                values = struct.pack('<4f', i+1., i-6., mag, -mag)
                uc.reg_write(a.UC_ARM64_REG_Q0+i, int.from_bytes(values, 'little'))
            uc.emu_start(pc, pc+4*len(ops))
            for i in range(12):
                digest.update(uc.reg_read(a.UC_ARM64_REG_Q0+i).to_bytes(16, 'little'))
            digest.update(struct.pack('<I', uc.reg_read(a.UC_ARM64_REG_FPSR)))

    # Vary only one of the four broadcast multipliers at a time. A missing
    # lane in the packed range check can otherwise be masked by another
    # out-of-range input. Exercise both adjacent and split scalar sources.
    for split in (False, True):
        pc = 0x11000 + 256*split
        ops = [indexed(start+j, src, 12+j if split else 12, j, bool(j & 1))
               for start, src in ((4, 0), (8, 1)) for j in range(4)]
        uc.mem_write(pc, struct.pack('<8I', *ops))
        for lane in range(4):
            for word in (0, 0x80000000, 1, 0x007fffff, 0x217fffff, 0x21800000, 0x5d800000,
                         0x5d800001, 0xff7fffff, 0x7f800000, 0x7fc00000, 0x7f800001):
                uc.reg_write(a.UC_ARM64_REG_FPSR, 16)
                for i in range(16):
                    values = bytearray(struct.pack('<4f', i+1., i+2., -3., -4.))
                    if i == (12+lane if split else 12):
                        struct.pack_into('<I', values, 4*lane, word)
                    uc.reg_write(a.UC_ARM64_REG_Q0+i, int.from_bytes(values, 'little'))
                uc.emu_start(pc, pc+32)
                for i in range(4, 12):
                    digest.update(uc.reg_read(a.UC_ARM64_REG_Q0+i).to_bytes(16, 'little'))
                digest.update(struct.pack('<I', uc.reg_read(a.UC_ARM64_REG_FPSR)))


def half_mul(dst, a, b, lane=None):
    if lane is None:
        return 0x6E401C00 | (b << 16) | (a << 5) | dst
    assert 0 <= b < 16 and 0 <= lane < 8
    return 0x4F009000 | (lane >> 2) << 11 | (lane & 3) << 20 | b << 16 | a << 5 | dst


def half_add(dst, a, b):
    return 0x4E401400 | (b << 16) | (a << 5) | dst


def half_pairs(upper):
    # Use a 200-byte result row with both destinations, destructive writes,
    # different input orders, all indexed lanes and a non-consuming add.
    words = [0xACC10420, 0x3CC10422, 0x4EA21C5F, 0xD51B4424]
    for i in range(4):
        words.extend((half_mul(3, 0, 1, upper+i), half_add(4, 31, 3) if i & 1 else half_add(4, 3, 2),
                      0xAC811043))
    if upper:
        words.extend((half_mul(3, 1, 2), half_add(4, 3, 3), 0xAC811043,
                      half_mul(1, 31, 1, 7), half_add(1, 1, 0), 0xAC810440))
    else:
        words.extend((half_mul(3, 1, 31), half_add(4, 3, 0), 0xAC811043,
                      half_mul(0, 0, 2), half_add(1, 0, 1), 0xAC810440))
    words.extend((0xD53B4423, 0xF8008443, 0xF1000400))
    words.extend((0x54000001 | ((-len(words) & 0x7ffff) << 5), 0xD65F03C0))
    return struct.pack(f'<{len(words)}I', *words)


def half_edges(uc, a, digest):
    # Every subnormal halfway point including ties to zero and min-normal.
    # An odd multiple of 2^-24 times 0.5 lands exactly at the midpoint.
    mul = half_mul(3, 0, 1)
    add = half_add(4, 3, 2)
    pc = 0x12400
    uc.mem_write(pc, struct.pack('<II', mul, add))
    uc.reg_write(a.UC_ARM64_REG_FPCR, 0)
    uc.reg_write(a.UC_ARM64_REG_Q1, int.from_bytes(struct.pack('<8e', *([0.5]*8)), 'little'))
    uc.reg_write(a.UC_ARM64_REG_Q2, int.from_bytes(struct.pack('<8e', *([-0.]*8)), 'little'))
    for sign in (1, -1):
        for first in range(0, 1024, 8):
            values = [sign * (2*i+1) * 2.**-24 for i in range(first, first+8)]
            expected = struct.pack('<8e', *(v*0.5 for v in values))
            uc.reg_write(a.UC_ARM64_REG_Q0, int.from_bytes(struct.pack('<8e', *values), 'little'))
            uc.reg_write(a.UC_ARM64_REG_FPSR, 24)
            uc.emu_start(pc, pc+8)
            for index in (3, 4):
                result = uc.reg_read(a.UC_ARM64_REG_Q0+index).to_bytes(16, 'little')
                if result != expected or uc.reg_read(a.UC_ARM64_REG_FPSR) != 24:
                    raise RuntimeError('incorrect half subnormal tie or flags')
                digest.update(result)


HALF_PAIR = struct.pack('<4I', half_mul(4, 10, 10, 7), half_add(5, 4, 11),
                        half_mul(6, 10, 10), half_add(9, 11, 6))
HALF_PROGRAM = struct.pack('<4I', half_mul(4, 0, 1, 6), half_add(5, 4, 2),
                           half_mul(6, 0, 1), half_add(9, 2, 6))*4 + bytes.fromhex('000400f1 e1fdff54 c0035fd6')


def vector_add(d, n, m, subtract=False):
    return 0x4E20D400 | (int(subtract) << 23) | (m << 16) | (n << 5) | d


def square(d, n):
    return 0x6E20DC00 | (n << 16) | (n << 5) | d


def distance_loop():
    # Both outputs, destructive updates, an input alias, mixed widths,
    # crossed pairing categories and a non-square product.
    words = [0xD51B4424, 0xACC10420, 0x3CC10422]
    for ops in ((vector_add(3, 0, 1, True), square(4, 3)),
                (vector_add(3, 1, 2), square(4, 3)),
                (vector_add(3, 3, 3, True), square(3, 3)),
                (vector_add(3, 2, 0), square(4, 3) ^ (1 << 30)),
                (vector_add(3, 0, 1, True), indexed(4, 0, 2, 0)),
                (indexed(3, 1, 2, 1), square(4, 3))):
        words.extend([*ops, 0xAC811043])
    # Replace the last store to exercise a non-square multiply, overwrite
    # an input and capture both registers, keeping the 200-byte record.
    words[-1:] = [vector_add(3, 3, 2), 0x6E21DC64, vector_add(3, 3, 4, True),
                  square(1, 3), 0xAC810443]
    words.extend([0xD53B4423, 0xF8008443, 0xF1000400])
    words.extend([0x54000001 | ((-len(words) & 0x7ffff) << 5), 0xD65F03C0])
    return struct.pack(f'<{len(words)}I', *words)


DISTANCE = struct.pack('<4I', vector_add(4, 10, 11, True), square(5, 4),
                       vector_add(6, 11, 10), square(9, 6))
DISTANCE_PROGRAM = pairs(DISTANCE)*4 + bytes.fromhex('000400f1 e1fdff54 c0035fd6')


def norm2(x, result, a, b, subtract=True):
    # (a +/- b)^2, then extract the second square and fuse the low product.
    return [vector_add(x, a, b, subtract) ^ (1 << 30),
            square(result, x) ^ (1 << 30),
            0x5E0C0400 | (result << 5) | result,
            0x1F000000 | (x << 16) | (result << 10) | (x << 5) | result]


def norm_loop():
    words = [0xD51B4424, 0xACC10420, 0x3CC10422]
    norm = norm2(3, 4, 0, 1)
    for ops in (norm, norm2(3, 4, 2, 1, False), norm[:3],
                # Negative cases for the source lane, scalar sign, and
                # intervening instructions that also read the product.
                [*norm[:2], norm[2] ^ (8 << 16), norm[3]],
                [*norm[:3], norm[3] ^ (1 << 15)],
                [*norm[:2], 0x4EA41C83, *norm[2:]]):
        words.extend([*ops, 0xAC811043])
    words.extend([0xD53B4423, 0xF8008443, 0xF1000400])
    words.extend([0x54000001 | ((-len(words) & 0x7ffff) << 5), 0xD65F03C0])
    return struct.pack(f'<{len(words)}I', *words)


NORM_PROGRAM = struct.pack('<4I', *norm2(4, 5, 10, 11))*4 + bytes.fromhex('000400f1 e1fdff54 c0035fd6')


def norm_boundaries(u, a, digest):
    for split in (1, 2, 3):
        for mode in ('stop', 'count', 'page', 'hook'):
            uc = u.Uc(u.UC_ARCH_ARM64, u.UC_MODE_ARM)
            uc.ctl_set_cpu_model(a.UC_CPU_ARM64_MAX)
            uc.mem_map(0x10000, 0x3000, 5)
            base = 0x11000 - split*4 if mode == 'page' else 0x10000
            uc.mem_write(base, NORM_PROGRAM[:16])
            uc.reg_write(a.UC_ARM64_REG_FPSR, 16)
            uc.reg_write(a.UC_ARM64_REG_Q10, int.from_bytes(struct.pack('<4f', 3, 4, 6, 9), 'little'))

            def snapshot(step):
                x = uc.reg_read(a.UC_ARM64_REG_Q4)
                y = uc.reg_read(a.UC_ARM64_REG_Q5)
                expected = ((0, 0), (0, 0), (9, 16), (16, 0), (25, 0))[step]
                if x != (int.from_bytes(struct.pack('<2f', 3, 4), 'little') if step else 0) or (
                        y != int.from_bytes(struct.pack('<2f', *expected), 'little')):
                    raise RuntimeError('incorrect observable squared length state')
                digest.update(bytes([step]))

            if mode == 'hook':
                uc.hook_add(u.UC_HOOK_CODE, lambda _, pc, size, data: snapshot((pc-base)//4))
            if mode in ('stop', 'count'):
                uc.emu_start(base, base+(split*4 if mode == 'stop' else 16), count=split if mode == 'count' else 0)
                snapshot(split)
                uc.emu_start(base+split*4, base+16, count=4-split if mode == 'count' else 0)
            else:
                uc.emu_start(base, base+16)
            snapshot(4)


def instruction_boundaries(u, a, digest, program):
    # No batching across an explicit stop, a count limit, code hooks or
    # a page boundary. Check the state observed at each guest instruction.
    for mode in ('hook', 'stop', 'count', 'page'):
        uc = u.Uc(u.UC_ARCH_ARM64, u.UC_MODE_ARM)
        uc.ctl_set_cpu_model(a.UC_CPU_ARM64_MAX)
        uc.mem_map(0x10000, 0x3000, 5)
        base = 0x10ffc if mode == 'page' else 0x10000
        uc.mem_write(base, program)
        one = int.from_bytes(struct.pack('<8e', *([1.]*8)) if program == HALF_PAIR else
                             struct.pack('<4f', 1., 1., 1., 1.), 'little')
        uc.reg_write(a.UC_ARM64_REG_Q10, one)
        uc.reg_write(a.UC_ARM64_REG_Q11, one if program == DUAL else 0)
        uc.reg_write(a.UC_ARM64_REG_FPSR, 16)
        def snapshot(n):
            values = [uc.reg_read(a.UC_ARM64_REG_Q0 + r) for r in (4, 5, 6, 9)]
            if values != [one]*n + [0]*(4-n):
                raise RuntimeError('paired operation crossed an execution boundary')
            digest.update(bytes([n]))
        if mode == 'hook':
            uc.hook_add(u.UC_HOOK_CODE, lambda _, pc, size, data: snapshot((pc-base)//4))
        if mode in ('stop', 'count'):
            uc.emu_start(base, base+(4 if mode == 'stop' else 16), count=int(mode == 'count'))
            snapshot(1)
            uc.emu_start(base+4, base+16, count=3 if mode == 'count' else 0)
        else:
            uc.emu_start(base, base+16)
        snapshot(4)

# FCMEQ/GE/GT, FACGE/GT, FMAX/MIN and FMAXNM/MINNM. The last
# two instructions overwrite their right and left inputs respectively.
ORDER_LOOP = arithmetic_loop(
    0x4E21E403, 0x6E21E404,
    [0x6EA1E403, 0x6E21EC03, 0x6EA1EC03, 0x4E21F403, 0x4EA1F403, 0x4E21C403, 0x4EA1C403, 0x6EA2E423],
    0x4EA1F401, 0x6E22E400)
ORDER_PROGRAM = bytes.fromhex('49e5ab6e 49e52b6e 49f52b4e 49c5ab4e')*4 + bytes.fromhex(
    '000400f1 e1fdff54 c0035fd6')


def scalar_loop():
    # Start a fresh FPSR, load q0-2. Check scalar comparisons, raw W/X
    # conversion inputs, fractional bits, both signs and all conversion edges.
    words = [0xD51B4424, 0xACC10420, 0x3CC10422,
             0x1E215803, 0x1E214804, 0xAC811043]  # fmin, fmax, stp q3,q4
    groups = [
        [0x1E217803], [0x1E216803],                      # fminnm, fmaxnm
        [0x1E380005, 0x1E2700A3], [0x1E300005, 0x1E2700A3],  # fcvtzs, fcvtms
        [0x1E200005, 0x1E2700A3], [0x1E18E005, 0x1E2700A3],  # fcvtns, fcvtzs #8
        [0x1E260045, 0x1E2200A3], [0x1E260045, 0x1E2300A3],  # scvtf, ucvtf from w5
    ]
    for group in groups:
        words.extend([*group, 0x3C810443])
    words.extend([0x9E660045, 0x9E2200A0, 0x9E2300A1,  # fmov x5,d2, scvtf/ucvtf from x5
                  0xAC810440, 0xD53B4423, 0xF8008443, 0xF1000400])
    words.extend([0x54000001 | ((-len(words) & 0x7ffff) << 5), 0xD65F03C0])
    return struct.pack(f'<{len(words)}I', *words)


SCALAR = scalar_loop()
# fminnm s9,s10,s11 / fmaxnm s9,s9,s11 / fcvtzs w5,s9 / scvtf s9,w5
SCALAR_PROGRAM = bytes.fromhex('49792b1e 29692b1e 2501381e a900221e')*4 + bytes.fromhex(
    '000400f1 e1fdff54 c0035fd6')


def half_conversion_loop():
    # Load two independent integers from each 48-byte row. Record all
    # destination bits, including the cleared upper bits, and each FPSR.
    words = [0xACC10420, 0x3CC10422]  # ldp q0, q1 / ldr q2
    for source in (0, 2):
        words.append(0x9E660005 | (source << 5))  # fmov x5, dN
        for op in (0x1EE200A3, 0x1EE300A3, 0x9EE200A3, 0x9EE300A3):
            words.extend([0xD51B4424, op, 0x3C810443, 0xD53B4423, 0xF8008443])
    # A scaled conversion must go through the original helper.
    words.extend([0x9EC3E0A3, 0x9E660063, 0xF8008443, 0xF1000400])
    words.extend([0x54000001 | ((-len(words) & 0x7ffff) << 5), 0xD65F03C0])
    return struct.pack(f'<{len(words)}I', *words)


# SCVTF/UCVTF with ordinary signed and unsigned pixel-sized inputs.
INT_HALF_PROGRAM = struct.pack('<4I', 0x1EE20149, 0x1EE30169, 0x9EE20149, 0x9EE30169)*4 + bytes.fromhex(
    '000400f1 e1fdff54 c0035fd6')


def conversion_loop():
    # Capture the result as X5 and the FPSR separately for each W conversion.
    # Each row has the same 200-byte stride as the vector tests.
    words = [0xACC10420, 0x3CC10422]
    for mode in (0, 8, 16, 24, 4):  # nearest, up, down, zero, ties away
        for unsigned in (0, 1):
            words.extend([0xD51B4424, 0x92800005, 0x1E200005 | ((mode | unsigned) << 16),
                          0xD53B4423, 0xA8810C45])  # stp x5,x3,[x2],#16
    words.extend([0x1E27C003, 0x3C810443,  # FRINTI must still use the original FPCR
                  0x1E18E005, 0x9E6700A3, 0x3C810443,  # scaled FCVTZS, unchanged
                  0xD53B4423, 0xF8008443, 0xF1000400])
    words.extend([0x54000001 | ((-len(words) & 0x7ffff) << 5), 0xD65F03C0])
    return struct.pack(f'<{len(words)}I', *words)


CONVERT_PROGRAM = struct.pack('<4I', 0x1E300149, 0x1E380149, 0x1E200149, 0x1E390149)*4 + bytes.fromhex(
    '000400f1 e1fdff54 c0035fd6')


def flag_loop(start):
    # Use both zero and register comparisons and both conditional paths.
    # Read NZCV immediately and exercise the result with conditional selects.
    words = [0xD51B4424, 0xACC10420, 0x3CC10422]  # set FPSR, read q0..q2
    for step in range(12):
        cond = (start + step) & 15
        compare = (0x1E212000, 0x1E212010, 0x1E202008, 0x1E202018)[cond % 4]
        # FCCMP[E] s2, s1, #nzcv, cond. The false path sets literal flags
        # and must leave signaling inputs untouched.
        conditional = 0x1E210440 | (cond << 12) | (((cond ^ (start >> 3)) & 1) << 4) | (15 - cond)
        # MRS x3, NZCV / CSEL x5,x3,xzr,cond / STP x3,x5,[x2],#16
        words.extend([compare, conditional, 0xD53B4203, 0x9A9F0065 | (cond << 12), 0xA8811443])
    words.extend([0xD53B4423, 0xF8008443, 0xF1000400])
    words.extend([0x54000001 | ((-len(words) & 0x7ffff) << 5), 0xD65F03C0])
    return struct.pack(f'<{len(words)}I', *words)


def madd_pair(product=3, result=4, a=0, b=1, c=2, d=1, addend=None, sign=0):
    addend = product if addend is None else addend
    return [0x1E200800 | product | a << 5 | b << 16,
            0x1F000000 | result | c << 5 | d << 16 | addend << 10 | sign]


def madd_loop():
    # Record both destinations per pair. Include source/destination overlap,
    # an intervening read, an unrelated addend, a changed sign and a dependent
    # multiplier. The last pair overwrites an input to each instruction.
    pair = madd_pair()
    words = [0xD51B4424, 0xACC10420, 0x3CC10422]
    for ops in (pair, madd_pair(c=3), madd_pair(addend=0), madd_pair(sign=1 << 15),
                [pair[0], 0x1E204064, madd_pair(c=4)[1]]):
        words.extend([*ops, 0xAC811043])
    words.extend([*madd_pair(1, 2, 0, 1, 2, 0), 0xAC810841, 0xD53B4423, 0xF8008443, 0xF1000400])
    words.extend([0x54000001 | ((-len(words) & 0x7ffff) << 5), 0xD65F03C0])
    return struct.pack(f'<{len(words)}I', *words)


MADD_PROGRAM = struct.pack('<2I', *madd_pair(4, 5, 10, 9, 11, 9))*8 + bytes.fromhex(
    '000400f1 e1fdff54 c0035fd6')


def dot_word(rd, rn, rm, width, unsigned, index=None):
    opcode = 0x0e809400
    if index is not None:
        opcode = 0x0f80e000 | (index & 1) << 21 | (index >> 1) << 11
    return opcode | (width == 16) << 30 | unsigned << 29 | rm << 16 | rn << 5 | rd


def integer_flag_checks(u, a, digest):
    """Check signed overflow, unsigned carry, comparisons and dependent reads."""
    uc = u.Uc(u.UC_ARCH_ARM64, u.UC_MODE_ARM)
    uc.ctl_set_cpu_model(a.UC_CPU_ARM64_MAX)
    uc.mem_map(0x10000, 65536, 5)
    uc.mem_map(0x20000, 65536, 3)
    rng = random.Random(417)
    count = 0
    pc = 0x10000
    reg = a.UC_ARM64_REG_X0
    for sf in (0, 1):
        bits = 32 << sf
        sign = 1 << (bits-1)
        mask = 2*sign - 1
        edge = (0, 1, 2, mask, mask-1, sign, sign-1, sign+1, 0xFFFFFFFF, 1 << 32, (1 << 64)-1)
        data = [(i, j) for i in edge for j in edge]
        data += [(rng.getrandbits(64), rng.getrandbits(64)) for _ in range(128)]
        uc.mem_write(0x20000, b''.join(struct.pack('<QQ', *pair) for pair in data))
        for sub in (0, 1):
            prefix = (sf << 31) | (sub << 30)
            forms = [(0x31000000 | imm << 10, lambda x, y, k=imm: k) for imm in (0, 1, 4095)]
            forms.extend([(0x317FFC00, lambda x, y: 4095 << 12),
                          (0x2B010000, lambda x, y: y), (0x2B000000, lambda x, y: x),
                          (0x2B011400, lambda x, y: y << 5),
                          (0x2B210000, lambda x, y: y & 255),
                          (0x2B21C800, lambda x, y: (((y & 0xFFFFFFFF) ^ (1 << 31)) - (1 << 31)) << 2)])
            for insn, rhs in forms:
                for rd in (0, 1, 2, 31):
                    # LDP x0,x1,[x12],#16 / ADDS or SUBS / MRS x3,NZCV
                    # ADC x4,xzr,xzr and CSINC x5,xzr,xzr,vc consume C and V.
                    # Store the result, flags and both consumers before looping.
                    words = [0xA8C10580, prefix | insn | rd, 0xD53B4203, 0x9A1F03E4,
                             0x9A9F77E5, 0xA8810DA0 | rd, 0xA88115A4, 0xF10005CE,
                             0x54FFFF01, 0xD65F03C0]
                    uc.mem_write(pc, struct.pack('<10I', *words))
                    uc.reg_write_batch([(reg+12, 0x20000), (reg+13, 0x24000), (reg+14, len(data)),
                                        (a.UC_ARM64_REG_LR, 0x1FFFC)])
                    uc.emu_start(pc, 0x1FFFC, count=12*len(data))
                    raw = uc.mem_read(0x24000, 32*len(data))
                    digest.update(raw)
                    for (x, y), row in zip(data, struct.iter_unpack('<4Q', raw), strict=True):
                        lhs, arg = x & mask, rhs(x, y) & mask
                        wide = lhs-arg if sub else lhs+arg
                        total = wide & mask
                        c = int(wide >= 0 if sub else wide > mask)
                        right = (arg ^ sign)-sign
                        value = (lhs ^ sign)-sign + (-right if sub else right)
                        v = int(not -sign <= value < sign)
                        flags = ((total >= sign) << 31) | ((total == 0) << 30) | (c << 29) | (v << 28)
                        expected = (total if rd != 31 else 0, flags, c, v)
                        if row != expected:
                            raise AssertionError((hex(words[1]), hex(x), hex(y), row, expected))
                        count += 1
                    pc += 64
    return count


def dot_checks(u, a, digest):
    """Integer oracle, including wraparound, high indexed lanes and aliases."""
    uc = u.Uc(u.UC_ARCH_ARM64, u.UC_MODE_ARM)
    uc.ctl_set_cpu_model(a.UC_CPU_ARM64_MAX)
    uc.mem_map(0x10000, 4096, 5)
    rng = random.Random(67)
    regs = [a.UC_ARM64_REG_Q0 + i for i in (31, 11, 3)]
    cases = [tuple(bytes([v])*16 for v in values) for values in (
        (255, 255, 255), (127, 128, 128), (0, 128, 127), (0, 255, 128), (128, 255, 255))]
    cases += [(bytes(range(16)), bytes(reversed(range(16))), bytes(range(240, 256)))]
    cases += [tuple(rng.randbytes(16) for _ in range(3)) for _ in range(20)]
    code, exercised = 0x10000, 0
    for width in (8, 16):
        for unsigned in (0, 1):
            unpack = '<16B' if unsigned else '<16b'
            for lane in (None, 0, 1, 2, 3):
                for n, m in ((1, 2), (1, 0), (0, 2), (1, 1), (0, 0)):
                    insn = dot_word(31, (31, 11)[n], (31, 11, 3)[m], width, unsigned, lane)
                    uc.mem_write(code, struct.pack('<I', insn))
                    for data in cases:
                        before = list(struct.unpack('<4I', data[0]))
                        left, right = struct.unpack(unpack, data[n]), struct.unpack(unpack, data[m])
                        for i in range(width//4):
                            j = i if lane is None else lane
                            total = sum(left[4*i+k]*right[4*j+k] for k in range(4))
                            before[i] = (before[i] + total) & 0xffffffff
                        result = struct.pack('<4I', *before)[:width].ljust(16, b'\0')
                        uc.reg_write_batch([(reg, int.from_bytes(value, 'little')) for reg, value in zip(regs, data)])
                        uc.reg_write(a.UC_ARM64_REG_FPSR, 0x8000011)
                        uc.emu_start(code, code+4)
                        actual = [uc.reg_read(reg).to_bytes(16, 'little') for reg in regs]
                        if actual != [result, *data[1:]] or uc.reg_read(a.UC_ARM64_REG_FPSR) != 0x8000011:
                            raise RuntimeError(f'bad ARM64 dot product {insn:#x}, case {exercised}')
                        digest.update(actual[0])
                        exercised += 1
                    code += 4
    return exercised


def widen_checks(u, a, digest):
    # Each 16-bit value and both byte lanes are converted with and without
    # destination aliasing. Verify all 128 bits against an integer oracle.
    words = [0x7d400023, 0x7e21d864, 0x7d400023, 0x5e21d863, 0xac811043,
             0x3d400023, 0x7e21d864, 0x3d400423, 0x5e21d863, 0xac811043,
             0x91000821, 0xf1000400]
    words.append(0x54000001 | ((-len(words) & 0x7ffff) << 5))
    uc = u.Uc(u.UC_ARCH_ARM64, u.UC_MODE_ARM)
    uc.ctl_set_cpu_model(a.UC_CPU_ARM64_MAX)
    uc.mem_map(0x10000, 0x1000, 5)
    uc.mem_map(0x20000, 0x20000, 1)
    uc.mem_map(0x100000, 0x400000, 3)
    uc.mem_write(0x10000, struct.pack(f'<{len(words)}I', *words))
    uc.mem_write(0x20000, struct.pack('<65536H', *range(65536)))
    expected = b''.join(struct.pack('<f12xf12xf12xf12x', i, i, i >> 8, i & 255) for i in range(65536))
    for mode in (0, 1 << 22, 2 << 22, 3 << 22):
        for initial in (0, 16):
            uc.reg_write(a.UC_ARM64_REG_FPCR, mode)
            uc.reg_write(a.UC_ARM64_REG_FPSR, initial)
            uc.reg_write(a.UC_ARM64_REG_X0, 65536)
            uc.reg_write(a.UC_ARM64_REG_X1, 0x20000)
            uc.reg_write(a.UC_ARM64_REG_X2, 0x100000)
            uc.emu_start(0x10000, 0x10000+len(words)*4)
            if (uc.reg_read(a.UC_ARM64_REG_X2) != 0x500000 or uc.reg_read(a.UC_ARM64_REG_FPSR) != initial
                    or uc.mem_read(0x100000, len(expected)) != expected):
                raise RuntimeError('narrow load conversion mismatch')
    digest.update(expected)
    # Let a debugger change the loaded value before UCVTF. The replacement
    # can exceed INT32_MAX and must be converted as an unsigned word.
    def override(engine, pc, size, data):
        if engine.reg_read(a.UC_ARM64_REG_Q3) != 65535:
            raise RuntimeError('load hidden from observer')
        engine.reg_write(a.UC_ARM64_REG_Q3, 0xffffffff)

    for mode in ('count', 'end', 'hook', 'page', 'alias', 'fault'):
        test = u.Uc(u.UC_ARCH_ARM64, u.UC_MODE_ARM)
        test.ctl_set_cpu_model(a.UC_CPU_ARM64_MAX)
        test.mem_map(0x10000, 0x2000, 5)
        addr = 0x10ffc if mode == 'page' else 0x10000
        ops = [0x7c402423, 0x7e21d864]
        if mode == 'alias':
            ops.insert(1, 0xbd400023)
        test.mem_write(addr, struct.pack(f'<{len(ops)}I', *ops))
        test.reg_write(a.UC_ARM64_REG_X1, 0x20000)
        if mode == 'fault':
            try:
                test.emu_start(addr, addr+8)
            except u.UcError as exc:
                if exc.errno != u.UC_ERR_READ_UNMAPPED:
                    raise
            else:
                raise RuntimeError('narrow load did not fault')
            if (test.reg_read(a.UC_ARM64_REG_PC) != addr or test.reg_read(a.UC_ARM64_REG_X1) != 0x20000
                    or test.reg_read(a.UC_ARM64_REG_Q4)):
                raise RuntimeError('narrow load failed imprecisely')
        test.mem_map(0x20000, 0x1000, 1)
        test.mem_write(0x20000, bytes([255])*6)
        if mode == 'hook':
            test.hook_add(u.UC_HOOK_CODE, override, begin=addr+4, end=addr+4)
        if mode in ('count', 'end'):
            test.emu_start(addr, addr+(8 if mode == 'count' else 4), count=int(mode == 'count'))
            override(test, addr+4, 4, None)
            test.emu_start(addr+4, addr+8)
        else:
            test.emu_start(addr, addr+4*len(ops))
        value = 65535 if mode in ('page', 'fault') else 2**32
        if (test.reg_read(a.UC_ARM64_REG_Q4) != int.from_bytes(struct.pack('<f', value), 'little')
                or test.reg_read(a.UC_ARM64_REG_X1) != 0x20002
                or test.reg_read(a.UC_ARM64_REG_FPSR) != (0 if value == 65535 else 16)):
            raise RuntimeError('conversion crossed an instruction boundary')
    return 65536*8


def madd_limits(u, a, digest):
    # Sample immediately inside and outside the finite fast path. Take a
    # second product of the opposite sign for cancellation in the FMA.
    uc = u.Uc(u.UC_ARCH_ARM64, u.UC_MODE_ARM)
    uc.ctl_set_cpu_model(a.UC_CPU_ARM64_MAX)
    uc.mem_map(0x10000, 0x1000, 5)
    uc.mem_write(0x10000, struct.pack('<2I', *madd_pair(4, 5, 0, 1, 2, 3)))
    edges = [0, 0x80000000, 0x2d7fffff, 0x2d800000, 0x2d800001,
             0x5d7fffff, 0x5d800000, 0x5d800001, 0xdd800000]
    for x in edges:
        for y in edges:
            for z in (x, x ^ 0x80000000, (x ^ 0x80000000) + 1):
                uc.reg_write(a.UC_ARM64_REG_FPSR, 16)
                for reg, value in enumerate((x, y, z, y)):
                    uc.reg_write(a.UC_ARM64_REG_Q0+reg, value)
                uc.emu_start(0x10000, 0x10008)
                for reg in (a.UC_ARM64_REG_Q4, a.UC_ARM64_REG_Q5, a.UC_ARM64_REG_FPSR):
                    digest.update(uc.reg_read(reg).to_bytes(16, 'little'))


def madd_boundaries(u, a, digest):
    for mode in ('stop', 'count', 'page', 'hook', 'normal'):
        uc = u.Uc(u.UC_ARCH_ARM64, u.UC_MODE_ARM)
        uc.ctl_set_cpu_model(a.UC_CPU_ARM64_MAX)
        uc.mem_map(0x10000, 0x2000, 5)
        base = 0x10ffc if mode == 'page' else 0x10000
        uc.mem_write(base, MADD_PROGRAM[:8])
        uc.reg_write(a.UC_ARM64_REG_FPSR, 16)
        for reg, x in ((9, 2.), (10, 3.), (11, 5.)):
            uc.reg_write(a.UC_ARM64_REG_Q0+reg, int.from_bytes(struct.pack('<4f', x, 1., 1., 1.), 'little'))

        def snapshot(step):
            expected = [(0, 0), (6, 0), (6, 16)][step]
            for reg, value in zip((4, 5), expected, strict=True):
                if uc.reg_read(a.UC_ARM64_REG_Q0+reg) != int.from_bytes(struct.pack('<f', value), 'little'):
                    raise RuntimeError('invalid scalar multiply-add instruction boundary')
            digest.update(bytes([step]))

        if mode == 'hook':
            uc.hook_add(u.UC_HOOK_CODE, lambda _, pc, size, data: snapshot((pc-base)//4))
        if mode in ('stop', 'count'):
            uc.emu_start(base, base+(4 if mode == 'stop' else 8), count=int(mode == 'count'))
            snapshot(1)
            uc.emu_start(base+4, base+8)
        else:
            uc.emu_start(base, base+8)
        snapshot(2)


def fp_loop():
    # FCMP/FCMPE (register and zero forms), followed by all four binary
    # and fused scalar arithmetic operations. Save every NZCV and Q result.
    words = [0xD51B4424, 0xACC10420, 0x3CC10422]  # msr fpsr,x4 / ldp q0,q1 / ldr q2
    for compare in (0x1E212000, 0x1E212010, 0x1E202008, 0x1E202018):
        words.extend([compare, 0xD53B4203, 0x9E670063, 0x3C810443])
    for operation in (0x1E212803, 0x1E213803, 0x1E210803, 0x1E211803,
                      0x1F010803, 0x1F018803, 0x1F210803, 0x1F218803):
        words.extend([operation, 0x3C810443])
    words.extend([0xD53B4423, 0xF8008443, 0xF1000400])
    words.extend([0x54000001 | ((-len(words) & 0x7ffff) << 5), 0xD65F03C0])
    return struct.pack(f'<{len(words)}I', *words)


# Repeated positive, negative and zero comparisons, and dependent arithmetic.
COMPARISONS = bytes.fromhex('40212b1e 50212b1e 4821201e 5821201e')*4 + bytes.fromhex(
    '000400f1 e1fdff54 c0035fd6')
FLOAT_MATH = bytes.fromhex('49092b1e 49250b1f 29392b1e 29292b1e')*4 + bytes.fromhex(
    '000400f1 e1fdff54 c0035fd6')


def timed_branch(u, a, inline):
    from slice_clock import SliceClock
    uc = u.Uc(u.UC_ARCH_ARM64, u.UC_MODE_ARM)
    uc.ctl_set_cpu_model(a.UC_CPU_ARM64_MAX)
    uc.mem_map(65536, 65536, 5)
    uc.mem_write(65536, bytes.fromhex('000400f1 e1ffff54 c0035fd6'))
    uc.reg_write(a.UC_ARM64_REG_LR, 73728)
    clock = SliceClock(uc, inline=inline)
    samples = []
    for count in (4097, 12000000, 12000000, 12000000):
        uc.reg_write(a.UC_ARM64_REG_X0, count)
        previous = clock.blocks
        start = time.perf_counter()
        clock.run(uc, 65536, 73728, 10_000_000)
        samples.append(time.perf_counter() - start)
        if (clock.blocks - previous != count + 1 or uc.reg_read(a.UC_ARM64_REG_X0)
                or uc.reg_read(a.UC_ARM64_REG_PC) != 73728):
            raise RuntimeError('timed loop produced unexpected state')
    return clock.inline, round(statistics.median(samples[1:]), 5)


def check_host(directory, helper):
    """Check accepted vector paths with both clean and sticky host flags."""
    import ctypes as ct
    os.environ['LIBUNICORN_PATH'] = str(directory.resolve(strict=True))
    sys.path.insert(0, str(ROOT/'pebble-lab/build/deps'))
    import unicorn as u
    from unicorn import arm64_const as a
    from unicorn.unicorn_py3.unicorn import uclib
    if not (directory/'unicorn.dll').samefile(uclib._name):
        raise RuntimeError('unexpected Unicorn engine')
    check = ct.CDLL(str(helper.resolve(strict=True))).host_fp_state
    check.argtypes = [ct.c_void_p, ct.c_void_p, ct.c_uint64, ct.c_uint64, ct.c_uint]
    check.restype = ct.c_int
    uc = u.Uc(u.UC_ARCH_ARM64, u.UC_MODE_ARM)
    uc.ctl_set_cpu_model(a.UC_CPU_ARM64_MAX)
    uc.mem_map(0x10000, 0x10000, 7)
    programs = [(0xd503201f,), (vector_add(3, 1, 2),), (square(4, 1),),
                tuple(indexed(reg, 1, 2, reg-3, reg % 2 == 0) for reg in range(3, 7)),
                (vector_add(3, 1, 2), square(4, 3)), norm2(3, 4, 1, 2), norm2(3, 4, 1, 2)[:3],
                (indexed(3, 1, 2, 0), indexed(4, 1, 2, 1, True))]
    programs.append(row_ops(1, 2, 1))
    programs.append(tuple(madd_pair(3, 4, 1, 2, 2, 1)))
    programs.append(tuple(madd_pair(3, 3, 1, 2, 1, 2)))
    programs.append((0x1E222020, 0x1E220430, 0x1E202028, 0x1E22042F))
    # Convert signed and unsigned W/X inputs with nonzero sticky host flags.
    programs.append((0x9280FFE5, 0x1EE200A3, 0x9EE200A3, 0xD2810005, 0x1EE300A3, 0x9EE300A3))
    uc.mem_write(0x1f000, b'\xff\xff')
    uc.reg_write(a.UC_ARM64_REG_X1, 0x1f000)
    programs.append((0x7d400023, 0x7e21d864, 0x3d400023, 0x5e21d863))
    int_simd = len(programs)
    programs.append((0x5E21D823, 0x7E21D844, 0x4E21D825, 0x6E21D846))
    # Prime the separate half-precision exception state with an inexact
    # multiplication before testing both a normal and a tiny product.
    first_half = len(programs)
    for lane in (None, 1, 3):
        programs.append((half_mul(5, 1, 1), half_mul(3, 1, 2, lane), half_add(4, 3, 1)))
    count = 0
    for i, ops in enumerate(programs):
        pc = 0x10000 + i*256
        end = pc + len(ops)*4
        uc.mem_write(pc, struct.pack(f'<{len(ops)}I', *ops))
        uc.emu_start(pc, end)  # Warm the translation cache first.
        for values in ((1.123456, 0.0023, -2.34, 0.), (-0., 0., 1.1, -1.), (1., 2.**-40, 1., 2.)):
            for flags in range(64):
                for index, data in enumerate((values, values[::-1], [0.]*4, [-0.]*4), 1):
                    raw = struct.pack('<4f', *data)
                    if i == int_simd:
                        raw = struct.pack('<4i', -2**24 if index == 1 else 1, 2**24, 0, int(values[0]))
                    elif i >= first_half:
                        raw = struct.pack('<8e', *([0.1123, 0.1234, -0.254, 0.125]*2 if index == 1 else
                                                  [1., values[0], 2., 2.**-20]*2))
                    uc.reg_write(a.UC_ARM64_REG_Q0 + index, int.from_bytes(raw, 'little'))
                uc.reg_write(a.UC_ARM64_REG_FPSR, 16)
                result = check(uclib.uc_emu_start, uc._uch, pc, end, flags)
                if result != (0x1f80 | flags) or uc.reg_read(a.UC_ARM64_REG_PC) != end:
                    raise RuntimeError(f'host FP state changed in program {i} for flags {flags}')
                count += 1
    print('PASS', count, 'host FP status checks')


def exercise():
    sys.path.insert(0, str(ROOT/'pebble-lab/build/deps'))
    sys.path.insert(0, str(ROOT/'pebble-lab/darwin'))
    import unicorn as u
    from unicorn import arm64_const as a
    from unicorn.unicorn_py3.unicorn import uclib
    dll = Path(uclib._name).resolve()
    selected = Path(os.environ['LIBUNICORN_PATH']) if 'LIBUNICORN_PATH' in os.environ else Path(u.__file__).parent/'lib'
    if u.__version__ != '2.1.4' or not (selected/'unicorn.dll').samefile(dll):
        raise RuntimeError('unexpected Unicorn engine')
    uc = u.Uc(u.UC_ARCH_ARM64, u.UC_MODE_ARM)
    uc.ctl_set_cpu_model(a.UC_CPU_ARM64_MAX)
    uc.mem_map(65536, 65536, 5)
    uc.mem_write(65536, PROGRAM)
    uc.mem_write(0x16000, FULL_PROGRAM)
    uc.mem_write(0x17000, PAIR_PROGRAM)
    uc.mem_write(0x1b000, SCALAR_PROGRAM)
    uc.mem_write(0x1c000, fp_loop())
    uc.mem_write(0x1d000, COMPARISONS)
    uc.mem_write(0x1e000, FLOAT_MATH)
    uc.mem_write(0x1f000, ORDER_PROGRAM)
    uc.reg_write(a.UC_ARM64_REG_LR, 73728)
    digest = hashlib.sha256()
    for program in (DUAL, DISTANCE, HALF_PAIR):
        instruction_boundaries(u, a, digest, program)
    norm_boundaries(u, a, digest)
    madd_boundaries(u, a, digest)
    madd_limits(u, a, digest)
    dot_rows = dot_checks(u, a, digest)
    integer_rows = integer_flag_checks(u, a, digest)
    widen_rows = widen_checks(u, a, digest)
    row_boundaries(u, a, digest)
    half_edges(uc, a, digest)
    rng = random.Random(1771)

    def sample(mode, status, half, single, n=1, entry=65536):
        uc.reg_write(a.UC_ARM64_REG_FPCR, mode)
        uc.reg_write(a.UC_ARM64_REG_FPSR, status)
        for i, value in enumerate(half + single):
            uc.reg_write(a.UC_ARM64_REG_Q0 + (i if i < 3 else i+6), int.from_bytes(value, 'little'))
        uc.reg_write(a.UC_ARM64_REG_X0, n)
        start = time.perf_counter()
        uc.emu_start(entry, 73728)
        elapsed = time.perf_counter() - start
        if uc.reg_read(a.UC_ARM64_REG_X0) or uc.reg_read(a.UC_ARM64_REG_PC) != 73728:
            raise RuntimeError('loop did not complete')
        for index in (4, 5, 6, 9):
            digest.update(uc.reg_read(a.UC_ARM64_REG_Q0 + index).to_bytes(16, 'little'))
        digest.update(struct.pack('<II', uc.reg_read(a.UC_ARM64_REG_FPSR), uc.reg_read(a.UC_ARM64_REG_FPCR)))
        return elapsed

    special = [0, 0x8000, 1, 0x3ff, 0x400, 0x7bff, 0xfc00, 0x7c00, 0x7c01, 0x7e00, 0x3c00]
    for mode in (0, 1 << 19, 1 << 22, 2 << 22, 3 << 22, 1 << 24, 1 << 25):
        for status in (0, 16):
            for i in range(64):
                h = [struct.pack('<8H', *rng.choices(special, k=8)) if i % 4 == 0
                     else rng.randbytes(16) for _ in range(3)]
                sample(mode, status, h, [rng.randbytes(16) for _ in range(3)])
    h = [struct.pack('<8e', *[0.084*(i+1) for i in range(8)])]*3
    f = [struct.pack('<4f', *[0.0002*(j*4+i) for j in range(4)]) for i in (9, 10, 11)]
    seconds = sample(0, 16, h, f, 100000)
    full_seconds = sample(0, 16, h, f, 100000, 0x16000)
    pair_seconds = sample(0, 16, h, f, 100000, 0x17000)
    scalar_seconds = sample(0, 16, h, f, 100000, 0x1b000)
    compare_seconds = sample(0, 16, h, f, 1000000, 0x1d000)
    arithmetic_seconds = sample(0, 16, h, f, 1000000, 0x1e000)
    order_seconds = sample(0, 0, h, f, 1000000, 0x1f000)
    uc.mem_write(0x11280, adjacent_loop())
    uc.mem_write(0x12500, quartet_loop())
    uc.mem_write(0x12a00, row_loop())
    uc.mem_write(0x12c00, flag_loop(0))
    uc.mem_write(0x12e00, flag_loop(8))
    timed_rows = row_ops(1, 2, 0)
    uc.mem_write(0x12b00, struct.pack('<16I', *(timed_rows*2)) + bytes.fromhex('000400f1 e1fdff54 c0035fd6'))
    for reg in range(4, 12):
        uc.reg_write(a.UC_ARM64_REG_Q0+reg, 0)
    row_seconds = sample(0, 16, f, [bytes(16)]*3, 200000, 0x12b00)
    uc.mem_write(0x11380, DUAL_PROGRAM)
    dual_seconds = sample(0, 16, h, f, 1000000, 0x11380)
    for register in (4, 5, 6):
        uc.reg_write(a.UC_ARM64_REG_Q0+register, 0)
    zeros = [bytes(16), struct.pack('<4f', 0.125, 0., -0., -0.0625),
             struct.pack('<4f', 0., -0., 0.25, -0.5)]
    zero_seconds = sample(0, 16, h, zeros, 1000000, 0x11380)
    uc.mem_write(0x11480, ROUND_LOOP)
    uc.mem_write(0x11680, EXACT_LOOP)
    uc.mem_write(0x11580, ROUND_PROGRAM)
    round_seconds = sample(0, 0, h, f, 1000000, 0x11580)
    uc.mem_write(0x11800, conversion_loop())
    uc.mem_write(0x11a00, CONVERT_PROGRAM)
    conversion_seconds = sample(0, 16, h, f, 1000000, 0x11a00)
    uc.mem_write(0x11b00, distance_loop())
    uc.mem_write(0x11c00, pairs(distance_loop()))
    uc.mem_write(0x11d00, DISTANCE_PROGRAM)
    distance_seconds = sample(0, 16, h, f, 1000000, 0x11d00)
    uc.mem_write(0x11e00, norm_loop())
    uc.mem_write(0x11f00, NORM_PROGRAM)
    norm_seconds = sample(0, 16, h, f, 1000000, 0x11f00)
    uc.mem_write(0x12100, HALF_PROGRAM)
    half_pair_seconds = sample(0, 16, h, f, 400000, 0x12100)
    uc.mem_write(0x12200, half_pairs(0))
    uc.mem_write(0x12300, half_pairs(4))
    uc.mem_write(0x12800, half_conversion_loop())
    uc.mem_write(0x12900, INT_HALF_PROGRAM)
    uc.reg_write(a.UC_ARM64_REG_X10, -2048 & 0xffffffffffffffff)
    uc.reg_write(a.UC_ARM64_REG_X11, 255)
    half_conversion = sample(0, 0, h, f, 400000, 0x12900)
    uc.mem_write(0x13200, madd_loop())
    uc.mem_write(0x13300, MADD_PROGRAM)
    madd_seconds = sample(0, 16, h, f, 1000000, 0x13300)
    uc.mem_write(0x12600, INT_SIMD_LOOP)
    uc.mem_write(0x12700, INT_SIMD_PROGRAM)
    small = [bytes(16), struct.pack('<4i', -12, 1, 16384, -2**24),
             struct.pack('<4I', 320, 17, 0, 2**24)]
    simd_conversion = sample(0, 0, h, small, 400000, 0x12700)
    uc.mem_write(0x11080, ORDER_LOOP)
    uc.mem_write(0x11180, pairs(ORDER_LOOP))
    uc.mem_write(0x11000, HALF_LOOP)
    uc.mem_write(0x13000, SINGLE_LOOP)
    uc.mem_write(0x14000, FULL_LOOP)
    uc.mem_write(0x15000, INDEX_LOOP)
    uc.mem_write(0x18000, PAIR_FULL)
    uc.mem_write(0x19000, PAIR_INDEX)
    uc.mem_write(0x1a000, SCALAR)
    uc.mem_map(0x20000, 0x80000, 3)
    uc.mem_map(0x100000, 0x200000, 3)
    # Cover all 65,536 bit patterns with boundary and random partners.
    # Also use long finite runs that do not quickly saturate FPSR flags.
    vectors = 8192
    rows = widen_rows
    nonfinite = [0, 0x80000000, 1, 0x7fffff, 0x800000, 0x7f7fffff, 0xff800000, 0x7f800000,
                 0x7f800001, 0x7fc00000, 0x3f800000]
    finite = [0., -0., 1., -1., 2.**-126, -2.**-126, 2.**-100, 2.**-25,
              1.-2.**-24, 1.+2.**-23, 2.**100, 2.**127]
    for variant in range(13):
        data = bytearray()
        for i in range(vectors):
            if variant == 0:
                data.extend(struct.pack('<8H', *range(8*i, 8*i+8)) + rng.randbytes(32))
            elif variant == 1:
                data.extend(struct.pack('<8H', *range(8*i, 8*i+8)))
                data.extend(struct.pack('<16H', *rng.choices(special, k=16)))
            elif variant == 2:
                data.extend(struct.pack('<24e', *(rng.uniform(-8, 8) for _ in range(24))))
            elif variant == 3:
                data.extend(struct.pack('<24H', *(rng.randrange(0x780) for _ in range(24))))
            elif variant == 4:
                data.extend(rng.randbytes(48))
            elif variant == 5:
                data.extend(struct.pack('<12I', *rng.choices(nonfinite, k=12)))
            elif variant == 6:
                data.extend(struct.pack('<12f', *(rng.uniform(-8, 8) for _ in range(12))))
            elif variant == 7:
                # Exact cancellation, signed zero, overflow and tiny products
                # from normal inputs, including rounding to min-normal.
                data.extend(struct.pack('<12f', *rng.choices(finite, k=12)))
            elif variant == 12:
                # Exhaust the exact small range and exercise the first inexact
                # values of both signs. Distinguish W and X using high bits.
                x = i - 4096
                edges = [0, 1, 2048, 2049, 65504, 65520, 2**31, 2**32, 2**63, 2**64-1]
                y = rng.choice(edges) + rng.randint(-3, 3) if i % 2 else rng.getrandbits(64)
                data.extend(struct.pack('<q24xQ8x', x, y & 0xffffffffffffffff))
            elif variant == 11:
                # Exact small integers, rounding boundaries on both sides
                # of 2**24, and the full signed and unsigned domains.
                bounds = [0, 1, -1, 2**24, -2**24, 2**31, 2**32-1]
                if len(data) < 48*vectors//3:
                    values = [rng.randrange(2**24+1) for _ in range(12)]
                else:
                    values = [(rng.choice(bounds) + rng.randint(-4, 4)) & 0xffffffff
                              if rng.randrange(2) else rng.getrandbits(32) for _ in range(12)]
                data.extend(struct.pack('<12I', *values))
            elif variant == 10:
                # Integer limits and their neighbors, tiny positive and
                # negative fractions, and all normal exponent bands.
                bits = rng.choice([0x00800000, 0x3e800000, 0x3f000000, 0x4b000000,
                                   0x4b800000, 0x4f000000, 0x4f800000, rng.randint(1, 0x7f7fffff)])
                bits = (bits + rng.choice([-1, 0, 1])) | rng.choice([0, 0x80000000])
                data.extend(struct.pack('<I44x', bits))
            elif variant == 9:
                # Equal distance to either integer, plus the immediate
                # binary32 neighbors, even/odd significands and signed zero.
                mid = rng.choice([0.5, 1.5, 2.5, 3.5, 127.5, 128.5, 32767.5, 2.**22+.5, 2.**23-.5])
                bits = struct.unpack('<I', struct.pack('<f', rng.choice((mid, -mid))))[0]
                data.extend(struct.pack('<I12xI12xI12x', bits, bits-1, bits+1))
            else:
                # Independent unsigned and signed boundaries, with unmasked
                # high bits to check the 64-bit forms.
                integer = rng.choice([0, 1, -1, 2**24-1, 2**24, 2**24+1, -(2**24),
                                      -2**24-1, 2**31-1, -2**31, -2**63, 2**63-1,
                                      rng.randint(-2**24, 2**24)])
                val = rng.choice([0., -0., .001, -.001, -5.75, 8.25, 2.**-126,
                                  16777215., -16777216., rng.uniform(-1e6, 1e6)])
                data.extend(struct.pack('<f12xf12xq8x', val, rng.choice([val, -val, 0., -0.]), integer))
        uc.mem_write(0x20000, bytes(data))
        for mode in (0, 1 << (19 if variant < 4 else 24), 1 << 22, 2 << 22, 3 << 22, 1 << 25):
            uc.reg_write(a.UC_ARM64_REG_FPCR, mode)
            loops = [(0x11000, 0)] + [(addr, flags) for addr in (0x12200, 0x12300)
                                      for flags in (0, 16, 24)] if variant < 4 else [(0x13000, 0)] + [
                (address, flags) for address in (0x14000, 0x15000, 0x18000, 0x19000) for flags in (0, 16)]
            if variant >= 4:
                loops = ([] if variant == 8 else loops) + [
                    (addr, flags) for addr in (0x1a000, 0x1c000, 0x11080, 0x11180, 0x11280, 0x12500,
                                               0x11480, 0x11680)
                    for flags in (0, 16)]
            if variant == 9:
                loops = [(addr, flags) for addr in (0x11480, 0x11680) for flags in (0, 16)]
            if variant == 10:
                loops = []
            if variant >= 4:
                loops.extend((0x11800, flags) for flags in (0, 16))
            if variant == 11:
                loops = [(0x12600, flags) for flags in (0, 16)]
            if variant == 12:
                loops = [(0x12800, flags) for flags in (0, 16)]
            if 4 <= variant <= 8:
                loops.extend((addr, flags) for addr in (0x11b00, 0x11c00, 0x11e00, 0x12a00, 0x12c00, 0x12e00, 0x13200)
                             for flags in (0, 16))
            for entry, status in loops:
                uc.reg_write(a.UC_ARM64_REG_FPSR, 0)
                uc.reg_write(a.UC_ARM64_REG_X0, vectors)
                uc.reg_write(a.UC_ARM64_REG_X1, 0x20000)
                uc.reg_write(a.UC_ARM64_REG_X2, 0x100000)
                uc.reg_write(a.UC_ARM64_REG_X4, status)
                uc.emu_start(entry, 73728)
                if uc.reg_read(a.UC_ARM64_REG_X2) != 0x100000 + 200*vectors:
                    raise RuntimeError('arithmetic loop did not complete')
                digest.update(uc.mem_read(0x100000, 200*vectors))
                rows += vectors
    with dll.open('rb') as binary:
        engine = hashlib.file_digest(binary, 'sha256').hexdigest()
    inline, branch = timed_branch(u, a, True)
    if inline != hasattr(uclib, 'congeal_slice_v1'):
        raise RuntimeError('clock registration failed')
    fallback = timed_branch(u, a, False)[1] if inline else branch
    print(json.dumps(dict(samples=910+256+rows+dot_rows+integer_rows, sha256=digest.hexdigest(), seconds=round(seconds, 4),
                          halfPairSeconds=round(half_pair_seconds, 4),
                          normSeconds=round(norm_seconds, 4),
                          maddSeconds=round(madd_seconds, 4),
                          zeroSeconds=round(zero_seconds, 4),
                          distanceSeconds=round(distance_seconds, 4),
                          conversionSeconds=round(conversion_seconds, 4),
                          simdConversionSeconds=round(simd_conversion, 4),
                          halfConversionSeconds=round(half_conversion, 4),
                          roundSeconds=round(round_seconds, 4),
                          dualSeconds=round(dual_seconds, 4), rowSeconds=round(row_seconds, 4),
                          orderSeconds=round(order_seconds, 4),
                          inlineClock=inline, branchSeconds=branch, callbackSeconds=fallback,
                          compareSeconds=round(compare_seconds, 4), arithmeticSeconds=round(arithmetic_seconds, 4),
                          scalarSeconds=round(scalar_seconds, 4),
                          fullSeconds=round(full_seconds, 4), pairSeconds=round(pair_seconds, 4), engine=engine)))


def compare(path):
    def run(directory):
        env = os.environ.copy()
        env.pop('LIBUNICORN_PATH', None)
        if directory:
            env['LIBUNICORN_PATH'] = str(directory.resolve(strict=True))
        out = subprocess.run([sys.executable, '-I', '-B', __file__, '--exercise'], capture_output=True,
                             cwd=ROOT, env=env, timeout=360)
        if out.returncode:
            raise SystemExit('FAIL engine could not execute the vector test')
        return json.loads(out.stdout)

    ref, local = run(None), run(path)
    if ref['engine'] == local['engine'] or local['sha256'] != ref['sha256'] or local['samples'] != ref['samples']:
        raise SystemExit('FAIL expected two distinct builds with matching registers and FP state')
    print(f'PASS {ref["samples"]} arithmetic tests, {ref["sha256"]}')
    print(f'ARM64 vector loop seconds, wheel {ref["seconds"]}, local {local["seconds"]}')
    print(f'ARM64 FP16 multiply then add, wheel {ref["halfPairSeconds"]}, local {local["halfPairSeconds"]}')
    print(f'ARM64 FP32 loop seconds, wheel {ref["fullSeconds"]}, local {local["fullSeconds"]}')
    print(f'ARM64 FP32 pair loop seconds, wheel {ref["pairSeconds"]}, local {local["pairSeconds"]}')
    print(f'ARM64 scalar loop seconds, wheel {ref["scalarSeconds"]}, local {local["scalarSeconds"]}')
    print(f'ARM64 FCMP loop seconds, wheel {ref["compareSeconds"]}, local {local["compareSeconds"]}')
    print(f'ARM64 FP math seconds, wheel {ref["arithmeticSeconds"]}, local {local["arithmeticSeconds"]}')
    print(f'ARM64 vector comparisons and extrema, wheel {ref["orderSeconds"]}, local {local["orderSeconds"]}')
    print(f'ARM64 adjacent indexed FMLA, wheel {ref["dualSeconds"]}, local {local["dualSeconds"]}')
    print(f'ARM64 paired rows, wheel {ref["rowSeconds"]}, local {local["rowSeconds"]}')
    print(f'ARM64 indexed FMLA with zeros, wheel {ref["zeroSeconds"]}, local {local["zeroSeconds"]}')
    print(f'ARM64 scalar FRINT, wheel {ref["roundSeconds"]}, local {local["roundSeconds"]}')
    print(f'ARM64 scalar FCVT, wheel {ref["conversionSeconds"]}, local {local["conversionSeconds"]}')
    print(f'ARM64 SIMD SCVTF/UCVTF, wheel {ref["simdConversionSeconds"]}, local {local["simdConversionSeconds"]}')
    print(f'ARM64 integer to FP16, wheel {ref["halfConversionSeconds"]}, local {local["halfConversionSeconds"]}')
    print(f'ARM64 squared vectors, wheel {ref["distanceSeconds"]}, local {local["distanceSeconds"]}')
    print(f'ARM64 squared lengths, wheel {ref["normSeconds"]}, local {local["normSeconds"]}')
    print(f'ARM64 FMUL/FMADD, wheel {ref["maddSeconds"]}, local {local["maddSeconds"]}')
    print(f'ARM64 branch loop seconds, wheel {ref["branchSeconds"]}, local callback {local["callbackSeconds"]}, '
          f'local selected {local["branchSeconds"]}, inline={local["inlineClock"]}')


if __name__ == '__main__':
    if len(sys.argv) == 4 and sys.argv[1] == '--check-host':
        check_host(Path(sys.argv[2]), Path(sys.argv[3]))
    elif sys.argv[1:] == ['--exercise']:
        exercise()
    elif len(sys.argv) == 2:
        compare(Path(sys.argv[1]))
    else:
        raise SystemExit('supply a directory containing the alternative Unicorn DLL')
