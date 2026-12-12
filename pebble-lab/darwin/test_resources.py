"""Exercise the stock Swift bundle locator, MiniZip and ResourcePack parser."""
from runtime import BASE, Darwin, executable, require
from launch import APP, EXPECTED, digest
from foundation import PACK
import json
import zipfile


def test():
    vm=Darwin(APP,diagnostic=True)
    try:
        vm.call('_$s6Pebble17ensureDefaultPackyyF')
        arr=vm.call('_$s6Pebble21discoverResourcePacksSayAA0C4PackCGyF')
        get=vm.abi.get
        require(get(arr+16)==1, 'expected the bundled resource pack')
        pack=get(arr+32)
        record=vm.objc.records[get(pack)]
        require(record.address==vm.call('_$s6Pebble12ResourcePackCMa',0), 'ResourcePack metadata')
        require(vm.events['swift_updateClassMetadata2']==1, 'class layout not cached')
        def ptr(field):
            return pack+record.ivars[field].offset
        def text(field):
            return vm.abi.swift_string(get(ptr(field)),get(ptr(field)+8))
        with zipfile.ZipFile(APP/'Contents/Resources'/PACK) as source:
            names={n.lower() for n in source.namelist() if not n.endswith('/')}
            meta=json.loads(source.read('pack.mcmeta'))['pack']
        require(get(get(ptr('pathIndex'))+16)==len(names)==3399,'wrong index size')
        require(text('fileName')==PACK and text('texRoot')=='assets/minecraft/textures/', 'texture root')
        require(get(ptr('packFormat'))==meta['pack_format']==15, 'incorrect JSON number')
        require(text('description')==meta['description'].replace('§8',''), 'incorrect description')
        require(vm.events['compression_decode_buffer']>0 and vm.events['swift_dynamicCast']>0,
                'no DEFLATE or Swift dynamic cast')
        require(digest(executable(APP).read_bytes())==EXPECTED, 'guest changed')
        print('PASS original ARM64 discoverResourcePacks decoded',len(names),'indexed files')
        print('PASS class metadata, Swift Any, DEFLATE, JSON format',meta['pack_format'],text('texRoot'))
    finally:
        vm.close()


if __name__ == '__main__':
    test()
