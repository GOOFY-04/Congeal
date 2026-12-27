"""Drive an unmodified, hash-pinned Pebble build through the generic MTKView launcher.

The test only sends messages to its own hidden window. The guest uses
an in-memory world, and the runner never opens the user's game database.
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

from PIL import Image, ImageChops

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'tests'))
from guest_window import (EXECUTABLE, Window, check, click, escape, inspect_image, launch,
                          post, WM_CLOSE, WM_KEYDOWN, WM_KEYUP, WM_MOUSEWHEEL)


def detail_pixels(image):
    """Count horizontal variation below the horizon and above the HUD.

    The loading sky is a vertical gradient, even after the first small
    chunks have appeared near the top of the image.
    """
    band = image.convert('L').crop((120, 458, 1320, 611))
    diff = ImageChops.difference(band.crop((0, 0, 1192, 153)), band.crop((8, 0, 1200, 153)))
    return sum(diff.histogram()[8:])


def selected_slot(image):
    # Read the upper selection border of the nine HUD slots at 1440 x 810.
    light = image.convert('L')
    counts = [sum(light.crop((x+2, 745, x+57, 752)).histogram()[175:])
              for x in range(446, 978, 60)]
    active = [index for index, count in enumerate(counts) if count > 150]
    return active[0] if len(active) == 1 else None


def run(opts):
    binary = opts.app/'Contents/MacOS/Pebble'
    check(sha256(binary.read_bytes()).hexdigest() == EXECUTABLE, 'unexpected guest executable')
    points = ((720, 375), (1032, 690), (720, 252), (567, 504))
    seed = '1207954218'
    frames = []
    windows = []

    class HiddenWindow(Window):
        def __init__(self, vm, visible):
            check(visible, 'interactive preview was disabled')
            super().__init__(vm, False)
            self.stage = "loading"
            windows.append(self)

        def present(self, raw, width, height):
            super().present(raw, width, height)
            check((width, height) == (1440, 810), 'unexpected drawable size')
            frame = self.vm.encoder.last
            check(frame['status'] == frame['blitStatus'] == 4, 'incomplete guest frame')
            draws = frame['draws']
            terrain = [d for d in draws if d.get('indexed') and d['vertex'] == 'chunk_vs']
            image = Image.frombytes('RGBA', (width, height), raw, 'raw', 'BGRA')
            detail = detail_pixels(image)
            frames.append(dict(digest=sha256(raw).hexdigest(), terrain=len(terrain), detail=detail,
                               indices=sum(d['count'] for d in terrain),
                               ui=any(d.get('fragment') == 'ui_fs' for d in draws)))
            n = len(frames)
            print('Frame', n, 'draws', len(draws), 'terrain', len(terrain),
                  'indices', frames[-1]['indices'], 'detail', detail, self.stage, flush=True)
            if n == 1:
                inspect_image(image)
            if n <= len(points):
                if n == 4 and opts.out:
                    image.save(dest/'create.png')
                click(self, *points[n-1])
                if n == 3:
                    for digit in seed:
                        post(self, WM_KEYDOWN, ord(digit), 1)
                        post(self, WM_KEYUP, ord(digit), 0xc0000001)
            elif n == 5:
                check(self.vm.callbacks.workers, 'expected pending worker blocks after creating a world')
            elif self.stage == 'loading':
                if terrain and frames[-1]['ui'] and n >= 12 and detail >= 18000:
                    check(selected_slot(image) == 0, 'unexpected initial hotbar slot')
                    # The loading screen closes inside draw. A click after
                    # it closes requests capture from the guest GameView.
                    if opts.out:
                        image.save(dest/'terrain.png')
                    if self.vm.kit.cursor_hides:
                        escape(self)
                        self.stage = 'pause'
                    else:
                        click(self, 720, 405)
                        self.stage = 'capture'
            elif self.stage == 'capture':
                check(self.vm.kit.cursor_hides and not self.vm.cg.associated, 'no guest mouse capture')
                escape(self)
                self.stage = 'pause'
            elif self.stage == 'pause':
                check(not self.vm.kit.cursor_hides and self.vm.cg.associated
                      and frames[-1]['digest'] != frames[-2]['digest'],
                      'pause failed')
                if opts.out:
                    image.save(dest/'pause.png')
                escape(self)
                post(self, WM_MOUSEWHEEL, 120 << 16)
                self.stage = 'resume'
            else:
                check(self.vm.kit.cursor_hides and not self.vm.cg.associated
                      and frames[-1]['digest'] != frames[-2]['digest'],
                      'resume failed')
                check(detail >= 18000 and terrain, 'missing terrain after resume')
                check(selected_slot(image) == 1, 'wheel did not advance the hotbar')
                post(self, WM_CLOSE)

    with tempfile.TemporaryDirectory() as root, patch('window.Window', HiddenWindow):
        dest = opts.out or Path(root)
        if opts.out:
            dest.mkdir(parents=True, exist_ok=False)
        report, shot = dest/'run.json', dest/'world.png'
        args = ['run', '--no-libcxx', '--quiet', '--gpu', opts.gpu, '--timeout', str(opts.timeout),
                '--mtk-window', '--mtk-frames', '36', '--mtk-work-items', str(opts.work_items),
                '--frame', str(shot), '--report', str(report), '--progress', '45']
        for name in ('engine', 'backend'):
            if value := getattr(opts, name):
                args += ['--'+name, str(value.resolve())]
        if opts.native_imports:
            args += ['--native-imports']
        if opts.prefer_performance_cores:
            args += ['--prefer-performance-cores']
        if opts.high_qos:
            args += ['--high-qos']
        result = launch([*args, str(opts.app)])
        check(sha256(binary.read_bytes()).hexdigest() == EXECUTABLE, 'guest executable changed')
        check(report.is_file(), 'missing world report')
        data = json.loads(report.read_bytes())
        check(result == 0, 'guest stopped ' + str(data.get('stop', {}).get('operation')))
        process, = data['processes']
        check(data['guestNetwork'] is False and data['backend'] == 'Vulkan'
              and process['enteredMain'] and process['architecture'] == 'arm64'
              and process['arm64Sha256'] == EXECUTABLE and process['nativeImports'] is opts.native_imports
              and process['mslRequests'] == process['acceptedLibraries'] == 1
              and not process['versionFallbacks'], 'wrong executable or Metal settings')
        if opts.gpu and not opts.gpu.isdecimal():
            check(opts.gpu.casefold() in process['device'].casefold(), 'unexpected GPU')
        check(('highQoS' in data) == opts.high_qos
              and data.get('cpuPlacement', {}).get('requested', False) is opts.prefer_performance_cores,
              'unexpected CPU preferences')
        if opts.engine:
            check(sha256((opts.engine/'unicorn.dll').read_bytes()).hexdigest() == data['engineSha256'],
                  'different CPU engine')
        if opts.backend:
            check(sha256(opts.backend.read_bytes()).hexdigest() == data['backendSha256'], 'different backend')
        capture = process['viewCapture']
        check(len(windows) == 1 and windows[0].closed and not windows[0].hwnd
              and not windows[0]._instance and not windows[0].events, 'window not released')
        check(data['status'] == 'window-closed' and capture.get('closedBy') == 'host'
              and capture.get('workerCallbacks', 0) > 0 and capture['mainCallbacks'] > 0
              and capture['deliveredEvents'] >= 37 and not capture['ignoredEvents'], 'world input or callbacks missing')
        check(len(frames) == capture['frames'] == capture['previewFrames'] == process['presents']
              and len({f['digest'] for f in frames[:4]}) == 4 and frames[-1]['indices'] > 0
              and frames[-1]['ui'] and not process['pipelineFailures']
              and process['gpuTimedBatches'] == process['backendBatches'] > 0
              and process['gpuNanoseconds'] > 0, 'incomplete world render')
        with Image.open(shot) as image:
            pixels = image.convert('RGBA').tobytes('raw', 'BGRA')
            check(image.size == (1440, 810) and sha256(pixels).hexdigest() ==
                  frames[-1]['digest'] == process['frameSha256'], 'world readback mismatch')
        print('PASS ARM64 Singleplayer -> Create New -> Create World -> terrain, pause and resume', capture)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('app', type=Path)
    parser.add_argument('--out', type=Path, help='new private directory for frame and report')
    parser.add_argument('--engine', type=Path)
    parser.add_argument('--backend', type=Path)
    parser.add_argument('--native-imports', action='store_true')
    parser.add_argument('--prefer-performance-cores', action='store_true')
    parser.add_argument('--high-qos', action='store_true')
    parser.add_argument('--gpu', default='')
    parser.add_argument('--timeout', type=int, default=1800)
    parser.add_argument('--work-items', type=int, default=6)
    run(parser.parse_args())
