"""Guest Swift 5 layouts and bridges needed by the startup path.
No guest pointers are passed to Windows Swift. Its DLL is used for scalar
hashing and formatting Double values into a host-owned buffer.
"""
import ctypes as ct
from functools import lru_cache
import os, struct, unicodedata, re
from pathlib import Path
from unicorn.arm64_const import UC_ARM64_REG_X0 as X, UC_ARM64_REG_X20 as SELF
from appkit import swift_text, swift_words
from image import require
import swift_fast

MASK=(1<<64)-1
DICT='s18_DictionaryStorageC'
ARR='s23_ContiguousArrayStorageC'
PLAN='10PebbleCore13StructurePlanV'
BE_VALUE='10PebbleCore7BEValueO'
N='10Foundation12NotificationV'
SPAWN='SS3mob_Sd6weightSi7minPackSi03maxD0t'
class SwiftABI:
    def __init__(self,vm):
        self.vm=vm
        self.uc=vm.uc
        self.symbols={}
        self.types={}
        self.metas={}
        self.empty={}
        self.hashers={}
        self.access={}
        self.immortal=set()
        self.weak={}
        self.unowned={}
        self.deallocating=set()
        self.realizing=[]
        self.stack_objects=set()
        self.descriptors={}
        self.local_descriptors={v:k[3:-2] for k,v in vm.image.symbols.items()
                                if k.startswith('_$s') and k.endswith('Mn')}
        self.local_metadata={vm.image.symbols['_$s'+ty+'N']:p for p,ty in self.local_descriptors.items()
                             if '_$s'+ty+'N' in vm.image.symbols}
        self.tables={}
        self.vwt_entries=['buffer_copy','destroy','copy','assign_copy','take','assign_take',
                          'enum_get','enum_store','enum_tag','enum_project','enum_inject']
        self.layout={
            's4Int8V':(1,1,0,0),'s5UInt8V':(1,1,0,0),'Sb':(1,1,0,254),
            's6UInt16V':(2,2,1,0),'s5Int16V':(2,2,1,0),
            's6UInt32V':(4,4,3,0),'s5Int32V':(4,4,3,0),'Sf':(4,4,3,0),
            'Si':(8,8,7,0),'Su':(8,8,7,0),'s5Int64V':(8,8,7,0),'Sd':(8,8,7,0),
            'SS':(16,16,0x10007,4096),'SW':(16,16,7,0),'SO':(8,8,0x10007,2045),
            's6UInt16V_SSt':(24,24,0x10007,0),'SS_SSt':(32,32,0x30007,0),
            'SS_Sdt':(24,24,0x10007,0),
            'SS_ypt':(48,48,0x30007,0),
            'SS_SiSbt':(25,32,0x30007,0),
            'SS_SSSit':(40,40,0x30007,0), # (String,String,Int) PackUI sheet descriptors
            'Si5count_Sd2mst':(16,16,7,0),
            'SS3key_Si5count_Sd2mst5valuet':(32,32,0x30007,0),
            'Si3key_10PebbleCore15BlockEntityDataC5valuet':(16,16,0x10007,0),
            'SO5world_Si4timeyyc2fnt':(32,32,0x30007,0),
            's5Int64V3key_10PebbleCore5ChunkC1cSi1dt':(24,24,0x10007,0),
            's5SIMD3VySfG':(16,16,15,0),
            's5SIMD4VySfG':(16,16,15,0),
            's15CollectionOfOneVys5UInt8VG':(1,1,0,0),
            's5SIMD3VySfG_A2Bt':(48,48,0x2000f,0),
            's5SIMD4VySfG_A3Bt':(64,64,0x2000f,0),
            '6Pebble10SectionGPUC3gpu_s5SIMD3VySfG3relSf4distt':(36,48,0x3000f,0),
            'SSSg':(16,16,0x10007,4095),
            's6UInt64V':(8,8,7,0),
            'yp':(32,32,0x30007,4096),'ypSg':(32,32,0x30007,4095),
            '10Foundation3URLVSg':(8,8,0x10007,2044),
            'SS6output_Si5countt':(24,24,0x10007,0),
            'Si1w_Si1hSaySSSgG4gridSS3outSi5countt':(48,48,0x30007,0),
            'SaySSG6inputs_SS3outSi5countt':(32,32,0x30007,0),
            SPAWN:(40,40,0x30007,0),
            N:(56,56,0x30007,4096),'10Foundation3URLV':(8,8,0x10007,2045),
            '10Foundation6LocaleV':(8,8,0x10007,2045),'10Foundation6LocaleVSg':(8,8,0x10007,2044),
            '8Dispatch0A4TimeV':(8,8,7,0),'8Dispatch0A3QoSV':(16,16,7,250),
            '8Dispatch0A13WorkItemFlagsV':(8,8,7,0),
            'So17OS_dispatch_queueC8DispatchE10AttributesV':(8,8,7,0),
            'So17OS_dispatch_queueC8DispatchE20AutoreleaseFrequencyO':(1,1,0x200000,253),
        }
        self.functions=set("""
            swift_getTypeByMangledNameInContext2 swift_getTypeByMangledNameInContextInMetadataState2
            swift_getObjectType swift_getObjCClassMetadata swift_getObjCClassFromMetadata
            swift_initStaticObject swift_initStackObject swift_allocObject swift_arrayDestroy
            swift_arrayInitWithCopy swift_arrayInitWithTakeFrontToBack swift_arrayInitWithTakeBackToFront
            swift_retain swift_release swift_retain_n swift_release_n swift_bridgeObjectRetain
            swift_bridgeObjectRelease swift_bridgeObjectRetain_n swift_bridgeObjectRelease_n
            swift_unknownObjectRetain swift_unknownObjectRelease swift_unknownObjectRetain_n
            swift_unknownObjectRelease_n swift_retainCount swift_deallocObject
            swift_setDeallocating swift_deallocClassInstance swift_deallocUninitializedObject
            swift_unknownObjectWeakInit swift_unknownObjectWeakAssign swift_unknownObjectWeakDestroy
            swift_unknownObjectWeakLoadStrong swift_weakInit swift_weakAssign swift_weakDestroy swift_weakLoadStrong
            swift_errorRetain swift_errorRelease swift_getWitnessTable swift_once swift_beginAccess swift_endAccess
            _swift_stdlib_strtod_clocale
            swift_unownedRetain swift_unownedRetainStrong swift_unownedRelease
            swift_isEscapingClosureAtFileLocation
            swift_isUniquelyReferenced_native swift_isUniquelyReferenced_nonNull_native
            swift_isUniquelyReferenced_nonNull_bridgeObject
            $ss6HasherV5_hash4seed5bytes5countS2i_s6UInt64VSitFZ
            $ss6HasherV5_hash4seed_S2i_s6UInt64VtFZ
            $ss6HasherV5_seedABSi_tcfC $sSS4hash4intoys6HasherVz_tF $ss6HasherV9_finalizeSiyF
            $ss6HasherV8_combineyySuF $ss6HasherV8_combineyys5UInt8VF $ss6HasherV8_combineyys6UInt64VF
            $ss27_stringCompareWithSmolCheck__9expectingSbs11_StringGutsV_ADs01_G16ComparisonResultOtF
            $sSa28_allocateBufferUninitialized15minimumCapacitys06_ArrayB0VyxGSi_tFZ
            $sSS10FoundationE19_bridgeToObjectiveCSo8NSStringCyF
            $sSS10FoundationE36_unconditionallyBridgeFromObjectiveCySSSo8NSStringCSgFZ
            $sSD10FoundationE36_unconditionallyBridgeFromObjectiveCySDyxq_GSo12NSDictionaryCSgFZ
            $s10Foundation12NotificationVMa
            $s10Foundation12NotificationV36_unconditionallyBridgeFromObjectiveCyACSo14NSNotificationCSgFZ
            $sSaMa
            $s10Foundation6LocaleVMa
            swift_getForeignTypeMetadata swift_getSingletonMetadata swift_updateClassMetadata2
            lab_singleton_done $sSqMa
            $ss018_bridgeAnyObjectToB0yypyXlSgF swift_dynamicCast
            $ss22_minimumMergeRunLengthyS2iF
            $ss28__ContiguousArrayStorageBaseCMa swift_dynamicCastClass swift_dynamicCastObjCClass
            $ss13_decodeScalar_10startingAts7UnicodeO0B0V_Si12scalarLengthtSRys5UInt8VG_SitF
            $s10Foundation22_convertNSErrorToErrorys0E0_pSo0C0CSgF swift_willThrow
        """.split())
        self.functions.update('lab_vwt_'+x for x in self.vwt_entries)
        self.lib=None
        # Cache only pure scalar overloads keyed by their seed and all
        # value bits. Pointer-based hashing must always see current bytes.
        self.scalar_hash=lru_cache(maxsize=32768)(self.hashfn)
        from collections_abi import Collections
        from strings_abi import StringABI
        self.extensions=[Collections(self),StringABI(self)]
        self.ref_offsets={'SS':(8,),'SJ':(8,),'Ss':(24,),'s6UInt16V_SSt':(16,),SPAWN:(8,),
                             'SS_SSt':(8,24),'SS_Sdt':(8,),'SSSg':(8,),
                             'SS6output_Si5countt':(8,),'Si1w_Si1hSaySSSgG4gridSS3outSi5countt':(16,32),
                             'SaySSG6inputs_SS3outSi5countt':(0,16)}
        self.layout['So19NSRegularExpressionC']=(8,8,0x10007,2045)
        self.layout['s28__ContiguousArrayStorageBaseC']=(8,8,0x10007,2045)
        self.ref_offsets['6Pebble9RGBAImageV']=(16,)
        self.ref_offsets['SS_SSSit']=(8,24)
        self.ref_offsets['SS_SiSbt']=(8,)
        self.ref_offsets['SS_ypt']=(8,)
        self.ref_offsets['Si3key_10PebbleCore15BlockEntityDataC5valuet']=(8,)
        # ObjectIdentifier and the function PC are non-owning.
        self.ref_offsets['SO5world_Si4timeyyc2fnt']=(24,)
        self.ref_offsets['s5Int64V3key_10PebbleCore5ChunkC1cSi1dt']=(8,)
        self.ref_offsets['SS3key_Si5count_Sd2mst5valuet']=(8,)
        self.ref_offsets['6Pebble10SectionGPUC3gpu_s5SIMD3VySfG3relSf4distt']=(0,)
        # EntityRef is class-constrained. Its existential owns the object
        # in word zero and carries a non-owning protocol witness in word one.
        protocol='10PebbleCore9EntityRef'
        descriptor=vm.image.symbols.get('_$s'+protocol+'Mp')
        if descriptor:
            self.descriptors[descriptor]=protocol
            self.layout[protocol+'_p']=(16,16,0x10007,2045)
            self.ref_offsets[protocol+'_p']=(0,)
        # Thick Swift functions consist of the entry PC and a retained context.
        # The function itself always executes as guest code.
        for signature in ('yyc','y10PebbleCore5WorldC_10PebbleCore15BlockEntityDataCtc',
                          'y10PebbleCore5WorldC_S4itc','y10PebbleCore5WorldC_S7itc',
                          '10PebbleCore6EntityC10PebbleCore5WorldCc','y10PebbleCore1TCc'):
            self.layout[signature]=(16,16,0x10007,4096)
            self.ref_offsets[signature]=(8,)
        for module in self.extensions:self.functions.update(module.functions)

    def put(self,p,fmt,*v):self.uc.mem_write(p,struct.pack('<'+fmt,*v))
    def get(self,p,fmt='Q'):return struct.unpack('<'+fmt,self.uc.mem_read(p,struct.calcsize('<'+fmt)))[0]
    def reg(self,i):return self.uc.reg_read(X+i)
    def pair(self,a,b):self.uc.reg_write(X+1,b);return a
    def swift_string(self,a,b):return swift_text(self.vm,a,b)
    def string(self,s):return swift_words(self.vm,s)
    def meta(self,name):
        if name in self.metas:return self.metas[name]
        if name.endswith('CSg') and name[:-2] in self.layout:
            self.layout[name]=(8,8,0x10007,2044)
        if name not in self.layout and name.endswith('t'):
            # Two-field unlabeled tuples, with natural alignment and no
            # padding after the last field until the next stride.
            for left in tuple(self.layout):
                if not name.startswith(left+'_'):continue
                right=name[len(left)+1:-1]
                if right not in self.layout and right.startswith(('Say','SDy','Shy')) and right.endswith('G'):
                    self.meta(right)
                if right not in self.layout:continue
                ls,_,lf,_=self.layout[left]
                rs,_,rf,_=self.layout[right]
                mask=max(lf&255,rf&255)
                off=(ls+(rf&255))&~(rf&255)
                size=off+rs
                flags=mask|((lf|rf)&0x110000)|(0x20000 if size>24 else 0)
                for t in (left,right):
                    if self.layout[t][2]&0x10000 and self.layout[t][1]==8:
                        self.ref_offsets.setdefault(t,(0,))
                if any(self.layout[t][2]&0x10000 and t not in self.ref_offsets for t in (left,right)):
                    break
                self.layout[name]=(size,(size+mask)&~mask,flags,0)
                if flags&0x10000:
                    self.ref_offsets[name]=self.ref_offsets.get(left,())+tuple(
                        off+i for i in self.ref_offsets.get(right,()))
                break
        if name not in self.layout:
            if name.startswith((ARR+'y',DICT+'y','Say','SDy','Shy','s11_SetStorageCy','__Empty','s17_NativeDictionaryVy','s10_NativeSetVy')):
                self.layout[name]=(8,8,0x10007,2045)
            else:raise NotImplementedError('Swift layout '+repr(name))
        sz,stride,flags,extra=self.layout[name]
        table=self.vm.alloc(112)
        for i,key in enumerate(self.vwt_entries):
            self.put(table+(8*i if i<8 else 88+8*(i-8)),'Q',self.symbols['_lab_vwt_'+key])
        self.put(table+64,'QQII',sz,stride,flags,extra)
        p=self.vm.alloc(112)+16
        kind=0x202 if name.endswith('Sg') else 0x201 if name.endswith('O') else 0x301 if name.endswith('t') else 0x200
        self.put(p-8,'QQ',table,kind)
        self.metas[name]=p
        self.types[p]=name
        return p
    def bind(self,stubs):
        self.symbols=stubs
        # This import is called per color byte by the guest's animation
        # interpolation. Run the query as ARM64 in our own import page.
        # swift_initStackObject/allocate write 3 for a unique strong ref.
        # Shared and immortal objects have different bits at +8. Keep the
        # guarded Python path for the nullable and bridge-object variants.
        from runtime import GATE
        unique=GATE+0x8000
        self.put(unique,'5I',
                 0xb4000080, # cbz x0, ret
                 0xf9400409, # ldr x9, [x0, #8]
                 0xf1000d3f, # cmp x9, #3
                 0x1a9f17e0, # cset w0, eq
                 0xd65f03c0) # ret
        stubs['_swift_isUniquelyReferenced_nonNull_native']=unique
        swift_fast.install(self,stubs)
        for name,ty in [('Bi64_', 's6UInt64V'),('Bi32_', 's6UInt32V'),('Bb','SO')]:
            stubs['_$s'+name+'WV']=self.get(self.meta(ty)-8)
        for name in sorted(set(self.vm.image.binds.values())):
            if name.startswith('_$s') and name.endswith('N') and name[3:-1] in self.layout:
                stubs[name]=self.meta(name[3:-1])-(8 if name in ('_$sypN','_$syXlN') else 0)
            if name.startswith('_$s') and name.endswith('Mn') and name[3:-2] in {*self.layout,ARR,DICT,'s11_SetStorageC','s17_NativeDictionaryV','s10_NativeSetV'}:
                # Symbolic references consumed by the mangled-name reader only.
                addr=self.vm.alloc(32)
                self.descriptors[addr]=name[3:-2]
                stubs[name]=addr
            if name in ('_$ss5SIMD3VMn','_$ss5SIMD4VMn'):
                stubs[name]=self.vm.alloc(32)
                self.descriptors[stubs[name]]=name[3:-2]
            if name in ('_$ss16PartialRangeFromVMn','_$ss15CollectionOfOneVMn'):
                stubs[name]=self.vm.alloc(32)
                self.descriptors[stubs[name]]=name[3:-2]
            if name=='_$ss7CVarArgMp':
                stubs[name]=self.vm.alloc(32)
                self.descriptors[stubs[name]]='s7CVarArg'
            if name in ('_$sSSSHsWP','_$sxSgSHsSHRzlMc','_$sSayxGSTsMc','_$s8Dispatch0A13WorkItemFlagsVs10SetAlgebraAAMc',
                        '_$sxSgSEsSERzlMc','_$sxSgSesSeRzlMc','_$sSayxGSEsSERzlMc','_$sSayxGSesSeRzlMc',
                        '_$ss15CollectionOfOneVyxG10Foundation15ContiguousBytesADs5UInt8VRszlMc',
                        '_$sSsSTsMc','_$sSsSysMc','_$sSSSysMc','_$sSSSlsMc','_$sSSSTsMc',
                        '_$sSSs7CVarArg10FoundationMc','_$sSiSzsMc',
                        '_$sSayxGSKsMc','_$sSayxGSlsMc','_$sSayxGSMsMc','_$sSis23CustomStringConvertiblesWP',
                        '_$ss5Int32Vs23CustomStringConvertiblesWP','_$ss6UInt32Vs23CustomStringConvertiblesWP',
                        '_$ss26DefaultStringInterpolationVs16TextOutputStreamsWP','_$sSSs25LosslessStringConvertiblesWP',
                        '_$sSSSTsWP','_$ss16PartialRangeFromVyxGSXsMc',
                        '_$sSo17OS_dispatch_queueC8DispatchE10AttributesVs10SetAlgebraACMc'):
                addr=self.vm.alloc(16)
                stubs[name]=addr
                self.descriptors[addr]=name[1:]
        for what,sym in [('array','ArrayStorage'),('dictionary','DictionarySingleton'),('set','SetSingleton')]:
            p=self.vm.alloc(96)
            self.put(p,'QQQQ',self.meta('__Empty'+what),0x80000004,0,0)
            if what!='array':
                self.put(p+48,'QQQ',p+80,p+80,0xfffffffffffffffe)
                if what=='set':self.put(p+56,'Q',0xfffffffffffffffe)
            self.empty[what]=p
            stubs['__swiftEmpty'+sym]=p
            self.immortal.add(p)
    def local_type(self,addr):
        ty=self.local_descriptors.get(addr)
        if not ty:raise NotImplementedError('Swift local descriptor '+hex(addr))
        if ty in self.layout:return ty
        # Fully instantiated local value types carry a real, fixed-size value
        # witness table in this Mach-O. Never guess a field stride from the name.
        sym=self.vm.image.symbols
        prefix='_$s'+ty
        w=sym.get(prefix+'WV')
        if w and ty.endswith(('V','O')):
            size,stride,flags,extra=struct.unpack('<QQII',self.uc.mem_read(w+64,24))
            require(0<=size<=stride<=1048576 and stride>0 and not flags&0x400000,
                    'incomplete layout '+ty)
            self.layout[ty]=(size,stride,flags,extra)
            if ty=='10PebbleCore14EnchantmentDefV':
                require((size,stride)==(120,120),'unexpected EnchantmentDef layout')
                # Three strings, two closure contexts and a String? group.
                self.ref_offsets[ty]=(8,24,56,80,96,112)
            if ty=='10PebbleCore9ModelPartV':
                require((size,stride)==(72,72),'unexpected ModelPart layout')
                self.ref_offsets[ty]=(8,64)
            if ty=='10PebbleCore13SectionMesherC8MaskDataV':
                require((size,stride)==(48,48),'unexpected MaskData layout')
                self.ref_offsets[ty]=(8,16,24)
            if ty==BE_VALUE:
                # BEValue.wxx reads the byte after the 16-byte payload.
                # Only .str (tag 1) has a second-word object reference.
                require((size,stride,extra)==(17,24,253),'unexpected BEValue layout')
                self.ref_offsets[ty]=(8,)
            if ty==PLAN:
                # The guest's getEnumTagSinglePayload and optional destroy
                # both use the String object's word at +8 for the nil case.
                base=sym[prefix+'N']
                require((size,stride)==(73,80) and extra>0 and
                        [self.get(base+16+4*i,'I') for i in range(3)]==[0,16,24],
                        'unexpected StructurePlan layout')
                self.layout[ty+'Sg']=(size,stride,flags|0x200000,extra-1)
                self.ref_offsets[ty]=self.ref_offsets[ty+'Sg']=(8,16)
            meta=sym.get(prefix+'N',sym.get(prefix+'Mf',0)+8)
            if meta>8 and self.get(meta-8)==w and self.get(meta+8)==addr:
                self.types[meta]=ty
                self.metas[ty]=meta
        if ty.endswith('C') and prefix+'N' in sym:
            p=sym[prefix+'N']
            self.layout[ty]=(8,8,0x10007,2045)
            self.metas[ty]=p
            self.types[p]=ty
        return ty
    def element_type(self,meta):
        # Generic array imports can receive a direct metadata address even
        # when the guest has never requested the type by mangled name.
        if meta not in self.types and meta in self.local_metadata:
            self.local_type(self.local_metadata[meta])
        return self.types.get(meta)
    def decode_type(self,p,n):
        require(0<n<4096,'bad mangling size')
        s=bytes(self.uc.mem_read(p,n));i=0;out=''
        while i<n:
            tag=s[i];i+=1
            if tag in (1,2):
                dest=p+i+struct.unpack_from('<i',s,i)[0]
                i+=4
                if tag==2:
                    target=self.get(dest)
                    name=self.descriptors.get(target)
                    if not name and target in self.local_descriptors:name=self.local_type(target)
                    if not name:raise NotImplementedError('Swift symbolic ref '+str(self.vm.image.binds.get(dest,hex(dest))))
                else:
                    name=self.local_type(dest)
                out+=name
            elif 32<=tag<=126:out+=chr(tag)
            else:raise NotImplementedError('Swift mangling tag '+str(tag))
        # The pair of images in [Int: (RGBAImage, RGBAImage)] uses the
        # substitution for the second symbolic reference in this mangling.
        image='6Pebble9RGBAImageV'
        if out==DICT+'ySi'+image+'_ABtG':
            pair=image+'_'+image+'t'
            self.meta(pair)
            return DICT+'ySi'+pair+'G'
        return re.sub(r'S2([Siudfb])',r'S\1S\1',out)
    def allocate(self,meta,size,mask):
        require(size>=16 and mask<=65535,'Swift object size or alignment')
        p=self.vm.alloc(size,max(16,mask+1))
        self.put(p,'Q',meta)
        self.vm.swift[p]=1
        return p
    def array(self,element,capacity,count=0):
        require(0<=count<=capacity,'array bounds')
        self.meta(element)
        size,stride,flags,_=self.layout[element]
        p=self.allocate(self.meta(ARR+'y'+element+'G'),32+stride*capacity,15)
        self.put(p+16,'QQ',count,capacity*2)
        return p
    def dictionary(self,meta,n):
        name=self.types.get(meta,'')
        require(name.startswith(DICT+'y'),'dictionary metadata expected: '+name)
        parts=name[len(DICT)+1:-1]
        pairs=[(k,parts[len(k):]) for k in self.layout if parts.startswith(k) and parts[len(k):] in self.layout]
        if len(pairs)!=1:raise NotImplementedError('dictionary '+name)
        k,v=pairs[0]
        require(0<=n<=1048576,'dictionary capacity')
        scale=max(1,((n*4+2)//3-1).bit_length());buckets=1<<scale
        bitmap=8*((buckets+63)//64)
        p=self.allocate(meta,64+bitmap,15)
        keys=self.vm.alloc(self.layout[k][1]*buckets); vals=self.vm.alloc(self.layout[v][1]*buckets)
        self.put(p+16,'6Q',0,buckets*3//4,scale,int.from_bytes(os.urandom(8),'little'),keys,vals)
        if buckets<64:self.put(p+64,'Q',MASK^((1<<buckets)-1))
        return p
    def ref(self,p,delta):
        if not p or p in self.immortal:return p
        require(p not in self.deallocating,'reference to object during deallocation')
        if p in self.vm.objects:return self.vm.ref(p,delta)
        if p not in self.vm.swift:raise NotImplementedError('unknown reference '+hex(p))
        rc=self.vm.swift[p]+delta
        require(rc>=0,'Swift over-release')
        if rc:
            self.vm.swift[p]=rc
        else:
            if self.vm.metal_abi and self.types.get(self.get(p))==ARR+'ySo9MTLBuffer_p3buf_Si5slicetG':
                self.vm.metal_abi.destroy_staged(p)
            self.put(p+8,'Q',0x100000003)
            del self.vm.swift[p]
        return p
    def unique(self,addr):
        return int(self.vm.swift.get(addr)==1 and addr not in self.immortal)
    def hashfn(self,name,*args):
        if self.lib is None:
            self.lib=ct.CDLL(str(Path(__file__).resolve().parents[1]/'build/swiftCore.dll'))
        fn=getattr(self.lib,name)
        fn.argtypes=[ct.c_uint64]*len(args)
        fn.restype=ct.c_uint64
        return fn(*args)
    def string_slot(self,p,key):
        """Claim a linear-probed bucket with the same seed and bytes as Swift.String.hash."""
        mask=(1<<self.get(p+32,'B'))-1
        raw=unicodedata.normalize('NFC',key).encode()+b'\xff'
        buf=ct.create_string_buffer(raw)
        start=ct.addressof(buf)
        i=self.hashfn('$ss6HasherV5_hash4seed5bytesS2i_SWtFZ',self.get(p+40),start,start+len(raw))&mask
        while self.get(p+64+i//8,'B')&(1<<(i%8)):i=(i+1)&mask
        self.put(p+64+i//8,'B',self.get(p+64+i//8,'B')|(1<<(i%8)))
        self.put(self.get(p+48)+i*16,'QQ',*self.string(key))
        return i
    def bridge_dictionary(self,source,keys,values):
        items=self.vm.handle(source,'NSDictionary') if source else {}
        if not items:return self.empty['dictionary']
        if self.types.get(keys)!='SS' or self.types.get(values)!='SS':
            raise NotImplementedError('unsupported NSDictionary bridge types')
        require(len(items)<=4096,'too many bridged string pairs')
        strings={}
        for k,v in items.items():
            if type(v)==int:v=self.vm.kit.string(v)
            require(type(k)==type(v)==str,'expected string dictionary')
            canonical=unicodedata.normalize('NFC',k)
            require(canonical not in strings,'duplicate Swift.String key')
            strings[canonical]=(k,v)
        p=self.dictionary(self.meta(DICT+'ySSSSG'),len(strings))
        for k,v in strings.values():
            i=self.string_slot(p,k)
            self.put(self.get(p+56)+i*16,'QQ',*self.string(v))
        self.put(p+16,'Q',len(strings))
        return p
    def store_any(self,ptr,value,depth=0):
        # Inline Swift.Any for the JSON scalar and dictionary types used
        # by NSJSONSerialization. Populate Swift's native hash buckets so
        # the unmodified guest performs the subsequent lookup and cast.
        require(depth<24,'JSON recursion limit')
        if value is None:
            # NSNull has object identity in an untyped JSON array.
            obj=self.vm.foundation._new('NSNull',{})
            self.put(ptr,'4Q',obj,0,0,self.meta('yXl'))
        elif type(value)==float:
            self.put(ptr,'dQQQ',value,0,0,self.meta('Sd'))
        elif type(value)==bool:
            self.put(ptr,'4Q',int(value),0,0,self.meta('Sb'))
        elif isinstance(value,list):
            require(len(value)<=16384,'too many JSON items')
            p=self.array('yp',len(value),len(value))
            for i,item in enumerate(value):self.store_any(p+32+i*32,item,depth+1)
            self.put(ptr,'4Q',p,0,0,self.meta('SayypG'))
        elif type(value)==int:
            require(-(1<<63)<=value<1<<63,'JSON Int range')
            self.put(ptr,'qQQQ',value,0,0,self.meta('Si'))
        elif isinstance(value,str):
            self.put(ptr,'4Q',*self.string(value),0,self.meta('SS'))
        elif isinstance(value,dict):
            require(len(value)<=4096,'too many JSON keys')
            p=self.dictionary(self.meta(DICT+'ySSypG'),len(value))
            self.put(ptr,'4Q',p,0,0,self.meta('SDySSypG'))
            for key,child in value.items():
                i=self.string_slot(p,key)
                self.store_any(self.get(p+56)+i*32,child,depth+1)
            self.put(p+16,'Q',len(value))
        else:raise NotImplementedError('unsupported JSON type '+type(value).__name__)
    def active_offsets(self,ty,ptr):
        if ty==PLAN+'Sg' and not self.get(ptr+8):return ()
        if ty=='SS_ypt':
            # The Any after the key holds 24 inline bytes plus metadata.
            meta=self.get(ptr+40)
            payload=self.types.get(meta)
            if payload not in self.layout or self.layout[payload][0]>24:
                raise NotImplementedError('unsupported String/Any payload '+str(payload or hex(meta)))
            size,_,flags,_=self.layout[payload]
            if not flags&0x10000:return (8,)
            if payload in self.ref_offsets:
                return (8,)+tuple(16+i for i in self.active_offsets(payload,ptr+16))
            if size==8:return (8,16)
            raise NotImplementedError('String/Any references '+payload)
        if ty in (BE_VALUE,'SS_'+BE_VALUE+'t'):
            off=0 if ty==BE_VALUE else 16
            tag=self.get(ptr+off+16,'B')
            require(tag<3,'invalid BEValue tag')
            if tag!=1:return (8,) if off else ()
        return self.ref_offsets[ty]
    def value_op(self,op,a,b,c,d):
        meta=b if op in ('destroy','enum_tag','enum_project') else d if op=='enum_store' else c
        ty=self.types.get(meta)
        if not ty:raise NotImplementedError('VWT '+op+' '+hex(meta))
        sz,_,flags,_=self.layout[ty]
        if op=='buffer_copy':
            if sz>24:raise NotImplementedError('out-of-line existential '+ty)
            op='copy'
        if ty=='10Foundation3URLV':
            if op=='enum_store' and c==1 and b in (0,1):
                if b:self.put(a,'Q',0)
                return 0
            if op=='enum_get' and b==1:return int(not self.get(a))
        if ty in ('10Foundation6LocaleV','10Foundation6LocaleVSg'):
            # Locale is a projected reference. The default-locale search
            # in the guest constructs an Optional.none via storeEnumTagSinglePayload.
            if op=='enum_store' and b==1 and c==1:
                self.put(a,'Q',0)
                return 0
            if op=='enum_get' and b==1:return int(not self.get(a))
            if op=='destroy' and not self.get(a):return 0
            if op in ('copy','take') and not self.get(b):
                self.put(a,'Q',0)
                return a
            raise NotImplementedError('non-default Locale '+op)
        if ty==PLAN+'Sg':
            if op=='enum_tag':return int(not self.get(a+8))
            if op=='enum_project':return 0
            if op=='enum_inject':
                require(b in (0,1),'invalid optional tag')
                if b:self.uc.mem_write(a,bytes(sz))
                return 0
        if op=='enum_inject':
            require(ty.endswith('AutoreleaseFrequencyO') and b<3,'enum tag')
            self.put(a,'B',b);return 0
        def adjust(ptr,delta):
            if not flags&0x10000:return
            if ty in ('yp','ypSg'):
                actual=self.get(ptr+24)
                if not actual and ty=='ypSg':return
                payload=self.types.get(actual,'')
                if self.layout.get(payload,(25,))[0]>24:
                    raise NotImplementedError('out-of-line Any '+payload)
                if delta<0:self.value_op('destroy',ptr,actual,0,0)
                else:
                    for off in (self.active_offsets(payload,ptr) if payload in self.ref_offsets else
                                (0,) if self.layout[payload][2]&0x10000 else ()):
                        ref=self.get(ptr+off)
                        if not ref>>63:self.ref(ref,1)
                return
            offsets=self.active_offsets(ty,ptr) if ty in self.ref_offsets else (0,) if ty==N or sz==8 else None
            if offsets is None:raise NotImplementedError(op+' '+ty)
            for off in offsets:
                ref=self.get(ptr+off)
                if not ref>>63:self.ref(ref,delta)
        if op=='destroy':
            adjust(a,-1)
            return 0
        if op in ('copy','take','assign_copy','assign_take'):
            if a==b:return a
            if op.endswith('copy'):adjust(b,1)
            if op.startswith('assign'):adjust(a,-1)
            self.uc.mem_write(a,bytes(self.uc.mem_read(b,sz)));return a
        raise NotImplementedError('VWT '+op+' '+ty)
    def call(self,name,a,b,c,d,e,f,g,h):
        vm=self.vm
        for module in self.extensions:
            if name in module.functions:
                result=module.call(name,a,b,c,d,e,f,g,h)
                if result is NotImplemented:raise NotImplementedError(name)
                return result
        if name.startswith('lab_vwt_'):return self.value_op(name[8:],a,b,c,d)
        if name=='_swift_stdlib_strtod_clocale':
            # Windows swiftCore has the same two-argument shim. Its result
            # is a pointer into the host copy, never a guest address.
            text=vm.text(a).encode('utf-8')
            src=ct.create_string_buffer(text)
            result=ct.c_double()
            if self.lib is None:
                self.lib=ct.CDLL(str(Path(__file__).resolve().parents[1]/'build/swiftCore.dll'))
            fn=self.lib._swift_stdlib_strtod_clocale
            fn.argtypes=[ct.c_char_p,ct.POINTER(ct.c_double)]
            fn.restype=ct.c_void_p
            end=fn(src,ct.byref(result))
            if not end:return 0
            consumed=end-ct.addressof(src)
            require(0<=consumed<=len(text),'invalid numeric end pointer')
            self.put(b,'d',result.value)
            return a+consumed
        if name=='$ss13_decodeScalar_10startingAts7UnicodeO0B0V_Si12scalarLengthtSRys5UInt8VG_SitF':
            require(c<b and a and b<=1<<32, 'UTF-8 scalar out of bounds')
            lead=self.get(a+c,'B')
            length=1 if lead<128 else 2 if lead<224 else 3 if lead<240 else 4
            require(c+length<=b,'truncated UTF-8 scalar')
            scalar=bytes(self.uc.mem_read(a+c,length)).decode('utf-8')
            return self.pair(ord(scalar),length)
        if name=='$ss28__ContiguousArrayStorageBaseCMa':
            return self.pair(self.meta('s28__ContiguousArrayStorageBaseC'),0)
        if name in ('swift_dynamicCastClass','swift_dynamicCastObjCClass'):
            if not a:return 0
            if self.types.get(b)=='s28__ContiguousArrayStorageBaseC':
                kind=self.types.get(self.get(a),'')
                return a if a==self.empty['array'] or kind.startswith(ARR+'y') else 0
            if b not in vm.objc.records:raise NotImplementedError('dynamic cast class '+hex(b))
            return a if any(r.address==b for r in vm.objc.hierarchy(vm.objc.class_of(a))) else 0
        if name=='$ss22_minimumMergeRunLengthyS2iF':
            require(a<1<<63,'negative collection length')
            if a<64:return a
            bits=a.bit_length()-6
            return (a+(1<<bits)-1)>>bits
        if name=='$ss018_bridgeAnyObjectToB0yypyXlSgF':
            self.store_any(self.reg(8),vm.foundation.json_object(a))
            return 0
        if name=='swift_dynamicCast':
            if self.types.get(c)=='SS8UTF8ViewV' and self.types.get(d)=='10Foundation15ContiguousBytes_p' and e==6:
                # UTF8View can have non-contiguous backing. No conformance
                # is installed, so Foundation must use the collection path.
                owner=self.get(b+8)
                if not owner>>63:self.ref(owner,-1)
                return 0
            if self.types.get(c)!='yp' or e not in (0,2,4,6):
                raise NotImplementedError('cast '+str(self.types.get(c,hex(c)))+' to '+str(self.types.get(d,hex(d))))
            source=self.get(b+24)
            if d==vm.objc.cls('NSNumber') and self.types.get(source) in ('Si','Sd','Sb'):
                fmt={'Si':'q','Sd':'d','Sb':'?'}[self.types[source]]
                self.put(a,'Q',vm.foundation._new('NSNumber',self.get(b,fmt)))
                return 1
            require(source in self.types and d in self.types,'unknown cast type')
            if source==d:
                self.value_op('take' if e&4 else 'copy',a,b,d,0)
                return 1
            if self.types[source]=='SayypG' and self.types[d] in ('SaySDySSypGG','SaySSG'):
                # JSONSerialization returns [Any]. Swift's conditional cast
                # succeeds only if every element has the requested type.
                element=self.types[d][3:-1]
                src=self.get(b)
                n=self.get(src+16)
                require(n<=16384,'oversized JSON array cast')
                meta=self.meta(element)
                if all(self.get(src+32+32*i+24)==meta for i in range(n)):
                    dst=self.array(element,n,n) if n else self.empty['array']
                    for i in range(n):
                        self.value_op('copy',dst+32+i*self.layout[element][1],src+32+32*i,meta,0)
                    self.put(a,'Q',dst)
                    if e&4:self.value_op('destroy',b,source,0,0)
                    return 1
            if e&2:self.value_op('destroy',b,source,0,0)
            return 0
        if name=='$sSqMa':
            return self.pair(self.meta(self.types[b]+'Sg'),0)
        if name=='swift_getSingletonMetadata':
            from runtime import LR
            ty=self.local_descriptors.get(b)
            if ty!='6Pebble12ResourcePackC':raise NotImplementedError('singleton '+str(ty))
            sym='_$s'+ty
            m=vm.image.symbols[sym+'N']
            cache=vm.image.symbols[sym+'Ml']
            if self.get(cache):return self.pair(self.get(cache),0)
            require(not self.realizing,'recursive singleton')
            self.realizing.append((self.uc.reg_read(LR),m,cache,ty))
            self.uc.reg_write(LR,self.symbols['_lab_singleton_done'])
            return vm.branch(vm.image.symbols[sym+'Mr'],m,0,0)
        if name=='swift_updateClassMetadata2':
            from dataclasses import replace
            require(self.realizing and self.realizing[-1][1]==a and b==256 and e==a+80,
                    'unsupported class metadata request')
            rec=vm.objc.records[a]
            require(c==len(rec.ivars)==10,'unexpected field count')
            cursor,alignment=16,7
            for i,(key,ivar) in enumerate(rec.ivars.items()):
                layout=self.get(d+i*8)
                size=self.get(layout)
                mask=self.get(layout+16,'I')&255
                require(mask in (0,1,3,7,15) and 0<size<=64,'invalid class field layout')
                cursor=(cursor+mask)&~mask
                require(not ivar.offset or ivar.offset==cursor,'field offset mismatch')
                sym='_$s'+self.realizing[-1][-1]+str(len(key))+key
                addr,=(v for k,v in vm.image.symbols.items() if k.startswith(sym) and k.endswith('vpWvd'))
                if not self.get(addr):self.put(addr,'Q',cursor)
                self.put(e+i*8,'Q',cursor)
                rec.ivars[key]=replace(ivar,offset=cursor,size=size)
                cursor+=size
                alignment=max(alignment,mask)
            rec.instance_size=cursor
            self.put(a+48,'IHH',cursor,alignment,0)
            return self.pair(0,0)
        if name=='lab_singleton_done':
            from runtime import LR
            lr,m,cache,ty=self.realizing.pop()
            require(not a and self.get(m+48,'I'),'incomplete singleton')
            self.uc.reg_write(LR,lr)
            self.put(cache,'Q',m)
            self.types[m]=ty
            self.metas[ty]=m
            self.layout[ty]=(8,8,0x10007,2045)
            return self.pair(m,0)
        if name=='$s10Foundation22_convertNSErrorToErrorys0E0_pSo0C0CSgF':
            if not a:raise NotImplementedError('missing NSError')
            vm.handle(a,'NSError')
            return vm.ref(a,1)
        if name=='swift_willThrow':
            vm.trace.append('swift_willThrow '+hex(self.reg(21)))
            return None
        if name=='swift_getForeignTypeMetadata':
            # The image carries the actual metadata and value witnesses for
            # imported C structs. Return the canonical guest address.
            for ty,size in [('So13simd_float4x4a',64),('So13simd_float3x3a',48),('So16os_unfair_lock_sV',4)]:
                if vm.image.symbols.get('_$s'+ty+'Mf',0)+16!=b:continue
                require(self.get(b)==0x200,'foreign struct kind')
                w=self.get(b-8)
                if w in getattr(vm,'unresolved',{}):
                    if size!=4:raise NotImplementedError('foreign value witnesses '+ty)
                    self.layout[ty]=(4,4,3,0)
                    return self.pair(self.meta(ty),0)
                layout=struct.unpack('<QQII',self.uc.mem_read(w+64,24))
                require(layout[:2]==(size,size),'foreign layout '+ty)
                self.types[b]=ty
                self.metas[ty]=b
                self.layout[ty]=layout
                return self.pair(b,0)
            raise NotImplementedError('foreign metadata '+hex(b))
        if name.startswith('swift_getTypeByMangledNameInContext'):
            state='MetadataState' in name
            p,n=(b,c) if state else (a,b)
            ty=self.decode_type(p,n)
            vm.recent.append('metadata '+ty)
            return self.meta(ty)
        if name=='swift_getObjCClassMetadata' or name=='swift_getObjCClassFromMetadata':
            require(a in vm.objc.records,'unknown ObjC metadata')
            if a==vm.objc.cls('NSNumber'):
                self.types[a]='So8NSNumberC'
                self.metas['So8NSNumberC']=a
                self.layout['So8NSNumberC']=(8,8,0x10007,2045)
            return a
        if name=='swift_getObjectType':
            return vm.objc.class_of(a) or self.get(a)
        if name=='swift_allocObject':return self.allocate(a,b,c)
        if name=='swift_initStackObject':
            self.put(b,'QQ',a,3)
            self.stack_objects.add(b)
            vm.swift[b]=1
            self.deallocating.discard(b)
            return b
        if name=='swift_initStaticObject':
            self.put(b,'QQ',a,0x80000004)
            self.immortal.add(b)
            return b
        if name=='swift_beginAccess':
            if not c&0x20:
                if any(addr==a and flags&1 for addr,flags in self.access.values()):
                    raise RuntimeError('conflicting Swift untracked read at '+hex(a))
                return 0
            require(b and b not in self.access,'duplicate Swift access token')
            if c&0x20:
                for address,flags in self.access.values():
                    if address==a and flags&0x20 and (flags|c)&1:
                        raise RuntimeError('conflicting Swift memory access at '+hex(a))
            self.access[b]=(a,c)
            if c&1:swift_fast.sync_writers(self)
            return 0
        if name=='swift_endAccess':
            require(a in self.access,'unbalanced Swift endAccess')
            if self.access.pop(a)[1]&1:swift_fast.sync_writers(self)
            return 0
        if name=='swift_once':
            if self.get(a)==MASK:return 0
            require(not self.get(a),'recursive once')
            self.put(a,'Q',MASK)
            return vm.branch(b,c)
        if name=='swift_getWitnessTable':
            desc=self.descriptors.get(a,'')
            # These local Codable conformances are consumed only by
            # the Foundation bridge. Bind the actual guest metadata and
            # witness descriptor instead of guessing a generic protocol.
            if not desc:
                local=self.element_type(b)
                if local not in ('10PebbleCore11WorldRecordV','10PebbleCore10EntityDataV',
                                 '10PebbleCore9ItemStackC','10PebbleCore12ActiveEffectV',
                                 '10PebbleCore15BlockEntityDataC'):
                    raise NotImplementedError('unknown Swift witness '+hex(a)+' for '+str(local))
                base='_$s'+local
                syms=vm.image.symbols
                for key in ('SEAAMc','SeAAMc'):
                    if a and a==syms.get(base+key) and b==syms.get(base+'N'):
                        self.local_type(syms[base+'Mn'])
                        desc=(base+key)[1:]
                        self.descriptors[a]=desc
                        break
            require(desc.endswith('Mc') and b in self.types,'unimplemented witness '+hex(a)+' '+hex(b))
            if (a,b) not in self.tables:
                ptr=vm.alloc(16);self.put(ptr,'QQ',a,b);self.tables[a,b]=ptr
            return self.tables[a,b]
        if name.startswith('swift_arrayInit'):
            if not c:return a
            ty=self.element_type(d)
            if not ty:raise NotImplementedError('arrayInit element '+hex(d))
            _,stride,flags,_=self.layout[ty]
            require(c*stride<=16*1024**2,'array too large')
            buf=bytes(self.uc.mem_read(b,c*stride))
            if flags&0x10000 and name.endswith('Copy'):
                if ty in self.ref_offsets:
                    for i in range(c):
                        for off in self.active_offsets(ty,b+i*stride):
                            ptr=struct.unpack_from('<Q',buf,i*stride+off)[0]
                            if not ptr>>63:self.ref(ptr,1)
                elif stride==8:
                    for ptr, in struct.iter_unpack('<Q',buf):self.ref(ptr,1)
                else:raise NotImplementedError('array copy '+ty)
            self.uc.mem_write(a,buf)
            return a
        if name=='swift_arrayDestroy':
            ty=self.element_type(c)
            require(b<=1048576,'invalid array count')
            if not b:return 0
            if ty in self.ref_offsets:
                for i in range(b):
                    pos=a+i*self.layout[ty][1]
                    for off in self.active_offsets(ty,pos):
                        ptr=self.get(pos+off)
                        if not ptr>>63:self.ref(ptr,-1)
            elif ty and self.layout[ty][2]&0x10000 and self.layout[ty][1]==8:
                for i in range(b):self.ref(self.get(a+i*8),-1)
            elif not ty or self.layout[ty][2]&0x10000:raise NotImplementedError('arrayDestroy '+str(ty))
            return 0
        if name.startswith('swift_unowned'):
            # Unowned references never keep a value alive. Storage in this
            # arena is not reused. A later promotion must check liveness.
            if not a or a in self.immortal:return a
            n=self.unowned.get(a,0)
            if name=='swift_unownedRelease':
                require(n>0,'unbalanced unowned release')
                if n==1:del self.unowned[a]
                else:self.unowned[a]=n-1
                return 0
            require(a in vm.swift and a not in self.deallocating,'expired Swift unowned reference')
            if name=='swift_unownedRetainStrong':
                require(n,'missing unowned reference')
                return self.ref(a,1)
            self.unowned[a]=n+1
            return a
        if name.startswith(('swift_weak','swift_unknownObjectWeak')):
            op=name.split('eak')[-1]
            if op=='LoadStrong':
                p=self.weak.get(a,0)
                return self.ref(p,1) if p in vm.objects or p in vm.swift else 0
            ptr=0 if op=='Destroy' else b
            self.weak[a]=ptr
            self.put(a,'Q',ptr);return a
        if name=='swift_isEscapingClosureAtFileLocation':
            # withoutActuallyEscaping checks that the temporary closure
            # context is unique again after dispatch_sync releases its copy.
            require(a in vm.swift and a not in self.deallocating,'invalid closure lifetime')
            return int(vm.swift[a]!=1)
        if name.startswith('swift_isUniquelyReferenced'):
            return self.unique(a)
        if name=='swift_retainCount':return vm.swift.get(a,0)
        if name=='swift_setDeallocating':
            require(vm.swift.get(a)==1 and a not in self.deallocating,'non-unique object deallocation')
            if a in self.stack_objects:
                self.stack_objects.remove(a)
                del vm.swift[a]
            else:self.deallocating.add(a)
            self.put(a+8,'Q',0x100000003)
            return 0
        if name in ('swift_deallocObject','swift_deallocClassInstance','swift_deallocUninitializedObject'):
            require(vm.swift.get(a)==1 and a not in self.immortal,'unknown/shared deallocation')
            if b:require(b<=vm.sizes.get(a,0),'class deallocation size')
            self.deallocating.discard(a)
            self.put(a+8,'Q',0x100000003)
            del vm.swift[a]
            return 0
        if name.startswith('swift_') and ('retain' in name.lower() or 'release' in name.lower()):
            inc='retain' in name.lower()
            n=b if name.endswith('_n') else 1
            if not (name.startswith('swift_bridge') and a>>63):self.ref(a,n if inc else -n)
            return a if inc else 0
        if name.startswith('$sSa28_allocateBuffer'):
            if not self.element_type(b):raise NotImplementedError('array element metadata '+hex(b))
            return self.array(self.types[b],a)
        if name=='$sSaMa':
            return self.pair(self.meta('Say'+self.types[b]+'G'),0)
        if name.startswith('$ss6HasherV5_hash'):
            require('count' not in name or c<=8,'too many hash bytes')
            return self.scalar_hash(name,*((a,b,c) if 'count' in name else (a,b)))
        if name=='$ss6HasherV5_seedABSi_tcfC':
            self.hashers[self.reg(8)]=(a,bytearray());return 0
        if name=='$sSS4hash4intoys6HasherVz_tF':
            self.hashers[a][1].extend(unicodedata.normalize('NFC',self.swift_string(b,c)).encode()+b'\xff');return 0
        if name.startswith('$ss6HasherV8_combine'):
            self.hashers[self.uc.reg_read(SELF)][1].extend(struct.pack('<Q',a)[:1 if 'UInt8' in name else 8]);return 0
        if name=='$ss6HasherV9_finalizeSiyF':
            seed,raw=self.hashers.pop(self.uc.reg_read(SELF))
            buf=ct.create_string_buffer(bytes(raw));start=ct.addressof(buf)
            return self.hashfn('$ss6HasherV5_hash4seed5bytesS2i_SWtFZ',seed,start,start+len(raw))
        if name.startswith('$ss27_stringCompareWithSmolCheck'):
            x,y=[unicodedata.normalize('NFC',self.swift_string(*v)) for v in [(a,b),(c,d)]]
            if e&255>2:raise NotImplementedError('string comparison op')
            return int((x==y,x<y,x>y)[e&255])
        if name.startswith('$sSS10FoundationE19_bridge'):return vm.kit.from_swift(a,b)
        if name.startswith('$sSS10FoundationE36_'):return self.pair(*vm.kit.to_swift(a))
        if name.startswith('$sSD10FoundationE36_'):
            return self.bridge_dictionary(a,b,c)
        if name=='$s10Foundation12NotificationVMa':return self.pair(self.meta(N),0)
        if name=='$s10Foundation6LocaleVMa':return self.pair(self.meta('10Foundation6LocaleV'),0)
        if name.startswith('$s10Foundation12NotificationV36_'):
            vm.handle(a,'NSNotification')
            self.put(self.reg(8),'7Q',vm.ref(a,1),0,0,0,0,0,0)
            return 0
        raise NotImplementedError(name)
