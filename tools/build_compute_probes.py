"""Build a reproducible Metal 3 compute manifest on macOS."""
import argparse
from hashlib import sha256
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'tools'))
from compile_requests import checked_directory, publish, tool, compile_flags, check_library  # noqa: E402
from metal_requests import request_key  # noqa: E402

SOURCES = ('float_atomic', 'simd_matrix', 'simd_reduction')


def requests():
    items = {}
    for stem in SOURCES:
        source = (ROOT/'tests'/(stem+'.metal')).read_bytes()
        digest = sha256(source).hexdigest()
        key = request_key(digest, '3.0', False, [])
        items[key] = (dict(sha256=digest, version='3.0', fastMath=False, definitions=[]), source)
    return items


def build(out):
    import subprocess
    import tempfile

    # These three files are public repository sources. Keep compiler
    # diagnostics visible in the workflow, unlike private request builds.
    items = requests()
    binaries = []
    for _, source in items.values():
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            (work/'shader.metal').write_bytes(source)
            flags = compile_flags(source, '3.0', False, [])
            subprocess.run([*tool('metal'), *flags], cwd=work, check=True, timeout=90)
            subprocess.run([*tool('metallib'), 'shader.air', '-o', 'shader.metallib'],
                           cwd=work, check=True, timeout=90)
            data = (work/'shader.metallib').read_bytes()
            check_library(data, '3.0')
            binaries.append(data)
    result = publish(checked_directory(out), items, binaries)
    print('Verified Metal 3.0 manifest', result['sha256'])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True)
    build(parser.parse_args().out)
