"""Little-endian Apple Silicon MH_EXECUTE reader. No mapping into the host process."""
from pathlib import Path
import plistlib,struct
from dataclasses import dataclass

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
    require(32<=p.stat().st_size<=256*1024**2,'unexpected image size')
    return p

@dataclass
class Segment:
    name:str
    address:int
    size:int
    offset:int
    filesz:int
    prot:int

class Image:
    def __init__(self,raw):
        self.fat=raw[:4] in (b'\xca\xfe\xba\xbe',b'\xca\xfe\xba\xbf')
        if self.fat:
            is64=raw[3]==191
            count=struct.unpack('>I',span(raw,4,4))[0]
            require(0<count<=64,'invalid universal header')
            for i in range(count):
                st=struct.Struct('>IIQQII' if is64 else '>IIIII')
                cpu,sub,off,size,*_=st.unpack(span(raw,8+i*st.size,st.size))
                if cpu==0x100000c and sub&0xffffff==0:
                    raw=span(raw,off,size)
                    break
            else:raise ValueError('no arm64 slice')
        magic,cpu,sub,kind,ncmds,sz,flags,_=get(raw,0,'8I')
        require(magic==0xfeedfacf and cpu==0x100000c and sub&0xffffff==0 and kind==2,
                'expected arm64 MH_EXECUTE (no arm64e)')
        require(0<ncmds<=4096 and 32+sz<=len(raw),'bad load command block')
        self.raw=raw
        self.segments=[]
        self.libs=[]
        self.symbols={}
        self.binds={}
        self.addends={}
        self.sections={}
        self.rebases={}
        sec=[]
        sym=ind=fix=entry=None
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
                if n!='__PAGEZERO' and vs:
                    require(not(addr%4096) and addr+vs<=1<<47,'bad vm range')
                    self.segments.append(Segment(n,addr,vs,fo,fs,prot))
                for k in range(ns):
                    name,seg,va,length,_,_,_,_,attr,first,_,_=get(c,72+k*80,'16s16sQQ8I')
                    require(addr<=va<=va+length<=addr+vs,'bad section bounds')
                    sec.append((name.rstrip(b'\0'),va,length,attr&255,first))
                    self.sections[(n,name.rstrip(b'\0').decode('ascii'))]=(va,length)
            elif cmd==0x80000028:entry=get(c,8,'Q')[0]
            elif cmd==2:sym=get(c,8,'4I')
            elif cmd==11:ind=get(c,56,'2I')
            elif cmd==0x80000034:fix=get(c,8,'II')
            elif cmd in (12,0x80000018,0x8000001f,0x80000023):
                self.libs.append(string(c,get(c,8,'I')[0]))
            elif cmd==0x2c:require(get(c,16,'I')[0]==0,'encrypted Mach-O unsupported')
            off+=size
        require(off==32+sz and entry is not None,'missing LC_MAIN or malformed command block')
        require(sum(s.size for s in self.segments)<=512*1024**2,'image too large')
        txt=next((s for s in self.segments if s.name=='__TEXT'),None)
        require(txt and txt.prot&4 and txt.offset<=entry<txt.offset+txt.filesz,'entry outside executable text')
        self.base=txt.address-txt.offset
        self.entry=self.base+entry
        prev=0
        for s in sorted(self.segments,key=lambda s:s.address):
            require(s.address>=prev,'overlapping segments')
            prev=s.address+s.size
        names=[]
        if sym:
            npos,n,sp,ss=sym
            require(n<=1000000 and npos+n*16<=len(raw),'invalid symbol table')
            strings=span(raw,sp,ss)
            for i in range(n):
                no,tag,sect,desc,val=get(raw,npos+i*16,'IBBHQ')
                nm=string(strings,no)
                names.append(nm)
                if tag&14==14 and nm:self.symbols[nm]=val
        if fix:
            self.style='chained'
            self.chains(span(raw,*fix))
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
    def chains(self,b):
        ver,starts,imports,strings,n,fmt,sfmt=get(b,0,'7I')
        require(ver==0 and sfmt==0 and fmt in (1,2,3) and n<=100000,'unsupported imports or compression')
        names=[]
        addends=[]
        for i in range(n):
            if fmt==1:
                entry,=get(b,imports+4*i,'I')
                add=0
            elif fmt==2:
                entry,add=get(b,imports+8*i,'Ii')
            else:
                entry,add=get(b,imports+16*i,'Qq')
            names.append(string(b,strings+(entry>>(32 if fmt==3 else 9))))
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
                        self.addends[va]=addends[idx]+((a>>24)&255)
                    else:
                        val=(a&((1<<36)-1))|(((a>>36)&255)<<56)
                        self.rebases[va]=val+(self.base if ft==6 else 0)
                    step=(a>>51)&4095
                    if not step:break
                    loc+=step*4
    def map(self,uc,stubs):
        missing=sorted(set(self.binds.values())-stubs.keys())
        if missing:raise NotImplementedError('unresolved imports (%d): '%len(missing)+', '.join(missing[:15]))
        for s in self.segments:
            uc.mem_map(s.address,(s.size+4095)&~4095,s.prot)
            if s.filesz:uc.mem_write(s.address,span(self.raw,s.offset,s.filesz))
        for addr,value in self.rebases.items():uc.mem_write(addr,struct.pack('<Q',value))
        for addr,nm in self.binds.items():
            target=stubs[nm]+self.addends.get(addr,0)
            require(0<=target<1<<64,'binding overflows')
            uc.mem_write(addr,struct.pack('<Q',target))
        for s in self.segments:
            if s.name=='__DATA_CONST':uc.mem_protect(s.address,(s.size+4095)&~4095,1)
