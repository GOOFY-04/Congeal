"""Bounded float32 vDSP operations on copied guest data, including in-place calls."""
from image import require

BINARY = {'vDSP_vadd', 'vDSP_vsub', 'vDSP_vmul', 'vDSP_vdiv'}
REDUCE = {'vDSP_sve', 'vDSP_measqv', 'vDSP_maxv'}
FUNCTIONS = BINARY | REDUCE | {'vDSP_vsmul', 'vDSP_vsadd', 'vDSP_vsmsa'}


def span(address, stride, count):
    if stride >= 1 << 63:
        stride -= 1 << 64
    require(0 < count <= 1 << 22 and stride != 0, 'invalid vDSP vector length or stride')
    end = address + (count-1)*stride*4
    start, size = min(address, end), abs(address-end)+4
    require(0 < start and start+size <= 1 << 64 and size <= 32 << 20, 'invalid vDSP range')
    return start, size, stride if count > 1 else 1


def call(vm, name, a, b, c, d, e, f, g):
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
        if name in REDUCE:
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
