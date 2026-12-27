"""Run the unmodified GravityMark 1.89 macOS arm64 bundle on the Windows Metal bridge.

The startup gate checks an actual GPU readback. It never treats a loading
screen or the app title as a benchmark result. Use only trusted inputs.
"""

import argparse
import hashlib
import json
from pathlib import Path
import re
import struct
import sys
import time
import zipfile

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'target/gravitymark'
sys.path.insert(0, str(ROOT / 'pebble-lab/darwin'))
from runner import BASE, open_guest  # noqa: E402
from image import get, span, require  # noqa: E402
from PIL import Image  # noqa: E402
from gravitymark_result import verified_metrics  # noqa: E402

CWD = '/Applications/GravityMark_1.89.app/Contents/MacOS'
ARGV = [
    CWD + '/GravityMark',
    *(
        '-metal -width 1920 -height 1080 -asteroids 1000000 -fullscreen 0 -temporal 1 -vsync 0 '
        '-raster 0 -meshlet 0 -raytracing 0 -nosensors 1 -sensors 0 -benchmark 1 -count 1 -close 1'
    ).split(),
]
TIMES = '/tmp/gravitymark-times.txt'
BENCHMARK_ARGV = [*ARGV, '-status', '1', '-times', TIMES]
EXPECTED = {
    'MacOS/GravityMark': '3dfbcf93aee88beaaa71278d5931de939f73307081bff1899b4e8a69b5006fc0',
    'MacOS/libTellusim_arm64.dylib': '062ecf052e2097d52e5e2736750dd34222fac57ebc4b9ba968d1a708fc4290d0',
    'data.zip': '03aaed1da2f19261d292d097d394fb1d1bd81699367242e0ee1f2ab334e08534',
    'browser.zip': 'c9f7b919b8c570ce85cdf5104d462229e266bb6b7028fb5ac9858e236bd32657',
}

# Regression marker from the original 1.89 request that failed with Access(HandleUse).
# It is used only to inspect the report, never to select a compiler or modify a shader.
DEFERRED_LIGHT = '14899337d328418f0a53f9bee0f22f270c1b324de843c430778cb79260439e89'


def deferred_light_status(records):
    matches = [
        (i, c, p)
        for i, c in enumerate(records, 1)
        if c['sha256'] == DEFERRED_LIGHT and 'optimization' not in c
        for p in c.get('compute', ())
        if p['function'] == 'compute_main'
    ]
    return dict(
        sha256=DEFERRED_LIGHT,
        requests=[i for i, _, _ in matches],
        ready=bool(matches) and all(c['accepted'] and p['ready'] for _, c, p in matches),
    )


def hashes(contents):
    result = {}
    for name in EXPECTED:
        with (contents / name).open('rb') as stream:
            result[name] = hashlib.file_digest(stream, 'sha256').hexdigest()
    return result


def code_pages(raw):
    """Check the embedded SHA-256 page table, without asserting signer trust."""
    offset = 32
    for _ in range(get(raw, 0, '8I')[4]):
        cmd, size = get(raw, offset, 'II')
        if cmd == 0x1D:
            loc, n = get(raw, offset + 8, 'II')
            sig = span(raw, loc, n)
            magic, length, entries = struct.unpack_from('>3I', sig)
            require(magic == 0xFADE0CC0 and length <= n, 'invalid signature container')
            for i in range(entries):
                kind, start = struct.unpack_from('>2I', sig, 12 + 8 * i)
                if kind != 0:
                    continue
                magic, _, _, _, table, _, _, count, end, width, alg, _, page = struct.unpack_from(
                    '>9I4B', sig, start
                )
                require(
                    magic == 0xFADE0C02
                    and alg == 2
                    and width == 32
                    and page == 12
                    and end == loc
                    and count == (end + 4095) // 4096,
                    'unexpected CodeDirectory',
                )
                for j in range(count):
                    digest = hashlib.sha256(raw[j * 4096 : min(end, (j + 1) * 4096)]).digest()
                    require(digest == span(sig, start + table + width * j, width), 'code page mismatch')
                return count
        offset += size
    raise ValueError('missing code signature')


def failed_record(vm, exception):
    """Describe the last encoder and its bound resources without serializing handles."""
    match = re.search(r'command (\d+) \(opcode (\d+)\)', str(exception))
    if not match:
        return None
    index, opcode = map(int, match.groups())
    current = []
    for cmd in vm.encoder.active:
        state = vm.objects[cmd][1]
        records = state['records']
        if not state['status'] and index < len(records) and records[index].op == opcode:
            current.append(records)
    if len(current) != 1:
        return None
    records = current[0]
    start = next((i for i in range(index, -1, -1) if records[i].op in (1, 2, 3)), 0)
    while start and records[start-1].op == 47:
        start -= 1
    textures = {h: vm.objects[ptr][1] for ptr, h in vm.metal_abi.textures.items()}
    buffers = {b['handle']: b['size'] for b in vm.metal_abi.buffers.values()}
    def summary(i):
        rec = records[i]
        item = dict(index=i, op=rec.op, slot=rec.slot)
        if rec.op in (3, 47):
            item.update(level=rec.args[2], slice=rec.args[11])
        for name, handle in (('a', rec.a), ('b', rec.b)):
            if handle in textures:
                tex = textures[handle]
                item[name] = {k: tex[k] for k in ('pixelFormat', 'width', 'height', 'mipmapLevelCount',
                                                 'textureType', 'arrayLength', 'usage') if k in tex}
            elif handle in buffers:
                item[name] = dict(bufferBytes=buffers[handle])
        return item
    window = sorted(set(range(start, min(start+10, index+1))) | set(range(max(start, index-32), index+1)))
    return dict(index=index, opcode=opcode, count=len(records), context=[summary(i) for i in window])


class FrameCaptured(Exception):
    """Stop this diagnostic run only after the drawable has been read back."""


class ProgressLog(bytearray):
    """Report only known milestones, never arbitrary guest console text."""
    stages = (b'Creating SceneManager', b'Creating RenderManager', b'Creating Scene',
              b'Creating 1,000,000 Asteroids', b'Updating Scene',
              b'Starting 1920x1080 Metal Benchmark', b'Resizing 1920x1080 frame',
              b'Benchmark Finished', b'Benchmark Canceled')

    def __init__(self):
        super().__init__()
        self.start = time.monotonic()
        self.offset = 0
        self.times = {}

    def extend(self, data):
        super().extend(data)
        while (end := self.find(b'\n', self.offset)) >= 0:
            line = self[self.offset:end].rstrip()
            self.offset = end + 1
            if metric := re.search(rb'(?:Score|Time|FPS): [0-9.]+(?: s)?$', line):
                print('Guest reported', metric[0].decode('ascii'), flush=True)
            for stage in self.stages:
                label = stage.decode()
                if line.endswith(stage) and label not in self.times:
                    self.times[label] = round(time.monotonic() - self.start, 3)
                    print(f'{self.times[label]:.1f}s {label}', flush=True)
                    break


class SceneCapture:
    def __init__(self, vm, limit=12, benchmark=False, *, verbose=True, pixel_stats=None):
        self.pixel_stats = pixel_stats
        self.vm = vm
        self.verbose = verbose
        self.limit = limit
        self.benchmark = benchmark
        self.started = False
        self.candidates = []
        self.stats = dict(submissions=0, draws=0, dispatches=0, indirectDraws=0,
                          depthPasses=0, mrtDraws=0, maxColors=0, computeBarriers=0)
        self.loading_hash = None

    def complete(self, state):
        if b'Starting 1920x1080 Metal Benchmark' not in self.vm.stdout:
            if self.vm.encoder.presented and self.vm.encoder.presented % 100 == 0:
                print('Loading', self.vm.encoder.presented, 'presents,',
                      len(self.vm.compilations), 'library requests', flush=True)
            return
        if not self.started:
            print('Benchmark started after', self.vm.encoder.presented, 'loading presents', flush=True)
            if self.vm.encoder.frame:
                self.loading_hash = hashlib.sha256(self.vm.encoder.frame).hexdigest()
            self.started = True
        s = self.stats
        s['submissions'] += 1
        colors = extra = 0
        records = state['records']
        groups = records.groups() if hasattr(records, 'groups') else ((r, 1) for r in records)
        for r, count in groups:
            if r.op == 47:
                extra += int(bool(r.a))
            elif r.op == 3:
                colors, extra = extra + int(bool(r.a)), 0
                s['maxColors'] = max(s['maxColors'], colors)
                s['depthPasses'] += int(bool(r.b))
            elif r.op in (37, 38, 45, 46):
                s['draws'] += count
                if r.op in (45, 46):
                    s['indirectDraws'] += count
                if colors > 1:
                    s['mrtDraws'] += count
            elif r.op in (18, 19, 20):
                s['dispatches'] += 1
            elif r.op == 21:
                s['computeBarriers'] += 1

    @staticmethod
    def analyze(raw, pixel_stats):
        """Examine only immutable pixels. Never access guest or encoder state here."""
        # The benchmark can show its title and logo over an entirely black
        # scene during fade-in. Require varied RGB across the interior.
        interior = False
        ncolors = 0
        active = 0
        if len(raw) == 1920 * 1080 * 4:
            box = (240, 135, 1680, 945)
            if pixel_stats:
                ncolors, active = pixel_stats(raw, (1920, 1080), box)
            else:
                area = Image.frombytes('RGBA', (1920, 1080), raw, 'raw', 'BGRA').crop(box).convert('RGB')
                colors = area.getcolors(4096)
                ncolors = len(colors) if colors else 4097
                active = sum(area.convert('L').histogram()[4:])
            interior = ncolors >= 64 and active >= 1440 * 810 // 100
        return dict(variedInterior=interior, interiorColors=min(ncolors, 4097), interiorLitPixels=active,
                    bgraSha256=hashlib.sha256(raw).hexdigest())

    def snapshot(self, frame):
        stats = dict(self.stats, presented=frame['presented'])
        self.stats = dict.fromkeys(self.stats, 0)
        if self.benchmark:
            from runtime import HEAP
            vm = self.vm
            stats.update(elapsedSeconds=round(time.monotonic() - vm.stdout.start, 4),
                         guestHeapBytes=vm.top - HEAP,
                         bufferBytes=vm.metal_abi.buffer_bytes,
                         textureBytes=vm.metal_abi.texture_bytes)
        return stats

    def publish(self, stats, pixels, frame=None):
        stats.update(pixels)
        self.candidates.append(stats)
        if self.benchmark:
            if self.verbose:
                print('Benchmark frame', len(self.candidates), json.dumps(stats), flush=True)
            elif len(self.candidates) == 1 or len(self.candidates) % 50 == 0:
                print('Benchmark frame', len(self.candidates), 'at', stats['elapsedSeconds'], 's', flush=True)
            return
        print('Post-start presentation', stats, flush=True)
        if (stats['variedInterior'] and stats['mrtDraws'] and stats['depthPasses'] and stats['dispatches']
                and stats['bgraSha256'] != self.loading_hash
                and frame['status'] == frame['blitStatus'] == 4
                and (frame['width'], frame['height']) == (1920, 1080)):
            raise FrameCaptured()
        if len(self.candidates) >= self.limit:
            raise RuntimeError('no verified scene within the presentation limit')

    def present(self, frame, raw):
        if self.started:
            pixels = self.analyze(raw, self.pixel_stats)
            self.publish(self.snapshot(frame), pixels, frame)


def run(args):
    # Importing the bindings fixes the CPU engine for the process. Keep the
    # shared evidence helpers usable until the launcher has selected it.
    from runtime import PC, HEAP
    from libsystem import LibSystem
    contents = args.app.resolve() / 'Contents'
    OUT.mkdir(parents=True, exist_ok=True)
    stem = 'metal-1080p-1m' + ('-msl23' if args.msl23 else '-strict')
    argv = BENCHMARK_ARGV if args.benchmark else ARGV
    if args.benchmark:
        stem += '-full'
    report = OUT / (stem + '.json')
    log = OUT / (stem + '.log')
    require(hashes(contents) == EXPECTED, 'expected stock macOS GravityMark 1.89 files')
    resources, archives = {}, {}
    for name in ('data.zip', 'browser.zip'):
        resources[CWD.rsplit('/', 1)[0] + '/' + name] = contents / name
        with zipfile.ZipFile(contents / name) as archive:
            require(archive.testzip() is None, 'resource CRC failed')
            archives[name] = len(archive.infolist())
    system = LibSystem(CWD, resources, timed_slices=args.timed_slices)
    vm = open_guest(
        contents / 'MacOS/GravityMark', system,
        libraries=[contents / 'MacOS/libTellusim_arm64.dylib'],
        timeout=args.timeout, retry=args.retry_optimization,
        msl_ceiling=0x20003 if args.msl23 else None,
    )
    vm.msl_progress = True
    vm.metal_abi.max_buffer = 2 << 30
    vm.metal_abi.buffer_limit = 5 << 30
    vm.metal_abi.texture_limit = 1 << 30
    # Repeated mip views may remain guest-owned across many frames. Keep
    # distinct handles and the existing limits on backing images and bytes.
    if args.benchmark:
        vm.metal_abi.texture_handle_limit = 16384
    vm.metal_abi.heap_limit = 1 << 30
    capture = SceneCapture(vm, args.scene_limit, args.benchmark)
    vm.encoder.on_complete = capture.complete
    if args.first_frame or args.benchmark:
        vm.encoder.on_present = capture.present
    try:
        pages = [code_pages(img.raw) for img in vm.image.images]
        result = dict(
            app='GravityMark 1.89 macOS arm64',
            argv=argv,
            mode=stem,
            backendSha256=hashlib.sha256((BASE / 'build/reverse_molten.dll').read_bytes()).hexdigest(),
            sha256=EXPECTED,
            archiveEntries=archives,
            verifiedArm64CodePages=pages,
            deviceRequested='RTX 4060',
            presentation='offscreen',
            timeoutSeconds=args.timeout,
            timedSlices=system.timed_slices,
            fastCompares=system.fast_compares,
            linkedImports=len(vm.image.resolved[vm.image.main]),
            externalSymbols=len(set(vm.image.binds.values())),
            unresolved=len(vm.missing),
            status='incomplete',
            fps=None,
            score=None,
        )
        start = time.monotonic()
        vm.stdout = ProgressLog()
        try:
            result['exitCode'] = vm.main(argv)
        except FrameCaptured:
            result.update(status='frame-captured')
        except Exception as exc:
            result.update(
                status='blocked',
                error=type(exc).__name__,
                reason=str(exc)[:512],
                failedRecord=failed_record(vm, exc),
                pc=hex(vm.uc.reg_read(PC)),
                trace=vm.trace[-6:],
                recent=list(vm.recent)[-4:],
            )
        stdout = vm.stdout.decode(errors='replace')
        stderr = vm.stderr.decode(errors='replace')
        log.write_text(stdout + '\n--- stderr ---\n' + stderr, encoding='utf-8')
        if args.benchmark:
            raw_times = system.files.get(TIMES)
            if raw_times:
                timing_path = OUT / (stem + '.times.txt')
                timing_path.write_bytes(raw_times)
                result['times'] = timing_path.name
                result['timesSha256'] = hashlib.sha256(raw_times).hexdigest()
        device = [vm.metal.name(h).decode() for k, h, _ in vm.objects.values() if k == 'MTLDevice']
        titles = vm.kit.window_titles
        textures = [
            [v['pixelFormat'], v['width'], v['height']]
            for k, v, _ in vm.objects.values()
            if k == 'MTLTexture'
        ]
        enc = vm.encoder
        result.update(
            elapsedSeconds=round(time.monotonic() - start, 3),
            milestones=vm.stdout.times,
            frequentImports=[(k, n) for k, n in vm.events.most_common()
                             if k in system.functions or k in ('memcpy', 'memmove', 'memset', 'strlen',
                                                              'strcmp', 'objc_msgSend')][:20],
            device=device,
            titles=titles,
            inputUnchanged=hashes(contents) == EXPECTED,
            guestHeapUsed=vm.top - HEAP,
            guestReusedBytes=system.reused_bytes,
            guestLiveMallocBytes=sum(system.live.values()),
            guestFreeBytes=sum(system.by_start.values()),
            guestHeapMapped=vm.heap_size,
            guestHeapLimit=vm.heap_limit,
            guestAllocationLimit=vm.allocation_limit,
            creatingScene='Creating Scene\n' in stdout.replace('\r\n', '\n'),
            creatingAsteroids='Creating 1,000,000 Asteroids' in stdout,
            updatingScene='Updating Scene' in stdout,
            constructors=vm.initialized,
            enteredMain=vm.entered_main,
            threads=len(system.threads.threads),
            contextSwitches=system.threads.switches,
            compilations=vm.compilations,
            libraryDiskHits=sum(bool(c.get('diskCacheHit')) for c in vm.compilations),
            computePipelines=len(vm.pipeline.compute),
            renderPipelines=len(vm.pipeline.pipelines),
            mrtPipelines=[
                [dict(slot=i, pixel=c.pixel, writeMask=c.writeMask, blend=bool(c.blend))
                 for i, c in enumerate(state['mrtColors']) if c.pixel]
                for kind, state, _ in vm.objects.values()
                if kind == 'MTLRenderPipelineState' and state.get('mrtColors') is not None
            ],
            rasterVariants=[
                dict(flags=state['rasterFlags'], samples=state['rasterSampleCount'], writeMask=state['writeMask'],
                     color=state['graphics'].pixel, depth=state['depthAttachmentPixelFormat'])
                for kind, state, _ in vm.objects.values()
                if kind == 'MTLRenderPipelineState' and (
                    state['rasterFlags'] or state['rasterSampleCount'] != 1 or state['writeMask'] != 15
                )
            ],
            pipelineFailures=vm.pipeline_failures,
            retryOptimization=vm.msl_retry,
            renderManagerRequested='Creating RenderManager' in stdout,
            renderManagerFailed="can't create RenderManager" in stderr,
            textures=textures,
            textureBytes=vm.metal_abi.texture_bytes,
            textureViews=vm.metal_abi.texture_views_created,
            textureHandleLimit=vm.metal_abi.texture_handle_limit,
            peakTextureViews=vm.metal_abi.peak_texture_views,
            liveTextureViewsAtExit=vm.metal_abi.live_texture_views,
            resourceBarriers=vm.events['msg.memoryBarrierWithResources:count:'],
            lastLoadingBgraSha256=capture.loading_hash,
            sceneWork=capture.stats,
            scenePresentations=capture.candidates,
            privateHeapBytes=vm.metal_abi.heap_bytes,
            bufferBytes=vm.metal_abi.buffer_bytes,
            gpuSubmissions=enc.submissions,
            completedDraws=enc.completed_draws,
            completedDispatches=enc.completed_dispatches,
            lastSelectors=list(vm.last_selectors),
            scheduler=[
                dict(id=t.ident, state=t.wait[0] if t.wait else 'exited' if t.exited else 'runnable')
                for t in system.threads.threads.values()
            ],
            threadAtStop=system.threads.current.ident,
            resourceAccess=system.paths[-10:],
            presented=enc.presented,
            lastFrame=enc.last,
            log=log.name,
            sceneManagerRequested='Creating SceneManager' in stdout,
        )
        if enc.frame:
            w, h = enc.last['width'], enc.last['height']
            image = Image.frombytes('RGBA', (w, h), enc.frame, 'raw', 'BGRA')
            path = OUT / (stem + '.png')
            image.save(path)
            result.update(
                frame=path.name,
                bgraSha256=hashlib.sha256(enc.frame).hexdigest(),
                nonuniform=any(lo != hi for lo, hi in image.getextrema()[:3]),
            )
        ok = (
            result['inputUnchanged']
            and vm.entered_main
            and vm.initialized == len(vm.image.initializers)
            and any('RTX 4060' in name for name in device)
            and any('Metal 1,000,000' in s for s in titles)
            and 'Creating 1920x1080 Metal Window' in stdout
            and '313 files' in stdout
            and enc.completed_draws
            and enc.presented
            and enc.last['status'] == 4
            and (enc.last['width'], enc.last['height']) == (1920, 1080)
            and result.get('nonuniform')
            and result['sceneManagerRequested']
            and result['renderPipelines']
            and result['computePipelines']
        )
        result['startupVerified'] = bool(ok)
        result['deferredLight'] = deferred_light_status(vm.compilations)
        result['lastCompilation'] = vm.compilations[-1]['sha256'] if vm.compilations else None
        failed = [p for p in vm.pipeline_failures if not any(a['accepted'] for a in p.get('attempts', []))]
        rejected = [c for c in vm.compilations if not c['accepted'] and 'optimization' not in c]
        if result['renderManagerFailed'] or rejected:
            if 'reason' in result:
                result['guestStop'] = result.pop('reason')
            result['status'] = 'blocked'
            if failed and result['renderManagerFailed']:
                result['reason'] = 'RenderManager pipeline failed: ' + failed[0]['reason']
            elif rejected:
                result['reason'] = rejected[0].get('error', 'MSL compilation failed')
            else:
                result['reason'] = 'Application failed to create its RenderManager'
        if args.benchmark and result['status'] == 'incomplete':
            try:
                metrics = verified_metrics(result, stdout, raw_times)
            except ValueError as exc:
                result['reason'] = str(exc)
            else:
                result.update(status='benchmark-finished', **metrics)
        report.write_text(json.dumps(result, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
        print(report.relative_to(ROOT))
        print('Startup', result['startupVerified'], device, titles)
        print('Deferred light pipeline', result['deferredLight'])
        print('GPU submissions', enc.submissions, 'draws', enc.completed_draws, 'frames', enc.presented)
        print('Benchmark', result['status'], result.get('reason', ''))
        if result['status'] == 'benchmark-finished':
            print('GravityMark score', result['score'], 'FPS', result['fps'],
                  'seconds', result['benchmarkSeconds'])
            return 0
        print('No verified score or FPS.')
        if args.first_frame:
            return 0 if (ok and result['status'] == 'frame-captured' and not failed
                         and result['creatingAsteroids'] and result['updatingScene']
                         and result['deferredLight']['ready']) else 2
        return 0 if args.check_startup and ok else 2
    finally:
        vm.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--app', type=Path, default=OUT / 'GravityMark Installer/GravityMark_1.89.app')
    parser.add_argument('--timeout', type=int, help='Seconds, default 300 or 7200 for a full benchmark')
    parser.add_argument('--first-frame', action='store_true', help='Capture a post-start scene drawable')
    parser.add_argument('--benchmark', action='store_true', help='Run one full pass and save the guest frame times')
    parser.add_argument('--scene-limit', type=int, default=12, help='Maximum post-start presentations to inspect')
    parser.add_argument('--timed-slices', action='store_true', help='Use wall-clock ARM64 scheduling and SVC import gates')
    parser.add_argument(
        '--retry-optimization',
        action='store_true',
        help='Retry unsupported compute lowering with other compiler optimization levels',
    )
    parser.add_argument(
        '--msl23', action='store_true', help='Explicitly cap MSL at 2.3 for older Apple tools'
    )
    parser.add_argument(
        '--check-startup', action='store_true', help='Use startup readback as the test gate'
    )
    args = parser.parse_args()
    if args.timeout is None:
        args.timeout = 7200 if args.benchmark else 300
    require(1 <= args.scene_limit <= 240, 'invalid scene presentation limit')
    require(not args.benchmark or not (args.first_frame or args.check_startup), 'conflicting run modes')
    require(1 <= args.timeout <= 86400, 'timeout must be between 1 and 86400 seconds')
    sys.exit(run(args))
