"""Foundation Codable specialization for PebbleCore.WorldRecord.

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
ENC = '$s10Foundation11JSONEncoderC'
ENCODE = ENC+'6encodeyAA4DataVxKSERzlFTj'
DEC = '$s10Foundation11JSONDecoderC'
DECODE = DEC+'6decode_4fromxxm_AA4DataVtKSeRzlFTj'
SCHEMAS = {
    WORLD: dict(id='SS', name='SS', seed='i', gameMode='q', difficulty='q', lastPlayed='d',
                version='SS', dims=DIM, spawnX='q', spawnY='q', spawnZ='q', gameRules='Sd',
                dragonKilled='?', gatewaysSpawned='q', nextEntityId='q'),
    DIM: dict(time='q', dayTime='q', raining='?', thundering='?', weatherTimer='q'),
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

    def _mapping(self, ptr, ty):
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
            result[key] = self._record(slot, DIM) if ty == DIM else get(slot, 'd')
        require(len(result) == count, 'world dictionary bitmap mismatch')
        return result

    def _record(self, ptr, ty):
        result = {}
        for key, off in self._layout(ty).items():
            code = SCHEMAS[ty][key]
            addr = ptr+off
            if code == 'SS':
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
        require(isinstance(data, dict) and SCHEMAS[ty].keys() <= data.keys(), 'missing world field')
        for key, offset in self._layout(ty).items():
            addr, code, value = ptr+offset, SCHEMAS[ty][key], data[key]
            if code == 'SS':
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
        if b != symbols['_$s'+WORLD+'N'] or not c or abi.tables.get(
                (symbols['_$s'+WORLD+'SEAAMc'], b)) != c:
            raise NotImplementedError('JSONEncoder type '+hex(b))
        value = self._record(a, WORLD)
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
        vm.trace.append('JSONEncoder WorldRecord %d bytes' % len(raw))
        return result
