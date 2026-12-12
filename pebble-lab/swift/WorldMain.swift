import Foundation
import Dispatch

let root = URL(fileURLWithPath: ProcessInfo.processInfo.environment["PEBBLE_LAB_ROOT"]!, isDirectory: true)
let checkpoint = root.appendingPathComponent("checkpoint.json")
func report(_ line: String) {
    FileHandle.standardOutput.write(Data((line + "\n").utf8))
}
func requireTest(_ condition: Bool, _ label: String) {
    if !condition { report("FAIL " + label); exit(2) }
}
struct Checkpoint: Codable {
    let id: String
    let x,y,z,yaw: Double
    let time: Int
}
final class Headless: GameHost {
    var uploads = 0, indices = 0
    var received = Set<String>()
    var meshData = [String:Data]()
    var dirty = Set<String>()
    func remove(_ x:Int, _ z:Int, _ count:Int) {
        for y in 0..<count {
            received.remove("\(x)_\(y)_\(z)")
            for i in 0...1 {meshData.removeValue(forKey:"\(i)_\(x)_\(y)_\(z)")}
        }
        dirty.formUnion(meshData.keys)
        uploads += 1
    }
    func record(_ x:Int, _ y:Int, _ z:Int, _ minY:Int, _ mesh:MeshOutput) {
        uploads += 1
        received.insert("\(x)_\(y)_\(z)")
        indices += mesh.opaque.idx.count
        for (i,layer) in [mesh.opaque,mesh.cutout].enumerated() {
            let key = "\(i)_\(x)_\(y)_\(z)"
            if layer.idx.isEmpty { meshData.removeValue(forKey:key); continue }
            var words = [UInt32(bitPattern:Int32(x*16)), UInt32(bitPattern:Int32(minY+y*16)), UInt32(bitPattern:Int32(z*16)),
                         UInt32(layer.data.count), UInt32(layer.idx.count),UInt32(i)]
            words.append(contentsOf: layer.data)
            words.append(contentsOf: layer.idx)
            let data = words.withUnsafeBytes { Data($0) }
            if meshData[key] != data { meshData[key] = data; dirty.insert(key) }
        }
    }
    // HOST_METHODS
}
let host = Headless()
let game = GameCore()
game.host = host
game.settings.renderDistance = 3
if CommandLine.arguments.contains("--reload") {
    let saved = try JSONDecoder().decode(Checkpoint.self, from: Data(contentsOf: checkpoint))
    game.loadWorld(saved.id)
    requireTest(game.hasWorld() && game.world.time == saved.time, "time after restart")
    let p = game.player!
    requireTest(abs(p.x-saved.x)+abs(p.y-saved.y)+abs(p.z-saved.z)+abs(p.yaw-saved.yaw) < 1e-6, "pose after restart")
    report("PASS restart id=\(saved.id) seed=\(game.worldRec!.seed) ticks=\(game.world.time) pos=\(p.x),\(p.y),\(p.z) yaw=\(p.yaw)")
    exit(0)
}
report("Creating world via GameCore.createWorld")
let atlas = buildAtlas()
report("Swift procedural atlas layers=\(atlas.count) missing=\(atlas.missing.count)")
try Data(atlas.pixels.joined()).write(to:root.appendingPathComponent("atlas.rgba"))
let saveFile = root.appendingPathComponent("session-id.txt")
if CommandLine.arguments.contains("--play"), let id=try? String(contentsOf:saveFile,encoding:.utf8),game.db.getWorld(id) != nil {
    game.loadWorld(id)
    report("Resumed \(id)")
} else {
    game.createWorld(name: "Pebble Lab", seedText: "12345", mode: GameMode.creative, difficulty: 0)
}
requireTest(game.hasWorld() && game.world.chunks.count >= 9, "spawn")
let p = game.player!
let startX=p.x, startZ=p.z, startYaw=p.yaw, startTime=game.world.time
report("PASS generated \(game.world.chunks.count) chunks at \(p.x),\(p.y),\(p.z)")
game.mouseDelta(12,4)
game.keyDown("KeyW", now: 1000)
var step = 0
func frame() {
    if step == 16 { game.keyUp("KeyW") }
    let generating = game.world.chunks.count < 81
    if step < 24 || (step < 800 && (generating || host.received.count < 25 * 24)) {
        _ = game.frame(dtMs: (step < 24 || generating) ? 50 : 0)
        step += 1
        DispatchQueue.main.asyncAfter(deadline: .now() + .milliseconds(25)) { frame() }
        return
    }
    let moved = hypot(p.x-startX,p.z-startZ)
    report("ticks=\(game.world.time-startTime) moved=\(moved) yawDelta=\(p.yaw-startYaw) chunks=\(game.world.chunks.count) meshUploads=\(host.uploads) opaqueIndices=\(host.indices)")
    requireTest(game.world.time-startTime >= 24 && moved > 0.01 && p.yaw != startYaw, "game input")
    let id = game.worldRec!.id
    game.saveAndFlush(synchronous:true)
    requireTest(game.db.getPlayer(id) != nil && game.db.getWorld(id) != nil, "SQLite save")
    let cp = Checkpoint(id:id, x:p.x, y:p.y, z:p.z, yaw:p.yaw, time:game.world.time)
    try! JSONEncoder().encode(cp).write(to: checkpoint)
    var out = Data("PBL2".utf8)
    for key in host.meshData.keys.sorted() { out.append(host.meshData[key]!) }
    try! out.write(to:root.appendingPathComponent("terrain.bin"))
    report("PASS SQLite save id=\(id), meshBytes=\(out.count), received=\(host.received.count) sections")
    requireTest(out.count > 4 && host.received.count >= 600, "incomplete terrain")
    exit(0)
}
DispatchQueue.main.async { frame() }
dispatchMain()
