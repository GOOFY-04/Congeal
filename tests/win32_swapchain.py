"""Exercise real HWND presentation, resize and readback on a busy Vulkan queue."""
import argparse
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace

from drawable_queue import Metal, MetalABI, Record, commit_for_wait
from window import Window, user, checked


def test(dll, gpu):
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
        tex = check(lib.rm_texture(device, 80, w, h, 5, 2, 1))
        abi.textures[2] = tex
        stack.callback(metal.destroy, tex)
        stack.callback(abi._release_readback)
        queue = check(lib.rm_object(device, 1, 16))
        stack.callback(metal.destroy, queue)
        window = Window(vm, visible=False, vulkan=True)
        stack.callback(window.close)
        window.attach(3)
        window.input_enabled = False
        for i in range(64):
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
                if window.preview_visible() != (i >= 5):
                    raise ValueError('unexpected HWND visibility')
                if i == 4:
                    window.show_presented_preview()
                    if not window.preview_visible():
                        raise ValueError('failed to reveal Vulkan preview')
                if info['frame'] != i+1:
                    raise ValueError('missed Vulkan presentation')
                if i % 7 == 0 or i == 63:
                    abi.blit_readback(2, reuse=True, queue=queue, defer_copy=True)
                    raw, _ = abi.finish_download()
                    if raw != bytes(v*255 for v in (*rgb[::-1], 1)) * (w*h):
                        raise ValueError('drawable changed after present')
                check(lib.rm_wait(cmd, False))
            finally:
                metal.destroy(cmd)
        if info['generation'] < 4:
            raise ValueError('window resize not observed')
        print('PASS', metal.name(device).decode(), 'Win32 Vulkan', info)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--backend', type=Path, required=True)
    parser.add_argument('--gpu', default='4060')
    opts = parser.parse_args()
    test(opts.backend, opts.gpu)
