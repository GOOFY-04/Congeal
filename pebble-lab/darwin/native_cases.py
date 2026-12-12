"""Call unmodified Apple-built Swift functions in place without their framework-dependent main."""
from pathlib import Path
import ctypes as ct, random, struct
from runtime import BASE, Darwin, X0, MASK
from unicorn.arm64_const import UC_ARM64_REG_X20 as SWIFT_SELF
import sys

def expect(a,b):
    if a!=b:raise AssertionError((a,b))

def test(binary):
    vm=Darwin(binary,diagnostic=True)
    print('Mach-O',Path(binary).name,'ARM64 embedded symbols')
    native=ct.CDLL(str(BASE/'build/Sky.dll'))
    calls={
        'mix':'5mix32ys6UInt32VADF',
        'hash2':'5hash2ys6UInt32VAD_S2iADtF',
        'hash3':'5hash3ys6UInt32VAD_S3iADtF',
        'init':'7RandomXVyACs6UInt32VcfC',
        'next':'7RandomXV4nexts6UInt32VyF',
        'div':'8floorDivyS2i_SitF',
        'mod':'6posModyS2i_SitF',
        'key':'8chunkKeyys5Int64VSi_SitF',
    }
    pc={k:vm.image.symbols['_$s10PebbleCore'+v] for k,v in calls.items()}
    print('addresses', {k:hex(v) for k,v in pc.items()})
    funcs={}
    state=vm.alloc(16)
    for fn,n in [('mix',1),('hash2',4),('hash3',5)]:
        f=getattr(native,'pebble_'+fn)
        f.argtypes=[ct.c_uint32] if n==1 else [ct.c_uint32]+[ct.c_int64]*(n-2)+[ct.c_uint32]
        f.restype=ct.c_uint32
        funcs[fn]=f
    native.pebble_rng.argtypes=[ct.c_uint32,ct.POINTER(ct.c_uint32)]
    native.pebble_rng.restype=None
    def sequence(seed):
        a=vm.call(pc['init'],seed)
        vm.uc.mem_write(state,struct.pack('<QQ',a,vm.uc.reg_read(X0+1)))
        out=[]
        for _ in range(8):
            vm.uc.reg_write(SWIFT_SELF,state)
            out.append(vm.call(pc['next'])&0xffffffff)
        return out
    try:
        expect(vm.call(pc['mix'],12345),1011272156)
        expect(vm.call(pc['hash2'],999,-1234,5678,7),1511826033)
        expect(vm.call(pc['hash3'],999,-12,34,-56,3),2031202406)
        expect(sequence(12345),[1009662611,487413528,3278825217,2736101217,2510057557,1701016183,572264801,2565169478])
        print('PASS 4 upstream reference cases')
        rng=random.Random(12345)
        for seed in [0,1,0xffffffff,0x80000000]+[rng.getrandbits(32) for _ in range(124)]:
            x,y,z=[rng.randint(-2**31,2**31-1) for _ in range(3)]
            salt=rng.getrandbits(32)
            for fn,args in [('mix',[seed]),('hash2',[seed,x,z,salt]),('hash3',[seed,x,y,z,salt])]:
                expect(vm.call(pc[fn],*args)&0xffffffff,funcs[fn](*args))
            ref=(ct.c_uint32*8)()
            native.pebble_rng(seed,ref)
            expect(sequence(seed),list(ref))
            divisor=rng.randint(1,9999)
            expect(vm.call(pc['div'],x,divisor),(x//divisor)&MASK)
            expect(vm.call(pc['mod'],x,divisor),x%divisor)
            expect(vm.call(pc['key'],x,z),((x<<32)|(z&0xffffffff))&MASK)
        expect(vm.trace,[])
        expect(len(vm.events),0)
        print('PASS 512 cases vs x64 Swift + 384 vs Python integer math, no imported calls, translated blocks',len(vm.blocks))
    finally:vm.close()

if __name__=='__main__':
    root=Path(sys.argv[1] if len(sys.argv)>1 else 'input/actions-48993928041')
    native=Darwin(root/'tests/NativeHash')
    expect(native.main(['NativeHash']),0)
    native.close()
    print('PASS Apple Swift/clang NativeHash LC_MAIN')
    test(root/'Pebble.app')
    test(root/'pebsmoke')
