"""Swift native dictionary, set and object array storage for the arm64 guest.

The inlinable _NativeDictionary and _NativeSet methods in Pebble perform
the actual migration, hashing, element retains, and release of the old
buffer. The imported Storage.copy and Storage.resize functions ONLY
allocate empty destinations. Filling those here would insert keys twice.
"""
import os

from unicorn.arm64_const import UC_ARM64_REG_X20 as SELF
from image import require


SET = 's11_SetStorageC'
DICT = 's18_DictionaryStorageC'
MASK = (1 << 64) - 1


class Collections:
    functions = frozenset("""
        $sSh15minimumCapacityShyxGSi_tcfC
        $ss10_HashTableV12previousHole6beforeAB6BucketVAF_tF
        $ss10_NativeSetV9removeAll8isUniqueySb_tF
        $ss17_NativeDictionaryV9removeAll8isUniqueySb_tF
        $ss11_SetStorageC4copy8originalAByxGs05__RawaB0C_tFZ
        $ss11_SetStorageC6resize8original8capacity4moveAByxGs05__RawaB0C_SiSbtFZ
        $ss11_SetStorageC8allocate8capacityAByxGSi_tFZ
        $ss18_DictionaryStorageC4copy8originalAByxq_Gs05__RawaB0C_tFZ
        $ss18_DictionaryStorageC6resize8original8capacity4moveAByxq_Gs05__RawaB0C_SiSbtFZ
        $ss18_DictionaryStorageC8allocate8capacityAByxq_GSi_tFZ
        $sSa5countSivg
        $sSa8endIndexSivg
        $sSayxSicig
        $sSa10FoundationE19_bridgeToObjectiveCSo7NSArrayCyF
        $sSa10FoundationE36_unconditionallyBridgeFromObjectiveCySayxGSo7NSArrayCSgFZ
        $ss18_CocoaArrayWrapperV8endIndexSivg
        $sSa034_makeUniqueAndReserveCapacityIfNotB0yyFyXl_Ts5
        $sSa16_createNewBuffer14bufferIsUnique15minimumCapacity13growForAppendySb_SiSbtFyXl_Ts5
        $sSa37_appendElementAssumeUniqueAndCapacity_03newB0ySi_xntFyXl_Ts5
        $ss15ContiguousArrayV034_makeUniqueAndReserveCapacityIfNotD0yyFyXl_Ts5
        $ss15ContiguousArrayV12_endMutationyyFyXl_Ts5
        $ss15ContiguousArrayV15reserveCapacityyySiFyXl_Ts5
        $ss15ContiguousArrayV36_reserveCapacityAssumingUniqueBuffer8oldCountySi_tFyXl_Ts5
        $ss15ContiguousArrayV37_appendElementAssumeUniqueAndCapacity_03newD0ySi_xntFyXl_Ts5
        $ss12_ArrayBufferV20_consumeAndCreateNew14bufferIsUnique15minimumCapacity13growForAppendAByxGSb_SiSbtFyXl_Ts5
        $ss22_ContiguousArrayBufferV20_consumeAndCreateNew14bufferIsUnique15minimumCapacity13growForAppendAByxGSb_SiSbtFyXl_Ts5
    """.split())

    def __init__(self, abi):
        self.abi = abi
        abi.layout.setdefault('yXl', (8, 8, 0x10007, 2045))

    def _previous_hole(self, bucket, words, mask):
        """Swift passes the bucket first, then the two words of _HashTable."""
        require(bucket <= mask < (1 << 21) and not mask & (mask + 1), 'invalid bucket mask')
        start, bit = divmod(bucket, 64)
        nwords = (mask >> 6) + 1
        valid = (1 << (mask + 1)) - 1 if mask < 63 else MASK
        # The first pass examines the lower part of the initial word. After
        # wrapping, include its upper part, excluding padding in small tables.
        for distance in range(nwords + 1):
            index = (start - distance) % nwords
            holes = ~self.abi.get(words + index * 8) & valid
            if distance == 0:
                holes &= (1 << bit) - 1
            if holes:
                return index * 64 + holes.bit_length() - 1
        raise ValueError('Swift hash table has no holes')

    def _read_array(self, src, meta, index=None):
        abi = self.abi
        if src == abi.empty['array']:
            count = 0
        else:
            if src >> 60:
                raise NotImplementedError('bridged NSArray subscript')
            count = abi.get(src + 16)
            require(count <= abi.get(src + 24) >> 1, 'invalid Array count')
        if index is None:
            return count
        require(index < count, 'Array subscript out of range')
        element = abi.types.get(meta)
        if element not in abi.layout:
            raise NotImplementedError('Array subscript metadata ' + hex(meta))
        size, stride, _, _ = abi.layout[element]
        item = src + 32 + index * stride
        result = abi.reg(8)  # indirect result for a generic element
        for ref in self._references(element, item):
            abi.ref(ref, 1)
        abi.uc.mem_write(result, bytes(abi.uc.mem_read(item, size)))
        return 0

    def _bridge_strings(self, to_objc, p, meta):
        abi, vm = self.abi, self.abi.vm
        if abi.types.get(meta) != 'SS':
            raise NotImplementedError('NSArray bridge element ' + abi.types.get(meta, hex(meta)))
        if to_objc:
            n = self._read_array(p, meta)
            require(n <= 1048576, 'oversized Swift string array')
            strings = []
            for i in range(n):
                item = p + 32 + i * 16
                strings.append(abi.swift_string(abi.get(item), abi.get(item + 8)))
            return vm.objc.array_taking_ownership(vm.kit.nsstring(s) for s in strings)
        objects = vm.handle(p, 'NSArray') if p else []
        if not objects:
            return abi.empty['array']
        strings = [vm.handle(obj, 'NSString') for obj in objects]
        dst = abi.array('SS', len(strings), len(strings))
        for i, s in enumerate(strings):
            abi.put(dst + 32 + i * 16, '2Q', *abi.string(s))
        return dst

    def _array(self, name, slot, a, b, c, d):
        """Native one-pointer elements only. The yXl specialization can include nil."""
        abi = self.abi
        consume = 'consumeAndCreateNew' in name
        src = d if consume else abi.get(slot)
        if src != abi.empty['array']:
            ty = abi.types.get(abi.get(src), '')
            if not ty.startswith('s23_ContiguousArrayStorageCy'):
                raise NotImplementedError('non-native Array buffer ' + hex(src))
            element = ty[len('s23_ContiguousArrayStorageCy'):-1]
            if abi.layout.get(element, (0, 0))[1] != 8:
                raise NotImplementedError('reference Array element ' + element)
        else:
            element = 'yXl'
        count = abi.get(src + 16)
        capacity = abi.get(src + 24) >> 1
        require(count <= capacity <= 2097152, 'invalid Array bounds')
        unique = abi.vm.swift.get(src) == 1 and src not in abi.immortal
        if '_endMutation' in name:
            # endCOWMutation is a compiler lifetime fence. No guest fields change.
            return 0
        if '_appendElement' in name:
            require(unique and count == a and count < capacity, 'invalid object Array append')
            abi.put(src + 32 + count * 8, 'Q', b)  # consumes the incoming +1
            abi.put(src + 16, 'Q', count + 1)
            return 0
        if consume or '_createNewBuffer' in name:
            move, minimum, grow = bool(a & 1), b, bool(c & 1)
        elif '_makeUniqueAndReserve' in name:
            if unique:
                return 0
            move, minimum, grow = False, count + 1, True
        elif '_reserveCapacityAssumingUniqueBuffer' in name:
            require(count == a and (unique or not capacity), 'invalid Array reserve')
            if count < capacity:
                return 0
            move, minimum, grow = unique, count + 1, True
        else:
            if (unique or not a) and capacity >= a:
                return 0
            move, minimum, grow = unique, max(count, a), False
        require(not move or unique, 'shared object Array move')
        required = max(count, minimum)
        if grow:
            required = max(required, 2 * capacity if minimum > capacity else capacity)
        dst = abi.array(element, required, count) if required else abi.empty['array']
        if count:
            if move:
                abi.put(src + 16, 'Q', 0)
            else:
                for i in range(count):
                    abi.ref(abi.get(src + 32 + i * 8), 1)
            abi.uc.mem_write(dst + 32, bytes(abi.uc.mem_read(src + 32, count * 8)))
        abi.ref(src, -1)
        if consume:
            return dst
        abi.put(slot, 'Q', dst)
        return 0

    def _fields(self, meta, is_set, prepare=False):
        abi = self.abi
        name = abi.types.get(meta, '')
        prefix = (SET if is_set else DICT) + 'y'
        require(name.startswith(prefix) and name.endswith('G'), 'bad storage metadata ' + name)
        args = name[len(prefix):-1]
        if is_set:
            if args == 'SSSg':
                # String has spare inhabitants. Optional.none has a zero object word.
                abi.layout.setdefault(args, (16, 16, 0x10007, 4095))
            if args not in abi.layout:
                abi.meta(args)
            return (args,)
        # A nested Array/Set/Dictionary is a single storage pointer even
        # when its generic argument has not yet had a metadata request.
        # Only inspect concrete arguments at call time after image mapping.
        tuples = {'Si_Sit': 16, 'Sd_Sdt': 16, 'Si_S3it': 32,
                  'Si5count_Sd2mst': 16, 'Si_SiSiSit': 32}
        for key in tuple(abi.layout):
            if not args.startswith(key):
                continue
            value = args[len(key):]
            if value in tuples:
                size = tuples[value]
                abi.layout.setdefault(value, (size, size, 7, 0))
            if value.startswith(('Say', 'Shy', 'SDy')) and value.endswith('G'):
                abi.layout.setdefault(value, (8, 8, 0x10007, 2045))
        if prepare:
            return
        pairs = [(key, args[len(key):]) for key in abi.layout
                 if args.startswith(key) and args[len(key):] in abi.layout]
        if len(pairs) != 1:
            raise NotImplementedError('dictionary fields ' + name)
        return pairs[0]

    def _allocate(self, meta, n, is_set):
        abi = self.abi
        if not is_set:
            self._fields(meta, False, prepare=True)
            return abi.dictionary(meta, n)
        require(0 <= n <= 1048576, 'set capacity')
        element, = self._fields(meta, True)
        scale = max(1, ((n * 4 + 2) // 3 - 1).bit_length())
        buckets = 1 << scale
        words = (buckets + 63) // 64
        p = abi.allocate(meta, 56 + 8 * words, 15)
        elements = abi.vm.alloc(abi.layout[element][1] * buckets)
        seed = int.from_bytes(os.urandom(8), 'little')
        abi.put(p + 16, '5Q', 0, buckets * 3 // 4, scale, seed, elements)
        if buckets < 64:
            abi.put(p + 56, 'Q', MASK ^ ((1 << buckets) - 1))
        return p

    def _new_buffer(self, meta, src, capacity, is_set):
        abi = self.abi
        empty = abi.empty['set' if is_set else 'dictionary']
        old_capacity = abi.get(src + 24)
        if src == empty:
            # A mutable empty allocation needs a real bucket array. Never
            # overwrite the immortal singleton or use its zero scale.
            return self._allocate(meta, capacity or 0, is_set)
        old_scale = abi.get(src + 32, 'B')
        require(1 <= old_scale <= 21 and old_capacity == (1 << old_scale) * 3 // 4,
                'invalid storage scale')
        require(abi.get(src + 16) <= old_capacity, 'invalid storage count')
        if capacity is None:
            # Exact layout, age and seed are required for bucket-for-bucket
            # copying. A mapValues call may change the destination value type.
            dst = self._allocate(meta, old_capacity, is_set)
            require(abi.get(dst + 32, 'B') == old_scale, 'copy changed scale')
            abi.put(dst + 32, '2Q', abi.get(src + 32), abi.get(src + 40))
            return dst
        dst = self._allocate(meta, max(capacity, old_capacity), is_set)
        abi.put(dst + 33, 'B', abi.get(src + 33, 'B'))
        abi.put(dst + 36, 'I', (abi.get(src + 36, 'I') + 1) & 0xffffffff)
        return dst

    def _references(self, ty, p):
        """Strong references to release when clearing a unique buffer."""
        abi = self.abi
        size, _, flags, _ = abi.layout[ty]
        if not flags & 0x10000:
            return
        if ty in ('SS', 'SSSg'):
            ref = abi.get(p + 8)
            if not ref >> 63:  # small and immortal strings carry no +1
                yield ref
        elif ty == 'SS_SSt':
            yield from self._references('SS', p)
            yield from self._references('SS', p + 16)
        elif ty in ('SS_Sdt', 's6UInt16V_SSt'):
            yield from self._references('SS', p + (0 if ty == 'SS_Sdt' else 8))
        elif ty in abi.ref_offsets:
            for off in abi.active_offsets(ty,p):
                ref = abi.get(p+off)
                if not ref >> 63:
                    yield ref
        elif size == 8 and (ty in ('SO', 'yXl', '10Foundation3URLV') or ty.startswith(('Say', 'SDy', 'Shy'))):
            yield abi.get(p)
        else:
            raise NotImplementedError('collection destroy ' + ty)

    def _remove_all(self, slot, unique, is_set):
        abi = self.abi
        p = abi.get(slot)
        count = abi.get(p + 16)
        if not count:
            return 0
        meta = abi.get(p)
        fields = self._fields(meta, is_set)
        if not unique:
            new = self._allocate(meta, abi.get(p + 24), is_set)
            abi.put(slot, 'Q', new)
            abi.ref(p, -1)
            return 0
        scale = abi.get(p + 32, 'B')
        require(1 <= scale <= 21, 'invalid collection scale')
        buckets = 1 << scale
        words = (buckets + 63) // 64
        bitmap = p + (56 if is_set else 64)
        mask = (1 << buckets) - 1 if buckets < 64 else MASK
        refs, seen = [], 0
        for i in range(words):
            occupied = abi.get(bitmap + i * 8) & mask
            while occupied:
                index = i * 64 + (occupied & -occupied).bit_length() - 1
                for j, ty in enumerate(fields):
                    ptr = abi.get(p + 48 + j * 8) + index * abi.layout[ty][1]
                    refs.extend(self._references(ty, ptr))
                occupied &= occupied - 1
                seen += 1
        require(seen == count, 'collection count and bitmap disagree')
        for ref in refs:
            abi.ref(ref, -1)
        abi.uc.mem_write(bitmap, bytes(words * 8))
        abi.put(bitmap, 'Q', MASK ^ mask)
        abi.put(p + 16, 'Q', 0)
        abi.put(p + 36, 'I', (abi.get(p + 36, 'I') + 1) & 0xffffffff)
        return 0

    def call(self, name, a, b=0, c=0, *rest):
        if name not in self.functions:
            raise NotImplementedError(name)
        abi = self.abi
        this = abi.uc.reg_read(SELF)
        if name == '$ss10_HashTableV12previousHole6beforeAB6BucketVAF_tF':
            return self._previous_hole(a, b, c)
        if name in ('$sSa5countSivg', '$sSa8endIndexSivg'):
            return self._read_array(a, b)
        if name == '$sSayxSicig':
            return self._read_array(b, c, a)
        if name.startswith('$sSa10FoundationE'):
            return self._bridge_strings('bridgeToObjectiveC' in name, a, b)
        if name == '$ss18_CocoaArrayWrapperV8endIndexSivg':
            return len(abi.vm.handle(a, 'NSArray'))
        if name.endswith('yXl_Ts5'):
            return self._array(name, this, a, b, c, rest[0] if rest else 0)
        if name.startswith('$sSh15minimumCapacity'):
            if not a:
                return abi.empty['set']
            if b not in abi.types:
                raise NotImplementedError('set element metadata ' + hex(b))
            return self._allocate(abi.meta(SET + 'y' + abi.types[b] + 'G'), a, True)
        if '9removeAll' in name:
            return self._remove_all(this, bool(a & 1), 'NativeSet' in name)
        is_set = 'SetStorage' in name
        if '8allocate' in name:
            return self._allocate(this, a, is_set)
        return self._new_buffer(this, a, b if '6resize' in name else None, is_set)
