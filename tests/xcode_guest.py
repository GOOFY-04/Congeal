"""Check a trusted tools/build_metal.py artifact offline, then run its ARM64 Mach-O twice.

The defaults pin Actions run 49213425335. For a new trusted build, supply its
directory and --manifest-sha256. No application bundle or local MSL compiler is needed.
"""

import argparse
import hashlib
import json
import struct
import sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'pebble-lab/darwin'))
from image import get, require, span  # noqa: E402
from runtime import Darwin  # noqa: E402

DEFAULT_ARTIFACT = ROOT / 'target/macos-metal/49213425335'
DEFAULT_DIGEST = 'b84603cddaff809b135dda3beb7888b9ea741342aa370a44c5046f6ce1aa77c9'
TARGET = 'air64-apple-macosx13.0'
VERSIONS = {'2.3': (0x20003, 230), '3.0': (0x30000, 300)}
SOURCES = ('tests/indirect.metal', 'tests/handles.metal', 'examples/Studio.metal')


def digest(data):
    return hashlib.sha256(data).hexdigest()


def check_library(data, version, filename):
    # Check the function table and AIR triples emitted by this Xcode build.
    require(data[:4] == b'MTLB' and get(data, 16, 'Q')[0] == len(data), f'invalid {filename}')
    position, size = get(data, 24, 'QQ')
    count = get(data, position, 'I')[0]
    functions = span(data, position + 4, size)
    dialect = struct.pack('<HH', *map(int, version.split('.')))
    offset = 0
    for _ in range(count):
        length = get(functions, offset, 'I')[0]
        record = span(functions, offset, length)
        require(
            record[-18:-12] == b'VERS\x08\x00' and record.endswith(dialect + b'ENDT'),
            f'MSL version mismatch in {filename}',
        )
        offset += length
    require(count and offset == size, f'invalid function table in {filename}')
    require(data.count((TARGET + '.0').encode()) == count, f'AIR target mismatch in {filename}')


def verify(directory, manifest_digest):
    raw = (directory / 'manifest.json').read_bytes()
    require(digest(raw) == manifest_digest.lower(), 'manifest digest mismatch')
    manifest = json.loads(raw)
    require(manifest['schema'] == 1 and manifest['target'] == TARGET, 'unexpected manifest or target')
    require(
        digest((ROOT / 'tests/metal_guest.m').read_bytes()) == manifest['guestSourceSha256'],
        'guest source changed',
    )
    require(digest((directory / 'MetalGuest').read_bytes()) == manifest['guestSha256'], 'guest changed')
    sources = {path: digest((ROOT / path).read_bytes()) for path in SOURCES}
    cache = {}
    for row in manifest['libraries']:
        path, version, fast = row['source'], row['version'], row['fastMath']
        require(path in sources and row['sha256'] == sources[path], f'source mismatch for {path}')
        require(version in VERSIONS and type(fast) is bool, 'unknown Metal compilation options')
        filename = f'{Path(path).stem}-{version}-{"fast" if fast else "precise"}.metallib'
        require(filename == row['file'], 'unexpected library path')
        data = (directory / filename).read_bytes()
        require(digest(data) == row['librarySha256'], f'hash mismatch for {filename}')
        check_library(data, version, filename)
        key = (sources[path], VERSIONS[version][0], fast, None)
        require(key not in cache, f'duplicate variant {filename}')
        cache[key] = data
    require(len(cache) == len(SOURCES) * len(VERSIONS) * 2, 'incomplete library set')
    print(manifest['revision'], manifest['xcode'].replace('\n', ' '), len(cache), 'libraries verified')
    return manifest, cache


def exercise(directory, manifest, cache, version):
    # runtime adds the local Unicorn dependencies before this import.
    from libsystem import LibSystem

    language, expected_marker = VERSIONS[version]
    source = (ROOT / 'tests/indirect.metal').read_bytes()
    key = (digest(source), language, True, None)
    # Darwin validates ARM64 Mach-O, binds the guest and executes LC_MAIN.
    vm = Darwin(
        directory / 'MetalGuest',
        frameworks=True,
        runtime_compilation=True,
        extension=LibSystem('/Applications', {}),
    )
    try:
        require(digest(vm.image.raw) == manifest['guestSha256'], 'unexpected mapped Mach-O')
        offset = 32
        for _ in range(get(vm.image.raw, 16, 'I')[0]):
            cmd, size = get(vm.image.raw, offset, 'II')
            if cmd == 0x32:  # LC_BUILD_VERSION
                require(get(vm.image.raw, offset + 8, 'II') == (1, 13 << 16), 'expected macOS 13 target')
                break
            offset += size
        else:
            raise ValueError('missing LC_BUILD_VERSION')

        # Offer only the exact fast-math variant. A cache miss must never run metal.exe.
        vm.msl_cache[key] = cache[key]
        with patch('msl.subprocess.run', side_effect=AssertionError('unexpected compiler fallback')):
            code = vm.main(['/Applications/MetalGuest', version])
        require(vm.entered_main and code == 0, f'ARM64 MetalGuest {version} returned {code}')
        require(len(vm.compilations) == 1, 'unexpected compilation count')
        request = vm.compilations[0]
        require(
            request['accepted']
            and request['requestedVersion'] == request['version'] == version
            and request['sha256'] == key[0]
            and request['fastMath'] is True
            and request['libraryBytes'] == len(cache[key])
            and not request.get('compatibilityMode'),
            'unexpected Metal library or language fallback',
        )
        gpu = vm.metal.name(vm.handle(vm.default_device, 'MTLDevice')).decode()
        require('RTX 4060' in gpu, 'unexpected Vulkan device')
        enc = vm.encoder
        require(
            (enc.submissions, enc.completed_dispatches, enc.completed_draws, enc.presented) == (1, 1, 2, 1)
            and enc.last['status'] == 4,
            'incomplete GPU commands',
        )
        draws = [(d['indexed'], d['indirectOffset']) for d in enc.last['draws'] if d['indirect']]
        require(draws == [(False, 16), (True, 32)], 'unexpected indirect draw arguments')
        markers = [
            buf['address']
            for ptr, buf in vm.metal_abi.buffers.items()
            if buf['address'] and vm.handle(ptr, 'MTLBuffer')['length'] == 4
        ]
        require(len(markers) == 1, 'missing guest readback buffer')
        marker = struct.unpack('<I', vm.uc.mem_read(markers[0], 4))[0]
        require(marker == expected_marker, 'wrong __METAL_VERSION__ on GPU')
        require((enc.last['width'], enc.last['height']) == (1920, 1080), 'unexpected drawable size')
        black = b'\0\0\0\xff'
        border = black * (40 * 1920)
        row = black * 460 + b'\xff' * 4000 + black * 460
        require(enc.frame == border + row * 1000 + border, 'unexpected BGRA pixels')
        print(
            f'PASS {gpu}, arm64, MSL {version}, GPU marker {marker}, 2 x 500000 indirect instances, '
            f'1920x1080, mismatches=0, BGRA SHA256={digest(enc.frame)}'
        )
    finally:
        vm.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path, nargs='?', default=DEFAULT_ARTIFACT)
    parser.add_argument('--manifest-sha256', default=DEFAULT_DIGEST)
    args = parser.parse_args()
    manifest, libraries = verify(args.directory, args.manifest_sha256)
    for version in VERSIONS:
        exercise(args.directory, manifest, libraries, version)
