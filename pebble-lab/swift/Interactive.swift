import LabGraphics

final class PlaySession {
    let scripted = CommandLine.arguments.contains("--walk")
    var last = CFAbsoluteTimeGetCurrent()
    var count = 0
    var lastUploads = -1
    var previousKeys = Set<String>()
    var old: Int32 = 0
    var epoch = CFAbsoluteTimeGetCurrent()
    let keys = ["KeyW","KeyA","KeyS","KeyD","Space","ShiftLeft","ControlLeft"]
    func start() {
        requireTest(lab_start(scripted ? 1 : 0) == 1, "start renderer")
        epoch = CFAbsoluteTimeGetCurrent()
        last = epoch
        next()
    }
    func next() {
        let now = CFAbsoluteTimeGetCurrent()
        let dt = scripted ? 50.0 : min(100.0, max(0.1,(now-last)*1000))
        last = now
        var state = [Int32](repeating:0,count:4)
        if lab_input(&state) == 0 || (scripted && count >= 48) {
            let seconds = CFAbsoluteTimeGetCurrent()-epoch
            let ok = lab_end()
            report("rendered frames=\(count) seconds=\(seconds) fps=\(Double(count)/seconds) gameTime=\(game.world.time) xyz=\(p.x),\(p.y),\(p.z)")
            requireTest(ok==1, "renderer output")
            if scripted {
                requireTest(hypot(p.x-startX,p.z-startZ)>0.01 && p.yaw != startYaw, "motion")
                report("PASS first person GameCore -> Vulkan")
            } else {
                game.saveAndFlush(synchronous:true)
                try! game.worldRec!.id.write(to:saveFile,atomically:true,encoding:.utf8)
                report("Saved session \(game.worldRec!.id)")
            }
            exit(0)
        }
        if scripted {
            state[0] = count < 14 ? 1 : 0
            state[1] = count < 36 ? 9 : -6
            state[2] = count < 15 ? 3 : 0
        }
        for i in 0..<10 where (state[0]^old) & (1<<i) != 0 {
            let down = (state[0] & (1<<i)) != 0
            if i<7 {
                if down { game.keyDown(keys[i],now:now*1000) }
                else { game.keyUp(keys[i]) }
            } else if down { game.mouseDown(i-7) }
            else { game.mouseUp(i-7) }
        }
        old=state[0]
        game.mouseDelta(Double(state[1]),Double(state[2]))
        if state[3] != 0 { game.wheelHotbar(Int(state[3])) }
        let partial = game.frame(dtMs:dt)
        let cam=game.camState(partial,timeSec:now-epoch)
        let pose = [Float(cam.x), Float(cam.y), Float(cam.z), Float(cam.yaw), Float(cam.pitch), Float(cam.fov)]
        if host.uploads != lastUploads {
            let keys = Set(host.meshData.keys)
            if !previousKeys.isSubset(of:keys) || !host.dirty.isEmpty {
                let full = lastUploads == -1 || !previousKeys.isSubset(of:keys)
                var data = Data((full ? "PBL2" : "PBD2").utf8)
                let send = full ? keys : host.dirty.intersection(keys)
                for key in send.sorted() { data.append(host.meshData[key]!) }
                let ok=data.withUnsafeBytes { raw in lab_mesh(raw.baseAddress!, Int32(raw.count)) }
                requireTest(ok==1,"upload mesh stream")
                host.dirty.removeAll(keepingCapacity:true)
            }
            previousKeys = keys
            lastUploads=host.uploads
        }
        requireTest(lab_draw(pose)==1, "frame")
        count+=1
        DispatchQueue.main.asyncAfter(deadline:.now() + .milliseconds(1)) { self.next() }
    }
}
let session = PlaySession()
let liveMode = session.scripted || CommandLine.arguments.contains("--play")
