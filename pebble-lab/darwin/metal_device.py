"""Windows Metal backend binding, independent of guest CPU translation."""
import ctypes as ct
from pathlib import Path

BASE=Path(__file__).resolve().parents[1]
P=ct.c_void_p
Q=ct.c_uint64
U=ct.c_uint32
S=ct.c_char_p

# The queries are available even when the answer is zero.
ZERO_QUERIES = frozenset("""
    isHeadless isLowPower isRemovable hasUnifiedMemory maxTransferRate
    supportsShaderBarycentricCoordinates areBarycentricCoordsSupported
    supports32BitFloatFiltering supports32BitMSAA supportsQueryTextureLOD
    supportsRaytracing supportsRaytracingFromRender supportsFunctionPointers
    supportsDynamicLibraries supportsRenderDynamicLibraries
    supportsPlacementSparse supportsPullModelInterpolation supportsBCTextureCompression
    supportsRasterOrderGroups supportsCounterSampling: supportsFamily:
    supportsRasterizationRateMapWithLayerCount: supportsFunctionPointersFromRender
    supportsFeatureSet: areProgrammableSamplePositionsSupported
    argumentBuffersSupport readWriteTextureSupport barycentricCoordsSupported
    isDepth24Stencil8PixelFormatSupported isProgrammableSamplePositionsSupported
    isBCTextureCompressionSupported isRasterOrderGroupsSupported
""".split())

class Metal:
    def __init__(self,path=None):
        lib=ct.CDLL(str(path if path else BASE/'build/reverse_molten.dll'))
        self.lib=lib
        for name,out,args in [('device',P,[ct.c_int32]),('name',S,[P]),('destroy',None,[P]),
                ('library',P,[P,P,Q,U]),('function',P,[P,S]),('last_error',S,[])]:
            fn=getattr(lib,'rm_'+name)
            fn.argtypes=args
            fn.restype=out
            setattr(self,name,fn)
    def adapters(self):
        for i in range(16):
            h=self.device(i)
            if not h:continue
            try:
                yield i,self.name(h).decode('utf-8')
            finally:
                self.destroy(h)
    def pick(self,match='RTX 4060'):
        # The general launcher passes an empty filter by default. Prefer a
        # discrete GPU, falling back to the first compatible adapter. Older
        # lab DLLs lack the type query and retain their original behavior.
        kind = getattr(self.lib, 'rm_device_type', None)
        if kind:
            kind.argtypes, kind.restype = [P], U
        first = None
        for i in range(16):
            h=self.device(i)
            if not h:continue
            if not match and kind and kind(h) != 2:
                if first is None:
                    first = i, h
                else:
                    self.destroy(h)
                continue
            if (i==int(match) if match.isdecimal() and len(match)<=2 else
                    match.casefold() in self.name(h).decode('utf-8').casefold()):
                if first:
                    self.destroy(first[1])
                self.index=i
                return h
            self.destroy(h)
        if first:
            self.index, h = first
            return h
        raise RuntimeError('no matching Vulkan device')
    def checked(self,h):
        if not h:raise RuntimeError(self.last_error())
        return h
    def render(self,device,vs,fs,vertex,fragment,start,count):
        host=ct.CDLL(str(BASE/'build/guest-render.dll'))
        host.guestFrame.argtypes=[P,P,P,P,U,P,U,U,U,P,U]
        host.guestFrame.restype=ct.c_int
        host.frameError.argtypes=[]
        host.frameError.restype=S
        pixels=ct.create_string_buffer(320*180*4)
        n=host.guestFrame(device,vs,fs,vertex,len(vertex),fragment,len(fragment),start,count,pixels,len(pixels))
        if n<0:raise RuntimeError(host.frameError())
        return pixels.raw,n
