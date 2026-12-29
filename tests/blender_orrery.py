"""Build, reopen and light a small mechanical orrery in the macOS ARM64 Blender release."""
import argparse
import json
from pathlib import Path
import statistics
import sys

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
import arm64_apps as apps
from arm64_apps import check, digest

SCRIPT = apps.ROOT/'examples/orrery.py'
RENDER = """import bpy
s=bpy.context.scene
print('ORRERY RENDER',s['congeal_example'],len(s.objects),s.render.engine,s.eevee.taa_render_samples,flush=True)
print(bpy.ops.render.render(write_still=True),flush=True)
print('ORRERY DONE',flush=True)
"""


def save(opts):
    cmd = apps.blender_options(opts) + ['--input', str(SCRIPT),
           '--export-data', '/tmp/orrery.blend', str(opts.out/'orrery.blend')]
    return apps.blender_command(opts, cmd, None, script='/Inputs/orrery.py')


def render(opts):
    cmd = apps.blender_options(opts) + ['--input', str(opts.out.parent/'save'/'orrery.blend'),
           '--export-png', '/tmp/orrery.png', str(opts.out/'orrery.png')]
    return apps.blender_command(opts, cmd, RENDER, ['/Inputs/orrery.blend'])


def verify_image(path, meta):
    check(meta == dict(width=960, height=640, bytes=path.stat().st_size, sha256=digest(path)),
          'missing or changed guest PNG')
    with Image.open(path) as im:
        check(im.format == 'PNG' and im.size == (960, 640) and im.mode == 'RGBA'
              and im.info.get('File') == '/Inputs/orrery.blend' and im.info.get('Frame') == '001'
              and im.getextrema()[3] == (255, 255), 'unexpected image format or scene')
        # Average small interior patches so sample noise is not a pass criterion.
        regions = {
            'sky': (45, 45, (11, 21, 30)), 'floor': (50, 530, (85, 111, 131)),
            'planet': (414, 283, (48, 142, 142)), 'red moon': (712, 403, (195, 95, 70)),
            'white moon': (240, 259, (209, 204, 195)), 'gold moon': (684, 173, (170, 154, 117)),
            'top': (480, 76, (168, 151, 114)), 'ring': (381, 354, (132, 96, 54)),
            'foot': (483, 600, (8, 21, 31)),
        }
        result = {}
        for name, (x, y, expected) in regions.items():
            pixels = [im.getpixel((xx, yy))[:3] for yy in range(y-3, y+4) for xx in range(x-3, x+4)]
            rgb = tuple(round(statistics.mean(c)) for c in zip(*pixels))
            check(max(abs(a-b) for a, b in zip(rgb, expected)) < 28, f'unexpected {name} shading')
            result[name] = rgb
    return result


def stage(opts, task, markers):
    stage_opts = argparse.Namespace(**vars(opts))
    stage_opts.out = opts.out/task.__name__
    if not opts.verify_only:
        stage_opts.out.mkdir()
    report, log = apps.run_or_load(stage_opts, task)
    p = apps.background_exit(stage_opts, report)
    check(report.get('experimentalFamily') == 'Mac2Graphics' and report['guestCPUs'] == 2,
          'unexpected Blender profile')
    offset = 0
    for marker in (*markers, 'Blender quit'):
        pos = log.find(marker, offset)
        check(pos >= 0, f'missing Blender output {marker!r}')
        offset = pos+len(marker)
    return report, p


def create_project(opts):
    check(digest(opts.app/'Contents/MacOS/Blender') == apps.BLENDER, 'expected Blender 4.5.18 ARM64')
    if not opts.verify_only:
        opts.out.mkdir(parents=True, exist_ok=False)
    saved, first = stage(opts, save, ('ORRERY CREATED 81 36659', 'Info: Saved as "orrery.blend"', "{'FINISHED'}"))
    project = opts.out/'save'/'orrery.blend'
    with project.open('rb') as f:
        check(f.read(12) == b'BLENDER-v405', 'not a Blender 4.5 project')
    meta = dict(bytes=project.stat().st_size, sha256=digest(project))
    check(first['exportedData'] == meta and first['draws'] == first['dispatches'] == 0,
          'project export mismatch')
    return saved, first, project, meta


def verify(opts):
    saved, first, project, meta = create_project(opts)
    report, p = stage(opts, render, ('Read blend: "/Inputs/orrery.blend"',
                                   'ORRERY RENDER Orrery 81 BLENDER_EEVEE_NEXT 64',
                                   'Rendering 64 / 64 samples', "Saved: '/tmp/orrery.png'",
                                   "{'FINISHED'}", 'ORRERY DONE'))
    check(digest(project) == meta['sha256'] and saved['nativeImportsSha256'] == report['nativeImportsSha256']
          and first['device'] == p['device'], 'project, bridge or device changed')
    check(p['mslRequests'] == p['acceptedLibraries'] > 0 and p['computePipelines'] > 0
          and p['submissions'] > 0 and p['draws'] > 1000 and p['dispatches'] > 300
          and p['managedReadbackBytes'] >= 960*640*4 and p['activeCommandBuffers'] == 0,
          'incomplete EEVEE Metal workload')
    samples = verify_image(opts.out/'render'/'orrery.png', p['exportedPNG'])
    return dict(device=p['device'], project=meta, output=p['exportedPNG'], saveSeconds=saved['elapsedSeconds'],
                renderSeconds=report['elapsedSeconds'], gpuMilliseconds=p['gpuNanoseconds']/1e6,
                submissions=p['submissions'], draws=p['draws'], dispatches=p['dispatches'],
                libraries=p['acceptedLibraries'], rgb=samples)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ('app', 'engine', 'backend', 'out'):
        parser.add_argument('--'+key, type=Path, required=True)
    parser.add_argument('--timeout', type=int, default=900)
    parser.add_argument('--gpu', required=True)
    parser.add_argument('--verify-only', action='store_true')
    parser.set_defaults(test='eevee')
    print(json.dumps(verify(parser.parse_args()), indent=2))


if __name__ == '__main__':
    main()
