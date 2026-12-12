"""Differential tests of the ARM64 guest against x64 Swift and the original reference values."""
import ctypes as ct, hashlib, os, platform, random, struct, time
from runtime import BASE,Darwin,Image,executable,u,NZCV
from pathlib import Path

def expect(v,desc):
    if not v:raise AssertionError(desc)

def test(path):
    vm=Darwin(path)
    try:
        image=vm.image
        print(path,'entry=%#x'%image.entry,image.style,'imports=%d'%len(image.binds))
        expect(vm.main(['PebbleProbe'])==0,'LC_MAIN')
        expect(vm.stdout==b'Pebble arm64!\n','output mismatch')
        expect(vm.call('_runtime_probe')==1 and not vm.swift and not vm.pools,'ObjC/Swift')
        print('PASS LC_MAIN, NSString UTF16 length, pool, Swift alloc/retain/count/release')
        tests=[('pebble_mix',[12345],1011272156),('pebble_hash2',[999,-1234,5678,7],1511826033),
               ('pebble_hash3',[999,-12,34,-56,3],2031202406)]
        for fn,args,result in tests:
            expect(vm.call('_'+fn,*args)==result,fn+' reference')
        buf=vm.alloc(32)
        def guest_rng(seed):
            vm.call('_pebble_rng',seed,buf)
            return struct.unpack('<8I',vm.uc.mem_read(buf,32))
        expect(guest_rng(12345)==(1009662611,487413528,3278825217,2736101217,2510057557,1701016183,572264801,2565169478),'rng')
        expect(guest_rng(0xdeadbeef)[:4]==(1504311087,3087835436,4013932724,864736003),'rng DB')
        print('PASS 5 upstream cases mix32, hash2, hash3, sfc32 x2')
        native=ct.CDLL(str(BASE/'build/Sky.dll'))
        native.pebble_rng.argtypes=[ct.c_uint32,ct.POINTER(ct.c_uint32)]
        native.pebble_rng.restype=None
        for fn,args,_ in tests:
            f=getattr(native,fn)
            f.argtypes=[ct.c_uint32] if len(args)==1 else [ct.c_uint32]+[ct.c_int64]*(len(args)-2)+[ct.c_uint32]
            f.restype=ct.c_uint32
        gen=random.Random(20261212)
        for _ in range(128):
            seed=gen.getrandbits(32)
            for fn,args,_ in tests:
                vals=[seed]+[gen.randrange(-2**31,2**31) for i in range(len(args)-1)]
                expect(vm.call('_'+fn,*vals)==getattr(native,fn)(*vals),fn+' differential')
            out=(ct.c_uint32*8)()
            native.pebble_rng(seed,out)
            expect(guest_rng(seed)==tuple(out),'rng differential')
        tb=vm.uc.ctl_request_cache(image.symbols['_pebble_hash3'])
        expect(tb[1]>0,'empty translation block')
        print('PASS 512 differential cases vs x64 Swift; translated block',tb)
        def syscall(n,*a,err=0):
            x=vm.call('_sys6',n,*a)
            carry=vm.uc.reg_read(NZCV)&(1<<29)
            expect(bool(carry)==bool(err) and (not err or x==err),'Darwin syscall %d errno or carry'%n)
            return x
        vm.stdin[:]=b'Pebble'
        expect(syscall(3,0,buf,20)==6 and bytes(vm.uc.mem_read(buf,6))==b'Pebble','read')
        expect(syscall(4,2,buf,6)==6 and vm.stderr==b'Pebble','write')
        expect(syscall(20)==os.getpid(),'getpid')
        expect(syscall(116,buf,0)==0 and abs(time.time()-struct.unpack('<q',vm.uc.mem_read(buf,8))[0])<5,'time')
        ptr=syscall(197,0,16384,3,0x1002,-1,0)
        expect(vm.uc.mem_read(ptr,32)==bytes(32),'mmap zero fill')
        vm.uc.mem_write(ptr,b'OK')
        expect(syscall(73,ptr,16384)==0 and not vm.maps,'munmap')
        syscall(4,2,ptr,8,err=14)
        syscall(4,17,buf,8,err=9)
        syscall(197,0,16384,7,0x1002,-1,0,err=22)
        syscall(99999,err=78)
        print('PASS Darwin read/write/getpid/gettimeofday/mmap/munmap and EFAULT/EBADF/EINVAL/ENOSYS')
        expect(vm.call('_metal_probe')==1,'function lookup')
        def render(zenith):
            data=[1.3,0,0,0, 0,.74,0,0, 0,0,0,-.95, 0,.2,-1,1, *zenith,0, .87,.55,.47,0, 1,.45,.18,.85, .3,.3,-1,0]
            status=vm.call('_draw_sky',vm.bytes(struct.pack('<32f',*data)))
            expect(status==4 and vm.frame and len(vm.frame)==320*180*4,'Metal submission')
            expect(vm.frame[3::4]==b'\xff'*(320*180),'GPU alpha')
            return vm.frame
        a=render((.15,.19,.45)); b=render((.10,.65,.85)); c=render((.15,.19,.45))
        diff=sum(a[i:i+3]!=b[i:i+3] for i in range(0,len(a),4))
        expect(a==c and diff>20000,'changing/repeating sky uniform')
        expect(not vm.swift and not vm.pools and all(t=='Class' for t,v,n in vm.objects.values()),'leaked objects')
        print('PASS ARM64 objc_msgSend -> ReverseMolten -> Vulkan:',*vm.trace[-5:],sep=' | ')
        print('Changed pixels',diff,'of 57600, repeat identical. SHA256',hashlib.sha256(a).hexdigest())
        Path('out/arm-'+image.style+'.bgra').write_bytes(a)
        expect(vm.call('_sys',1,37,0,0)==37 and vm.exit_status==37,'exit')
        print('PASS exit(37); unique ARM64 blocks=%d, objc_msgSend calls=%d'%(len(vm.blocks),vm.events['objc_msgSend']))
        return a
    finally:vm.close()

def negative():
    raw=executable('build/PebbleProbe.app').read_bytes()
    for fragment in (raw[:17],raw[:-3000],raw[:4]+bytes(4)+raw[8:],raw[:36]+bytes(4)+raw[40:]):
        try:Image(fragment)
        except ValueError:continue
        raise AssertionError('invalid image accepted')
    fat=struct.pack('>7I',0xcafebabe,1,0x100000c,0,16384,len(raw),14).ljust(16384,b'\0')+raw
    expect(Image(fat).entry==Image(raw).entry,'fat selection')
    print('PASS universal arm64 selection and 4 invalid images rejected')

if __name__=='__main__':
    print('Unicorn',u.__version__,'ARM64 guest on',platform.machine(),platform.system())
    negative()
    a=test('build/PebbleProbe.app')
    b=test('build/classic')
    expect(a==b,'classic and chained outputs differ')
    print('PASS same GPU readback from both images')
