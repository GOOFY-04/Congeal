"""Run the synthetic ARM64 bundle and check successful and failing child exits."""
import argparse
import hashlib
import json
import os
import struct
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/'tests'), str(ROOT/'pebble-lab/darwin')]
from verify_replay import verify_replays  # noqa: E402
import guest_save  # noqa: E402

APP = ROOT/'target/guest-compute/Compute Demo.app'


def check(value, reason):
    if not value:
        raise ValueError(reason)


def files():
    return {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in APP.rglob('*') if p.is_file()}


def reference_digest():
    digest = hashlib.sha256()
    values = list(range(4096))
    for index, edit in enumerate((7, 5)):
        values[index] = edit
        values = [3*x+17 for x in values]
        digest.update(struct.pack('<Q4096I', 4*len(values), *values))
    return digest.hexdigest()


def indirect_digest():
    digest = hashlib.sha256()
    for scale, offset in ((3, 17), (18, 68), (9, 68)):
        digest.update(struct.pack('<Q', 16384))
        for i in range(4096):
            digest.update(struct.pack('<I', scale*i + offset))
    return digest.hexdigest()


def linear_digest():
    data = bytearray(b'\xcc' * 5120)
    data[:512] = b'\x22' * 512
    data[544:1024] = b'\x33' * 480
    data[-512:] = b'\x44' * 512
    for y in range(8):
        for x in range(8):
            struct.pack_into('<I', data, (y+1)*512+4*x, (100*y+x)*3+7)
    return hashlib.sha256(struct.pack('<Q', len(data))+data).hexdigest()


def macro_digest():
    digest = hashlib.sha256()
    for bias in (4, -3, 4):
        digest.update(struct.pack('<Q256I', 1024, *(3*i+bias+5 for i in range(256))))
    return digest.hexdigest()


def reduction_digest():
    """Compute a separate FP32 reference, rounding after every tree level."""
    digest = hashlib.sha256()
    bits = struct.Struct('<I')
    fp = struct.Struct('<f')
    src = ([2.**24] + [0.]*15 + [-2.**24] + [0.]*15 + [1.] + [0.]*31)*16
    totals = []
    for width in (32, 64):
        digest.update(struct.pack('<Q', 8192))
        total = 0
        for base in range(0, len(src), width):
            tree = src[base:base+width]
            while len(tree) > 1:
                half = len(tree)//2
                tree = [fp.unpack(fp.pack(a+b))[0] for a, b in zip(tree[:half], tree[half:], strict=True)]
            total += tree[0]
            for i in range(base, base+width):
                digest.update(bits.pack(bits.unpack(fp.pack(src[i]))[0] ^ i))
                digest.update(fp.pack(tree[0]))
        totals.append(total)
    check(totals == [16., 0.], 'control failed to separate reduction orders')
    return digest.hexdigest()


def threadgroup_digest():
    values = []
    for start, size in [(0, 64), (64, 64), (0, 64), (64, 64), (128, 3)]:
        indices = list(range(start, start + size))
        values.extend(a+11 + 3*(b+7) + 100000*size
                      for a, b in zip(reversed(indices), indices[1:]+indices[:1], strict=True))
    # Include the trailing guard. Any accidental fourth lane must fail.
    return hashlib.sha256(struct.pack('<Q259I', 1088, *values)+b'\xcc'*52).hexdigest()


def concurrent_digest():
    values = []
    for k in range(3):
        x, y = 2*k + 1, 2*k + 2
        values.extend((i+x)*(x+3) + 7*(255-i+y)*(y+3) for i in range(256))
    return hashlib.sha256(struct.pack('<Q768I', 3072, *values)).hexdigest()


def alias_digest():
    digest = hashlib.sha256(struct.pack('<Q', 1024*512*4))
    for y in range(512):
        row = b''.join(bytes((x, y&255, (x^y)&255, 255)) for x in range(256))
        digest.update(row*4)
    return digest.hexdigest()


def run(gpu, native=False, backend=None):
    original = files()
    check(len(original) == 5, 'run tools/build-guest-compute.sh to build the demo')
    with tempfile.TemporaryDirectory() as td:
        for index, (entry, arg, code) in enumerate((
                (['--cli'], 'TBundle', 0), (['--cli'], 'Bad', 10), ([], 'TBundle', 0),
                (['--entry', 'Resources/ComputeGuest'], 'Bad', 10), (['--cli'], 'TICB', 0),
                (['--cli'], 'TLarge', 0), (['--cli'], 'TX', 0), (['--cli'], 'TEvent', 0),
                (['--cli'], 'TAlias', 0), (['--cli'], 'TGroups', 0), (['--cli'], 'TReduce', 0),
                (['--cli'], 'TMacro', 0), (['--cli'], 'TCache', 0), ([], 'TCache', 0),
                (['--cli'], 'TDescriptor', 0), (['--cli'], 'TPipeline', 0),
                (['--cli'], 'TQueue', 0), ([], 'TQueue', 0), (['--cli'], 'TOnce', 0),
                (['--cli'], 'TYApply', 0), (['--cli'], 'TSync', 0), ([], 'TSync', 0),
                (['--cli'], 'THost', 0), ([], 'THost', 0),
                (['--cli'], 'TNarrow', 0), ([], 'TNarrow', 0),
                (['--cli'], 'TView', 0), ([], 'TView', 0),
                (['--cli'], 'TZPlanes', 0), ([], 'TZPlanes', 0),
                (['--cli'], 'TKMips', 0), ([], 'TKMips', 0),
                (['--cli'], 'TWConcurrent', 0), ([], 'TWConcurrent', 0),
                (['--cli'], 'TJReflection', 0), ([], 'TJReflection', 0),
                (['--cli'], 'T4Samples', 0), ([], 'T4Samples', 0),
                (['--cli'], 'TURaster', 0), ([], 'TURaster', 0),
                (['--cli'], 'TBundle', 0))):
            report = Path(td)/f'execution-{index}.json'
            prefs = Path(td)/f'preferences-{index}.json'
            snapshot = arg in ('TBundle', 'Bad')
            # The CLI wrapper and the worker have different ARM64 executables.
            restore = Path(td)/('cli.json' if entry == ['--cli'] else 'worker.json')
            importing = snapshot and restore.exists()
            progress = Path(td)/f'progress-{index}.cgsave'
            seed = restore.with_suffix('.cgsave')
            replay = {'TReduce': (1, 2), 'TWConcurrent': (1,), 'TGroups': (1,),
                      'TICB': (1, 2), 'TAlias': (1,)}.get(arg, ()) if entry else ()
            command = [sys.executable, '-I', '-B', str(ROOT/'congeal.py'), 'run', '--quiet', '--checkpoints',
                       *(['--profile-blocks'] if arg == 'TBundle' else []),
                       *(['--export-defaults', str(prefs)] if snapshot else []),
                       *(['--import-defaults', str(restore), '--import-save', str(seed),
                          '--export-save', 'private.progress', str(progress)] if importing else []),
                       *(['--prefer-performance-cores'] if arg == 'TBundle' and entry else []),
                       *(['--compute-cache-size', '2'] if arg in ('TMacro', 'TGroups', 'TCache') and entry else []),
                       *(['--native-imports'] if native else []),
                       *(['--backend', str(backend.resolve())] if backend else []),
                       *(['--inherit-linear-storage'] if arg == 'TAlias' else []),
                       '--large-mib', '513',
                       *(v for number in replay for v in ('--replay-compute', str(number))),
                       *(['--replay-mib', '1024', '--capture-replay-prefixes', str(Path(td)/'prefixes')]
                         if replay and arg == 'TReduce' else []),
                       *(['--grid-runs', '--capture-readbacks', str(Path(td)/'private-buffers')]
                         if arg == 'TReduce' else []),
                       *(['--digest-records'] if arg == 'TEvent' and entry else
                        ['--digest-transfers'] if arg == 'TCache' or (arg in ('TBundle', 'TReduce', 'TMacro', 'TSync', 'THost', 'TNarrow') and entry) else
                         ['--digest-readbacks'] if entry or arg in ('TQueue', 'TWConcurrent') else []),
                       '--report', str(report), '--gpu', gpu, '--timeout', '90', *entry, str(APP), '--', arg]
            env = dict(os.environ, CONGEAL_PRIVATE_TEST='marker')
            if arg == 'TBundle' and not entry:
                wrong = command.copy()
                wrong[5:5] = ['--import-defaults', str(Path(td)/'cli.json')]
                denied = subprocess.run(wrong, capture_output=True, timeout=150, cwd=ROOT, env=env)
                check(denied.returncode == 125 and b'incompatible application preferences' in denied.stderr
                      and not prefs.exists(), 'worker accepted wrapper preferences')
            result = subprocess.run(command, capture_output=True, timeout=150, cwd=ROOT, env=env)
            check(not result.stdout and report.is_file(), 'quiet mode or report failed')
            content = report.read_text(encoding='utf-8')
            data = json.loads(content)
            if backend:
                check(data['backendSha256'] == hashlib.sha256(backend.read_bytes()).hexdigest(),
                      'unexpected Vulkan backend digest')
            check(data['backend'] == 'Vulkan' and data['guestNetwork'] is False, 'unexpected backend or network')
            check(data['status'] == 'guest-exited' and data['exitCode'] == result.returncode == code,
                  'unexpected launcher exit')
            check(not any(s in content for s in ('invalid.invalid', 'TBundle', 'TICB', 'Compute Demo', 'http://',
                                                 'https://', 'argv', 'UserName', ':/', ':\\', 'PASS ARM64',
                                                 'private label')),
                  'raw inputs or console text in report')
            processes = data['processes']
            if snapshot:
                check(prefs.exists() == (code == 0), 'unexpected defaults export after exit')
                if not importing:
                    check(code == 0, 'missing preferences fixture')
                    restore.write_bytes(prefs.read_bytes())
                    # Create a private fixture in memory only. The wrapper and worker have distinct identities.
                    fake = SimpleNamespace(env={'HOME': '/test'}, files={}, readonly={}, streams={})
                    fake.files[guest_save.root(fake)+'demo/private.progress'] = b'unpublished data'
                    identity = json.loads(restore.read_bytes())['application']
                    guest_save.export(fake, identity, 'private.progress', seed)
                buf = restore.read_bytes()
                meta = dict(keys=0, bytes=len(buf), sha256=hashlib.sha256(buf).hexdigest())
                if code == 0:
                    check(prefs.read_bytes() == buf, 'empty preferences changed on a later launch')
                check('private.progress' not in content and 'unpublished data' not in content,
                      'guest save leaked into report')
                check(progress.exists() == (importing and code == 0), 'unexpected save export after exit')
                if progress.exists():
                    check(progress.read_bytes() == seed.read_bytes(), 'save changed without a guest write')
                identity = json.loads(buf)['application']
                save_meta = guest_save.read(seed, identity)[2]
                for i, proc in enumerate(processes):
                    check(proc.get('importedSave') == (save_meta if importing and not i else None)
                          and proc.get('exportedSave') == (save_meta if importing and code == 0 and not i else None),
                          'unexpected save process or digest')
                    check(proc.get('importedDefaults') == (meta if importing and not i else None)
                          and proc.get('exportedDefaults') == (meta if code == 0 and not i else None),
                          'unexpected defaults process or digest')
            if arg == 'TBundle':
                policy = data['cpuPlacement']
                check(policy['requested'] is bool(entry) and (policy['status'] == 'selected')
                      == (policy['selected'] > 0), 'invalid launch CPU preference')
            else:
                check('cpuPlacement' not in data, 'unexpected CPU preference')
            check(all(p['enteredMain'] and p['exitCode'] == code and not p['unboundImports']
                      for p in processes), 'process entry or import resolution failed')
            worker = processes[-1]
            verify_replays(data, strict=bool(replay) and arg != 'TAlias')
            check(('computeReplay' in data) == bool(replay), 'unexpected replay configuration')
            if replay and arg == 'TReduce':
                check(data['computeReplay']['compareRecords'] and data['replayPrefixCapture']['files'] == 0
                      and (Path(td)/'prefixes/.gitignore').is_file(), 'unexpected replay prefix capture')
            if replay:
                check(data['computeReplay']['budgetMiB'] == (1024 if arg == 'TReduce' else 512),
                      'unexpected compute replay budget')
                results = worker['computeReplays']
                check(tuple(row['submission'] for row in results) == replay, 'wrong submission replayed')
                if arg == 'TAlias':
                    check(results[0]['status'] == 'skipped' and results[0]['reason'] == 'unsupported-op',
                          'linear texture replay should be rejected')
                else:
                    check(all(row['computeBatches'] == 1 for row in results), 'wrong replay batch count')
            for proc in processes:
                check(('blockProfile' in proc) == (arg == 'TBundle'), 'unexpected block profile')
                if 'blockProfile' in proc:
                    profile = proc['blockProfile']
                    check(profile['intervalMilliseconds'] == 10 and not profile['dropped']
                          and sum(profile['cpuSamples'].values()) == profile['samples']
                          and sum(row['blockProfile']['samples'] for row in proc.get('checkpoints', []))
                          <= profile['samples'] <= proc['guestBlockVisits']//4096, 'invalid guest profile')
            check(all(p['nativeImports'] is native for p in processes)
                  and ('nativeImportsSha256' in data) is native, 'unexpected import bridge')
            if code == 0 and arg != 'TLarge':
                check((worker['nativeObjCCalls'] > 0) is native, 'unexpected Objective-C import route')
            check(all(type(p.get('inlineSliceClock')) is bool and p['guestBlockVisits'] > 0
                      for p in processes), 'invalid slice clock report')
            if entry == ['--cli']:
                parent, worker = processes
                check(parent['forkRequests'] == parent['execRequests'] == parent['waits'] == 1
                      and parent['childExitCodes'] == [code] and worker['parent'] == parent['pid']
                      and parent['fixups'] == 'dyld' and not parent['dispatches'], 'unexpected process tree')
            else:
                check(len(processes) == 1, 'unexpected worker process')
            check(worker['fixups'] == 'chained', 'missing chained fixups')
            if code:
                check(not worker['dispatches'] and not worker['deniedNetworkCalls'], 'unexpected guest side effects')
                continue
            if arg == 'TLarge':
                check(worker['largeAllocations'] == 2 and worker['largeAllocationFailures'] == 1
                      and worker['largestLargeRequestBytes'] == (1024 << 20)+32768
                      and worker['peakLargeAllocationBytes'] == (512 << 20)+65536
                      and not worker['dispatches'], 'large guest allocation accounting')
                continue
            check(worker['gpuTimedBatches'] == worker['backendBatches'] > 0
                  and worker['gpuNanoseconds'] > 0, 'missing Vulkan command timestamps')
            if arg == 'TWConcurrent':
                for key, value in dict(submissions=1, dispatches=9, backendBatches=1,
                                       computeEncoders=3, completedConcurrentEncoders=2,
                                       completedComputeBarriers=2, directInvocations=2304,
                                       synchronizedBuffers=1, managedReadbackBytes=3072,
                                       computePipelines=2, acceptedLibraries=1, pipelineFailures=0,
                                       hashedBuffers=1, managedSha256=concurrent_digest()).items():
                    check(worker[key] == value, 'unexpected concurrent result ' + key)
                continue
            if arg == 'TJReflection':
                for key, value in dict(draws=1, submissions=1, presents=1, dispatches=0, acceptedLibraries=1,
                                       liveTextures=0, liveDrawableViews=0, pipelineFailures=0,
                                       compilationCallbacks=1, pendingCompilationCallbacks=0,
                                       liveBlockCopies=0, liveBlockByrefs=0).items():
                    check(worker[key] == value, 'unexpected render reflection result ' + key)
                continue
            if arg == 'T4Samples':
                for key, value in dict(draws=1, submissions=2, backendBatches=2, dispatches=0,
                                       liveTextures=0, acceptedLibraries=1, pipelineFailures=0, presents=0).items():
                    check(worker[key] == value, 'unexpected multisample result ' + key)
                continue
            if arg == 'TURaster':
                for key, value in dict(draws=14, submissions=1, backendBatches=1, dispatches=0,
                                       liveTextures=0, pipelineFailures=0, presents=0).items():
                    check(worker[key] == value, 'unexpected raster result ' + key)
                continue
            if arg == 'TKMips':
                for key, value in dict(managedTextures=1, synchronizedTextures=1, textureViews=0,
                                       liveTextures=0, peakTextureStagingBytes=1776,
                                       managedTextureReadbackBytes=1776, submissions=1,
                                       backendBatches=1, linearTextures=0, dispatches=0, pipelineFailures=0).items():
                    check(worker[key] == value, 'unexpected mip copy result ' + key)
                continue
            if arg == 'TZPlanes':
                for key, value in dict(managedTextures=1, synchronizedTextures=3, textureViews=2,
                                       liveTextures=0, peakTextureStagingBytes=1184,
                                       managedTextureReadbackBytes=1184+2*96, submissions=3,
                                       backendBatches=3, synchronizedBuffers=0, managedReadbackBytes=0,
                                       linearTextures=0, dispatches=0, pipelineFailures=0).items():
                    check(worker[key] == value, 'unexpected managed texture result ' + key)
                continue
            if arg == 'TView':
                check(worker['submissions'] == worker['draws'] == worker['presents'] == 2
                      and not worker['dispatches'] and not worker['pipelineFailures']
                      and worker['backendCommandQueues'] == 1 and worker['liveCommandQueues'] == 0
                      and worker['liveTextures'] == worker['liveDrawableViews'] == 0,
                      'unexpected BGRA drawable work or lifetime')
                continue
            if arg in ('TDescriptor', 'TPipeline', 'TQueue', 'TOnce', 'TYApply'):
                expected = hashlib.sha256(struct.pack('<Q128I', 512, *(5*i+23 for i in range(128))))
                asynchronous = arg == 'TPipeline'
                check(worker['computePipelines'] == (3 if asynchronous else 1)
                      and worker['submissions'] == worker['dispatches'] == 1
                      and worker['directInvocations'] == 128 and worker['hashedBuffers'] == 1
                      and worker['managedSha256'] == expected.hexdigest() and not worker['pipelineFailures'],
                      'descriptor lookup or reflection failed')
                check(worker['compilationCallbacks'] == (55 if asynchronous else 0)
                      and worker['dispatchQueueJobs'] == {'TQueue': 15, 'TOnce': 9, 'TYApply': 9}.get(arg, 0)
                      and worker['dispatchApplyIterations'] == (644 if arg == 'TYApply' else 0)
                      and worker['pendingDispatchJobs'] == 0
                      and (arg not in ('TQueue', 'TYApply') or worker['guestThreads'] == 5)
                      and (arg != 'TOnce' or 3 <= worker['guestThreads'] <= 5)
                      and worker['pendingCompilationCallbacks'] == worker['liveBlockCopies'] == worker['liveBlockByrefs'] == 0
                      and (not asynchronous or (worker['guestThreads'] == 5 and worker['contextSwitches'] >= 80)),
                      'missing callback, worker reuse or block cleanup')
                continue
            if arg == 'TCache':
                expected = hashlib.sha256()
                for k in (17, 91, 17, 6, 91):
                    expected.update(struct.pack('<Q64I', 256, *(3*i+k for i in range(64))))
                for key, value in dict(submissions=5, dispatches=5, directInvocations=320, computePipelines=5,
                                       computeCacheHits=int(bool(entry)), computeCacheEvictions=2 if entry else 0,
                                       idleComputePipelines=2 if entry else 0, hashedBuffers=5,
                                       managedSha256=expected.hexdigest(), pipelineFailures=0).items():
                    check(worker[key] == value, 'unexpected specialization cache result ' + key)
                launches = worker['dispatchDigests']
                a, b, c, d, e = [row['constantSha256'] for row in launches]
                check(a == c and b == e and len({a, b, d}) == 3 and
                      len({row['functionSha256'] for row in launches}) == 1, 'incorrect cached function identity')
                continue
            if arg == 'TMacro':
                for key, value in dict(submissions=3, dispatches=3, directInvocations=768, acceptedLibraries=3,
                                       computeCacheHits=1, computeCacheEvictions=0, idleComputePipelines=2,
                                       distinctSources=1, macroRequests=3, computePipelines=3, pipelineFailures=0,
                                       managedReadbackBytes=3072, hashedBuffers=3, managedSha256=macro_digest()).items():
                    check(worker[key] == value, 'unexpected macro result ' + key)
                for items, key in [('dispatchDigests', 'functionSha256'), ('transferDigests', 'sha256')]:
                    a, b, c = [entry[key] for entry in worker[items]]
                    check(a and b and a == c and a != b, 'macro variants were not distinguished')
                continue
            check(('readbackCapture' in data) == (arg == 'TReduce'), 'unexpected readback capture')
            if arg == 'TReduce':
                saved = data['readbackCapture']
                destination = Path(td)/'private-buffers'
                check((destination/'.gitignore').read_text().strip() == '*' and 'private-buffers' not in content,
                      'private readbacks must stay outside reports and Git')
                check([saved[k] for k in ('files', 'bytes', 'duplicates', 'oversized', 'skipped')]
                      == [2, 16384, 0, 0, 0], 'invalid capture summary')
                check({hashlib.sha256(file.read_bytes()).hexdigest() for file in destination.glob('*.readback')}
                      == {x['sha256'] for x in worker['transferDigests'] if x['direction'] == 'readback'},
                      'captured readback mismatch')
                for key, value in dict(submissions=2, dispatches=2, backendBatches=2, directInvocations=2048,
                                       synchronizedBuffers=2, managedUploadBytes=4096, managedReadbackBytes=16384,
                                       computePipelines=1, pipelineFailures=0, hashedBuffers=2,
                                       managedSha256=reduction_digest()).items():
                    check(worker[key] == value, 'unexpected reduction result ' + key)
                left, right = worker['dispatchDigests']
                check({k for k in left if left[k] != right[k]} == {'submission', 'gridSha256', 'groupSha256', 'gridRuns'}
                      and left['functionSha256'] and not left['unknownFunctions'], 'unexpected reduction launch')
                check([left['gridRuns'], right['gridRuns']] ==
                      [[[1, 18, 1024, 1, 1, width, 1, 1]] for width in (32, 64)], 'wrong reduction grids')
                source, a, b = worker['transferDigests']
                check(source['direction'] == 'upload' and a['direction'] == b['direction'] == 'readback'
                      and a['sha256'] != b['sha256'], 'expected different reductions')
                for row, result in zip(results, (a, b), strict=True):
                    outputs = [buf for buf in row['buffers'] if buf['bytes'] == 8192]
                    check([buf['storage'] for buf in outputs] == ['managed', 'staging']
                          and all(buf['replaySha256'] == result['sha256'] for buf in outputs),
                          'replay did not reproduce the independently verified CPU result')
                continue
            if arg == 'TGroups':
                for key, value in dict(submissions=1, dispatches=2, backendBatches=1, directInvocations=259,
                                       computeCacheSize=2, computeCacheHits=0, computeCacheEvictions=0,
                                       synchronizedBuffers=1, managedUploadBytes=1088, managedReadbackBytes=1088,
                                       computePipelines=2, acceptedLibraries=1, pipelineFailures=0,
                                       hashedBuffers=1, managedSha256=threadgroup_digest()).items():
                    check(worker[key] == value, 'unexpected threadgroup result ' + key)
                continue
            if arg == 'TAlias':
                for key, value in dict(linearTextures=1, inheritLinearStorage=True, linearStorageOverrides=1,
                                       linearStorageOverrideSources=dict(default=0, storageMode=0, resourceOptions=1),
                                       linearSynchronizations=1, submissions=1, dispatches=1, backendBatches=1,
                                       directInvocations=1024*512, synchronizedBuffers=1, managedUploadBytes=0,
                                       managedReadbackBytes=1024*512*4, hashedBuffers=1, pipelineFailures=0,
                                       managedSha256=alias_digest()).items():
                    check(worker[key] == value, 'unexpected inherited storage result ' + key)
                continue
            if arg == 'TX':
                for key, value in dict(linearTextures=2, linearSynchronizations=1, linearWritesBytes=256,
                                       inheritLinearStorage=False, linearStorageOverrides=0,
                                       linearReadsBytes=256, submissions=3, dispatches=1, backendBatches=3,
                                       synchronizedTextures=1, managedTextureReadbackBytes=256,
                                       directInvocations=64, indirectGridDispatches=0,
                                       synchronizedBuffers=1, managedUploadBytes=5376,
                                       managedReadbackBytes=5120, hashedBuffers=1, pipelineFailures=0,
                                       managedSha256=linear_digest()).items():
                    check(worker[key] == value, 'unexpected linear texture result ' + key)
                continue
            if arg == 'TICB':
                for key, value in dict(submissions=2, dispatches=4, cpuEncodedIndirectDispatches=3,
                                       directInvocations=16384, indirectGridDispatches=0,
                                       backendBatches=2, synchronizedBuffers=3, managedUploadBytes=32768,
                                       managedReadbackBytes=49152, hashedBuffers=3, pipelineFailures=0,
                                       managedSha256=indirect_digest()).items():
                    check(worker[key] == value, 'unexpected indirect result ' + key)
                continue
            for key, value in dict(submissions=2, dispatches=2, backendBatches=2, noCopyBuffers=1,
                                   directInvocations=8192, indirectGridDispatches=0,
                                   managedBuffers=1, synchronizedBuffers=2, managedUploadBytes=16388,
                                   managedReadbackBytes=32768, peakStagingBytes=16384, acceptedLibraries=1,
                                   computePipelines=1, pipelineFailures=0, deniedNetworkCalls=1,
                                   versionFallbacks=0, implicitStdlib=1).items():
                check(worker[key] == value, 'unexpected counter ' + key)
            check(worker['device'] and worker['outputBytes'] and not worker['errorBytes'], 'unexpected output')
            event_counts = tuple(worker[k] for k in ('metalEvents', 'eventSignals', 'eventWaits'))
            queues = 2 if arg in ('TEvent', 'TSync', 'THost') else 1
            check(worker['commandQueues'] == worker['backendCommandQueues'] == queues
                  and not worker['liveCommandQueues'], 'unexpected Metal queue lifetime')
            queue_counts = tuple(worker[k] for k in ('commandQueueWaits', 'unretainedCommandBuffers'))
            check(queue_counts == ((2,3) if arg == 'TNarrow' else (0,0)), 'invalid queue capacity or ownership')
            check(event_counts == {'TEvent': (1,2,2), 'THost': (2,2,1)}.get(arg, (0,0,0)),
                  'invalid event counters')
            shared_counts = tuple(worker[k] for k in ('sharedEvents', 'hostEventSignals', 'hostEventWaits',
                                                       'eventNotifications', 'liveSharedEvents'))
            check(shared_counts == ((2,4,6,3,0) if arg == 'THost' else (0,0,0,0,0)), 'invalid shared event counters')
            if arg == 'THost':
                check(worker['pendingDispatchJobs'] == worker['liveBlockCopies'] == worker['liveBlockByrefs'] == 0,
                      'shared event notification or block leaked')
            fence_counts = tuple(worker[k] for k in ('metalFences', 'fenceUpdates', 'fenceWaits', 'liveFences'))
            check(fence_counts == ((1,2,2,0) if arg == 'TSync' else (0,0,0,0)), 'invalid fence counters')
            last = worker['checkpoints'][-1]
            check(0 < last['guestBlockVisits'] <= worker['guestBlockVisits']
                  and all(a['guestBlockVisits'] <= b['guestBlockVisits'] for a, b in zip(
                      worker['checkpoints'], worker['checkpoints'][1:])), 'invalid translated block visit counts')
            check(last['backendBatches'] == worker['backendBatches'] == 2
                  and last['gpuTimedBatches'] == worker['gpuTimedBatches']
                  and last['gpuNanoseconds'] == worker['gpuNanoseconds']
                  and last['backendSeconds'] == worker['backendSeconds'] > 0
                  and last['computePipelines'] == worker['computePipelines']
                  and last['sleepSeconds'] <= worker['sleepSeconds']
                  and last['linearTextures'] == worker['linearTextures'] == 0,
                  'unexpected backend timing or resource counts')
            check(last['directInvocations'] == 8192 and last['indirectGridDispatches'] == 0,
                  'unexpected launch geometry at the last output boundary')
            if entry:
                check(last['hashedBuffers'] == 2 and last['managedSha256'] == reference_digest(),
                      'stdout checkpoint differs from independent GPU result')
                transfers = worker['transferDigests']
                check(not worker['transferDigestsTruncated'] and
                      [(d['direction'], d['offset'], d['size']) for d in transfers] ==
                      [('upload', 0, 16384), ('readback', 0, 16384), ('upload', 4, 4), ('readback', 0, 16384)],
                      'unexpected managed transfers')
                check(transfers[2]['sha256'] == hashlib.sha256(struct.pack('<I', 5)).hexdigest(),
                      'hash does not cover the actual modified subrange')
                check(worker['digestRecords'] is (arg == 'TEvent'), 'unexpected record diagnostic option')
                if arg == 'TEvent':
                    seq = list(range(4096))
                    for index, edit in enumerate((7, 5)):
                        seq[index] = edit
                        seq = [3*x+17 for x in seq]
                        expected = hashlib.sha256(b''.join(sorted(struct.pack('<I', n) for n in seq)))
                        check('recordSha256' not in transfers[2*index]
                              and transfers[2*index+1]['recordSha256']['4'] == expected.hexdigest(),
                              'sorted readback differs from CPU reference')
                launches = worker['dispatchDigests']
                check(not worker['dispatchDigestsTruncated'] and len(launches) == 2
                      and all(t['directInvocations'] == 4096 and t['count'] == 1
                              and t['inlineSha256'] is None for t in launches)
                      and launches[0]['gridSha256'] == launches[1]['gridSha256'], 'invalid dispatch trace')
                check(all(t['unknownFunctions'] == t['indirectGridDispatches'] == 0 for t in launches)
                      and all(launches[0][k] and launches[0][k] == launches[1][k] for k in (
                          'extentSha256', 'groupSha256', 'functionSha256', 'constantSha256', 'limitsSha256')),
                      'invalid compute pipeline trace')
                # Each dispatch uses the same specialized function.
                constant = hashlib.sha256(struct.pack('<III', 2, 33, 4)+b'nk'+struct.pack('<I', 17)).digest()
                check(launches[0]['constantSha256'] == hashlib.sha256(constant).hexdigest(),
                      'missing function constant digest')
            else:
                check('managedSha256' not in last and 'hashedBuffers' not in last and
                      'transferDigests' not in worker, 'unexpected digest')
            check(worker['hashedBuffers'] == (2 if entry else 0) and
                  worker['managedSha256'] == (reference_digest() if entry else None),
                  'GPU readback differs from independent host result')
    check(files() == original, 'demo bundle changed')
    print('PASS default, --cli and --entry, resources, exit 0 and 10, offline, large malloc, '
          'direct, indirect, concurrent passes, compute barriers, macro variants, function descriptors, '
          'render reflection, deferred compilation callbacks, '
          'Dispatch queues, groups, barriers, apply, Swift once, cache reuse and eviction, partial groups, reduction orders, '
          'GPU timestamps, fences, shared events, limited command queues, unretained buffers, '
          'managed texture subresources, whole and ranged texture blits, depth/stencil and raster states, '
          '4x multisample resolve, linear and sRGB drawables')


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--gpu', default='')
    p.add_argument('--backend', type=Path)
    p.add_argument('--native-imports', action='store_true')
    opts = p.parse_args()
    run(opts.gpu, opts.native_imports, opts.backend)
