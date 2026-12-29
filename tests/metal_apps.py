"""Run the ARM64 Unity, llama.cpp and Blender checks against a single Congeal build."""
import argparse
import json
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
import arm64_apps as apps  # noqa: E402
from arm64_apps import check, digest  # noqa: E402
sys.path.insert(0, str(ROOT/'tools'))
from llama_release import ARCHIVE, MODEL_SHA, QWEN15  # noqa: E402

QWEN05 = 'qwen2.5-0.5b-instruct-q4_k_m.gguf'
ARCHIVE_NAME = 'llama-b13743-bin-macos-arm64.tar.gz'
QWEN_REPORTS = tuple(f'{policy}/llama-{cli}/simd.json' for policy in ('local', 'cached')
                     for cli in ('perplexity', 'bench'))
SCENE_REPORTS = ('save/report.json', 'render/report.json')
WINDOW_REPORTS = ('report.json',)


def stages(opts):
    fonts = [value for font in opts.font for value in ('--font', font)]
    swarm = ['--app', opts.swarm, *fonts, '--timeout', '1200']
    blender = ['--app', opts.blender]
    yield 'qwen', 'llama_placement', ['--archive', opts.llama/ARCHIVE_NAME, '--model', opts.llama/opts.model,
                                      '--first', 'local', '--require-batching'], QWEN_REPORTS
    yield 'orrery', 'blender_orrery', blender, SCENE_REPORTS
    yield 'viewport', 'pointer_apps', ['blender', *blender, '--timeout', '1200', '--prefer-main-thread'], WINDOW_REPORTS
    yield 'swarm', 'pointer_apps', ['swarm', *swarm, '--prefer-main-thread'], WINDOW_REPORTS
    yield 'exit', 'arm64_apps', ['swarm-exit-bc', *swarm], WINDOW_REPORTS
    if opts.afterfall:
        after = ['--app', opts.afterfall, *fonts]
        yield 'new', 'afterfall_save', after, WINDOW_REPORTS
        yield 'continue', 'afterfall_save', [*after, '--restore', opts.out/'new'/'world.cgsave'], WINDOW_REPORTS


def preflight(opts):
    dest = opts.out.resolve()
    check(not any(p.suffix.lower() == '.app' for p in (dest, *dest.parents)),
          'output must be outside application bundles')
    check(not opts.out.is_symlink() and (opts.out.is_dir() if opts.verify_only else not opts.out.exists()),
          'choose existing results to verify or a new output directory to run')
    check(opts.gpu.strip() and all(p.is_file() for p in (*opts.font, opts.engine/'unicorn.dll', opts.backend,
                                                         ROOT/'pebble-lab/build/libc++.1.dylib')),
          'missing guest font, engine, backend, GPU selector or guest libc++')
    check(digest(opts.llama/ARCHIVE_NAME) == ARCHIVE and digest(opts.llama/opts.model) == MODEL_SHA[opts.model],
          'expected pinned llama.cpp release and GGUF')
    check(digest(opts.blender/'Contents/MacOS/Blender') == apps.BLENDER, 'expected pinned ARM64 Blender')
    check(apps.bundle_digest(opts.swarm) == apps.SWARM_FILES, 'expected pinned SwarmECS')
    if opts.afterfall:
        check(apps.bundle_digest(opts.afterfall) == apps.AFTERFALL_FILES, 'expected pinned Afterfall')


def runtime(doc):
    check(doc['schema'] == 1 and doc['backend'] == 'Vulkan' and doc['guestNetwork'] is False
          and 'stop' not in doc and len(doc['processes']) == 1, 'unexpected host profile')
    p = doc['processes'][0]
    check(p['architecture'] == 'arm64' and p['nativeImports'] and p['enteredMain'] and not p.get('stop')
          and p['device'] and p['pipelineFailures'] == p['versionFallbacks'] == p['activeCommandBuffers'] == 0
          and p['acceptedLibraries'] == p['mslRequests'], 'incomplete ARM64 Metal workload')
    keys = tuple(doc[k+'Sha256'] for k in ('engine', 'backend', 'nativeImports'))
    check(all(len(v) == 64 and len(bytes.fromhex(v)) == 32 for v in keys), 'missing build identity')
    return (p['device'], *keys)


def run_case(opts, name, script, arguments):
    cmd = [sys.executable, '-I', '-B', str(HERE/(script+'.py')), *arguments, '--engine', opts.engine,
           '--backend', opts.backend, '--gpu', opts.gpu, '--out', opts.out/name]
    if opts.verify_only:
        cmd.append('--verify-only')
    print('Checking', name, file=sys.stderr, flush=True)
    # Each script enforces a timeout per guest launch and validates its own artifacts.
    result = subprocess.run(cmd, stdout=subprocess.PIPE, check=True)
    return json.loads(result.stdout)


def metrics(name, value):
    if name == 'qwen':
        rows = {k: value[k]['llama-bench'] for k in ('local', 'cached')}
        return dict(ppl=value['local']['llama-perplexity']['ppl'],
                    distribution=value['local']['llama-perplexity']['kldSha256'],
                    **{k: {s: row[s]['mean'] for s in ('pp32', 'tg16')} for k, row in rows.items()})
    if name == 'orrery':
        return dict(png=value['output']['sha256'], saveSeconds=value['saveSeconds'],
                    renderSeconds=value['renderSeconds'])
    if name == 'viewport':
        return dict(outlineWidths=value['outlineWidths'])
    if name == 'swarm':
        return dict(changedAgentPixels=value['changedAgentPixels'])
    if name == 'exit':
        return dict(screenshotMatches=value['screenshotMatches'])
    return {k: value[k] for k in ('restored', 'saves', 'structures', 'nodes', 'menu', 'world')}


def collect(opts):
    identity = None
    results = {}
    for name, script, arguments, reports in stages(opts):
        value = run_case(opts, name, script, arguments)
        totals = dict(draws=0, dispatches=0, submissions=0, presents=0, acceptedLibraries=0)
        elapsed = 0
        for rel in reports:
            doc = json.loads((opts.out/name/rel).read_bytes())
            current = runtime(doc)
            if identity is None:
                identity = current
            check(identity == current, 'device, engine, backend or native import module changed across workloads')
            p = doc['processes'][0]
            if name in ('viewport', 'swarm'):
                check(doc['status'] == 'window-closed' and p.get('closedBy') == 'host', 'window did not close')
            else:
                check(doc['status'] == 'guest-exited' and p['exitCode'] == doc['exitCode'] == 0, 'guest exit failed')
            if rel != 'save/report.json':
                check(p['submissions'] >= p['gpuTimedBatches'] > 0 and p['gpuNanoseconds'] > 0, 'missing GPU work')
            elapsed += doc['elapsedSeconds']
            for field in totals:
                totals[field] += p[field]
        results[name] = dict(processes=len(reports), elapsedSeconds=round(elapsed, 3),
                             **totals, **metrics(name, value))
    device, engine, backend, imports = identity
    return dict(schema=1, device=device, qwen=opts.model, engineSha256=engine, backendSha256=backend,
                nativeImportsSha256=imports, workloads=results)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--engine', type=Path, default=ROOT/'target/guest-engine/vectors')
    parser.add_argument('--backend', type=Path, default=ROOT/'target/multi-draw/release/reverse_molten.dll')
    parser.add_argument('--gpu', required=True, help='GPU name substring')
    parser.add_argument('--llama', type=Path, default=ROOT/'target/llama', help='folder with archive and GGUF')
    parser.add_argument('--model', choices=(QWEN15, QWEN05), default=QWEN15)
    parser.add_argument('--font', type=Path, action='append', required=True)
    parser.add_argument('--blender', type=Path, required=True)
    parser.add_argument('--swarm', type=Path, required=True)
    parser.add_argument('--afterfall', type=Path, help='also play, quit and reopen a saved world')
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--verify-only', action='store_true')
    opts = parser.parse_args()
    preflight(opts)
    if not opts.verify_only:
        opts.out.mkdir(parents=True, exist_ok=False)
    result = collect(opts)
    text = json.dumps(result, allow_nan=False, indent=2)
    path = opts.out/'summary.json'
    if opts.verify_only:
        check(json.loads(path.read_bytes()) == result, 'summary differs from verified results')
    else:
        with path.open('x', encoding='utf8') as f:
            f.write(text+'\n')
    print(text)


if __name__ == '__main__':
    main()
