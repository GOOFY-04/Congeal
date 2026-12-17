"""Run the original ARM64 SaveDB and settings methods, then test isolation."""
import struct
import sys
from types import SimpleNamespace
from unittest.mock import patch
from pathlib import Path
import stat

from runtime import BASE, Darwin
from foundation import (APPEND, DB, QUEUE_INIT, CONCURRENT, QOS_VALUES, X1,
                        RESULT, ROOT, SELF, D0, DATE_INIT, DATE_EPOCH, CONTENTS,
                        SPACES, TRIM, CONTAINS, COMPONENTS, REPLACE, VARARG, FORMAT, PRINT,
                        RESOURCES, PROGRAM, PACK, PACK_COPY, ARGUMENTS, TO_DATA, TO_NSDATA,
                        DATA_INDEX, NS_NOT_FOUND)

SAVE = '_$s10PebbleCore6SaveDBC'


def check(cond, why):
    if not cond:
        raise AssertionError(why)


def original(vm):
    fs = vm.foundation
    check(set(fs.functions) <= {s[1:] for s in vm.image.binds.values()}, 'unknown import')
    vm.uc.reg_write(SELF, vm.image.symbols[SAVE + 'N'])
    obj = vm.call(SAVE + 'ACycfC')
    check(obj and fs.handle and vm.abi.get(obj + 16) == fs.handle, 'SaveDB init')
    check(vm.events['sqlite3_exec'] == 7 and vm.events['msg.fileExistsAtPath:'] == 1,
          'schema initialization and legacy save check')
    check(fs.db.execute('PRAGMA database_list').fetchall() == [(0, 'main', '')],
          'unexpected database files')
    tables = {row[0] for row in fs.db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
    check(tables == {'worlds', 'player', 'advancements', 'chunks'}, 'schema')
    vm.uc.reg_write(SELF, obj)
    worlds = vm.call(SAVE + '10listWorldsSayAA11WorldRecordVGyF')
    keys = vm.call(SAVE + '12getChunkKeysyShySSGSSF', *vm.abi.string('world'))
    check(worlds == vm.abi.empty['array'] and keys == vm.abi.empty['set'], 'fresh saves')
    check(not fs.statements and vm.events['sqlite3_step'] == 2 and vm.events['sqlite3_finalize'] == 2,
          'original statement lifecycle')
    print('PASS ARM64 SaveDB.init, four tables, listWorlds and getChunkKeys')

    settings = vm.alloc(256)
    vm.uc.reg_write(RESULT, settings)
    vm.call('_$s10PebbleCore12loadSettingsAA0D0VyF')
    check(vm.abi.get(settings) == 8 and vm.abi.get(settings + 8) == 70 and
          vm.abi.get(settings + 56) == 120, 'default render distance, FOV, FPS')
    binds = vm.call('_$s10PebbleCore12loadKeybindsSDyS2SGyF')
    check(vm.abi.get(binds + 16) == 13, 'default keybinds')
    check(vm.events[CONTENTS] == 2 and vm.events['swift_errorRelease'] == 2, 'Swift try?')
    print('PASS ARM64 loadSettings and loadKeybinds used the missing-file fallback')
    return obj


def transactions(vm, obj):
    fs, out = vm.foundation, vm.alloc(8)
    db = fs.handle

    def c(text):
        return vm.bytes(text.encode() + bytes(1))

    def sql(op, *args):
        return fs.call('sqlite3_' + op, *args)

    def prepare(query):
        check(sql('prepare_v2', db, c(query), 0xffffffff, out, 0) == 0, fs.error)
        return vm.abi.get(out)

    def bind(stmt, i, text):
        check(sql('bind_text', stmt, i, c(text), 0xffffffff, 2**64-1) == 0, fs.error)

    for unsafe in ("ATTACH DATABASE '' AS extra", 'PRAGMA temp_store=FILE',
                   'BEGIN; COMMIT', 'SELECT load_extension(NULL)'):
        check(sql('exec', db, c(unsafe)) == 23, 'unrestricted SQLite exec')
        check(sql('prepare_v2', db, c(unsafe), 0xffffffff, out) == 23 and
              not vm.abi.get(out), 'unrestricted SQLite prepare')
    check(sql('exec', db, c('BEGIN')) == 0, 'transaction')
    stmt = prepare('INSERT OR REPLACE INTO chunks(world, dim, cx, cz, data) VALUES(?,?,?,?,?)')
    check(sql('close', db) == 5, 'close with pending statement')
    world = "guest's world"
    bind(stmt, 1, world)
    for i, n in enumerate((0, -2, 7), 2):
        check(sql('bind_int', stmt, i, n & 0xffffffff) == 0, 'bind int')
    data = b'VCK1\0\1\xff'
    check(sql('bind_blob', stmt, 5, vm.bytes(data), len(data), 2**64-1) == 0, 'bind blob')
    check(sql('step', stmt) == 101 and sql('finalize', stmt) == 0, 'insert')
    stmt = prepare('SELECT data FROM chunks WHERE world=? AND dim=? AND cx=? AND cz=?')
    bind(stmt, 1, world)
    for i, n in enumerate((0, -2, 7), 2):
        check(sql('bind_int', stmt, i, n & 0xffffffff) == 0, 'bind int')
    check(sql('step', stmt) == 100 and sql('column_bytes', stmt, 0) == len(data), 'row')
    check(vm.uc.mem_read(sql('column_blob', stmt, 0), len(data)) == data, 'blob')
    check(sql('step', stmt) == 101 and sql('finalize', stmt) == 0, 'select')
    check(sql('exec', db, c('ROLLBACK')) == 0 and
          fs.db.execute('SELECT count(*) FROM chunks').fetchone() == (0,), 'rollback')
    print('PASS parameter binding, BLOB roundtrip, rollback and restricted SQL')
    payload = '{"name":"' + 'a'*5000 + '"}'
    stamp = 1234567.25
    stmt = prepare('INSERT OR REPLACE INTO worlds(id, json, lastPlayed) VALUES(?,?,?)')
    bind(stmt, 1, world)
    bind(stmt, 2, payload)
    vm.uc.reg_write(D0, struct.unpack('<Q', struct.pack('<d', stamp))[0])
    check(sql('bind_double', stmt, 3) == 0 and sql('step', stmt) == 101, 'double')
    check(sql('finalize', stmt) == 0 and
          fs.db.execute('SELECT lastPlayed FROM worlds').fetchone() == (stamp,), 'timestamp')
    stmt = prepare('SELECT json FROM worlds WHERE id=?')
    bind(stmt, 1, world)
    check(sql('step', stmt) == 100, 'JSON lookup')
    addr = sql('column_text', stmt, 0)
    check(vm.uc.mem_read(addr, len(payload)+1) == payload.encode() + b'\0', 'large JSON value')
    check(sql('finalize', stmt) == 0, 'finalize lookup')
    vm.uc.reg_write(SELF, obj)
    vm.call(SAVE + '11deleteWorldyySSF', *vm.abi.string(world))
    check(not fs.statements and not fs.db.in_transaction and
          fs.db.execute('SELECT count(*) FROM worlds').fetchone() == (0,), 'deleteWorld')
    print('PASS ARM64 deleteWorld committed guest transaction')


def values(vm):
    fs = vm.foundation
    qos, attr, freq = vm.alloc(16), vm.alloc(8), vm.alloc(8)
    vm.uc.reg_write(RESULT, qos)
    fs.call(next(n for n in QOS_VALUES if 'userInitiated' in n))
    vm.uc.reg_write(RESULT, attr)
    fs.call(CONCURRENT)
    queue = fs.call(QUEUE_INIT, *vm.abi.string('guest'), qos, attr, freq, 0)
    check(vm.handle(queue, 'OS_dispatch_queue') ==
          dict(label='guest', concurrent=True, qos=0x19), 'queue state')
    seconds = struct.unpack('<Q', struct.pack('<d', 1700000000.125))[0]
    date = vm.alloc(8)
    vm.uc.reg_write(RESULT, date)
    vm.uc.reg_write(D0, seconds)
    fs.call(DATE_INIT)
    vm.uc.reg_write(D0, 0)
    vm.uc.reg_write(SELF, date)
    fs.call(DATE_EPOCH)
    check(vm.uc.reg_read(D0) == seconds, 'Date epoch')
    print('PASS Dispatch queue value ABI and reference date conversion')


def strings(vm):
    fs = vm.foundation
    meta = vm.abi.meta('SS')

    def string(text):
        return vm.bytes(struct.pack('<QQ', *vm.abi.string(text)))

    def result(lo):
        return vm.abi.swift_string(lo, vm.uc.reg_read(X1))

    vm.uc.reg_write(SELF, string('polished_deepslate_stairs'))
    check(fs.call(CONTAINS, string('deepslate'), meta, meta) == 1, 'substring search')
    check(fs.call(CONTAINS, string('tuff'), meta, meta) == 0, 'substring mismatch')
    check(fs.call(CONTAINS, string(''), meta, meta) == 0, 'empty search')
    replaced = fs.call(REPLACE, string('_stairs'), string(''), 0, 0, 0, 1, meta, meta)
    check(result(replaced) == 'polished_deepslate', 'replace')
    parts = fs.call(COMPONENTS, string('_'), meta, meta)
    check(vm.abi.get(parts + 16) == 3 and
          [fs._string(parts + 32 + i*16) for i in range(3)] ==
          ['polished', 'deepslate', 'stairs'], 'string components')
    charset = vm.alloc(8)
    vm.uc.reg_write(RESULT, charset)
    fs.call(SPACES)
    vm.uc.reg_write(SELF, string(' \tseed\n  '))
    check(result(fs.call(TRIM, charset, meta)) == 'seed\n', 'whitespaces excludes newline')
    print('PASS Foundation string search, replacement, components and trimming')


def formatting(vm):
    fs = vm.foundation
    args = vm.abi.allocate(vm.abi.meta('s23_ContiguousArrayStorageCys7CVarArg_pG'), 192, 7)
    vm.abi.put(args + 16, 'QQ', 4, 8)
    for i, (ty, value) in enumerate([('Sd', 0.375), ('Si', -9), ('Si', 2), ('Si', 255)]):
        ptr = args + 32 + i*40
        vm.abi.put(ptr, 'd' if ty == 'Sd' else 'q', value)
        vm.abi.put(ptr + 24, 'QQ', vm.abi.meta(ty), fs.data[VARARG[ty]])
    check(fs.call(FORMAT, *vm.abi.string('%p'), args) is NotImplemented, 'unsupported format')
    lo = fs.call(FORMAT, *vm.abi.string('%.3fms (%d, %02d, #%06x) %%'), args)
    hi = vm.uc.reg_read(X1)
    check(args not in vm.swift, 'variadic ownership')
    any_array = vm.alloc(64)
    vm.abi.put(any_array + 16, 'QQ', 1, 2)
    vm.abi.put(any_array + 32, '4Q', lo, hi, 0, vm.abi.meta('SS'))
    fs.call(PRINT, any_array, *vm.abi.string(' '), *vm.abi.string('\n'))
    check(vm.stdout.endswith(b'0.375ms (-9, 02, #0000ff) %\n'), 'formatting and print')
    print('PASS numeric Swift CVarArg formatting, existential print and limits')


def isolation(vm):
    fs, out = vm.foundation, vm.alloc(8)
    vm.uc.reg_write(RESULT, out)
    vm.call('_$s10PebbleCore12vcSupportDir10Foundation3URLVyF')
    check(vm.handle(vm.abi.get(out), 'NSURL') == ROOT, 'support path')
    vm.uc.reg_write(SELF, out)
    for bad in ('../pebble.db', 'C:/data', '\\server', '/etc', 'a/../b'):
        try:
            fs.call(APPEND, *vm.abi.string(bad))
        except ValueError:
            continue
        raise AssertionError('escaping URL component ' + bad)
    for bad in (DB + '.other', DB + '/../pebble.db', ':memory:', 'file:database'):
        name = vm.bytes(bad.encode() + bytes(1))
        check(fs.call('sqlite3_open_v2', name, out, 0x10006) == 14 and
              not vm.abi.get(out) and fs.db is None, 'escaping sqlite path')
    print('PASS URL and database path isolation')


def resources(vm):
    fs = vm.foundation
    vm.argv = ['Pebble', '--example']
    args = fs.call(ARGUMENTS)
    check(fs._string(args + 32) == PROGRAM and fs._string(args + 48) == '--example',
          'guest arguments')
    check(fs.call(NS_NOT_FOUND) == 2**63 - 1, 'NSNotFound')
    fm = fs.message(vm.objc.cls('NSFileManager'), 'defaultManager')

    # Reject a directory junction before opening anything, even an allowed
    # filename. Mock the attribute so the test needs no symlink privileges.
    old_stat = Path.lstat

    def junction(path):
        if path.name == 'Resources':
            return SimpleNamespace(st_mode=stat.S_IFDIR,
                                   st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
        return old_stat(path)

    with patch.object(Path, 'lstat', junction):
        try:
            fs._file(RESOURCES + '/logo.png')
        except ValueError:
            pass
        else:
            raise AssertionError('junction accepted')
    for bad in ('../outside', 'C:/escape', 'logo.png:stream', '\\server', 'a//b'):
        try:
            fs.message(fm, 'contentsAtPath:', vm.kit.nsstring(RESOURCES + '/' + bad))
        except ValueError:
            continue
        raise AssertionError('resource path escape')
    check(not fs._file(RESOURCES + '/AppIcon.icns'), 'non-allowlisted file accessible')
    for name in ('logo.png', 'title-bg.png', PACK, 'missing.png'):
        lo = vm.call('_$s6Pebble18bundleResourcePathySSSgSSF', *vm.abi.string(name))
        hi = vm.uc.reg_read(X1)
        if name == 'missing.png':
            check(not lo and not hi and vm.events[ARGUMENTS] == 1, 'missing resource fallback')
            continue
        path = vm.abi.swift_string(lo, hi)
        check(path == RESOURCES + '/' + name, 'bundle URL')
        ns = fs.message(fm, 'contentsAtPath:', vm.kit.nsstring(path))
        lo = fs.call(TO_DATA, ns)
        hi = vm.uc.reg_read(X1)
        vm.ref(ns, -1)
        copy = fs.call(TO_NSDATA, lo, hi)
        expected = (vm.path / 'Contents' / 'Resources' / name).read_bytes()
        check(vm.handle(copy, 'NSData') == expected, 'resource Data roundtrip')
        check(fs.call(DATA_INDEX, 0, lo, hi) == expected[0] and
              fs.call(DATA_INDEX, len(expected)-1, lo, hi) == expected[-1], 'Data bounds')
        vm.call('_$s10Foundation4DataV15_RepresentationOWOe', lo, hi)
        check(ns not in vm.objects, 'Swift Data storage retained after destruction')
        vm.ref(copy, -1)
    for _ in range(2):
        vm.call('_$s6Pebble17ensureDefaultPackyyF')
    check(vm.events['msg.copyItemAtPath:toPath:error:'] == 1 and
          fs.files[PACK_COPY] == fs.files[RESOURCES + '/' + PACK], 'virtual pack installation')
    packs = vm.call('_$s6Pebble15withDefaultPackySaySSGACF', vm.abi.empty['array'])
    check(vm.abi.get(packs + 16) == 1 and fs._string(packs + 32) == PACK, 'pack selection')
    print('PASS ARM64 bundle lookup, NSData, in-memory pack selection and path isolation')


def string_dictionary(vm):
    abi = vm.abi
    kind = abi.meta('SS')
    data = {'name': 'Ada', 'empty': '', 'café': '中文', 'last': vm.kit.nsstring('a long bridged string')}
    source = vm.foundation._new('NSDictionary', data)
    check(abi.bridge_dictionary(0, kind, kind) == abi.empty['dictionary'], 'missing empty dictionary')
    # Start every key at the last bucket. The next three must wrap into 0, 1 and 2.
    with patch.object(abi, 'hashfn', return_value=7):
        p = abi.bridge_dictionary(source, kind, kind)
    check(abi.get(p+16) == 4 and abi.get(p+32, 'B') == 3 and abi.get(p+64, 'B') == 0x87,
          'dictionary shape or bitmap')
    def text(offset, slot):
        address = abi.get(p+offset)+slot*16
        return abi.swift_string(abi.get(address), abi.get(address+8))
    for i, (k, v) in zip((7, 0, 1, 2), data.items()):
        check(text(48, i) == k and text(56, i) == (vm.kit.string(v) if type(v) is int else v),
              'wrong dictionary key or value')
    abi.ref(p, -1)
    try:
        abi.bridge_dictionary(source, kind, abi.meta('Si'))
    except NotImplementedError:
        pass
    else:
        raise AssertionError('unsupported bridge type')
    data['cafe\u0301'] = 'duplicate'
    try:
        abi.bridge_dictionary(source, kind, kind)
    except ValueError:
        pass
    else:
        raise AssertionError('duplicate normalized key')
    vm.ref(source, -1)
    vm.ref(data['last'], -1)
    print('PASS Swift string dictionaries, collisions, Unicode and rejected types')


def run(path):
    vm = Darwin(path, diagnostic=True, frameworks=True)
    try:
        obj = original(vm)
        transactions(vm, obj)
        vm.uc.reg_write(SELF, obj)
        vm.call(SAVE + 'fd')
        check(vm.foundation.db is None, 'SaveDB deinit')
        values(vm)
        string_dictionary(vm)
        strings(vm)
        formatting(vm)
        isolation(vm)
        resources(vm)
    finally:
        vm.close()


if __name__ == '__main__':
    run(sys.argv[1] if len(sys.argv) > 1 else BASE/'input/actions-48993928041/Pebble.app')
