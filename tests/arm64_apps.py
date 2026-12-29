"""Pinned macOS arm64 application probes for the public Congeal launcher."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import statistics
import subprocess
import sys

from PIL import Image, ImageChops

ROOT = Path(__file__).resolve().parents[1]
BLENDER = '528ef21adf0b02a03c1ded324b526e29a08cc31320e9073e39def6ecf04c1ef6'
BLENDER_LIBS = 'ca56a9795b7c838c07fee3a6b3478a784e3af83132e0280df16dd57e797938c1'
MODULES = """
math _opcode _typing _random _sha512 _bisect _heapq _json _struct _datetime binascii zlib _csv
_socket select array _posixsubprocess _bz2 _lzma _pickle _contextvars
""".split()
RENDERERS = {'workbench': ('BLENDER_WORKBENCH', 512), 'cycles': ('CYCLES', 256),
             'eevee': ('BLENDER_EEVEE_NEXT', 512), 'project': ('BLENDER_EEVEE_NEXT', 512),
             'edit-save': ('BLENDER_EEVEE_NEXT', 512)}
EEVEE = ('eevee', 'project', 'edit-save')


def guest_macos(opts):
    # The selected OS changes the Cycles source as well as its dialect.
    # Use the same guest configuration for the CPU control.
    if opts.test == 'cycles' and getattr(opts, 'cycles_comparison', False):
        return '14.0' if getattr(opts, 'msl', '3.0') == '3.1' else '13.0'
    return '13.0' if opts.test in EEVEE and not getattr(opts, 'gui_save', False) else '14.0'


def check(condition, failure):
    if not condition:
        raise ValueError(failure)


def digest(path):
    with path.open('rb') as binary:
        return hashlib.file_digest(binary, 'sha256').hexdigest()


def options(opts):
    return [sys.executable, '-I', '-B', '-u', str(ROOT/'congeal.py'), 'run',
            '--engine', str(opts.engine), '--backend', str(opts.backend),
            '--guest-macos', guest_macos(opts), '--gpu', opts.gpu, '--native-imports',
            '--high-qos', '--prefer-performance-cores', '--timeout', str(opts.timeout),
            '--report', str(opts.out/'report.json'), '--progress', '15',
            '--parallel-workers', str(getattr(opts, 'parallel_workers', 1)),
            *(['--shared-workers'] if getattr(opts, 'shared_workers', False) else []),
            *(['--python-worker-pool'] if getattr(opts, 'python_worker_pool', False) else [])]


def blender_options(opts):
    cmd = options(opts)
    if opts.test in ('workbench', *EEVEE):
        cmd.extend(['--experimental-family', '2002'])
    if opts.test in EEVEE:
        cmd.extend(['--guest-cpus', '2'])
    if opts.test == 'cycles':
        cmd.extend(['--guest-cpus', str(getattr(opts, 'cycles_threads', 1))])
    for mod in MODULES:
        cmd.extend(['--preload-module', f'Resources/4.5/python/lib/python3.11/lib-dynload/{mod}.cpython-311-darwin.so'])
    return cmd


def blender_command(opts, cmd, expr, inputs=(), *, script=None):
    check((expr is None) != (script is None), 'choose one Blender script or expression')
    code = ['--python', script] if script else ['--python-expr', expr]
    return [*cmd, str(opts.app), '--', '--background', '--factory-startup', '-noaudio',
            '--disable-autoexec', '--gpu-backend', 'metal', '--python-exit-code', '7',
            *inputs, *code]


def save_project(opts):
    cmd = blender_options(opts) + ['--export-data', '/tmp/box.blend', str(opts.out/'box.blend')]
    return blender_command(opts, cmd, """import bpy
cube=bpy.data.objects['Cube']
cube.name='TestBox'
cube.scale=(1.5,0.5,1)
cube['test_value']=273
bpy.context.scene.frame_set(11)
print('SAVING PROJECT',flush=True)
print(bpy.ops.wm.save_as_mainfile(filepath='/tmp/box.blend',compress=False,check_existing=False),flush=True)
cube.scale=(1,1,1)
del cube['test_value']
print('RELOADING PROJECT',flush=True)
print(bpy.ops.wm.open_mainfile(filepath='/tmp/box.blend',load_ui=False,use_scripts=False),flush=True)
box=bpy.data.objects['TestBox']
print('RECOVERED',tuple(box.scale),box['test_value'],bpy.context.scene.frame_current,flush=True)
""")


def blender(opts):
    renderer, dim = RENDERERS[opts.test]
    cmd = blender_options(opts) + ['--export-png', '/tmp/cube.png', str(opts.out/'cube.png')]
    inputs = []
    expr = 'import bpy\n'
    if opts.test == 'edit-save':
        cmd.extend(['--input', str(opts.out/'save'/'edited.blend')])
        inputs.append('/Inputs/edited.blend')
        expr += """import itertools
cube=bpy.data.objects['Cube']
coords=sorted(tuple(v.co) for v in cube.data.vertices)
expected=list(itertools.product((-2.,2.),repeat=3))
if len(coords)!=8 or any(abs(a-b)>1e-5 for x,y in zip(coords,expected) for a,b in zip(x,y)):
    raise ValueError('unexpected mesh vertices')
if tuple(cube.scale)!=(1.,1.,1.) or len(cube.data.polygons)!=6:
    raise ValueError('unexpected scale or topology')
print('REOPENED EDIT',tuple(cube.dimensions),tuple(cube.scale),flush=True)
"""
    if opts.test == 'project':
        cmd.extend(['--input', str(opts.out/'save'/'box.blend')])
        inputs.append('/Inputs/box.blend')
        expr += """box=bpy.data.objects['TestBox']
print('LOADED',tuple(box.scale),box['test_value'],bpy.context.scene.frame_current,flush=True)
"""
    expr += f"""
s=bpy.context.scene
print('SCENE', bpy.app.version, sorted(o.name for o in s.objects))
s.render.engine={renderer!r}
s.render.resolution_percentage=100
s.render.resolution_x={dim}
s.render.resolution_y={dim}
s.render.threads_mode='FIXED'
s.render.threads={getattr(opts, 'cycles_threads', 1)}
s.render.image_settings.file_format='PNG'
s.render.filepath='/tmp/cube.png'
s.render.use_stamp_date=False
s.render.use_stamp_time=False
s.render.use_stamp_render_time=False
"""
    if opts.test in EEVEE:
        expr += 's.eevee.taa_render_samples=4\n'
    if opts.test == 'cycles':
        samples = getattr(opts, 'cycles_samples', 4)
        expr += f"""s.cycles.samples={samples}
s.cycles.use_denoising=False
s.cycles.max_bounces=2
s.cycles.device='CPU'
"""
    expr += """print('START',s.render.engine,flush=True)
print(bpy.ops.render.render(write_still=True))
print('DONE',s.render.engine)"""
    return blender_command(opts, cmd, expr, inputs)


def process(opts, report, arm64, libraries):
    check(report['schema'] == 1 and report['backend'] == 'Vulkan' and not report['guestNetwork']
          and report['guestMacOS'] == guest_macos(opts) and len(report['processes']) == 1,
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


def cube_pixels(path, dim, renderer):
    with Image.open(path) as image:
        check(image.format == 'PNG' and image.size == (dim, dim) and image.mode == 'RGBA',
              'unexpected image format')
        image.load()
        check(image.getextrema()[3] == (255, 255), 'unexpected transparency')
        levels = []
        # The edited mesh extends beyond the factory cube on every side.
        coords = ((.03, .03), (.55, .26), (.22, .56), (.76, .49), (.50, .98)) if renderer == 'edit-save' else (
            (.03, .03), (.50, .38), (.40, .51), (.60, .51), (.50, .78))
        for x, y in coords:
            pixels = [image.getpixel((round(dim*x)+dx, round(dim*y)+dy))[:3]
                      for dy in range(-3, 4) for dx in range(-3, 4)]
            rgb = [statistics.mean(channel) for channel in zip(*pixels)]
            check(max(rgb) - min(rgb) < 10, 'unexpected cube tint')
            levels.append(round(statistics.mean(rgb), 2))
    sky, top, left, right, floor = levels
    check(35 <= sky <= 85 and abs(sky - floor) < 8 and top > sky + 45, 'missing cube or background')
    if renderer == 'workbench':
        check(left > right + 25 and right > sky + 8, 'unexpected Workbench lighting')
    else:
        check(right > left + 35 and top > left + 50 and left > 20, f'unexpected {renderer} lighting')
    return levels


def background_exit(opts, report):
    p = process(opts, report, BLENDER, BLENDER_LIBS)
    check(report['status'] == 'guest-exited' and report['exitCode'] == p['exitCode'] == 0
          and not p.get('stop') and p['errorBytes'] == 0 and p['preloadedModules'] == len(MODULES)
          and p['presents'] == p['pipelineFailures'] == p['versionFallbacks'] == 0,
          'incomplete or failed render')
    return p


def check_save(opts, report, log):
    p = background_exit(opts, report)
    check(p['submissions'] == p['draws'] == p['dispatches'] == 0, 'expected CPU file operations')
    path = opts.out/'box.blend'
    check(p['exportedData'] == dict(bytes=path.stat().st_size, sha256=digest(path))
          and path.read_bytes()[:12] == b'BLENDER-v405', 'missing or changed project')
    lines, offset = log.splitlines(), 0
    for marker in ('SAVING PROJECT', 'Info: Saved as "box.blend"', "{'FINISHED'}",
                   'RELOADING PROJECT', 'Read blend: "/tmp/box.blend"', "{'FINISHED'}",
                   'RECOVERED (1.5, 0.5, 1.0) 273 11', 'Blender quit'):
        offset = lines.index(marker, offset) + 1
    return p['exportedData']


def verify_blender(opts, report, log):
    renderer, dim = RENDERERS[opts.test]
    p = background_exit(opts, report)
    lines, offset = log.splitlines(), 0
    scene = ["SCENE (4, 5, 18) ['Camera', 'Cube', 'Light']"]
    if opts.test == 'edit-save':
        scene = ['Read blend: "/Inputs/edited.blend"', 'REOPENED EDIT (4.0, 4.0, 4.0) (1.0, 1.0, 1.0)', *scene]
    if opts.test == 'project':
        scene = ['Read blend: "/Inputs/box.blend"', 'LOADED (1.5, 0.5, 1.0) 273 11',
                 "SCENE (4, 5, 18) ['Camera', 'Light', 'TestBox']"]
    for marker in (*scene, 'START '+renderer,
                   "Saved: '/tmp/cube.png'", "{'FINISHED'}", 'DONE '+renderer, 'Blender quit'):
        offset = lines.index(marker, offset) + 1
    if opts.test in EEVEE:
        check(report['guestCPUs'] == 2 and 'Rendering 4 / 4 samples' in log and
              p['draws'] >= 24 and p['dispatches'] >= 75, 'incomplete EEVEE samples or lighting')
    if opts.test in ('workbench', *EEVEE):
        check(report.get('experimentalFamily') == 'Mac2Graphics' and
              p['mslRequests'] == p['acceptedLibraries'] > 0 and p['computePipelines'] > 0
              and p['submissions'] > 0 and p['draws'] > 0 and p['dispatches'] > 0
              and p['managedReadbackBytes'] >= dim*dim*4 and p['activeCommandBuffers'] == 0,
              'incomplete Metal workload')
    else:
        samples = getattr(opts, 'cycles_samples', 4)
        check('experimentalFamily' not in report and f'Sample {samples}/{samples}' in log
              and report['guestCPUs'] == getattr(opts, 'cycles_threads', 1)
              and p['submissions'] == p['draws'] == p['dispatches'] == p['mslRequests'] == 0,
              'wrong sample count or device for Cycles CPU control')
    path = opts.out/'cube.png'
    check(p['exportedPNG'] == dict(width=dim, height=dim, bytes=path.stat().st_size, sha256=digest(path)),
          'guest PNG missing or changed')
    if opts.test == 'edit-save':
        with Image.open(path) as im:
            check(im.info.get('File') == '/Inputs/edited.blend' and im.info.get('Frame') == '001',
                  'render metadata does not identify the edited mesh')
        return p, {'samplesRGBMean': cube_pixels(path, dim, opts.test)}
    if opts.test == 'project':
        with Image.open(path) as im:
            check(im.info.get('File') == '/Inputs/box.blend' and im.info.get('Frame') == '011',
                  'render metadata does not identify the saved project and frame')
            # The changed shape moves the dark face across the center and
            # exposes the lit face where the factory render has background.
            for x, y, lo, hi in ((260, 261, 32, 65), (334, 320, 85, 160)):
                region = im.crop((x-3, y-3, x+4, y+4))
                check(lo < statistics.mean(region.convert('L').getdata()) < hi, 'unexpected box silhouette')
    return p, {'samplesRGBMean': cube_pixels(path, dim, opts.test)}


GUI_MODULES = MODULES + '_md5 _sha1 _sha256 _sha3 _blake2 _scproxy'.split()
GUI_LIBS = '966786620abb3e71f5323ec466402a84f7f7de3861325cdb3153de7c73711ee4'


GUI_FRAMES = {'viewport': [2, 3, 5], 'edit': [3, 5, 8, 11, 14, 17, 18, 21, 24, 26]}
EDIT_KEYS = ('5:tab', '9:s', '12:2', '15:return', '19:tab')


def viewport(opts):
    cmd = options(opts)
    for mod in GUI_MODULES:
        cmd.extend(['--preload-module', f'Resources/4.5/python/lib/python3.11/lib-dynload/{mod}.cpython-311-darwin.so'])
    expr = 'import bpy; bpy.context.preferences.view.show_splash=False'
    if opts.test in ('edit', 'edit-save'):
        for key in EDIT_KEYS:
            cmd.extend(['--key-tap', key])
        # Only keyboard events edit geometry. In edit-save, save and
        # quit after observing the final object for several UI updates.
        finish = "" if opts.test == 'edit' else """
    if bpy.context.mode == 'OBJECT' and tuple(cube.dimensions) == (4,4,4):
        observe.stable = getattr(observe,'stable',0)+1
        if observe.stable == 6:
            print('SAVING EDITED MESH',flush=True)
            print(bpy.ops.wm.save_as_mainfile(filepath='/tmp/edited.blend',compress=False,check_existing=False),flush=True)
            print('QUIT REQUEST',flush=True)
            print(bpy.ops.wm.quit_blender(),flush=True)
            return None
"""
        expr += f"""
w = bpy.context.window_manager.windows[0]
w.cursor_warp(262, 255)
def observe():
    cube = bpy.data.objects['Cube']
    print('MODE', bpy.context.mode, tuple(cube.dimensions), tuple(cube.scale), flush=True)
{finish}    for area in w.screen.areas:
        area.tag_redraw()
    return 0.5
bpy.app.timers.register(observe, first_interval=1.0)
"""
    indices = GUI_FRAMES['edit' if opts.test == 'edit-save' else opts.test]
    capture = captures(opts, indices[-1], indices)
    if opts.test == 'edit-save':
        capture[:2] = ['--export-data', '/tmp/edited.blend', str(opts.out/'edited.blend')]
    return [*cmd, '--experimental-family', '2002', '--guest-cpus', '2',
            *capture, str(opts.app), '--',
            '--factory-startup', '-noaudio', '--disable-autoexec', '--gpu-backend', 'metal',
            '--window-geometry', '10', '10', '640', '480', '--python-expr', expr]


def frame(opts, row):
    path = opts.out/'frames'/f"frame-{row['present']:06d}.png"
    with Image.open(path) as im:
        check(im.format == 'PNG' and im.mode == 'RGBA' and im.size == (row['width'], row['height']),
              'invalid captured surface')
        check(hashlib.sha256(im.tobytes('raw', 'BGRA')).hexdigest() == row['sha256'],
              'capture no longer matches the guest drawable')
        return im.copy()


def verify_viewport(opts, report, log):
    saved = opts.test == 'edit-save'
    indices = GUI_FRAMES['edit' if saved else opts.test]
    p = process(opts, report, BLENDER, GUI_LIBS)
    if saved:
        check(report['status'] == 'guest-exited' and report['exitCode'] == p['exitCode'] == 0
              and 'presentLimit' not in p and p['presents'] >= indices[-1] and not p['activeCommandBuffers'],
              'expected a complete window session')
    else:
        check(report['status'] == 'frame-limit' and 'exitCode' not in report and 'exitCode' not in p
              and p['presentLimit'] == p['presents'] == indices[-1], 'missing viewport frame limit')
    check(not p.get('stop') and report['guestCPUs'] == 2 and report['experimentalFamily'] == 'Mac2Graphics'
          and p['preloadedModules'] == len(GUI_MODULES)
          and p['errorBytes'] == p['pipelineFailures'] == p['versionFallbacks'] == 0
          and p['mslRequests'] == p['acceptedLibraries'] >= 100 and p['draws'] > 200
          and p['dispatches'] > 7 and p['submissions'] > 0, 'incomplete viewport')
    rows = p['capturedFrames']
    check([row['present'] for row in rows] == indices, 'missing sampled frames')
    frames = {row['present']: frame(opts, row) for row in rows}
    check(all(im.size == (640, 480) and im.getextrema()[3] == (255, 255) for im in frames.values()),
          'unexpected viewport size or alpha')
    if saved or opts.test == 'edit':
        return p, check_mesh_edit(p, frames, log)
    im = frames[5]
    border = sum(r > 216 and g > 120 and g+15 < r and b < 160
                 for y in range(165, 273) for x in range(215, 320)
                 for r, g, b, _ in (im.getpixel((x, y)),))
    colors = len(set(im.getdata()))
    check(120 < border < 2000 and colors > 650, 'missing selected cube outline or UI detail')
    return p, dict(outlinePixels=border, colors=colors, unusedLayouts=p['unusedVertexLayouts'])


def check_saved_edit(opts, report, log):
    p, edit = verify_viewport(opts, report, log)
    path = opts.out/'edited.blend'
    check(p['exportedData'] == dict(bytes=path.stat().st_size, sha256=digest(path))
          and path.read_bytes()[:12] == b'BLENDER-v405', 'missing or changed edited project')
    lines, offset = log.splitlines(), 0
    for marker in ('MODE OBJECT (4.0, 4.0, 4.0) (1.0, 1.0, 1.0)', 'SAVING EDITED MESH',
                   'Info: Saved as "edited.blend"', "{'FINISHED'}", 'QUIT REQUEST', "{'FINISHED'}",
                   'Saved session recovery to "/tmp/quit.blend"', 'Blender quit'):
        offset = lines.index(marker, offset) + 1
    return dict(**p['exportedData'], **edit)


def check_mesh_edit(p, frames, log):
    check(p['keyEventsSent'] == len(EDIT_KEYS)*2 and p['keyEventsPending'] == 0, 'missing edit key events')
    offset = 0
    for message in ('MODE OBJECT (2.0, 2.0, 2.0) (1.0, 1.0, 1.0)', 'MODE EDIT_MESH',
                    'MODE OBJECT (4.0, 4.0, 4.0) (1.0, 1.0, 1.0)'):
        offset = log.index(message, offset) + len(message)

    def span(im):
        xs = [x for y in range(145, 309) for x in range(181, 344)
              for r, g, b, _ in (im.getpixel((x, y)),) if r > 225 and g > 110 and r > b+66]
        check(len(xs) > 200, 'missing selected mesh')
        return max(xs) - min(xs) + 1

    def selection_tool(im):
        return sum(b > 155 and b > r+20 for r, _, b, _ in im.crop((147, 25, 176, 47)).getdata())

    # The blue vertex-selection button is only present in Edit Mode.
    before, small, large, after = [frames[n] for n in (5, 8, 18, 26)]
    check([selection_tool(im) > 180 for im in (before, small, large, after)] ==
          [False, True, True, False], 'unexpected Edit Mode toolbar')
    widths = [span(im) for im in (before, small, large, after)]
    check(all(50 <= w <= 65 for w in widths[:2]) and all(105 <= w <= 125 for w in widths[2:]),
          'expected a doubled cube in the viewport')
    return dict(outlineWidths=widths, keyEvents=p['keyEventsSent'])


SWARM = 'fd1b6d5ea1f7edd711db7cced4fd40e0189fda0aefd0cc1750480518fac7176d'
SWARM_LIBS = '059eabf49f1e787eafe922a92e0f20f7afb2a8e3fe7ffb440d347233265dc752'
SWARM_FILES = 'ec65eda30a8b96e6a81ff93f5ec26882ca2f87f04d256f442f8c057da04ecc9b'
AFTERFALL = '8d2ef005870cf06672edca5d414ce0858fd8b1a2ddf21960d8bfdf52a57acc89'
AFTERFALL_LIBS = '79650b7fcc6287209fa62b601f50efe52c60e22d9059fb47cb855e402d667a43'
AFTERFALL_FILES = 'f0da7d43050894ed6ea0b101a6505433b90912c32b0f17329aaa36baca5c81d9'
KEY_FRAMES = [102, 105, 109, 110, 113, 114, 117, 119, 120]
MONO = ('libmonobdwgc-2.0.dylib', 'libmono-native.dylib', 'libMonoPosixHelper.dylib')


def bundle_digest(root):
    entries = {p.relative_to(root).as_posix(): digest(p) for p in root.rglob('*') if p.is_file()}
    return hashlib.sha256(json.dumps(entries, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def unity_options(opts):
    cmd = options(opts) + ['--guest-jit']
    if getattr(opts, 'unity_cpus', None) or getattr(opts, 'shared_workers', False):
        cmd.extend(['--guest-cpus', str(getattr(opts, 'unity_cpus', None) or opts.parallel_workers)])
    if getattr(opts, 'profile_blocks', False):
        cmd.append('--profile-blocks')
    if opts.test.endswith('-bc'):
        cmd.extend(['--experimental-family', '2002'])
    for lib in MONO:
        cmd.extend(['--preload-dylib', 'Frameworks/'+lib])
    for font in opts.font:
        cmd.extend(['--font', str(font)])
    return cmd


def player(opts):
    return [str(opts.app), '--', '-force-metal', '-screen-width', '960', '-screen-height', '540',
            '-screen-fullscreen', '0', '-logFile', '-']


def captures(opts, limit, indices):
    cmd = ['--stop-after-present', str(limit), '--capture-frames', str(opts.out/'frames')]
    for n in indices:
        cmd.extend(['--capture-at', str(n)])
    return cmd


def swarm(opts):
    cmd = unity_options(opts)
    for key in ('106-108:space', '110-112:2', '114-116:space'):
        cmd.extend(['--key-tap', key])
    return cmd + captures(opts, KEY_FRAMES[-1], KEY_FRAMES) + player(opts)


def unity_profile(opts, report):
    for folder in (ROOT/'tests', ROOT/'pebble-lab/darwin'):
        if str(folder) not in sys.path:
            sys.path.insert(0, str(folder))
    from verify_cpu import check_placement, check_profile
    from runner import CXX, Program
    program = Program.open(opts.app)
    image = program.image(program.entry)
    libraries = program.libraries(program.entry, image, libcxx=CXX,
                                  dylibs=['Frameworks/'+lib for lib in MONO])
    proc, = report['processes']
    check_placement(report)
    check_profile(proc, [image, *(lib.image for lib in libraries)])
    profile = proc['blockProfile']
    check(profile['dropped'] == 0 and 0 < profile['jitSamples'] <= profile['unmapped'],
          'incomplete Unity JIT samples')
    return dict(samples=profile['samples'], jitSamples=profile['jitSamples'],
                outsideImagesAndJit=profile['unmapped']-profile['jitSamples'])


def unity_process(opts, report, log):
    after = opts.test.startswith('afterfall')
    p = process(opts, report, AFTERFALL if after else SWARM, AFTERFALL_LIBS if after else SWARM_LIBS)
    check(p.get('preloadedDylibs') == len(MONO) and p['guestJitMaps'] > 0 and p['guestJitFlushes'] > 1000
          and not p.get('stop') and not p['errorBytes'] and not p['pipelineFailures'] and not p['versionFallbacks']
          and p['mslRequests'] == p['acceptedLibraries'] >= 8 and p['draws'] > 200 and p['submissions'] > 0
          and p['presents'] > 0 and p['gpuTimedBatches'] > 0 and p['gpuNanoseconds'] > 0,
          'incomplete Unity Metal workload')
    for message in ('Forcing GfxDevice: Metal', 'Initializing Metal device caps: '+p['device'],
                    '- Loaded All Assemblies', 'Initialize engine version: '+('6000.3.28f1' if after else '6000.3.9f1')):
        check(message in log, 'missing Unity initialization marker')
    check('Failed to store screen shot' not in log and 'Unable to load font face' not in log,
          'guest screenshot or font failure')
    if opts.test.endswith('-bc'):
        check(report.get('experimentalFamily') == 'Mac2Graphics'
              and p.get('bcTextureAllocations', {}).get('134', 0) >= 2 and p['bcPaddedBlits'] >= 3
              and 'decompressing texture' not in log, 'missing direct BC3 texture path')
    if not after:
        check('[SwarmECS] deterministic twin-world probe: PASS' in log,
              'missing deterministic simulation result')
    return p


def limited_frames(opts, report, p, count, indices):
    check(report['status'] == 'frame-limit' and 'exitCode' not in report and 'exitCode' not in p
          and p['presentLimit'] == p['presents'] == count, 'missing presentation boundary')
    rows = p['capturedFrames']
    check([row['present'] for row in rows] == indices, 'missing sampled frames')
    frames = {row['present']: frame(opts, row) for row in rows}
    check(all(im.size == (960, 540) for im in frames.values()), 'unexpected drawable size')
    return frames


def swarm_title(im):
    count = sum(b > 196 and g > 169 and r < 118
                for r, g, b in im.convert('RGB').crop((28, 27, 365, 51)).getdata())
    check(1000 < count < 3600, 'missing rendered lab heading')
    return count


def verify_swarm(opts, report, log):
    p = unity_process(opts, report, log)
    frames = limited_frames(opts, report, p, KEY_FRAMES[-1], KEY_FRAMES)
    check(p['keyEventsSent'] == 6 and p['keyEventsPending'] == 0, 'missing input events')
    title = swarm_title(frames[105])
    # Use state changes, avoiding exact hashes of counters, timing text or live agents.
    def active(n, x):
        r, g, b, _ = frames[n].getpixel((x, 98))
        return g > r+40 and b > 100

    def caption(n):
        return sum(min(pixel[:3]) > 194 for pixel in frames[n].crop((30, 455, 105, 481)).getdata())

    def movement(first, last):
        area = (558, 98, 740, 217)
        a, b = (frames[n].crop(area).convert('RGB') for n in (first, last))
        return sum(max(pixel) > 20 for pixel in ImageChops.difference(a, b).getdata())

    check(active(105, 34) and not active(105, 112) and not active(113, 34) and active(113, 112),
          'Overview to Navigation did not switch')
    check(caption(109) > caption(105)+20 and abs(caption(109)-caption(113)) < 10
          and abs(caption(119)-caption(105)) < 10, 'pause and resume labels did not change')
    # Never straddle the tab switch at 110 or the resume event at 114.
    delta = [movement(a, b) for a, b in ((102, 105), (109, 110), (113, 114), (117, 119))]
    check(delta[0] > 500 and delta[1:3] == [0, 0] and delta[3] > 500, 'unexpected agent motion')
    return p, dict(titlePixels=title, changedAgentPixels=delta, keyEvents=p['keyEventsSent'])


def swarm_exit(opts):
    return [*unity_options(opts), '--export-png', '/tmp/swarm.png', str(opts.out/'swarm.png'),
            '--capture-frames', str(opts.out/'frames'), '--capture-last', '4', *player(opts),
            '-swarmCapturePath', '/tmp/swarm.png', '-swarmCaptureView', 'Overview']


def verify_swarm_exit(opts, report, log):
    p = unity_process(opts, report, log)
    check(report['status'] == 'guest-exited' and report['exitCode'] == p['exitCode'] == 0
          and p['synchronizedTextures'] > 0 and p['managedTextureReadbackBytes'] >= 960*540*4
          and p['activeCommandBuffers'] == 0, 'missing screenshot readback or normal exit')
    offset = 0
    for msg in ('Capture view configured: Overview', 'Player capture written: /tmp/swarm.png',
                'Player capture completed.'):
        offset = log.index('[SwarmECS] '+msg, offset) + len(msg)
    path = opts.out/'swarm.png'
    check(p['exportedPNG'] == dict(width=960, height=540, bytes=path.stat().st_size, sha256=digest(path)),
          'guest PNG missing or changed')
    with Image.open(path) as im:
        check(im.mode == 'RGB' and im.size == (960, 540) and im.format == 'PNG', 'invalid Unity screenshot')
        title = swarm_title(im)
        pixels = im.tobytes()
    rows = p['capturedFrames']
    check([row['present'] for row in rows] == list(range(p['presents']-3, p['presents']+1)),
          'missing final presentations')
    matched = [row['present'] for row in rows if frame(opts, row).convert('RGB').tobytes() == pixels]
    check(matched, 'guest screenshot does not match a presented drawable')
    result = dict(titlePixels=title, screenshotMatches=matched)
    if opts.test.endswith('-bc'):
        result.update(bcTextures=p['bcTextureAllocations'], paddedBlits=p['bcPaddedBlits'],
                      peakStagingBytes=p['peakTextureStagingBytes'])
    return p, result


TOUR_MENU = ('01_main_menu', '01b_new_game', '01c_load_game', '01d_settings', '01e_controls')
TOUR_PLAY = ('02_start_camp', '02b_midday', '03_inventory_crafting', '04_build_menu',
             '05_placement_ghost', '06_infected')
TOUR_END = ('07_strategic_view', '07b_strategic_unexplored', '09_furnace_window', '08_base_built',
            '10_workshop_window', '11_settlement_strategic', '12_power_outage', '13_colonist_at_work',
            '14_colony_panel', '15_crops', '16_shelter', '17_breach', '18_two_colonists',
            '19_pump_outpost', '20_power_shedding', '21_night_at_base', '22_death_screen',
            '23_belongings_beacon', '24_pause_menu', '25_f3_overlay', '26_after_reload')
TOUR_GAME = ('afterfall-play-bc', 'afterfall-tour-bc')
TOUR_WORLD = ('afterfall-camp', *TOUR_GAME)


def tour_images(opts):
    if opts.test in TOUR_GAME:
        return TOUR_MENU + TOUR_PLAY + (TOUR_END if opts.test == 'afterfall-tour-bc' else ())
    return TOUR_MENU + (TOUR_PLAY[:1] if opts.test == 'afterfall-camp' else ())


def afterfall(opts):
    cmd = unity_options(opts)
    if opts.test in TOUR_WORLD:
        cmd.extend(['--relaxed-debug-groups', '--texture-handles', '4096', '--buffer-handles', '8192'])
    output = '--export-png' if opts.test == 'afterfall-tour-bc' else '--stop-after-png'
    for name in tour_images(opts):
        cmd.extend([output, f'/tmp/Tour/{name}.png', str(opts.out/(name+'.png'))])
    return [*cmd, '--capture-frames', str(opts.out/'frames'), '--capture-last', '8', *player(opts),
            '-afterfall-tour', '/tmp/Tour', '-afterfall-tour-patience',
            '8' if opts.test in TOUR_GAME else '4']


def verify_afterfall(opts, report, log):
    p = unity_process(opts, report, log)
    names = tour_images(opts)
    complete = opts.test == 'afterfall-tour-bc'
    if complete:
        check(report['status'] == 'guest-exited' and report['exitCode'] == p['exitCode'] == 0
              and 'stop' not in report and p['gpuTimedBatches'] == p['submissions']
              and 'pngLimit' not in p and 'presentLimit' not in p and not p['activeCommandBuffers'],
              'expected normal Unity shutdown')
    else:
        check(report['status'] == 'png-limit' and 'exitCode' not in report and 'exitCode' not in p
              and p['pngLimit'] == p['presents'], 'missing guest PNG boundary')
    check(p['synchronizedTextures'] >= len(names) and p['managedTextureReadbackBytes'] >= len(names)*960*540*4,
          'missing GPU readback')
    check('[Tour] AFTERFALL tour' in log and '[Tour] FAIL' not in log, 'incomplete tour')
    # The game prints each marker two frames after requesting its screenshot.
    # The last image can be closed and presented before its marker is logged.
    offset = 0
    for name in names if complete else names[:-1]:
        marker = '[Tour] Captured ' + name
        offset = log.index(marker, offset) + len(marker)
    images = []
    artifacts = p['exportedPNGs' if complete else 'capturedPNGs']
    for name, meta in zip(names, artifacts, strict=True):
        path = opts.out/(name+'.png')
        check(meta == dict(width=960, height=540, bytes=path.stat().st_size, sha256=digest(path)),
              'missing or changed tour image')
        with Image.open(path) as im:
            check(im.size == (960, 540) and im.format == 'PNG' and im.mode == 'RGB', 'unexpected Unity image')
            images.append(im.copy())
    check(len(set(hashlib.sha256(im.tobytes()).digest() for im in images)) == len(names),
          'duplicate tour images')

    def bright(n, rect):
        return sum(max(px) > 164 for px in images[n].crop(rect).getdata())

    # Heading, difficulty settings, empty save list, settings page and help text.
    highlights = [bright(0, (340, 132, 606, 188)), bright(1, (290, 192, 670, 350)),
                  bright(2, (290, 232, 670, 308)), bright(3, (110, 310, 881, 490)),
                  bright(4, (75, 48, 350, 177))]
    check(all(n > minimum for n, minimum in zip(highlights, (1500, 1000, 180, 2500, 1600)))
          and bright(2, (110, 310, 881, 490)) < 50 and bright(4, (110, 310, 881, 490)) < 50,
          'missing expected tour controls')
    rows = p['capturedFrames']
    check([row['present'] for row in rows] == list(range(p['presents']-7, p['presents']+1)),
          'missing end of tour presentations')
    pixels = images[-1].tobytes()
    matched = [row['present'] for row in rows if frame(opts, row).convert('RGB').tobytes() == pixels]
    check(matched, 'last screenshot did not match the completed drawables')
    result = dict(menuHighlights=highlights, screenshotMatches=matched)
    if opts.test in TOUR_WORLD:
        check('[Tour] New game ready' in log and '[Tour] NavMesh ready: True' in log
              and p['draws'] >= 10000 and p['acceptedLibraries'] >= 70, 'incomplete camp load')
        # Life bars, selected quick slot and clock overlay around a detailed landscape.
        camp = len(TOUR_MENU)
        hud = [bright(camp, rect) for rect in ((10, 440, 155, 495), (333, 497, 624, 534), (735, 10, 953, 56))]
        colors = len(set(images[camp].crop((240, 110, 702, 415)).getdata()))
        check(hud[0] >= 3000 and hud[1] >= 170 and hud[2] >= 100 and colors >= 10000,
              'missing camp world or HUD')
        result.update(hudHighlights=hud, worldColors=colors,
                      unmatchedPops=p['unmatchedDebugPops'], unclosedGroups=p['unclosedDebugGroups'])
    if opts.test in TOUR_GAME:
        check(p['bcTextureAllocations'].get('130', 0) >= 2 and p['draws'] >= 80000,
              'missing gameplay or BC1 texture path')
        for previous, event, following in (
                ('02b_midday', 'Harvest branch pile: wood 0 -> 2', '03_inventory_crafting'),
                ('04_build_menu', 'Placement preview for foundation: has position True, valid True',
                 '05_placement_ghost')):
            check(log.index('[Tour] Captured '+previous) < log.index('[Tour] '+event)
                  < log.index('[Tour] Captured '+following), 'unexpected gameplay transition')

        def count(name, rect, predicate):
            return sum(predicate(*px) for px in images[names.index(name)].crop(rect).getdata())

        def gold(red, green, blue):
            return red > 148 and red > green+15 and green > blue*1.45 and green > 97

        def green_text(red, green, blue):
            return green > 135 and green > red+28 and green > blue+30

        # Craft button and readiness, placement buttons, translucent foundation
        # and placement status. The infected scene should be back in the world.
        craft = count('03_inventory_crafting', (389, 330, 879, 352), gold)
        ready = count('03_inventory_crafting', (389, 287, 482, 326), green_text)
        buttons = count('04_build_menu', (800, 112, 862, 455), gold)
        ghost = count('05_placement_ghost', (305, 192, 638, 329),
                      lambda r, g, b: g > 175 and g > r+20 and b > 130 and g > b+16)
        valid = count('05_placement_ghost', (350, 450, 600, 468), green_text)
        last = names.index('06_infected')
        check(craft >= 500 and ready >= 60 and buttons >= 500 and ghost >= 120 and valid >= 140
              and bright(last, (10, 440, 155, 495)) >= 3000
              and len(set(images[last].crop((240, 110, 702, 415)).getdata())) >= 10000,
              'missing crafting, construction, placement preview or gameplay HUD')
        result.update(craftButton=craft, craftReady=ready, placeButtons=buttons, preview=ghost,
                      validPlacement=valid, bcTextures=p['bcTextureAllocations'], paddedBlits=p['bcPaddedBlits'])
    if complete:
        result.update(check_tour_end(log, p, names))
    return p, result


def check_tour_end(log, p, names):
    events = [s[7:] for s in log.splitlines() if s.startswith('[Tour] ')]
    check([s[9:] for s in events if s.startswith('Captured ')] == list(names),
          'unexpected checkpoint sequence')
    check(not any(s.startswith('FAIL') for s in events)
          and [s for s in events if s.startswith('Errors logged:')] == ['Errors logged: 0'],
          'guest tour assertion failed')
    checkpoints = ('The workshop connected itself to the generator', 'Generator switched off: workshop MissingPower',
                   'Generator back on: workshop Working', 'The colonist hauled the planks and nails',
                   'The colonist harvested the ripe bed', 'The barricade seals the doorway',
                   'Killed the infected with a stone axe', 'Machining gears unlocked Water Works',
                   'The pump irrigates', 'Cutting the cable isolates the lamp',
                   'Surplus generator power charged the battery',
                   'Generator off at night: the battery runs', 'The survivor died', 'Respawn: You wake up',
                   'Recovered the belongings:',
                   'The pause menu pauses the simulation', 'Closing the pause menu resumes the simulation',
                   'Save and reload: OK', 'Captured 26_after_reload',
                   "The tour left the player's save folder untouched", 'Errors logged: 0')
    pending = iter(events)
    for label in checkpoints:
        check(any(line.startswith(label) for line in pending), 'missing tour result '+label)
    saved = next(line for line in events if line.startswith('Save and reload: OK'))
    state = re.fullmatch(r'Save and reload: OK \(structures ([1-9]\d*)/\1, colonists recruited 2, '
                         r'crop planted True, workshop recipe kept True, power link kept True, '
                         r'battery charge kept True\)', saved)
    check(state is not None and p.get('guestHardLinks', 0) > 0, 'incomplete save replacement or reload')
    return dict(tourImages=len(names), reloadedStructures=int(state[1]), colonists=2, hardLinks=p['guestHardLinks'])


def run_or_load(opts, launch):
    path = opts.out/'launcher.log'
    if not opts.verify_only:
        with path.open('xb') as stream:
            subprocess.run(launch(opts), stdout=stream, stderr=subprocess.STDOUT,
                           timeout=opts.timeout+120, check=True)
    return (json.loads((opts.out/'report.json').read_text(encoding='utf-8')),
            path.read_text(encoding='utf-8'))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('test', choices=(*RENDERERS, *GUI_FRAMES, 'swarm', 'swarm-exit', 'swarm-exit-bc',
                                          'afterfall', *TOUR_WORLD))
    for key in ('app', 'engine', 'backend', 'out'):
        parser.add_argument('--'+key, type=Path, required=True)
    parser.add_argument('--font', type=Path, action='append', default=[])
    parser.add_argument('--timeout', type=int, default=600)
    parser.add_argument('--gpu', required=True)
    parser.add_argument('--verify-only', action='store_true')
    parser.add_argument('--profile-blocks', action='store_true', help='count ARM64 JIT samples for Unity')
    parser.add_argument('--parallel-workers', type=int, choices=range(1, 9), default=1)
    parser.add_argument('--shared-workers', action='store_true')
    parser.add_argument('--python-worker-pool', action='store_true')
    parser.add_argument('--unity-cpus', type=int, choices=range(1, 9),
                        help='hold Unity CPU discovery constant across scheduler modes')
    parser.add_argument('--cycles-threads', type=int, choices=range(1, 9), default=1)
    parser.add_argument('--cycles-samples', type=int, choices=(4, 8, 16, 32, 64, 128), default=4)
    opts = parser.parse_args()
    unity = {'swarm': (SWARM_FILES, swarm, verify_swarm),
             'swarm-exit': (SWARM_FILES, swarm_exit, verify_swarm_exit),
             'swarm-exit-bc': (SWARM_FILES, swarm_exit, verify_swarm_exit),
             'afterfall': (AFTERFALL_FILES, afterfall, verify_afterfall),
             'afterfall-camp': (AFTERFALL_FILES, afterfall, verify_afterfall),
             'afterfall-play-bc': (AFTERFALL_FILES, afterfall, verify_afterfall),
             'afterfall-tour-bc': (AFTERFALL_FILES, afterfall, verify_afterfall)}
    check(not opts.unity_cpus or opts.test in unity, '--unity-cpus requires a Unity test')
    check(not opts.profile_blocks or opts.test in unity, 'profiling requires a Unity test')
    check(not opts.python_worker_pool or opts.shared_workers, 'Python pool needs shared workers')
    check(not opts.shared_workers or ((opts.test == 'cycles' or opts.test in unity)
                                     and opts.parallel_workers > 1 and not opts.profile_blocks),
          'shared CPU control requires Cycles or Unity and at least two untraced workers')
    check((opts.cycles_threads, opts.cycles_samples) == (1, 4) or opts.test == 'cycles',
          'thread and sample overrides require Cycles')
    if opts.test in unity:
        manifest, launch, verify = unity[opts.test]
        check(bundle_digest(opts.app) == manifest, 'unexpected Unity release files')
        check(not opts.test.startswith('swarm') or opts.font, 'supply guest fonts')
    else:
        check(not opts.font, 'unexpected font mount')
        check(digest(opts.app/'Contents/MacOS/Blender') == BLENDER, 'expected Blender 4.5.18 arm64')
        launch = viewport if opts.test in GUI_FRAMES else blender
    if not opts.verify_only:
        opts.out.mkdir(parents=True, exist_ok=False)
    if opts.test in ('project', 'edit-save'):
        save = argparse.Namespace(**vars(opts))
        save_edited = save.gui_save = opts.test == 'edit-save'
        save_launch, verify_save = (viewport, check_saved_edit) if save_edited else (save_project, check_save)
        save.out = opts.out/'save'
        if not opts.verify_only:
            save.out.mkdir()
        saved, messages = run_or_load(save, save_launch)
        meta = verify_save(save, saved, messages)
    report, log = run_or_load(opts, launch)
    if opts.test in unity:
        check(bundle_digest(opts.app) == manifest, 'Unity release files changed')
        p, result = verify(opts, report, log)
        cpus = opts.unity_cpus or (opts.parallel_workers if opts.shared_workers else 1)
        check(report['guestCPUs'] == cpus, 'unexpected CPU count reported to Unity')
        if not opts.shared_workers and opts.parallel_workers == 1:
            check('parallel' not in p, 'expected cooperative Unity scheduler')
        if opts.shared_workers:
            stats = p.get('parallel', {})
            check(stats.get('workers') == opts.parallel_workers and
                  stats.get('jitRounds', 0) > 0 and stats['jitRounds'] == stats['sharedRounds'] and
                  stats['sharedSlices'] >= 2 * stats['jitRounds'] and stats['maxConcurrentEngines'] > 1 and
                  stats['overlapSeconds'] > 0 and stats['replayedSlices'] == 0,
                  'no verified shared Unity JIT execution')
            check(stats['nativeRounds'] == (0 if opts.python_worker_pool else stats['jitRounds']),
                  'unexpected Unity worker pool')
            result['parallel'] = stats
        if opts.profile_blocks:
            result.update(unity_profile(opts, report))
    elif opts.test in GUI_FRAMES:
        p, result = verify_viewport(opts, report, log)
    else:
        p, result = verify_blender(opts, report, log)
        if opts.test == 'cycles':
            workers = (p.get('parallel') or {}).get('workers', 1)
            check(workers == opts.parallel_workers, 'wrong parallel worker count')
            with Image.open(opts.out/'cube.png') as im:
                result.update(samples=opts.cycles_samples, threads=report['guestCPUs'], workers=workers,
                              rgbaSha256=hashlib.sha256(im.tobytes()).hexdigest())
            if workers > 1:
                result['parallel'] = p['parallel']
                check(opts.shared_workers == ('sharedRounds' in p['parallel']), 'wrong worker mode')
                if opts.shared_workers:
                    check(p['parallel']['sharedSlices'] > 0, 'shared workers never ran')
                    if opts.python_worker_pool:
                        check(not p['parallel'].get('nativeRounds'), 'expected Python pool')
    if opts.test in ('project', 'edit-save'):
        check(meta == verify_save(save, saved, messages), 'input project changed during render')
        check(saved['nativeImportsSha256'] == report['nativeImportsSha256'], 'import bridge changed')
        result.update(projectBytes=meta['bytes'], saveSeconds=saved['elapsedSeconds'])
        if save_edited:
            result.update(outlineWidths=meta['outlineWidths'], keyEvents=meta['keyEvents'],
                          viewportPresents=saved['processes'][0]['presents'])
    print(json.dumps(dict(test=opts.test, device=p['device'], submissions=p['submissions'],
                          draws=p['draws'], dispatches=p['dispatches'], presents=p['presents'],
                          elapsed=report['elapsedSeconds'], timedBatches=p['gpuTimedBatches'],
                          gpuMilliseconds=p['gpuNanoseconds']/1e6, **result), indent=2))


if __name__ == '__main__':
    main()
