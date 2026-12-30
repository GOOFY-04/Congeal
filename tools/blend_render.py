"""Private single-frame Cycles renders from explicitly selected Blender projects."""
import hashlib

from app_archive import check
from bundle import guest_inputs


MSL31 = '35da61b5d12b94a08313f3cb6de1cf15749e513325f26fc82b96fee18de5b466'
MODULES = """
math _opcode _typing _random _sha512 _bisect _heapq _json _struct _datetime binascii zlib _csv
_socket select array _posixsubprocess _bz2 _lzma _pickle _contextvars
_md5 _sha1 _sha256 _sha3 _blake2 _scproxy
""".split()


def modules(app):
    flags = []
    for mod in MODULES:
        path = 'Resources/4.5/python/lib/python3.11/lib-dynload/'+mod+'.cpython-311-darwin.so'
        if (app/'Contents'/path).is_file():
            flags += ['--preload-module', path]
    return flags


# User text is passed to Blender after its argument separator. No interpolation
# of filenames in Python code. Avoid evaluating the factory scene on open errors.
RENDER = """import bpy, sys
name=sys.argv[sys.argv.index('--')+1]
if bpy.ops.wm.open_mainfile(filepath=name, load_ui=False, use_scripts=False) != {'FINISHED'}:
    raise RuntimeError('open failed')
if bpy.data.filepath != name or not bpy.data.is_saved:
    raise RuntimeError('project unavailable')
s=bpy.context.scene
if not s.camera:
    raise RuntimeError('camera required')
r=s.render
r.engine='CYCLES'
r.threads_mode='FIXED'
r.threads=4
r.use_compositing=False
r.use_sequencer=False
r.use_multiview=False
r.use_border=False
r.use_stamp=False
w,h=r.resolution_x,r.resolution_y
factor=min(r.resolution_percentage/100,1920/max(w,h),1080/min(w,h))
r.resolution_percentage=100
r.resolution_x=max(4,round(w*factor))
r.resolution_y=max(4,round(h*factor))
r.image_settings.file_format='PNG'
r.image_settings.color_mode='RGBA'
r.image_settings.color_depth='8'
r.filepath='/tmp/render.png'
s.cycles.samples=int(sys.argv[sys.argv.index('--')+2])
s.cycles.use_adaptive_sampling=False
s.cycles.use_denoising=False
s.cycles.max_bounces=3
s.cycles.time_limit=0
prefs=bpy.context.preferences.addons['cycles'].preferences
prefs.compute_device_type='METAL'
prefs.refresh_devices()
for d in prefs.devices:
    d.use=(d.type=='METAL')
if [d.type for d in prefs.devices if d.use] != ['METAL']:
    raise RuntimeError('one Metal device required')
s.cycles.device='GPU'
if bpy.ops.render.render(write_still=True) != {'FINISHED'}:
    raise RuntimeError('render failed')
"""


def arguments(app, entry, project, output, store, samples):
    check(samples in (4, 16, 64) and project.suffix.lower() == '.blend', 'invalid-project')
    try:
        inputs = guest_inputs([project])
    except (OSError, ValueError) as error:
        raise ValueError('invalid-project') from error
    guest, project = next(iter(inputs.items()))
    check(12 <= project.stat().st_size <= 512 << 20, 'invalid-project')
    with project.open('rb') as stream:
        header = stream.read(12)
    check(header.startswith((b'BLENDER', b'\x1f\x8b', b'\x28\xb5\x2f\xfd')), 'invalid-project')
    # Exact MSL 3.1 is opt-in by installing the pinned local artifact. An
    # invalid manifest must fail rather than silently compiling another shader.
    manifest = store/'cycles-3.1/manifest.json'
    pinned = manifest.exists()
    compiler = ['--metal-manifest', str(manifest), '--manifest-sha256', MSL31] if pinned else ['--msl23']
    return ['--entry', entry, '--guest-macos', '14.0' if pinned else '13.0', '--guest-cpus', '4',
            '--experimental-family', '5001', '--experimental-unified-metal', *compiler,
            '--guest-env', 'CYCLES_METAL_ADAPTIVE_COMPILE=1',
            '--guest-env', 'CYCLES_METAL_SPECIALIZATION_LEVEL=0', *modules(app),
            '--input', str(project), '--export-png', '/tmp/render.png', str(output),
            str(app), '--', '--background', '--factory-startup', '-noaudio',
            '--disable-autoexec', '--gpu-backend', 'metal', '--python-exit-code', '7',
            '--python-expr', RENDER, '--', guest, str(samples)]


def verified(data, output):
    p = next(iter(data.get('processes', [])), {})
    png = p.get('exportedPNG', {})
    width, height = png.get('width', 0), png.get('height', 0)
    if not (data.get('backend') == 'Vulkan' and data.get('status') == 'guest-exited'
            and data.get('exitCode') == p.get('exitCode') == 0
            and data.get('experimentalFamily') == 'Metal3Compute'
            and not p.get('stop') and p.get('pipelineFailures') == 0
            and p.get('dispatches', 0) > 0 and p.get('computePipelines', 0) > 0
            and p.get('submissions', 0) > 0 and p.get('directInvocations', 0) > 0
            and 0 < min(width, height) <= 1080 and max(width, height) <= 1920
            and output.is_file() and png.get('bytes') == output.stat().st_size):
        return False
    with output.open('rb') as stream:
        return png.get('sha256') == hashlib.file_digest(stream, 'sha256').hexdigest()
