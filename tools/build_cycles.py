"""Reproduce one Cycles Metal request from Blender's unmodified public headers."""
import argparse
from hashlib import sha256
from pathlib import Path
import re
import shutil
import sys

# Blender 4.5.18 ARM64, factory cube, Cycles adaptive compilation, Apple
# device profile, macOS 13. No user-provided source or captures are needed.
SOURCE = 'c4a3f3a1375dffb9ee5f45efa006392c807da68b60a9b315f608e119cd477529'
PREAMBLE = b"""#define __KERNEL_FEATURES__ 1073742851
#define __KERNEL_LOCAL_ATOMIC_SORT__
#define __KERNEL_METAL_APPLE__
#define WITH_NANOVDB
#define __KERNEL_METAL_MACOS__ 13
#define __KERNEL_METAL_TARGET_CPU_ARM64__

"""
INCLUDE = re.compile(rb'^#\s*include\s+"([^"]+)"')


def factory_source(cycles):
    """Expand quoted includes with Cycles' source-relative line markers."""
    root = (cycles/'source').resolve(strict=True)
    once, expanded = set(), {}

    def expand(path):
        if path in once:
            return b''
        if path in expanded:
            return expanded[path]
        full = (cycles/path).resolve(strict=True)
        if root not in full.parents:
            raise ValueError('include outside Cycles source')
        raw = full.read_bytes()
        if b'#pragma once' in raw:
            once.add(path)
            raw = raw.replace(b'#pragma once', b'//prgma once', 1)
        lines = raw.split(b'\n')
        for i, line in enumerate(lines):
            include = INCLUDE.match(line)
            if include:
                name = include[1].decode('ascii')
                nested = Path('source')/name
                if not (cycles/nested).is_file():
                    nested = path.parent/name
                if not (cycles/nested).is_file():
                    continue
                lines[i] = (f'#line 1"{nested.as_posix()}"\n'.encode() + expand(nested)
                            + f'\n#line {i+1}"{path.as_posix()}"'.encode())
        expanded[path] = b'\n'.join(lines)
        return expanded[path]

    entry = Path('source/kernel/device/metal/kernel.metal')
    return (PREAMBLE + f'#line 1"{entry.as_posix()}"\n'.encode() + expand(entry)
            + b'\n#line 2"source"\n')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--app', type=Path, required=True)
    parser.add_argument('--out', type=Path, help='new output directory for the macOS compiler')
    opts = parser.parse_args()
    cycles = opts.app/'Contents/Resources/4.5/scripts/addons_core/cycles'
    source = factory_source(cycles)
    if sha256(source).hexdigest() != SOURCE:
        raise ValueError('expected the exact Cycles 4.5.18 factory kernel')
    print('Verified Cycles source', SOURCE)
    if not opts.out:
        return
    if sys.platform != 'darwin':
        raise ValueError('compilation requires Xcode')
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from compile_requests import checked_directory, compile_one, publish
    from metal_requests import request_key

    out = checked_directory(opts.out)
    spec = dict(sha256=SOURCE, version='3.0', fastMath=True, definitions=[])
    key = request_key(SOURCE, '3.0', True, [])
    library = compile_one(spec, source)
    result = publish(out, {key: (spec, source)}, [library])
    # Keep the license package and attribution with the generated library.
    shutil.copytree(cycles/'license', out/'Cycles-licenses')
    notices = sorted({s.strip() for s in source.decode('utf8').splitlines()
                      if 'SPDX-FileCopyrightText:' in s or 'SPDX-License-Identifier:' in s})
    (out/'NOTICE.txt').write_text(
        'Built from the public Blender 4.5.18 macOS arm64 release.\n'
        'https://download.blender.org/release/Blender4.5/\n'
        'The factory kernel uses expanded includes and Metal device defines.\n'
        'See Cycles-licenses for the upstream terms.\n\n' + '\n'.join(notices) + '\n',
        encoding='utf8')
    print('Verified Metal 3.0 manifest', result['sha256'])


if __name__ == '__main__':
    main()
