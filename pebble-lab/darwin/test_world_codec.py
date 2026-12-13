"""Exercise Pebble's real ARM64 SaveDB world metadata path, without LC_MAIN."""
import json
import sys

from runtime import BASE, Darwin
from foundation import RESULT, SELF, X1
from world_codec import ENCODE, DECODE, WORLD, ENTITY, EFFECT
from test_foundation import SAVE, check

FIND = '_$ss22__RawDictionaryStorageC4findys10_HashTableV6BucketV6bucket_Sb5foundtxSHRzlFSS_Tg5'
INIT = '_$s'+WORLD+'2id4name4seed8gameMode10difficultyACSS_SSs5Int32VS2itcfC'


def run(path):
    vm = Darwin(path, frameworks=True, diagnostic=True)
    try:
        abi, fs = vm.abi, vm.foundation
        item=dict(id=98,count=3,damage=2,label='测试',ench=[dict(id='test',lvl=1)],
                  data=dict(charged=False,potion='test',trim=dict(pattern='A',material='B'),
                            contents=[None,dict(id=7,count=1,damage=0,ench=[],data={})],
                            priorWork=8,repairUnits=4,flight=2,sherds=['one','two'],lodestone=[-1,2,3,0]))
        record=dict(type='container',x=-7,y=-51,z=98,items=[item,None],sherds=['hello',None],
                    times=[0,1,2],glowing=False,lootSeed=-23,progress=0.75,lines=['测试'],item=item)
        ptr=fs.world._make_block(record)
        check(fs.world._block(ptr)==record,'block entity or occupied item slot changed')
        check(fs.world._item(0) is None,'nil item')
        print('PASS Swift block entity, nested inventory, optional fields, trim and enchantments')
        for ty,fields in ((ENTITY,dict(variant=-1,sheared=False,open=1.125,gene='test',
                                       swimTarget=[0.125,-36.5,120.0])),
                          (EFFECT,dict(id='test',duration=2,amplifier=3,ambient=False))):
            fs.world._layout(ty)
            p=vm.alloc(abi.layout[ty][1])
            fs.world._store(p,fields,ty)
            check(fs.world._record(p,ty)==fields,'optional Codable fields changed')
        print('PASS EntityData and ActiveEffect optionals')
        vm.uc.reg_write(SELF, vm.image.symbols[SAVE+'N'])
        db = vm.call(SAVE+'ACycfC')

        def save(method, *args):
            vm.uc.reg_write(SELF, db)
            return vm.call(SAVE+method, *args)

        def lookup(table, key, stride):
            vm.uc.reg_write(SELF, table)
            index = vm.call(FIND, *abi.string(key))
            check(vm.uc.reg_read(X1) & 1, 'ARM64 dictionary lookup failed: '+key)
            return abi.get(table+56)+index*stride

        record = vm.alloc(144)
        ident, title = 'world1', '测试世界 "A" / UTF-8'
        vm.uc.reg_write(RESULT, record)
        vm.call(INIT, *abi.string(ident), *abi.string(title), 0xfffffff9, 1, 2)
        # Independent offsets for this binary. Change exactly one dimension,
        # plus signed values and nonempty rules, to rule out default responses.
        dim = lookup(abi.get(record+80), '1', 32)
        abi.put(dim, 'qq??6xq', 850, 933, True, False, 1010)
        abi.put(record+88, 'qqq', -117, 64, 333)
        rules = {'doDaylightCycle': 0.0, 'randomTickSpeed': 3.5, 'keepInventory': 1.0}
        abi.put(record+112, 'Q', fs.world._store_mapping(rules, 'Sd'))
        abi.put(record+120, '?7xqq', True, 4, 301)
        stamp = abi.get(record+56, 'd')
        default = dict(time=0, dayTime=1000, raining=False, thundering=False, weatherTimer=24000)
        dims = {'0': default, '1': dict(default, time=850, dayTime=933, raining=True,
                                       weatherTimer=1010), '2': default}
        expected = dict(id=ident, name=title, seed=-7, gameMode=1, difficulty=2,
                        lastPlayed=stamp, version='pebble-1.0.6', dims=dims, gameRules=rules,
                        spawnX=-117, spawnY=64, spawnZ=333, dragonKilled=True,
                        gatewaysSpawned=4, nextEntityId=301)
        save('8putWorldyyAA0F6RecordVF', record)
        row, = fs.db.execute('SELECT id,json,lastPlayed FROM worlds').fetchall()
        check(row[0] == ident and row[2] == stamp and json.loads(row[1]) == expected,
              'stored world does not match guest fields')
        check(fs.db.execute('PRAGMA database_list').fetchall() == [(0, 'main', '')],
              'expected in-memory database')
        print('PASS ARM64 WorldRecord.init -> SaveDB.putWorld, SQLite, UTF-8, three dimensions')
        listed = save('10listWorldsSayAA11WorldRecordVGyF')
        check(abi.get(listed+16) == 1 and fs.world._record(listed+32, WORLD) == expected,
              'listWorlds mismatch')
        read = vm.alloc(144)
        vm.uc.reg_write(RESULT, read)
        save('8getWorldyAA0F6RecordVSgSSF', *abi.string(ident))
        check(fs.world._record(read, WORLD) == expected, 'getWorld mismatch')
        for key, value in rules.items():
            check(abi.get(lookup(abi.get(read+112), key, 8), 'd') == value, 'rule '+key)
        check(abi.get(lookup(abi.get(read+80), '1', 32), 'q') == 850, 'dimension time')
        check(vm.events[ENCODE] == 1 and vm.events[DECODE] == 2 and not fs.statements,
              'unexpected Codable or SQLite call count')
        print('PASS ARM64 listWorlds + getWorld, original Swift dictionary lookups')
        abi.put(record+56, 'd', float('nan'))
        save('8putWorldyyAA0F6RecordVF', record)
        check(fs.db.execute('SELECT id,json,lastPlayed FROM worlds').fetchall() == [row],
              'non-finite timestamp overwrote the saved record')
        fs.db.execute('UPDATE worlds SET json=?', ('{"id":"incomplete"}',))
        check(save('10listWorldsSayAA11WorldRecordVGyF') == abi.empty['array'],
              'guest accepted incomplete record')
        print('PASS guest try? rejects non-finite and incomplete world records')
    finally:
        vm.close()


if __name__ == '__main__':
    run(sys.argv[1] if len(sys.argv)>1 else BASE/'input/actions-48993928041/Pebble.app')
