"""Diagnose a real signed app, stopping at the first unimplemented dependency."""
from pathlib import Path
from collections import Counter
from runtime import Darwin,PC,u,executable,BASE,EventLoopReady
import sys,hashlib,json

def category(name):
    if name.startswith(('_$s','_$S','__swift','_swift_')):return 'Swift and overlays'
    if name.startswith(('_OBJC_','_objc_','_sel_')):return 'Objective-C'
    if name.startswith(('_sqlite3_','_sqlite3')):return 'SQLite'
    if name.startswith(('_MTL','_NS','_CG','_CF','_AV','_CV','_CT','_kC','_CA')):return 'Apple frameworks'
    return 'Other'

def diagnose(path):
    exe=executable(path)
    vm=Darwin(path,diagnostic=True)
    im=vm.image
    info=dict(binary=exe.name,sha256=hashlib.sha256(exe.read_bytes()).hexdigest(),
              entry=hex(im.entry),style=im.style,segments=[s.name for s in im.segments],
              libraries=im.libs,symbolCount=len(im.symbols),rebases=len(im.rebases),
              bindSites=len(im.binds),imports=len(set(im.binds.values())),
              missing=len(vm.missing),groups=dict(Counter(map(category,vm.missing))),unresolved=vm.missing)
    print(exe.name,info['sha256'],info['style'],info['entry'],info['segments'])
    print('libraries',len(im.libs),'rebases',len(im.rebases),'bind sites',len(im.binds),
          'distinct imports',info['imports'],'unresolved',len(vm.missing),info['groups'])
    print('matching symbols:',[s for s in im.symbols if any(x in s for x in ('mix32','hash2','hash3','RandomXV4next','_main'))][:13])
    try:
        try:
            result=vm.main([exe.name])
            info['exit']=result
            print('LC_MAIN exit',result)
        except EventLoopReady:
            from event_loop import Display
            display=Display(vm)
            display.start()
            info['display']=display.report()
            info['guestFrame']=vm.encoder.last
            print('LC_MAIN reached MTKView present',info['display'])
    except (u.UcError,ValueError,NotImplementedError,KeyError,RuntimeError) as e:
        info['stop']=str(e)
        print('STOP',type(e).__name__,str(e))
    finally:
        info.update(blocks=len(vm.blocks),events=dict(vm.events),pc=hex(vm.uc.reg_read(PC)),trace=vm.trace)
        print('blocks',info['blocks'],'pc',info['pc'],'trace',vm.trace[-3:],'events',sum(vm.events.values()))
        vm.close()
    (BASE/'out'/(exe.name+'-imports.json')).write_text(json.dumps(info,indent=2),encoding='utf-8')
    return 'stop' not in info and (info.get('exit')==0 or info.get('display',{}).get('frames',0)>0)

if __name__=='__main__':
    results=[diagnose(p) for p in sys.argv[1:]]
    sys.exit(0 if results and all(results) else 2)
