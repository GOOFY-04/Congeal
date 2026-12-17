"""Verify an original ARM64 AppKit loop through the public command line."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT/'target/guest-compute/ViewGuest'


def check(value, why):
    if not value:
        raise ValueError(why)


def run(opts):
    command = [sys.executable, '-I', '-B', ROOT/'congeal.py', 'run', '--quiet', '--no-libcxx',
               '--gpu', opts.gpu, '--timeout', '60']
    if opts.engine:
        command += ['--engine', opts.engine.resolve()]
    if opts.backend:
        command += ['--backend', opts.backend.resolve()]
    if opts.native_imports:
        command += ['--native-imports']
    digest = hashlib.sha256(DEMO.read_bytes()).hexdigest()
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        for mode, count, expect in (('a', 0, 'AppKitEventLoop'), ('p', 1, 'ValueError'),
                                    ('n', 1, 'ValueError'), ('a', 1, None), ('b', 2, None), ('a', 3, None),
                                    ('m', 1, None), ('m', 2, None), ('m', 3, None)):
            report, frame = root/f'{mode}{count}.json', root/f'{mode}{count}.png'
            flags = ['--mtk-frames', str(count)] if count else []
            result = subprocess.run([*command, '--report', report, '--frame', frame, *flags, DEMO, '--', mode],
                                    cwd=ROOT, env=dict(os.environ, RM_METAL_BIN='disabled'), timeout=80,
                                    capture_output=True)
            check(report.exists(), 'missing app report')
            data = json.loads(report.read_bytes())
            process, = data['processes']
            stop = data.get('stop', {})
            detail = f"{mode}/{count} {result.returncode} {stop.get('kind')} {stop.get('operation')} " \
                     f"{stop.get('lastSelector')} {stop.get('line')}"
            check(process.get('enteredMain') and data['guestNetwork'] is False and data['backend'] == 'Vulkan'
                  and process['nativeImports'] == opts.native_imports and not process['mslRequests'],
                  'wrong guest or launcher ' + detail)
            if expect:
                check(result.returncode == 125 and data['status'] == 'blocked' and stop['kind'] == expect
                      and not frame.exists() and not process['presents'], 'unexpected failure mode ' + detail)
                check(not count or stop['operation'] == 'mtk_frames.draw', 'wrong frame failure ' + detail)
                continue
            check(result.returncode == 0 and data['status'] == 'frame-limit' and 'exitCode' not in data
                  and 'exitCode' not in process and 'stop' not in data, 'MTKView launch failed ' + detail)
            width, pixel, rgba = (48, 80, (255, 64, 0, 255)) if count == 1 else (64, 81, (137, 188, 225, 255))
            check(process['viewCapture'] == dict(frames=count, sizeCallbacks=min(count, 2), mainCallbacks=0,
                  width=width, height=32, pixelFormat=pixel), 'incorrect resize or presentation')
            check(process['submissions'] == process['presents'] == count and not process['pipelineFailures']
                  and not process['activeCommandBuffers'], 'incorrect frame work')
            if mode == 'm':
                check(process['liveTextures'] == (3 if count < 3 else 1), 'view textures outlived the resize')
            with Image.open(frame) as saved:
                check(saved.mode == 'RGBA' and saved.size == (width, 32)
                      and hashlib.sha256(saved.tobytes('raw', 'BGRA')).hexdigest() == process['frameSha256']
                      and all(abs(v-expected) <= 1 for pair, expected in zip(saved.getextrema(), rgba)
                              for v in pair), 'unexpected framebuffer contents')
            print('PASS', mode, count, 'presentations', width, 'x 32', 'format', pixel)
    check(hashlib.sha256(DEMO.read_bytes()).hexdigest() == digest, 'guest executable changed')
    print('PASS default stop, paused view and missing presentation')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--engine', type=Path)
    parser.add_argument('--backend', type=Path)
    parser.add_argument('--gpu', default='')
    parser.add_argument('--native-imports', action='store_true')
    run(parser.parse_args())
