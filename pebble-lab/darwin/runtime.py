"""A bounded user-mode compatibility lab for the local test programs. Not a security boundary."""
import ctypes as ct
import math,hashlib
import os,sys,time,struct,platform,collections
from pathlib import Path
BASE=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(BASE/'build/deps'))
import unicorn as u
from unicorn.arm64_const import UC_ARM64_REG_X0 as X0, UC_ARM64_REG_X16 as X16, UC_ARM64_REG_LR as LR, UC_ARM64_REG_SP as SP, UC_ARM64_REG_PC as PC, UC_ARM64_REG_NZCV as NZCV
from image import Image, executable, require
from metal_device import Metal, ZERO_QUERIES
from metal_abi import TEXTURE_QUERIES
from guest_errors import EventLoopReady
import simd_abi
import math_abi
import clocks

MASK=(1<<64)-1
HEAP=0x200000000
STACK=0x300000000
GATE=0x400000000
RETURN=GATE+0xfffc
# These out-of-line receivers belong to the encoder. Other frameworks are
# consulted only if it declines a send. Guest method lookup still comes first.
ENCODER_RECEIVERS = frozenset((
    'MTLRenderCommandEncoder', 'MTLComputeCommandEncoder', 'MTLParallelRenderCommandEncoder',
    'MTLRenderPassDescriptor', 'MTLRenderPassColorAttachmentDescriptor',
    'MTLRenderPassColorAttachmentDescriptorArray', 'MTLRenderPassDepthAttachmentDescriptor',
    'MTLRenderPassStencilAttachmentDescriptor', 'MTLCommandBuffer', 'MTLCommandQueue', 'CAMetalDrawable',
))
# Keep labels and generic NSObject operations on the normal path. These
# descriptor types have one owner for instance properties and subscripts.
PIPELINE_DESCRIPTORS = frozenset((
    'MTLVertexDescriptor', 'MTLRenderPipelineColorAttachmentDescriptor',
    'MTLFunctionDescriptor', 'MTLCommandBufferDescriptor', 'MTLRenderPipelineDescriptor',
    'MTLVertexBufferLayoutDescriptor', 'MTLVertexAttributeDescriptor', 'MTLPipelineBufferDescriptor',
    'MTLVertexBufferLayoutDescriptorArray', 'MTLVertexAttributeDescriptorArray',
    'MTLRenderPipelineColorAttachmentDescriptorArray', 'MTLPipelineBufferDescriptorArray',
))
# Resolve Objective-C overrides first. These ordinary resource methods
# belong to MetalABI and never require a Foundation or AppKit probe.
RESOURCE_SELECTORS = {
    'MTLDevice': frozenset(('heapBufferSizeAndAlignWithLength:options:', 'heapTextureSizeAndAlignWithDescriptor:',
                            'newLibraryWithData:error:')),
    'MTLHeap': frozenset(('newBufferWithLength:options:', 'newBufferWithLength:options:offset:',
                          'newTextureWithDescriptor:', 'newTextureWithDescriptor:offset:', 'size')),
    'MTLBuffer': frozenset(('contents', 'heap', 'storageMode', 'length', 'didModifyRange:')),
}
TEXTURE_LINKS = ('buffer', 'bufferOffset', 'bufferBytesPerRow',
                 'parentTexture', 'parentRelativeLevel', 'parentRelativeSlice')
LIBM={name:getattr(math,name) for name in
      'acos acosh asin asinh atan atan2 atanh cbrt cos cosh exp exp2 fmod log log10 log2 pow sin sinh tan tanh'.split()}
LIBM.update({name:getattr(math,name) for name in 'copysign erf erfc expm1 hypot log1p sqrt'.split()})
LIBM['__exp10']=lambda x:10.**x
LIBM.update({k+'f':fn for k,fn in LIBM.items()})
P=ct.c_void_p
Q=ct.c_uint64
U=ct.c_uint32

class Darwin:
    native_resource_type = None
    pending_graphics = None

    def __init__(self,path,*,diagnostic=False,frameworks=None,libraries=(),extension=None,
                 runtime_compilation=False,msl_ceiling=None,heap_limit=None,allocation_limit=64<<20,
                 gpu=None,deadline=None,backend=None,image=None):
        require(platform.machine().lower() in ('amd64','x86_64'),'expected x86-64 host')
        self.image=image if image is not None else Image(executable(path).read_bytes())
        if libraries or (image is not None and self.image.style in ('chained','dyld') and any(
                self.image.ordinals.get(k) in (0,-3) and name in self.image.exports
                for k,name in self.image.binds.items())):
            from loader import LinkedImage
            self.image=LinkedImage(self.image,libraries)
        self.initialized=0
        self.gpu=gpu
        self.backend=backend
        self.deadline=deadline
        self.adapter_name=None
        self.entered_main=False
        self.extension=extension
        self.runtime_compilation=runtime_compilation
        self.msl_ceiling=msl_ceiling
        self.compilations=[]
        self.msl_progress=False
        self.library_records={}
        self.function_records={}
        self.msl_cache={}
        self.library_sources={}
        self.function_sources={}
        self.msl_retry=False
        self.pipeline_failures=[]
        self.uc=u.Uc(u.UC_ARCH_ARM64,u.UC_MODE_ARM)
        if libraries or extension:
            # Apple Silicon binaries use LSE and RCpc even without bundled dylibs.
            from unicorn.arm64_const import UC_CPU_ARM64_MAX
            self.uc.ctl_set_cpu_model(UC_CPU_ARM64_MAX)
        self._argument_batch()
        self.heap_size=(512 if diagnostic else 64)<<20
        self.heap_limit=self.heap_size if heap_limit is None else heap_limit
        require(self.heap_size <= self.heap_limit <= min(3<<30, STACK-HEAP) and not self.heap_limit % (64<<20),
                'invalid guest heap limit')
        require(0 < allocation_limit <= min(512<<20,self.heap_limit), 'invalid guest allocation limit')
        self.allocation_limit=allocation_limit
        self.event_timeout=None
        self.uc.mem_map(HEAP,self.heap_size,3)
        # The first mapping initializes the CPU. Arm MTTCG before any TB.
        self.parallel_caller = False
        if getattr(extension, 'parallel_caller', False):
            from shared_pool import enable_caller
            self.parallel_caller = enable_caller(self.uc)
        self.top=HEAP
        self.sizes={}
        self.uc.mem_map(STACK,0x200000,3)
        self.uc.mem_map(GATE,0x10000,5)
        self.uc.mem_write(RETURN,struct.pack('<I',0xd503201f))
        self.blocks=set()
        self.events=collections.Counter()
        self.stdout=bytearray()
        self.stderr=bytearray()
        self.stdin=bytearray()
        self.exit_status=None
        self.maps={}
        self.page=0x500000000
        self.objects={}
        self.classes={}
        self.selectors={}
        self.pools=[]
        self.swift={}
        self.metal=None
        self.trace=[]
        self.frame=None
        self.path=Path(path)
        self.objc=self.kit=self.abi=self.foundation=self.metal_abi=None
        self.recent=collections.deque(maxlen=18)
        self.last_selectors=collections.deque(maxlen=24)
        self.transitions=[]
        self.pipeline=None
        self.encoder=None
        self.window=None
        self._until_poll=4096
        self.audio=None
        self.metal_functions={}
        self.metal_labels={}
        self.frameworks=frameworks if frameworks is not None else any(
            name=='__objc_classlist' for seg,name in self.image.sections)
        syms=['objc_getClass','objc_lookUpClass','sel_registerName','sel_getName',
              'objc_allocateClassPair','objc_registerClassPair','class_addMethod',
              'objc_msgSend','objc_autoreleasePoolPush','objc_autoreleasePoolPop','objc_retain',
              'objc_release','objc_autorelease','objc_retainAutoreleasedReturnValue','objc_autoreleaseReturnValue',
              'swift_allocObject','swift_retain','swift_release','swift_retainCount','swift_deallocObject',
              'swift_bridgeObjectRetain','swift_bridgeObjectRelease','swift_unknownObjectRetain',
              'swift_unknownObjectRelease','getpid','write','read','close','exit','_exit','_Exit','malloc','free','calloc',
              'memset','memcpy','memmove','strlen','strcmp','gettimeofday','MTLCreateSystemDefaultDevice',
              '__chkstk_darwin','__stack_chk_fail']
        if self.frameworks:
            from objc_registry import ObjCRegistry
            from appkit import AppKit
            from swift_abi import SwiftABI
            self.objc=ObjCRegistry(self)
            self.kit=AppKit(self)
            self.abi=SwiftABI(self)
            self.kit.run_callback=self._launch
            syms+=['NSApplicationMain','lab_nib_ready','NSClassFromString','NSSelectorFromString','NSStringFromClass','NSStringFromSelector',
                   'objc_opt_class','objc_opt_isKindOfClass',
                   'objc_allocWithZone','objc_alloc','objc_opt_self','objc_msgSendSuper2','objc_getProtocol',
                   'CACurrentMediaTime','CFAbsoluteTimeGetCurrent','GetCurrentEventTime','bzero','malloc_size']
            syms+=sorted(self.abi.functions)
            from foundation import Foundation
            self.foundation=Foundation(self)
            syms+=sorted(self.foundation.functions)
            from metal_abi import MetalABI
            self.metal_abi=MetalABI(self)
            from pipeline_abi import PipelineABI
            self.pipeline=PipelineABI(self)
            from encoder_abi import EncoderABI
            self.encoder=EncoderABI(self)
            from coregraphics import CoreGraphics
            self.cg=CoreGraphics(self)
            from blocks_abi import Blocks
            self.callbacks=Blocks(self)
            from audio_abi import AudioABI
            self.audio=AudioABI(self)
            syms+=list(self.audio.functions)
            syms+=list(self.callbacks.functions)+['swift_stdlib_random']
            syms+=sorted(self.cg.functions)
            syms+=list(LIBM)+['lab_event_loop',*simd_abi.FUNCTIONS,*sorted(math_abi.FUNCTIONS)]
            syms+=['object_getClass','fflush','$s6Darwin6stdoutSpySo7__sFILEVGvg','memcmp','memset_pattern16',
                   'CGRectGetHeight','CGRectGetWidth','lab_layer_ready','MTLCopyAllDevices']
            self.stdout_file=self.alloc(152)
            syms=list(dict.fromkeys(syms))
        if extension:
            extension.attach(self)
            syms+=sorted(set(extension.functions)-set(syms))
        stubs=self._import_stubs(syms)
        # Darwin's stack canary is a data import, never a callable trampoline.
        stubs['___stack_chk_guard']=self.bytes(os.urandom(8))
        if self.frameworks:
            self.objc.bind(stubs)
            self.callbacks.bind(stubs)
            stubs.update(self.kit.stubs)
            self.abi.bind(stubs)
            stubs['_matrix_identity_float4x4']=self.bytes(struct.pack('<16f',*(float(i%5==0) for i in range(16))))
            stubs['_matrix_identity_float3x3']=self.bytes(struct.pack('<12f',*(float(i%5==0) for i in range(12))))
            self.event_gate=stubs['_lab_event_loop']
            self.nib_gate=stubs['_lab_nib_ready']
            self.layer_gate=stubs['_lab_layer_ready']
            self.display_gate=stubs['_lab_display_tick']
            if self.foundation:stubs.update(self.foundation.data)
        if extension:extension.bind(stubs)
        self.missing=sorted(set(self.image.binds.values())-stubs.keys())
        traps={}
        if diagnostic:
            # Each absent symbol gets its own *unmapped* page. Touching it
            # stops the guest, and never returns a fake success to an app.
            self.unresolved={}
            for index,name in enumerate(self.missing):
                addr=0x40000000000+(index<<16)
                self.unresolved[addr]=name
                traps[name]=addr
            self.uc.hook_add(u.UC_HOOK_MEM_INVALID,self._invalid)
        self.image.map(self.uc,stubs,traps=traps)
        if self.objc:self.objc.register()
        if extension:extension.register()
        self._hook_imports()
        if not getattr(extension, 'track_edges', True):
            # The launcher reports submissions, not code coverage. Avoid
            # entering Python for every new translated control-flow edge.
            return
        if self.frameworks and hasattr(u,'UC_HOOK_EDGE_GENERATED'):
            # Record newly translated edges once, without a Python callback
            # for every iteration of CPU pixel loops on the full app.
            self.uc.hook_add(u.UC_HOOK_EDGE_GENERATED,self._edge)
        else:
            self.uc.hook_add(u.UC_HOOK_BLOCK,lambda uc,addr,size,user:self.blocks.add(addr))
    def _argument_batch(self):
        # Reuse the same batch for the launcher and the import microbenchmark.
        self._arg_ids=(ct.c_int*9)(*range(X0,X0+8),LR)
        self._arg_values=(Q*9)()
        self._arg_ptrs=(P*9)(*(ct.addressof(self._arg_values)+i*8 for i in range(9)))
        self._batch=getattr(self.uc,'_do_reg_read_batch',None) if u.__version__=='2.1.4' else None
    def _import_stubs(self,syms):
        # A wall-clock timeout in an instruction hook can leave PC at the
        # import even though the host has already replaced x0 with a result.
        # SVC advances PC to the following RET before entering the callback.
        self.timed_slices=getattr(self.extension,'timed_slices',False)
        self.scalar_math=(math_abi.ScalarCalls(self.uc,LIBM)
                          if self.frameworks and self.timed_slices and u.__version__=='2.1.4' else None)
        # These transfers are on the hot path of every import. Keep
        # independent, correctly sized storage for a single engine.
        self._gate_read=None
        if self.timed_slices and u.__version__=='2.1.4':
            self._gate_read=self.uc._do_reg_read
            self._gate_write=self.uc._do_reg_write
            self._gate_reg=Q()
            self._gate_ptr=ct.byref(self._gate_reg)
        self.unary_imports=getattr(self.extension,'unary_imports',{}) if self.timed_slices else {}
        stub=struct.pack('<I',0xd65f03c0)  # ret to ARM caller
        if self.timed_slices:
            stub=struct.pack('<I',0xd4001021)+stub  # svc #0x81 ; ret
        names=['_'+s for s in syms]+['dyld_stub_binder']
        require(len(stub)*len(names)<=0x8000,'import page full')
        stubs={name:GATE+len(stub)*i for i,name in enumerate(names)}
        self.imports={v:k for k,v in stubs.items()}
        self.uc.mem_write(GATE,stub*len(names))
        return stubs
    def _hook_imports(self):
        self.native_gate=None
        if getattr(self.extension,'native_imports',False):
            from native_gate import NativeGate, NativeResource
            self.native_resource_type = NativeResource
            self.native_gate=NativeGate(self,GATE)
            return
        if not self.timed_slices:
            self.uc.hook_add(u.UC_HOOK_CODE,self._service,begin=GATE,end=GATE+4*len(self.imports)-1)
        self.uc.hook_add(u.UC_HOOK_INTR,self._trap)
    def _edge(self,uc,current,previous,user):
        self.blocks.add(current.pc)
        self.blocks.add(previous.pc)
    def _invalid(self,uc,access,addr,size,value,user):
        if access in (u.UC_MEM_READ_UNMAPPED, u.UC_MEM_WRITE_UNMAPPED):
            sparse = getattr(self.extension, 'sparse', None)
            if sparse and sparse.touch(addr, size, 2 if access == u.UC_MEM_WRITE_UNMAPPED else 1):
                return True
        key=(addr+0x8000)&~0xffff
        if key in self.unresolved:
            self.trace.append('unresolved '+self.unresolved[key]+' offset='+str(addr-key))
        else:
            self.trace.append('invalid guest address '+hex(addr))
        return False
    _arena = None

    @property
    def top(self):
        return self._arena.state.top if self._arena else self._top

    @top.setter
    def top(self, value):
        if self._arena:
            self._arena.state.top = value
        else:
            self._top = value

    def _grow_heap(self, end):
        require(end <= HEAP+self.heap_limit,'lab heap exhausted')
        if end > HEAP+self.heap_size:
            chunk=64<<20
            new_size=(end-HEAP+chunk-1)&-chunk
            self.uc.mem_map(HEAP+self.heap_size,new_size-self.heap_size,3)
            self.heap_size=new_size
            if self._arena:
                self._arena.state.end = HEAP+new_size

    def alloc(self,n,alignment=16):
        require(0<n<=self.allocation_limit and 0<alignment<=65536 and not alignment&(alignment-1),
                f'invalid allocation size={n} alignment={alignment} limit={self.allocation_limit}')
        v=(self.top+alignment-1)&-alignment
        self._grow_heap(v+n)
        self.top=v+n
        self.sizes[v]=n
        return v
    def copy_memory(self,dst,src,size,fill=False):
        # Preserve memmove semantics across chunks without a full-size host copy.
        if size > self.allocation_limit:
            region=getattr(getattr(self,'extension',None),'large_range',None)
            require(region and (region(dst,size) or (not fill and region(src,size))), 'copy length')
        else:
            require(size>=0,'copy length')
        sparse = getattr(getattr(self, 'extension', None), 'sparse', None)
        if sparse and size:
            if sparse.contains(dst, size):
                require(sparse.touch(dst, size, 2), 'invalid sparse write')
            if not fill and sparse.contains(src, size):
                require(sparse.touch(src, size, 1), 'invalid sparse read')
        backward=not fill and src<dst<src+size
        # The Python wrapper creates a ctypes buffer, a bytearray and a
        # bytes object for each chunk. Keep a single bounded host buffer per
        # engine instead. Unicorn still checks and translates both guest VAs.
        scratch=None
        if size>4096 and u.__version__=='2.1.4' and isinstance(self.uc,u.Uc):
            from unicorn.unicorn_py3.unicorn import uclib
            scratch=getattr(self,'_copy_scratch',None)
            if scratch is None:
                self._copy_scratch=scratch=ct.create_string_buffer(1<<20)
            if fill:
                ct.memset(scratch,src&255,min(size,len(scratch)))
        for pos in range(0,size,1<<20):
            n=min(1<<20,size-pos)
            off=size-pos-n if backward else pos
            if scratch is None:
                data=bytes([src&255])*n if fill else bytes(self.uc.mem_read(src+off,n))
                self.uc.mem_write(dst+off,data)
                continue
            if not fill:
                status=uclib.uc_mem_read(self.uc._uch,src+off,scratch,n)
                if status:raise u.UcError(status,src+off,n)
            status=uclib.uc_mem_write(self.uc._uch,dst+off,scratch,n)
            if status:raise u.UcError(status,dst+off,n)
    def bytes(self,data):
        p=self.alloc(len(data))
        self.uc.mem_write(p,data)
        return p
    def cstring(self,ptr,limit=4<<20):
        data=bytearray()
        while len(data)<limit:
            size=min(4096-(ptr&4095),limit-len(data),4096 if limit>4096 else 128)
            chunk=self.uc.mem_read(ptr,size)
            end=chunk.find(0)
            if end>=0:return bytes(data+chunk[:end])
            data.extend(chunk)
            ptr+=size
        raise ValueError('unterminated string')
    def text(self,ptr,limit=4096):
        return self.cstring(ptr,limit).decode('utf-8')
    def obj(self,kind,data=None,auto=False):
        v=self.alloc(32)
        gate=getattr(self,'native_gate',None)
        self.objects[v]=gate.object(v,kind,data) if gate else [kind,data,1]
        if auto:self.autorelease(v)
        return v
    def autorelease(self,p):
        if p and self.pools:
            self.pools[-1][1].append(p)
        elif p and getattr(self.extension,'arc_returns',False):
            # CLI code can have no enclosing pool. An ARC caller can still
            # claim the +1 return without a second retain.
            self.extension.threads.current.pending_return=p
        return p
    def ref(self,p,d):
        if not p:return 0
        if self.objc and p in self.objc.records:return p
        if self.abi and (p in self.swift or p in self.abi.immortal):return self.abi.ref(p,d)
        if not self.objc and p in self.classes.values():return p
        ob = self.objects.get(p)
        if ob is None:
            raise ValueError('unrecognized object')
        # The active host slot is also read by translated ARC operations.
        # Only a non-final in-range update can bypass the detach protocol.
        if type(ob) is self.native_resource_type and (slot := ob.slot) is not None:
            count = slot.refs + d
            if 0 < count <= MASK:
                slot.refs = count
                return p
        count = ob[2]+d
        if not count and ob[0] == 'NSLock' and ob[1]:
            require(not ob[1]['guard'].waiters, 'released NSLock with blocked waiters')
            if gate := getattr(self, 'native_gate', None):
                gate.forget_lock(p)
        ob[2] = count
        if not count:
            kind=ob[0]
            if kind=='NSAutoreleasePool':
                if ob[1]:
                    self.service('objc_autoreleasePoolPop',ob[1],0,0,0)
                self._drop_associations(p)
                del self.objects[p]
                return p
            if kind=='NSTimer' and ob[1]:
                self.ref(ob[1]['target'],-1)
                self.ref(ob[1]['info'],-1)
            if kind in ('CFRunLoopTimer','CFRunLoopObserver'):
                self.callbacks.discard_handlers([ob[1]['block']])
            if kind=='NSFileHandle' and ob[1] and ob[1].get('owns'):
                self.kit.message(p, 'closeFile')
            if kind=='CFRunLoopSource' and ob[1].get('owns'):
                self.ref(ob[1]['context'],-1)
            if kind=='CFURLEnumerator':
                self.ref(ob[1][0],-1)
            if kind=='NSCursor' and ob[1]:
                self.ref(ob[1].get('image',0),-1)
            if kind=='NSImage':
                for rep in ob[1].get('reps',[]):self.ref(rep,-1)
            if kind in ('NSData','NSMutableData') and self.foundation:
                self.foundation.mutable_data.pop(p,None)
                self.foundation.data_ptrs.pop(p,None)
            if kind=='MTLCompileOptions' and ob[1]:
                self.ref(ob[1].get('preprocessorMacros',0),-1)
            if kind=='NSDictionary' and p in getattr(self.kit,'owned_dictionaries',()):
                self.kit.owned_dictionaries.remove(p)
                for item in ob[1].values():self.ref(item,-1)
            elif kind=='NSDictionary' and p in getattr(self.extension,'pointer_dicts',()):
                self.extension.pointer_dicts.remove(p)
            elif kind=='NSDictionary' and p in getattr(self.extension,'owned_dicts',()):
                self.extension.owned_dicts.remove(p)
                for item in ob[1].values():self.ref(item,-1)
            if kind=='MTLTexture' and self.metal_abi:self.metal_abi.release_texture(p)
            if kind=='MTLBuffer' and self.metal_abi:self.metal_abi.release_buffer(p)
            if kind=='MTLHeap' and self.metal_abi:self.metal_abi.release_heap(p)
            if kind in ('MTLEvent','MTLSharedEvent') and self.encoder:self.encoder.release_event(p)
            if kind=='MTLFence' and self.encoder:self.encoder.release_fence(p)
            if kind == 'MTLComputeCommandEncoder' and self.encoder:
                self.encoder.concurrent_encoders.discard(p)
            if kind=='MTLCommandBuffer' and self.encoder:self.encoder.release_command(p,ob[1])
            if kind=='MTLCommandQueue' and self.encoder:self.encoder.queues.release(p)
            if kind=='OS_dispatch_data' and ob[1]:self.extension.dispatch_data.destroy(ob[1])
            if kind=='OS_dispatch_source':self.extension.dispatch_data.release_source(p,ob[1])
            if self.pipeline and kind.startswith('MTL') and kind not in ENCODER_RECEIVERS:
                self.pipeline.release(p)
            if kind=='MTLLibrary':self.library_sources.pop(p,None)
            if kind=='MTLFunction':self.function_sources.pop(p,None)
            if kind=='MTLLibrary':self.library_records.pop(p,None)
            if kind=='MTLFunction':self.function_records.pop(p,None)
            if kind=='MTLFunction':self.metal_functions.pop(p,None)
            self._drop_associations(p)
            if kind=='MTLDevice' and (gate:=getattr(self,'native_gate',None)):
                gate.forget_device(p)
            if kind in ('MTLDevice','MTLLibrary','MTLFunction'):self.metal.destroy(ob[1])
            del self.objects[p]
        return p
    def _drop_associations(self,p):
        if p in self.metal_labels:self.ref(self.metal_labels.pop(p),-1)
        if self.objc:self.objc.drop_refs(p)
    def handle(self,p,typ):
        obj=self.objects.get(p)
        if obj is None or (obj[0]!=typ and (obj[0],typ) not in (
                ('NSMutableArray','NSArray'), ('NSMutableDictionary','NSDictionary'),
                ('MTLIntersectionFunctionDescriptor','MTLFunctionDescriptor'))):
            if obj and typ in ('NSMenu', 'NSMenuItem') and self.objc and self.objc.inherits(obj[0], typ):
                return obj[1]
            raise ValueError('wrong receiver, expected '+typ)
        return obj[1]
    def message(self,p,selector,a,b,c=0):
        if not p:return 0
        op=selector if isinstance(selector,str) else self.text(selector)
        self.events['msg.'+op]+=1
        if op=='retain':return self.ref(p,1)
        if op=='release':self.ref(p,-1);return 0
        if op=='autorelease':return self.autorelease(p)
        typ,value,refs=self.objects[p]
        if op=='retainCount':return refs
        if op=='class':return self.cls(typ) if typ!='Class' else p
        if typ=='Class':
            if value=='NSString' and op=='stringWithUTF8String:':return self.obj(value,self.text(a),True)
            if value=='MTLRenderPassDescriptor' and op=='renderPassDescriptor':
                return self.obj(value,{},True)
            if value=='MTLRenderPipelineDescriptor' and op=='new':return self.obj(value,{})
            if op in ('alloc','new'):return self.obj(value)
        if op=='init':return p
        if typ=='NSString':
            if op=='initWithUTF8String:':self.objects[p][1]=self.text(a);return p
            if op=='length':return len(value.encode('utf-16le'))//2
            if op=='UTF8String':return self.bytes(value.encode()+b'\0')
            if op=='isEqualToString:':return int(a in self.objects and self.objects[a][1]==value)
        if typ=='MTLDevice':
            # Guest-local identity, stable across Metal device queries. Do
            # not export a host registry key, device UUID or serial number.
            if op=='registryID':return 0x100000000+self.metal.index+1
            if op=='setShouldMaximizeConcurrentCompilation:':
                self.maximize_compilation=bool(a)
                return 0
            if op=='shouldMaximizeConcurrentCompilation':return int(getattr(self,'maximize_compilation',False))
            if op=='maximumConcurrentCompilationTaskCount':return 1  # synchronous compiler
            if op=='supportsFamily:':return int(self.metal_abi.supports_family(value,a))
            if op in ('supportsBCTextureCompression', 'isBCTextureCompressionSupported'):
                return int(self.metal_abi.supports_bc(value))
            if op in ('argumentBuffersSupport', 'supportsShaderBarycentricCoordinates',
                      'areBarycentricCoordsSupported', 'barycentricCoordsSupported'):
                # MTLArgumentBuffersTier2 has raw value 1. Gate the entire
                # opt-in profile on the selected adapter and enabled features.
                return int(self.metal_abi.supports_family(value, 2002))
            if op=='hasUnifiedMemory' and getattr(self.extension,'emulated_unified',False):
                return int(self.metal_abi.unified_profile(value))
            if op in ZERO_QUERIES:return 0
            # Expose only the subset implemented by this Metal front end.
            if op=='supportsTextureSampleCount:':return int(self.metal_abi.supports_samples(value,a))
            if op=='maxBufferLength':return self.metal_abi.max_buffer
            if op=='recommendedMaxWorkingSetSize':return self.metal_abi.buffer_limit+self.metal_abi.texture_limit
            if op=='currentAllocatedSize':return self.metal_abi.buffer_bytes+self.metal_abi.texture_bytes
            if op in ('maxThreadgroupMemoryLength','maxThreadsPerThreadgroup'):
                limit=self.metal.lib.rm_device_compute_limit
                limit.argtypes=[P,U]
                limit.restype=U
                if op=='maxThreadgroupMemoryLength':return limit(value,3)
                self.abi.put(self.uc.reg_read(X0+8),'3Q',*(limit(value,i) for i in range(3)))
                return 0
            if op=='newCommandQueue':
                queue=self.obj('MTLCommandQueue',p)
                if self.objc:self.objc.owned_arrays[queue]=(self.ref(p,1),)
                return queue
            if op=='newLibraryWithSource:options:error:' and self.frameworks:
                options=self.handle(b,'MTLCompileOptions') if b else {}
                source=self.handle(a,'NSString').encode()
                key=hashlib.sha256(source).hexdigest()
                if self.runtime_compilation:
                    from msl import compile_library
                    return compile_library(self,value,source,options,c)
                if options or key!='1d282f504c7387cf8f29d485d183f4b104e2864a28bed1cee4f42c9cc692392a':
                    raise NotImplementedError('uncached MSL '+key)
                data=(BASE/'build/Pebble.metallib').read_bytes()
                require(hashlib.sha256(data).hexdigest()=='72b386f412b4530fbe38b32ffdc40e73b0b82eaa3aeeb84eb31640ff3d5f7bb0',
                        'unexpected cached Metal library')
                handle=self.metal.checked(self.metal.library(value,data,len(data),0))
                self.trace.append('MSL cache hit '+key)
                if c:self.uc.mem_write(c,bytes(8))
                return self.obj('MTLLibrary',handle)
            if op=='newRenderPipelineStateWithDescriptor:error:':
                desc=self.handle(a,'MTLRenderPipelineDescriptor')
                return self.obj('MTLRenderPipelineState',(p,desc['vs'],desc['fs']))
            if op=='name':
                s=self.metal.name(value).decode()
                if getattr(self.extension,'emulated_unified',False) and self.metal_abi.unified_profile(value):
                    s='Congeal virtual Apple Metal device ('+s+')'
                self.trace.append('device='+s)
                return self.obj('NSString',s,True)
            if op=='newLibraryWithFile:error:':
                path=self.handle(a,'NSString')
                require(path=='Pebble.metallib','only local Pebble library in this test')
                data=(BASE/'build'/path).read_bytes()
                handle=self.metal.checked(self.metal.library(value,data,len(data),0))
                self.trace.append('metallib=%d bytes'%len(data))
                return self.obj('MTLLibrary',handle)
        if typ=='MTLLibrary' and op=='newFunctionWithName:':
            if not a:return 0
            sym=self.handle(a,'NSString')
            if not self.frameworks:require(sym in ('sky_vs','sky_fs'),'only the sky pass is bound on the probe bridge')
            if not sym or '\0' in sym or len(sym.encode()) > 4096:return 0
            fn=self.metal.function(value,sym.encode())
            if not fn:return 0
            self.trace.append('MTLFunction='+sym)
            obj=self.obj('MTLFunction',fn)
            self.metal_functions[obj]=sym
            if self.pipeline:self.pipeline.remember_function(obj,p,sym)
            if p in self.library_sources:self.function_sources[obj]=self.library_sources[p]
            if p in self.library_records:self.function_records[obj]=self.library_records[p]
            return obj
        if typ=='MTLRenderPipelineDescriptor' and op in ('setVertexFunction:','setFragmentFunction:'):
            self.handle(a,'MTLFunction')
            value['vs' if op=='setVertexFunction:' else 'fs']=a
            return 0
        if typ=='MTLCommandQueue' and op=='commandBuffer':
            return self.obj('MTLCommandBuffer',dict(device=value,status=0),True)
        if typ=='MTLCommandBuffer':
            if op=='renderCommandEncoderWithDescriptor:':
                self.handle(a,'MTLRenderPassDescriptor')
                require(value['status']==0 and 'begun' not in value,'bad encoder state')
                value['begun']=True
                return self.obj('MTLRenderCommandEncoder',value,True)
            if op=='commit':
                require(value.get('ended') and value['status']==0,'invalid commit')
                device,vs,fs=self.handle(value['pipeline'],'MTLRenderPipelineState')
                require(value['device']==device,'device mismatch')
                self.frame,n=self.metal.render(self.handle(device,'MTLDevice'),
                    self.handle(vs,'MTLFunction'),self.handle(fs,'MTLFunction'),
                    value['vertex'],value['fragment'],*value['draw'])
                self.trace.append('GPU completed: %d records, %d BGRA bytes'%(n,len(self.frame)))
                value['status']=4
                return 0
            if op=='status':return value['status']
            if op=='waitUntilCompleted':
                require(value['status']==4,'GPU work incomplete')
                return 0
        if typ=='MTLRenderCommandEncoder' and isinstance(value,dict):
            require(not value.get('ended'),'encoder ended')
            if op=='setRenderPipelineState:':
                self.handle(a,'MTLRenderPipelineState')
                value['pipeline']=a
                return 0
            if op in ('setVertexBytes:length:atIndex:','setFragmentBytes:length:atIndex:'):
                require(c==1 and b==128,'sky uniform layout mismatch')
                value['vertex' if op.startswith('setVertex') else 'fragment']=bytes(self.uc.mem_read(a,b))
                return 0
            if op=='drawPrimitives:vertexStart:vertexCount:':
                require((a,b,c)==(3,0,3) and 'draw' not in value,'single full-screen triangle required')
                value['draw']=(b,c)
                return 0
            if op=='endEncoding':
                value['ended']=True
                return 0
        raise NotImplementedError(typ+' '+op)
    def cls(self,name):
        if self.objc:return self.objc.cls(name)
        if name not in ('NSObject','NSString','MTLRenderPipelineDescriptor','MTLRenderPassDescriptor'):return 0
        if name not in self.classes:self.classes[name]=self.obj('Class',name)
        return self.classes[name]
    def branch(self,pc,*args):
        require(pc and not pc%4,'invalid guest branch')
        for i,value in enumerate(args):self.uc.reg_write(X0+i,value&MASK)
        self.uc.reg_write(PC,pc)
        return None
    def _launch(self,delegate,notification):
        op='applicationDidFinishLaunching:'
        addr=self.objc.resolve(delegate,op)
        if not addr:raise NotImplementedError('guest delegate has no '+op)
        self.transitions.append([op,hex(addr)])
        # Launch is a callback inside NSApplication.run. Returning from the
        # delegate is not an application exit and must not resume main().
        self.uc.reg_write(LR,self.event_gate)
        return self.branch(addr,delegate,self.objc.sel(op),notification)
    def dispatch(self,super_call,p,sel,*args):
        current=0
        if super_call:
            p,current=struct.unpack('<QQ',self.uc.mem_read(p,16))
            self.uc.reg_write(X0,p)
        if not p:return 0
        op=self.objc.selector_name(sel)
        if self.extension:self.last_selectors.append(op)
        if p in getattr(self,'unresolved',{}):
            raise NotImplementedError('unresolved '+self.unresolved[p])
        kind=self.objects.get(p,(None,))[0]
        direct=(not super_call and kind in ENCODER_RECEIVERS and self.encoder
                and op not in ('label','setLabel:', 'blitCommandEncoder', 'blitCommandEncoderWithDescriptor:'))
        blit=(not super_call and kind == 'MTLBlitCommandEncoder' and self.metal_abi
              and op not in ('label','setLabel:'))
        texture=(not super_call and kind == 'MTLTexture' and self.metal_abi
                 and (op in TEXTURE_QUERIES or op in TEXTURE_LINKS))
        descriptor=(not super_call and kind in PIPELINE_DESCRIPTORS and self.pipeline
                    and op not in ('label','setLabel:'))
        imp=(0 if (direct or blit or texture or descriptor) and p not in self.objc.records and kind not in self.objc.classes
             else self.objc.resolve(p,op,current))
        if imp:
            self.transitions.append([op,hex(imp)])
            self.events['imp.'+op]+=1
            # Synthesized sends such as objc_alloc_init arrive with a class
            # in x0. An Objective-C implementation always needs self and _cmd.
            return self.branch(imp,p,self.objc.sel(op) if isinstance(sel,str) else sel)
        self.recent.append('msg '+op+' '+hex(p))
        # Host instances share NSObject ownership semantics. Only after
        # dynamic IMP lookup (including a super send) can we skip the
        # framework probes. ref() still performs final release, weak
        # clearing, pool drains and resource-specific teardown.
        if kind and kind != 'Class' and op in ('retain', 'release', 'autorelease', 'retainCount'):
            result = self.message(p,op,0,0)
            if (not super_call and op in ('retain','release')
                    and (obj := self.objects.get(p)) is not None and type(obj) is self.native_resource_type):
                self.native_gate.capture_resource_method(p, op, obj)
            return result
        if kind == 'MTLFunction' and op in ('patchType', 'patchControlPointCount'):
            # Only ordinary vertex functions are accepted by the raster path.
            return 0
        if op == 'conformsToProtocol:':
            name = self.objc.protocols.get(args[0])
            if not name:
                return 0
            if name == 'NSObject':
                return 1
            if kind and kind.startswith('MTL'):
                if name == kind:
                    return 1
                if name == 'MTLCommandEncoder' and kind in ('MTLBlitCommandEncoder', 'MTLRenderCommandEncoder',
                                                           'MTLComputeCommandEncoder', 'MTLParallelRenderCommandEncoder'):
                    return 1
                if name == 'MTLResource' and kind in ('MTLBuffer', 'MTLTexture', 'MTLIndirectCommandBuffer'):
                    return 1
            cls = p if p in self.objc.records else self.objc.class_of(p)
            return int(bool(cls) and self.objc.conforms(cls, args[0]))
        if op=='respondsToSelector:':
            self.events['msg.'+op]+=1
            return self.objc.responds(p,args[0])
        if (kind == 'Class' and op in ('alloc', 'allocWithZone:', 'new')
                and p in self.objc.records and not self.objc.records[p].is_host):
            # The NSObject allocation fallback must honor the complete guest
            # instance layout. Opaque host wrapper storage has no guest ivars.
            instance = self.objc.alloc_instance(p)
            if op == 'new':
                return self.dispatch(False, instance, 'init', 0, 0, 0, 0, 0, 0)
            return instance
        if op == 'performSelector:withObject:' and kind == 'MTLBlitCommandEncoder':
            # The blit encoder accepts one object in these void methods.
            target = self.objc.selector_name(args[0])
            if target not in ('synchronizeResource:', 'generateMipmapsForTexture:', 'setLabel:',
                              'optimizeContentsForGPUAccess:', 'optimizeContentsForCPUAccess:'):
                raise NotImplementedError('indirect blit selector ' + target)
            return self.dispatch(False, p, args[0], args[1], 0, 0, 0, 0, 0)
        if kind=='NSAutoreleasePool':
            if op=='init':
                token = self.service('objc_autoreleasePoolPush', 0, 0, 0, 0)
                self.objects[p][1] = token
                if (gate := getattr(self, 'native_gate', None)) and gate.state.pools:
                    gate.pool_owners[token] = p
                return p
            if op=='drain':
                self.ref(p,-1)
                return 0
        if super_call and op=='init' and self.objc.name(self.objc.superclass(current))=='NSObject':
            return p
        if super_call or op=='initWithFrame:device:':
            val=self.objc.view_super_init(p,op,args[0])
            if val is not NotImplemented:return val
        resource = not super_call and kind in RESOURCE_SELECTORS and op in RESOURCE_SELECTORS[kind] and self.metal_abi
        res=NotImplemented
        if direct:res=self.encoder.send(p,op,args)
        elif blit or texture or resource:
            res=self.metal_abi.send(p,op,args)
            if texture and op in TEXTURE_QUERIES and res is not NotImplemented and getattr(self,'native_gate',None):
                self.native_gate.capture_texture(p,op)
        elif descriptor:res=self.pipeline.send(p,op,args)
        elif (not super_call and kind == 'MTLDevice' and self.pipeline and op in (
                'newRenderPipelineStateWithDescriptor:error:',
                'newRenderPipelineStateWithDescriptor:options:reflection:error:')):
            res = self.pipeline.send(p, op, args, suspend=True)
        if res is NotImplemented:res=self.kit.message(p,op,*args)
        if res is NotImplemented and kind=='NSError' and op in ('localizedDescription','domain','code'):
            info=self.handle(p,'NSError')
            if op=='code':return info.get('code',1)
            if op=='domain':return self.kit.nsstring(info.get('domain','NSCocoaErrorDomain'),True)
            return self.kit.nsstring(info.get('reason',info.get('localizedDescription','')),True)
        if res is NotImplemented and self.audio:res=self.audio.message(p,op,args)
        if res is NotImplemented and kind=='NSWindow':
            if self.window is None:
                from window import Window
                self.window=Window(self)
            res=self.window.message(p,op,args)
        if res is NotImplemented and self.foundation:res=self.foundation.message(p,op,*args)
        if res is NotImplemented and self.metal_abi and not (blit or texture or resource):res=self.metal_abi.send(p,op,args)
        if res is NotImplemented and self.pipeline and not descriptor:res=self.pipeline.send(p,op,args)
        if res is NotImplemented and self.encoder and not direct:res=self.encoder.send(p,op,args)
        if res is not NotImplemented:
            self.events['msg.'+op]+=1
            return res
        if op=='init' and self.objc.superclass(self.objc.class_of(p))==self.objc.cls('NSObject'):
            return p
        if op=='init' and self.objects.get(p,[None])[0] not in ('NSObject','NSString','MTLRenderPipelineDescriptor'):
            raise NotImplementedError('init '+str(self.objects.get(p,[None])[0]))
        return self.message(p,op,*args[:3])
    def service(self,name,a,b,c,d,*rest):
        if name=='objc_autoreleasePoolPop':
            token,items=self.pools.pop()
            require(a==token,'autorelease pool order')
            if (gate := getattr(self, 'native_gate', None)) and gate.state.pools:
                gate.pool_owners.pop(token, None)
            if items:
                for p in reversed(items):self.ref(p,-1)
            return 0
        if self.frameworks:
            if name=='objc_msgSend':
                return self.dispatch(False,a,b,c,d,*rest)
            if name=='objc_msgSendSuper2':
                return self.dispatch(True,a,b,c,d,*rest)
            if name in self.cg.functions:return self.cg.call(name,a,b,c,d,*rest)
            if name in ('CGRectGetHeight','CGRectGetWidth'):
                return self.kit._return_doubles(abs(self.kit._doubles(4)[3 if name.endswith('Height') else 2]))
            if name=='lab_layer_ready':
                tid=self.extension.threads.current.ident if self.extension else 0
                pending=self.kit.layer_returns.get(tid)
                require(pending,'unexpected backing layer callback')
                view,lr=pending.pop()
                self.uc.reg_write(LR,lr)
                self.handle(a,'CAMetalLayer')
                self.kit._set_object(self.objects[view][1],'layer',a)
                return 0
            if name == 'NSApplicationMain':
                from main_nib import launch
                return launch(self)
            if name == 'lab_nib_ready':
                require(getattr(self, 'nib_launching', False), 'unexpected main nib callback')
                self.nib_launching = False
                return self.kit.message(self.kit.application, 'run')
            if name == 'NSClassFromString':
                return self.objc.cls(self.handle(a, 'NSString')) if a else 0
            if name == 'NSSelectorFromString':
                return self.objc.sel(self.handle(a, 'NSString')) if a else 0
            if name == 'NSStringFromClass':
                label = self.objc.name(a)
                return self.kit.nsstring(label, True) if label else 0
            if name == 'NSStringFromSelector':
                return self.kit.nsstring(self.objc.selector_name(a), True) if a else 0
            if name=='object_getClass':return self.objc.class_of(a) if a else 0
            if name=='$s6Darwin6stdoutSpySo7__sFILEVGvg':return self.stdout_file
            if name=='fflush':
                require(a in (0,self.stdout_file),'unsupported stream')
                return 0  # stdout writes append directly to the guest log
            if name=='memcmp':
                require(c<=64<<20,'memcmp length')
                if not c:return 0
                left,right=self.uc.mem_read(a,c),self.uc.mem_read(b,c)
                return (left>right)-(left<right)
            if name=='memset_pattern16':
                require(c<=64<<20,'pattern length')
                if c:self.uc.mem_write(a,(bytes(self.uc.mem_read(b,16))*((c+15)//16))[:c])
                return 0
            if self.audio and name in self.audio.functions:return self.audio.call(name,a,b,c,d,*rest)
            if name in self.callbacks.functions:return self.callbacks.call(name,a,b,c,d)
            if name=='swift_stdlib_random':
                require(b<=1<<20,'oversized random buffer')
                if b:self.uc.mem_write(a,os.urandom(b))
                return 0
            if name=='lab_event_loop':
                if self.extension and getattr(self.extension.threads.main, 'cf_run_loop', None):
                    from cf_loop import pump
                    return pump(self)
                raise EventLoopReady('NSApplication.run event loop after delegate return')
            if name in simd_abi.FUNCTIONS:return simd_abi.call(self.uc,name)
            if name in math_abi.FUNCTIONS:return math_abi.call(self,name,a)
            if name in LIBM:
                from unicorn.arm64_const import UC_ARM64_REG_D0,UC_ARM64_REG_S0
                single,binary=math_abi.parameters(name)
                base,fmt=(UC_ARM64_REG_S0,'f') if single else (UC_ARM64_REG_D0,'d')
                n=2 if binary else 1
                args=[struct.unpack('<'+fmt,self.uc.reg_read(base+i).to_bytes(struct.calcsize(fmt),'little'))[0] for i in range(n)]
                try:val=LIBM[name](*args)
                except (ValueError,OverflowError):val=math_abi.exceptional(name,*args)
                if single:val=ct.c_float(val).value
                self.uc.reg_write(base,int.from_bytes(struct.pack('<'+fmt,val),'little'))
                return None
            if name=='malloc_size':return self.sizes.get(a,0)
            if name in ('objc_opt_class', 'objc_opt_isKindOfClass'):
                if not a:
                    return 0
                if a in getattr(self,'unresolved',{}):
                    raise NotImplementedError('unresolved '+self.unresolved[a])
                cls = self.objc.class_of(a)
                if name == 'objc_opt_class':
                    return a if a in self.objc.records else cls
                return int(any(record.address == b for record in self.objc.hierarchy(cls)))
            if name=='objc_opt_self':
                if a in getattr(self,'unresolved',{}):
                    raise NotImplementedError('unresolved '+self.unresolved[a])
                require(not a or a in self.objects,'unknown ObjC receiver')
                return a
            if name in ('objc_allocWithZone','objc_alloc'):
                if a in getattr(self,'unresolved',{}):
                    raise NotImplementedError('unresolved '+self.unresolved[a])
                val=self.kit.alloc(a)
                return self.objc.alloc_instance(a) if val is NotImplemented else val
            if name in ('CACurrentMediaTime','CFAbsoluteTimeGetCurrent','GetCurrentEventTime'):
                from unicorn.arm64_const import UC_ARM64_REG_D0
                t=time.time()-978307200 if name=='CFAbsoluteTimeGetCurrent' else time.perf_counter()
                self.uc.reg_write(UC_ARM64_REG_D0,struct.unpack('<Q',struct.pack('<d',t))[0])
                return 0
            if name=='bzero':
                self.copy_memory(a,0,b,True)
                # Darwin callers can tail-call bzero from a zeroing allocator.
                # Preserve x0 like the short ARM64 fill, including large ranges.
                return a
            if self.foundation and name in self.foundation.functions:
                v=self.foundation.call(name,a,b,c,d,*rest)
                if v is not NotImplemented:return v
            if name in self.abi.functions:
                return self.abi.call(name,a,b,c,d,*rest)
        if name=='objc_getProtocol':
            if not a:return 0
            requested=self.text(a)
            return next((p for p,protocol in self.objc.protocols.items() if protocol==requested),0)
        if name=='objc_allocateClassPair':
            return self.objc.allocate_pair(a, self.text(b, 1024), c)
        if name=='objc_registerClassPair':
            return self.objc.register_pair(a)
        if name=='class_addMethod':
            return self.objc.add_method(a, b, c, self.text(d, 4096) if d else '')
        if name in ('objc_getClass','objc_lookUpClass'):return self.cls(self.text(a))
        if name=='sel_registerName':
            s=self.text(a)
            if self.objc and self.objc.registered:return self.objc.register_name(s,a)
            if s not in self.selectors:self.selectors[s]=self.bytes(s.encode()+b'\0')
            return self.selectors[s]
        if name=='sel_getName':return a
        if name=='objc_msgSend':return self.message(a,b,c,d,rest[0])
        if name=='objc_autoreleasePoolPush':
            token=self.alloc(8)
            self.pools.append((token,[]))
            return token
        if name=='objc_retainAutoreleasedReturnValue' and getattr(self.extension,'arc_returns',False):
            thread=self.extension.threads.current
            pending,thread.pending_return=thread.pending_return,0
            if pending==a:
                return a
        if name in ('objc_retain','objc_retainAutoreleasedReturnValue'):return self.ref(a,1)
        if name=='objc_release':self.ref(a,-1);return 0
        if name in ('objc_autorelease','objc_autoreleaseReturnValue'):return self.autorelease(a)
        if name=='swift_allocObject':
            require(b>=16 and c<=65535,'bad Swift heap header')
            p=self.alloc(b,max(16,c+1))
            self.uc.mem_write(p,struct.pack('<QQ',a,0))
            self.swift[p]=1
            return p
        if name.startswith('swift_'):
            if not a:return 0
            if name in ('swift_unknownObjectRetain','swift_unknownObjectRelease') and a in self.objects:
                return self.ref(a,1 if name.endswith('Retain') else -1)
            require(a in self.swift,'unsupported Swift object')
            if name=='swift_retainCount':return self.swift[a]
            if name=='swift_deallocObject':del self.swift[a];return 0
            retain=name.lower().endswith('retain')
            self.swift[a]+=1 if retain else -1
            if self.swift[a]==0:del self.swift[a]
            return a if retain else 0
        if name=='MTLCopyAllDevices':
            # This runtime exposes one Vulkan adapter. Keep one identity
            # across enumeration and default-device queries.
            dev=self.service('MTLCreateSystemDefaultDevice',0,0,0,0,0,0,0,0)
            return self.objc.array_taking_ownership([dev])
        if name=='MTLCreateSystemDefaultDevice':
            if self.extension and getattr(self,'default_device',0) in self.objects:
                return self.ref(self.default_device,1)
            if not self.metal:self.metal=Metal(self.backend) if self.backend else Metal()
            native=self.metal.pick() if self.gpu is None else self.metal.pick(self.gpu)
            self.default_device=self.obj('MTLDevice',native)
            self.adapter_name=self.metal.name(native).decode()
            if self.extension:self.ref(self.default_device,1)
            return self.default_device
        if name=='malloc':return self.alloc(max(1,a))
        if name=='calloc':return self.alloc(max(1,a*b))
        if name=='free':return 0 # Arena storage is reclaimed at VM teardown.
        if name=='strlen':return len(self.cstring(a))
        if name=='strcmp':
            x,y=self.cstring(a),self.cstring(b)
            return (x>y)-(x<y)
        if name in ('memcpy','memmove','memset'):
            if 0<c<=4096:
                self.uc.mem_write(a,bytes([b&255])*c if name=='memset' else bytes(self.uc.mem_read(b,c)))
            elif c:
                self.copy_memory(a,b,c,name=='memset')
            return a
        no={'getpid':20,'write':4,'read':3,'close':6,'exit':1,'_exit':1,'_Exit':1,'gettimeofday':116}.get(name)
        if no is not None:
            v,err=self.syscall(no,a,b,c,d,*rest)
            return -1 if err else v
        raise NotImplementedError('import '+name)
    def _service(self,uc,pc,size,user):
        # World generation can run for seconds inside one guest callback.
        # Keep HWND responsive without re-entering the guest or its queues.
        # The timed scheduler already polls between slices, including loops
        # that never call a host service.
        if not self.timed_slices and self.window and self.window.input_enabled and self.window.hwnd:
            self._until_poll-=1
            if self._until_poll==0:
                self._until_poll=4096
                self.window.poll()
        name=self.imports[pc][1:]
        if getattr(self.extension,'arc_returns',False) and name!='objc_retainAutoreleasedReturnValue':
            self.extension.threads.current.pending_return=0
        if getattr(self.extension,'fork_state',None) is not None and name not in ('execv','execvp'):
            raise NotImplementedError('child must exec immediately after fork')
        self.events[name]+=1
        if self.scalar_math and name in self.scalar_math.calls:
            self.scalar_math.run(name)
            return
        if self.unary_imports and (handler:=self.unary_imports.get(name)):
            # Avoid fetching seven unused arguments and formatting diagnostic
            # strings for every successful allocation in a large scene.
            if self._gate_read:
                err=self._gate_read(X0,self._gate_ptr)
                if err:raise u.UcError(err)
                arg=self._gate_reg.value
            else:arg=uc.reg_read(X0)
            try:
                result=handler(arg)
            except Exception:
                self.recent.append((hex(uc.reg_read(LR)),name,hex(arg)))
                raise
            if self._gate_read:
                self._gate_reg.value=result
                err=self._gate_write(X0,self._gate_ptr)
                if err:raise u.UcError(err)
            else:uc.reg_write(X0,result)
            return
        if self.frameworks and name.startswith('$ss6HasherV5_hash') and self._batch:
            # These two Swift scalar hash imports only use x0..x2. Preserve
            # original arguments for diagnostic failures, skip trace string
            # allocation on the successful hot path.
            n=3 if 'count' in name else 2
            err=self._batch(self._arg_ids,self._arg_ptrs,n)
            if err:raise u.UcError(err)
            if n==2 or self._arg_values[2]<=8:
                uc.reg_write(X0,self.abi.scalar_hash(name,*self._arg_values[:n]))
                return
        if name=='__stack_chk_fail':raise RuntimeError('guest stack check failed')
        if name=='__chkstk_darwin':
            # ARM64 clang passes the byte count in x9 and adjusts SP after
            # this call. Our guest stack is already committed. Preserve x0.
            end=uc.reg_read(SP)
            size=uc.reg_read(X0+9)
            base,limit=STACK,0x200000
            if self.extension:
                t=self.extension.threads.current
                base,limit=t.stack,t.size
            require(base<=end-size<=end<=base+limit,'guest stack overflow')
            return
        if self._batch:
            err=self._batch(self._arg_ids,self._arg_ptrs,9)
            if err:raise u.UcError(err)
            args=self._arg_values[:8]
            lr=self._arg_values[8]
        else:
            args=uc.reg_read_batch(self._arg_ids[:8])
            lr=uc.reg_read(LR)
        self.recent.append((hex(lr),name,*(hex(x) for x in args[:4])))
        if self.extension and name in self.extension.functions:
            value=self.extension.call(name,*args)
        else:value=self.service(name,*args)
        if value is not None:uc.reg_write(X0,value&MASK)
        if self.frameworks and getattr(self.callbacks,'deallocators',None):
            if not self.timed_slices and uc.reg_read(PC)==pc:
                uc.reg_write(PC,uc.reg_read(LR))
            self.callbacks.drain_deallocators()
    def syscall(self,nr,a,b,c,d,*rest):
        # No host file paths, arbitrary descriptors or network forwarding.
        self.events['sys.'+str(nr)]+=1
        if nr==1:self.exit_status=a&255;self.uc.emu_stop();return 0,0
        if nr==20:return getattr(self.extension,'pid',os.getpid()),0
        if nr==3:
            if a!=0:return 0,9
            if hasattr(self, 'stdin_stream'):
                raw = self.extension.read_bytes(self.extension.stdin, min(c, 1 << 20))
                if raw:self.uc.mem_write(b, raw)
                return len(raw), 0
            size=min(c,len(self.stdin))
            if size:self.uc.mem_write(b,bytes(self.stdin[:size]));del self.stdin[:size]
            return size,0
        if nr==4:
            if a not in (1,2):return 0,9
            stream=self.stdout if a==1 else self.stderr
            if c>1024**2-len(stream):return 0,22
            if c:stream.extend(self.uc.mem_read(b,c))
            return c,0
        if nr==6:return 0,9
        if nr==116:
            sec,nsec=divmod(clocks.realtime_ns(),10**9)
            if a:self.uc.mem_write(a,struct.pack('<qi4x',sec,nsec//1000))
            return 0,0
        if nr==197:
            if a or not b or b>16*1024**2 or d&0x1002!=0x1002 or c&~3:return 0,22
            size=(b+16383)&~16383
            if self.page+size>0x504000000:return 0,12
            ptr=self.page;self.page+=size
            self.uc.mem_map(ptr,size,c)
            self.maps[ptr]=size
            return ptr,0
        if nr==73:
            if not b or self.maps.get(a)!=(b+16383)&~16383:return 0,22
            self.uc.mem_unmap(a,self.maps.pop(a));return 0,0
        return 0,78 # Darwin ENOSYS
    def _trap(self,uc,no,user):
        if self._gate_read:
            err=self._gate_read(PC,self._gate_ptr)
            if err:raise u.UcError(err)
            pc=self._gate_reg.value
        else:pc=uc.reg_read(PC)
        if self.pending_graphics is not None and no == 2:
            name = self.imports.get(pc-4, '')[1:]
            if self.pending_graphics.interrupt(name, pc-4):
                return
        if self.timed_slices and no==2 and pc-4 in self.imports:
            self._service(uc,pc-4,4,user)
            # Stop at a completed trap (or the callback's redirected PC).
            # Asynchronous preemption in a translated block can replay a load.
            if time.monotonic() >= self.extension.threads.slice_end:
                uc.emu_stop()
            return
        require(no==2 and bytes(uc.mem_read(pc-4,4))==struct.pack('<I',0xd4001001),'unsupported CPU trap')
        n=uc.reg_read(X16)
        require(getattr(self.extension,'fork_state',None) is None,'direct syscall in fork child')
        args=[uc.reg_read(X0+i) for i in range(8)]
        try:v,err=self.syscall(n,*args)
        except u.UcError:v,err=0,14
        flags=uc.reg_read(NZCV)&~(1<<29)
        uc.reg_write(NZCV,flags|((1<<29) if err else 0))
        uc.reg_write(X0,err or v)
    def call(self,fn,*args):
        require(len(args)<=8,'too many arguments')
        pc=fn if isinstance(fn,int) else self.image.symbols[fn]
        for i in range(8):self.uc.reg_write(X0+i,args[i]&MASK if i<len(args) else 0)
        self.uc.reg_write(SP,getattr(self,'callback_stack',STACK+0x1fff00))
        self.uc.reg_write(LR,RETURN)
        self.exit_status=None
        # Full game callbacks can execute billions of instructions. Bound
        # them by wall clock without injecting a counter at every instruction.
        if self.extension:
            timeout=self.event_timeout or 10_000_000
            if self.deadline is not None:
                timeout=min(timeout,int((self.deadline-time.monotonic())*1e6))
                require(timeout>0,'guest execution timeout')
            self.extension.threads.run(pc,RETURN,timeout)
        elif self.event_timeout:
            self.uc.emu_start(pc,RETURN,timeout=self.event_timeout)
        else:
            self.uc.emu_start(pc,RETURN,timeout=(900_000_000 if self.frameworks else 10_000_000)
                              if pc==self.image.entry else 0,
                              count=2_000_000_000 if self.frameworks else 4_000_000)
        if self.exit_status is not None:return self.exit_status
        require(self.uc.reg_read(PC)==RETURN,'call exceeded execution limits')
        return self.uc.reg_read(X0)
    def main(self,argv):
        self.argv=list(argv)
        strings=[self.bytes(a.encode()+b'\0') for a in argv]
        envvars=[self.bytes((k+'='+v).encode()+b'\0') for k,v in
                 getattr(self.extension,'env',{}).items()]
        a=self.bytes(struct.pack('<'+'Q'*(len(strings)+len(envvars)+3),*strings,0,*envvars,0,0))
        env=a+8*(len(strings)+1)
        apple=env+8*(len(envvars)+1)
        if self.extension:
            if getattr(self.extension, 'environ_ptr', 0):
                self.uc.mem_write(self.extension.environ_ptr, struct.pack('<Q', env))
            else:
                self.extension.environ_ptr=self.bytes(struct.pack('<Q',env))
            self.extension.argv_ptr=self.bytes(struct.pack('<Q',a))
            self.extension.argc_ptr=self.bytes(struct.pack('<I',len(strings)))
        for init in getattr(self.image,'initializers',()):
            self.call(init,len(strings),a,env,apple)
            if self.exit_status is not None:return self.exit_status
            self.initialized+=1
        self.entered_main=True
        return self.call(self.image.entry,len(strings),a,env,apple)&0xffffffff
    def close(self):
        self.closing=True
        jobs = getattr(getattr(self.extension, 'threads', None), 'metal_jobs', None)
        if jobs:
            jobs.close()
        if self.extension:self.extension.close()
        if self.window:self.window.close()
        if self.audio:self.audio.close()
        if self.encoder:self.encoder.close()
        if self.pipeline:self.pipeline.close()
        if self.metal_abi:self.metal_abi.close()
        if self.foundation:self.foundation.close()
        if self.metal:
            for kind,h,rc in reversed(list(self.objects.values())):
                if kind in ('MTLDevice','MTLLibrary','MTLFunction'):self.metal.destroy(h)
        self.objects.clear()


if __name__=='__main__':
    vm=Darwin(sys.argv[1])
    try:sys.exit(vm.main(sys.argv[1:]))
    finally:
        sys.stdout.buffer.write(vm.stdout)
        sys.stderr.buffer.write(vm.stderr)
        vm.close()
