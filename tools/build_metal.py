"""Build our standalone arm64 test and exact-source libraries on macOS."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'target' / 'macos-metal'
SOURCES = ('tests/indirect.metal', 'tests/handles.metal', 'examples/Studio.metal')
TARGET = 'air64-apple-macosx13.0'


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def xcrun(*args):
    subprocess.run(['xcrun', '--sdk', 'macosx', *args], check=True)


def build():
    os.chdir(ROOT)
    OUT.mkdir(parents=True, exist_ok=True)
    revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
    xcode = subprocess.check_output(['xcodebuild', '-version'], text=True).strip()
    print(revision, xcode, flush=True)
    xcrun('metal', '--version')
    rows = []
    with tempfile.TemporaryDirectory() as scratch:
        work = Path(scratch)
        for src in map(Path, SOURCES):
            for version, dialect in [('2.3', 'macos-metal2.3'), ('3.0', 'metal3.0')]:
                for fast in (True, False):
                    filename = f'{src.stem}-{version}-{"fast" if fast else "precise"}.metallib'
                    air = work / 'library.air'
                    library = OUT / filename
                    xcrun(
                        'metal',
                        '-std=' + dialect,
                        '-target',
                        TARGET,
                        '-ffast-math' if fast else '-fno-fast-math',
                        '-c',
                        src,
                        '-o',
                        air,
                    )
                    xcrun('metallib', air, '-o', library)
                    if library.read_bytes()[:4] != b'MTLB':
                        raise ValueError(f'Bad library {library}')
                    rows.append(
                        dict(
                            source=src.as_posix(),
                            sha256=digest(src),
                            version=version,
                            fastMath=fast,
                            file=filename,
                            librarySha256=digest(library),
                        )
                    )
                    print(filename, rows[-1]['librarySha256'], flush=True)

        source = Path('tests/indirect.metal').read_bytes().decode('ascii')
        (work / 'indirect_source.h').write_text(
            'static const char indirect_source[] = ' + json.dumps(source) + ';\n', encoding='ascii'
        )
        guest = OUT / 'MetalGuest'
        xcrun(
            'clang',
            '-arch',
            'arm64',
            '-mmacosx-version-min=13.0',
            '-O2',
            '-fno-objc-arc',
            '-I',
            work,
            'tests/metal_guest.m',
            '-framework',
            'Metal',
            '-framework',
            'Foundation',
            '-framework',
            'QuartzCore',
            '-o',
            guest,
        )
        xcrun('lipo', guest, '-verify_arch', 'arm64')
        subprocess.run(['codesign', '--verify', '--strict', guest], check=True)
    manifest = dict(
        schema=1,
        revision=revision,
        xcode=xcode,
        target=TARGET,
        libraries=rows,
        guestSha256=digest(guest),
        guestSourceSha256=digest(Path('tests/metal_guest.m')),
    )
    (OUT / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')


if __name__ == '__main__':
    build()
