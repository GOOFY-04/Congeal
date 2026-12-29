"""Run the same pinned ARM64 Blender Cycles scene on Metal and the guest CPU."""
import argparse
import json
import math
from pathlib import Path
import sys
from types import SimpleNamespace

from PIL import Image, ImageChops, ImageStat

sys.path.insert(0, str(Path(__file__).resolve().parent))
import arm64_apps as arm
from arm64_apps import check

GPU = """prefs=bpy.context.preferences.addons['cycles'].preferences
prefs.compute_device_type='METAL'
prefs.refresh_devices()
for d in prefs.devices:
    d.use=(d.type=='METAL')
active=[d.type for d in prefs.devices if d.use]
if active != ['METAL']:
    raise RuntimeError('expected exactly one Metal device')
s.cycles.device='GPU'
print('ACTIVE',active,s.cycles.device,flush=True)"""


def metal(opts):
    cmd = arm.blender(opts)
    check(cmd[-1].count("s.cycles.device='CPU'") == 1, 'missing Cycles control')
    cmd[-1] = cmd[-1].replace("s.cycles.device='CPU'", GPU)
    return metal_options(opts, cmd)


def metal_options(opts, cmd):
    at = cmd.index(str(opts.app))
    compiler = (['--metal-manifest', str(opts.metal_manifest),
                 '--manifest-sha256', opts.manifest_sha256] if opts.metal_manifest else ['--msl23'])
    cmd[at:at] = ['--experimental-family', '5001', '--experimental-unified-metal', *compiler,
                  '--guest-env', 'CYCLES_METAL_ADAPTIVE_COMPILE=1',
                  '--guest-env', 'CYCLES_METAL_SPECIALIZATION_LEVEL=0']
    return cmd


def verify_device(opts, report):
    p = arm.process(opts, report, arm.BLENDER, arm.BLENDER_LIBS)
    check(report['status'] == 'guest-exited' and report['exitCode'] == p['exitCode'] == 0
          and not p.get('stop') and p['errorBytes'] == 0 and p['preloadedModules'] == len(arm.MODULES)
          and report['experimentalFamily'] == 'Metal3Compute'
          and report['guestMemoryProfile'] == 'emulated-shared'
          and p['simd32Queries'] == p['simd32Accepted'] > 0, 'unexpected Metal device or exit')
    if opts.metal_manifest:
        check(report.get('metalManifestSha256') == opts.manifest_sha256.lower()
              and p['manifestHits'] == p['mslRequests'] == 1 and p['manifestMisses'] == 0
              and p['mslVersions'] == {opts.msl: 1} and p['versionFallbacks'] == 0,
              f'expected the exact Cycles MSL {opts.msl} library')
    else:
        check(not report.get('metalManifestSha256') and p['mslVersions'] == {'2.3': p['mslRequests']}
              and p['versionFallbacks'] == p['mslRequests'], 'expected Windows compiler mode')
    check(p['presents'] == p['draws'] == p['pipelineFailures'] == p['pendingCompilationCallbacks']
          == p['activeCommandBuffers'] == 0 and p['mslRequests'] == p['acceptedLibraries'] > 0
          and p['computePipelines'] == p['compilationCallbacks'] >= 50
          and p['dispatches'] >= 14 and p['submissions'] > 0 and p['directInvocations'] >= 256**2
          and p['gpuTimedBatches'] > 0 and p['gpuNanoseconds'] > 0, 'incomplete Metal workload')
    return p


def verify_metal(opts, report, log):
    p = verify_device(opts, report)
    offset = 0
    for marker in ("SCENE (4, 5, 18) ['Camera', 'Cube', 'Light']", "ACTIVE ['METAL'] GPU",
                   'START CYCLES', 'Sample 4/4', "Saved: '/tmp/cube.png'", "{'FINISHED'}",
                   'DONE CYCLES', 'Blender quit'):
        offset = log.index(marker, offset) + len(marker)
    path = opts.out/'cube.png'
    check(p['exportedPNG'] == dict(width=256, height=256, bytes=path.stat().st_size,
                                   sha256=arm.digest(path)), 'guest PNG missing or changed')
    return p, {'samplesRGBMean': arm.cube_pixels(path, 256, 'cycles')}


def compare(a, b, size=(256, 256)):
    with Image.open(a) as left, Image.open(b) as right:
        check(left.mode == right.mode == 'RGBA' and left.size == right.size == size,
              'mismatched image formats')
        diff = ImageChops.difference(left.convert('RGB'), right.convert('RGB'))
        stats = ImageStat.Stat(diff)
        histogram = diff.histogram()
        n = sum(histogram)
        mae = sum(stats.mean)/3
        rmse = math.sqrt(sum(stats.sum2)/n)
        result = dict(meanAbsolute=round(mae, 6), rms=round(rmse, 6),
                      worst=max(v for _, v in stats.extrema),
                      withinTwoPercent=round(100*sum(h for i, h in enumerate(histogram) if i % 256 <= 2)/n, 4))
        check(mae < 2.0 and rmse < 8.0 and result['withinTwoPercent'] > 91,
              'Cycles RGB mismatch ' + str(result))
        return result


def arguments(description=__doc__):
    parser = argparse.ArgumentParser(description=description)
    for name in ('app', 'engine', 'backend', 'out'):
        parser.add_argument('--'+name, type=Path, required=True)
    parser.add_argument('--gpu', required=True)
    parser.add_argument('--timeout', type=int, default=2400)
    parser.add_argument('--verify-only', action='store_true')
    parser.add_argument('--msl', choices=('3.0', '3.1'), default='3.0',
                        help='select macOS 13 with MSL 3.0 or macOS 14 with MSL 3.1')
    parser.add_argument('--metal-manifest', type=Path, help='use a pinned Xcode library')
    parser.add_argument('--manifest-sha256')
    opts = parser.parse_args()
    check(bool(opts.metal_manifest) == bool(opts.manifest_sha256),
          'supply both the manifest and its trusted digest')
    check(opts.metal_manifest or opts.msl == '3.0', 'MSL 3.1 requires an exact Metal manifest')
    if opts.metal_manifest:
        check(arm.digest(opts.metal_manifest) == opts.manifest_sha256.lower(),
              'incorrect Metal manifest hash')
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'pebble-lab/darwin'))
        from metal_manifest import load
        from metal_requests import request_key
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'tools'))
        from build_cycles import SOURCES
        libraries = load(opts.metal_manifest, opts.manifest_sha256, allow_archive=False,
                         guest_macos='14.0' if opts.msl == '3.1' else '13.0')
        check(list(libraries) == [request_key(SOURCES[opts.msl], opts.msl, True, [])], 'wrong Cycles kernel')
    return opts


def main():
    opts = arguments()
    summary = {}
    helper = opts.backend.with_name('congeal-stage.exe')
    check(helper.is_file(), 'build congeal-stage.exe beside the DLL')
    if not opts.verify_only:
        opts.out.mkdir(parents=True, exist_ok=False)
        (opts.out/'helper.sha256').write_text(arm.digest(helper), encoding='ascii')
    check((opts.out/'helper.sha256').read_text(encoding='ascii') == arm.digest(helper),
          'different stage helper')
    for key, launch, verify in [('metal', metal, verify_metal), ('cpu', arm.blender, arm.verify_blender)]:
        sub = SimpleNamespace(**vars(opts), cycles_comparison=True, test='cycles', cycles_threads=2)
        sub.out = opts.out/key
        if not opts.verify_only:
            sub.out.mkdir()
        report, log = arm.run_or_load(sub, launch)
        p, measurements = verify(sub, report, log)
        check(report['guestCPUs'] == 2, 'wrong CPU count')
        summary[key] = dict(measurements, seconds=report['elapsedSeconds'],
                            **{name:p[name] for name in ('dispatches', 'computePipelines',
                               'directInvocations', 'peakBufferBytes', 'versionFallbacks', 'gpuNanoseconds')})
        print(key, summary[key], flush=True)
    summary['rgb'] = compare(opts.out/'cpu/cube.png', opts.out/'metal/cube.png')
    if opts.metal_manifest:
        summary['metal']['manifestSha256'] = opts.manifest_sha256.lower()
        summary['metal']['msl'] = opts.msl
        with Image.open(opts.out/'cpu/cube.png') as a, Image.open(opts.out/'metal/cube.png') as b:
            summary['rgbaIdentical'] = a.tobytes() == b.tobytes()
    output = json.dumps(summary, indent=2, sort_keys=True) + '\n'
    path = opts.out/'summary.json'
    if opts.verify_only:
        check(path.read_text(encoding='utf-8') == output, 'summary does not match')
    else:
        path.write_text(output, encoding='utf-8', newline='\n')
    print('PASS Metal against guest CPU', summary['rgb'])


if __name__ == '__main__':
    main()
