"""Pinned macOS arm64 application probes for the public Congeal launcher."""
import argparse
import hashlib
import json
from pathlib import Path
import statistics
import subprocess
import sys

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
BLENDER = '528ef21adf0b02a03c1ded324b526e29a08cc31320e9073e39def6ecf04c1ef6'
BLENDER_LIBS = 'ca56a9795b7c838c07fee3a6b3478a784e3af83132e0280df16dd57e797938c1'
MODULES = """
math _opcode _typing _random _sha512 _bisect _heapq _json _struct _datetime binascii zlib _csv
_socket select array _posixsubprocess _bz2 _lzma _pickle _contextvars
""".split()
RENDERERS = {'workbench': ('BLENDER_WORKBENCH', 512), 'cycles': ('CYCLES', 256)}


def check(condition, failure):
    if not condition:
        raise ValueError(failure)


def digest(path):
    with path.open('rb') as binary:
        return hashlib.file_digest(binary, 'sha256').hexdigest()


def options(opts):
    return [sys.executable, '-I', '-B', '-u', str(ROOT/'congeal.py'), 'run',
            '--engine', str(opts.engine), '--backend', str(opts.backend),
            '--guest-macos', '14.0', '--gpu', opts.gpu, '--native-imports',
            '--high-qos', '--prefer-performance-cores', '--timeout', str(opts.timeout),
            '--report', str(opts.out/'report.json'), '--progress', '15']


def blender(opts):
    renderer, dim = RENDERERS[opts.test]
    cmd = options(opts)
    if opts.test == 'workbench':
        cmd.extend(['--experimental-family', '2002'])
    for mod in MODULES:
        cmd.extend(['--preload-module', f'Resources/4.5/python/lib/python3.11/lib-dynload/{mod}.cpython-311-darwin.so'])
    expr = f"""import bpy
s=bpy.context.scene
print('SCENE', bpy.app.version, sorted(o.name for o in s.objects))
s.render.engine={renderer!r}
s.render.resolution_percentage=100
s.render.resolution_x={dim}
s.render.resolution_y={dim}
s.render.threads_mode='FIXED'
s.render.threads=1
s.render.image_settings.file_format='PNG'
s.render.filepath='/tmp/cube.png'
s.render.use_stamp_date=False
s.render.use_stamp_time=False
s.render.use_stamp_render_time=False
"""
    if opts.test == 'cycles':
        expr += """s.cycles.samples=4
s.cycles.use_denoising=False
s.cycles.max_bounces=2
s.cycles.device='CPU'
"""
    expr += """print('START',s.render.engine,flush=True)
print(bpy.ops.render.render(write_still=True))
print('DONE',s.render.engine)"""
    return [*cmd, '--export-png', '/tmp/cube.png', str(opts.out/'cube.png'), str(opts.app), '--',
            '--background', '--factory-startup', '-noaudio', '--disable-autoexec',
            '--gpu-backend', 'metal', '--python-exit-code', '7', '--python-expr', expr]


def process(opts, report, arm64, libraries):
    check(report['schema'] == 1 and report['backend'] == 'Vulkan' and not report['guestNetwork']
          and report['guestMacOS'] == '14.0' and len(report['processes']) == 1,
          'unexpected launcher profile')
    check(report['backendSha256'] == digest(opts.backend) and
          report['engineSha256'] == digest(opts.engine/'unicorn.dll'), 'different host binaries')
    p, = report['processes']
    check(p['architecture'] == 'arm64' and p['arm64Sha256'] == arm64 and p['nativeImports']
          and p['enteredMain'] and p['initialized'] == p['initializers'] + p['libraryInitializers']
          and p['linkedLibraries'] == len(p['linkedSha256'])
          and hashlib.sha256(''.join(sorted(p['linkedSha256'])).encode()).hexdigest() == libraries,
          'unexpected guest, initialization or libraries')
    check(opts.gpu.casefold() in p['device'].casefold(), 'device mismatch')
    return p


def cube_pixels(path, dim, gpu):
    with Image.open(path) as image:
        check(image.format == 'PNG' and image.size == (dim, dim) and image.mode == 'RGBA',
              'unexpected image format')
        image.load()
        check(image.getextrema()[3] == (255, 255), 'unexpected transparency')
        levels = []
        for x, y in ((.03, .03), (.50, .38), (.40, .51), (.60, .51), (.50, .78)):
            pixels = [image.getpixel((round(dim*x)+dx, round(dim*y)+dy))[:3]
                      for dy in range(-3, 4) for dx in range(-3, 4)]
            rgb = [statistics.mean(channel) for channel in zip(*pixels)]
            check(max(rgb) - min(rgb) < 10, 'unexpected cube tint')
            levels.append(round(statistics.mean(rgb), 2))
    sky, top, left, right, floor = levels
    check(35 <= sky <= 85 and abs(sky - floor) < 8 and top > sky + 45, 'missing cube or background')
    if gpu:
        check(left > right + 25 and right > sky + 8, 'unexpected Workbench lighting')
    else:
        check(right > left + 35 and top > left + 50, 'unexpected Cycles lighting')
    return levels


def verify_blender(opts, report, log):
    renderer, dim = RENDERERS[opts.test]
    p = process(opts, report, BLENDER, BLENDER_LIBS)
    check(report['status'] == 'guest-exited' and report['exitCode'] == p['exitCode'] == 0
          and not p.get('stop') and p['errorBytes'] == 0 and p['preloadedModules'] == len(MODULES)
          and p['presents'] == p['pipelineFailures'] == p['versionFallbacks'] == 0,
          'incomplete or failed render')
    lines, offset = log.splitlines(), 0
    for marker in ("SCENE (4, 5, 18) ['Camera', 'Cube', 'Light']", 'START '+renderer,
                   "Saved: '/tmp/cube.png'", "{'FINISHED'}", 'DONE '+renderer, 'Blender quit'):
        offset = lines.index(marker, offset) + 1
    gpu = opts.test == 'workbench'
    if gpu:
        check(report.get('experimentalFamily') == 'Mac2Graphics' and
              p['mslRequests'] == p['acceptedLibraries'] > 0 and p['computePipelines'] > 0
              and p['submissions'] > 0 and p['draws'] > 0 and p['dispatches'] > 0
              and p['managedReadbackBytes'] >= dim*dim*4 and p['activeCommandBuffers'] == 0,
              'incomplete Metal workload')
    else:
        check('experimentalFamily' not in report and 'Sample 4/4' in log
              and p['submissions'] == p['draws'] == p['dispatches'] == p['mslRequests'] == 0,
              'expected four-sample CPU control')
    path = opts.out/'cube.png'
    check(p['exportedPNG'] == dict(width=dim, height=dim, bytes=path.stat().st_size, sha256=digest(path)),
          'guest PNG missing or changed')
    return p, {'samplesRGBMean': cube_pixels(path, dim, gpu)}


GUI_MODULES = MODULES + '_md5 _sha1 _sha256 _sha3 _blake2 _scproxy'.split()
GUI_LIBS = '966786620abb3e71f5323ec466402a84f7f7de3861325cdb3153de7c73711ee4'


def viewport(opts):
    cmd = options(opts)
    for mod in GUI_MODULES:
        cmd.extend(['--preload-module', f'Resources/4.5/python/lib/python3.11/lib-dynload/{mod}.cpython-311-darwin.so'])
    return [*cmd, '--experimental-family', '2002', '--guest-cpus', '2',
            '--stop-after-present', '5', '--capture-frames', str(opts.out/'frames'),
            '--capture-at', '2', '--capture-at', '3', '--capture-at', '5', str(opts.app), '--',
            '--factory-startup', '-noaudio', '--disable-autoexec', '--gpu-backend', 'metal',
            '--window-geometry', '10', '10', '640', '480', '--python-expr',
            'import bpy; bpy.context.preferences.view.show_splash=False']


def frame(opts, row):
    path = opts.out/'frames'/f"frame-{row['present']:06d}.png"
    with Image.open(path) as im:
        check(im.format == 'PNG' and im.mode == 'RGBA' and im.size == (row['width'], row['height']),
              'invalid captured surface')
        check(hashlib.sha256(im.tobytes('raw', 'BGRA')).hexdigest() == row['sha256'],
              'capture no longer matches the guest drawable')
        return im.copy()


def verify_viewport(opts, report):
    p = process(opts, report, BLENDER, GUI_LIBS)
    check(report['status'] == 'frame-limit' and 'exitCode' not in report and 'exitCode' not in p
          and not p.get('stop') and report['guestCPUs'] == 2 and report['experimentalFamily'] == 'Mac2Graphics'
          and p['preloadedModules'] == len(GUI_MODULES) and p['presentLimit'] == p['presents'] == 5
          and p['errorBytes'] == p['pipelineFailures'] == p['versionFallbacks'] == 0
          and p['mslRequests'] == p['acceptedLibraries'] >= 100 and p['draws'] > 200
          and p['dispatches'] > 7 and p['submissions'] > 0, 'incomplete viewport')
    rows = p['capturedFrames']
    check([row['present'] for row in rows] == [2, 3, 5], 'missing sampled frames')
    frames = [frame(opts, row) for row in rows]
    im = frames[-1]
    check(im.size == (640, 480) and im.getextrema()[3] == (255, 255), 'unexpected viewport size or alpha')
    border = sum(r > 216 and g > 120 and g+15 < r and b < 160
                 for y in range(165, 273) for x in range(215, 320)
                 for r, g, b, _ in (im.getpixel((x, y)),))
    colors = len(set(im.getdata()))
    check(120 < border < 2000 and colors > 650, 'missing selected cube outline or UI detail')
    return p, dict(outlinePixels=border, colors=colors, unusedLayouts=p['unusedVertexLayouts'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('test', choices=(*RENDERERS, 'viewport'))
    for key in ('app', 'engine', 'backend', 'out'):
        parser.add_argument('--'+key, type=Path, required=True)
    parser.add_argument('--timeout', type=int, default=600)
    parser.add_argument('--gpu', required=True)
    parser.add_argument('--verify-only', action='store_true')
    opts = parser.parse_args()
    check(digest(opts.app/'Contents/MacOS/Blender') == BLENDER, 'expected Blender 4.5.18 arm64')
    log = opts.out/'launcher.log'
    cmd = viewport(opts) if opts.test == 'viewport' else blender(opts)
    if not opts.verify_only:
        opts.out.mkdir(parents=True, exist_ok=False)
        with log.open('xb') as stream:
            subprocess.run(cmd, stdout=stream, stderr=subprocess.STDOUT,
                           timeout=opts.timeout+120, check=True)
    report = json.loads((opts.out/'report.json').read_text(encoding='utf-8'))
    if opts.test == 'viewport':
        p, result = verify_viewport(opts, report)
    else:
        p, result = verify_blender(opts, report, log.read_text(encoding='utf-8'))
    print(json.dumps(dict(test=opts.test, device=p['device'], submissions=p['submissions'],
                          draws=p['draws'], dispatches=p['dispatches'], presents=p['presents'],
                          elapsed=report['elapsedSeconds'], timedBatches=p['gpuTimedBatches'],
                          gpuMilliseconds=p['gpuNanoseconds']/1e6, **result), indent=2))


if __name__ == '__main__':
    main()
