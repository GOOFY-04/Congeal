"""Drive the stock menu up to initial world loading. Only in-memory saves."""
import json
import sys
from runtime import BASE, HEAP, PC, LR, Darwin, EventLoopReady, executable, require, u
from event_loop import Display
from launch import APP, EXPECTED, digest, symbol


def probe():
    path=executable(APP)
    require(digest(path.read_bytes())==EXPECTED,'wrong guest')
    vm=Darwin(APP,diagnostic=True)
    display=Display(vm)
    report=dict(sha256=EXPECTED,menuPath=[],worlds=[],completed=False)
    try:
        try:
            vm.main(['/Applications/Pebble.app/Contents/MacOS/Pebble'])
            raise RuntimeError('guest exited during startup')
        except EventLoopReady:
            display.start()
        for button in ('Singleplayer','Create New','Create World'):
            screen=display.menu()
            print('Click',button,'on',screen['screen'],flush=True)
            report['menuPath'].append(dict(screen=screen['screen'],button=button))
            display.click(button)
            display.draw()
        for i in range(3):
            display.draw()
        report['completed']=True
    except (u.UcError,NotImplementedError,KeyError,RuntimeError,ValueError) as error:
        report['stop']=dict(detail=str(error),type=type(error).__name__,pc=hex(vm.uc.reg_read(PC)),
                            lr=hex(vm.uc.reg_read(LR)),caller=symbol(vm,vm.uc.reg_read(LR)),
                            recent=list(vm.recent),trace=vm.trace[-5:])
        print('Stopped',report['stop']['caller'],str(error),vm.trace[-1:])
    finally:
        try:
            report['display']=display.report()
            report['unchanged']=digest(path.read_bytes())==EXPECTED
            if vm.foundation.db:
                for wid,data,played in vm.foundation.db.execute('SELECT id,json,lastPlayed FROM worlds'):
                    row=json.loads(data)
                    require(row['id']==wid and row['lastPlayed']==played,'inconsistent metadata')
                    report['worlds'].append(row)
                print('Verified world metadata rows',len(report['worlds']))
            report['heapBytes']=vm.top-HEAP
            report['unresolvedCount']=len(vm.missing)
            target=BASE/'out/arm64-world.json'
            target.parent.mkdir(exist_ok=True)
            target.write_text(json.dumps(report,indent=2),encoding='utf-8')
            print(target)
            require(report['unchanged'],'guest changed')
        finally:
            vm.close()
    return report['completed']


if __name__=='__main__':
    sys.exit(0 if probe() else 2)
