"""Exercise Blender and Unity over their actual Vulkan windows on Windows."""
import argparse
import ctypes as ct
from ctypes import wintypes as w
import json
from pathlib import Path
import sys
import time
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
# A tab click can reach the drawable three frames later. Compare two
# settled frames before resuming. Retain exact verification of earlier runs.
SWARM_OLD = (1, 4, 8, 9, 14, 15, 23, 24)
SWARM = (1, 4, 8, 9, 16, 17, 23, 24)
# Settings, invert vertical look, Back, Settings, Back, Controls and Close.
MENU_CLICKS = ((480, 298), (170, 179), (480, 468), (480, 298), (480, 468), (480, 328), (480, 180))
AFTERFALL = tuple(2 + 8*i for i in range(len(MENU_CLICKS)+1))
SAMPLES = {'blender': BLENDER, 'swarm': SWARM, 'afterfall': AFTERFALL}
AFTERFALL_SLOT = 'save1.afsave'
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


def afterfall_input(window, n):
    i, step = divmod(n-3, 8)
    if 0 <= i < len(MENU_CLICKS) and step in (0, 2, 4):
        pointer(window, *MENU_CLICKS[i], (WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_LBUTTONUP)[step//2])


def afterfall_options(out, restore, *, save):
    cmd = ['--relaxed-debug-groups', '--texture-handles', '4096', '--buffer-handles', '8192']
    if restore:
        cmd.extend(['--import-save', str(restore)])
    if save:
        cmd.extend(['--export-save', AFTERFALL_SLOT, str(out/'world.cgsave')])
    return cmd


def command(opts):
    flags = ['--prefer-main-thread'] if opts.prefer_main_thread else []
    if opts.test == 'viewport':
        cmd = cases.viewport(opts)
        cmd[cmd.index('--stop-after-present'):cmd.index(str(opts.app))] = ['--swapchain', *flags]
        if not opts.interactive:
            cmd[-1] += REDRAW
        return cmd
    cmd = cases.unity_options(opts)
    if opts.app_name == 'afterfall':
        cmd.extend(afterfall_options(opts.out, opts.restore, save=opts.save_world))
        cmd.extend(['--export-defaults', str(opts.out/'defaults.json')])
        if opts.import_defaults:
            cmd.extend(['--import-defaults', str(opts.import_defaults)])
    return [*cmd, '--swapchain', *flags, *cases.player(opts)]


def exercise(opts):
    blender = opts.test == 'viewport'
    samples = SAMPLES[opts.app_name]
    ready = b'UnloadTime:' if opts.app_name == 'afterfall' else READY
    inject = {'blender': blender_input, 'swarm': swarm_input, 'afterfall': afterfall_input}[opts.app_name]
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
                # sampling once the original player has reached its scene.
                if not blender and not any(ready in s for s in (vm.stdout, vm.stderr)):
                    return info
                self.base = metadata['offset'] = 0 if blender else frame
                selected = [self.base+n for n in samples]
                check(vm.encoder.on_present is None, 'unexpected capture callback')
                vm.extension.drawable_preview.selected.update(selected)
                vm.encoder.on_present = runner.frame_capture(opts.out/'frames', selected, metadata, started=start)
            n = frame-self.base
            if opts.profile_blocks and (n == 0 or n in samples):
                # The guest is stopped in the presentation service. Keep only
                # counts for each interval, including the initial splash.
                threads = vm.extension.threads
                part = threads.block_profile.snapshot()
                metadata.setdefault('profile', []).append(dict(
                    offset=n, elapsedSeconds=round(time.monotonic()-start, 6),
                    guestBlockVisits=threads.block_visits, samples=part['samples'],
                    jitSamples=part['jitSamples'], unmapped=part['unmapped'], dropped=part['dropped']))
            inject(self, n)
            if n == samples[-1]:
                post(self, WM_CLOSE)
            return info

    cmd = command(opts)
    start = time.monotonic()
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


def verify_swarm(frames, samples):
    title = cases.swarm_title(frames[1])

    def active(n, x):
        r, g, b, _ = frames[n].getpixel((x, 98))
        return g > r+40 and b > 100

    def movement(a, b):
        area = (558, 98, 740, 217)
        images = [frames[n].crop(area).convert('RGB') for n in (a, b)]
        return sum(max(px) > 20 for px in ImageChops.difference(*images).getdata())

    check(all(active(n, 34) and not active(n, 112) for n in (1, 9))
          and all(active(n, 112) and not active(n, 34) for n in (samples[4], 24)), 'tab change failed')
    delta = [movement(a, b) for a, b in zip(samples[::2], samples[1::2])]
    check(delta[0] > 500 and delta[1:3] == [0, 0] and delta[3] > 500, 'pause or resume failed')
    return dict(titlePixels=title, changedAgentPixels=delta)


def game_settings(values):
    prefix = 'afterfall.settings.'
    settings = {k[len(prefix):]: v for k, v in values.items() if k.startswith(prefix)}
    flags = {'captions', 'fps', 'invertY', 'shake'}
    sliders = {'sensitivity', 'fov', 'uiScale', 'volume'}
    check(set(settings) == flags | sliders and
          all(type(settings[k]) is int and settings[k] in (0, 1) for k in flags) and
          all(type(settings[k]) is float for k in sliders), 'invalid Afterfall settings')
    return settings


def verify_afterfall(opts, p, frames, log):
    import plistlib
    import guest_defaults
    info = plistlib.loads((opts.app/'Contents/Info.plist').read_bytes())
    identity = guest_defaults.application(cases.AFTERFALL, info)
    before = None
    first = 0
    if opts.import_defaults:
        old, meta = guest_defaults.read(opts.import_defaults, identity)
        check(p.get('importedDefaults') == meta, 'missing settings import')
        before = game_settings(old)
        first = before['invertY']
    else:
        check('importedDefaults' not in p, 'unexpected settings import')
    new, meta = guest_defaults.read(opts.out/'defaults.json', identity)
    after = game_settings(new)
    check(p.get('exportedDefaults') == meta and after['invertY'] == 1-first,
          'missing or unchanged exported setting')
    if before is not None:
        check(after == dict(before, invertY=1-first), 'unrelated settings changed')
    check('UnloadTime:' in log and '[Tour]' not in log, 'expected the ordinary main menu')
    shots = [frames[n].convert('RGB') for n in AFTERFALL]

    def gold(i, rect):
        return sum(r > 170 and g > 134 and b < 150 for r, g, b in shots[i].crop(rect).getdata())

    # The Controls panel has a gold close button across the bottom of the title at y=171.
    titles = [gold(i, (348, 146, 613, 170)) for i in range(len(shots))]
    check(all(1570 <= n <= 1750 if i in (0, 3, 5, 7) else n < 50 for i, n in enumerate(titles)),
          'expected Afterfall menu between dialogs')
    check(all(ImageChops.difference(shots[0], shots[i]).getbbox() is None for i in (3, 5, 7)),
          'menu content changed after a dialog')
    settings = [1, 2, 4]
    check(all(gold(i, (80, 51, 137, 70)) >= 135 for i in settings), 'settings panel missing')
    ticks = [sum(max(pixel) < 140 for pixel in shots[i].crop((165, 174, 175, 184)).getdata())
             for i in settings]
    check(all(n >= 4 if value else n == 0 for value, n in zip((first, 1-first, 1-first), ticks)),
          'invert option did not change or survive reopening')
    help_text = sum(min(pixel) > 140 for pixel in shots[6].crop((84, 78, 874, 167)).getdata())
    check(help_text > 1600 and gold(6, (80, 51, 146, 70)) > 125, 'controls panel missing')
    return dict(menuTitlePixels=titles, invertCheckPixels=ticks, controlsTextPixels=help_text,
                invertBefore=first, invertAfter=1-first, exportedKeys=meta['keys'])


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
    samples = SAMPLES[opts.app_name]
    events = {'blender': 8, 'swarm': 9, 'afterfall': len(MENU_CLICKS)*3}[opts.app_name]
    size = (640, 480) if blender else (960, 540)
    base = metadata['offset']
    check(isinstance(base, int) and (base == 0 if blender else base > 0)
          and capture['frames'] == p['presents'] == base+samples[-1]
          and capture['readbacks'] == len(samples) and capture['pointerEvents'] == events
          and capture['keyEvents'] == capture['modifierEvents'] == capture['unhandledEvents'] == 0,
          'unexpected frame, readback or input counts')
    rows = metadata['capturedFrames']
    offsets = tuple(row['present']-base for row in rows)
    if opts.verify_only and opts.app_name == 'swarm' and offsets == SWARM_OLD:
        samples = SWARM_OLD
    check(offsets == samples, 'missing window samples')
    scheduler = p.get('mainThreadScheduling')
    check((scheduler is not None) == opts.prefer_main_thread, 'unexpected scheduling mode')
    if opts.prefer_main_thread:
        check(type(scheduler) is dict and set(scheduler) == {'shortSlices', 'handoffs'}
              and all(type(v) is int and v >= 0 for v in scheduler.values()), 'invalid scheduling counts')
        if opts.app_name == 'afterfall':
            check(scheduler['shortSlices'] > 0 and scheduler['handoffs'] > 0, 'no window scheduling observed')
    timings = [row.get('elapsedSeconds') for row in rows]
    if opts.prefer_main_thread or any(t is not None for t in timings):
        check(all(type(t) in (float, int) and 0 < t < opts.timeout+120 for t in timings)
              and all(x < y for x, y in zip(timings, timings[1:])), 'invalid sample times')
    frames = {n: cases.frame(opts, row) for n, row in zip(samples, rows)}
    check(all(im.size == size for im in frames.values()), 'unexpected drawable size')
    if blender:
        result = verify_blender(p, frames, log)
    elif opts.app_name == 'afterfall':
        result = verify_afterfall(opts, p, frames, log)
    else:
        result = verify_swarm(frames, samples)
    check(opts.profile_blocks == ('profile' in metadata) == ('blockProfile' in p), 'unexpected frame profiling')
    if opts.profile_blocks:
        from verify_cpu import check_frame_profile
        result.update(cases.unity_profile(opts, report))
        check_frame_profile(p, metadata['profile'], samples, timings)
    print(json.dumps(dict(test=opts.app_name, device=p['device'], elapsed=report['elapsedSeconds'],
                          draws=p['draws'], dispatches=p['dispatches'], submissions=p['submissions'],
                          firstSampleSeconds=timings[0], mainThreadScheduling=scheduler,
                          acceptedLibraries=p['acceptedLibraries'], swapchain=capture, **result), indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('app_name', choices=tuple(SAMPLES))
    parser.add_argument('--engine', type=Path, default=ROOT/'target/guest-engine/vectors')
    parser.add_argument('--backend', type=Path, default=ROOT/'target/multi-draw/release/reverse_molten.dll')
    for key in ('app', 'out'):
        parser.add_argument('--'+key, type=Path, required=True)
    parser.add_argument('--font', type=Path, action='append', default=[])
    parser.add_argument('--timeout', type=int, default=1200)
    parser.add_argument('--prefer-main-thread', action='store_true', help='prioritize the guest window thread')
    parser.add_argument('--profile-blocks', action='store_true', help='count ARM64 JIT samples for Unity')
    parser.add_argument('--parallel-workers', type=int, choices=range(1, 9), default=1)
    parser.add_argument('--import-defaults', type=Path, help='reopen Afterfall with saved settings')
    parser.add_argument('--restore', type=Path, help='import an Afterfall world in interactive mode')
    parser.add_argument('--save-world', action='store_true',
                        help='export the Afterfall save1 slot to world.cgsave on exit in interactive mode')
    parser.add_argument('--gpu', required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--interactive', action='store_true', help='open a visible window without scripted input')
    mode.add_argument('--verify-only', action='store_true')
    mode.add_argument('--child', action='store_true', help=argparse.SUPPRESS)
    opts = parser.parse_args()
    check(not opts.import_defaults or opts.app_name == 'afterfall', 'unexpected settings input')
    check(not (opts.restore or opts.save_world) or (opts.interactive and opts.app_name == 'afterfall'),
          'world snapshots require an interactive Afterfall session')
    blender = opts.app_name == 'blender'
    check(not opts.profile_blocks or not blender, 'profiling requires a Unity test')
    opts.test = {'blender': 'viewport', 'swarm': 'swarm-exit-bc', 'afterfall': 'afterfall-menu-bc'}[opts.app_name]
    bundle = cases.AFTERFALL_FILES if opts.app_name == 'afterfall' else cases.SWARM_FILES
    if blender:
        check(not opts.font and cases.digest(opts.app/'Contents/MacOS/Blender') == cases.BLENDER,
              'expected the pinned Blender application')
    else:
        check(opts.font and cases.bundle_digest(opts.app) == bundle,
              'expected the pinned Unity release and guest fonts')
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
        check(cases.bundle_digest(opts.app) == bundle, 'Unity release files changed')
    verify(opts, report, log)
    return 0


if __name__ == '__main__':
    sys.exit(main())
