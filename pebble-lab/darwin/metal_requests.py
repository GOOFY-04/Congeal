"""Private, opt-in Metal source requests shared by a launcher and its children."""
from hashlib import sha256
import json
from pathlib import Path
import re

from image import require
from msl import TARGET, macro_digest
from capture_directory import new_directory

MAX_ENTRIES = 512
MAX_BYTES = 128 << 20


def validate(version, fast, definitions):
    require(isinstance(version, str) and re.fullmatch(r'[1-4]\.[0-9]', version)
            and type(fast) is bool, 'unsupported Metal request options')
    require(isinstance(definitions, (list, tuple)) and len(definitions) <= 128,
            'invalid Metal definition list')
    names = set()
    for flag in definitions:
        require(isinstance(flag, str) and re.fullmatch(r'-D[A-Za-z_][A-Za-z_0-9]{0,126}=[ -~]{0,512}', flag)
                and not flag.endswith('\\'), 'invalid Metal definition')
        names.add(flag.partition('=')[0])
    require(len(names) == len(definitions) and list(definitions) == sorted(definitions)
            and sum(map(len, definitions)) <= 8192, 'inconsistent Metal definitions')


def request_key(digest, version, fast, definitions):
    major, minor = map(int, version.split('.'))
    key = (digest, (major << 16) | minor, fast, None)
    return key + (macro_digest(definitions),) if definitions else key


class Capture:
    def __init__(self, path):
        self.path = new_directory(path)
        self.requests, self.sources = {}, set()
        self.indices, self.links = {}, {}
        self.total = 0

    def add(self, source, version, fast, definitions):
        validate(version, fast, definitions)
        digest = sha256(source).hexdigest()
        key = request_key(digest, version, fast, definitions)
        if key in self.indices:
            return self.indices[key]
        require(len(self.requests) < MAX_ENTRIES, 'too many distinct Metal requests')
        if digest not in self.sources:
            require(0 < len(source) <= 4 << 20 and self.total + len(source) <= MAX_BYTES,
                    'Metal capture source budget exceeded')
            with (self.path/(digest + '.metal')).open('xb') as out:
                out.write(source)
            self.sources.add(digest)
            self.total += len(source)
        self.indices[key] = len(self.requests)
        self.requests[key] = dict(sha256=digest, version=version, fastMath=fast, definitions=list(definitions))
        return self.indices[key]

    def link(self, vm, state):
        """Record actual cross-library render pairs without storing symbol names."""
        v, f = state['vertexFunction'], state['fragmentFunction']
        if not f:
            return
        a, b = (vm.function_records.get(fn, {}).get('captureIndex') for fn in (v, f))
        if a is None or b is None or a == b:
            return
        mrt = state['mrtColors']
        colors = [c.pixel for c in mrt] if mrt is not None else [state['graphics'].pixel]
        while colors and colors[-1] == 0:
            colors.pop()

        def symbol(fn):
            return sha256(vm.metal_functions[fn].encode('utf8')).hexdigest()

        row = dict(vertex=a, fragment=b, vertexSha256=symbol(v), fragmentSha256=symbol(f),
                   colors=colors, samples=state['rasterSampleCount'], depth=state['depthAttachmentPixelFormat'],
                   stencil=state['stencilAttachmentPixelFormat'])
        self.links[json.dumps(row, sort_keys=True)] = row
        require(len(self.links) <= 4096, 'too many distinct Metal render pairs')

    def finish(self):
        doc = dict(schema=1, target=TARGET, requests=list(self.requests.values()))
        if self.links:
            doc.update(schema=2, renderPairs=list(self.links.values()))
        raw = (json.dumps(doc, indent=2, ensure_ascii=True)+'\n').encode()
        with (self.path/'requests.json').open('xb') as out:
            out.write(raw)
        return dict(requests=len(self.requests), sources=len(self.sources), bytes=self.total,
                    sha256=sha256(raw).hexdigest())


def read_requests(path, expected, *, include_links=False):
    """Check every option and source before invoking either offline compiler."""
    path = Path(path).resolve(strict=True)
    require(path.is_file() and 0 < path.stat().st_size <= 16 << 20, 'invalid Metal request index size')
    raw = path.read_bytes()
    require(sha256(raw).hexdigest() == expected.lower(), 'Metal request index digest mismatch')
    doc = json.loads(raw)
    require(isinstance(doc, dict) and type(doc.get('schema')) is int and doc['schema'] in (1, 2)
            and doc.get('target') == TARGET, 'unsupported Metal request format')
    rows = doc.get('requests')
    require(isinstance(rows, list) and 1 <= len(rows) <= MAX_ENTRIES, 'invalid request count')
    requests, sources, total = {}, {}, 0
    for row in rows:
        require(isinstance(row, dict) and set(row) == {'sha256', 'version', 'fastMath', 'definitions'},
                'invalid Metal request')
        digest, version, fast, definitions = (row[k] for k in ('sha256', 'version', 'fastMath', 'definitions'))
        validate(version, fast, definitions)
        require(isinstance(digest, str) and re.fullmatch('[a-f0-9]{64}', digest), 'invalid source digest')
        key = request_key(digest, version, fast, definitions)
        require(key not in requests, 'duplicate Metal request')
        if digest not in sources:
            src = path.parent/(digest+'.metal')
            require(src.is_file() and src.resolve(strict=True) == src, 'unexpected Metal source path')
            size = src.stat().st_size
            total += size
            require(0 < size <= 4 << 20 and total <= MAX_BYTES, 'oversized Metal request set')
            with src.open('rb') as f:
                source = f.read(size+1)
            require(len(source) == size and sha256(source).hexdigest() == digest, 'Metal source digest mismatch')
            sources[digest] = source
        requests[key] = (row, sources[digest])
    links = doc.get('renderPairs', [])
    require(isinstance(links, list) and len(links) <= 4096 and bool(links) == (doc['schema'] == 2),
            'inconsistent render pair list')
    for row in links:
        require(isinstance(row, dict) and set(row) == {'vertex', 'fragment', 'vertexSha256', 'fragmentSha256',
                                                       'colors', 'samples', 'depth', 'stencil'},
                'invalid Metal render pair')
        require(all(type(row[k]) is int and 0 <= row[k] < len(requests) for k in ('vertex', 'fragment'))
                and row['vertex'] != row['fragment']
                and all(isinstance(row[k], str) and re.fullmatch('[a-f0-9]{64}', row[k])
                        for k in ('vertexSha256', 'fragmentSha256')), 'invalid Metal function reference')
        colors = row['colors']
        require(isinstance(colors, list) and len(colors) <= 8
                and all(type(p) is int and 0 <= p <= 65535 for p in [*colors, row['depth'], row['stencil']])
                and type(row['samples']) is int and row['samples'] in (1, 2, 4, 8, 16, 32, 64),
                'invalid Metal attachment formats')
    return (requests, links) if include_links else requests
