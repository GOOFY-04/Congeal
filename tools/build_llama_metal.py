"""Build an exact Xcode manifest from the public, pinned llama.cpp ARM64 release."""
import argparse
from hashlib import sha256
from pathlib import Path
import sys
import tarfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/'tools'), str(ROOT/'pebble-lab/darwin')]
from image import Image, require, span  # noqa: E402
from llama_release import ARCHIVE  # noqa: E402
from metal_requests import request_key  # noqa: E402

LIBRARY = '42fcf8d0f3c82bf5e674cb5a53facc1367e62720d39df7c472012bdacbda2cd2'
DEFINITIONS = ['-DGGML_METAL_EMBED_LIBRARY=1']
# Both modules are entirely conditional on GGML_METAL_HAS_TENSOR.
# A Metal 3 device never enables the Metal 4 tensor API.
EMPTY = frozenset((
    'ac9243659f95bdad79d2477f420ef4d09b639d7d4b1def2a01afc704777985d7',  # fa_tensor
    '44de5deeb3f20eaecdc43ea1493ee5e4f611ffe2bab9fb306f48deb0f6d9efc4',  # mul_mm_tensor
))


def requests(archive, version, *, bf16=False):
    """Read the same byte ranges as ggml_metal_library_compile_all. Never load the dylib."""
    require(version in ('3.0', '3.1'), 'unexpected Metal language profile')
    require(not bf16 or version == '3.1', 'BF16 requires MSL 3.1')
    with archive.open('rb') as binary:
        checksum = sha256()
        for block in iter(lambda: binary.read(1 << 20), b''):
            checksum.update(block)
        require(checksum.hexdigest() == ARCHIVE, 'expected the official b13743 macOS ARM64 archive')
        binary.seek(0)
        with tarfile.open(fileobj=binary, mode='r:gz') as package:
            return embedded(package, version, bf16=bf16)


def embedded(package, version, *, bf16=False):
    definitions = DEFINITIONS + (['-DGGML_METAL_HAS_BF16=1'] if bf16 else [])
    with package.extractfile('llama-b13743/libggml-metal.1.dylib') as stream:
        raw = stream.read()
    with package.extractfile('llama-b13743/LICENSE') as stream:
        notice = stream.read()
    require(sha256(raw).hexdigest() == LIBRARY, 'unexpected Metal library')
    mach = Image(raw, dylib=True)
    data, = [s for s in mach.segments if s.name == '__DATA']
    base, size = mach.sections['__DATA', '__ggml_metallib']
    require(data.address <= base < base+size <= data.address+data.filesz, 'bad embedded library section')
    regions = sorted((addr, mach.symbols[name[:-6]+'_end']) for name, addr in mach.symbols.items()
                     if name.startswith('_ggml_metallib_') and name.endswith('_start'))
    entries = {}
    cursor = base
    for start, end in regions:
        require(cursor == start < end <= base+size, 'missing or overlapping embedded source')
        source = span(raw, data.offset+start-data.address, end-start)
        source.decode('utf8')
        h = sha256(source).hexdigest()
        key = request_key(h, version, True, definitions)
        spec = dict(sha256=h, version=version, fastMath=True, definitions=definitions)
        if h in EMPTY:
            spec['empty'] = True
        entries[key] = (spec, source)
        cursor = end
    require(len(entries) == len(regions) == 39 and cursor == base+size, 'incomplete Metal source set')
    require(EMPTY <= {key[0] for key in entries}, 'unexpected tensor source set')
    return entries, notice


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive', required=True, type=Path)
    parser.add_argument('--msl', choices=('3.0', '3.1'), default='3.1')
    parser.add_argument('--out', type=Path, help='new output directory for Xcode')
    parser.add_argument('--bf16', action='store_true', help='enable ggml BF16 kernels on MSL 3.1')
    opts = parser.parse_args()
    entries, notice = requests(opts.archive, opts.msl, bf16=opts.bf16)
    print('Verified', len(entries), 'embedded sources from llama.cpp b13743')
    if not opts.out:
        return
    require(sys.platform == 'darwin', 'compilation requires Xcode')
    from compile_requests import checked_directory, compile_one, publish
    from msl import TARGET, TARGET_14
    target = TARGET_14 if opts.msl == '3.1' else TARGET
    out = checked_directory(opts.out)
    binaries = (compile_one(spec, source, target=target, empty=spec.get('empty', False))
                for spec, source in entries.values())
    result = publish(out, entries, binaries, target=target)
    (out/'LICENSE').write_bytes(notice)
    (out/'NOTICE.txt').write_text(
        'Metal libraries compiled from the ggml sources embedded in llama.cpp b13743.\n'
        'https://github.com/ggml-org/llama.cpp/releases/tag/b13743\n'
        'See LICENSE for the MIT license and copyright notice.\n', encoding='utf8')
    print('Verified Metal', opts.msl, 'manifest', result['sha256'])


if __name__ == '__main__':
    main()
