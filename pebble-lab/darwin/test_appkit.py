"""Execute the stock ARM64 menu constructor and atlas painters in ABI tests.

This test is intentionally distinct from LC_MAIN and application launch.
The test never changes code, and it cannot reach the NSApplication run loop.
Known addresses below apply exclusively to this verified executable.
"""
from pathlib import Path
import argparse
import ctypes as ct
import hashlib
import json
import struct
import time

from runtime import BASE, Darwin, STACK, PC, SP, X0, executable
from appkit import NS_NOT_FOUND, swift_text, swift_words

SHA = 'cd5cc912b4674b5f8cbbffbed09fc11e81a7357e38f8776e73a44d780b2f72b7'
MENU, END = 0x1000019e4, 0x100001e48


def check(cond, reason):
    if not cond:
        raise AssertionError(reason)


class MenuHarness(Darwin):
    def execute_fragment(self, app):
        app_slot = self.image.symbols['_$s6Pebble3appSo13NSApplicationCvp']
        self.uc.mem_write(app_slot, struct.pack('<Q', app))
        self.uc.reg_write(SP, STACK + 0x1fff00)
        # The preceding delegate initializer leaves the page of selref "init"
        # in x19. All other live input is read via the guest's own globals.
        self.uc.reg_write(X0+19, 0x10043d000)
        self.uc.emu_start(MENU, END, timeout=5_000_000, count=20000)
        check(self.uc.reg_read(PC) == END, 'menu code stopped early')


def test(guest, full_atlas=False, fullscreen=False):
    path = executable(guest)
    data = path.read_bytes()
    check(hashlib.sha256(data).hexdigest() == SHA, 'expected original ARM64 Pebble build')
    vm = MenuHarness(guest, diagnostic=True)
    try:
        exercise(vm)
        if fullscreen:
            fullscreen_retry(vm)
        if full_atlas:
            atlas(vm)
    finally:
        vm.close()
    check(hashlib.sha256(path.read_bytes()).hexdigest() == SHA, 'original executable changed')


def exercise(vm):
    kit = vm.kit
    send = kit.message
    cls = vm.objc.cls
    for text in ['', 'About Pebble', '15 characters!!', '16 characters!!!',
                 'a\0b', '🌱与π', '𠜎'*4, '界'*20]:
        words = swift_words(vm, text)
        ns = kit.from_swift(*words)
        check(kit.string(ns) == text, 'UTF-8 bridge')
        check(swift_text(vm, *kit.to_swift(ns)) == text, 'UTF-8 return')
        check(send(ns, 'length') == len(text.encode('utf-16le'))//2, 'UTF-16 length')
    app = vm.dispatch(False, cls('NSApplication'), vm.objc.sel('sharedApplication'), 0, 0, 0)
    check(app == send(cls('NSApplication'), 'sharedApplication'), 'singleton')
    check(vm.uc.mem_read(kit.stubs['_NSApp'], 8) == struct.pack('<Q', app), 'NSApp data import')
    check(send(app, 'setActivationPolicy:', 0) == 1, 'activation')
    check(send(app, 'setActivationPolicy:', 9) == 0, 'unsupported policy')
    check(send(app, 'unsupported:') is NotImplemented, 'unhandled selector')
    proc = send(cls('NSProcessInfo'), 'processInfo')
    check(vm.handle(send(proc, 'environment'), 'NSDictionary') == {}, 'isolated environment')
    vm.pools.append((0, []))
    vm.execute_fragment(app)
    for p in reversed(vm.pools.pop()[1]):
        vm.ref(p, -1)
    report = kit.snapshot()
    items = report['menu']['items']
    check([i['title'] for i in items] == ['', 'Edit', 'Window'], 'top-level titles')
    check([i['title'] for i in items[0]['submenu']['items']] == ['About Pebble','','Quit Pebble'],
          'application menu')
    check(items[0]['submenu']['items'][1]['separator'], 'separator')
    check(items[1]['submenu']['items'][0]['action'] == 'pasteText:', 'edit action')
    check(items[2]['submenu']['items'][0]['key'] == 'm', 'window shortcut')
    check(vm.handle(report['windowsMenu'], 'NSMenu')['title'] == 'Window', 'window menu')
    with kit.native_menu() as (menu, commands):
        get_count = ct.WinDLL('user32').GetMenuItemCount
        get_count.argtypes = [ct.c_void_p]
        get_count.restype = ct.c_int
        check(get_count(menu) == 3, 'native HMENU count')
        check(list(commands.values()) == ['orderFrontStandardAboutPanel:', 'terminate:',
                                          'pasteText:', 'miniaturize:'], 'Win32 menu actions')
        report['win32Actions'] = commands
    # Test run hand-off without claiming to initialize the delegate or launch.
    delegate = vm.objc.alloc_instance(cls('Pebble.AppDelegate'))
    send(app, 'setDelegate:', delegate)
    calls = []
    def launch(p, note):
        calls.append((p, note))
        check(send(note, 'object') == app, 'notification object')
        check(kit.string(send(note, 'name')) == 'NSApplicationDidFinishLaunchingNotification',
              'notification name')
        return 0
    kit.run_callback = launch
    check(send(app, 'run') == 0 and calls == [(delegate, kit.launch_notification)], 'run hand-off')
    check(vm.events['objc_msgSend'] == 21, 'guest menu messages')
    check(vm.events['$sSS10FoundationE19_bridgeToObjectiveCSo8NSStringCyF'] == 14, 'guest strings')
    report['range'] = (hex(MENU), hex(END))
    report['events'] = dict(vm.events)
    report['sha256'] = SHA
    properties(vm)
    painters(vm)
    print('PASS Swift.String and NSString round trips, isolated process, NSApp, activation policy')
    print('PASS original ARM64 menu constructor only:', report['range'], report['events'])
    print('PASS real Win32 HMENU and delegate hand-off test', commands)
    (BASE/'out/appkit-menu.json').write_text(json.dumps(report, indent=2), encoding='utf-8')


def properties(vm):
    """Exercise the Darwin dispatcher and AArch64 aggregate ABI without a window."""
    from unicorn.arm64_const import UC_ARM64_REG_D0 as D0
    def send(p, name, a=0, b=0, c=0):
        return vm.dispatch(False, p, vm.objc.sel(name), a, b, c)
    def new(name):
        return send(vm.objc.cls(name), 'new')
    def doubles(*numbers):
        for i, number in enumerate(numbers):
            vm.uc.reg_write(D0+i, struct.unpack('<Q', struct.pack('<d', number))[0])
    def read(n):
        bits = (vm.uc.reg_read(D0+i) for i in range(n))
        return struct.unpack('<%dd' % n, struct.pack('<%dQ' % n, *bits))

    frame = (0., 0., 1440., 810.)
    window = send(vm.objc.cls('NSWindow'), 'alloc')
    doubles(*frame)
    check(send(window, 'initWithContentRect:styleMask:backing:defer:', 15, 2, 0) == window,
          'window initialization')
    doubles(0, 0, 0, 0)
    send(window, 'frame')
    check(read(4) == frame and send(window, 'styleMask') == 15, 'window frame and style')
    view = vm.objc.alloc_instance(vm.objc.cls('Pebble.GameView'))
    check(vm.objc.view_super_init(view, 'initWithFrame:device:', 0) == view, 'MTKView super init')
    send(view, 'setPreferredFramesPerSecond:', 120)
    check(send(view, 'preferredFramesPerSecond') == 120, 'MTKView framerate')
    doubles(0, 0)
    send(view, 'drawableSize')
    check(read(2) == frame[2:], 'drawable size')
    doubles(960, 540)
    send(view, 'setDrawableSize:')
    doubles(0, 0)
    send(view, 'drawableSize')
    check(read(2) == (960., 540.), 'drawable resize')
    send(window, 'setContentView:', view)
    check(send(window, 'contentView') == view, 'window content')
    check(send(window, 'makeFirstResponder:', view) == 1, 'view first responder')
    check(vm.kit.message(window, 'makeKeyAndOrderFront:') is NotImplemented,
          'headless test must not report a visible window')
    lock = new('NSLock')
    check(send(lock, 'tryLock') and not send(lock, 'tryLock'), 'nonrecursive lock')
    send(lock, 'unlock')
    check(send(lock, 'tryLock') == 1, 'lock release')
    send(lock, 'unlock')
    fmt = new('NSDateFormatter')
    send(fmt, 'setDateStyle:', 1)
    send(fmt, 'setTimeStyle:', 1)
    date = vm.objc.alloc_instance(vm.objc.cls('NSDate'))
    vm.objects[date][1] = 0.0
    check(':' in vm.kit.string(send(fmt, 'stringFromDate:', date)), 'format date and time')
    print('PASS NSWindow/MTKView properties, ARM64 CGRect/CGSize, NSLock and short dates')


def painters(vm):
    """Run original guest code, keeping only digests of generated tile data."""
    abi = vm.abi
    data_offset = abi.get(vm.image.symbols['_$s10PebbleCore1TC4dataSays5UInt8VGvpWvd'])
    digests = set()
    for name in ('red_wool', 'green_wool', 'oak_log', 'oak_log_top', 'oak_planks',
                 'diamond_ore', 'wheat_stage3', 'carrots_stage2', 'destroy_4'):
        tile = vm.call('_$s10PebbleCore9paintTileyAA1TCSSF', *abi.string(name))
        storage = abi.get(tile + data_offset)
        size = abi.get(storage + 16)
        check(size == 16*16*4, 'unexpected RGBA tile length')
        digests.add(hashlib.sha256(vm.uc.mem_read(storage + 32, size)).digest())
    check(len(digests) == 9, 'unexpected duplicate tile data')
    check(vm.events['msg.initWithPattern:options:error:'] == 31, 'registered atlas patterns')
    check(vm.events['msg.numberOfRanges'] == 9, 'every painter must match')
    check(vm.events['msg.rangeAtIndex:'] == 22 and vm.events['msg.substringWithRange:'] == 20,
          'unmatched optional capture groups must stay nil')
    print('PASS stock ARM64 paintTile, 31 compiled patterns, 9 matched names, 2 nil captures')

    # NSRange uses UTF-16 code units, including the initial surrogate pair.
    kit, send = vm.kit, vm.kit.message
    text = kit.nsstring('🙂羊毛_wool')
    regex = kit.alloc(vm.objc.cls('NSRegularExpression'))
    send(regex, 'initWithPattern:options:error:', kit.nsstring(r'^(\w+?)_wool$'), 0, 0)
    match = send(regex, 'firstMatchInString:options:range:', text, 0, 2, 7)
    start = send(match, 'rangeAtIndex:', 1)
    check((start, abi.reg(1)) == (2, 2), 'UTF-16 match range')
    result = send(text, 'substringWithRange:', start, abi.reg(1))
    check(kit.string(result) == '羊毛', 'substring after surrogate pair')
    optional = kit.alloc(vm.objc.cls('NSRegularExpression'))
    send(optional, 'initWithPattern:options:error:', kit.nsstring(r'^(deepslate_)?(\w+?)_ore$'))
    match = send(optional, 'firstMatchInString:options:range:', kit.nsstring('iron_ore'), 0, 0, 8)
    check(send(match, 'rangeAtIndex:', 1) == NS_NOT_FOUND and abi.reg(1) == 0,
          'unmatched group returns NSNotFound')
    try:
        send(kit.alloc(vm.objc.cls('NSRegularExpression')), 'initWithPattern:options:error:',
             kit.nsstring('.*'))
    except NotImplementedError:
        pass
    else:
        raise AssertionError('unexpected pattern accepted')


def fullscreen_retry(vm):
    """Run the stock launch scheduling fragment and all six real callbacks.

    Only the stack setup and the asyncAfter section of the launch delegate are
    executed. This isolated test skips resource initialization and never calls
    makeKeyAndOrderFront:, so there is no HWND or effect on the desktop.
    """
    abi, uc, callbacks = vm.abi, vm.uc, vm.callbacks
    cls = vm.objc.cls('Pebble.AppDelegate')
    delegate = vm.objc.alloc_instance(cls)
    window = vm.kit.alloc(vm.objc.cls('NSWindow'))
    vm.kit._return_doubles(0, 0, 1440, 810)
    vm.kit.message(window, 'initWithContentRect:styleMask:backing:defer:', 15, 2, 0)
    vm.kit._return_doubles(0)
    vm.kit.message(window, 'setAlphaValue:')
    state = vm.handle(window, 'NSWindow')

    def field(name):
        return delegate + vm.objc.ivar(cls, name).offset

    abi.put(field('window'), 'Q', window)
    check(not callbacks.pending and not callbacks.copies, 'expected idle main queue')
    uc.reg_write(X0+20, delegate)
    uc.reg_write(SP, STACK + 0x1fff00)
    uc.emu_start(0x100007248, 0x100007348, count=3000, timeout=2_000_000)
    check(uc.reg_read(PC) == 0x100007348, 'delegate stack setup')
    # Restore the registers normally spilled between these two fragments.
    frame = abi.reg(19)
    abi.put(frame+24, 'QQ', abi.reg(26), abi.reg(24))
    abi.put(frame+152, 'Q', delegate)
    before = time.monotonic_ns()
    uc.emu_start(0x100007aa4, 0x100007c20, count=3000, timeout=2_000_000)
    check(uc.reg_read(PC) == 0x100007c20, 'launch callback registration')
    for i in range(6):
        check(len(callbacks.pending) == 1, 'expected one scheduled callback')
        due, _ = callbacks.pending[0]
        delay = 100_000_000 if i == 0 else 1_200_000_000
        check(before + delay <= due <= time.monotonic_ns() + delay, 'incorrect main queue deadline')
        check(abi.get(field('fsChecks')) == state.get('fullscreenRequests', 0) == i,
              'fullscreen attempts')
        check(not abi.get(field('fsEntered'), 'B') and state['styleMask'] == 15,
              'fullscreen was falsely acknowledged')
        check(state['alphaValue'] == 0, 'premature window reveal')
        while time.monotonic_ns() < due:
            time.sleep(max(0.001, (due-time.monotonic_ns())/1e9))
        before = time.monotonic_ns()
        check(callbacks.drain_one(), 'missed main queue callback')
    check(not callbacks.pending and not callbacks.copies, 'unfinished main queue work')
    check(abi.get(field('fsChecks')) == state['fullscreenRequests'] == 5, 'retry count')
    check(state['styleMask'] == 15 and not abi.get(field('fsEntered'), 'B'), 'lost windowed state')
    check(state['alphaValue'] == 1., 'guest did not reveal its window')
    print('PASS ARM64 launch callback after 0.1s, 5 retries at 1.2s, windowed alpha 0 to 1')


def atlas(vm):
    """Use the stock block registry and validate every tile in the returned atlas."""
    abi = vm.abi
    vm.call('_$s10PebbleCore17registerAllBlocksyyF')
    names = vm.call('_$s10PebbleCore12allTileNamesSaySSGyF')
    count = vm.call('_$s10PebbleCore10buildAtlasAA05BuiltD0VyF')
    pixels, missing = abi.reg(1), abi.reg(2)
    check(count == abi.get(names+16) == abi.get(pixels+16) == 789, 'atlas tile count')
    check(abi.get(missing+16) == 0, 'missing tiles in stock atlas')
    digest = hashlib.sha256()
    for i in range(count):
        tile = abi.get(pixels+32+8*i)
        size = abi.get(tile+16)
        check(size == 16*16*4, 'unexpected tile size at index ' + str(i))
        digest.update(vm.uc.mem_read(tile+32, size))
    print('PASS ARM64 PebbleCore.buildAtlas,', count, 'RGBA tiles, 0 missing, SHA256', digest.hexdigest())


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('guest', nargs='?', type=Path, default=BASE/'input/actions-48993928041/Pebble.app')
    parser.add_argument('--atlas', action='store_true', help='also register blocks and build all tiles')
    parser.add_argument('--fullscreen', action='store_true', help='test the stock windowed fallback')
    options = parser.parse_args()
    test(options.guest, options.atlas, options.fullscreen)
