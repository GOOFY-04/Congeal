"""Compile explicitly selected trusted Metal requests using an Apple Silicon GPU.

With --host, missing requests and required vertex partners (including source
text and macro values) and a small compiler helper are sent over SSH. Use
--plan-only to check the transfer size offline. The launcher never calls this tool.
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import shlex
import struct
import subprocess
import sys

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1]/'pebble-lab/darwin')]
from compile_requests import publish  # noqa: E402
from capture_directory import checked_directory  # noqa: E402
from image import require, span  # noqa: E402
from metal_archive import (MAX_ARCHIVE, inspect_archive, portable_slice,  # noqa: E402
                           isolate_fragments, vertex_modules)
from metal_requests import MAX_BYTES, read_requests  # noqa: E402
from metal_manifest import load_archive  # noqa: E402

HELPER = Path(__file__).with_name('archive_metal.m')
FAILURES = {
    10: 'bad compiler request', 11: 'no Metal device', 12: 'MSL compilation failed',
    13: 'unsupported shader stage', 14: 'function constants need an offline compiler',
    15: 'unsupported vertex attributes', 16: 'missing vertex function or too many stage combinations',
    17: 'unsupported pipeline descriptor', 18: 'archive serialization failed',
    19: 'archive size limit', 20: 'incomplete compiler stream', 21: 'compiler helper build failed',
}
SCRIPT = r"""
set -eu
umask 077
test "$(uname -m)" = arm64
d=$(mktemp -d -t congeal)
trap 'cd / && rm -f -- "$d"/{archive.m,compiler,archive.bin} && rmdir -- "$d"' EXIT
trap 'exit 1' HUP INT TERM
cd "$d"
dd bs=1 count=HELPER_BYTES of=archive.m 2>/dev/null
test "$(shasum -a 256 archive.m | cut -d' ' -f1)" = HELPER_HASH
xcrun clang -arch arm64 -mmacosx-version-min=13.0 -O2 -fobjc-arc -Wno-deprecated-declarations \
    -framework Foundation -framework Metal archive.m -o compiler </dev/null || exit 21
./compiler
"""


def render_plan(requests, links):
    """Group separate fragment libraries after their vertex dependencies."""
    vertices = {r['vertex'] for r in links}
    partners = {}
    keys = list(requests)
    for row in links:
        v, f = row['vertex'], row['fragment']
        require(f not in vertices and keys[v][1:3] == keys[f][1:3],
                'separate render stages need distinct libraries with matching MSL and math modes')
        # One measured descriptor per entry is enough to obtain the AIR.
        partners.setdefault(f, {}).setdefault(row['fragmentSha256'], row)
    plan = {}
    for i, key in enumerate(keys):
        if i in vertices:
            plan[key] = dict(retain=i)
        elif i not in partners:
            plan[key] = {}
    for i, group in partners.items():
        require(len(group) <= 64, 'too many fragment entries')
        plan[keys[i]] = dict(links=list(group.values()))
    return plan


def arguments(requests, plan=None):
    """Never put guest strings or filenames in a shell command or argv."""
    selected = requests if plan is None else plan
    chunks = [struct.pack('<I', len(selected))]
    pairs = []
    for key in selected:
        request, source = requests[key]
        require(key[1] in (0x10001, 0x10002, 0x20000, 0x20001, 0x20002, 0x20003, 0x20004,
                           0x30000, 0x30001, 0x30002, 0x40000),
                'unsupported archive language version')
        require(b'\0' not in source, 'embedded NUL in Metal source')
        macros = dict(s[2:].split('=', 1) for s in request['definitions'])
        extra = plan[key] if plan is not None else {}
        meta = json.dumps(dict(language=key[1], fastMath=key[2], macros=macros, **extra),
                          sort_keys=True, separators=(',', ':')).encode()
        require(0 < len(meta) <= 65536, 'macro request too long')
        pairs.append((sha256(meta).digest()+bytes.fromhex(key[0]), request['version'], key[2]))
        chunks.extend((struct.pack('<II', len(meta), len(source)), meta, source))
    require(sum(map(len, chunks)) <= MAX_BYTES, 'archive input stream exceeds 128 MiB')
    return chunks, pairs


def command(host, helper):
    script = SCRIPT.replace('HELPER_BYTES', str(len(helper))).replace('HELPER_HASH', sha256(helper).hexdigest())
    if host is None:
        require(sys.platform == 'darwin', 'local Metal archive builds require macOS')
        return ['/bin/bash', '-c', script]
    require(re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.-]{0,126}(@[A-Za-z0-9][A-Za-z0-9_.-]{0,252})?', host),
            'use a trusted SSH alias or user@host')
    return ['ssh', '-T', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes', '-o', 'ConnectTimeout=15',
            '-o', 'ClearAllForwardings=yes', '-o', 'ForwardAgent=no', '--', host, 'bash -c ' + shlex.quote(script)]


def decode(raw, pairs, plan=None):
    offset = total = 0
    targets, binaries = set(), []
    require(len(raw) <= (256 << 20) + 104*len(pairs), 'oversized Metal compiler response')
    options = list(plan.values()) if plan is not None else [{} for _ in pairs]
    require(len(options) == len(pairs), 'invalid Metal compilation plan')
    known = {}
    for i, (identity, version, fast) in enumerate(pairs):
        table_size, size = struct.unpack('<II', span(raw, offset, 8))
        require(0 < table_size <= 1 << 20 and 0 < size <= MAX_ARCHIVE, 'invalid archived library size')
        require(span(raw, offset+8, 64) == identity, 'Metal request digest mismatch')
        digest = span(raw, offset+72, 32)
        table = json.loads(span(raw, offset+104, table_size))
        archive = span(raw, offset+104+table_size, size)
        offset += 104+table_size+size
        require(sha256(archive).digest() == digest, 'Metal archive digest mismatch')
        data = portable_slice(archive)
        require(isinstance(table, dict) and all(type(k) is int for k in table.values()),
                'invalid Metal function list')
        option = options[i]
        if 'links' in option:
            expected = {}
            for row in option['links']:
                name = row['vertexSha256']
                digest = known.get(row['vertex'], {}).get(name)
                require(digest is not None, 'missing archived vertex entry')
                expected.setdefault(row['fragmentSha256'], set()).add((name, digest))
            require(set(expected) == {sha256(name.encode()).hexdigest() for name in table},
                    'missing observed render pair')
            data = isolate_fragments(data, table, expected, version, fast)
        target, entries = inspect_archive(data, version, fast)
        require(entries == table, 'archived functions differ from requested library')
        if 'retain' in option:
            known[option['retain']] = vertex_modules(data)
        targets.add(target)
        total += len(data)
        require(total <= MAX_BYTES, 'Metal library budget exceeded')
        binaries.append(data)
    require(offset == len(raw) and len(targets) == 1, 'inconsistent Metal compiler response')
    return targets.pop(), binaries


def missing_plan(requests, links, cached):
    """Preserve original capture indices for the helper's retained vertices."""
    plan = render_plan(requests, links)
    needed = requests.keys() - cached.keys()
    keys = list(requests)
    partners = {keys[row['vertex']] for key in needed for row in plan[key].get('links', ())}
    return {key: option for key, option in plan.items() if key in needed or key in partners}


def build(index, digest, destination, host, timeout, *, reuse=None, reuse_digest=None,
          offline=False, plan_only=False):
    require(1 <= timeout <= 3600, 'invalid compiler timeout')
    require((reuse is None) == (reuse_digest is None), 'supply both reuse manifest and digest')
    require(not offline or (reuse is not None and not host), 'offline builds require a reuse manifest and no host')
    if not plan_only:
        destination = checked_directory(destination)
    requests, links = read_requests(index, digest, include_links=True)
    cached, target = load_archive(reuse, reuse_digest) if reuse is not None else ({}, None)
    plan = missing_plan(requests, links, cached)
    by_request = {k: cached[k] for k in requests if k in cached}
    reused = len(by_request)
    chunks, pairs = arguments(requests, plan) if plan else ([], [])
    info = dict(libraries=len(requests), reused=reused, compileRequests=len(plan),
                cachedVertexPartners=len(plan.keys() & cached.keys()),
                sourceBytes=sum(len(requests[k][1]) for k in plan))
    if plan_only:
        return info
    if plan:
        require(not offline, 'archive cache incomplete')
        helper = HELPER.read_bytes()
        run = subprocess.run(command(host, helper), input=b''.join([helper, *chunks]),
                             capture_output=True, timeout=timeout)
        # Never forward local paths or compiler diagnostics containing source code.
        require(run.returncode == 0, FAILURES.get(run.returncode, 'connection or Metal archive build failed'))
        compiled_target, binaries = decode(run.stdout, pairs, plan)
        require(not reused or compiled_target == target, 'cached and new Metal archive targets differ')
        target = compiled_target
        for key, binary in zip(plan, binaries):
            if key in by_request:
                # A cached vertex was needed to compile a missing fragment.
                # The final manifest keeps the original validated library.
                require(vertex_modules(binary) == vertex_modules(by_request[key]),
                        'cached and recompiled vertex modules differ')
            else:
                by_request[key] = binary
    result = publish(destination, requests, (by_request[k] for k in requests),
                     archive_target=target, reused=reused)
    return dict(info, **result, target=target)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('index', type=Path, help='trusted requests.json')
    p.add_argument('--sha256', required=True, help='trusted digest of the request index')
    p.add_argument('--out', type=Path, help='new local library directory')
    p.add_argument('--reuse', type=Path, help='reuse exact variants from a trusted system archive manifest')
    p.add_argument('--reuse-sha256', help='trusted digest of the reuse manifest')
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument('--host', help='send missing sources, vertex partners and macros to this trusted SSH host')
    mode.add_argument('--plan-only', action='store_true', help='report counts and source bytes without compiling')
    mode.add_argument('--offline', action='store_true', help='require a complete local archive cache')
    mode.add_argument('--local', action='store_true', help='build locally on Apple Silicon')
    p.add_argument('--timeout', type=int, default=180)
    args = p.parse_args()
    try:
        require((args.out is None) == args.plan_only, 'supply --out only for an archive build')
        result = build(args.index, args.sha256, args.out, args.host, args.timeout,
                       reuse=args.reuse, reuse_digest=args.reuse_sha256,
                       offline=args.offline, plan_only=args.plan_only)
    except (ValueError, OSError, TypeError, subprocess.SubprocessError, RecursionError) as exc:
        print('FAIL', str(exc) if type(exc) is ValueError else type(exc).__name__, file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
