"""Launch the existing arm64 application in a Windows process, without a build.

Trace only what this LC_MAIN invocation actually reached. Host-side readback
and native HMENU checks are separate observations after guest execution stops.
"""
import ctypes as ct
import hashlib
import json
import re
import sys
import time
import argparse
from runtime import BASE, Darwin, HEAP, PC, LR, X0, executable, require, u
from real import category
from runtime import EventLoopReady
from event_loop import Display
from collections import Counter

APP = BASE / 'input/actions-48993928041/Pebble.app'
EXPECTED = 'cd5cc912b4674b5f8cbbffbed09fc11e81a7357e38f8776e73a44d780b2f72b7'
LOOKUP = '_$ss22__RawDictionaryStorageC4findys10_HashTableV6BucketV6bucket_Sb5foundtxSHRzlFs6UInt16V_Tg5'
GLOBALS = {
    'keys': '6Pebble11KEYCODE_MAPSDy', 'blocks': '10PebbleCore9blockDefsSay',
    'items': '10PebbleCore8itemDefsSay', 'biomes': '10PebbleCore6BIOMESSay',
    'crafting': '10PebbleCore15craftingRecipesSay', 'smelting': '10PebbleCore15smeltingRecipesSay',
    'stonecutting': '10PebbleCore19stonecuttingRecipesSay', 'smithing': '10PebbleCore15smithingRecipesSay',
    'lootTables': '10PebbleCore11LOOT_TABLESSDy', 'placementHandlers': '10PebbleCore16onPlacedHandlersSDy',
    'tickHandlers': '10PebbleCore17blockTickHandlersSDy', 'painters': '10PebbleCore8paintersSDy',
}
NAMES = {'blocks': '8BlockDef', 'items': '7ItemDef', 'biomes': '8BiomeDef'}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def symbol(vm, pc):
    addr, label = max(((v, k) for k, v in vm.image.symbols.items() if
                       vm.image.entry - 0x10000 <= v <= pc and k.startswith('_')),
                      default=(0, ''))
    return label + '+%#x' % (pc-addr) if 0 <= pc-addr <= 0x20000 else None


def storage(vm, label):
    sym, = (s for s in vm.image.symbols if s.startswith('_$s'+GLOBALS[label]) and s.endswith('vp'))
    return vm.abi.get(vm.image.symbols[sym])


def registries(vm):
    result = {}
    abi = vm.abi
    for label in GLOBALS:
        p = storage(vm, label)
        if not p: continue
        n = abi.get(p+16)
        require(n <= 1000000, 'invalid registry count '+label)
        entry = result[label] = {'count': n}
        if label not in NAMES: continue
        off = abi.get(vm.image.symbols['_$s10PebbleCore'+NAMES[label]+'C4nameSSvpWvd'])
        names = []
        for i in range(n):
            obj = abi.get(p+32+i*8)
            if obj: names.append(abi.swift_string(abi.get(obj+off), abi.get(obj+off+8)))
        entry.update(nonnull=len(names), distinct=len(set(names)), first=names[:3], last=names[-3:],
                     orderedNamesSHA256=digest('\n'.join(names).encode()))
    return result


def keymap(vm):
    p = storage(vm, 'keys')
    if not p: return {}
    get = vm.abi.get
    size = 1 << get(p+32, 'B')
    require(size <= 2048, 'invalid key table scale')
    keys, values = get(p+48), get(p+56)
    result = {}
    for i in range(size):
        if get(p+64+8*(i//64)) & (1 << (i%64)):
            code = get(keys+2*i, 'H')
            result[code] = vm.abi.swift_string(get(values+16*i), get(values+16*i+8))
    require(len(result) == get(p+16), 'key table count')
    return result


def check_keys(vm, actual):
    # Called only by the standalone test after the launch report is frozen.
    # Restoring registers leaves the guest at its original stop.
    context = vm.uc.context_save()
    p = storage(vm, 'keys')
    try:
        for code in range(128):
            vm.uc.reg_write(X0+20, p)
            bucket = vm.call(LOOKUP, code)
            found = vm.uc.reg_read(X0+1) & 1
            require(found == (code in actual), 'key lookup mismatch at %d' % code)
            if found:
                q = vm.abi.get(p+56)+16*bucket
                require(actual[code] == vm.abi.swift_string(vm.abi.get(q), vm.abi.get(q+8)), 'wrong key')
    finally:
        vm.uc.context_restore(context)


def graphics(vm):
    result = dict(pipelines=len(vm.pipeline.pipelines), shaderFunctions=sorted(set(vm.metal_functions.values())),
                  decodedPNG=vm.cg.images, textures=[], buffers=len(vm.metal_abi.buffers))
    for kind, native, _ in vm.objects.values():
        if kind == 'MTLDevice':
            result['device'] = vm.metal.name(native).decode()
            break
    for tex in vm.metal_abi.textures:
        d = vm.handle(tex, 'MTLTexture')
        row = {k: d.get(k) for k in ('width', 'height', 'pixelFormat', 'storageMode', 'arrayLength')}
        if [d['width'], d['height']] in ([2548, 541], [3420, 2146]) and d['pixelFormat'] == 70:
            raw = vm.metal_abi.blit_readback(tex)
            row.update(verification='host blit', bytes=len(raw), sha256=digest(raw),
                       status=vm.metal_abi.blit_status, equalsMappedTexture=(raw == vm.metal_abi.readback(tex)))
        if d.get('arrayLength')==789:
            layers=hashlib.sha256()
            for i in range(789):
                layers.update(vm.metal_abi.readback(tex,i))
            row['mappedSlicesSHA256']=layers.hexdigest()
            row['sampledLayers']={str(i):digest(vm.metal_abi.blit_readback(tex,i)) for i in (0,394,788)}
        result['textures'].append(row)
    return result


def snapshot(vm, status, start):
    pc = vm.uc.reg_read(PC)
    lr = vm.uc.reg_read(LR)
    guest = [r for r in vm.objc.records.values() if not r.is_host]
    methods = [(k, v) for k, v in vm.image.symbols.items() if
               re.search(r'register(?:All[A-Z]\w+|\w+Handlers)yyF$|(?:WorldRenderer|UICanvas)C6device.*tcfc|WorldRendererC\d+build\w+LLyyF$|6SaveDBCACycfc$', k)]
    reached = {k: hex(v) for k, v in sorted(methods, key=lambda x:x[1]) if v in vm.blocks}
    kit = vm.kit.snapshot()
    db = vm.foundation.db
    result = dict(status=status, entry=hex(vm.image.entry), pc=hex(pc), lr=hex(lr),
                  pcSymbol=symbol(vm, pc), lrSymbol=symbol(vm, lr), seconds=round(time.perf_counter()-start, 3),
                  translatedBlockAddresses=len(vm.blocks), heapAllocated=vm.top-HEAP, events=dict(vm.events),
                  stdout=vm.stdout.decode('utf-8','replace'), trace=list(vm.trace), recent=list(vm.recent),
                  imports=len(set(vm.image.binds.values())), unresolved=vm.missing,
                  groups=dict(Counter(map(category, vm.missing))),
                  objc=dict(classes=sum(not r.is_meta for r in guest), metaclasses=sum(r.is_meta for r in guest),
                            ivars=sum(len(r.ivars) for r in guest), methods=sum(len(r.methods) for r in guest),
                            selectorRefs=len(vm.objc.selrefs), transitions=list(vm.transitions)),
                  reached=reached, appKit=kit, registries=registries(vm), keyMap=keymap(vm),
                  inMemoryTables=[x[0] for x in db.execute(
                      "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")] if db else [])
    if 'menu' in kit:
        with vm.kit.native_menu() as (h, actions):
            count = ct.windll.user32.GetMenuItemCount(ct.c_void_p(h))
            require(count == len(kit['menu']['items']), 'Win32 menu conversion')
            result['unattachedWin32Menu'] = dict(topLevel=count, actions=actions)
    result['metal'] = graphics(vm)
    result['window'] = next((dict(v) for kind,v,_ in vm.objects.values()
                             if kind=='NSWindow' and isinstance(v,dict)),None)
    result['gameView'] = next((dict(v) for kind,v,_ in vm.objects.values()
                               if kind.endswith('GameView') and isinstance(v,dict)),None)
    flag, = (v for k,v in vm.image.symbols.items() if '17systemsRegistered' in k and k.endswith('Sbvp'))
    result['systemsRegistered'] = bool(vm.abi.get(flag,'B'))
    result['pendingMainQueueBlocks'] = len(vm.callbacks.pending)
    result['hasHWND'] = bool(vm.window and vm.window.hwnd)
    return result


def capture_title(vm, report):
    # Separate, explicit test. Only use the live object that the guest
    # stored after its renderer initializer returned to AppDelegate.
    delegate = report['appKit'].get('delegate')
    if not delegate: return None
    sym = vm.image.symbols
    ivar = sym['_$s6Pebble11AppDelegateC8rendererAA13WorldRendererCSgvpWvd']
    renderer = vm.abi.get(delegate + vm.abi.get(ivar))
    if not renderer: return None
    require(vm.abi.get(renderer) == sym['_$s6Pebble13WorldRendererCN'], 'wrong renderer type')
    from PIL import Image
    raw = vm.encoder.render_title(renderer, 1280, 720)
    target = BASE / 'out/arm64-title.png'
    Image.frombytes('RGBA', (1280, 720), raw, 'raw', 'BGRA').save(target)
    report['titleProbe'] = dict(vm.encoder.last, renderer=hex(renderer), bgraSHA256=digest(raw),
                                hostRequested=True, image=target.name)
    print('Title probe   ', target, digest(raw))
    return raw


def launch(check=False, title=True, visible=False, seconds=0, continuous=False, menus=False):
    path = executable(APP)
    before = digest(path.read_bytes())
    require(before == EXPECTED, 'unexpected input binary, expected Actions 48993928041')
    print('ARM64 LC_MAIN  ', path, flush=True)
    (BASE/'out').mkdir(exist_ok=True)
    vm = Darwin(APP, diagnostic=True)
    display = Display(vm)
    raw = None
    start = time.perf_counter()
    try:
        try:
            try:
                rc = vm.main(['/Applications/Pebble.app/Contents/MacOS/Pebble'])
                status = dict(outcome='returned', exit=rc)
            except EventLoopReady:
                print('Launch delegate returned, dispatching MTKView callbacks',flush=True)
                display.start()
                status = dict(outcome='presented')
        except (u.UcError, NotImplementedError, ValueError, RuntimeError) as error:
            status = dict(outcome='blocked', error=type(error).__name__, detail=str(error))
            if vm.trace and vm.trace[-1].startswith(('unresolved ', 'invalid guest')):
                status['memory'] = vm.trace[-1]
        print('Launch status ', status, flush=True)
        report = snapshot(vm, status, start)
        report['display'] = display.report()
        if display.frames:
            from PIL import Image
            frame = vm.encoder.last
            target = BASE / 'out/arm64-frame.png'
            Image.frombytes('RGBA', (frame['width'], frame['height']), vm.encoder.frame, 'raw', 'BGRA').save(target)
            report['guestFrame']=dict(frame,image=target.name,bgraSHA256=digest(vm.encoder.frame))
            report['menu']=display.menu()
            print('ARM64 MTKView ', target, [b['label'] for b in report['menu']['buttons']])
        if title and (check or not display.frames):
            try: raw = capture_title(vm, report)
            except (u.UcError, NotImplementedError, ValueError, RuntimeError) as error:
                report['titleProbe'] = {'error':str(error)}
                print('Title probe blocked', error)
        report.update(sha256=before, unchanged=digest(path.read_bytes()) == before)
        require(report['unchanged'], 'guest binary changed')
        out = BASE / 'out/arm64-launch.json'
        out.parent.mkdir(exist_ok=True)
        out.write_text(json.dumps(report, indent=2), encoding='utf-8')
        print('Guest stdout  ', report['stdout'].strip())
        print('Registries    ', {k:v['count'] for k,v in report['registries'].items()})
        m = report['metal']
        print('Metal         ', m.get('device'), m['pipelines'], 'pipelines,', len(m['textures']), 'textures')
        print('Guest state   ', status, report['pc'], report['lrSymbol'])
        print('Last call     ', report['recent'][-1:])
        print('Evidence      ', out)
        if check: verify(vm, report)
        try:
            if menus:
                report['navigation']=[]
                test_navigation(display,report['navigation'])
            if visible and (display.frames or raw) and report['hasHWND']:
                vm.window.visible=True
                if display.frames:
                    vm.window.present(vm.encoder.frame,frame['width'],frame['height'])
                    display.run(seconds,continuous)
                else:
                    vm.window.present(raw,1280,720)
                    vm.window.reveal_preview()
                    vm.window.run(seconds)
            elif menus:
                display.click('Quit Game')
                require(vm.kit.snapshot().get('terminationRequested'), 'Quit Game did not request termination')
                display.terminate()
                print('PASS guest Quit Game and applicationWillTerminate:')
        except (u.UcError, NotImplementedError, ValueError, RuntimeError) as error:
            report['status']=dict(outcome='blocked', detail=str(error), phase=display.phase,
                                  pc=hex(vm.uc.reg_read(PC)),lr=hex(vm.uc.reg_read(LR)),
                                  caller=symbol(vm,vm.uc.reg_read(LR)), recent=list(vm.recent),
                                  trace=vm.trace[-4:])
            print('Session blocked',report['status'])
            if check or menus:raise
        finally:
            report['session']=dict(display.report(),heapAllocated=vm.top-HEAP,
                                   transitions=vm.transitions[-40:])
            report['unchanged']=digest(path.read_bytes()) == before
            out.write_text(json.dumps(report, indent=2), encoding='utf-8')
            require(report['unchanged'], 'guest binary changed during session')
        return report
    finally:
        vm.close()


def test_navigation(display, rows):
    from PIL import Image
    vm=display.vm
    def shot(screen,filename):
        display.draw()
        menu=display.menu()
        require(menu['screen'].endswith(screen), 'wrong menu after selection')
        frame=vm.encoder.last
        require(frame['status']==frame['blitStatus']==4,'navigation frame failed')
        target=BASE/'out'/('arm64-'+filename+'.png')
        Image.frombytes('RGBA',(frame['width'],frame['height']),vm.encoder.frame,'raw','BGRA').save(target)
        rows.append(dict(menu,image=target.name,frame=display.frames,bgraSHA256=digest(vm.encoder.frame)))
        print('PASS',screen,display.frames,target.name)
    for label,screen in [('Singleplayer','WorldSelectScreen'), ('Credits','CreditsScreen'),('Options...','SettingsScreen')]:
        display.click(label)
        shot(screen,label.rstrip('.'))
        if label=='Singleplayer':
            display.click('Create New')
            shot('WorldCreateScreen','Create')
            display.escape()
            display.draw()
            require(display.menu()['screen'].endswith('WorldSelectScreen'),'Esc from world creation')
        display.escape()
        display.draw()
        require(display.menu()['screen'].endswith('TitleScreen'),'Esc did not restore title')
    print('PASS original GameView mouse, click and Escape')


def verify(vm, r):
    # Check the original guest has completed this prefix, independently
    # of whether later framework support has advanced since these tests.
    require(r['objc']['classes']==218 and r['objc']['metaclasses']==218, 'class registry')
    require(any(t[0]=='applicationDidFinishLaunching:' for t in r['objc']['transitions']), 'delegate')
    require(r['appKit']['launchRequested'] and r['unattachedWin32Menu']['topLevel']==3, 'AppKit run')
    require(set(r['inMemoryTables'])=={'worlds','player','chunks','advancements'}, 'SaveDB tables')
    for label, count in [('blocks',879),('items',1188),('biomes',63),('keys',87)]:
        item = r['registries'][label]
        require(item['count']==count and item.get('nonnull',count)==count, label)
    for part in ('Blocks','Items','Biomes','Recipes','LootTables','Entities'):
        require(any('registerAll'+part+'yyF' in k for k in r['reached']), part)
    # The optimized build can inline registerAllSystems. Check its real
    # storage and populated handler tables rather than requiring a call.
    require(r['systemsRegistered'] and r['registries']['tickHandlers']['count'] > 0, 'systems')
    source = (BASE/'input/official/Sources/Pebble/main.swift').read_text(encoding='utf-8')
    keys = source.split('let KEYCODE_MAP:',1)[1].split('\n]',1)[0]
    expected = {int(k):v for k,v in re.findall(r'(\d+):\s*"(\w+)"',keys)}
    require(expected == r['keyMap'], 'KEYCODE_MAP differs from reference')
    check_keys(vm, expected)
    print('PASS guest classes, application delegate, menu, memory DB, registries, 128 ARM64 key lookups')
    m = r['metal']
    require('RTX 4060' in m['device'] and m['pipelines']>=24, 'pipeline creation')
    require(r['hasHWND'] and r['window']['contentView']==r['window']['firstResponder']
            and r['gameView']['drawableSize']==(1440.,810.), 'window and GameView')
    atlas = next(t for t in m['textures'] if t.get('arrayLength')==789)
    if atlas['width']==16:
        require(atlas['mappedSlicesSHA256']=='3c9172f3e5329fb99b1c8943a65cf407539f11a2829d6827c463c6b80ca9c85e',
                'mapped atlas differs from original ARM64 generator')
    print('PASS guest NSWindow, GameView, HWND, 789 uploaded texture slices')
    textures = [t for t in m['textures'] if 'verification' in t]
    require(len(textures)>=2 and all(t['status']==4 and t['equalsMappedTexture'] for t in textures),
            'GPU verification of original guest uploads')
    print('PASS GPU readbacks', [(t['bytes'], t['sha256']) for t in textures])
    title = r.get('titleProbe', {})
    require(title.get('status')==4 and title.get('blitStatus')==4 and
            [d['count'] for d in title['draws']]==[3,6], 'guest title encoder')
    print('PASS original ARM64 renderTitle on the initialized renderer')
    require(r['status']['outcome']=='presented' and r['display']['frames']==1, 'guest did not present')
    frame = r['guestFrame']
    require(frame['status']==frame['blitStatus']==4 and (frame['width'],frame['height'])==(1440,810)
            and [d['fragment'] for d in frame['draws']]==['title_fs','logo_fs','ui_fs']
            and frame['draws'][-1]['count']>0, 'missing menu draw or failed GPU submission')
    require([b['label'] for b in r['menu']['buttons']]==['Singleplayer','Credits','Options...','Quit Game'],
            'missing title buttons')
    require(r['display']['dispatchedBlocks']==6 and r['window']['alphaValue']==1 and
            r['pendingMainQueueBlocks']==0,'window fallback')
    require(atlas['width']==64 and atlas['height']==64 and len(m['decodedPNG'])>=1400 and
            '784/789 tiles, 581 item icons, 25 animated' in r['stdout'], 'incomplete resource pack')
    print('PASS application delegate, main queue, title buttons, MTKView present, 1440x810 GPU readback')


if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true', help='test startup through the renderer and separate title probe')
    parser.add_argument('--window', action='store_true', help='open a Win32 window for the original GameView')
    parser.add_argument('--continuous', action='store_true', help='redraw even without input')
    parser.add_argument('--menus', action='store_true', help='exercise menus using GameView events before showing the window')
    parser.add_argument('--seconds', type=float, default=0, help='close the preview after N seconds (default: manual)')
    options=parser.parse_args()
    result = launch(check=options.check, visible=options.window, seconds=options.seconds,
                    continuous=options.continuous, menus=options.menus)
    if options.check: print('PASS original ARM64 startup and menu frame. World simulation not covered.')
    else: sys.exit(2 if result['status']['outcome']=='blocked' else result['status'].get('exit',0))
