"""Drive stock menus, world simulation, rendering and optional save verification."""
import argparse
import math
import tempfile
from pathlib import Path
import struct
import sqlite3
import json
import sys
import time
from array import array
from runtime import BASE, HEAP, PC, LR, Darwin, EventLoopReady, executable, require, u
from event_loop import Display
from launch import APP, EXPECTED, digest, symbol


def world_state(display):
    """Read live Swift class ivars, dictionaries and arrays without guest calls."""
    vm=display.vm
    get=vm.abi.get
    def field(obj,name,fmt='Q'):
        ivar=vm.objc.ivar(vm.objc.class_of(obj),name)
        require(ivar is not None,'missing field '+name)
        return get(obj+ivar.offset,fmt)
    def entries(table,key_format):
        count=get(table+16)
        if not count:return
        scale=get(table+32,'B')
        require(scale<=20 and count<=1<<scale,'invalid world dictionary')
        keys,values=get(table+48),get(table+56)
        stride=1 if key_format=='B' else 8
        seen=0
        for i in range(1<<scale):
            if get(table+64+i//8,'B') & (1<<(i%8)):
                yield get(keys+stride*i,key_format),get(values+8*i)
                seen+=1
        require(count==seen,'dictionary bitmap/count mismatch')
    game=field(display.delegate,'game')
    dims=dict(entries(field(game,'worlds'),'B'))
    current=field(game,'dim','B')
    rows=[]
    result=dict(inWorld=bool(field(game,'inWorld','B')),dimension=current,
                dimensions=sorted(dims),chunks=rows)
    player=field(game,'player')
    if player:
        result['player']={n:field(player,n,'d') for n in ('x','y','z','yaw','pitch')}
        result['player']['selectedSlot']=field(player,'selectedSlot','q')
    if current not in dims:return result
    world=dims[current]
    require(field(world,'dim','B')==current,'incorrect world key')
    for key,chunk in entries(field(world,'chunks'),'Q'):
        x,z,h=(field(chunk,n,'q') for n in ('cx','cz','height'))
        require(0<h<=1024 and (x&0xffffffff)<<32 | (z&0xffffffff)==key,'invalid chunk key or height')
        def data(name,count,size=1):
            arr=field(chunk,name)
            require(get(arr+16)==count,'chunk array length '+name)
            return bytes(vm.uc.mem_read(arr+32,count*size))
        blocks=data('blocks',256*h,2)
        sky=data('skyLight',256*h)
        light=data('blockLight',256*h)
        biomes=data('biomes',16*((h+3)//4))
        cells=array('H',blocks)
        rows.append(dict(x=x,z=z,height=h,minY=field(chunk,'minY','q'),
                         status=field(chunk,'status','B'),cells=len(cells),
                         nonAir=len(cells)-cells.count(0),distinctStates=len(set(cells)),
                         skyRange=[min(sky),max(sky)],blockLightMax=max(light),
                         biomes=sorted(set(biomes)),biomesSHA256=digest(biomes),blocksSHA256=digest(blocks),
                         lightSHA256=digest(sky+light)))
    rows.sort(key=lambda row:(row['x'],row['z']))
    renderer=field(display.delegate,'renderer')
    result['sections']=get(field(renderer,'sections')+16)
    result['drawCalls']=field(renderer,'drawCalls','q')
    return result


def capture(display,report):
    from PIL import Image
    vm=display.vm
    frame=vm.encoder.last
    state=world_state(display)
    if not state['inWorld']:return
    terrain=[d for d in frame['draws'] if d['vertex']=='chunk_vs' and d['indexed']]
    prefix='arm64-resume' if 'resume' in report else 'arm64-world'
    path=BASE/'out'/(prefix+('-frame.png' if terrain else '-loading.png'))
    Image.frombytes('RGBA',(frame['width'],frame['height']),vm.encoder.frame,'raw','BGRA').save(path)
    report['guestFrame']=dict(frame,image=path.name,bgraSHA256=digest(vm.encoder.frame),
                              terrainDraws=len(terrain),terrainIndices=sum(d['count'] for d in terrain))
    print('In-world frame',display.frames,len(frame['draws']),'draws',state['sections'],'sections',flush=True)


def controls(display,report):
    vm=display.vm
    before=world_state(display)['player']
    display.escape()
    require(display.menu()['screen'].endswith('PauseScreen'),'Escape did not open PauseScreen')
    display.draw()
    display.escape()
    require(not vm.cg.associated and vm.kit.cursor_hides==1,'mouse capture failed')
    display.input('mouseMoved:',display.pointer[0]+65,display.pointer[1]+45)
    display.input('scrollWheel:',0,1)
    display.input('keyDown:',13,0)
    display.draw()
    display.input('keyUp:',13,0)
    after=world_state(display)['player']
    report['controls']=dict(before=before,after=after,pauseAndResume=True)
    require(after['yaw']!=before['yaw'] and after['pitch']!=before['pitch'],'no view change')
    require(after['selectedSlot']==(before['selectedSlot']+1)%9,'no hotbar change')
    require(any(after[k]!=before[k] for k in ('x','z')),'no movement after W')
    capture(display,report)
    print('PASS Esc pause/resume, mouse look, scroll and W',before,after)


def verify_save(display,report):
    """Parse the guest's own VCK1 output independently of the encoder."""
    vm=display.vm
    db=vm.foundation.db
    state=world_state(display)
    require(state['inWorld'],'save verification requires an active world')
    chunks={(c['x'],c['z']):c for c in state['chunks']}
    display.terminate()
    require(display.phase=='closed' and not db.in_transaction,'save did not finish')
    wid,=db.execute('SELECT id FROM worlds').fetchone()
    player=json.loads(db.execute('SELECT json FROM player WHERE world=?',(wid,)).fetchone()[0])
    require(player['dim']==state['dimension'] and
            all(player['data'][k]==v for k,v in state['player'].items()),'saved player mismatch')
    advancements=json.loads(db.execute('SELECT json FROM advancements WHERE world=?',(wid,)).fetchone()[0])
    require(isinstance(advancements,list),'invalid advancements')
    rows=[]
    for dim,x,z,blob in db.execute('SELECT dim,cx,cz,data FROM chunks WHERE world=?',(wid,)):
        require(blob[:5]==b'VCK1\x01' and dim==state['dimension'],'unexpected save format')
        chunk=chunks[x,z]
        n,=struct.unpack_from('<I',blob,5)
        end=9+2*n
        require(n==chunk['cells'] and digest(blob[9:end])==chunk['blocksSHA256'],'block save mismatch')
        length,=struct.unpack_from('<I',blob,end)
        require(digest(blob[end+4:end+4+length])==chunk['biomesSHA256'],'biome save mismatch')
        end+=4+length
        size,=struct.unpack_from('<I',blob,end)
        require(size==len(blob)-end-4,'wrong VCK1 tail size')
        data=json.loads(blob[end+4:])
        require(isinstance(data['entities'],list) and isinstance(data['blockEntities'],list),
                'invalid chunk JSON')
        rows.append(dict(x=x,z=z,bytes=len(blob),entities=len(data['entities']),
                         blockEntities=len(data['blockEntities']),sha256=digest(blob)))
    require(rows,'no chunks written')
    report['save']=dict(inMemory=True,verifiedChunks=rows,verifiedPlayer=True,
                        inventorySlots=len(player['data']['inventory']),advancements=len(advancements))
    # Export one verified diagnostic snapshot, separate from all guest paths.
    # The next run still starts with a fresh in-memory database.
    path=BASE/'out/arm64-world.sqlite3'
    snapshot=tempfile.NamedTemporaryFile(dir=path.parent,prefix='world-',suffix='.tmp',delete=False)
    tmp=Path(snapshot.name)
    try:
        with snapshot:
            snapshot.write(db.serialize())
        copy=sqlite3.connect(tmp.as_uri()+'?mode=ro',uri=True)
        try:
            require(copy.execute('PRAGMA integrity_check').fetchone()==('ok',),'snapshot integrity')
            require(copy.execute('SELECT count(*) FROM chunks').fetchone()==(len(rows),),'lost chunks')
        finally:
            copy.close()
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)
    report['save']['snapshot']=path.name
    print('PASS applicationWillTerminate: and memory SQLite player, advancements,',len(rows),'VCK1 chunks')


def probe(seed=None,interactive=False,save=False,window=False,seconds=0,resume=False):
    path=executable(APP)
    require(digest(path.read_bytes())==EXPECTED,'wrong guest')
    (BASE/'out').mkdir(exist_ok=True)
    print('Starting original ARM64 Pebble. World generation can take several minutes.',flush=True)
    vm=Darwin(APP,diagnostic=True)
    start=time.perf_counter()
    display=Display(vm)
    report=dict(sha256=EXPECTED,menuPath=[],worlds=[],completed=False,requestedSeed=seed)
    report['stages']=[]
    def stage(uc, pc, size, label):
        elapsed=round(time.perf_counter()-start,3)
        report['stages'].append(dict(name=label,seconds=elapsed,heapBytes=vm.top-HEAP))
        print('Stage',label,elapsed,'s',round((vm.top-HEAP)/1048576,2),'MiB',flush=True)
    for key in ('13generateChunky','17computeLocalLight','10adoptChunk33_','18ensureChunksLoaded','10enterWorld33_'):
        for name,pc in vm.image.symbols.items():
            if key in name and name.endswith('F') and 'PebbleCore' in name:
                vm.uc.hook_add(u.UC_HOOK_CODE,stage,user_data=key,begin=pc,end=pc)
    try:
        try:
            vm.main(['/Applications/Pebble.app/Contents/MacOS/Pebble'])
            raise RuntimeError('guest exited during startup')
        except EventLoopReady:
            display.start()
        baseline=vm.events.copy()
        report['device']=next(vm.metal.name(h).decode() for kind,h,_ in vm.objects.values()
                              if kind=='MTLDevice')
        if resume:
            db=vm.foundation.db
            path_db=BASE/'out/arm64-world.sqlite3'
            src=sqlite3.connect(path_db.resolve().as_uri()+'?mode=ro',uri=True)
            try:
                require(src.execute('PRAGMA integrity_check').fetchone()==('ok',),'bad snapshot')
                src.backup(db)
            finally:src.close()
            (wid,world),=db.execute('SELECT id,json FROM worlds')
            player=json.loads(db.execute('SELECT json FROM player WHERE world=?',(wid,)).fetchone()[0])
            expected={k:player['data'][k] for k in ('x','y','z','yaw','pitch','selectedSlot')}
            report['resume']=dict(source=path_db.name,world=wid,seed=json.loads(world)['seed'],
                                  expected=expected)
        buttons=('Singleplayer','Play Selected') if resume else ('Singleplayer','Create New','Create World')
        for button in buttons:
            screen=display.menu()
            print('Click',button,'on',screen['screen'],flush=True)
            report['menuPath'].append(dict(screen=screen['screen'],button=button))
            if button=='Create World' and seed is not None:display.seed(str(seed))
            if button=='Play Selected':
                require(screen['screen'].endswith('WorldSelectScreen'),'expected world list')
                display.click_at(vm.encoder.last['width']/2,44*screen['scale'])
                display.draw()  # update the original Play Selected button's enabled flag
            display.click(button)
            if button=='Play Selected':
                loaded=world_state(display)
                report['resume']['loaded']=loaded['player']
                require(loaded['inWorld'] and loaded['dimension']==player['dim'] and
                        loaded['player']==expected,'restored player mismatch')
                print('PASS Play Selected, original player restored',expected,flush=True)
            display.draw()
            if button in ('Create World','Play Selected'):capture(display,report)
        for i in range(18):
            # The stock game budgets lighting by elapsed wall time. Draw
            # between batches so it can promote generated chunks to lit.
            mesh=vm.callbacks.backlog().get('pebble.mesh',0)
            work=min(40,2*mesh+4) if mesh else (32 if i==0 else 4)
            for _ in range(work):
                if not vm.callbacks.drain_one():break
                display.drained+=1
            while vm.callbacks.drain_one(main_only=True):display.drained+=1
            print('Dispatch',dict(vm.callbacks.finished),vm.callbacks.backlog(),flush=True)
            display.draw()
            capture(display,report)
            if (report['guestFrame']['terrainDraws'] and
                    vm.callbacks.finished['pebble.mesh']>=24):break
        state=world_state(display)
        frame=report['guestFrame']
        require(state['inWorld'] and len(state['chunks'])>=9 and state['sections']>0,'no meshed world')
        require(state['dimensions']==[0,1,2] and any(c['status']==2 and c['nonAir']>0 and
                c['skyRange']==[0,15] for c in state['chunks']),'invalid world data')
        require(frame['status']==frame['blitStatus']==4 and frame['terrainDraws'] and
                frame['terrainIndices']>0 and any(d['fragment']=='ui_fs' for d in frame['draws']),
                'no completed terrain and UI draw')
        print('PASS indexed terrain',frame['terrainDraws'],'draws',frame['terrainIndices'],'indices')
        if interactive:controls(display,report)
        if window:
            frame=vm.encoder.last
            vm.window.visible=True
            display.pointer=None
            vm.window.present(vm.encoder.frame,frame['width'],frame['height'])
            report['window']=dict(firstFrame=display.frames,shown=vm.window._shown)
            require(vm.window._shown,'world window not shown')
            print('Showing world. Close the window to exit.',flush=True)
            display.run(seconds,continuous=True,terminate=False)
            report['window']['lastFrame']=display.frames
            if world_state(display)['inWorld']:capture(display,report)
        if save:verify_save(display,report)
        elif window or resume:display.terminate()
        if seed is not None:
            row=vm.foundation.db.execute('SELECT json FROM worlds').fetchone()
            require(row and json.loads(row[0])['seed']==seed,'unexpected seed')
        report['completed']=True
    except (u.UcError,NotImplementedError,KeyError,RuntimeError,ValueError,sqlite3.Error,OSError) as error:
        report['stop']=dict(detail=str(error),type=type(error).__name__,pc=hex(vm.uc.reg_read(PC)),
                            lr=hex(vm.uc.reg_read(LR)),caller=symbol(vm,vm.uc.reg_read(LR)),
                            recent=list(vm.recent),trace=vm.trace[-5:])
        print('Stopped',report['stop']['caller'],str(error),vm.trace[-1:])
    finally:
        try:
            report['display']=display.report()
            report['queued']=vm.callbacks.backlog()
            report['finished']=dict(vm.callbacks.finished)
            if display.delegate:
                try:
                    state=report['game']=world_state(display)
                    print('ARM64 inWorld',state['inWorld'],'chunks',len(state['chunks']))
                except (u.UcError,KeyError,ValueError) as error:
                    report['inspectionError']=str(error)
                    print('Inspection failed',error)
            report['unchanged']=digest(path.read_bytes())==EXPECTED
            if vm.foundation.db:
                for wid,data,played in vm.foundation.db.execute('SELECT id,json,lastPlayed FROM worlds'):
                    row=json.loads(data)
                    require(row['id']==wid and row['lastPlayed']==played,'inconsistent metadata')
                    report['worlds'].append(row)
                print('Verified world metadata rows',len(report['worlds']))
            report['heapBytes']=vm.top-HEAP
            report['seconds']=round(time.perf_counter()-start,3)
            if 'baseline' in locals():report['calls']=dict((vm.events-baseline).most_common(30))
            report['unresolvedCount']=len(vm.missing)
            target=BASE/'out'/('arm64-resume.json' if resume else 'arm64-world.json')
            target.parent.mkdir(exist_ok=True)
            target.write_text(json.dumps(report,indent=2),encoding='utf-8')
            print(target)
            require(report['unchanged'],'guest changed')
        finally:
            vm.close()
    return report['completed']


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--seed',type=int,help='type a nonnegative Int32 seed into the game')
    parser.add_argument('--controls',action='store_true',help='also test pause, view, wheel and movement')
    parser.add_argument('--save',action='store_true',help='check termination in world and export a verified SQLite snapshot')
    parser.add_argument('--window',action='store_true',help='open the original GameView once terrain is drawn')
    parser.add_argument('--resume',action='store_true',help='use Play Selected on a private copy of the last verified snapshot')
    parser.add_argument('--seconds',type=float,default=0,help='auto-close after N seconds in the window')
    args=parser.parse_args()
    if args.seed is not None and not 0<=args.seed<2**31:parser.error('seed outside nonnegative Int32')
    if not math.isfinite(args.seconds) or args.seconds<0 or (args.seconds and not args.window):
        parser.error('--seconds requires --window and a nonnegative finite duration')
    if args.resume and (args.seed is not None or args.save):
        parser.error('--resume uses the snapshot seed and keeps that snapshot read-only')
    sys.exit(0 if probe(args.seed,args.controls,args.save,args.window,args.seconds,args.resume) else 2)
