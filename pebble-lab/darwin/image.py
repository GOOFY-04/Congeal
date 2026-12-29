"""Apple Silicon executables and explicitly supplied guest libraries."""
from pathlib import Path, PureWindowsPath
import ntpath
import plistlib,struct
from dataclasses import dataclass

def reserved_name(name):
    """Check a Windows leaf name even when building on another OS."""
    if hasattr(ntpath, 'isreserved'):
        return ntpath.isreserved(name)
    return PureWindowsPath(name).is_reserved()


def require(cond,why):
    if not cond:raise ValueError(why)

def span(b,off,n):
    require(0<=off<=len(b) and 0<=n<=len(b)-off,'range outside file')
    return b[off:off+n]

def get(data,off,fmt):
    st=struct.Struct('<'+fmt)
    return st.unpack(span(data,off,st.size))

def string(data,off):
    end=data.find(b'\0',off,off+4096)
    require(0<=off<=end,'unterminated string')
    return data[off:end].decode('utf-8')

def executable(path):
    p=Path(path).resolve()
    if p.is_dir():
        root=p/'Contents'
        with (root/'Info.plist').open('rb') as f:
            name=plistlib.load(f)['CFBundleExecutable']
        require(Path(name).name==name and name not in ('.','..') and ':' not in name,'invalid bundle path')
        p=(root/'MacOS'/name).resolve()
        require(p.is_relative_to(root),'bundle path escapes app')
    require(32<=p.stat().st_size<=512*1024**2,'unexpected image size')
    return p

FAT_MAGIC = (b'\xca\xfe\xba\xbe', b'\xca\xfe\xba\xbf')
MACH_MAGIC = b'\xcf\xfa\xed\xfe'
# Large UE shipping binaries can include over 100 MiB of __LINKEDIT.
# Keep the selected slice within the existing whole-file and mapping limits.
MAX_ARM_SLICE = 512 << 20

def arm_slice(header, length):
    """Locate an ARM64 (not arm64e) slice using at most the fat directory."""
    if header[:4] not in FAT_MAGIC:
        return 0, length
    count = struct.unpack('>I', span(header, 4, 4))[0]
    require(0 < count <= 64, 'invalid universal header')
    st = struct.Struct('>IIQQII' if header[3] == 191 else '>IIIII')
    end = 8 + count * st.size
    require(end <= len(header), 'truncated universal directory')
    for i in range(count):
        cpu, sub, off, size, *_ = st.unpack_from(header, 8+i*st.size)
        if cpu == 0x100000c and sub & 0xffffff == 0:
            require(32 <= size <= MAX_ARM_SLICE and end <= off <= length-size,
                    'invalid arm64 slice bounds')
            return off, size
    raise ValueError('no arm64 slice')

def arm_executable(path):
    """Probe just the slice table and Mach header for bundle discovery."""
    length = path.stat().st_size
    if not 32 <= length <= 512*1024**2:
        return False
    with path.open('rb') as stream:
        header = stream.read(32)
        if header[:4] in FAT_MAGIC:
            try:
                offset, _ = arm_slice(header + stream.read(8 + 64*32 - len(header)), length)
            except ValueError:
                return False
            stream.seek(offset)
            header = stream.read(32)
        if len(header) < 32 or header[:4] != MACH_MAGIC:
            return False
        cpu, sub, kind = get(header, 4, 'III')
        return cpu == 0x100000c and sub & 0xffffff == 0 and kind == 2

@dataclass
class Segment:
    name:str
    address:int
    size:int
    offset:int
    filesz:int
    prot:int

class Image:
    def __init__(self,raw,*,dylib=False,module=False):
        self.fat=raw[:4] in FAT_MAGIC
        if self.fat:
            raw=span(raw,*arm_slice(raw,len(raw)))
        require(len(raw)<=MAX_ARM_SLICE,'unexpected arm64 image size')
        magic,cpu,sub,kind,ncmds,sz,flags,_=get(raw,0,'8I')
        require(magic==0xfeedfacf and cpu==0x100000c and sub&0xffffff==0 and kind==(8 if module else (6 if dylib else 2)),
                'unexpected image type or architecture (requires arm64)')
        dylib = dylib or module
        self.dylib=dylib
        self.install_name=None
        self.rpaths=[]
        self.exports={}
        self.ordinals={}
        self.initializers=[]
        require(0<ncmds<=4096 and 32+sz<=len(raw),'bad load command block')
        self.raw=raw
        self.segments=[]
        self.segment_table=[]
        self.libs=[]
        self.symbols={}
        self.binds={}
        self.weak_imports=set()
        self.addends={}
        self.sections={}
        self.section_offsets={}
        self.rebases={}
        sec=[]
        sym=ind=fix=entry=dyld=None
        off=32
        for _ in range(ncmds):
            cmd,size=get(raw,off,'II')
            require(8<=size<=32+sz-off and size%8==0,'bad command size')
            c=span(raw,off,size)
            if cmd==0x19:
                n,addr,vs,fo,fs,maximum,prot,ns,_=get(c,8,'16sQQQQIIII')
                n=n.rstrip(b'\0').decode('ascii')
                require(ns*80+72<=size and fs<=vs and fo+fs<=len(raw),'bad segment')
                require(prot<=7 and (prot&5)!=0 or prot==0,'segment protection')
                require(prot&6!=6,'unexpected writable executable segment')
                self.segment_table.append(Segment(n,addr,vs,fo,fs,prot))
                if n!='__PAGEZERO' and vs:
                    require(not(addr%4096) and addr+vs<=1<<47,'bad vm range')
                    self.segments.append(self.segment_table[-1])
                for k in range(ns):
                    name,seg,va,length,_,_,_,_,attr,first,_,_=get(c,72+k*80,'16s16sQQ8I')
                    require(addr<=va<=va+length<=addr+vs,'bad section bounds')
                    sec.append((name.rstrip(b'\0'),va,length,attr&255,first))
                    key = (n,name.rstrip(b'\0').decode('ascii'))
                    self.sections[key]=(va,length)
                    self.section_offsets[key]=off+72+k*80
            elif cmd==0x80000028:entry=get(c,8,'Q')[0]
            elif cmd==13:self.install_name=string(c,get(c,8,'I')[0])
            elif cmd==0x8000001c:self.rpaths.append(string(c,get(c,8,'I')[0]))
            elif cmd==2:sym=get(c,8,'4I')
            elif cmd==11:ind=get(c,56,'2I')
            elif cmd==0x80000034:fix=get(c,8,'II')
            elif cmd in (0x22,0x80000022):dyld=get(c,8,'10I')
            elif cmd in (12,0x80000018,0x8000001f,0x80000023):
                self.libs.append(string(c,get(c,8,'I')[0]))
            elif cmd==0x2c:require(get(c,16,'I')[0]==0,'encrypted Mach-O unsupported')
            off+=size
        require(off==32+sz and (dylib or entry is not None),'missing LC_MAIN or malformed command block')
        require(sum(s.size for s in self.segments)<=512*1024**2,'image too large')
        txt=next((s for s in self.segments if s.name=='__TEXT'),None)
        require(txt and txt.prot&4 and (dylib or txt.offset<=entry<txt.offset+txt.filesz),
                'entry outside executable text')
        self.base=txt.address-txt.offset
        self.entry=None if dylib else self.base+entry
        prev=0
        for s in sorted(self.segments,key=lambda s:s.address):
            require(s.address>=prev,'overlapping segments')
            prev=s.address+s.size
        names=[]
        weak_refs=set()
        if sym:
            npos,n,sp,ss=sym
            require(n<=2000000 and npos+n*16<=len(raw) and sp+ss<=len(raw),'invalid symbol table')
            # Chained and dyld fixups carry their own import names. Avoid
            # copying the string table and building a second index for them.
            indexed = not (fix or (dyld and any(dyld[1:8:2])))
            entries = memoryview(raw)[npos:npos+n*16]
            remaining = 192 << 20
            for i, (no,tag,sect,desc,val) in enumerate(struct.iter_unpack('<IBBHQ', entries)):
                start = sp + no
                end = raw.find(b'\0', start, min(start+4096,sp+ss))
                require(0<=no<ss and end>=start,'unterminated string')
                remaining -= end-start
                require(remaining>=0, 'symbol names exceed budget')
                nm=raw[start:end].decode('utf8')
                if indexed:
                    names.append(nm)
                    if not tag&0x0e and desc&0x40:weak_refs.add(i)  # N_UNDF, N_WEAK_REF
                if tag&14==14 and nm:
                    self.symbols[nm]=val
                    if tag==0xf:self.exports[nm]=val
        if fix:
            self.style='chained'
            self.chains(span(raw,*fix))
        elif dyld and any(dyld[1:8:2]):
            self.style='dyld'
            from dyld_info import fixups
            fixups(self,dyld)
        else:
            self.style='indirect'
            if ind:
                table,n=ind
                for name,addr,size,typ,first in sec:
                    if typ not in (6,7):continue
                    require(size%8==0 and first+size//8<=n,'invalid indirect pointers')
                    for k in range(size//8):
                        idx=get(raw,table+(first+k)*4,'I')[0]
                        if idx&0xc0000000:continue
                        require(idx<len(names),'bad symbol index')
                        self.binds[addr+k*8]=names[idx]
                        if idx in weak_refs:self.weak_imports.add(addr+k*8)
        # Both the executable and its dependencies have constructors. A
        # pointer may already have been decoded by LC_DYLD_CHAINED_FIXUPS.
        for name,addr,size,typ,_ in sec:
            if typ not in (9,0x16):continue
            stride=8 if typ==9 else 4
            segment=next((s for s in self.segments if s.address<=addr and
                          addr+size<=s.address+s.filesz),None)
            require(segment and size%stride==0 and size<=stride*16384,'invalid initializer table')
            for slot in range(addr,addr+size,stride):
                offset=segment.offset+slot-segment.address
                require(slot not in self.binds,'imported initializer unsupported')
                init=(self.rebases.get(slot,get(raw,offset,'Q')[0]) if typ==9 else
                      self.base+get(raw,offset,'I')[0])
                require(init%4==0 and txt.address<=init<txt.address+txt.filesz,'invalid initializer')
                self.initializers.append(init)
    def chains(self,b):
        ver,starts,imports,strings,n,fmt,sfmt=get(b,0,'7I')
        require(ver==0 and sfmt==0 and fmt in (1,2,3) and n<=100000,'unsupported imports or compression')
        names=[]
        addends=[]
        ordinals=[]
        weak=set()
        for i in range(n):
            if fmt==1:
                entry,=get(b,imports+4*i,'I')
                add=0
            elif fmt==2:
                entry,add=get(b,imports+8*i,'Ii')
            else:
                entry,add=get(b,imports+16*i,'Qq')
            names.append(string(b,strings+(entry>>(32 if fmt==3 else 9))))
            mask=0xffff if fmt==3 else 0xff
            if entry & (mask+1):weak.add(i)  # weak_import after the 8- or 16-bit ordinal
            ordinal=entry&mask
            ordinals.append(ordinal-mask-1 if ordinal>=mask-2 else ordinal)
            addends.append(add)
        count=get(b,starts,'I')[0]
        require(count<=4096,'segment count')
        for j in range(count):
            rel=get(b,starts+4+4*j,'I')[0]
            if not rel:continue
            off=starts+rel
            length,ps,ft,so,_,pages=get(b,off,'IHHQIH')
            require(ft in (2,6) and ps in (4096,16384) and 22+2*pages<=length,'unsupported chain format')
            seg=next((s for s in self.segments if s.address==self.base+so),None)
            require(seg and seg.prot&2,'chain outside data')
            for p in range(pages):
                loc=get(b,off+22+2*p,'H')[0]
                if loc==0xffff:continue
                require(not loc&0x8000,'multiple chain starts not supported')
                while True:
                    pos=p*ps+loc
                    require(loc+8<=ps and pos+8<=seg.filesz,'chain outside page')
                    va=seg.address+pos
                    a=get(self.raw,seg.offset+pos,'Q')[0]
                    if a>>63:
                        idx=a&0xffffff
                        require(idx<n,'bad import ordinal')
                        self.binds[va]=names[idx]
                        if idx in weak:self.weak_imports.add(va)
                        self.ordinals[va]=ordinals[idx]
                        self.addends[va]=addends[idx]+((a>>24)&255)
                    else:
                        val=(a&((1<<36)-1))|(((a>>36)&255)<<56)
                        self.rebases[va]=val+(self.base if ft==6 else 0)
                    step=(a>>51)&4095
                    if not step:break
                    loc+=step*4
    def slide(self,delta):
        """Slide a guest library after decoding its pointer fixups."""
        require(self.dylib and self.style in ('chained','dyld') and delta>=0 and not delta%16384,
                'unsupported slide')
        for s in self.segments:s.address+=delta
        self.load_slide=getattr(self,'load_slide',0)+delta
        self.base+=delta
        self.sections={k:(a+delta,n) for k,(a,n) in self.sections.items()}
        self.symbols={k:a+delta for k,a in self.symbols.items()}
        self.exports={k:a+delta for k,a in self.exports.items()}
        self.rebases={k+delta:a+delta for k,a in self.rebases.items()}
        self.binds={k+delta:name for k,name in self.binds.items()}
        self.weak_imports={k+delta for k in self.weak_imports}
        self.ordinals={k+delta:n for k,n in self.ordinals.items()}
        self.addends={k+delta:n for k,n in self.addends.items()}
        self.initializers=[p+delta for p in self.initializers]

    def map(self,uc,stubs,resolved=None,traps=None):
        resolved=resolved or {}
        traps=traps or {}
        missing=sorted({n for addr,n in self.binds.items() if addr not in resolved and
                        addr not in self.weak_imports}-stubs.keys()-traps.keys())
        if missing:raise NotImplementedError('unresolved imports (%d): '%len(missing)+', '.join(missing[:15]))
        for s in self.segments:
            uc.mem_map(s.address,(s.size+4095)&~4095,s.prot)
            if s.filesz:uc.mem_write(s.address,span(self.raw,s.offset,s.filesz))
        for addr,value in self.rebases.items():uc.mem_write(addr,struct.pack('<Q',value))
        for addr,nm in self.binds.items():
            if addr in resolved:base=resolved[addr]
            elif nm in stubs:base=stubs[nm]
            elif addr in self.weak_imports:
                # A missing optional definition is a null pointer, even if
                # a required import elsewhere needs a diagnostic trap.
                uc.mem_write(addr,bytes(8))
                continue
            else:base=traps[nm]
            addend=self.addends.get(addr,0)
            # Darwin arm64 libc++ uses the high bit of selected type-info
            # name pointers to mark a non-unique string.
            target=base+(1<<63 if addend==-(1<<63) and nm.startswith('__ZTS') else addend)
            require(0<=target<1<<64,'binding overflows')
            uc.mem_write(addr,struct.pack('<Q',target))
        for s in self.segments:
            if s.name=='__DATA_CONST':uc.mem_protect(s.address,(s.size+4095)&~4095,1)
