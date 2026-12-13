"""Foundation Codable specializations for the pinned PebbleCore save types.

Use the app's field descriptors, offset vectors and native dictionary bitmap.
No paths, host objects or arbitrary types are accepted through this interface.
"""
import ctypes as ct
import json
import math
import unicodedata
from image import require
from unicorn.arm64_const import (UC_ARM64_REG_X8 as RESULT, UC_ARM64_REG_X20 as SELF,
                                 UC_ARM64_REG_X21 as ERROR)

WORLD = '10PebbleCore11WorldRecordV'
DIM = '10PebbleCore8DimStateV'
ENTITY = '10PebbleCore10EntityDataV'
EFFECT = '10PebbleCore12ActiveEffectV'
INVENTORY = 'Say10PebbleCore9ItemStackCSgG'
ITEM = '10PebbleCore9ItemStackC'
ENCHANT = '10PebbleCore12EnchInstanceV'
STACK = '10PebbleCore9StackDataV'
EFFECTS = 'Say'+EFFECT+'G'
BLOCK_ENTITIES = 'Say10PebbleCore15BlockEntityDataCG'
BLOCK_ENTITY = '10PebbleCore15BlockEntityDataC'
ENC = '$s10Foundation11JSONEncoderC'
ENCODE = ENC+'6encodeyAA4DataVxKSERzlFTj'
DEC = '$s10Foundation11JSONDecoderC'
DECODE = DEC+'6decode_4fromxxm_AA4DataVtKSeRzlFTj'
SCHEMAS = {
    WORLD: dict(id='SS', name='SS', seed='i', gameMode='q', difficulty='q', lastPlayed='d',
                version='SS', dims=DIM, spawnX='q', spawnY='q', spawnZ='q', gameRules='Sd',
                dragonKilled='?', gatewaysSpawned='q', nextEntityId='q'),
    DIM: dict(time='q', dayTime='q', raining='?', thundering='?', weatherTimer='q'),
    EFFECT: dict(id='SS',duration='q',amplifier='q',ambient='b?',showParticles='b?'),
    STACK: dict(potion='SS?',trim='trim',sherds='strings',charged='b?',priorWork='q?',
                repairUnits='q?',contents='items',lodestone='ints',flight='q?'),
    ENCHANT: dict(id='SS',lvl='q'),
    ENTITY: dict(variant='q?', color='q?', size='q?', pattern='q?', puffed='b?', swelling='d?',
                 grazing='b?', stingTimer='q?', buckTimer='q?', loveCause='q?', baby='b?', brown='b?',
                 sheared='b?', charged='b?', captain='b?', cold='b?', hanging='b?', aiming='b?',
                 airborne='b?', crossed='b?', leatherBoots='b?', persistent='b?', open='d?', gene='SS?',
                 deathCause='SS?', deathAttacker='SS?', swimTarget='[d]?'),
}


class WorldCodec:
    functions = {ENC+'Ma', ENC+'ACycfc', ENCODE, DEC+'Ma', DEC+'ACycfc', DECODE}

    def __init__(self, foundation):
        self.fs = foundation
        self.vm, self.abi = foundation.vm, foundation.abi
        self.classes = {cls:self.vm.alloc(96) for cls in (ENC, DEC)}
        for ptr in self.classes.values():
            self.abi.put(ptr+48, 'IH', 24, 7)
        # Data(json.utf8) conditionally casts String.UTF8View to an
        # any ContiguousBytes existential, then takes the UTF-8 fallback.
        self.abi.layout['SS8UTF8ViewV'] = (16, 16, 0x10007, 4096)
        self.abi.ref_offsets['SS8UTF8ViewV'] = (8,)
        for suffix in ('_p', '_pSg'):
            self.abi.layout['10Foundation15ContiguousBytes'+suffix] = (40, 40, 0x30007, 0)
        # The only supported cast above fails, leaving the nil optional.
        self.abi.ref_offsets['10Foundation15ContiguousBytes_pSg'] = ()
        descriptor = self.vm.alloc(8)
        self.abi.descriptors[descriptor] = '10Foundation15ContiguousBytes'
        self.data = {'_$s10Foundation15ContiguousBytesMp': descriptor}
        self.fields = {}

    def _layout(self, ty):
        if ty not in self.fields:
            symbols, get = self.vm.image.symbols, self.abi.get
            name = '_$s'+ty
            base, meta = symbols[name+'MF'], symbols[name+'N']
            n, stride = get(base+12, 'I'), get(base+10, 'H')
            require(n == len(SCHEMAS[ty]) and stride == 12, 'unexpected field descriptor')
            fields = {}
            for i in range(n):
                rel = base+16+i*stride+8
                key = self.vm.text(rel+get(rel, 'i'))
                fields[key] = get(meta+16+4*i, 'I')
            require(fields.keys() == SCHEMAS[ty].keys(), 'unexpected Codable fields')
            self.abi.local_type(symbols[name+'Mn'])
            if ty == WORLD:
                self.abi.ref_offsets[ty] = tuple(fields[key]+(8 if code == 'SS' else 0)
                   for key, code in SCHEMAS[ty].items() if code in ('SS', DIM, 'Sd'))
            self.fields[ty] = fields
        return self.fields[ty]

    def _item_layout(self):
        cls=self.vm.image.symbols['_$s'+ITEM+'N']
        record=self.vm.objc.records[cls]
        require(record.instance_size==185 and
                [record.ivars[k].offset for k in ('id','count','damage','ench','label','data')]==
                [16,24,32,40,48,64],'unexpected ItemStack metadata')
        self.abi.local_type(self.vm.image.symbols['_$s'+ITEM+'Mn'])
        self._layout(STACK)
        self._layout(ENCHANT)
        return cls

    def _item(self,p,depth=0):
        if not p:return None
        get=self.abi.get
        require(depth<=12 and get(p)==self._item_layout(),'invalid or deeply nested ItemStack')
        out={k:get(p+off,'q') for k,off in (('id',16),('count',24),('damage',32))}
        ench=get(p+40)
        n=get(ench+16)
        require(n<=4096,'oversized enchantment list')
        out['ench']=[self._record(ench+32+i*24,ENCHANT) for i in range(n)]
        if get(p+56):out['label']=self.fs._string(p+48)
        data=out['data']={}
        for key,off in self.fields[STACK].items():
            code=SCHEMAS[STACK][key]
            a=p+64+off
            if code=='SS?':
                if get(a+8):data[key]=self.fs._string(a)
            elif code=='trim':
                if get(a+8):data[key]=dict(pattern=self.fs._string(a),material=self.fs._string(a+16))
            elif code=='q?':
                if not get(a+8,'B'):data[key]=get(a,'q')
            elif code=='b?':
                if get(a,'B')<2:data[key]=bool(get(a,'B'))
            elif get(a):
                arr=get(a)
                n=get(arr+16)
                require(n<=4096,'oversized stack array')
                if code=='items':data[key]=[self._item(get(arr+32+i*8),depth+1) for i in range(n)]
                elif code=='ints':data[key]=[get(arr+32+i*8,'q') for i in range(n)]
                else:data[key]=[self.fs._string(arr+32+i*16) for i in range(n)]
        return out

    def _make_item(self,item,depth=0):
        if item is None:return 0
        require(depth<=12 and isinstance(item,dict) and
                {'id','count','damage','ench','data'}<=item.keys(),'invalid ItemStack')
        abi=self.abi
        cls=self._item_layout()
        p=abi.allocate(cls,self.vm.objc.records[cls].instance_size,7)
        def string(a,s):
            require(type(s)==str,'invalid stack text')
            abi.put(a,'QQ',*abi.string(s))
        for k,off in (('id',16),('count',24),('damage',32)):
            self._scalar(p+off,item[k],'q')
        if 'label' in item:string(p+48,item['label'])
        ench=item['ench']
        require(isinstance(ench,list) and len(ench)<=4096,'invalid enchantments')
        arr=abi.array(ENCHANT,len(ench),len(ench))
        abi.put(p+40,'Q',arr)
        for i,entry in enumerate(ench):self._store(arr+32+i*24,entry,ENCHANT)
        data=item['data']
        require(isinstance(data,dict),'invalid stack data')
        for key,off in self.fields[STACK].items():
            code=SCHEMAS[STACK][key]
            a,value=p+64+off,data.get(key)
            if code=='q?':
                abi.put(a+8,'B',value is None)
                if value is not None:self._scalar(a,value,'q')
            elif code=='b?':
                require(value is None or type(value)==bool,'invalid stack Bool')
                abi.put(a,'B',2 if value is None else value)
            elif value is not None:
                if code=='SS?':string(a,value)
                elif code=='trim':
                    require(isinstance(value,dict) and {'pattern','material'}<=value.keys(),'invalid trim')
                    string(a,value['pattern'])
                    string(a+16,value['material'])
                else:
                    require(isinstance(value,list) and len(value)<=4096,'invalid stack array')
                    arr=abi.array({'items':ITEM+'Sg','strings':'SS','ints':'Si'}[code],len(value),len(value))
                    abi.put(a,'Q',arr)
                    for i,elem in enumerate(value):
                        if code=='items':abi.put(arr+32+i*8,'Q',self._make_item(elem,depth+1))
                        elif code=='ints':self._scalar(arr+32+i*8,elem,'q')
                        else:string(arr+32+i*16,elem)
        return p

    def _block_fields(self):
        # Derive offsets from the pinned guest's ObjC records. A nil enum
        # tag must be written explicitly for optional numeric properties.
        cls=self.vm.image.symbols['_$s'+BLOCK_ENTITY+'N']
        layout=self.vm.objc.records[cls]
        require(layout.instance_size==672 and len(layout.ivars)==51,'unexpected block entity fields')
        for name,ivar in layout.ivars.items():
            if name in ('x','y','z'):code='q'
            elif name=='type':code='SS'
            elif ivar.size==16:code='SS?'
            elif ivar.size==9:code='d?' if name in ('xpBank','progress') else 'q?'
            elif ivar.size==1:code='b?'
            elif name in ('items','lines','sherds','times','disc','item'):code=name
            else:raise NotImplementedError('block entity property '+name)
            yield name,ivar.offset,code

    def _block(self,p):
        get=self.abi.get
        require(get(p)==self.vm.image.symbols['_$s'+BLOCK_ENTITY+'N'],'invalid block entity object')
        out={}
        for name,off,code in self._block_fields():
            a=p+off
            if code=='q':out[name]=get(a,'q')
            elif code in ('SS','SS?'):
                if code=='SS' or get(a+8):out[name]=self.fs._string(a)
            elif code=='b?':
                tag=get(a,'B')
                require(tag<=2,'invalid block entity Bool')
                if tag<2:out[name]=bool(tag)
            elif code in ('q?','d?'):
                tag=get(a+8,'B')
                require(tag<=1,'invalid block entity number')
                if not tag:out[name]=get(a,code[0])
            elif get(a):
                if name in ('item','disc'):
                    out[name]=self._item(get(a))
                    continue
                arr=get(a)
                count=get(arr+16)
                require(count<=4096,'oversized block entity array')
                if name=='items':
                    out[name]=[self._item(get(arr+32+i*8)) for i in range(count)]
                elif name=='times':out[name]=[get(arr+32+i*8,'q') for i in range(count)]
                else:out[name]=[self.fs._string(arr+32+16*i) if get(arr+40+16*i) else None
                                for i in range(count)]
        return out

    def _make_block(self,record):
        abi=self.abi
        cls=self.vm.image.symbols['_$s'+BLOCK_ENTITY+'N']
        require(isinstance(record,dict) and {'type','x','y','z'}<=record.keys(),'invalid block entity')
        p=abi.allocate(cls,self.vm.objc.records[cls].instance_size,7)
        for name,off,code in self._block_fields():
            a,value=p+off,record.get(name)
            if code in ('SS','SS?'):
                if value is not None:
                    require(type(value)==str,'invalid block entity string')
                    abi.put(a,'QQ',*abi.string(value))
            elif code=='q':self._scalar(a,value,code)
            elif code=='b?':
                require(value is None or type(value)==bool,'invalid optional Bool')
                abi.put(a,'B',2 if value is None else value)
            elif code in ('q?','d?'):
                abi.put(a+8,'B',value is None)
                if value is not None:self._scalar(a,value,code[0])
            elif value is not None:
                elem={'items':'10PebbleCore9ItemStackCSg','lines':'SS','sherds':'SSSg','times':'Si'}.get(code)
                if not elem:
                    abi.put(a,'Q',self._make_item(value))
                    continue
                require(isinstance(value,list) and len(value)<=4096,'invalid block entity array')
                if code=='items':abi.local_type(self.vm.image.symbols['_$s10PebbleCore9ItemStackCMn'])
                arr=abi.array(elem,len(value),len(value))
                for i,x in enumerate(value):
                    if code=='times':self._scalar(arr+32+8*i,x,'q')
                    elif code=='items':abi.put(arr+32+8*i,'Q',self._make_item(x))
                    elif x is not None or code=='lines':
                        require(type(x)==str,'invalid block entity text')
                        abi.put(arr+32+16*i,'QQ',*abi.string(x))
                abi.put(a,'Q',arr)
        return p

    def _any(self,p,depth):
        get=self.abi.get
        ty=self.abi.types.get(get(p+24))
        require(depth<24,'excessive Swift JSON nesting')
        if ty in ('Si','Sd','Sb'):return get(p,{'Si':'q','Sd':'d','Sb':'?'}[ty])
        if ty=='SS':return self.fs._string(p)
        if ty=='yXl':return self.fs.json_object(get(p),depth+1)
        if ty in ('SDySSypG','SDySSSdG'):
            return self._mapping(get(p),ty[5:-1],depth+1)
        if ty in ('SayypG','SaySiG','SaySdG','SaySSG','SaySDySSypGG'):
            ptr=get(p)
            n=get(ptr+16)
            require(n<=16384,'oversized JSON array')
            first=ptr+32
            if ty=='SayypG':return [self._any(first+i*32,depth+1) for i in range(n)]
            if ty=='SaySDySSypGG':return [self._mapping(get(first+i*8),'yp',depth+1) for i in range(n)]
            if ty=='SaySSG':return [self.fs._string(first+i*16) for i in range(n)]
            return [get(first+i*8,'d' if ty=='SaySdG' else 'q') for i in range(n)]
        raise NotImplementedError('unsupported JSON payload '+str(ty))

    def _mapping(self, ptr, ty, depth=0):
        if ptr == self.abi.empty['dictionary']:
            return {}
        get = self.abi.get
        require(self.abi.types.get(get(ptr)) == 's18_DictionaryStorageCySS'+ty+'G',
                'incorrect Swift dictionary storage')
        count, scale = get(ptr+16), get(ptr+32, 'B')
        require(count <= 4096 and scale <= 16, 'oversized world dictionary')
        keys, values = get(ptr+48), get(ptr+56)
        if ty == DIM:
            self._layout(DIM)
        stride = self.abi.layout[ty][1]
        result = {}
        for i in range(1 << scale):
            if not (get(ptr+64+i//8, 'B') & (1 << (i%8))):
                continue
            key = self.fs._string(keys+16*i)
            require(key not in result and len(result) < count, 'invalid world dictionary')
            slot = values+i*stride
            if ty==DIM:result[key]=self._record(slot, DIM)
            elif ty=='yp':result[key]=self._any(slot,depth+1)
            else:result[key]=get(slot, 'd')
        require(len(result) == count, 'world dictionary bitmap mismatch')
        return result

    def _record(self, ptr, ty):
        result = {}
        for key, off in self._layout(ty).items():
            code = SCHEMAS[ty][key]
            addr = ptr+off
            if ty in (ENTITY,EFFECT) and code.endswith('?'):
                get = self.abi.get
                if code=='b?':
                    tag = get(addr,'B')
                    require(tag <= 2, 'invalid optional Bool')
                    if tag == 2:continue
                    value = bool(tag)
                elif code=='SS?':
                    if not get(addr+8):continue
                    value = self.fs._string(addr)
                elif code=='[d]?':
                    p = get(addr)
                    if not p:continue
                    n = get(p+16)
                    require(n <= 65536,'oversized swimTarget')
                    value = [get(p+32+i*8,'d') for i in range(n)]
                else:
                    tag = get(addr+8,'B')
                    require(tag <= 1,'invalid optional scalar')
                    if tag:continue
                    value = get(addr,code[0])
            elif code == 'SS':
                value = self.fs._string(addr)
            elif code in (DIM, 'Sd'):
                value = self._mapping(self.abi.get(addr), code)
            else:
                value = self.abi.get(addr, code)
            result[key] = value
        return result

    def _store_mapping(self, mapping, ty):
        abi = self.abi
        require(isinstance(mapping, dict) and len(mapping) <= 4096, 'invalid world dictionary')
        if not mapping:
            return abi.empty['dictionary']
        if ty == DIM:
            self._layout(DIM)
        ptr = abi.dictionary(abi.meta('s18_DictionaryStorageCySS'+ty+'G'), len(mapping))
        mask = (1 << abi.get(ptr+32, 'B'))-1
        # Match Swift's String._rawHashValue(seed:) and linear probing.
        seen = set()
        for key, value in mapping.items():
            normalized = unicodedata.normalize('NFC', key)
            require(normalized not in seen, 'duplicate Swift key')
            seen.add(normalized)
            raw = normalized.encode()+b'\xff'
            buf = ct.create_string_buffer(raw)
            start = ct.addressof(buf)
            i = abi.hashfn('$ss6HasherV5_hash4seed5bytesS2i_SWtFZ',
                           abi.get(ptr+40), start, start+len(raw)) & mask
            while abi.get(ptr+64+i//8, 'B') & (1 << (i%8)):
                i = (i+1) & mask
            abi.put(ptr+64+i//8, 'B', abi.get(ptr+64+i//8, 'B') | (1 << (i%8)))
            abi.put(abi.get(ptr+48)+i*16, 'QQ', *abi.string(key))
            slot = abi.get(ptr+56) + i*abi.layout[ty][1]
            if ty == DIM:
                self._store(slot, value, DIM)
            else:
                self._scalar(slot, value, 'd')
        abi.put(ptr+16, 'Q', len(mapping))
        return ptr

    def _scalar(self, addr, value, code):
        if code == 'd':
            require(type(value) in (int, float) and math.isfinite(value), 'invalid Double')
        elif code == '?':
            require(type(value) is bool, 'invalid Bool')
        else:
            limit = 1 << (31 if code == 'i' else 63)
            require(type(value) is int and -limit <= value < limit, 'invalid Int')
        self.abi.put(addr, code, value)

    def _store(self, ptr, data, ty):
        required={k for k,c in SCHEMAS[ty].items() if not c.endswith('?')}
        require(isinstance(data,dict) and required<=data.keys(),'missing Codable field')
        for key, offset in self._layout(ty).items():
            addr, code, value = ptr+offset, SCHEMAS[ty][key], data.get(key)
            if code=='b?':
                require(value is None or type(value)==bool,'invalid optional Bool')
                self.abi.put(addr,'B',2 if value is None else int(value))
            elif code=='SS?':
                require(value is None or type(value)==str,'invalid optional String')
                self.abi.put(addr,'QQ',*((0,0) if value is None else self.abi.string(value)))
            elif code=='[d]?':
                arr=0
                if value is not None:
                    require(type(value)==list and len(value)<=65536,'invalid swimTarget')
                    arr=self.abi.array('Sd',len(value),len(value))
                    for i,num in enumerate(value):self._scalar(arr+32+8*i,num,'d')
                self.abi.put(addr,'Q',arr)
            elif code in ('d?','q?'):
                self.abi.put(addr,'Q',0)
                self.abi.put(addr+8,'B',int(value is None))
                if value is not None:self._scalar(addr,value,code[0])
            elif code == 'SS':
                require(isinstance(value, str), 'invalid world String')
                self.abi.put(addr, 'QQ', *self.abi.string(value))
            elif code in (DIM, 'Sd'):
                self.abi.put(addr, 'Q', self._store_mapping(value, code))
            else:
                self._scalar(addr, value, code)

    def _error(self, code):
        self.vm.uc.reg_write(ERROR, self.fs._new('NSError', dict(domain='NSCocoaErrorDomain',
                             code=code, reason='Invalid WorldRecord JSON value')))
        return self.abi.pair(0, 0)

    def call(self, name, a, b, c, d, e):
        vm, abi = self.vm, self.abi
        cls = ENC if name.startswith(ENC) else DEC
        if name == cls+'Ma':
            return abi.pair(self.classes[cls], 0)
        obj = vm.uc.reg_read(SELF)
        require(obj in vm.swift and abi.get(obj) == self.classes[cls], 'invalid JSON codec')
        if name == cls+'ACycfc':
            abi.put(obj+16, 'Q', 1)
            return obj
        require(abi.get(obj+16) == 1, 'uninitialized JSON codec')
        symbols = vm.image.symbols
        if name == DECODE:
            ty=abi.types.get(a)
            if ty in (ENTITY,ITEM) and a==d and a==symbols['_$s'+ty+'N'] and e and abi.tables.get(
                    (symbols['_$s'+ty+'SeAAMc'],a))==e:
                raw,first,last=self.fs._slice(b,c)
                require(last-first<=1<<20,'oversized entity JSON')
                result=vm.uc.reg_read(RESULT)
                try:
                    value=json.loads(raw[first:last])
                    if ty==ITEM:
                        require(isinstance(value,dict),'invalid item')
                        abi.put(result,'Q',self._make_item(value))
                    else:self._store(result,value,ty)
                except (ValueError,OverflowError,RecursionError):
                    return self._error(3840)
                vm.uc.reg_write(ERROR,0)
                return 0
            if ty in (BLOCK_ENTITIES,INVENTORY,EFFECTS) and a==d and e and abi.tables.get(
                    (abi.symbols['_$sSayxGSesSeRzlMc'],a))==e:
                raw,first,last=self.fs._slice(b,c)
                require(last-first<=1<<20,'oversized array JSON')
                try:
                    data=json.loads(raw[first:last])
                    require(isinstance(data,list) and len(data)<=4096,'invalid Codable array')
                    element={BLOCK_ENTITIES:BLOCK_ENTITY,INVENTORY:ITEM+'Sg',EFFECTS:EFFECT}[ty]
                    if ty==EFFECTS:self._layout(EFFECT)
                    arr=abi.array(element,len(data),len(data)) if data else abi.empty['array']
                    for i,item in enumerate(data):
                        addr=arr+32+i*abi.layout[element][1]
                        if ty==EFFECTS:self._store(addr,item,EFFECT)
                        elif ty==INVENTORY:abi.put(addr,'Q',self._make_item(item))
                        else:abi.put(addr,'Q',self._make_block(item))
                except (ValueError,OverflowError,RecursionError):
                    return self._error(3840)
                abi.put(vm.uc.reg_read(RESULT),'Q',arr)
                vm.uc.reg_write(ERROR,0)
                return 0
            if a != d or a != symbols['_$s'+WORLD+'N'] or not e or abi.tables.get(
                    (symbols['_$s'+WORLD+'SeAAMc'], a)) != e:
                raise NotImplementedError('JSONDecoder type '+hex(a))
            raw, first, last = self.fs._slice(b, c)
            require(last-first <= 1 << 20, 'oversized world JSON')
            try:
                self._store(vm.uc.reg_read(RESULT), json.loads(raw[first:last]), WORLD)
            except (ValueError, OverflowError, RecursionError):
                return self._error(3840)
            vm.uc.reg_write(ERROR, 0)
            vm.trace.append('JSONDecoder WorldRecord %d bytes' % (last-first))
            return 0
        ty = abi.types.get(b)
        if ty in (INVENTORY,EFFECTS,BLOCK_ENTITIES):
            witness = abi.symbols['_$sSayxGSEsSERzlMc']
        elif ty in (WORLD,ENTITY,ITEM) and b == symbols['_$s'+ty+'N']:
            witness = symbols['_$s'+ty+'SEAAMc']
        else:
            raise NotImplementedError('JSONEncoder type '+hex(b))
        require(c and abi.tables.get((witness,b))==c, 'invalid Encodable witness')
        if ty in (INVENTORY,EFFECTS,BLOCK_ENTITIES):
            ptr=abi.get(a)
            count=abi.get(ptr+16)
            require(count<=4096,'oversized player array')
            if ty==BLOCK_ENTITIES:
                value=[self._block(abi.get(ptr+32+i*8)) for i in range(count)]
            elif ty==INVENTORY:
                value=[self._item(abi.get(ptr+32+i*8)) for i in range(count)]
            else:
                self._layout(EFFECT)
                stride=abi.layout[EFFECT][1]
                value=[self._record(ptr+32+stride*i,EFFECT) for i in range(count)]
        elif ty==ITEM:value=self._item(abi.get(a))
        else:value = self._record(a, ty)
        try:
            raw = json.dumps(value, ensure_ascii=False, allow_nan=False,
                             separators=(',', ':')).encode('utf-8')
        except ValueError:
            return self._error(3852)
        require(len(raw) <= 1 << 20, 'oversized world JSON')
        ptr = self.fs._new('NSData', raw)
        result = self.fs._swift_data(ptr)
        vm.ref(ptr, -1)
        vm.uc.reg_write(ERROR, 0)
        vm.trace.append('JSONEncoder %s %d bytes' % ('WorldRecord' if ty==WORLD else ty,len(raw)))
        return result
