"""Darwin scalar and SIMD return conventions for Pebble's view projection."""
import math
import struct
from unicorn.arm64_const import UC_ARM64_REG_Q0 as Q0, UC_ARM64_REG_D0 as D0, UC_ARM64_REG_S0 as S0

FUNCTIONS = ('__invert_f4', '__sincos_stret', '__sincosf_stret')


def inverse4(columns):
    # Eliminate the transpose. Input and output outer indices are columns,
    # so the transposes cancel. Pivot in double precision before narrowing.
    rows = [list(col)+[float(i==j) for j in range(4)] for i,col in enumerate(columns)]
    for i in range(4):
        j = max(range(i,4), key=lambda j:abs(rows[j][i]))
        rows[i], rows[j] = rows[j], rows[i]
        pivot = rows[i][i]
        if not pivot:return [[math.nan]*4 for _ in range(4)]
        rows[i] = [x/pivot for x in rows[i]]
        for k,row in enumerate(rows):
            if k==i:continue
            rows[k] = [x-row[i]*y for x,y in zip(row,rows[i])]
    return [row[4:] for row in rows]


def call(uc, name):
    if name=='__invert_f4':
        cols = [struct.unpack('<4f',uc.reg_read(Q0+i).to_bytes(16,'little')) for i in range(4)]
        for i,col in enumerate(inverse4(cols)):
            uc.reg_write(Q0+i,int.from_bytes(struct.pack('<4f',*col),'little'))
        return
    base,fmt = (S0,'<f') if name=='__sincosf_stret' else (D0,'<d')
    arg = struct.unpack(fmt,uc.reg_read(base).to_bytes(struct.calcsize(fmt),'little'))[0]
    for i,fn in enumerate((math.sin,math.cos)):
        value = fn(arg) if math.isfinite(arg) else math.nan
        uc.reg_write(base+i,int.from_bytes(struct.pack(fmt,value),'little'))
