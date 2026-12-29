"""Compare the same ARM64 CPU-only llama-completion prompt across schedulers."""
import argparse
import hashlib
import json
import re
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from llama_metal import INSTRUCT, completion, process  # noqa: E402
from llama_release import ROOT, check, digest, options, prepare  # noqa: E402

MODEL = 'qwen2.5-0.5b-instruct-q4_k_m.gguf'
CHAT = INSTRUCT[MODEL]


def command(o, mode, threads, workers):
    args = options(o, mode, timeout=480)
    flags = ['--guest-cpus', str(threads), '--parallel-workers', str(workers)]
    if workers > 1:
        flags.append('--shared-workers')
        if mode.startswith('python-'):
            flags.append('--python-worker-pool')
    return [sys.executable, '-I', '-B', '-u', str(ROOT/'congeal.py'), args[0], *flags, *args[1:],
            '-p', CHAT['prompt'], '-n', str(CHAT['predictions']), '-ngl', '0',
            '-t', str(threads), '-tb', str(threads), '--temp', '0', '--seed', '42',
            '--no-warmup', '-fa', 'off', '-c', '128', '--single-turn']


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive', type=Path, required=True)
    parser.add_argument('--model', type=Path, required=True)
    parser.add_argument('--backend', type=Path, required=True)
    parser.add_argument('--engine', type=Path, required=True)
    parser.add_argument('--gpu', required=True)
    parser.add_argument('--threads', type=int, choices=range(2, 9), default=4)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--guest-bin', type=Path, help='reuse a verified release extraction')
    parser.add_argument('--verify', action='store_true')
    parser.add_argument('--compare-pools', action='store_true',
                        help='run four shared trials in Python/native/native/Python order')
    o = parser.parse_args()
    check(o.model.name == MODEL, 'expected Qwen2.5 0.5B Instruct Q4_K_M')
    reuse = bool(o.guest_bin) or o.verify
    if not o.verify:
        o.out.mkdir(parents=True, exist_ok=False)
    o.guest_bin = o.guest_bin or o.out/'bin'
    hashes = prepare(o.archive, o.model, o.guest_bin, reuse)
    cpu, backend = digest(o.engine/'unicorn.dll'), digest(o.backend)
    rows, transcripts = [], []
    modes = ['python-a', 'parallel', 'native-b', 'python-b'] if o.compare_pools else ['parallel']
    trials = [('one', 1, 1), ('cooperative', o.threads, 1)]
    trials.extend((m, o.threads, o.threads) for m in modes)
    for mode, threads, workers in trials:
        log = o.out/(mode+'.log')
        if not o.verify:
            with log.open('xb') as stream:
                r = subprocess.run(command(o, mode, threads, workers), stdout=stream,
                                   stderr=subprocess.STDOUT, timeout=540)
            check(r.returncode == 0, f'{mode} run failed, see local log')
        report = json.loads((o.out/(mode+'.json')).read_text(encoding='utf8'))
        p = process(report, hashes, backend, cpu, 'cpu', MODEL)
        transcript, speed = completion(log, chat=CHAT, mode='cpu')
        counts = re.findall(r'system_info: n_threads = (\d+) \(n_threads_batch = (\d+)\)',
                            log.read_text(encoding='utf8'))
        check(counts == [(str(threads), str(threads))], 'unexpected llama.cpp thread count')
        transcripts.append(transcript)
        stats = p.get('parallel', {})
        check(report['guestCPUs'] == threads and stats.get('workers', 1) == workers,
              'unexpected guest or host thread settings')
        if workers > 1:
            check(stats['sharedSlices'] >= workers and stats['overlapSeconds'] > 0
                  and stats['maxConcurrentEngines'] >= 2, 'no concurrent guest execution')
            if o.compare_pools:
                expected = 0 if mode.startswith('python-') else stats['sharedRounds']
                check(stats['sharedRounds'] > 0 and stats['nativeRounds'] == expected
                      and not stats['sharedFallbacks'] and not stats['replayedSlices'],
                      'mixed or unexpected worker pools')
        rows.append(dict(mode=mode, threads=threads, workers=workers, elapsed=report['elapsedSeconds'],
                         tokensPerSecond=speed, switches=p['contextSwitches'],
                         sha256=hashlib.sha256(transcript).hexdigest(), parallel=stats))
        print(mode, report['elapsedSeconds'], 's total,', speed, 'tokens/s')
    check(len(set(transcripts)) == 1, 'output changed with scheduler')
    if not o.verify:
        (o.out/'results.json').write_text(json.dumps(rows, indent=2)+'\n', encoding='utf8')
    else:
        check(rows == json.loads((o.out/'results.json').read_text(encoding='utf8')),
              'saved summary differs from process reports')
    print('PASS identical pinned 16-token completions, zero GPU dispatches, overlapping ARM64 workers')


if __name__ == '__main__':
    main()
