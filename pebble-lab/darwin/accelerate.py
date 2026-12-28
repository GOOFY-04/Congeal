"""Bounded float32 Accelerate operations on copied guest data."""
import struct

from image import require

BINARY = {'vDSP_vadd', 'vDSP_vsub', 'vDSP_vmul', 'vDSP_vdiv'}
REDUCE = {'vDSP_sve', 'vDSP_measqv', 'vDSP_maxv'}
SGEMM = 'cblas_sgemm$NEWLAPACK$ILP64'
FUNCTIONS = BINARY | REDUCE | {'vDSP_vsmul', 'vDSP_vsadd', 'vDSP_vsmsa', SGEMM}


def sgemm(vm, order, trans_a, trans_b, m, n, k, a, lda):
    """Accelerate's 64-bit BLAS ABI on Darwin arm64, using copied guest buffers."""
    import numpy as np
    from unicorn.arm64_const import UC_ARM64_REG_S0 as S0, UC_ARM64_REG_SP as SP

    # The two float arguments use S0 and S1. The first eight integer arguments
    # use X0 through X7 and the four remaining integers occupy the caller stack.
    uc = vm.uc
    b, ldb, c, ldc = struct.unpack('<4Q', uc.mem_read(uc.reg_read(SP), 32))
    alpha, beta = struct.unpack('<2f', struct.pack('<2I', uc.reg_read(S0), uc.reg_read(S0+1)))
    order, trans_a, trans_b = (v & 0xffffffff for v in (order, trans_a, trans_b))
    require(order in (101, 102) and trans_a in (111, 112, 113) and trans_b in (111, 112, 113),
            'invalid SGEMM layout')
    require(0 <= min(m, n, k) and max(m, n, k) <= 1 << 18
            and m*n <= 1 << 23 and m*n*k <= 1 << 33, 'invalid SGEMM dimensions')
    column = order == 102

    def layout(rows, cols, ld, transpose=False):
        swap = column != transpose
        if swap:
            rows, cols = cols, rows
        require(max(1, cols) <= ld < 1 << 63, 'invalid SGEMM leading dimension')
        return rows, cols, ld, swap

    def span(address, spec):
        rows, cols, ld, _ = spec
        size = ((rows-1)*ld+cols)*4
        require(0 < size <= 256 << 20 and 0 < address <= (1 << 64)-size, 'invalid SGEMM span')
        return size

    def matrix(address, spec):
        rows, cols, ld, swap = spec
        buf = uc.mem_read(address, span(address, spec))
        raw = np.ndarray((rows, cols), dtype='<f4', buffer=buf, strides=(ld*4 if rows > 1 else 4, 4))
        return raw.T if swap else raw

    left = layout(m, k, lda, trans_a != 111)
    right = layout(k, n, ldb, trans_b != 111)
    out = layout(m, n, ldc)
    product = k != 0 and alpha != 0
    if not m or not n or (not product and beta == 1):
        return
    span(c, out)
    result = matrix(a, left) @ matrix(b, right) if product else np.zeros((m, n), dtype='<f4')
    if product and alpha != 1:
        result *= np.float32(alpha)
    if beta != 0:
        result += np.float32(beta)*matrix(c, out)
    if column:
        result = result.T
    if ldc == result.shape[1]:
        uc.mem_write(c, result.tobytes())
    else:
        for i, row in enumerate(result):
            uc.mem_write(c + i*ldc*4, row.tobytes())


def span(address, stride, count):
    if stride >= 1 << 63:
        stride -= 1 << 64
    require(0 < count <= 1 << 22 and stride != 0, 'invalid vDSP vector length or stride')
    end = address + (count-1)*stride*4
    start, size = min(address, end), abs(address-end)+4
    require(0 < start and start+size <= 1 << 64 and size <= 32 << 20, 'invalid vDSP range')
    return start, size, stride if count > 1 else 1


def call(vm, name, a, b, c, d, e, f, g, h):
    import numpy as np

    def vector(address, step, n):
        start, size, stride = span(address, step, n)
        return np.frombuffer(vm.uc.mem_read(start, size), dtype='<f4')[::stride]

    def scalar(p):
        return vector(p, 1, 1)[0]

    def write(address, step, n, values):
        start, size, stride = span(address, step, n)
        if abs(stride) == 1:
            vm.uc.mem_write(start, np.asarray(values, dtype='<f4')[::stride].tobytes())
        else:
            # Leave every non-destination element alone, including padding.
            for i, value in enumerate(values):
                vm.uc.mem_write(address+i*stride*4, value.tobytes())

    with np.errstate(all='ignore'):
        if name == SGEMM:
            sgemm(vm, a, b, c, d, e, f, g, h)
        elif name in REDUCE:
            x = vector(a, b, d)
            if name == 'vDSP_maxv':
                result = x.max()
            elif name == 'vDSP_sve':
                result = x.sum(dtype=np.float32)
            else:
                result = np.mean(x*x, dtype=np.float32)
            write(c, 1, 1, [result])
        elif name in BINARY:
            x, y = vector(a, b, g), vector(c, d, g)
            # The C vDSP subtraction and division functions take B before A.
            op = {'vDSP_vadd': np.add, 'vDSP_vmul': np.multiply,
                  'vDSP_vsub': np.subtract, 'vDSP_vdiv': np.divide}[name]
            write(e, f, g, op(y, x))
        elif name == 'vDSP_vsmsa':
            write(e, f, g, vector(a, b, g)*scalar(c) + scalar(d))
        else:
            require(name in ('vDSP_vsmul', 'vDSP_vsadd'), 'unsupported vDSP operation')
            op = np.multiply if name == 'vDSP_vsmul' else np.add
            write(d, e, f, op(vector(a, b, f), scalar(c)))
    return 0
