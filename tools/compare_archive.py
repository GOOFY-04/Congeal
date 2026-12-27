"""Build three known MSL fixtures on a Mac and compare AIR on Vulkan to native Metal."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import compare_metal as dual  # noqa: E402
from compile_archive import build  # noqa: E402
from image import require  # noqa: E402
from metal_manifest import load  # noqa: E402
from metal_requests import Capture  # noqa: E402

SHADERS = {'handle_joins.metal': 'joins.metallib', 'indirect.metal': 'draw.metallib',
           'dual_views.metal': 'views.metallib'}
VERSIONS = {'2.3': 230, '3.0': 300}
EXTRA = {'2.4': 240, '3.1': 310, '3.2': 320, '4.0': 400}


def reference(native, versions):
    """Decode each native run once, preserving dialect and math mode."""
    variants = [(marker, fast) for marker in versions.values() for fast in (True, False)]
    rows, blocks = [], {}
    count = len(list(dual.expected(230, 'all')))
    for i, (v, name, kind, data, oracle) in enumerate(
            dual.unpack(native, [v for v, _ in variants], 'all')):
        _, fast = variants[i // count]
        tag = f'{v}.{"fast" if fast else "precise"}.{name}'
        rows.append(dual.compare('metal.'+tag, kind, data, oracle))
        blocks[v, fast, name] = data
    return rows, blocks


def evaluate(blocks, raw, marker, fast):
    """Check the GPU-written dialect even if the color result is identical."""
    rows = []
    for v, name, kind, data, oracle in dual.unpack(raw, [marker], 'all'):
        tag = f'{v}.{"fast" if fast else "precise"}.{name}'
        rows.append(dual.compare('vulkan.'+tag, kind, data, oracle))
        rows.append(dual.compare('vulkan-metal.'+tag, kind, data, blocks[v, fast, name]))
    return rows


def compare(opts):
    require(0 < opts.timeout <= 3600 and opts.gpu, 'invalid timeout or GPU filter')
    files = {name: (dual.TESTS/name).read_bytes() for name in dual.FILES}
    versions = VERSIONS | EXTRA if opts.extended else VERSIONS
    with tempfile.TemporaryDirectory(dir=dual.ROOT/'target') as tmp:
        root = Path(tmp)
        capture = Capture(root/'requests')
        for version in versions:
            for fast in (True, False):
                for name in SHADERS:
                    capture.add(files[name], version, fast, [])
        meta = capture.finish()
        info = build(root/'requests/requests.json', meta['sha256'], root/'libraries', opts.host, opts.timeout)
        cache = load(root/'libraries/manifest.json', info['sha256'])
        require(len(cache) == len(SHADERS)*len(versions)*2, 'incomplete Metal archive build')
    mode = 'extended' if opts.extended else 'paired'
    mac, raw = dual.native(opts.host, files, mode, opts.timeout)
    rows, blocks = reference(raw, versions)
    del raw
    local = {'dual_vulkan.cpp': (dual.TESTS/'dual_vulkan.cpp').read_bytes(), 'dual_fixture.h': files['dual_fixture.h']}
    devices, dlls = set(), set()
    for version, marker in versions.items():
        major, minor = map(int, version.split('.'))
        for fast in (True, False):
            for name, dest in SHADERS.items():
                local[dest] = cache[sha256(files[name]).hexdigest(), major << 16 | minor, fast, None]
            device, out, digest = dual.vulkan(opts.dll, opts.gpu, local, 'all', opts.timeout, archived=True)
            devices.add(device)
            dlls.add(digest)
            results = evaluate(blocks, out, marker, fast)
            rows.extend(results)
            failures = sum(bool(item['mismatches']) for item in results)
            print(f'MSL {version} {"fast" if fast else "precise"} | {len(results)} checks | {failures} failures',
                  flush=True)
    require(len(devices) == len(dlls) == 1, 'device or Vulkan backend changed during comparison')
    return dict(mac=mac, windows=devices.pop(), dllSha256=dlls.pop(), archive=info, requests=meta,
                sources={name: sha256(s).hexdigest() for name, s in files.items()},
                compilerHelperSha256=sha256((Path(__file__).parent/'archive_metal.m').read_bytes()).hexdigest(),
                probeSha256=sha256(local['dual_vulkan.cpp']).hexdigest(),
                checks=rows, passed=not any(r['mismatches'] for r in rows))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--host', required=True, help='trusted Apple Silicon SSH host')
    p.add_argument('--gpu', default='4060')
    p.add_argument('--dll', type=Path, default=dual.ROOT/'target/release/reverse_molten.dll')
    p.add_argument('--timeout', type=int, default=180)
    p.add_argument('--save', type=Path)
    p.add_argument('--extended', action='store_true', help='also compare MSL 2.4, 3.1, 3.2 and 4.0')
    opts = p.parse_args()
    try:
        if opts.save:
            require(not opts.save.exists(), 'choose a new report')
        result = compare(opts)
        if opts.save:
            opts.save.parent.mkdir(parents=True, exist_ok=True)
            with opts.save.open('x', encoding='utf-8') as f:
                f.write(json.dumps(result, indent=2)+'\n')
        print('PASS' if result['passed'] else 'FAIL', result['mac'], result['windows'], len(result['checks']), 'checks')
        return int(not result['passed'])
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, subprocess.SubprocessError) as exc:
        print('FAIL', str(exc) if type(exc) in (ValueError, RuntimeError) else type(exc).__name__, file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
