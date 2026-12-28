"""Run or recheck the native Windows Vulkan control for the 1.89 Metal tests."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from gravitymark_result import check, frame_pacing, frame_times, windows_result  # noqa: E402

ARGS = ('-vulkan -width 1920 -height 1080 -asteroids 1000000 -fullscreen 0 -temporal 1 -vsync 0 '
        '-raster 0 -meshlet 0 -raytracing 0 -nosensors 1 -sensors 0 -benchmark 1 -count 1 '
        '-close 1 -status 1 -times').split()
DEVICE = 'NVIDIA GeForce RTX 4060 Laptop GPU'


def inventory(path):
    """Compare decompressed bytes. Packaging dates and compression can differ."""
    with zipfile.ZipFile(path) as files:
        check(len(files.infolist()) == 313 and len(set(files.namelist())) == 313
              and sum(f.file_size for f in files.infolist()) == 190696202, 'wrong scene archive')
        return {k: hashlib.sha256(files.read(k)).digest() for k in sorted(files.namelist())}


def verify(folder, exe, device=DEVICE, reference=False):
    run = json.loads((folder/'run.json').read_bytes())
    check(run['status'] == 0 and run['options'] == ARGS and
          run['exeSha256'] == hashlib.sha256(exe.read_bytes()).hexdigest(), 'unexpected native command')
    out = (folder/'stdout.txt').read_bytes().decode('utf-8', errors='replace')
    check(re.search(r'(?m)^M: [^\r\n]*: Device: ' + re.escape(device) + r'\s*$', out) and
          'Creating 1920x1080 Vulkan Window' in out, 'unexpected device or window')
    metrics = windows_result(out)
    raw = (folder/'times.txt').read_bytes()
    timing = frame_times(raw)
    check(timing['passIndices'] == list(range(6)) and
          abs(metrics['benchmarkSeconds'] - timing['measuredSpan']) <= .1 and
          abs(metrics['fps'] - timing['intervals']/timing['measuredSpan']) <= .051,
          'unexpected native workload or timing')
    check(('referenceSha256' in run) == reference, 'unexpected image export mode')
    if reference:
        from gravity_image import load_rgb
        path = folder/'reference.png'
        check(hashlib.sha256(path.read_bytes()).hexdigest() == run['referenceSha256'],
              'changed application image')
        load_rgb(path)
        metrics['referenceSha256'] = run['referenceSha256']
    return dict(**metrics, timesSha256=hashlib.sha256(raw).hexdigest(), **frame_pacing(raw))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--install', type=Path, default=Path(os.environ.get('ProgramFiles', '.'))/'GravityMark')
    parser.add_argument('--app', type=Path, required=True, help='extracted macOS bundle')
    parser.add_argument('--save', type=Path, required=True, help='private output directory')
    parser.add_argument('--device', default=DEVICE)
    parser.add_argument('--verify-only', action='store_true')
    parser.add_argument('--reference', action='store_true', help='also export the application benchmark image')
    opts = parser.parse_args()
    exe = (opts.install/'bin/GravityMark.exe').resolve(strict=True)
    folder = opts.save.resolve()
    check(inventory(opts.install/'data.zip') == inventory(opts.app/'Contents/data.zip'), 'scene resources differ')
    if not opts.verify_only:
        check(not any(p.suffix.lower() == '.app' for p in [folder, *folder.parents]), 'choose a private directory')
        folder.mkdir(parents=True)
        digest = hashlib.sha256(exe.read_bytes()).hexdigest()
        image = folder/'reference.png'
        export = ['-image', str(image)] if opts.reference else []
        with (folder/'stdout.txt').open('xb') as out, (folder/'stderr.txt').open('xb') as err:
            result = subprocess.run([str(exe), *ARGS, str(folder/'times.txt'), *export], cwd=exe.parent,
                                    stdin=subprocess.DEVNULL, stdout=out, stderr=err)
        record = dict(status=result.returncode, options=ARGS, exeSha256=digest)
        if opts.reference and image.is_file():
            record['referenceSha256'] = hashlib.sha256(image.read_bytes()).hexdigest()
        (folder/'run.json').write_text(json.dumps(record), encoding='utf-8')
    print('PASS Windows Vulkan', json.dumps(verify(folder, exe, opts.device, opts.reference)))


if __name__ == '__main__':
    main()
