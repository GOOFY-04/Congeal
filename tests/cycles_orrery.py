"""Create a Blender project and compare Cycles Metal 3 with four ARM64 CPU workers."""
import hashlib
import json
from pathlib import Path
import re
import sys
from types import SimpleNamespace

from PIL import Image, ImageChops

sys.path.insert(0, str(Path(__file__).resolve().parent))
import arm64_apps as arm
import blender_orrery as orrery
import cycles_metal as cycles
from arm64_apps import check, digest


RENDER = """import bpy
s=bpy.context.scene
print('ORRERY CYCLES',s['congeal_example'],len(s.objects),flush=True)
s.render.engine='CYCLES'
s.render.threads_mode='FIXED'
s.render.threads=4
s.cycles.samples=16
s.cycles.use_adaptive_sampling=False
s.cycles.use_denoising=False
s.cycles.max_bounces=3
s.cycles.seed=0
{device}
print('DEVICE',s.cycles.device,flush=True)
print('CONFIG',s.cycles.samples,s.cycles.max_bounces,s.cycles.seed,s.render.threads,
      s.cycles.use_adaptive_sampling,s.cycles.use_denoising,flush=True)
print(bpy.ops.render.render(write_still=True),flush=True)
print('DONE CYCLES',flush=True)
"""


def render(opts):
    project = opts.out.parent/'save'/'orrery.blend'
    flags = arm.blender_options(opts) + ['--input', str(project),
            '--export-png', '/tmp/orrery.png', str(opts.out/'orrery.png')]
    expr = RENDER.format(device="s.cycles.device='CPU'" if opts.cpu else cycles.GPU)
    cmd = arm.blender_command(opts, flags, expr, ['/Inputs/orrery.blend'])
    return cmd if opts.cpu else cycles.metal_options(opts, cmd)


def stage(opts, cpu, project, meta, saved, first):
    name = 'cpu' if cpu else 'metal'
    sub = SimpleNamespace(**vars(opts), test='cycles', cycles_comparison=True, cycles_threads=4,
                          cpu=cpu, parallel_workers=4 if cpu else 1, shared_workers=cpu)
    sub.out = opts.out/name
    if not opts.verify_only:
        sub.out.mkdir()
    check(digest(project) == meta['sha256'], 'project changed before launch')
    report, log = arm.run_or_load(sub, render)
    p = arm.background_exit(sub, report)
    check(report['guestCPUs'] == 4 and first['device'] == p['device'] and
          report['nativeImportsSha256'] == saved['nativeImportsSha256'] and
          digest(project) == meta['sha256'], 'project, device, bridge or guest CPU count changed')
    offset = 0
    for text in ('Read blend: "/Inputs/orrery.blend"', 'ORRERY CYCLES Orrery 81',
                 'DEVICE CPU' if cpu else "ACTIVE ['METAL'] GPU\nDEVICE GPU",
                 'CONFIG 16 3 0 4 False False', 'Sample 16/16', 'ViewLayer | Finished',
                 "Saved: '/tmp/orrery.png'", "{'FINISHED'}", 'DONE CYCLES', 'Blender quit'):
        offset = log.index(text, offset)+len(text)
    duration = re.findall(r'Time:(?:(\d+):)?(\d+):([0-9.]+).*ViewLayer \| Sample 16/16', log)
    check(len(duration) == 1, 'missing or duplicate final render time')
    h, m, s = duration[0]
    result = dict(seconds=report['elapsedSeconds'], renderSeconds=round(3600*int(h or 0)+60*int(m)+float(s), 3))
    if cpu:
        stats = p['parallel']
        check(p['draws'] == p['submissions'] == p['dispatches'] == p['mslRequests'] == 0
              and 'experimentalFamily' not in report and stats['workers'] == 4 and
              stats['nativeRounds'] == stats['sharedRounds'] > 0 and stats['sharedSlices'] >= 4
              and stats['maxConcurrentEngines'] >= 2 and stats['overlapSeconds'] > 0
              and not stats['sharedFallbacks'] and not stats['replayedSlices'],
              'expected concurrent CPU-only render without replay or fallback')
        result.update({k: stats[k] for k in ('nativeRounds', 'sharedSlices', 'sharedFallbacks',
                                            'maxConcurrentEngines', 'overlapSeconds', 'replayedSlices')})
    else:
        cycles.verify_device(sub, report)
        check(p['dispatches'] >= 100 and p['directInvocations'] >= 960*640*16 and
              p['gpuTimedBatches'] == p['backendBatches'] and p['peakBufferBytes'] > 1 << 30,
              'incomplete Cycles device work')
        result.update({k: p[k] for k in ('gpuNanoseconds', 'submissions', 'dispatches',
                                          'computePipelines', 'directInvocations', 'peakBufferBytes')})
        result['manifestSha256'] = report['metalManifestSha256']
    path = sub.out/'orrery.png'
    result['regions'] = orrery.verify_image(path, p['exportedPNG'])
    with Image.open(path) as image:
        result['rgbaSha256'] = hashlib.sha256(image.tobytes()).hexdigest()
    print('PASS', name, result['renderSeconds'], 's to last sample', flush=True)
    return result


def main():
    opts = cycles.arguments(__doc__)
    check(opts.metal_manifest, 'supply the pinned Cycles Metal manifest for this workload')
    save_opts = SimpleNamespace(**vars(opts), test='eevee')
    saved, first, project, meta = orrery.create_project(save_opts)
    helper = opts.backend.with_name('congeal-stage.exe')
    helper_path = opts.out/'helper.sha256'
    if not opts.verify_only:
        helper_path.write_text(digest(helper), encoding='ascii')
    check(helper_path.read_text(encoding='ascii') == digest(helper), 'different stage helper')
    result = dict(schema=1, project=meta, saveSeconds=saved['elapsedSeconds'])
    for mode in ('metal', 'cpu'):
        result[mode] = stage(opts, mode == 'cpu', project, meta, saved, first)
    result['rgb'] = cycles.compare(opts.out/'cpu/orrery.png', opts.out/'metal/orrery.png', (960, 640))
    with Image.open(opts.out/'cpu/orrery.png') as a, Image.open(opts.out/'metal/orrery.png') as b:
        channels = ImageChops.difference(a, b).split()
        largest = ImageChops.lighter(ImageChops.lighter(*channels[:2]), channels[2])
        histogram = largest.histogram()
        result['pixels'] = dict(total=sum(histogram), equal=histogram[0],
                                overTwo=sum(histogram[3:]), over64=sum(histogram[65:]))
        check(histogram[0] >= 0.99*sum(histogram) and sum(histogram[3:]) < 0.003*sum(histogram)
              and sum(histogram[65:]) < 0.00025*sum(histogram) and result['rgb']['rms'] < 1.5,
              'too many differing Cycles pixels')
    result['rgbaIdentical'] = result['cpu']['rgbaSha256'] == result['metal']['rgbaSha256']
    doc = json.dumps(result, sort_keys=True, indent=2, allow_nan=False)+'\n'
    output = opts.out/'summary.json'
    if opts.verify_only:
        check(output.read_text(encoding='utf8') == doc, 'changed comparison results')
    else:
        output.write_text(doc, encoding='utf8', newline='\n')
    print('PASS Cycles Orrery Metal vs CPU', result['rgb'])


if __name__ == '__main__':
    main()
