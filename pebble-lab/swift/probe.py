from pathlib import Path
r=Path('input/official/Sources')
rng=(r/'PebbleCore/Core/RandomX.swift').read_text(encoding='utf-8')
# Keep the integer routines byte for byte; no Swift String/Array/math dependencies.
piece=rng[rng.index('/// murmur3'):rng.index('@inline(__always)\npublic func hashFloat2')]
gen=rng[rng.index('public struct RandomX'):rng.index('    @inline(__always)\n    public mutating func nextFloat')]
Path('build/Guest.swift').write_text(piece+gen+'''
}
@_cdecl("pebble_mix") public func pebble_mix(_ seed:UInt32) -> UInt32 { mix32(seed) }
@_cdecl("pebble_hash2") public func pebble_hash2(_ seed: UInt32, _ x: Int, _ z: Int, _ salt: UInt32) -> UInt32 { hash2(seed,x,z,salt) }
@_cdecl("pebble_hash3") public func pebble_hash3(_ seed: UInt32, _ x: Int, _ y:Int, _ z: Int, _ salt: UInt32) -> UInt32 { hash3(seed,x,y,z,salt) }
@_cdecl("pebble_rng") public func pebble_rng(_ seed:UInt32, _ dest: UnsafeMutablePointer<UInt32>) {
    var r=RandomX(seed)
    for i in 0..<8 { dest[i]=r.next() }
}
''',encoding='utf-8')
world=(r/'Pebble/WorldRenderer.swift').read_text(encoding='utf-8')
cloud=world.split('private func buildClouds() {',1)[1].split('let td = MTLTextureDescriptor',1)[0]
Path('build/Cloud.swift').write_text('import Foundation\n@_cdecl("pebble_cloud") public func pebbleCloud(_ dest: UnsafeMutablePointer<UInt8>) {'+cloud+'''
px.withUnsafeBufferPointer { p in dest.update(from: p.baseAddress!,count:p.count) }
}
''',encoding='utf-8')
