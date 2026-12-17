"""Private, opt-in Metal source requests shared by a launcher and its children."""
from hashlib import sha256
import json
from pathlib import Path
import re

from image import require
from msl import TARGET, local_directory, macro_digest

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


def checked_directory(path):
    lexical = Path(path).absolute()
    path = local_directory(str(lexical), 'Metal requests').resolve()
    require(not any(p.suffix.lower() == '.app' for root in (lexical, path) for p in (root, *root.parents))
            and not lexical.is_symlink() and not path.exists(), 'choose a new directory outside app bundles')
    return path


def new_directory(path):
    path = checked_directory(path)
    path.mkdir(mode=0o700, parents=True)
    # Captured source and macro values can contain arbitrary private text.
    with (path/'.gitignore').open('x', encoding='ascii') as out:
        out.write('*\n')
    return path


class Capture:
    def __init__(self, path):
        self.path = new_directory(path)
        self.requests, self.sources = {}, set()
        self.total = 0

    def add(self, source, version, fast, definitions):
        validate(version, fast, definitions)
        digest = sha256(source).hexdigest()
        key = request_key(digest, version, fast, definitions)
        if key in self.requests:
            return
        require(len(self.requests) < MAX_ENTRIES, 'too many distinct Metal requests')
        if digest not in self.sources:
            require(0 < len(source) <= 4 << 20 and self.total + len(source) <= MAX_BYTES,
                    'Metal capture source budget exceeded')
            with (self.path/(digest + '.metal')).open('xb') as out:
                out.write(source)
            self.sources.add(digest)
            self.total += len(source)
        self.requests[key] = dict(sha256=digest, version=version, fastMath=fast, definitions=list(definitions))

    def finish(self):
        doc = dict(schema=1, target=TARGET, requests=list(self.requests.values()))
        raw = (json.dumps(doc, indent=2, ensure_ascii=True)+'\n').encode()
        with (self.path/'requests.json').open('xb') as out:
            out.write(raw)
        return dict(requests=len(self.requests), sources=len(self.sources), bytes=self.total,
                    sha256=sha256(raw).hexdigest())


def read_requests(path, expected):
    """Check every option and source before invoking either offline compiler."""
    path = Path(path).resolve(strict=True)
    require(path.is_file() and 0 < path.stat().st_size <= 16 << 20, 'invalid Metal request index size')
    raw = path.read_bytes()
    require(sha256(raw).hexdigest() == expected.lower(), 'Metal request index digest mismatch')
    doc = json.loads(raw)
    require(isinstance(doc, dict) and type(doc.get('schema')) is int and doc['schema'] == 1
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
    return requests
