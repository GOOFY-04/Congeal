"""Verify a saved GravityMark result against the local bundle, DLL and GPU readback.

This checks internal consistency of local test evidence. It cannot authenticate
a report or decide whether a rendered scene is visually correct.
"""

import argparse
import hashlib
import json
from pathlib import Path

from PIL import Image
from gravitymark import ARGV, BASE, EXPECTED, OUT, deferred_light_status, hashes, require


def verify(report, app, dll):
    data = json.loads(report.read_text(encoding='utf-8'))
    require(data['status'] == 'frame-captured' and data['startupVerified'], 'no scene captured')
    require(data['sha256'] == EXPECTED == hashes(app / 'Contents') and data['inputUnchanged'],
            'application digest mismatch')
    require(data['argv'] == ARGV and data['verifiedArm64CodePages'] == [130, 3140],
            'unexpected benchmark input')
    require(data['backendSha256'] == hashlib.sha256(dll.read_bytes()).hexdigest(),
            'the local backend has changed')
    require(any('RTX 4060' in name for name in data['device']), 'unexpected adapter')
    require(data['enteredMain'] and data['creatingAsteroids'] and data['updatingScene'],
            'missing scene initialization')
    require(not data['pipelineFailures'] and not data['renderManagerFailed'], 'pipeline error')
    require(data['compilations'] and all(c['accepted'] for c in data['compilations']),
            'failed shader compilation')
    require(deferred_light_status(data['compilations'])['ready'], 'missing deferred lighting pipeline')
    require(data['score'] is None and data['fps'] is None, 'a capture cannot establish a benchmark score')

    log = report.with_suffix('.log').read_text(encoding='utf-8')
    markers = ('Creating 1920x1080 Metal Window', 'Creating 1,000,000 Asteroids',
               'Updating Scene', 'Starting 1920x1080 Metal Benchmark')
    pos = 0
    for marker in markers:
        pos = log.index(marker, pos) + len(marker)
    frame = data['lastFrame']
    require(frame['status'] == frame['blitStatus'] == 4 and
            (frame['width'], frame['height']) == (1920, 1080), 'incomplete GPU readback')
    scene = data['scenePresentations'][-1]
    require(scene['presented'] == frame['presented'] == data['presented'], 'presentation mismatch')
    require(all(scene[key] > 0 for key in ('draws', 'dispatches', 'depthPasses', 'mrtDraws',
                                          'indirectDraws', 'computeBarriers')), 'missing scene workload')
    require(scene['maxColors'] >= 4 and data['textureViews'] > 0, 'missing MRT or texture views')
    require(scene.get('variedInterior') and scene['bgraSha256'] != data['lastLoadingBgraSha256'],
            'loading or title-only presentation')
    path = report.with_suffix('.png')
    require(path.name == data['frame'], 'unexpected frame name')
    with Image.open(path) as image:
        require(image.size == (1920, 1080) and image.mode == 'RGBA', 'unexpected image format')
        raw = image.tobytes('raw', 'BGRA')
        digest = hashlib.sha256(raw).hexdigest()
        require(digest == data['bgraSha256'] == scene['bgraSha256'], 'GPU readback digest mismatch')
        middle = image.crop((240, 135, 1680, 945)).convert('RGB')
        colors = middle.getcolors(4096)
        count = len(colors) if colors else 4097
        lit = sum(middle.convert('L').histogram()[4:])
        require(count == scene['interiorColors'] and count >= 64 and
                lit == scene['interiorLitPixels'] and lit >= 11664, 'insufficient interior detail')
    return dict(bgraSha256=digest, draws=scene['draws'], dispatches=scene['dispatches'],
                presented=scene['presented'], lit=lit, sceneOrdinal=len(data['scenePresentations']))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report', type=Path, default=OUT / 'metal-1080p-1m-msl23.json')
    parser.add_argument('--app', type=Path, default=OUT / 'GravityMark Installer/GravityMark_1.89.app')
    parser.add_argument('--dll', type=Path, default=BASE / 'build/reverse_molten.dll')
    args = parser.parse_args()
    try:
        proof = verify(args.report, args.app, args.dll)
    except (OSError, KeyError, IndexError, TypeError, ValueError) as exc:
        if isinstance(exc, ValueError) and not isinstance(exc, json.JSONDecodeError):
            raise SystemExit('Verification failed. ' + str(exc)) from None
        raise SystemExit('Verification failed. Missing or invalid local inputs.') from None
    print('PASS', proof)
    print('Inspect the PNG visually before reporting a rendered asteroid scene.')
