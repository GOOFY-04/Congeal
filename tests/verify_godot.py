"""Check the original GoKart release, a race report and locally captured frames.

These checks establish consistency and scene changes, not a reference image
match, a performance target or proof of every possible guest code path.
"""
import argparse
import hashlib
import json
from pathlib import Path
import sys
import zipfile

from PIL import Image, ImageChops, ImageStat

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'pebble-lab/darwin'))
from bundle import Program  # noqa: E402

ARCHIVE = 'f28e3e0961390c276b297f10d469388c580c4777d63acbc9a16a89c9ba6d3b1c'
SLICE = 'dce6263880328d24bcc64bda9b3ccad38cdddd3a64540badcfe4d31350ef7c1b'
CHECKPOINTS = [1, 2, 4, 6, 9, 20, 30, 36, 44, 50, 55, 59]


def check(ok, message):
    if not ok:
        raise ValueError(message)


def digest(path):
    with path.open('rb') as src:
        return hashlib.file_digest(src, 'sha256').hexdigest()


def check_bundle(archive, bundle):
    check(digest(archive) == ARCHIVE, 'expected original macOS v0.0.4 ZIP')
    app = Program.open(bundle)
    with zipfile.ZipFile(archive) as z:
        entries = {info.filename: info for info in z.infolist() if not info.is_dir()}
        paths = {p.relative_to(bundle.parent).as_posix(): p for p in bundle.rglob('*') if p.is_file()}
        check(entries.keys() == paths.keys(), 'bundle file list changed')
        for key, path in paths.items():
            with z.open(entries[key]) as src:
                check(hashlib.file_digest(src, 'sha256').hexdigest() == digest(path),
                      'bundle data changed')
    image = app.image(app.entry)
    check(image.fat and hashlib.sha256(image.raw).hexdigest() == SLICE, 'wrong ARM64 slice')
    framework = app.framework('Frameworks/libwebrtc_native.macos.template_release.universal.framework')
    return framework.sha256


def check_report(report, extension):
    check(report['backend'] == 'Vulkan' and report['guestNetwork'] is False, 'expected offline Vulkan')
    check(report['experimentalFamily'] == 'Apple4' and len(report['processes']) == 1, 'guest profile')
    check(report['status'] == 'guest-exited' and report['exitCode'] == 0 and 'stop' not in report,
          'incomplete run')
    p = report['processes'][0]
    check(p['exitCode'] == 0 and p['enteredMain'] and p['architecture'] == 'arm64'
          and p['arm64Sha256'] == SLICE and p['container'] == 'universal', 'guest executable')
    check(p['preloadedFrameworks'] == 1 and extension in p['linkedSha256'], 'guest framework')
    check(p['initialized'] == p['initializers'] + p['libraryInitializers'] == 3145, 'initializers')
    check(p['keyEventsSent'] == 8 and p['keyEventsPending'] == 0, 'key delivery')
    check(p['presents'] == 59 and p['draws'] > 20000 and p['dispatches'] > 500
          and p['submissions'] >= p['presents'] and p['gpuTimedBatches'] and p['gpuNanoseconds'],
          'incomplete GPU work')
    if 'swapchain' in p:
        window = p['swapchain']
        check(window['frames'] == p['presents'] and window['generations'] >= 1
              and window['readbacks'] == len(CHECKPOINTS) and window['keyEvents'] == 0
              and window['mode'] in ('immediate', 'mailbox', 'fifo')
              and window['width'] > 0 and window['height'] > 0, 'invalid window or readback counts')
    check(p['acceptedLibraries'] == p['mslRequests'] > 0 and p['mslVersions'] == {'2.3': p['mslRequests']}
          and p['versionFallbacks'] == p['pipelineFailures'] == 0, 'shader failure or substitution')
    return p


def check_frames(p, directory, final):
    rows = p['capturedFrames']
    check([row['present'] for row in rows] == CHECKPOINTS, 'missing presentations')
    check(len({r['sha256'] for r in rows}) == len(rows), 'repeated image')
    if any('elapsedSeconds' in row for row in rows):
        times = [row.get('elapsedSeconds') for row in rows]
        check(all(type(t) in (float, int) and 0 <= t <= p['elapsedSeconds'] + .001 for t in times)
              and all(x < y for x, y in zip(times, times[1:])), 'invalid presentation timing')
    screens = {}
    for row in rows:
        n = row['present']
        path = directory / f'frame-{n:06d}.png'
        with Image.open(path) as im:
            check(im.size == (row['width'], row['height']) == (1280, 720) and im.mode == 'RGBA',
                  'unexpected drawable format')
            check(hashlib.sha256(im.tobytes('raw', 'BGRA')).hexdigest() == row['sha256'], 'pixel hash')
            screens[n] = im.convert('RGB')
            if n > 1:
                check(max(ImageStat.Stat(screens[n]).stddev) > 12, 'low-contrast frame')
    for a, b in [(2, 4), (4, 6), (6, 9), (20, 55)]:
        delta = ImageChops.difference(screens[a], screens[b]).convert('L')
        check(ImageStat.Stat(delta).mean[0] > 3, 'image did not change at a scene boundary')
    with Image.open(final) as im:
        check(im.size == (1280, 720) and im.mode == 'RGBA' and
              hashlib.sha256(im.tobytes('raw', 'BGRA')).hexdigest() == p['frameSha256'] ==
              rows[-1]['sha256'], 'last drawable mismatch')


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--require-fast-imports', action='store_true',
                    help='require the optional vector engine and both lock paths')
    for name in ('archive', 'bundle', 'report', 'frames', 'final', 'backend'):
        ap.add_argument(name, type=Path)
    opts = ap.parse_args()
    extension = check_bundle(opts.archive, opts.bundle)
    report = json.loads(opts.report.read_bytes())
    check(report['backendSha256'] == digest(opts.backend), 'backend digest')
    p = check_report(report, extension)
    if opts.require_fast_imports:
        sys.path.insert(0, str(ROOT/'tests'))
        from import_counts import check_fast_imports
        check_fast_imports(p)
        check(p['nativeImports'] and p.get('inlineMathCalls', 0) > 0
              and p.get('inlineLockCalls', 0) > p.get('inlineUnfairLockCalls', 0) > 0,
              'expected inline scalar, pthread and unfair lock imports')
    check_frames(p, opts.frames, opts.final)
    print('PASS original GoKart ARM64 bundle, offline guest exit, key delivery and 12 image hashes')
    print(p['presents'], 'presents,', p['draws'], 'draws,', p['dispatches'], 'compute dispatches')
    if 'swapchain' in p:
        print('Vulkan swapchain,', p['swapchain']['readbacks'], 'readbacks')
    stamps = {r['present']: r.get('elapsedSeconds') for r in p['capturedFrames']}
    if stamps[30] is not None:
        print(f"Frames 30 to 59, {stamps[59]-stamps[30]:.3f} seconds, "
              f"{29/(stamps[59]-stamps[30]):.2f} observed FPS")


if __name__ == '__main__':
    main()
