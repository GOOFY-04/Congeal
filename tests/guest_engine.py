"""Compare two Unicorn 2.1.4 engines in separate processes using synthetic AArch64 math."""
import hashlib
import json
import os
from pathlib import Path
import random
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


def exercise():
    sys.path.insert(0, str(ROOT/'pebble-lab/build/deps'))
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
    uc.reg_write(a.UC_ARM64_REG_LR, 73728)
    digest = hashlib.sha256()
    rng = random.Random(1771)

    def sample(mode, status, half, single, n=1):
        uc.reg_write(a.UC_ARM64_REG_FPCR, mode)
        uc.reg_write(a.UC_ARM64_REG_FPSR, status)
        for i, value in enumerate(half + single):
            uc.reg_write(a.UC_ARM64_REG_Q0 + (i if i < 3 else i+6), int.from_bytes(value, 'little'))
        uc.reg_write(a.UC_ARM64_REG_X0, n)
        start = time.perf_counter()
        uc.emu_start(65536, 73728)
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
    uc.mem_write(0x11000, HALF_LOOP)
    uc.mem_write(0x13000, SINGLE_LOOP)
    uc.mem_map(0x20000, 0x80000, 3)
    uc.mem_map(0x100000, 0x200000, 3)
    # Cover all 65,536 bit patterns with boundary and random partners.
    # Also use long finite runs that do not quickly saturate FPSR flags.
    vectors = 8192
    rows = 0
    nonfinite = [0, 0x80000000, 1, 0x7fffff, 0x800000, 0x7f7fffff, 0xff800000, 0x7f800000,
                 0x7f800001, 0x7fc00000, 0x3f800000]
    for variant in range(7):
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
            else:
                data.extend(struct.pack('<12f', *(rng.uniform(-8, 8) for _ in range(12))))
        uc.mem_write(0x20000, bytes(data))
        for mode in (0, 1 << (19 if variant < 4 else 24), 1 << 22, 2 << 22, 3 << 22, 1 << 25):
            uc.reg_write(a.UC_ARM64_REG_FPCR, mode)
            uc.reg_write(a.UC_ARM64_REG_FPSR, 0)
            uc.reg_write(a.UC_ARM64_REG_X0, vectors)
            uc.reg_write(a.UC_ARM64_REG_X1, 0x20000)
            uc.reg_write(a.UC_ARM64_REG_X2, 0x100000)
            uc.emu_start(0x11000 if variant < 4 else 0x13000, 73728)
            if uc.reg_read(a.UC_ARM64_REG_X2) != 0x100000 + 200*vectors:
                raise RuntimeError('indexed loop did not complete')
            digest.update(uc.mem_read(0x100000, 200*vectors))
            rows += vectors
    with dll.open('rb') as binary:
        engine = hashlib.file_digest(binary, 'sha256').hexdigest()
    print(json.dumps(dict(samples=897+rows, sha256=digest.hexdigest(), seconds=round(seconds, 4), engine=engine)))


def compare(path):
    def run(directory):
        env = os.environ.copy()
        env.pop('LIBUNICORN_PATH', None)
        if directory:
            env['LIBUNICORN_PATH'] = str(directory.resolve(strict=True))
        out = subprocess.run([sys.executable, '-I', '-B', __file__, '--exercise'], capture_output=True,
                             cwd=ROOT, env=env, timeout=120)
        if out.returncode:
            raise SystemExit('FAIL engine could not execute the vector test')
        return json.loads(out.stdout)

    ref, local = run(None), run(path)
    if ref['engine'] == local['engine'] or local['sha256'] != ref['sha256'] or local['samples'] != ref['samples']:
        raise SystemExit('FAIL expected two distinct builds with matching vector registers and FP state')
    print(f'PASS {ref["samples"]} vector tests, {ref["sha256"]}')
    print(f'ARM64 vector loop seconds, wheel {ref["seconds"]}, local {local["seconds"]}')


if __name__ == '__main__':
    if sys.argv[1:] == ['--exercise']:
        exercise()
    elif len(sys.argv) == 2:
        compare(Path(sys.argv[1]))
    else:
        raise SystemExit('supply a directory containing the alternative Unicorn DLL')
