"""Exercise real HWND presentation, resize and readback on a busy Vulkan queue."""
import argparse
import struct
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace

from drawable_queue import Metal, MetalABI, Record, commit_for_wait
from window import Window, user, checked


def test(dll, gpu, *, hidden=False):
    metal = Metal(dll.resolve())
    check, lib = metal.checked, metal.lib
    w, h = 320, 180
    with ExitStack() as stack:
        device = metal.pick(gpu)
        stack.callback(metal.destroy, device)
        desc = dict(device=1, pixelFormat=80, width=w, height=h, textureType=2, arrayLength=1, depth=1)
        objects = {(1, 'MTLDevice'): device, (2, 'MTLTexture'): desc}
        guest = dict(frame=(0, 0, w, h), title='Congeal swapchain check', alphaValue=1.0)
        vm = SimpleNamespace(metal=metal, abi=SimpleNamespace(layout={}, ref_offsets={}),
                             uc=SimpleNamespace(query=lambda _: 4096), kit=SimpleNamespace(snapshot=dict),
                             objc=SimpleNamespace(inherits=lambda a,b: a == b),
                             objects={3: ('NSWindow', guest, 1)}, handle=lambda p, k: objects[p, k])
        abi = MetalABI(vm)
        abi._bind()
        tex8 = check(lib.rm_texture(device, 80, w, h, 5, 2, 1))
        stack.callback(metal.destroy, tex8)
        half = check(lib.rm_texture(device, 115, w, h, 5, 2, 1))
        stack.callback(metal.destroy, half)
        textures = {80: tex8, 115: half}
        for fmt in (90, 94):
            textures[fmt] = check(lib.rm_texture(device, fmt, w, h, 5, 2, 1))
            stack.callback(metal.destroy, textures[fmt])
        stack.callback(abi._release_readback)
        queue = check(lib.rm_object(device, 1, 16))
        stack.callback(metal.destroy, queue)
        window = Window(vm, visible=False, vulkan=True)
        stack.callback(window.close)
        window.attach(3)
        window.input_enabled = False
        for i in range(64):
            # Alternate format and extent changes. Test the half-float
            # conversion at native size before the first resize.
            pixel = 115 if 7 <= i < 32 or 48 <= i < 56 else 80
            if 32 <= i < 48:
                pixel = 90 if i < 40 else 94
            tex = textures[pixel]
            desc['pixelFormat'] = pixel
            abi.textures[2] = tex
            window.poll()
            if i in (16, 32, 48):
                checked(user.SetWindowPos(window.hwnd, None, 0, 0, 500+i, 310, 0x16))
            rgb = (i % 2, i // 2 % 2, i // 4 % 2)
            records = (Record * 2)(Record(3, 0, tex), Record(4))
            records[0].args[:2] = 2, 1
            records[0].floats[:4] = *rgb, 1
            cmd = check(lib.rm_record(queue, records, 2))
            try:
                check(commit_for_wait(lib, cmd))
                check(lib.rm_wait(cmd, True))
                info = window.present_gpu(device, tex)
                if window.preview_visible() != (not hidden and i >= 5):
                    raise ValueError('unexpected HWND visibility')
                if not hidden and i == 4:
                    window.show_presented_preview()
                    if not window.preview_visible():
                        raise ValueError('failed to reveal Vulkan preview')
                if info['frame'] != i+1:
                    raise ValueError('missed Vulkan presentation')
                if i % 7 == 0 or i == 63:
                    abi.blit_readback(2, reuse=True, queue=queue, defer_copy=True)
                    raw, _ = abi.finish_download()
                    expected = (struct.pack('<4e', *rgb, 1) if pixel == 115 else
                                bytes(v*255 for v in (*rgb[::-1], 1)))
                    if pixel in (90, 94):
                        channels = rgb if pixel == 90 else rgb[::-1]
                        packed = sum((c*1023) << (10*j) for j,c in enumerate(channels))
                        expected = struct.pack('<I', packed | (3 << 30))
                    if raw != expected * (w*h):
                        raise ValueError('drawable changed after present')
                check(lib.rm_wait(cmd, False))
            finally:
                metal.destroy(cmd)
        if info['generation'] < 6:
            raise ValueError('window resize not observed')
        print('PASS', metal.name(device).decode(), 'Win32 Vulkan', info)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--backend', type=Path, required=True)
    parser.add_argument('--gpu', default='4060')
    parser.add_argument('--hidden', action='store_true', help='keep the test HWND hidden during the run')
    opts = parser.parse_args()
    test(opts.backend, opts.gpu, hidden=opts.hidden)
