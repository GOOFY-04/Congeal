"""Test the Win32 preview without displaying a window or posting user input."""
import ctypes as ct
import struct
from ctypes import wintypes as w

from runtime import BASE, Darwin
from window import Window, Bitmap, bind, checked, user, gdi, WM_COMMAND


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
