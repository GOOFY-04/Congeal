"""Owned Win32 Vulkan swapchain over the existing renderer. Called on the HWND thread."""
import ctypes as ct

from image import require

P = ct.c_void_p
U = ct.c_uint32
Stats = ct.c_uint64 * 5
MODES = ('immediate', 'mailbox', 'fifo')


class Swapchain:
    def __init__(self, metal, device, hwnd, instance):
        self.metal = metal
        lib = metal.lib
        require(hasattr(lib, 'rm_swapchain_create'), 'Vulkan window needs an updated backend')
        create = lib.rm_swapchain_create
        create.argtypes, create.restype = [P, P, P], P
        self._present = lib.rm_swapchain_present
        self._present.argtypes = [P, P, U, U, ct.POINTER(Stats)]
        self._present.restype = ct.c_bool
        self._destroy = lib.rm_swapchain_destroy
        self._destroy.argtypes, self._destroy.restype = [P], None
        self.handle = metal.checked(create(device, hwnd, instance))

    def present(self, texture, width, height):
        require(self.handle and texture and width > 0 and height > 0, 'empty presentation target')
        stats = Stats()
        self.metal.checked(self._present(self.handle, texture, width, height, ct.byref(stats)))
        frame, generation, mode, width, height = stats
        require(mode < len(MODES), 'invalid presentation mode')
        return dict(frame=frame, generation=generation, mode=MODES[mode], width=width, height=height)

    def close(self):
        if self.handle:
            self._destroy(self.handle)
            self.handle = None
