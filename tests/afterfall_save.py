"""Save a new Afterfall world through the normal UI and reopen it in a new process."""
import argparse
import json
import plistlib
from pathlib import Path
import sys
import time
from unittest.mock import patch

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/'tests'), str(ROOT/'pebble-lab/darwin')]
import arm64_apps as cases
from arm64_apps import check
import guest_save
import guest_defaults
import runner
from pointer_apps import AFTERFALL_SLOT, afterfall_options, pointer
from guest_window import post
from window import (Window, WM_LBUTTONDOWN, WM_LBUTTONUP, WM_MOUSEMOVE,
                    WM_KEYDOWN, WM_KEYUP, WM_CLOSE)


def click(win, point, step):
    if step in (0, 2, 4):
        pointer(win, *point, (WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_LBUTTONUP)[step//2])


def red_bar(frame):
    return sum(r > 140 and r > 2*g and g < 100 for r, g, b in frame.crop((14, 444, 154, 456)).getdata())


def paused(frame):
    return sum(90 < r < 145 and 65 < g < 112 and b < 70
               for r, g, b in frame.crop((353, 132, 444, 145)).getdata()) >= 800


def command(opts):
    cmd = cases.unity_options(opts)
    cmd.extend(afterfall_options(opts.out, opts.restore, save=True))
    cmd.extend(['--swapchain', '--prefer-main-thread'])
    return [*cmd, *cases.player(opts)]


def exercise(opts):
    meta = {}
    start = time.monotonic()

    class Play(Window):
        def __init__(self, vm, visible, *, vulkan):
            check(vulkan and visible, 'expected a live swapchain')
            super().__init__(vm, False, vulkan=True)
            self.base = self.world = self.pause = None

        def observe(self, row, raw):
            if raw is None:
                return
            n = row['presented'] - self.base
            self.capture(row, raw)
            im = Image.frombytes('RGB', (960, 540), raw, 'raw', 'BGRX')
            bar, dialog = red_bar(im), paused(im)
            print('sample', n, 'health', bar, 'paused', dialog, flush=True)
            if self.world is None and n >= 12 and bar > 650 and not dialog:
                self.world = meta['world'] = n
            elif self.world and self.pause is None and n > self.world+6 and dialog:
                self.pause = meta['pause'] = n

        def present_gpu(self, device, texture):
            info = super().present_gpu(device, texture)
            check(not self.preview_visible(), 'window became visible')
            frame = info['frame']
            vm = self.vm
            if self.base is None:
                if not any(b'UnloadTime:' in s for s in (vm.stdout, vm.stderr)):
                    return info
                self.base = meta['offset'] = frame
                check(vm.encoder.on_present is None, 'unexpected capture callback')
                self.capture = runner.frame_capture(opts.out/'frames', range(frame+1, frame+200), meta,
                                                    started=start)
                vm.encoder.on_present = self.observe
            n = frame-self.base
            sample = n == 2
            if self.world is None:
                click(self, (480, 223 if opts.restore else 238), n-3)
                if not opts.restore:
                    click(self, (351, 332), n-11)
                sample |= n in (10, 18) or n > (10 if opts.restore else 18) and n % 2 == 0
                check(n <= 100, 'world did not appear')
            elif self.pause is None:
                step = n-self.world
                if step == 4:
                    post(self, WM_KEYDOWN, 27, 1)
                if step == 6:
                    post(self, WM_KEYUP, 27, 0xc0000001)
                sample = step in (3, 7, 9, 11, 13)
                check(step <= 15, 'pause dialog did not open')
            else:
                step = n-self.pause
                click(self, (480, 295), step-2)
                sample = step in (1, 5, 10, 18)
                if step >= 26:
                    print('quit timeout', flush=True)
                    post(self, WM_CLOSE)
            if sample:
                vm.extension.drawable_preview.selected.add(frame)
            return info

    cmd = command(opts)
    try:
        with patch('window.Window', Play):
            return runner.main(cmd[cmd.index('run'):])
    finally:
        with (opts.out/'samples.json').open('x', encoding='utf8') as f:
            json.dump(meta, f, indent=2)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--engine', type=Path, default=ROOT/'target/guest-engine/vectors')
    parser.add_argument('--backend', type=Path, default=ROOT/'target/multi-draw/release/reverse_molten.dll')
    for key in ('app', 'out'):
        parser.add_argument('--'+key, type=Path, required=True)
    parser.add_argument('--font', type=Path, action='append', default=[], required=True)
    parser.add_argument('--timeout', type=int, default=2700)
    parser.add_argument('--gpu', required=True)
    parser.add_argument('--restore', type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--verify-only', action='store_true')
    mode.add_argument('--child', action='store_true', help=argparse.SUPPRESS)
    opts = parser.parse_args()
    opts.test = 'afterfall-save-bc'
    check(cases.bundle_digest(opts.app) == cases.AFTERFALL_FILES, 'expected the pinned Afterfall player')
    if opts.child:
        return exercise(opts)
    if not opts.verify_only:
        opts.out.mkdir(parents=True, exist_ok=False)
    report, log = cases.run_or_load(opts, lambda _: [
        sys.executable, '-I', '-B', '-u', str(Path(__file__).resolve()), *sys.argv[1:], '--child'])
    check(cases.bundle_digest(opts.app) == cases.AFTERFALL_FILES, 'bundle changed')
    verify(opts, report, log)


def world_save(path, identity):
    key, content, meta = guest_save.read(path, identity)
    check(key.endswith('/Saves/'+AFTERFALL_SLOT), 'unexpected save location')
    env = json.loads(bytes(content).decode('utf-8-sig'))
    check(env['format'] == 'afterfall-save' and env['schema'] == env['payload']['SchemaVersion'] == 1
          and len(env['checksum']) == 64 and len(bytes.fromhex(env['checksum'])) == 32,
          'invalid game save envelope')
    header, world = env['payload']['Header'], env['payload']['World']
    check(header['Seed'] == world['Seed'] and header['Slot'] == 'save1' and header['Day'] >= 1
          and header['Difficulty'] == 'Survival' and world['Metrics']['Saves'] >= 1
          and len(world['Nodes']) > 0 and len(world['Structures']) > 0, 'incomplete survival save')
    return meta, world


def placement(items):
    mapping = {item['Id']: (item['DefId'], item['Position']) for item in items}
    check(len(mapping) == len(items), 'duplicate object in world')
    return mapping


def verify_continuation(previous, world):
    check(world['Seed'] == previous['Seed'] and world['ElapsedSeconds'] > previous['ElapsedSeconds']
          and world['Metrics']['Saves'] == previous['Metrics']['Saves']+1
          and world['Player']['WorldSpawn'] == previous['Player']['WorldSpawn']
          and world['Player']['Inventory'] == previous['Player']['Inventory'], 'player or world changed')
    for name in ('Nodes', 'Structures'):
        check(placement(world[name]) == placement(previous[name]), 'placement changed in '+name)


def verify(opts, report, log):
    p = cases.unity_process(opts, report, log)
    check(report['status'] == 'guest-exited' and p['exitCode'] == report['exitCode'] == 0
          and not p.get('closedBy') and p['acceptedLibraries'] >= 70 and p['draws'] >= 10000
          and p['activeCommandBuffers'] == 0 and 'quit timeout' not in log
          and p['mainThreadScheduling']['shortSlices'] and '[Tour]' not in log, 'expected normal game and exit')
    info = plistlib.loads((opts.app/'Contents/Info.plist').read_bytes())
    identity = guest_defaults.application(cases.AFTERFALL, info)
    exported, world = world_save(opts.out/'world.cgsave', identity)
    check(exported == p['exportedSave'], 'different exported save')
    if opts.restore:
        imported, previous = world_save(opts.restore, identity)
        check(imported == p['importedSave'] and imported['sha256'] != exported['sha256'],
              'save was not loaded and rewritten')
        verify_continuation(previous, world)
    else:
        check('importedSave' not in p and world['Metrics']['Saves'] == 1, 'expected a new world')
    meta = json.loads((opts.out/'samples.json').read_text(encoding='utf8'))
    base, camp, pause = meta['offset'], meta['world'], meta['pause']
    rows = meta['capturedFrames']
    samples = [row['present']-base for row in rows]
    win = p['swapchain']
    check(0 < base < win['frames'] == p['presents'] and 12 <= camp <= 100
          and pause-camp in (7, 9, 11, 13) and samples == sorted(set(samples))
          and win['readbacks'] == len(rows) and win['pointerEvents'] == (6 if opts.restore else 9)
          and win['keyEvents'] == 2 and win['modifierEvents'] == win['unhandledEvents'] == 0,
          'unexpected presentations or input counts')
    frames = {n: cases.frame(opts, row).convert('RGB') for n, row in zip(samples, rows)}
    check(all(f.size == (960, 540) for f in frames.values()), 'unexpected image size')
    check(red_bar(frames[2]) < 40 and not paused(frames[2]), 'expected main menu')
    top = frames[2].crop((398, 215, 562, 231))
    gold = sum(r > 88 and r > g and g > b+20 for r, g, b in top.getdata())
    text = sum(min(pixel) > 145 for pixel in top.getdata())
    if opts.restore:
        check(gold > 1800 and text > 200, 'expected Continue above New Game')
    else:
        check(gold < 350 and not text, 'unexpected Continue on a fresh launch')
        check(sum(r > 145 and g > 110 and b < 140 for r, g, b in
                  frames[10].crop((298, 202, 367, 215)).getdata()) > 220, 'new game option missing')
    landscape = frames[camp+3]
    check(red_bar(frames[camp]) > 650 and red_bar(landscape) > 650 and not paused(landscape)
          and len(set(landscape.crop((240, 110, 702, 415)).getdata())) > 10000
          and paused(frames[pause]) and paused(frames[pause+1]), 'missing world or pause dialog')
    times = {n: row['elapsedSeconds'] for n, row in zip(samples, rows)}
    stamps = list(times.values())
    check(all(0 < x < y for x, y in zip(stamps, stamps[1:]))
          and stamps[-1] <= report['elapsedSeconds'] + 1, 'invalid capture times')
    print(json.dumps(dict(elapsed=report['elapsedSeconds'], menu=times[2], world=times[camp],
                          presents=p['presents'], draws=p['draws'],
                          acceptedLibraries=p['acceptedLibraries'], input=win['pointerEvents']+win['keyEvents'],
                          restored=bool(opts.restore), saveBytes=exported['bytes'], saves=world['Metrics']['Saves'],
                          structures=len(world['Structures']), nodes=len(world['Nodes'])), indent=2))


if __name__ == '__main__':
    sys.exit(main())
