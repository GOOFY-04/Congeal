"""Compile trusted, privately captured Metal requests with Xcode or the Windows tools."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'pebble-lab/darwin'))
from image import require  # noqa: E402
from metal_manifest import check_library, load  # noqa: E402
from capture_directory import checked_directory, new_directory  # noqa: E402
from metal_requests import MAX_BYTES, read_requests  # noqa: E402
from msl import TARGET, _MAX_METALLIB, compile_flags, compiler_directory, write_source  # noqa: E402


def tool(name):
    if sys.platform == 'darwin':
        return ['xcrun', '--sdk', 'macosx', name]
    require(sys.platform == 'win32', 'requires macOS with Xcode or Windows with Metal tools')
    directory = compiler_directory()
    require(directory.is_absolute(), 'expected an absolute Metal tool directory')
    return [directory/(name+'.exe')]


def compile_one(request, source, *, target=TARGET, empty=False):
    flags = compile_flags(source, request['version'], request['fastMath'], request['definitions'],
                          target=target)
    with tempfile.TemporaryDirectory() as temp:
        directory = Path(temp)
        write_source(directory, source)
        for name, args in (('metal', flags), ('metallib', ['shader.air', '-o', 'shader.metallib'])):
            status = subprocess.run([*tool(name), *args], cwd=directory, timeout=90, capture_output=True,
                                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            # A compiler diagnostic can contain source excerpts or local paths.
            require(not status.returncode, f'{name} failed for MSL {request["version"]} ({status.returncode})')
        library = directory/'shader.metallib'
        require(0 < library.stat().st_size <= _MAX_METALLIB, 'oversized Metal library')
        data = library.read_bytes()
        check_library(data, request['version'], target=target, empty=empty)
        return data


def build(index, expected, destination, reuse=None, reuse_digest=None):
    destination = checked_directory(destination)
    requests = read_requests(index, expected)
    require(bool(reuse) == bool(reuse_digest), 'supply both reuse manifest and digest')
    available = load(reuse, reuse_digest, allow_archive=False) if reuse else {}
    binaries = (available[key] if key in available else compile_one(req, src)
                for key, (req, src) in requests.items())
    return publish(destination, requests, binaries, reused=len(requests.keys() & available.keys()))


def publish(destination, requests, binaries, *, reused=0, archive_target=None, target=TARGET):
    total = 0
    rows, libraries = [], []
    # The system Python on the reference Mac can predate zip(strict=True).
    binaries = iter(binaries)
    for key in requests:
        data = next(binaries, None)
        require(data is not None, 'missing compiled library')
        request, _ = requests[key]
        total += len(data)
        require(total <= MAX_BYTES, 'Metal library budget exceeded')
        filename = f'library-{len(rows):04d}.metallib'
        libraries.append((filename, data))
        row = dict(sha256=key[0], version=request['version'], fastMath=key[2],
                   file=filename, librarySha256=sha256(data).hexdigest())
        if request.get('empty'):
            require(not archive_target, 'empty libraries cannot be system archives')
            row['empty'] = True
        if len(key) == 5:
            row['macroSha256'] = key[4]
        rows.append(row)
    require(next(binaries, None) is None, 'unexpected compiled library')
    # A compiler error leaves no partial set. Publish the manifest last.
    out = new_directory(destination)
    for filename, data in libraries:
        with (out/filename).open('xb') as f:
            f.write(data)
    manifest = out/'manifest.json'
    doc = dict(schema=2, target=target, libraries=rows)
    if archive_target:
        doc.update(schema=3, kind='metal-binary-archive', target=archive_target)
    raw = (json.dumps(doc, indent=2)+'\n').encode()
    with manifest.open('xb') as f:
        f.write(raw)
    digest = sha256(raw).hexdigest()
    require(load(manifest, digest).keys() == requests.keys(), 'manifest round trip failed')
    return dict(sha256=digest, libraries=len(rows), reused=reused)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('index', type=Path, help='trusted requests.json file')
    parser.add_argument('--sha256', required=True, help='expected capture index digest')
    parser.add_argument('--out', type=Path, required=True, help='new library directory')
    parser.add_argument('--reuse', type=Path, help='reuse exact variants from an existing trusted manifest')
    parser.add_argument('--reuse-sha256', help='expected digest of that manifest')
    opts = parser.parse_args()
    try:
        result = build(opts.index, opts.sha256, opts.out, opts.reuse, opts.reuse_sha256)
    except (OSError, ValueError, TypeError, subprocess.SubprocessError) as exc:
        print('FAIL', str(exc) if type(exc) is ValueError else type(exc).__name__, file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
