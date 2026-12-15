"""Floating-point intrinsics with mixed ARM64 scalar and pointer arguments."""
import ctypes as ct
import math
import struct

import unicorn as u
from unicorn.arm64_const import UC_ARM64_REG_D0 as D0, UC_ARM64_REG_S0 as S0
from unicorn.arm64_const import UC_ARM64_REG_FPCR as FPCR, UC_ARM64_REG_FPSR as FPSR

FUNCTIONS = set("""
__powisf2 __powidf2 __sincos_stret __sincosf_stret __isinff __isinfd __isnanf __isnand
ldexp ldexpf frexp frexpf modf modff ceil ceilf floor floorf round roundf logb logbf
fegetenv fesetenv feclearexcept fetestexcept
""".split())


def parameters(name):
    single = name.endswith('f') and name != 'erf'
    stem = name[:-1] if single else name
    binary = stem in ('atan2', 'fmod', 'pow', 'hypot', 'copysign')
    return single, binary


def exceptional(name, a, b=None):
    """Return the C libm value when Python raises on a pole, domain or range error."""
    single, binary = parameters(name)
    stem = name[:-1] if single else name
    # The normal path computes at double precision before rounding to the
    # guest register width. Use the same convention at the domain edges.
    if stem == '__exp10':
        stem, a, b, binary = 'pow', 10.0, a, True
    if stem not in ('exp', 'exp2', 'expm1', 'pow', 'sqrt', 'log', 'log1p', 'log10', 'log2',
                    'acos', 'acosh', 'asin', 'atanh', 'cos', 'cosh', 'sin', 'sinh', 'tan',
                    'fmod', 'hypot'):
        raise ValueError('unsupported libm exception')
    fn = getattr(ct.CDLL('ucrtbase.dll'), stem)
    fn.argtypes = [ct.c_double] * (2 if binary else 1)
    fn.restype = ct.c_double
    return fn(a, b) if binary else fn(a)


class ScalarCalls:
    """Reusable S/D register transfers for scalar-only C math imports.

    Darwin passes these calls entirely in v0 and v1. The emulator reads or
    writes just the requested lanes. No integer or guest pointer arguments
    are involved. Keep independent scratch storage per emulator instance.
    """
    def __init__(self, uc, functions):
        self.read = uc._do_reg_read
        self.write = uc._do_reg_write
        self.calls = {}
        for name, func in functions.items():
            single, binary = parameters(name)
            reg, typ = (S0, ct.c_float) if single else (D0, ct.c_double)
            a, b = typ(), typ()
            self.calls[name] = (func, reg, a, ct.byref(a), b, ct.byref(b) if binary else None)

    def run(self, name):
        func, reg, a, pa, b, pb = self.calls[name]
        err = self.read(reg, pa)
        if not err and pb is not None:
            err = self.read(reg + 1, pb)
        if err:
            raise u.UcError(err)
        try:
            a.value = func(a.value, b.value) if pb is not None else func(a.value)
        except (ValueError, OverflowError):
            a.value = exceptional(name, a.value, b.value if pb is not None else None)
        err = self.write(reg, pa)
        if err:
            raise u.UcError(err)


def powi(value, exponent, single):
    """Integer exponentiation with the rounding of the guest scalar type."""
    def rounded(n):
        return ct.c_float(n).value if single else n

    n, result = abs(exponent), 1.0
    while n:
        if n & 1:
            result = rounded(result * value)
        n >>= 1
        if n:
            value = rounded(value * value)
    if exponent < 0:
        return rounded(1.0 / result) if result else math.copysign(math.inf, result)
    return result


def call(vm, name, x0):
    # Darwin ARM64 fenv_t stores FPSR then FPCR as two 64-bit values.
    # Both registers belong to the current Unicorn context, not the host.
    if name == 'fegetenv':
        vm.uc.mem_write(x0, struct.pack('<QQ', vm.uc.reg_read(FPSR), vm.uc.reg_read(FPCR)))
        return 0
    if name == 'fesetenv':
        status, control = struct.unpack('<QQ', vm.uc.mem_read(x0, 16))
        vm.uc.reg_write(FPSR, status)
        vm.uc.reg_write(FPCR, control)
        return 0
    if name == 'feclearexcept':
        vm.uc.reg_write(FPSR, vm.uc.reg_read(FPSR) & ~(x0 & 0x9f))
        return 0
    if name == 'fetestexcept':
        return vm.uc.reg_read(FPSR) & x0 & 0x9f
    single = (name in ('__powisf2', '__sincosf_stret', '__isinff', '__isnanf')
              or (not name.startswith('__') and name.endswith('f') and name != 'modf'))
    reg, fmt = (S0, '<f') if single else (D0, '<d')
    value = struct.unpack(fmt, vm.uc.reg_read(reg).to_bytes(struct.calcsize(fmt), 'little'))[0]
    exponent = ct.c_int32(x0).value

    def output(i, v):
        n = ct.c_float(v).value if single else v
        vm.uc.reg_write(reg + i, int.from_bytes(struct.pack(fmt, n), 'little'))

    if name.startswith('__powi'):
        result = powi(value, exponent, single)
    elif name.startswith('__sincos'):
        result = math.sin(value) if math.isfinite(value) else math.nan
        output(1, math.cos(value) if math.isfinite(value) else math.nan)
    elif name.startswith('__isinf'):
        return int(math.isinf(value))
    elif name.startswith('__isnan'):
        return int(math.isnan(value))
    elif name.startswith('frexp'):
        result, exp = math.frexp(value)
        vm.uc.mem_write(x0, struct.pack('<i', exp))
    elif name.startswith('ldexp'):
        try:
            result = math.ldexp(value, exponent)
        except OverflowError:
            result = math.copysign(math.inf, value)
    elif name.startswith('modf'):
        result, whole = math.modf(value)
        vm.uc.mem_write(x0, struct.pack(fmt, whole))
    elif name.startswith('logb'):
        result = (math.frexp(value)[1]-1 if value else -math.inf) if math.isfinite(value) else abs(value)
    elif not math.isfinite(value) or not value:
        result = value
    elif name.startswith('round'):
        frac, whole = math.modf(abs(value))
        result = math.copysign(whole + (frac >= .5), value)
    else:
        result = (math.ceil if name.startswith('ceil') else math.floor)(value)
        if not result:
            result = math.copysign(0.0, value)
    output(0, result)
    return None
