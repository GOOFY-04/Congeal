"""Assemble a private, relocatable Windows test folder from local Congeal builds."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[1]
DARWIN = ROOT/'pebble-lab/darwin'
sys.path.insert(0, str(DARWIN))
from host_tools import build_helper  # noqa: E402

PYTHON = 'python-3.14.11-embed-amd64.zip'
PACKAGES = {
    'regex-2026.12.25-cp314-cp314-win_amd64.whl': '21dc4fb40325d31f3e7ed56722f8660e75e6f75c00f7a7abc58315b52be20ae2',
    PYTHON: '52b9775fe08eb7344068fb2ea161482cd78fdccbbe921603271cd60aaaec5964',
    'pillow-13.0.0-cp314-cp314-win_amd64.whl': 'f7cbb7a64e7ec664775195e4f81923bc8a93d9451b963f844e59118f63147a7a',
    'numpy-2.6.0-cp314-cp314-win_amd64.whl': '5b527e3b2b601d6c9cd38ff18bdc06c8a78f22d79f2c691044d0e21302c57774',
}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def pinned(cache, name, download):
    path = cache/name
    if download and not path.exists():
        if name == PYTHON:
            url = 'https://www.python.org/ftp/python/3.14.11/' + name
        else:
            key, version, _ = name.split('-', 2)
            with urllib.request.urlopen(f'https://pypi.org/pypi/{key}/{version}/json', timeout=60) as f:
                info = json.load(f)
            url, = (p['url'] for p in info['urls'] if p['filename'] == name
                    and p['digests']['sha256'] == PACKAGES[name] and not p['yanked'])
            require(url.startswith('https://files.pythonhosted.org/'), 'invalid package source')
        cache.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=cache) as tmp:
            temp = Path(tmp)/name
            with urllib.request.urlopen(url, timeout=120) as response, temp.open('xb') as f:
                shutil.copyfileobj(response, f)
            require(digest(temp) == PACKAGES[name], 'unexpected download for ' + name)
            temp.rename(path)
    require(path.is_file() and digest(path) == PACKAGES[name], 'missing or invalid package ' + name)
    return path


def copy(source, destination):
    require(source.is_file() and not destination.exists(), 'missing input or duplicate ' + source.name)
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, destination)
    require(digest(source) == digest(destination), 'copy failed for ' + source.name)


INVENTORY = 'local-files.json'
WRITABLE = {'target/desktop', 'target/gravitymark/pipeline-cache', 'target/geekbench/cache'}


def inventory(out):
    """Enumerate the installed tree, never paths supplied by the manifest."""
    files = {}
    folders = [out]
    while folders:
        folder = folders.pop()
        for path in sorted(folder.iterdir()):
            name = path.relative_to(out).as_posix()
            attrs = path.lstat()
            require(not stat.S_ISLNK(attrs.st_mode) and
                    not (getattr(attrs, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT),
                    'unexpected link in installation')
            if stat.S_ISDIR(attrs.st_mode):
                if name not in WRITABLE:
                    folders.append(path)
            else:
                require(stat.S_ISREG(attrs.st_mode), 'unexpected special file')
                if name != INVENTORY:
                    files[name] = digest(path)
    require(all(path in files for path in ('Congeal.exe', 'runtime/python/python.exe',
                                          'runtime/reverse_molten.dll', 'tools/app_launch.py', 'tools/blend_render.py')),
            'incomplete installation')
    return files


def check_files(out):
    # Local integrity check for missing files and accidental drift, not
    # authentication of an untrusted copy of the folder.
    actual = inventory(out)
    record = out/INVENTORY
    require(record.is_file() and record.stat().st_size < 2**22, 'missing or invalid inventory')
    expected = json.loads(record.read_text(encoding='utf-8'))
    require(expected == actual, 'installed files differ from local inventory')


def install(out, cache, backend, download=False):
    require(not out.exists(), 'choose a new output folder')
    packages = [pinned(cache, name, download) for name in PACKAGES]
    bridge = DARWIN.parent/'build'
    engine = ROOT/'target/guest-engine/vectors'
    standard = ['tools/app_launch.py', 'tools/app_archive.py', 'tools/blend_render.py', 'congeal.py',
                'LICENSE', 'THIRD_PARTY.md', 'docs/Desktop.md', 'docs/ARM64-Parallel.md',
                'docs/Launcher.md', 'docs/Game-Engines.md', 'docs/Unity-Metal.md']
    sources = [(ROOT/p, out/p) for p in standard]
    for file in (ROOT/'licenses').rglob('*'):
        if file.is_file():
            sources.append((file, out/file.relative_to(ROOT)))
    for file in DARWIN.iterdir():
        if (file.is_file() and file.suffix in ('.py', '.c', '.h') and not file.stem.startswith('test_')
                and file.stem not in ('check', 'guest', 'native_cases', 'world_probe')):
            sources.append((file, out/file.relative_to(ROOT)))
    for filename in ('libc++.1.dylib', 'swiftCore.dll'):
        sources.append((bridge/filename, out/'pebble-lab/build'/filename))
    for filename in ('guest_gate.c', 'slice_clock.c', 'pixel_stats.c'):
        file = build_helper(DARWIN/filename)
        sources.append((file, out/'pebble-lab/build'/file.name))
    for filename in ('libwinpthread-1.dll', 'libgcc_s_seh-1.dll', 'unicorn.dll'):
        sources.append((engine/filename, out/'target/guest-engine/vectors'/filename))
    for filename in ('reverse_molten.dll', 'congeal-stage.exe'):
        sources.append((backend/filename, out/'runtime'/filename))
    for path in (bridge/'deps/unicorn').rglob('*.py'):
        sources.append((path, out/path.relative_to(ROOT)))
    for name in ('METADATA', 'WHEEL'):
        src = bridge/'deps/unicorn-2.1.4.dist-info'/name
        sources.append((src, out/src.relative_to(ROOT)))
    for source, _ in sources:
        require(source.is_file(), 'missing input ' + source.name)
    subprocess.run(['dotnet', 'publish', str(ROOT/'desktop/Congeal.csproj'), '-r', 'win-x64',
                    '-c', 'Release', '--self-contained', 'true', '-p:TargetLatestRuntimePatch=true',
                    '-p:RuntimeFrameworkVersion=8.0.34', '--nologo', '-o', str(out)], cwd=ROOT, check=True)
    for source, destination in sources:
        copy(source, destination)
    python = out/'runtime/python'
    for package in packages:
        # Only the pinned binary archives above. Never unpack a
        # user-supplied guest with this function.
        with zipfile.ZipFile(package) as archive:
            archive.extractall(python)
    require((python/'python314._pth').is_file(), 'expected isolated Python')
    files = inventory(out)
    (out/INVENTORY).write_text(json.dumps(files, indent=2, sort_keys=True)+'\n', encoding='utf-8')
    verify(out)
    print('Ready for local use', len(files), 'files')


def verify(out):
    """Check isolation, CPU execution and Vulkan enumeration against only this folder."""
    check_files(out)
    system = Path(os.environ['SystemRoot'])
    env = {k: v for k, v in os.environ.items()
           if not k.upper().startswith(('PYTHON', 'CONGEAL_', 'LIBUNICORN', 'RM_', 'DOTNET_'))}
    env['PATH'] = os.pathsep.join(map(str, (system/'System32', system)))
    python = out/'runtime/python/python.exe'
    cmd = [str(python), '-I', '-B', '-X', 'utf8']
    subprocess.run([*cmd, '-c', 'import numpy, PIL.Image, ctypes, regex; '
                    'ctypes.CDLL("pebble-lab/build/swiftCore.dll")'], env=env, cwd=out, check=True)
    output = subprocess.check_output([*cmd, 'tools/app_launch.py', 'doctor'], env=env, cwd=out,
                                     encoding='utf-8', timeout=60)
    info = json.loads(output)
    require(info['ready'] and info['cpu']['engineSha256'] == digest(out/'target/guest-engine/vectors/unicorn.dll')
            and info['timedSlices'] == info['optional']['nativeImports'] == 'cached'
            and info['optional']['guestLibcxx'] and info['optional']['pillow']
            and info['optional'].get('sharedWorkers') and info['adapters'],
            'portable runtime did not pass the offline probe')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', required=True, type=Path)
    parser.add_argument('--cache', type=Path, default=ROOT/'target/desktop/packages')
    parser.add_argument('--backend-dir', type=Path, default=ROOT/'target/release')
    parser.add_argument('--download', action='store_true', help='fetch missing pinned Python archives')
    parser.add_argument('--verify-only', action='store_true')
    opts = parser.parse_args()
    if opts.verify_only:
        verify(opts.out.resolve(strict=True))
        print('Verified local files, isolated runtime and GPU probe')
    else:
        install(opts.out.resolve(), opts.cache.resolve(), opts.backend_dir.resolve(), opts.download)


if __name__ == '__main__':
    main()
