"""Build a reproducible Metal 3 compute manifest on macOS."""
import argparse
from hashlib import sha256
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'tools'))
from compile_requests import checked_directory, publish, tool, compile_flags, check_library  # noqa: E402
from metal_requests import request_key  # noqa: E402
from msl import TARGET, TARGET_14  # noqa: E402

SOURCES = ('float_atomic', 'simd_matrix', 'simd_reduction')


def requests(version='3.0'):
    if version not in ('3.0', '3.1'):
        raise ValueError('unsupported Metal probe version')
    items = {}
    for stem in SOURCES + (('bfloat',) if version == '3.1' else ()):
        source = (ROOT/'tests'/(stem+'.metal')).read_bytes()
        digest = sha256(source).hexdigest()
        key = request_key(digest, version, False, [])
        items[key] = (dict(sha256=digest, version=version, fastMath=False, definitions=[]), source)
    return items


def build(out, version='3.0'):
    import subprocess
    import tempfile

    # These files are public repository sources. Keep compiler
    # diagnostics visible in the workflow, unlike private request builds.
    items = requests(version)
    target = TARGET_14 if version == '3.1' else TARGET
    binaries = []
    for _, source in items.values():
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            (work/'shader.metal').write_bytes(source)
            flags = compile_flags(source, version, False, [], target=target)
            subprocess.run([*tool('metal'), *flags], cwd=work, check=True, timeout=90)
            subprocess.run([*tool('metallib'), 'shader.air', '-o', 'shader.metallib'],
                           cwd=work, check=True, timeout=90)
            data = (work/'shader.metallib').read_bytes()
            check_library(data, version, target=target)
            binaries.append(data)
    result = publish(checked_directory(out), items, binaries, target=target)
    print(f'Verified Metal {version} manifest', result['sha256'])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--msl', choices=('3.0', '3.1'), default='3.0')
    opts = parser.parse_args()
    build(opts.out, opts.msl)
