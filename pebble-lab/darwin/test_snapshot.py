"""Check a world_probe snapshot with the original ARM64 SaveDB in a fresh process."""
import json
import sqlite3
import struct

from runtime import BASE, Darwin, executable, require
from launch import APP, EXPECTED, digest
from foundation import RESULT, SELF
from test_foundation import SAVE
from world_codec import WORLD


def verify(vm, path):
    abi, fs = vm.abi, vm.foundation
    get = abi.get
    vm.uc.reg_write(SELF, vm.image.symbols[SAVE+'N'])
    db = vm.call(SAVE+'ACycfC')

    def read(method, *args):
        vm.uc.reg_write(SELF, db)
        return vm.call(SAVE+method, *abi.string(wid), *args)

    # Import a private copy. The app never receives a host path or a writable
    # handle to the snapshot, even if SaveDB performs a migration later.
    src = sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)
    try:
        require(src.execute('PRAGMA integrity_check').fetchone()==('ok',),'bad snapshot')
        src.backup(fs.db)
    finally:
        src.close()
    require(fs.db.execute('PRAGMA database_list').fetchall()==[(0,'main','')],'expected memory DB')
    (wid, raw), = fs.db.execute('SELECT id,json FROM worlds')
    record = vm.alloc(144)
    vm.uc.reg_write(RESULT,record)
    read('8getWorldyAA0F6RecordVSgSSF')
    require(fs.world._record(record,WORLD)==json.loads(raw),'world metadata mismatch')
    player = read('9getPlayerySDySSypGSgSSF')
    require(player and fs.world._mapping(player,'yp')==json.loads(
        fs.db.execute('SELECT json FROM player WHERE world=?',(wid,)).fetchone()[0]),'player mismatch')
    adv = read('15getAdvancementsySaySSGSgSSF')
    require(adv and [fs._string(adv+32+i*16) for i in range(get(adv+16))]==json.loads(
        fs.db.execute('SELECT json FROM advancements WHERE world=?',(wid,)).fetchone()[0]),'advancements')
    chunks = fs.db.execute('SELECT dim,cx,cz,data FROM chunks WHERE world=?',(wid,)).fetchall()
    keys = read('12getChunkKeysyShySSGSSF')
    require(chunks and get(keys+16)==len(chunks),'chunk key count')
    print('PASS original getWorld, getPlayer, getAdvancements and getChunkKeys',len(chunks),flush=True)
    # decodeChunk clamps out-of-range cells against the actual block registry.
    vm.call('_$s10PebbleCore17registerAllBlocksyyF')
    defs = get(vm.image.symbols['_$s10PebbleCore9blockDefsSayAA8BlockDefCGvp'])
    require(get(defs+16)==879,'uninitialized block registry')
    entities = containers = 0
    for dim,x,z,blob in chunks:
        p = vm.alloc(96)
        vm.uc.reg_write(RESULT,p)
        read('8getChunkyAA0F6RecordVSgSS_S3itF',dim,x,z)
        require(get(p+8) and fs._string(p)==f'{wid}:{dim}:{x},{z}' and fs._string(p+16)==wid,
                f'wrong chunk key at {x},{z}')
        require(tuple(get(p+i,'q') for i in (32,40,48))==(dim,x,z),'wrong coordinates')
        require(blob[:5]==b'VCK1\x01','expected full chunk')
        offset = 5
        for field,width in [(56,2),(64,1)]:
            n, = struct.unpack_from('<I',blob,offset)
            offset += 4
            arr = get(p+field)
            require(arr and get(arr+16)==n and
                    vm.uc.mem_read(arr+32,width*n)==blob[offset:offset+width*n],
                    f'chunk array mismatch at {x},{z} field {field}')
            offset += width*n
        length, = struct.unpack_from('<I',blob,offset)
        require(length==len(blob)-offset-4,'chunk tail size')
        tail = json.loads(blob[offset+4:])
        bes, mobs = get(p+72), get(p+80)
        require(bes and get(bes+16)==len(tail['blockEntities']),'block entity count')
        require(get(mobs+16)==len(tail['entities']),'entity count')
        for i,item in enumerate(tail['blockEntities']):
            require(fs.world._block(get(bes+32+8*i))==item,'block entity mismatch')
            containers += 1
        for i,item in enumerate(tail['entities']):
            require(fs.world._mapping(get(mobs+32+8*i),'yp')==item,'entity mismatch')
            entities += 1
    require(not fs.statements and not fs.db.in_transaction,'unfinished read')
    print('PASS original getChunk',len(chunks),'chunks,',entities,'entities,',containers,'block entities')


if __name__=='__main__':
    require(digest(executable(APP).read_bytes())==EXPECTED,'wrong guest')
    vm = Darwin(APP,diagnostic=True)
    try:
        verify(vm,BASE/'out/arm64-world.sqlite3')
    finally:
        vm.close()
