"""Test the Win32 preview without displaying a window or posting user input."""
import ctypes as ct
import struct
from ctypes import wintypes as w

from runtime import BASE, Darwin, X0
from window import (Window, Bitmap, bind, checked, user, gdi, WM_COMMAND, WM_KEYDOWN,
                    WM_KEYUP, WM_LBUTTONDOWN, WM_LBUTTONUP, WM_MOUSEMOVE, WM_KILLFOCUS)


def check(value, reason):
    if not value:
        raise AssertionError(reason)


def draw_offscreen(window):
    """Use a private, top-down DIB to exercise the actual StretchDIBits path."""
    bind(gdi, 'CreateCompatibleDC', w.HDC, w.HDC)
    bind(gdi, 'DeleteDC', w.BOOL, w.HDC)
    bind(gdi, 'CreateDIBSection', w.HBITMAP, w.HDC, ct.POINTER(Bitmap), w.UINT,
         ct.POINTER(ct.c_void_p), w.HANDLE, w.DWORD)
    bind(gdi, 'SelectObject', w.HGDIOBJ, w.HDC, w.HGDIOBJ)
    bind(gdi, 'DeleteObject', w.BOOL, w.HGDIOBJ)
    bind(gdi, 'GdiFlush', w.BOOL)
    pixels = ct.c_void_p()
    info = Bitmap(ct.sizeof(Bitmap), 6, -4, 1, 32)
    dc = checked(gdi.CreateCompatibleDC(None))
    bitmap = previous = None
    try:
        bitmap = checked(gdi.CreateDIBSection(dc, ct.byref(info), 0, ct.byref(pixels), None, 0))
        previous = checked(gdi.SelectObject(dc, bitmap))
        window._draw(dc, 6, 4)
        checked(gdi.GdiFlush())
        result = struct.unpack('<24I', ct.string_at(pixels, 96))
        expected = [0, 0xff0000, 0xff0000, 0xff00, 0xff00, 0]*2
        expected += [0, 0xff, 0xff, 0xffffff, 0xffffff, 0]*2
        check([v & 0xffffff for v in result] == expected, 'BGRA orientation, scaling or letterbox')
    finally:
        if previous:
            gdi.SelectObject(dc, previous)
        if bitmap:
            checked(gdi.DeleteObject(bitmap))
        checked(gdi.DeleteDC(dc))


def input_translation(vm, preview, window):
    """Inject only local messages into the hidden test object's handler."""
    def point(x, y):
        return (x & 0xffff) | ((y & 0xffff) << 16)

    def send(obj, op, *args):
        return vm.dispatch(False, obj, vm.objc.sel(op), *args, *([0]*(6-len(args))))

    preview.present(bytes(16*9*4), 16, 9)
    check(preview._drawable_point(160, 120, point(0, 14)) is None, 'letterbox ignored')
    check(preview._drawable_point(160, 120, point(0, 15)) == (0, 0), 'top left')
    check(preview._drawable_point(160, 120, point(159, 104)) == (15, 8), 'bottom right')
    check(preview._drawable_point(180, 90, point(170, 45)) is None, 'right bar')
    check(preview._drawable_point(180, 90, point(-1, 45), True) == (0, 4), 'signed capture x')
    h = preview.hwnd
    rect = w.RECT()
    checked(user.GetClientRect(h, ct.byref(rect)))
    x, y, width, height = preview._viewport(rect.right, rect.bottom)
    center = point(x+width//2, y+height//2)
    mapped = preview._drawable_point(rect.right, rect.bottom, center)
    preview._dispatch(h, WM_MOUSEMOVE, 0, center)
    check(not preview.events, 'input must be disabled by default')
    preview.input_enabled = True
    for msg, wp, lp in [
        (WM_MOUSEMOVE, 0, point(x, y)), (WM_MOUSEMOVE, 0, center),
        (WM_LBUTTONDOWN, 1, center), (WM_MOUSEMOVE, 1, point(x, y)),
        (WM_LBUTTONUP, 0, point(-5, -9)), (WM_KEYDOWN, 27, 0),
        (WM_KEYDOWN, 27, 1 << 30), (WM_KEYUP, 27, 0),
        (WM_KEYDOWN, 27, 0), (WM_KILLFOCUS, 0, 0),
    ]:
        preview._dispatch(h, msg, wp, lp)
    check(list(preview.events) == [
        ('mouseMoved:', *mapped), ('mouseDown:', *mapped), ('mouseDragged:', 0, 0),
        ('mouseUp:', 0, 0), ('keyDown:', 53, 0), ('keyUp:', 53, 0),
        ('keyDown:', 53, 0), ('keyUp:', 53, 0),
    ], 'input sequence')
    from window import WM_RBUTTONDOWN, WM_RBUTTONUP, WM_MOUSEWHEEL
    preview.events.clear()
    for msg,wp,lp in [(WM_KEYDOWN,ord('W'),0),(WM_KEYDOWN,ord('W'),1<<30),
                      (WM_KEYDOWN,0x10,0),(WM_MOUSEWHEEL,120<<16,0),
                      (WM_RBUTTONDOWN,2,center),(WM_RBUTTONUP,0,center),(WM_KILLFOCUS,0,0)]:
        preview._dispatch(h,msg,wp,lp)
    check(list(preview.events)==[
        ('keyDown:',13,{'characters':'w'}),('flagsChanged:',1<<17,0),('scrollWheel:',0,1),
        ('rightMouseDown:',*mapped),('rightMouseUp:',*mapped),
        ('keyUp:',13,0),('flagsChanged:',0,0)],'gameplay keys, modifiers or mouse translation')
    print('PASS Win32 gameplay keys, shift, wheel, secondary button and focus cleanup')
    preview.input_enabled = False
    preview.events.clear()
    vm.kit._return_doubles(0., 0., 640., 360.)
    view = vm.objc.alloc_instance(vm.objc.cls('Pebble.GameView'))
    vm.objc.view_super_init(view, 'initWithFrame:device:', 0)
    send(window, 'setContentView:', view)
    check(send(view, 'window') == window, 'missing owning NSWindow')
    send(window, 'backingScaleFactor')
    check(vm.kit._doubles(1) == [1.], 'drawable coordinates should be 1:1')
    event = vm.obj('NSEvent', dict(locationInWindow=(320., 208.), keyCode=53, modifierFlags=0))
    send(event, 'locationInWindow')
    send(view, 'convertPoint:fromView:', 0)
    check(vm.kit._doubles(2) == [320., 208.], 'point conversion through d0/d1')
    check(send(event, 'keyCode') == 53 and not send(event, 'isARepeat'), 'escape key event')
    check(vm.kit.string(send(event, 'characters')) == '\x1b', 'escape key character')
    # Call the guest's real UI-space conversion. A detached controller uses
    # the stock scale fallback of 1, and the height comes from CGRectGetHeight.
    vm.uc.reg_write(X0 + 20, view)
    fn, = [s for s in vm.image.symbols if 'GameViewC5uiPos' in s]
    vm.call(fn, event)
    check(vm.kit._doubles(2) == [320., 152.], 'guest coordinate conversion')
    print('PASS ARM64 GameView.uiPos maps window point (320, 208) to UI point (320, 152)')
    send(window, 'setContentView:', 0)
    check(not send(view, 'window'), 'stale NSWindow link')
    print('PASS mouse, Esc, focus loss, drawable coordinates, NSEvent and GameView bridge')


def exercise(vm):
    bind(user, 'IsWindow', w.BOOL, w.HWND)
    bind(user, 'IsWindowVisible', w.BOOL, w.HWND)
    bind(user, 'IsMenu', w.BOOL, w.HMENU)
    bind(user, 'GetMenuState', w.UINT, w.HMENU, w.UINT, w.UINT)
    bind(user, 'GetWindowTextW', ct.c_int, w.HWND, w.LPWSTR, ct.c_int)
    bind(user, 'GetLayeredWindowAttributes', w.BOOL, w.HWND, ct.c_void_p, ct.POINTER(w.BYTE),
         ct.c_void_p)
    bind(user, 'PostMessageW', w.BOOL, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
    kit, send = vm.kit, vm.kit.message
    app = send(vm.objc.cls('NSApplication'), 'sharedApplication')
    menu = kit.alloc(vm.objc.cls('NSMenu'))
    top = kit.alloc(vm.objc.cls('NSMenuItem'))
    sub = kit.alloc(vm.objc.cls('NSMenu'))
    send(menu, 'addItem:', top)
    send(top, 'setSubmenu:', sub)
    for name, action in [('About', 'orderFrontStandardAboutPanel:'), ('Paste', 'pasteText:'),
                         ('Minimize', 'miniaturize:'), ('Quit', 'terminate:')]:
        send(sub, 'addItemWithTitle:action:keyEquivalent:', kit.nsstring(name),
             vm.objc.sel(action), kit.nsstring(''))
    send(app, 'setMainMenu:', menu)
    guest = kit.alloc(vm.objc.cls('NSWindow'))
    kit._return_doubles(0, 0, 640, 360)
    send(guest, 'initWithContentRect:styleMask:backing:defer:', 15, 2, 0)
    send(guest, 'setTitle:', kit.nsstring('Pebble'))
    for i in range(2):
        preview = Window(vm)
        try:
            check(preview.message(app, 'center', ()) is NotImplemented, 'incorrect class accepted')
            check(preview.message(guest, 'center', ()) == 0, 'center')
            check(vm.handle(guest, 'NSWindow')['frame'][2:] == (640., 360.), 'guest resolution changed')
            kit._return_doubles(0)
            send(guest, 'setAlphaValue:')
            check(preview.message(guest, 'makeKeyAndOrderFront:', (0,)) == 0, 'create')
            handle, native = preview.hwnd, preview.menu
            check(user.IsWindow(handle) and not user.IsWindowVisible(handle), 'expected hidden HWND')
            check(user.IsMenu(native), 'main menu')
            text = ct.create_unicode_buffer(256)
            checked(user.GetWindowTextW(handle, text, len(text)))
            check('diagnostic preview' in text.value, 'window must identify itself as a preview')
            alpha = w.BYTE()
            checked(user.GetLayeredWindowAttributes(handle, None, ct.byref(alpha), None))
            check(alpha.value == 0, 'guest alpha ignored')
            for key, action in preview.commands.items():
                state = user.GetMenuState(native, key, 0)
                check(state != 0xffffffff, 'missing menu item')
                check(bool(state & 3) == (action in ('pasteText:', 'orderFrontStandardAboutPanel:')),
                      'wrong menu enabled state')
            preview.present(struct.pack('<4I', 0xffff0000, 0xff00ff00, 0xff0000ff, 0xffffffff), 2, 2)
            preview.reveal_preview()
            check(not user.IsWindowVisible(handle), 'headless preview was shown')
            draw_offscreen(preview)
            if not i:
                input_translation(vm, preview, guest)
            kit._return_doubles(1.)
            send(guest, 'setAlphaValue:')
            preview.run()
            checked(user.GetLayeredWindowAttributes(handle, None, ct.byref(alpha), None))
            check(alpha.value == 255 and not user.IsWindowVisible(handle), 'headless alpha update')
            if i == 1:
                quit_id = next(k for k,v in preview.commands.items() if v == 'terminate:')
                checked(user.PostMessageW(handle, WM_COMMAND, quit_id, 0))
                preview.run()
                check(preview.closed, 'quit action')
        finally:
            preview.close()
            preview.close()
        check(not user.IsWindow(handle) and not user.IsMenu(native), 'native object leaked')
    print('PASS hidden HWND lifecycle, guest alpha, Quit and menu state')
    print('PASS Win32 StretchDIBits readback, BGRA orientation, scaling and letterbox')


if __name__ == '__main__':
    vm = Darwin(BASE/'input/actions-48993928041/Pebble.app', diagnostic=True)
    try:
        exercise(vm)
    finally:
        vm.close()
