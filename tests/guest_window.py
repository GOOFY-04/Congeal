"""Deliver real Win32 messages to the launcher's own hidden, non-activated window."""
import argparse
import ctypes as ct
from ctypes import wintypes as w
from hashlib import sha256
import json
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

from PIL import Image, ImageChops

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'tests'))
sys.path.insert(0, str(ROOT/'pebble-lab/darwin'))
from guest_pebble import EXECUTABLE, check, inspect_image
from runner import main as launch
from window import (Window, user, bind, checked, WM_LBUTTONDOWN, WM_LBUTTONUP, WM_MOUSEMOVE,
                    WM_KEYDOWN, WM_KEYUP, WM_CLOSE, WM_MOUSEWHEEL)

bind(user, 'PostMessageW', w.BOOL, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
bind(user, 'IsWindowVisible', w.BOOL, w.HWND)


def post(window, msg, value=0, pos=0):
    check(window.hwnd and not user.IsWindowVisible(window.hwnd), 'expected a hidden window')
    checked(user.PostMessageW(window.hwnd, msg, value, pos))


def click(window, x, y):
    rect = w.RECT()
    checked(user.GetClientRect(window.hwnd, ct.byref(rect)))
    left, top, width, height = window._viewport(rect.right, rect.bottom)
    image = window._frame[1]
    point = (round(left+x*width/image.width) | (round(top-y*height/image.height) << 16))
    post(window, WM_MOUSEMOVE, 0, point)
    post(window, WM_LBUTTONDOWN, 1, point)
    post(window, WM_LBUTTONUP, 0, point)


def escape(window):
    post(window, WM_KEYDOWN, 27, 1)
    post(window, WM_KEYUP, 27, 0xc0000001)


def exercise(args, demo, mode):
    captures = []
    instances = []

    class HiddenWindow(Window):
        def __init__(self, vm, visible):
            check(visible, 'preview never enabled')
            super().__init__(vm, False)
            instances.append(self)

        def present(self, raw, width, height):
            super().present(raw, width, height)
            captures.append(Image.frombytes('RGBA', (width, height), raw, 'raw', 'BGRA'))
            n = len(captures)
            if mode == 'menu':
                if n == 1:
                    click(self, 537, 555)
                elif n == 2:
                    post(self, WM_MOUSEMOVE, 0, 0)
                    escape(self)
                elif n == 3:
                    post(self, WM_CLOSE)
            elif mode == 'close':
                post(self, WM_CLOSE)
            elif mode == 'base':
                if n == 1:
                    escape(self)
            elif n == 1:
                click(self, 24, 16)
                post(self, WM_MOUSEWHEEL, 120 << 16)
                escape(self)

    with tempfile.TemporaryDirectory() as root, patch('window.Window', HiddenWindow):
        report = Path(root)/'window.json'
        with_args = [*args, '--mtk-window', '--mtk-frames', '4', '--report', str(report), str(demo)]
        result = launch(with_args if mode == 'menu' else with_args + ['--', mode])
        check(report.is_file(), 'missing window report')
        data = json.loads(report.read_bytes())
        check(result == 0, 'guest stopped ' + str(data.get('stop', {}).get('operation')))
        process, = data['processes']
        capture = process['viewCapture']
        status = 'frame-limit' if mode == 'base' else 'window-closed'
        check(data['status'] == status and 'exitCode' not in data and 'exitCode' not in process,
              'unexpected capture stop')
        check(capture['window'] and len(captures) == capture['previewFrames']
              and capture['frames'] == process['presents'], 'wrong frame count')
        if capture['frames'] == len(captures):
            check(sha256(captures[-1].tobytes('raw', 'BGRA')).hexdigest() == process['frameSha256'],
                  'wrong framebuffer')
        check(len(instances) == 1 and instances[0].closed and not instances[0].hwnd
              and not instances[0]._instance and not instances[0].events, 'window cleanup')
        print('PASS', mode, capture)
        if mode == 'menu':
            check(len(captures) == capture['frames'] == 3 and capture['closedBy'] == 'host'
                  and capture['deliveredEvents'] >= 4 and not process['pipelineFailures'], 'menu input')
        elif mode == 'base':
            check(len(captures) == capture['frames'] == 4 and 'closedBy' not in capture
                  and capture['ignoredEvents'] == 2 and not capture['deliveredEvents'],
                  'unhandled base MTKView input')
        elif mode == 'close':
            check(len(captures) == capture['frames'] == 1 and capture['closedBy'] == 'host'
                  and not capture['deliveredEvents'], 'early host close')
        else:
            check(len(captures) == 1 and capture['frames'] == 2 and capture['closedBy'] == 'guest'
                  and capture['deliveredEvents'] == 6, 'guest input or close')
    return captures


def run(opts):
    args = ['run', '--no-libcxx', '--gpu', opts.gpu, '--timeout', '720', '--quiet']
    if opts.engine:
        args += ['--engine', str(opts.engine.resolve())]
    if opts.backend:
        args += ['--backend', str(opts.backend.resolve())]
    if opts.native_imports:
        args += ['--native-imports']
    if not opts.app:
        demo = ROOT/'target/guest-compute/ViewGuest'
        for mode in ('close', 'input', 'base'):
            exercise(args, demo, mode)
        return
    binary = opts.app/'Contents/MacOS/Pebble'
    check(sha256(binary.read_bytes()).hexdigest() == EXECUTABLE, 'unexpected build')
    menu, options, back = exercise(args, opts.app, 'menu')
    check(sha256(binary.read_bytes()).hexdigest() == EXECUTABLE, 'guest executable changed')
    inspect_image(menu)
    inspect_image(back, menu)
    check(options.size == menu.size and options.getpixel((5, 5)) != menu.getpixel((5, 5)),
          'menu did not change')
    if opts.reference:
        with Image.open(opts.reference) as ref:
            check(ref.size == options.size, 'wrong options dimensions')
            for box in ((240, 0, 1160, 124), (243, 270, 1160, 450), (425, 724, 1015, 775)):
                diff = ImageChops.difference(options.crop(box).convert('RGB'), ref.crop(box).convert('RGB'))
                check(diff.getbbox() is None, 'different options panel pixels')
    print('PASS ARM64 main menu -> Options -> Escape -> main menu')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--gpu', default='')
    parser.add_argument('--engine', type=Path)
    parser.add_argument('--backend', type=Path)
    parser.add_argument('--native-imports', action='store_true')
    parser.add_argument('--app', type=Path)
    parser.add_argument('--reference', type=Path, help='previous Pebble Options capture')
    run(parser.parse_args())
