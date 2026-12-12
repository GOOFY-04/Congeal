"""Generate a test host in a separate copy. Do not touch the game or the golden runner."""
from pathlib import Path
from shutil import copyfile
import sys

dest = Path("build/world")
src = Path("build/swift")
dest.mkdir(exist_ok=True)
copyfile(src/"module.modulemap", dest/"module.modulemap")
paths = Path("build/sources.txt").read_text().splitlines()
for name in paths:
    p = Path(name)
    if p.parent != src or p.name == "main.swift":
        continue
    text = p.read_text(encoding="utf-8")
    if p.name == "Settings.swift":
        old = "FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]"
        assert text.count(old) == 1
        text = text.replace(old, 'URL(fileURLWithPath: ProcessInfo.processInfo.environment["PEBBLE_LAB_ROOT"]!, isDirectory: true)')
    if p.name == "Saves.swift":
        assert text.count("sqlite3_open_v2(url.path,") == 1
        text = text.replace("sqlite3_open_v2(url.path,", 'sqlite3_open_v2((url.path.hasPrefix("/") ? String(url.path.dropFirst()) : url.path),')
    (dest/p.name).write_text(text, encoding="utf-8")
game = (src/"GameCore.swift").read_text(encoding="utf-8")
protocol = game.split("public protocol GameHost: AnyObject {")[1].split("\n}")[0]
methods = []
for line in protocol.splitlines():
    if not line.strip().startswith("func "):
        continue
    body = "return false" if "-> Bool" in line else ""
    if "func uploadMesh(" in line:
        body = "record(cx, sy, cz, minY, mesh)"
    if "func removeChunkMeshes(" in line:
        body = "remove(cx, cz, sections)"
    if "func clearAllSections(" in line:
        body = "received.removeAll(); meshData.removeAll(); dirty.removeAll(); uploads += 1"
    methods.append(line+" { "+body+" }")
main = Path("swift/WorldMain.swift").read_text(encoding="utf-8")
if "--interactive" in sys.argv:
    with (dest/"module.modulemap").open("a") as f:
        f.write('module LabGraphics { header "'+Path("swift/lab.h").resolve().as_posix()+'" export * }\n')
    extras=Path("swift/Interactive.swift").read_text(encoding="utf-8")
    main=main.replace('game.mouseDelta(12,4)',extras+'\nif !liveMode { game.mouseDelta(12,4) }')
    main=main.replace('game.keyDown("KeyW", now: 1000)','if !liveMode { game.keyDown("KeyW", now: 1000) }')
    main=main.replace('if step == 16','if !liveMode && step == 16')
    # Keep headless-only SQLite assertions out of the live host. Swift 5.10.1
    # hits an ownership verifier assertion when inlining that unused branch.
    main=main.split('    let moved =',1)[0]+'''    session.start()
}
DispatchQueue.main.async { frame() }
dispatchMain()
'''
(dest/"main.swift").write_text(main.replace("// HOST_METHODS", "\n".join(methods)), encoding="utf-8")
Path("build/world-sources.txt").write_text("\n".join(p.replace("build/swift/", "build/world/") for p in paths)+"\n")
