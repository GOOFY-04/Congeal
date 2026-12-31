"""Local JSON-lines worker for the Congeal desktop launcher. No shell commands."""
import argparse
import base64
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/'pebble-lab/darwin'), str(ROOT/'tools')]
from app_archive import check, extract_app  # noqa: E402
from bundle import Program, _regular  # noqa: E402
from image import arm_executable, arm_slice  # noqa: E402
import runner  # noqa: E402
import blend_render  # noqa: E402

STORE = ROOT/'target/desktop'
ENGINE = ROOT/'target/guest-engine/vectors'
DLL = ROOT/'runtime/reverse_molten.dll'
if not DLL.is_file():
    DLL = ROOT/'dist/Congeal/runtime/reverse_molten.dll'
PROFILES = ('metal', 'metalkit', 'unity-mono', 'unity-il2cpp', 'godot', 'blender',
            'gravitymark', 'unreal', 'headless')
GAME_SIZES = {'540p': ('960', '540'), '720p': ('1280', '720'), '1080p': ('1920', '1080')}
SIZED_PROFILES = ('unity-mono', 'unity-il2cpp', 'unreal')


def emit(event, **data):
    print(json.dumps(dict(event=event, **data), ensure_ascii=True, allow_nan=False),
          file=sys.__stdout__, flush=True)


def label(value):
    if not isinstance(value, str):
        return ''
    return ''.join(c for c in value if c.isprintable())[:120].strip()


def app_icon(info, paths):
    """Return 64x64 BGRA pixels from a small declared ICNS PNG, or no icon."""
    name = info.get('CFBundleIconFile')
    if not isinstance(name, str) or not 0 < len(name) <= 255 or any(c in name for c in '/\\:'):
        return ''
    # Only select from the validated bundle file table. No path construction
    # from untrusted metadata, shell icon handlers or external decoders.
    path = paths.get('Resources/'+name+('' if name.lower().endswith('.icns') else '.icns'))
    if path is None:
        return ''
    try:
        from PIL import Image
        with path.open('rb') as f:
            header = f.read(8)
            if (len(header) != 8 or header[:4] != b'icns'
                    or not 8 < int.from_bytes(header[4:], 'big') == os.fstat(f.fileno()).st_size <= 8 << 20):
                return ''
            remaining = int.from_bytes(header[4:], 'big')-8
            images = {}
            for _ in range(128):
                if not remaining:
                    break
                chunk = f.read(8)
                length = int.from_bytes(chunk[4:], 'big')
                if len(chunk) != 8 or not 8 <= length <= remaining:
                    return ''
                remaining -= length
                if chunk[:4] in (b'ic11', b'ic12', b'ic07', b'ic08', b'ic13') and 32 < length <= 384 << 10:
                    data = f.read(length-8)
                    if data[:8] == b'\x89PNG\r\n\x1a\n' and data[12:16] == b'IHDR':
                        size = int.from_bytes(data[16:20], 'big')
                        if size in (32, 64, 128, 256) and data[16:20] == data[20:24]:
                            images[size] = data
                else:
                    f.seek(length-8, os.SEEK_CUR)
            if remaining:
                return ''
        for size in (128, 64, 256, 32):
            if size in images:
                with Image.open(io.BytesIO(images[size]), formats=('PNG',)) as image:
                    if image.size != (size, size) or image.is_animated:
                        return ''
                    rgba = image.convert('RGBA').resize((64, 64), Image.Resampling.LANCZOS)
                    return base64.b64encode(rgba.tobytes('raw', 'BGRA')).decode('ascii')
    except (ImportError, OSError, ValueError, SyntaxError, OverflowError):
        pass
    return ''


def identify(app, *, icon=False, preferences=False, selected=None, fingerprint=False):
    check(app.suffix.lower() == '.app' and app.is_dir(), 'choose-app')
    prog = Program.open(app, discover=True)
    stem = prog.bundle + '/Contents/'
    paths = {p[len(stem):]: f for p, f in prog.files.items()}
    candidates = sorted(p for p, f in paths.items() if p.startswith('MacOS/') and
                        f.suffix.lower() not in ('.dylib', '.so', '.bundle') and arm_executable(f))
    if not candidates:
        candidates = prog.candidates()
    check(candidates, 'no-arm64')
    check(len(candidates) <= 256, 'too-many-entries')
    entry = prog.entry[len(stem):]
    info = prog.info
    identifier = info.get('CFBundleIdentifier')
    profile = 'metal'
    if identifier == 'com.tellusim.GravityMark' and 'MacOS/GravityMark' in candidates:
        entry, profile = 'MacOS/GravityMark', 'gravitymark'
    elif 'Frameworks/UnityPlayer.dylib' in paths:
        profile = 'unity-il2cpp' if 'Frameworks/GameAssembly.dylib' in paths else 'unity-mono'
    elif any(p.startswith('UE/') for p in paths):
        profile = 'unreal'
    elif identifier == 'org.blenderfoundation.blender':
        profile = 'blender'
    elif any(p.startswith('Resources/') and p.endswith('.pck') for p in paths):
        profile = 'godot'
    elif identifier == 'com.briangao.pebble':
        profile = 'metalkit'
    if entry not in candidates:
        entry = candidates[0] if len(candidates) == 1 else ''
    chosen = selected or entry
    extra = {}
    if preferences or fingerprint:
        check(chosen in candidates, 'choose-entry')
        if preferences or paths[chosen].stat().st_size <= 512 << 20:
            digest = entry_digest(paths[chosen])
            if preferences:
                extra['domain'] = preference_domain(paths[chosen], info, digest)
            if fingerprint:
                extra['entryDigest'] = digest
    return dict(**extra, name=label(info.get('CFBundleDisplayName')) or label(info.get('CFBundleName'))
                or label(app.stem), version=label(info.get('CFBundleShortVersionString')),
                entry=entry, candidates=candidates, profile=profile, path=str(app), files=len(paths),
                icon=app_icon(info, paths) if icon else '')


def import_zip(path, store=STORE):
    check(path.is_file() and path.suffix.lower() == '.zip', 'choose-app')
    check(0 < path.stat().st_size <= 12 << 30, 'archive-size')
    with path.open('rb') as source:
        digest = hashlib.file_digest(source, 'sha256').hexdigest()
        folder = store/'imports'/digest
        check(folder.resolve().is_relative_to(store.resolve()), 'invalid-cache')
        if folder.is_dir():
            cached = list(folder.glob('*.app'))
            if cached:
                check(len(cached) == 1 and cached[0].resolve().parent == folder.resolve(),
                      'invalid-cache')
                return cached[0]
        source.seek(0)
        return extract_app(source, folder, validate=identify,
                           progress=lambda n: emit('import', percent=n))


def probe(backend, engine):
    stdin = ['--backend', str(backend)]
    with contextlib.redirect_stdout(io.StringIO()) as data:
        runner.main(['doctor', *stdin, '--engine', str(engine)])
    result = json.loads(data.getvalue())
    adapters = []
    if result['vulkan']['ready']:
        with contextlib.redirect_stdout(io.StringIO()) as devices:
            runner.main(['devices', *stdin])
        for row in devices.getvalue().splitlines():
            index, name = row.split(' ', 1)
            adapters.append(dict(index=int(index), name=label(name)))
    result['adapters'] = adapters
    emit('doctor', **result)
    return 0 if result['ready'] else 1


def launch_args(app, entry, profile, *, windows, store, frames=0, resolution=None, shared_workers=0):
    """Construct argument vectors from a closed set of profiles, never bundle text."""
    check(profile in PROFILES, 'unknown-profile')
    check(resolution is None or (profile in SIZED_PROFILES and resolution in GAME_SIZES),
          'unsupported-resolution')
    width, height = GAME_SIZES[resolution or '540p']
    flags = ['--entry', entry, '--guest-macos', '13.0' if profile in ('gravitymark', 'metalkit') else '14.0']
    guest = []
    if profile == 'metalkit':
        flags += ['--mtk-frames', str(frames or 10000), '--mtk-window', '--no-libcxx']
    elif profile != 'headless':
        flags += ['--swapchain']
        if frames:
            flags += ['--stop-after-present', str(frames)]
    if profile.startswith('unity-'):
        flags += ['--guest-cpus', '2', '--experimental-family', '2002']
        if profile == 'unity-il2cpp':
            flags += ['--preload-dylib', 'Frameworks/GameAssembly.dylib', '--map-mib', '6144']
        else:
            flags += ['--guest-jit', '--relaxed-debug-groups', '--texture-handles', '4096',
                      '--buffer-handles', '8192']
            for lib in ('libmonobdwgc-2.0.dylib', 'libmono-native.dylib', 'libMonoPosixHelper.dylib'):
                if (app/'Contents/Frameworks'/lib).is_file():
                    flags += ['--preload-dylib', 'Frameworks/'+lib]
        for font in ('msyh.ttc', 'arial.ttf', 'arialbd.ttf'):
            path = windows/'Fonts'/font
            if path.is_file():
                flags += ['--font', str(path)]
        guest = ['-force-metal', '-screen-width', width, '-screen-height', height,
                 '-screen-fullscreen', '0', '-logFile', '-']
    elif profile == 'unreal':
        # Only the explicit four-way shared mode opts into the tested UE5 topology.
        cpus = '4' if shared_workers == 4 else '2'
        flags += ['--guest-cpus', cpus, '--experimental-family', '7', '--reserve-gib', '128', '--metal-heap-mib', '3072']
        guest = ['-windowed', f'-ResX={width}', f'-ResY={height}', '-NoSplash', '-NoSound', '-unattended', '-stdout']
    elif profile == 'blender':
        flags += ['--guest-cpus', '2', '--experimental-family', '2002']
        flags += blend_render.modules(app)
        guest = ['--factory-startup', '-noaudio', '--disable-autoexec', '--gpu-backend', 'metal',
                 '--window-geometry', '10', '10', '640', '480',
                 '--python-expr', 'import bpy; bpy.context.preferences.view.show_splash=False']
    elif profile == 'godot':
        flags += ['--experimental-family', '4', '--godot-shader-cache', str(store/'variants'),
                  '--buffer-mib', '4096', '--buffer-handles', '16384', '--texture-handles', '16384']
        rtc = 'Frameworks/libwebrtc_native.macos.template_release.universal.framework'
        if (app/'Contents'/rtc).is_dir():
            flags += ['--preload-framework', rtc]
        guest = ['--rendering-driver', 'metal', '--rendering-method', 'mobile', '--audio-driver',
                 'Dummy', '--disable-crash-handler', '--single-threaded-scene',
                 '--accessibility-driver', 'dummy', '--render-thread', 'safe']
    elif profile == 'gravitymark':
        flags += ['--no-libcxx', '--msl23', '--buffer-mib', '5120', '--texture-handles', '16384']
        guest = ('-metal -width 1920 -height 1080 -asteroids 1000000 -fullscreen 0 -temporal 1 '
                 '-vsync 0 -raster 0 -meshlet 0 -raytracing 0 -nosensors 1 -sensors 0 '
                 '-benchmark 1 -count 1 -close 1 -status 1 -times /tmp/gravitymark-times.txt').split()
    return [*flags, str(app), '--', *guest]


def stop_reason(data):
    """Allow only fixed diagnostic categories to cross into the UI."""
    proc = next(iter(data.get('processes', [])), {})
    stop = data.get('stop') or proc.get('stop') or {}
    kind = stop.get('kind')
    if kind in ('UnresolvedImport', 'AppKitEventLoop', 'GuestTimeout', 'MemoryError'):
        return kind
    categories = {stop.get('backendCategory'), stop.get('pipelineCategory')}
    if categories & {'OutOfDeviceMemory', 'OUT_OF_DEVICE_MEMORY'}:
        return 'gpu-memory'
    if 'OUT_OF_HOST_MEMORY' in categories:
        return 'MemoryError'
    if categories & {'DeviceLost', 'DEVICE_LOST'}:
        return 'gpu-lost'
    if 'pipelineCategory' in stop:
        return 'shader'
    if 'backendCategory' in stop:
        return 'metal'
    if stop.get('operation') == 'strings_abi._graphemes':
        return 'text-runtime'
    if kind == 'NotImplementedError':
        return 'missing-api'
    return 'unknown'


def scheduler_args(flags, workers, shared, native):
    """Keep profile-specific guest CPU counts separate from host workers."""
    check(workers in (1, 2, 4), 'invalid-workers')
    args = ['--native-imports'] if native else []
    if shared:
        check(workers > 1 and native, 'shared-unavailable')
        args.append('--shared-workers')
    if workers > 1:
        args += ['--parallel-workers', str(workers)]
        if '--guest-cpus' not in flags:
            args += ['--guest-cpus', str(workers)]
    return args


def scheduler_stats(data):
    stats = data.get('parallel', {})
    fields = ('maxConcurrentEngines', 'sharedSlices', 'sharedFallbacks', 'committedSlices',
              'replayedSlices', 'mappedRounds', 'mappedHeapRounds', 'peakHeapMappings',
              'nativeRounds', 'sparseTouches', 'overlapSeconds', 'jitRounds', 'jitChecks',
              'jitRetirements', 'sharedBuildSeconds', 'sharedBlocks', 'largeOverlapSeconds')
    result = {key: stats.get(key, 0) for key in fields}
    # The desktop scheduler has at most four engines. Only forward numeric
    # buckets and totals, never arbitrary report objects or thread metadata.
    for key in ('largeEngineWidthNanoseconds', 'privateWorkerCPUNanoseconds'):
        numbers = stats.get(key)
        if not isinstance(numbers, list) or len(numbers) > 4 or not all(
                type(n) is int and 0 <= n <= 2**63-1 for n in numbers):
            continue
        if key == 'privateWorkerCPUNanoseconds':
            result['workerCPUNanoseconds'] = sum(numbers)
        else:
            for width, value in enumerate(numbers, 1):
                result[f'largeWidth{width}Nanoseconds'] = value
    return result


def average_fps(data):
    """Use only measured intervals between presentations. Exclude startup."""
    n, duration = data.get('presents', 0), data.get('presentationSeconds', 0)
    return round((n-1)/duration, 2) if n >= 3 and duration >= .2 else None


class LiveRate:
    """One rolling, bounded sample per progress tick. Never count app loading."""

    def __init__(self):
        self.last = None

    def sample(self, frames, now):
        before, self.last = self.last, (frames, now)
        if before and frames >= before[0] > 0 and now-before[1] >= .25:
            return round((frames-before[0])/(now-before[1]), 2)
        return None


def entry_digest(path):
    """Match the ARM64 slice used by the runner, including universal apps."""
    length = path.stat().st_size
    check(32 <= length <= 512 << 20, 'preferences-invalid')
    digest = hashlib.sha256()
    with path.open('rb') as f:
        off, size = arm_slice(f.read(8 + 64 * 32), length)
        f.seek(off)
        while size:
            block = f.read(min(size, 1 << 20))
            check(block, 'preferences-invalid')
            digest.update(block)
            size -= len(block)
    return digest.hexdigest()


def preference_domain(path, info, digest=None):
    import guest_defaults
    return guest_defaults.application(digest or entry_digest(path), info)


def preference_key(metadata, entry, profile):
    """Do not use a guest name as a host path. Check the file's own domain on load."""
    check(profile in ('unity-mono', 'unity-il2cpp') and profile == metadata['profile']
          and entry in metadata['candidates'], 'preferences-profile')
    identity = [os.path.normcase(metadata['path']), metadata['version'], entry, profile, metadata['domain']]
    return hashlib.sha256(json.dumps(identity, separators=(',', ':')).encode()).hexdigest()


@contextlib.contextmanager
def preference_files(store, key):
    """One writer per app. The OS releases the lock even if the worker is killed."""
    directory = store/'preferences'
    directory.mkdir(parents=True, exist_ok=True)
    check(_regular(store) and _regular(directory), 'preferences-invalid')
    dest, lock = (directory/(key+suffix) for suffix in ('.json', '.lock'))
    for path in (lock, dest):
        if os.path.lexists(path):
            check(_regular(path) and path.is_file() and path.stat().st_nlink == 1, 'preferences-invalid')
    with lock.open('a+b') as guard:
        guard.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(guard.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise ValueError('preferences-busy') from None
        temp = directory/(key+'.'+uuid.uuid4().hex+'.json')
        try:
            yield dest, temp
        finally:
            temp.unlink(missing_ok=True)


def with_preferences(store, metadata, entry, profile, run):
    """Only publish a complete, validated snapshot after a successful close."""
    import guest_defaults
    key = preference_key(metadata, entry, profile)
    with preference_files(store, key) as (dest, temp):
        extra = ['--export-defaults', str(temp)]
        old = None
        if dest.exists():
            try:
                _, old = guest_defaults.read(dest, metadata['domain'])
            except (OSError, ValueError):
                raise ValueError('preferences-invalid') from None
            extra += ['--import-defaults', str(dest)]
        code, data = run(extra)
        if code or data.get('status') not in ('window-closed', 'cancelled', 'guest-exited'):
            return code, data
        first = data['processes'][0]
        if data.get('status') == 'guest-exited':
            check(data.get('exitCode') == 0, 'preferences-invalid')
        check(first.get('importedDefaults') == old, 'preferences-invalid')
        check(temp.is_file() and _regular(temp) and temp.stat().st_nlink == 1, 'preferences-invalid')
        try:
            _, saved = guest_defaults.read(temp, metadata['domain'])
        except (OSError, ValueError):
            raise ValueError('preferences-invalid') from None
        check(first.get('exportedDefaults') == saved, 'preferences-invalid')
        temp.replace(dest)
        return code, data


def execute(opts, metadata):
    profile = opts.profile or metadata['profile']
    entry = opts.entry or metadata['entry']
    check(entry in metadata['candidates'], 'choose-entry')
    check(0 <= opts.frames <= 10000, 'invalid-frame-count')
    check(not opts.gpu or (opts.gpu.isdecimal() and int(opts.gpu) < 16), 'invalid-adapter')
    app = Path(metadata['path'])
    report = STORE/'reports'/(time.strftime('%Y%m%d-%H%M%S-') + uuid.uuid4().hex[:12]+'.json')
    report.parent.mkdir(parents=True, exist_ok=True)
    for env, folder in [('RM_METALLIB_CACHE', 'geekbench/cache'), ('RM_PIPELINE_CACHE', 'gravitymark/pipeline-cache')]:
        cache = ROOT/'target'/folder
        cache.mkdir(parents=True, exist_ok=True)
        os.environ.setdefault(env, str(cache))
    render = None
    if opts.blend is not None:
        check(metadata['profile'] == profile == 'blender' and entry == metadata['entry'] and
              not (opts.frames or opts.resolution or opts.keep_preferences), 'invalid-project')
        render = STORE/'renders'/report.with_suffix('.png').name
        flags = blend_render.arguments(app, entry, opts.blend, render, STORE, opts.samples or 16)
        render.parent.mkdir(parents=True, exist_ok=True)
    else:
        check(opts.samples is None, 'invalid-project')
        flags = launch_args(app, entry, profile, windows=Path(os.environ['SystemRoot']),
                            store=STORE, frames=opts.frames, resolution=opts.resolution,
                            shared_workers=opts.workers if opts.shared_workers else 0)
    args = ['run', '--backend', str(opts.backend), '--engine', str(opts.engine), '--gpu', opts.gpu,
            '--high-qos', '--prefer-performance-cores', '--progress', '1', '--timeout', '7200',
            '--quiet', '--report', str(report)]
    from host_tools import helper_status, shared_engine_available
    native = helper_status('guest_gate') in ('cached', 'build-on-demand')
    args += scheduler_args(flags, opts.workers, opts.shared_workers, native)
    if opts.shared_workers:
        runner.load_engine(opts.engine)
        check(shared_engine_available(sparse='--reserve-gib' in flags), 'shared-unavailable')
    # Peek at the private parent pipe without starting a blocking CRT read.
    # The launcher owns this input and the guest receives no stdin.
    if opts.control:
        import ctypes as ct
        import msvcrt
        handle = msvcrt.get_osfhandle(sys.stdin.fileno())
        peek = ct.WinDLL('kernel32', use_last_error=True).PeekNamedPipe
        peek.argtypes = [ct.c_void_p, ct.c_void_p, ct.c_uint32, ct.c_void_p,
                         ct.POINTER(ct.c_uint32), ct.c_void_p]
        peek.restype = ct.c_int

    rate = LiveRate()

    def progress(data):
        if opts.control:
            pending = ct.c_uint32()
            if not peek(handle, None, 0, None, ct.byref(pending), None) or pending.value:
                return False
        stats = scheduler_stats(data)
        data = {k: v for k, v in data.items() if k not in ('parallel', 'presentationSeconds')}
        emit('progress', **data, **stats, fps=rate.sample(data['frames'], time.monotonic()))
        return True

    def run(extra):
        emit('starting', profile=profile, report=str(report), entryDigest=metadata.get('entryDigest', ''))
        with open(os.devnull, 'w') as sink, contextlib.redirect_stdout(sink):
            code = runner.main([*args, *extra, *flags], on_progress=progress)
        check(report.exists(), 'launch-failed')
        return code, json.loads(report.read_text(encoding='utf-8'))

    if opts.keep_preferences:
        check(not opts.frames, 'preferences-profile')
        code, data = with_preferences(STORE, metadata, entry, profile, run)
    else:
        code, data = run([])
    first = next(iter(data.get('processes', [])), {})
    summary = {k: first.get(k, 0) for k in ('draws', 'dispatches', 'presents', 'submissions')}
    summary['frames'] = max(summary['presents'], first.get('viewCapture', {}).get('frames', 0))
    if opts.keep_preferences and not code and 'exportedDefaults' in first:
        summary['savedPreferences'] = first['exportedDefaults']['keys']
        summary['loadedPreferences'] = first.get('importedDefaults', {}).get('keys', 0)
    if render is not None and not code and data.get('status') != 'cancelled':
        check(blend_render.verified(data, render), 'render-failed')
        png = first['exportedPNG']
        summary.update(rendered=str(render), renderSha256=png['sha256'], renderWidth=png['width'],
                       renderHeight=png['height'],
                       samples=opts.samples or 16, renderMSL=next(iter(first.get('mslVersions', {})), ''))
    swap = first.get('swapchain', {})
    summary['swapchain'] = swap.get('frames', 0)
    if summary['swapchain']:
        summary.update(swapWidth=swap.get('width', 0), swapHeight=swap.get('height', 0),
                       drawableWidth=swap.get('drawableWidth', 0), drawableHeight=swap.get('drawableHeight', 0))
    if profile in SIZED_PROFILES:
        w, h = GAME_SIZES[opts.resolution or '540p']
        summary.update(requestedWidth=int(w), requestedHeight=int(h))
    for key in ('guestBlockVisits', 'gpuTimedBatches', 'backendBatches', 'waitNanoseconds', 'hostThreadNanoseconds'):
        if key in first:
            summary[key] = first[key]
    emit('finished', **summary, **scheduler_stats(first), status=data.get('status', 'unknown'), exitCode=code,
         guestCPUs=data.get('guestCPUs', 1),
         fps=average_fps(first), reason=stop_reason(data), report=str(report),
         elapsedSeconds=data.get('elapsedSeconds', 0), gpuNanoseconds=first.get('gpuNanoseconds', 0),
         presentationSeconds=first.get('presentationSeconds', 0), guestThreads=first.get('guestThreads', 0),
         versionFallbacks=first.get('versionFallbacks', 0), pipelineFailures=first.get('pipelineFailures', 0))
    return code


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument('action', choices=['doctor', 'inspect', 'run'])
    p.add_argument('app', nargs='?', type=Path)
    p.add_argument('--backend', type=Path, default=DLL if DLL.exists() else runner.BACKEND)
    p.add_argument('--engine', type=Path, default=ENGINE)
    p.add_argument('--gpu', default='')
    p.add_argument('--entry')
    p.add_argument('--profile', choices=PROFILES)
    p.add_argument('--resolution', choices=tuple(GAME_SIZES))
    p.add_argument('--workers', type=int, default=1, choices=(1, 2, 4))
    p.add_argument('--shared-workers', action='store_true')
    p.add_argument('--frames', type=int, default=0)
    p.add_argument('--keep-preferences', action='store_true')
    p.add_argument('--remember-entry', action='store_true')
    p.add_argument('--expect-entry', help='require this saved ARM64 SHA-256 before quick launch')
    p.add_argument('--control', action='store_true')
    p.add_argument('--blend', type=Path, help='render the current frame of a trusted Blender project')
    p.add_argument('--samples', type=int, choices=(4, 16, 64))
    opts = p.parse_args(argv)
    try:
        check(opts.action == 'run' or (opts.blend is None and opts.samples is None), 'invalid-project')
        if opts.action == 'doctor':
            return probe(opts.backend, opts.engine)
        check(opts.app is not None, 'choose-app')
        path = opts.app.resolve(strict=True)
        if opts.action == 'inspect' and path.suffix.lower() == '.zip':
            path = import_zip(path)
        result = identify(path, icon=opts.action == 'inspect', selected=opts.entry,
                          preferences=opts.action == 'run' and opts.keep_preferences,
                          fingerprint=opts.action == 'run' and (opts.remember_entry or opts.expect_entry is not None))
        if opts.expect_entry is not None:
            check(opts.expect_entry and result.get('entryDigest') == opts.expect_entry, 'entry-changed')
        if opts.action == 'inspect':
            emit('bundle', **result)
            return 0
        return execute(opts, result)
    except Exception as error:
        known = {'invalid-project', 'render-failed', 'choose-app', 'no-arm64', 'too-many-entries',
                 'choose-entry', 'entry-changed', 'invalid-adapter', 'invalid-frame-count', 'invalid-cache',
                 'unsupported-resolution', 'archive-size', 'insufficient space for app',
                 'shared-unavailable', 'shared-profile', 'invalid-workers',
                 'preferences-busy', 'preferences-profile', 'preferences-invalid',
                 'choose an archive containing one application', 'expanded bundle exceeds import budget'}
        message = str(error)
        emit('error', code=message if message in known else
             'missing-file' if isinstance(error, FileNotFoundError) else
             'invalid-archive' if opts.app and opts.app.suffix.lower() == '.zip' else
             'invalid-app' if opts.action == 'inspect' else 'launch-failed')
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
