"""One optional Win32 preview of a guest NSWindow, owned by the calling thread.

The host accepts BGRA readbacks or a Vulkan presentation surface. Local window
input is queued here and delivered by the caller between guest invocations.
"""
import ctypes as ct
import math
import threading
import time
from collections import deque
from ctypes import wintypes as w

from image import require
from keycodes import ANSI

P, I, U, B = ct.c_void_p, ct.c_int, w.UINT, w.BOOL
LRESULT = ct.c_ssize_t
PROC = ct.WINFUNCTYPE(LRESULT, w.HWND, U, w.WPARAM, w.LPARAM)
WS_OVERLAPPEDWINDOW = 0x00cf0000
WS_EX_LAYERED = 0x80000
WM_PAINT, WM_CLOSE, WM_COMMAND, WM_KEYDOWN = 15, 16, 0x111, 0x100
WM_DESTROY, WM_SIZE, WM_ERASEBKGND, WM_QUIT = 2, 5, 20, 18
WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_LBUTTONUP = 0x200, 0x201, 0x202
WM_CAPTURECHANGED, WM_KILLFOCUS, WM_KEYUP = 0x215, 8, 0x101
WM_RBUTTONDOWN, WM_RBUTTONUP, WM_MBUTTONDOWN, WM_MBUTTONUP, WM_MOUSEWHEEL = range(0x204,0x209)
WM_SETCURSOR = 0x20
# NSEvent.keyCode is a hardware code. Keep Windows menu accelerators local.
KEYS = {ord(ch.upper()): code for ch, code in ANSI.items()}
KEYS.update({8:51,9:48,13:36,27:53,32:49,37:123,38:126,39:124,40:125,46:117,
             0xbd:27,0xbb:24,0xbc:43,0xbe:47,0xbf:44,0xc0:50})
KEYS.update(enumerate((122,120,99,118,96,97,98,100,101,109,103,111),0x70))


class Class(ct.Structure):
    _fields_ = [('style', U), ('proc', PROC), ('classExtra', I), ('windowExtra', I),
                ('instance', w.HINSTANCE), ('icon', w.HICON), ('cursor', P),
                ('brush', w.HBRUSH), ('menu', w.LPCWSTR), ('name', w.LPCWSTR)]


class Monitor(ct.Structure):
    _fields_ = [('size', w.DWORD), ('screen', w.RECT), ('work', w.RECT), ('flags', w.DWORD)]


class Paint(ct.Structure):
    _fields_ = [('dc', w.HDC), ('erase', B), ('rect', w.RECT), ('restore', B),
                ('update', B), ('reserved', w.BYTE*32)]


class Bitmap(ct.Structure):
    _fields_ = [('size', w.DWORD), ('width', w.LONG), ('height', w.LONG),
                ('planes', w.WORD), ('bits', w.WORD), ('compression', w.DWORD),
                ('bytes', w.DWORD), ('xppm', w.LONG), ('yppm', w.LONG),
                ('colors', w.DWORD), ('important', w.DWORD)]


def bind(library, name, result, *args):
    fn = getattr(library, name)
    fn.argtypes = args
    fn.restype = result
    return fn


def checked(result):
    if not result:
        raise ct.WinError(ct.get_last_error())
    return result


user = ct.WinDLL('user32', use_last_error=True)
gdi = ct.WinDLL('gdi32', use_last_error=True)
kernel = ct.WinDLL('kernel32', use_last_error=True)
bind(kernel, 'GetModuleHandleW', w.HINSTANCE, w.LPCWSTR)
bind(user, 'MonitorFromWindow', w.HMONITOR, w.HWND, w.DWORD)
bind(user, 'GetMonitorInfoW', B, w.HMONITOR, ct.POINTER(Monitor))
bind(user, 'AdjustWindowRectEx', B, ct.POINTER(w.RECT), w.DWORD, B, w.DWORD)
bind(user, 'RegisterClassW', w.ATOM, ct.POINTER(Class))
bind(user, 'UnregisterClassW', B, w.LPCWSTR, w.HINSTANCE)
bind(user, 'LoadCursorW', P, w.HINSTANCE, P)
bind(user, 'CreateWindowExW', w.HWND, w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD,
     I, I, I, I, w.HWND, w.HMENU, w.HINSTANCE, P)
bind(user, 'SetWindowPos', B, w.HWND, w.HWND, I, I, I, I, U)
bind(user, 'SetLayeredWindowAttributes', B, w.HWND, w.DWORD, w.BYTE, w.DWORD)
bind(user, 'ShowWindow', B, w.HWND, I)
bind(user, 'IsWindowVisible', B, w.HWND)
bind(user, 'DestroyWindow', B, w.HWND)
bind(user, 'GetClientRect', B, w.HWND, ct.POINTER(w.RECT))
bind(user, 'SetMenu', B, w.HWND, w.HMENU)
bind(user, 'EnableMenuItem', U, w.HMENU, U, U)
bind(user, 'BeginPaint', w.HDC, w.HWND, ct.POINTER(Paint))
bind(user, 'EndPaint', B, w.HWND, ct.POINTER(Paint))
bind(user, 'InvalidateRect', B, w.HWND, P, B)
bind(user, 'UpdateWindow', B, w.HWND)
bind(user, 'DefWindowProcW', LRESULT, w.HWND, U, w.WPARAM, w.LPARAM)
bind(user, 'PeekMessageW', B, ct.POINTER(w.MSG), w.HWND, U, U, U)
bind(user, 'TranslateMessage', B, ct.POINTER(w.MSG))
bind(user, 'DispatchMessageW', LRESULT, ct.POINTER(w.MSG))
bind(user, 'GetKeyState', ct.c_short, I)
bind(user, 'SetCursor', P, P)
bind(user, 'SetCapture', w.HWND, w.HWND)
bind(user, 'GetCapture', w.HWND)
bind(user, 'ReleaseCapture', B)
bind(user, 'MsgWaitForMultipleObjectsEx', w.DWORD, w.DWORD, P, w.DWORD, w.DWORD, w.DWORD)
bind(gdi, 'PatBlt', B, w.HDC, I, I, I, I, w.DWORD)
bind(gdi, 'StretchDIBits', I, w.HDC, I, I, I, I, I, I, I, I, P, ct.POINTER(Bitmap), U, w.DWORD)


class Window:
    """Use visible=True only for an explicitly requested interactive preview."""

    def __init__(self, vm, visible=False, *, vulkan=False):
        self.vm = vm
        self.vulkan = vulkan
        self._chain = None
        self._style = 0 if vulkan else WS_EX_LAYERED
        self.visible = visible
        self.hwnd = self.menu = self.guest = 0
        self._menu_owner = self._proc = self._error = None
        self.commands = {}
        self._owner = threading.get_ident()
        self._class = 'Congeal.MTKView.%x' % id(self)
        self._instance = None
        self._preview = self._shown = False
        self._alpha = None
        self._frame = None
        self.drawable_size = None
        self._position = None
        self.closed = False
        self.interrupt_on_close = False
        self.input_enabled = False
        self.events = deque(maxlen=256)
        self._pressed = None
        self._keys = set()
        self._buttons = {}
        self._modifiers = 0

    def _thread(self):
        require(threading.get_ident() == self._owner, 'preview must use its creating thread')
        if self._error:
            error, self._error = self._error, None
            raise error

    def _center(self, state):
        monitor = Monitor(ct.sizeof(Monitor))
        handle = checked(user.MonitorFromWindow(self.hwnd, 1))  # primary if not created
        checked(user.GetMonitorInfoW(handle, ct.byref(monitor)))
        rect = monitor.work
        area_w, area_h = rect.right - rect.left, rect.bottom - rect.top
        _, _, width, height = state['frame']
        # AppKit frames use the bottom-left screen origin. Keep guest content
        # dimensions unchanged even when the host preview must scale down.
        state['frame'] = (rect.left + (area_w-width)/2,
                          monitor.screen.bottom - rect.bottom + (area_h-height)/2,
                          width, height)
        decor = w.RECT()
        has_menu = bool(self.vm.kit.snapshot().get('mainMenu'))
        checked(user.AdjustWindowRectEx(ct.byref(decor), WS_OVERLAPPEDWINDOW, has_menu, self._style))
        dw, dh = decor.right-decor.left, decor.bottom-decor.top
        scale = min(1., max(1, area_w-dw)/width, max(1, area_h-dh)/height)
        w1, h1 = max(1, round(width*scale))+dw, max(1, round(height*scale))+dh
        self._position = (rect.left + (area_w-w1)//2, rect.top + (area_h-h1)//2, w1, h1)
        if self.hwnd:
            checked(user.SetWindowPos(self.hwnd, None, *self._position, 0x14))

    def _create(self, state):
        self._proc = PROC(self._dispatch)
        instance = checked(kernel.GetModuleHandleW(None))
        cls = Class(0, self._proc, 0, 0, instance, None, checked(user.LoadCursorW(None, 32512)),
                    None, None, self._class)
        checked(user.RegisterClassW(ct.byref(cls)))
        self._instance = instance
        try:
            if self.vm.kit.snapshot().get('mainMenu'):
                owner = self.vm.kit.native_menu(state.get('title') or 'Congeal')
                self.menu, self.commands = owner.__enter__()
                self._menu_owner = owner
                for ident, action in self.commands.items():
                    if action not in ('terminate:', 'miniaturize:'):
                        if user.EnableMenuItem(self.menu, ident, 1) == 0xffffffff:
                            raise ct.WinError(ct.get_last_error())
            title = (state.get('title') or 'Congeal') + (' — Vulkan' if self.vulkan else ' — ARM64 diagnostic preview')
            self.hwnd = checked(user.CreateWindowExW(
                self._style, self._class, title, WS_OVERLAPPEDWINDOW,
                *self._position, None, None, instance, None))
            if self.menu:
                checked(user.SetMenu(self.hwnd, self.menu))
            self._thread()
        except BaseException:
            self.close()
            raise

    def _sync(self):
        if not self.hwnd:
            return
        alpha = self.vm.objects[self.guest][1]['alphaValue']
        value = 255 if self._preview else round(alpha * 255)
        if value != self._alpha:
            if not self.vulkan:
                checked(user.SetLayeredWindowAttributes(self.hwnd, 0, value, 2))
            self._alpha = value
        show = bool(self.visible and value)
        if show != self._shown:
            self._shown = show
            user.ShowWindow(self.hwnd, 5 if show else 0)

    def message(self, p, op, args):
        if self.vm.objects.get(p, [None])[0] != 'NSWindow':
            return NotImplemented
        if op not in ('center', 'makeKeyAndOrderFront:'):
            return NotImplemented
        self._thread()
        require(not self.closed and self.guest in (0, p), 'only one guest window is supported')
        self.guest = p
        state = self.vm.handle(p, 'NSWindow')
        if op == 'center' or self._position is None:
            self._center(state)
        if op == 'makeKeyAndOrderFront:':
            if not self.hwnd:
                self._create(state)
            self._sync()
        return 0

    def attach(self, guest):
        """Attach to a launched NSWindow without changing its virtual screen position."""
        self._thread()
        require(not self.guest and not self.closed and
                self.vm.objc.inherits(self.vm.objects[guest][0], 'NSWindow'), 'invalid preview window')
        self.guest = guest
        state = self.vm.objects[guest][1].copy()
        self._center(state)
        self._create(state)
        self.input_enabled = True

    def present_gpu(self, device, texture):
        """Submit an already scheduled Metal render target on its Vulkan queue."""
        self._thread()
        require(self.vulkan and self.hwnd and self._instance, 'no Vulkan window')
        if self._chain is None:
            from win32_swapchain import Swapchain
            self._preview = True
            self._sync()
            self._chain = Swapchain(self.vm.metal, device, self.hwnd, self._instance)
        rect = w.RECT()
        checked(user.GetClientRect(self.hwnd, ct.byref(rect)))
        return self._chain.present(texture, rect.right, rect.bottom)

    def present(self, raw, width, height):
        self._thread()
        require(not self.vulkan, 'cannot draw GDI pixels over a Vulkan window')
        require(self.hwnd, 'no preview HWND')
        require(isinstance(width, int) and isinstance(height, int)
                and 0 < width <= 16384 and 0 < height <= 16384
                and width*height <= 64*1024*1024, 'invalid preview dimensions')
        require(memoryview(raw).nbytes == width*height*4, 'expected tightly packed BGRA8')
        self._frame = (bytes(raw), Bitmap(ct.sizeof(Bitmap), width, -height, 1, 32))
        self._sync()
        checked(user.InvalidateRect(self.hwnd, None, False))
        if self.visible and self._alpha:
            checked(user.UpdateWindow(self.hwnd))
            self._thread()

    def preview_visible(self):
        self._thread()
        require(self.hwnd and not self.closed, 'no live preview')
        return bool(user.IsWindowVisible(self.hwnd))

    def show_presented_preview(self):
        """Reveal a previously hidden HWND after submitting its first visible frame."""
        self._thread()
        require(self.hwnd and not self.closed and not self.visible and
                (self._chain if self.vulkan else self._frame), 'no presented preview to show')
        self.visible = self._preview = True
        self._sync()
        if not self.vulkan:
            checked(user.UpdateWindow(self.hwnd))
        self._thread()
        require(self.preview_visible(), 'failed to show the presented preview')

    def reveal_preview(self):
        """Opt in to showing a captured frame even during a guest fullscreen fade."""
        self._thread()
        require(self.hwnd and self._frame, 'preview requires an HWND and a frame')
        if self.visible:
            self._preview = True
            self._sync()
            checked(user.UpdateWindow(self.hwnd))
            self._thread()

    def _viewport(self, width, height):
        sw, sh = self._source_size()
        scale = min(width/sw, height/sh)
        # Rust f64::round rounds positive half-pixels up in the Vulkan blit.
        pixels = (lambda v: math.floor(v+0.5)) if self.vulkan else round
        dw, dh = max(1, pixels(sw*scale)), max(1, pixels(sh*scale))
        return (width-dw)//2, (height-dh)//2, dw, dh

    def _source_size(self):
        if self.vulkan:
            return self.drawable_size
        if self._frame:
            return self._frame[1].width, -self._frame[1].height

    def _drawable_point(self, width, height, lp, clamp=False):
        """Invert the blit rectangle without requiring a Vulkan readback."""
        if not self._source_size() or width <= 0 or height <= 0:
            return None
        left, top, dw, dh = self._viewport(width, height)
        x, y = ct.c_short(lp & 0xffff).value-left, ct.c_short((lp >> 16) & 0xffff).value-top
        if not clamp and not (0 <= x < dw and 0 <= y < dh):
            return None
        sw, sh = self._source_size()
        return (max(0, min(sw-1, x*sw//dw)),
                max(0, min(sh-1, y*sh//dh)))

    def _input(self, hwnd, msg, wp, lp):
        # Never enter Unicorn from a Win32 callback, including during capture
        # changes or nested messages sent by SetCapture/ReleaseCapture.
        if msg==WM_SETCURSOR and lp & 0xffff == 1 and self.vm.kit.cursor_hides:
            # WM_SETCURSOR is local to our client area. Never change the
            # desktop ShowCursor count or constrain the OS pointer.
            user.SetCursor(None)
            return True
        if msg in (WM_KILLFOCUS, WM_CAPTURECHANGED):
            if self._pressed is not None:
                self.events.append(('mouseUp:', *self._pressed))
                self._pressed = None
            for op,point in self._buttons.values():
                self.events.append((op,*point))
            self._buttons.clear()
            if msg == WM_KILLFOCUS:
                for key in sorted(self._keys):self.events.append(('keyUp:',key,0))
                self._keys.clear()
                if self._modifiers:
                    self._modifiers=0
                    self.events.append(('flagsChanged:',0,0))
                if user.GetCapture() == hwnd:
                    user.ReleaseCapture()
            return False
        if msg in (WM_KEYDOWN, WM_KEYUP):
            down = msg == WM_KEYDOWN
            if wp in (0x10,0x11):
                mask=1<<(17 if wp==0x10 else 18)
                old=self._modifiers
                self._modifiers=old|mask if down else old&~mask
                if old!=self._modifiers:self.events.append(('flagsChanged:',self._modifiers,0))
                return True
            if wp not in KEYS or (wp in (ord('Q'),ord('M')) and down and user.GetKeyState(0x11)<0):
                return False
            key=KEYS[wp]
            if down and key not in self._keys and not lp & (1<<30):
                self._keys.add(key)
                data=dict(modifierFlags=self._modifiers) if self._modifiers else {}
                if ord('A')<=wp<=ord('Z'):
                    data['characters']=chr(wp) if self._modifiers & (1<<17) else chr(wp).lower()
                elif ord('0')<=wp<=ord('9') or wp==32:
                    data['characters']=chr(wp)
                elif wp in (0xbd,0xbb,0xbc,0xbe,0xbf,0xc0):
                    data['characters']={0xbd:'-',0xbb:'=',0xbc:',',0xbe:'.',0xbf:'/',0xc0:'`'}[wp]
                self.events.append(('keyDown:',key,data or 0))
            elif not down and key in self._keys:
                self._keys.remove(key)
                self.events.append(('keyUp:',key,0))
            return True
        if msg==WM_MOUSEWHEEL:
            self.events.append(('scrollWheel:',0,ct.c_short(wp>>16).value/120))
            return True
        if msg not in (WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_LBUTTONUP, WM_RBUTTONDOWN,
                       WM_RBUTTONUP, WM_MBUTTONDOWN, WM_MBUTTONUP):
            return False
        bounds = w.RECT()
        checked(user.GetClientRect(hwnd, ct.byref(bounds)))
        point = self._drawable_point(bounds.right, bounds.bottom, lp,
                                     self._pressed is not None or bool(self._buttons))
        if msg in (WM_RBUTTONDOWN, WM_MBUTTONDOWN, WM_RBUTTONUP, WM_MBUTTONUP):
            key=msg&~1
            if msg==key and point is not None:
                stem='rightMouse' if key==WM_RBUTTONDOWN else 'otherMouse'
                self.events.append((stem+'Down:',*point))
                self._buttons[key]=(stem+'Up:',point)
                if self._shown:user.SetCapture(hwnd)
            elif msg!=key and key in self._buttons:
                op,old=self._buttons.pop(key)
                self.events.append((op,*(point or old)))
                if not self._buttons and not self._pressed and user.GetCapture()==hwnd:user.ReleaseCapture()
        elif msg == WM_LBUTTONUP:
            if self._pressed is not None:
                self.events.append(('mouseUp:', *(point or self._pressed)))
                self._pressed = None
                if not self._buttons and user.GetCapture() == hwnd:
                    user.ReleaseCapture()
        elif point is not None and msg == WM_LBUTTONDOWN:
            if self._pressed is None:
                self._pressed = point
                self.events.append(('mouseDown:', *point))
                if self._shown:
                    user.SetCapture(hwnd)
        elif point is not None:
            selector = 'mouseMoved:'
            if self._pressed is not None:
                self._pressed = point
                selector = 'mouseDragged:'
            elif self.vulkan and self._buttons:
                key = next(reversed(self._buttons))
                op = self._buttons[key][0]
                self._buttons[key] = (op, point)
                selector = op.removesuffix('Up:')+'Dragged:'
            if self.events and self.events[-1][0] == selector:
                self.events.pop()
            self.events.append((selector, *point))
        return True

    def _draw(self, dc, width, height):
        if width <= 0 or height <= 0:
            return
        if not self._frame:
            checked(gdi.PatBlt(dc, 0, 0, width, height, 0x42))  # BLACKNESS
            return
        data, info = self._frame
        src_w, src_h = info.width, -info.height
        x, y, dw, dh = self._viewport(width, height)
        # Clear only the unused bands, keeping the previous frame visible
        # until the next one has been transferred.
        for rect in ((0, 0, x, height), (x+dw, 0, width-x-dw, height),
                     (x, 0, dw, y), (x, y+dh, dw, height-y-dh)):
            if rect[2] and rect[3]:
                checked(gdi.PatBlt(dc, *rect, 0x42))
        rows = gdi.StretchDIBits(dc, x, y, dw, dh, 0, 0, src_w, src_h,
                                  data, ct.byref(info), 0, 0xcc0020)
        if rows in (0, -1):
            raise ct.WinError(ct.get_last_error())

    def _destroy(self):
        if self._chain is not None:
            self._chain.close()
            self._chain = None
        if self.hwnd:
            if self.menu:
                checked(user.SetMenu(self.hwnd, None))
            checked(user.DestroyWindow(self.hwnd))
            self.hwnd = 0

    def _dispatch(self, hwnd, msg, wp, lp):
        try:
            if self.input_enabled and self._input(hwnd, msg, wp, lp):
                return 0
            if msg == WM_PAINT:
                ps = Paint()
                dc = checked(user.BeginPaint(hwnd, ct.byref(ps)))
                try:
                    rect = w.RECT()
                    checked(user.GetClientRect(hwnd, ct.byref(rect)))
                    if not self.vulkan:
                        self._draw(dc, rect.right, rect.bottom)
                finally:
                    user.EndPaint(hwnd, ct.byref(ps))
                return 0
            if msg == WM_SIZE:
                user.InvalidateRect(hwnd, None, False)
                return 0
            if msg == WM_ERASEBKGND:
                return 1
            if msg == WM_DESTROY:
                self.closed = True
                self.hwnd = 0
                return 0
            action = self.commands.get(wp & 0xffff) if msg == WM_COMMAND and not lp else None
            if msg == WM_KEYDOWN and user.GetKeyState(0x11) < 0:  # CTRL
                action = {ord('Q'): 'terminate:', ord('M'): 'miniaturize:'}.get(wp)
            if msg == WM_CLOSE or action == 'terminate:':
                self._destroy()
                return 0
            if action == 'miniaturize:':
                if self.visible and self._alpha:
                    user.ShowWindow(hwnd, 6)
                return 0
            return user.DefWindowProcW(hwnd, msg, wp, lp)
        except BaseException as exc:
            # ctypes callbacks must never propagate Python exceptions into user32.
            self._error = exc
            return 0

    def poll(self):
        """Dispatch native messages only. Guest events wait for the owner loop."""
        self._thread()
        event = w.MSG()
        while self.hwnd and user.PeekMessageW(ct.byref(event), self.hwnd, 0, 0, 1):
            if event.message == WM_QUIT:
                self._destroy()
                break
            user.TranslateMessage(ct.byref(event))
            user.DispatchMessageW(ct.byref(event))
            self._thread()
        if self.closed and self.interrupt_on_close:
            from guest_errors import PreviewClosed
            raise PreviewClosed()

    def run(self, seconds=0):
        self._thread()
        require(math.isfinite(seconds) and seconds >= 0, 'invalid preview duration')
        end = time.monotonic()+seconds if seconds else None
        while self.hwnd:
            self._sync()
            self.poll()
            if not self.hwnd or not self.visible or not self._alpha:
                return
            if self.input_enabled and self.events:
                return
            remaining = end - time.monotonic() if end else 1.
            if remaining <= 0:
                return
            delay = min(100, max(1, math.ceil(remaining*1000)))
            if user.MsgWaitForMultipleObjectsEx(0, None, delay, 0x4ff, 4) == 0xffffffff:
                raise ct.WinError(ct.get_last_error())

    def close(self):
        if self._instance or self.hwnd:
            require(threading.get_ident() == self._owner, 'close preview on its creating thread')
        self._destroy()
        if self._menu_owner:
            self._menu_owner.__exit__(None, None, None)
            self._menu_owner = None
            self.menu, self.commands = 0, {}
        if self._instance:
            checked(user.UnregisterClassW(self._class, self._instance))
            self._instance = None
        self._proc = self._frame = None
        self.events.clear()
        self._pressed = None
        self._keys.clear()
        self._buttons.clear()
        self._modifiers = 0
        self.input_enabled = False
        self.closed = True
