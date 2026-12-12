"""Run Pebble's ARM64 collection specializations on the unmodified executable."""
from pathlib import Path
import sys
from runtime import Darwin
from unicorn.arm64_const import UC_ARM64_REG_X20 as SELF, UC_ARM64_REG_X1 as X1, UC_ARM64_REG_X8 as X8

APP = Path(__file__).resolve().parents[1] / 'input/actions-48993928041/Pebble.app'
NATIVE = '_$ss17_NativeDictionaryV'
MUTATING_FIND = NATIVE + '12mutatingFind_8isUniques10_HashTableV6BucketV6bucket_Sb5foundtx_SbtF'
INSERT = NATIVE + '7_insert2at3key5valueys10_HashTableV6BucketV_xnq_ntF'
FIND = '_$ss22__RawDictionaryStorageC4findys10_HashTableV6BucketV6bucket_Sb5foundtxSHRzlF'
SET_INSERT = '_$sSh8_VariantV6insertySb8inserted_x17memberAfterInserttxnFSS_Tg5'
SET_CONTAINS = '_$sSh8containsySbxFSS_Tg5'


def recipe_delete(vm):
    abi = vm.abi
    previous = '$ss10_HashTableV12previousHole6beforeAB6BucketVAF_tF'
    gate = abi.symbols['_' + previous]
    words = vm.alloc(16)
    mask = (1 << 64) - 1
    abi.put(words, '2Q', mask ^ (1 << 62), mask ^ (1 << 19))
    assert vm.call(gate, 65, words, 127) == 62
    assert vm.call(gate, 0, words, 127) == 83
    abi.put(words, 'Q', mask ^ (1 << 6))
    assert vm.call(gate, 1, words, 7) == 6

    # Query Pebble's own hash function on an empty eight-bucket table. At
    # most 17 candidates are needed for a chain of three colliding keys.
    spec = 'SS_SaySSGTg5'
    vm.uc.reg_write(SELF, abi.meta('s18_DictionaryStorageCySSSaySSGG'))
    table = vm.call(abi.symbols['_$ss18_DictionaryStorageC8allocate8capacityAByxq_GSi_tFZ'], 6)

    def lookup(key):
        vm.uc.reg_write(SELF, table)
        bucket = vm.call(FIND + 'SS_Tg5', *key)
        return bucket, bool(vm.uc.reg_read(X1) & 1)

    groups = [[] for _ in range(8)]
    for i in range(17):
        key = abi.string('recipe-' + str(i))
        ideal, found = lookup(key)
        assert not found
        keys = groups[ideal]
        keys.append(key)
        if len(keys) == 3:
            break
    assert len(keys) == 3
    values = []
    for i, key in enumerate(keys):
        index, found = lookup(key)
        assert not found and index == (ideal + i) % 8
        value = abi.array('SS', 1, 1)
        abi.put(value + 32, '2Q', *abi.string('ingredient-' + str(i)))
        values.append(value)
        vm.call(INSERT + spec, index, *key, value, table)
    before = vm.events[previous]
    age = abi.get(table + 36, 'I')
    vm.call(NATIVE + '7_delete2atys10_HashTableV6BucketV_tF' + spec, ideal, table)
    assert vm.events[previous] == before + 1
    assert abi.get(table + 16) == 2 and abi.get(table + 36, 'I') == (age + 1) & 0xffffffff
    assert not lookup(keys[0])[1]
    for offset, key in enumerate(keys[1:]):
        bucket, found = lookup(key)
        assert found and bucket == (ideal + offset) % 8
        assert abi.get(abi.get(table + 56) + 8 * bucket) == values[offset + 1]
    print('PASS ARM64 recipe Dictionary<String,[String]> colliding deletion, previousHole wrap and relocation')


def dictionary(vm, ty):
    abi = vm.abi
    slot = vm.alloc(8)
    empty = abi.empty['dictionary']
    abi.put(slot, 'Q', empty)
    original = bytes(vm.uc.mem_read(empty, 96))
    spec = ty + '_SiTg5'
    keys = [abi.string('pebble-key-' + str(i)) if ty == 'SS' else (i * 17,) for i in range(100)]
    if ty == 'SS':
        keys[0] = abi.string('guest-long-string-key-000')
        keys[1] = abi.string('café')

    def insert(i):
        obj = abi.get(slot)
        vm.uc.reg_write(SELF, slot)
        bucket = vm.call(MUTATING_FIND + spec, *keys[i], int(vm.swift.get(obj) == 1))
        assert not vm.uc.reg_read(X1) & 1
        vm.call(INSERT + spec, bucket, *keys[i], 3000 + i, abi.get(slot))

    def check(obj, n):
        assert abi.get(obj + 16) == n
        for i, key in enumerate(keys[:n + 1]):
            vm.uc.reg_write(SELF, obj)
            bucket = vm.call(FIND + ty + '_Tg5', *key)
            assert bool(vm.uc.reg_read(X1) & 1) == (i < n)
            if i < n:
                assert abi.get(abi.get(obj + 56) + 8 * bucket) == 3000 + i

    for i in range(10):
        insert(i)
    shared = abi.ref(abi.get(slot), 1)
    insert(10)
    copy = abi.get(slot)
    assert shared != copy and vm.swift[shared] == 1
    assert abi.get(shared + 40) == abi.get(copy + 40)
    check(shared, 10)
    check(copy, 11)
    insert(11)
    full = abi.ref(abi.get(slot), 1)
    assert abi.get(full + 24) == 12
    insert(12)
    check(full, 12)
    check(abi.get(slot), 13)
    for i in range(13, len(keys)):
        insert(i)
    check(abi.get(slot), len(keys))
    assert bytes(vm.uc.mem_read(empty, 96)) == original
    remove = abi.symbols[NATIVE + '9removeAll8isUniqueySb_tF']
    keep = abi.ref(abi.get(slot), 1)
    vm.uc.reg_write(SELF, slot)
    vm.call(remove, 0)
    assert abi.get(slot) != keep and vm.swift[keep] == 1
    check(keep, len(keys))
    check(abi.get(slot), 0)
    insert(0)
    ptr = abi.get(slot)
    vm.uc.reg_write(SELF, slot)
    vm.call(remove, 1)
    assert abi.get(slot) == ptr
    check(ptr, 0)
    print('PASS ARM64 Dictionary<' + ty + ', Si> insert + find 100, COW, shared resize, move resize, clear')


def string_set(vm):
    abi = vm.abi
    slot, result = vm.alloc(8), vm.alloc(16)
    empty = abi.empty['set']
    original = bytes(vm.uc.mem_read(empty, 96))
    init = abi.symbols['_$sSh15minimumCapacityShyxGSi_tcfC']
    assert vm.call(init, 0, abi.meta('SS')) == empty
    assert abi.get(vm.call(init, 100, abi.meta('SS')) + 24) >= 100
    abi.put(slot, 'Q', empty)
    keys = [abi.string('set-key-' + str(i)) for i in range(100)]

    def insert(i):
        vm.uc.reg_write(SELF, slot)
        return vm.call(SET_INSERT, result, *keys[i])

    def check(p, n):
        assert abi.get(p + 16) == n
        for i, key in enumerate(keys[:n + 1]):
            assert bool(vm.call(SET_CONTAINS, *key, p)) == (i < n)

    for i in range(10):
        assert insert(i)
    shared = abi.ref(abi.get(slot), 1)
    assert insert(10)
    assert abi.get(slot) != shared
    check(shared, 10)
    assert insert(11)
    full = abi.ref(abi.get(slot), 1)
    for i in range(12, len(keys)):
        assert insert(i)
    assert not insert(0)
    check(full, 12)
    check(abi.get(slot), len(keys))
    remove = abi.symbols['_$ss10_NativeSetV9removeAll8isUniqueySb_tF']
    vm.uc.reg_write(SELF, slot)
    vm.call(remove, 1)
    check(abi.get(slot), 0)
    assert bytes(vm.uc.mem_read(empty, 96)) == original
    print('PASS ARM64 Set<SS> insert + contains 100, duplicate, COW, shared resize, move resize, clear')


def string_bridge(vm):
    abi = vm.abi
    to_objc = abi.symbols['_$sSa10FoundationE19_bridgeToObjectiveCSo7NSArrayCyF']
    from_objc = abi.symbols['_$sSa10FoundationE36_unconditionallyBridgeFromObjectiveCySayxGSo7NSArrayCSgFZ']
    end_index = abi.symbols['_$ss18_CocoaArrayWrapperV8endIndexSivg']
    strings = ['', 'pebble', 'é', '地形纹理_石头.png']
    buf = abi.array('SS', len(strings), len(strings))
    for i, s in enumerate(strings):
        abi.put(buf + 32 + 16 * i, '2Q', *abi.string(s))
    p = vm.call(to_objc, buf, abi.meta('SS'))
    assert vm.call(end_index, p) == len(strings)
    children = list(vm.handle(p, 'NSArray'))
    assert [vm.handle(child, 'NSString') for child in children] == strings
    out = vm.call(from_objc, p, abi.meta('SS'))
    vm.ref(p, -1)
    assert p not in vm.objects and all(child not in vm.objects for child in children)
    for i, s in enumerate(strings):
        item = out + 32 + 16 * i
        assert abi.swift_string(abi.get(item), abi.get(item + 8)) == s
    assert vm.call(from_objc, 0, abi.meta('SS')) == abi.empty['array']
    print('PASS String Array / NSArray roundtrip, nil, Unicode and owned object release')


def random_pick(vm):
    abi = vm.abi
    rng = vm.alloc(16)
    out = vm.alloc(16)
    data = abi.array('Si', 8, 4)
    abi.put(data + 32, '4Q', 21, 34, 55, 89)
    assert vm.call(abi.symbols['_$sSa8endIndexSivg'], data, abi.meta('Si')) == 4
    for i, expected in enumerate((21, 34, 55, 89)):
        abi.put(rng, '4I', i << 30, 0, 0, 0)
        vm.uc.reg_write(X8, out)
        vm.uc.reg_write(SELF, rng)
        vm.call('_$s10PebbleCore7RandomXV4pickyxSayxGlF', data, abi.meta('Si'))
        assert abi.get(out) == expected
    print('PASS ARM64 PebbleCore.RandomX.pick Array<Int> four deterministic draws')


def object_array(vm):
    abi = vm.abi
    slot = vm.alloc(8)
    empty = abi.empty['array']
    original = bytes(vm.uc.mem_read(empty, 96))
    abi.put(slot, 'Q', empty)
    objects = [abi.allocate(abi.meta('SO'), 16, 7) for _ in range(4)]

    def mutate(prefix, *args):
        name, = [s for s in abi.symbols if s.startswith('_$s' + prefix) and s.endswith('yXl_Ts5')]
        vm.uc.reg_write(SELF, slot)
        vm.call(abi.symbols[name], *args)
        return abi.get(slot)

    def check(p, n):
        assert abi.get(p + 16) == n and abi.get(p + 24) >> 1 >= n
        assert [abi.get(p + 32 + i * 8) for i in range(n)] == objects[:n]

    mutate('Sa034_makeUnique')
    p = mutate('Sa37_append', 0, objects[0])
    check(p, 1)
    mutate('Sa16_createNewBuffer', 1, 2, 1)
    assert p not in vm.swift
    old = mutate('Sa37_append', 1, objects[1])
    check(old, 2)
    abi.ref(old, 1)
    mutate('Sa034_makeUnique')
    new = mutate('Sa37_append', 2, objects[2])
    check(old, 2)
    check(new, 3)
    assert vm.swift[old] == 1 and [vm.swift[p] for p in objects] == [2, 2, 1, 1]
    # The original ARM64 ItemStack? specialization calls _consumeAndCreateNew.
    abi.ref(new, 1)
    copied = vm.call('_$ss12_ArrayBufferV20_consumeAndCreateNewAByxGyF10PebbleCore9ItemStackCSg_Tg5', new)
    check(copied, 3)
    assert copied != new and vm.swift[new] == 1
    assert [vm.swift[p] for p in objects] == [3, 3, 2, 1]
    mutate('s15ContiguousArrayV15reserve', 8)
    mutate('s15ContiguousArrayV034_makeUnique')
    mutate('s15ContiguousArrayV36_reserve', 3)
    mutate('s15ContiguousArrayV37_append', 3, objects[3])
    check(mutate('s15ContiguousArrayV12_endMutation'), 4)
    assert bytes(vm.uc.mem_read(empty, 96)) == original
    print('PASS ARM64 object Array.Buffer consume, native append, reserve, COW and reference counts')


if __name__ == '__main__':
    vm = Darwin(sys.argv[1] if len(sys.argv) > 1 else APP, diagnostic=True)
    try:
        abi=vm.abi
        addr=abi.symbols['_swift_isUniquelyReferenced_nonNull_native']
        p=abi.array('Si',2,2)
        for q in (0,abi.empty['array'],p):
            assert vm.call(addr,q)==abi.unique(q)
        for delta in (1,1,-1,-1,-1):
            abi.ref(p,delta)
            assert vm.call(addr,p)==abi.unique(p)
        print('PASS native COW import agrees with reference counts')
        p=abi.array('Si',1,1)
        hold=abi.symbols['_swift_unownedRetain']
        promote=abi.symbols['_swift_unownedRetainStrong']
        drop=abi.symbols['_swift_unownedRelease']
        assert vm.call(hold,p)==p and vm.swift[p]==1
        assert vm.call(promote,p)==p and vm.swift[p]==2
        abi.ref(p,-2)
        try:
            vm.call(promote,p)
        except ValueError as exc:
            assert 'expired' in str(exc)
        else:
            raise AssertionError('expired unowned reference was revived')
        vm.call(drop,p)
        assert p not in abi.unowned
        print('PASS unowned lifetime, promotion and expiration')
        recipe_delete(vm)
        string_bridge(vm)
        random_pick(vm)
        object_array(vm)
        dictionary(vm, 'SS')
        dictionary(vm, 'Si')
        string_set(vm)
    except Exception:
        print(list(vm.recent), vm.trace[-8:])
        raise
    finally:
        vm.close()
