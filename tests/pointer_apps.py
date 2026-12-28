"""Exercise Blender and Unity over their actual Vulkan windows on Windows."""
import argparse
import ctypes as ct
from ctypes import wintypes as w
import json
from pathlib import Path
import sys
from unittest.mock import patch

from PIL import ImageChops

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'tests'))
sys.path.insert(0, str(ROOT/'pebble-lab/darwin'))
import arm64_apps as cases  # noqa: E402
from arm64_apps import check  # noqa: E402
from guest_window import post  # noqa: E402
from window import (Window, user, checked, WM_LBUTTONDOWN, WM_LBUTTONUP, WM_MOUSEMOVE,  # noqa: E402
                    WM_MOUSEWHEEL, WM_CLOSE)
import runner  # noqa: E402

BLENDER = (5, 9, 14, 20)
SWARM = (1, 4, 8, 9, 14, 15, 23, 24)
READY = b'[SwarmECS] deterministic twin-world probe: PASS'
REDRAW = """
def observe():
    print('SELECTION', bpy.data.objects['Cube'].select_get(), flush=True)
    for area in bpy.context.window_manager.windows[0].screen.areas:
        area.tag_redraw()
    return 0.45
bpy.app.timers.register(observe, first_interval=1.0)
"""


def pointer(window, x, y, *messages):
    rect = w.RECT()
    checked(user.GetClientRect(window.hwnd, ct.byref(rect)))
    left, top, width, height = window._viewport(rect.right, rect.bottom)
    sw, sh = window.drawable_size
    point = round(left+x*width/sw) | (round(top+y*height/sh) << 16)
    for msg in messages:
        value = 120 << 16 if msg == WM_MOUSEWHEEL else int(msg == WM_LBUTTONDOWN)
        post(window, msg, value, point)


def blender_input(window, n):
    if n == 5:
        pointer(window, 352, 289, WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_LBUTTONUP)
    elif n == 10:
        pointer(window, 263, 219, WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_LBUTTONUP)
    elif n == 15:
        pointer(window, 263, 219, WM_MOUSEMOVE, WM_MOUSEWHEEL)


def swarm_input(window, n):
    # Allow the guest to observe the cursor over each control before clicking.
    if n in (2, 16):
        pointer(window, 64, 470, WM_MOUSEMOVE)
    elif n == 5:
        pointer(window, 64, 470, WM_LBUTTONDOWN, WM_LBUTTONUP)
    elif n == 9:
        pointer(window, 144, 94, WM_MOUSEMOVE)
    elif n == 12:
        pointer(window, 144, 94, WM_LBUTTONDOWN, WM_LBUTTONUP)
    elif n == 19:
        pointer(window, 64, 470, WM_LBUTTONDOWN)
    elif n == 21:
        pointer(window, 64, 470, WM_LBUTTONUP)


def command(opts):
    if opts.test == 'viewport':
        cmd = cases.viewport(opts)
        cmd[cmd.index('--stop-after-present'):cmd.index(str(opts.app))] = ['--swapchain']
        if not opts.interactive:
            cmd[-1] += REDRAW
        return cmd
    return [*cases.unity_options(opts), '--swapchain', *cases.player(opts)]


def exercise(opts):
    blender = opts.test == 'viewport'
    samples = BLENDER if blender else SWARM
    metadata = {}

    class HiddenWindow(Window):
        def __init__(self, vm, visible, *, vulkan):
            check(vulkan and visible, 'missing Vulkan preview')
            super().__init__(vm, False, vulkan=True)
            self.base = None

        def present_gpu(self, device, texture):
            info = super().present_gpu(device, texture)
            check(not self.preview_visible(), 'window became visible')
            frame = info['frame']
            vm = self.vm
            if self.base is None:
                # Unity has a variable number of splash presentations. Start
                # sampling once the original player has logged its self-test.
                if not blender and not any(READY in s for s in (vm.stdout, vm.stderr)):
                    return info
                self.base = metadata['offset'] = 0 if blender else frame
                selected = [self.base+n for n in samples]
                check(vm.encoder.on_present is None, 'unexpected capture callback')
                vm.extension.drawable_preview.selected.update(selected)
                vm.encoder.on_present = runner.frame_capture(opts.out/'frames', selected, metadata)
            n = frame-self.base
            (blender_input if blender else swarm_input)(self, n)
            if n == samples[-1]:
                post(self, WM_CLOSE)
            return info

    cmd = command(opts)
    with patch('window.Window', HiddenWindow):
        result = runner.main(cmd[cmd.index('run'):])
    if result == 0:
        with (opts.out/'samples.json').open('x', encoding='utf-8') as f:
            json.dump(metadata, f, indent=2)
    return result


def verify_blender(p, frames, log):
    check(p['mslRequests'] == p['acceptedLibraries'] >= 100 and p['dispatches'] > 7
          and p['preloadedModules'] == len(cases.GUI_MODULES)
          and p['swapchain']['linearToSRGB'] == p['presents'], 'incomplete half-float viewport')
    lines, offset = log.splitlines(), 0
    for state in ('True', 'False', 'True'):
        offset = lines.index('SELECTION '+state, offset)+1

    def width(im):
        xs = [x for x in range(190, 333) for y in range(145, 301)
              for r, g, b, _ in (im.getpixel((x, y)),)
              if r > 200 and 70 < g < 210 and r > g+36 and b < 128]
        return max(xs)-min(xs)+1 if xs else 0

    widths = [width(frames[n]) for n in BLENDER]
    a, b, c, d = widths
    check(50 <= a <= 65 and b < 38 and abs(c-a) < 4 and d > c+6, 'selection or zoom failed')
    return dict(outlineWidths=widths)


def verify_swarm(frames):
    title = cases.swarm_title(frames[1])

    def active(n, x):
        r, g, b, _ = frames[n].getpixel((x, 98))
        return g > r+40 and b > 100

    def movement(a, b):
        area = (558, 98, 740, 217)
        images = [frames[n].crop(area).convert('RGB') for n in (a, b)]
        return sum(max(px) > 20 for px in ImageChops.difference(*images).getdata())

    check(all(active(n, 34) and not active(n, 112) for n in (1, 9))
          and all(active(n, 112) and not active(n, 34) for n in (14, 24)), 'tab change failed')
    delta = [movement(a, b) for a, b in zip(SWARM[::2], SWARM[1::2])]
    check(delta[0] > 500 and delta[1:3] == [0, 0] and delta[3] > 500, 'pause or resume failed')
    return dict(titlePixels=title, changedAgentPixels=delta)


def verify(opts, report, log):
    blender = opts.test == 'viewport'
    p = (cases.process(opts, report, cases.BLENDER, cases.GUI_LIBS) if blender
         else cases.unity_process(opts, report, log))
    check(report['status'] == 'window-closed' and p['closedBy'] == 'host'
          and 'exitCode' not in report and 'exitCode' not in p and not p.get('stop')
          and not p.get('keyEventsSent') and report['experimentalFamily'] == 'Mac2Graphics'
          and p['errorBytes'] == p['versionFallbacks'] == p['pipelineFailures'] == 0
          and p['draws'] > 200 and p['gpuTimedBatches'] > 0, 'incomplete window session')
    metadata = json.loads((opts.out/'samples.json').read_text(encoding='utf-8'))
    capture = p['swapchain']
    samples = BLENDER if blender else SWARM
    size = (640, 480) if blender else (960, 540)
    base = metadata['offset']
    check(isinstance(base, int) and (base == 0 if blender else base > 0)
          and capture['frames'] == p['presents'] == base+samples[-1]
          and capture['readbacks'] == len(samples) and capture['pointerEvents'] == (8 if blender else 9)
          and capture['keyEvents'] == capture['modifierEvents'] == capture['unhandledEvents'] == 0,
          'unexpected frame, readback or input counts')
    rows = metadata['capturedFrames']
    check([row['present']-base for row in rows] == list(samples), 'missing window samples')
    frames = {n: cases.frame(opts, row) for n, row in zip(samples, rows)}
    check(all(im.size == size for im in frames.values()), 'unexpected drawable size')
    result = verify_blender(p, frames, log) if blender else verify_swarm(frames)
    print(json.dumps(dict(test=opts.app_name, device=p['device'], elapsed=report['elapsedSeconds'],
                          draws=p['draws'], dispatches=p['dispatches'], submissions=p['submissions'],
                          acceptedLibraries=p['acceptedLibraries'], swapchain=capture, **result), indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('app_name', choices=('blender', 'swarm'))
    parser.add_argument('--engine', type=Path, default=ROOT/'target/guest-engine/vectors')
    parser.add_argument('--backend', type=Path, default=ROOT/'target/multi-draw/release/reverse_molten.dll')
    for key in ('app', 'out'):
        parser.add_argument('--'+key, type=Path, required=True)
    parser.add_argument('--font', type=Path, action='append', default=[])
    parser.add_argument('--timeout', type=int, default=1200)
    parser.add_argument('--gpu', required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--interactive', action='store_true', help='open a visible window without scripted input')
    mode.add_argument('--verify-only', action='store_true')
    mode.add_argument('--child', action='store_true', help=argparse.SUPPRESS)
    opts = parser.parse_args()
    blender = opts.app_name == 'blender'
    opts.test = 'viewport' if blender else 'swarm-exit-bc'
    if blender:
        check(not opts.font and cases.digest(opts.app/'Contents/MacOS/Blender') == cases.BLENDER,
              'expected the pinned Blender application')
    else:
        check(opts.font and cases.bundle_digest(opts.app) == cases.SWARM_FILES,
              'expected the pinned SwarmECS release and guest fonts')
    if opts.child:
        return exercise(opts)
    if not opts.verify_only:
        opts.out.mkdir(exist_ok=False, parents=True)
    if opts.interactive:
        cmd = command(opts)
        return runner.main(cmd[cmd.index('run'):])
    report, log = cases.run_or_load(opts, lambda _: [
        sys.executable, '-I', '-B', '-u', str(Path(__file__).resolve()), *sys.argv[1:], '--child'])
    if not blender:
        check(cases.bundle_digest(opts.app) == cases.SWARM_FILES, 'Unity release files changed')
    verify(opts, report, log)
    return 0


if __name__ == '__main__':
    sys.exit(main())
