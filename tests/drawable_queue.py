"""Exercise deferred drawable copies on a busy Vulkan queue without an app or shaders."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
import sys
from types import SimpleNamespace

BASE = Path(__file__).resolve().parents[1] / 'pebble-lab'
sys.path[:0] = [str(BASE / 'build/deps'), str(BASE / 'darwin')]
from metal_abi import MetalABI, Record, commit_for_wait  # noqa: E402
from metal_device import Metal  # noqa: E402


def test(dll, gpu):
    metal = Metal(dll.resolve())
    check = metal.checked
    lib = metal.lib
    width, height = 257, 113  # Force row padding in the host copy.
    with ExitStack() as stack:
        device = metal.pick(gpu)
        stack.callback(metal.destroy, device)
        desc = dict(device=1, pixelFormat=80, width=width, height=height,
                    textureType=2, arrayLength=1, depth=1)
        objects = {(1, 'MTLDevice'): device, (2, 'MTLTexture'): desc}
        vm = SimpleNamespace(metal=metal, abi=SimpleNamespace(layout={}, ref_offsets={}),
                             uc=SimpleNamespace(query=lambda _: 4096),
                             handle=lambda ptr, kind: objects[ptr, kind])
        abi = MetalABI(vm)
        abi._bind()
        tex = check(lib.rm_texture(device, 80, width, height, 5, 2, 1))
        abi.textures[2] = tex
        stack.callback(metal.destroy, tex)
        stack.callback(abi._release_readback)
        worker = stack.enter_context(ThreadPoolExecutor(max_workers=1))
        colors = [(1, 0, 0), (0, 1, 0), (0, 0, 1), (1, 0, 1)]

        def clear(queue, i, frame):
            records = (Record * 2)(Record(3, 0, tex), Record(4))
            records[0].args[:2] = 2, 1
            records[0].floats[:4] = *colors[i % len(colors)], 1
            cmd = check(lib.rm_record(queue, records, 2))
            frame.callback(metal.destroy, cmd)
            check(commit_for_wait(lib, cmd))
            return cmd

        for executor in (None, worker):
            for i in range(64):
                with ExitStack() as frame:
                    queue = check(lib.rm_object(device, 1, 16))
                    try:
                        # Enough producers to let the submit thread batch them.
                        cmds = [clear(queue, i + j, frame) for j in range(-5, 1)]
                        abi.blit_readback(2, reuse=True, queue=queue,
                                          defer_copy=executor is None, executor=executor)
                        try:
                            cmds.extend(clear(queue, i + j, frame) for j in range(1, 4))
                        finally:
                            # Every command must outlive the public queue handle.
                            metal.destroy(queue)
                            queue = None
                            raw, _ = abi.finish_download()
                    finally:
                        if queue:
                            metal.destroy(queue)
                    for cmd in cmds:
                        check(lib.rm_wait(cmd, False))
                        if lib.rm_status(cmd) != 4:
                            raise RuntimeError('clear failed')
                    pixel = bytes(channel * 255 for channel in (*colors[i % len(colors)][::-1], 1))
                    if raw != pixel * (width * height):
                        raise RuntimeError(f'wrong BGRA drawable at frame {i}')
            print('PASS', metal.name(device).decode(), 'worker' if executor else 'inline',
                  '64 padded drawable copies between 576 clears, queue released before join')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--backend', type=Path, required=True)
    parser.add_argument('--gpu', default='4060')
    args = parser.parse_args()
    test(args.backend, args.gpu)
