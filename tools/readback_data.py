"""Compare private managed readbacks. All output is aggregate and contains no buffer contents."""
from collections import Counter
import hashlib
import math
from pathlib import Path
import re
import struct
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'pebble-lab/darwin'))
from image import require  # noqa: E402
from readback import CAPTURE_BYTES, CAPTURE_FILES, LIMIT  # noqa: E402
from msl import local_directory  # noqa: E402


def _readbacks(execution):
    processes = execution['processes']
    require(0 < len(processes) <= 12, 'unexpected process count')
    for proc in processes:
        transfers = proc['transferDigests']
        require(proc['transferDigestsTruncated'] is False and len(transfers) <= 16384,
                'incomplete transfer trace')
        count = 0
        for row in transfers:
            if row['direction'] != 'readback':
                continue
            count += 1
            size, digest = row['size'], row['sha256']
            yield size, digest
        require(count == proc['hashedBuffers'], 'missing readback records')


def capture_buffers(execution, directory):
    """Check every logged readback and bind every saved file to its report."""
    return _capture(execution['readbackCapture'], directory, _readbacks(execution))


def replay_buffers(execution, directory):
    """Validate changed replay results separately from synchronized guest bytes."""
    processes = execution['processes']
    require(0 < len(processes) <= 12, 'unexpected process count')
    changed = ((row['bytes'], row['replaySha256']) for p in processes
               for submission in p['computeReplays'] for row in submission.get('buffers', ())
               if row['originalSha256'] != row['replaySha256'])
    return _capture(execution['replayCapture'], directory, changed)


def replay_prefixes(execution, directory):
    """Verify both sides of every saved mismatch and recheck all permutations."""
    from compute_replay import MAX_RECORD_WINDOW, permutations, prefix_length
    rows = [b for proc in execution['processes'] for sub in proc['computeReplays']
            for b in sub.get('buffers', ()) if b.get('lastDifference', MAX_RECORD_WINDOW) < MAX_RECORD_WINDOW]
    names = ('originalPrefixSha256', 'replayPrefixSha256')
    items = ((prefix_length(b['bytes'], b['lastDifference']), b[k]) for b in rows for k in names)
    saved = _capture(execution['replayPrefixCapture'], directory, items)
    for b in rows:
        left, right = (saved[b[k]] for k in names)
        first, last = b['firstDifference'], b['lastDifference']
        require(0 <= first <= last < len(left) and left[first] != right[first] and left[last] != right[last]
                and left[:first] == right[:first] and left[last+1:] == right[last+1:],
                'incorrect replay prefix bounds')
        require(permutations(left, right, b['bytes'], first, last) == b['permutationWidths'],
                'incorrect replay prefix permutations')
    return saved


def _capture(expected, directory, items):
    path = local_directory(str(Path(directory).absolute()), 'readback data').resolve(strict=True)
    require(path.is_dir(), 'expected capture directory')
    buffers = {}
    total = duplicates = oversized = 0
    # When any readbacks were skipped for budget reasons the parent and child
    # logs alone cannot fully reconstruct their global order. Fail closed.
    for size, digest in items:
        require(type(size) is int and size > 0 and type(digest) is str and
                re.fullmatch('[0-9a-f]{64}', digest), 'invalid readback entry')
        if size > LIMIT:
            oversized += 1
            continue
        if digest in buffers:
            require(len(buffers[digest]) == size, 'inconsistent buffer lengths')
            duplicates += 1
            continue
        total += size
        require(len(buffers) < CAPTURE_FILES and total <= CAPTURE_BYTES, 'capture budget exceeded')
        file = path/(digest+'.readback')
        require(not file.is_symlink() and file.is_file() and file.resolve().parent == path
                and file.stat().st_nlink == 1 and file.stat().st_size == size,
                'missing or aliased readback')
        with file.open('rb') as f:
            data = f.read(size+1)
        require(len(data) == size and hashlib.sha256(data).hexdigest() == digest, 'corrupt readback')
        buffers[digest] = data
    actual = dict(files=len(buffers), bytes=total, duplicates=duplicates, oversized=oversized,
                  skipped=0, maxBufferBytes=LIMIT, maxFiles=CAPTURE_FILES, maxBytes=CAPTURE_BYTES)
    require(expected == actual and all(type(n) is int for n in expected.values()), 'capture summary mismatch')
    for file in path.iterdir():
        require(file.name == '.gitignore' or (file.suffix == '.readback' and file.stem in buffers),
                'unexpected capture file')
    return buffers


def records(data, width):
    """Count nonzero equal-width records in this buffer, preserving duplicates."""
    require(4 <= width <= 64 and width <= len(data) <= LIMIT and not len(data) % width,
            'incomplete record')
    empty = bytes(width)
    end = len(data.rstrip(b'\0'))
    return Counter(row for i in range(0, end, width) if (row := data[i:i+width]) != empty)


def overlap(left, right):
    """A permutation requires multiplicities on both sides to agree."""
    common = sum((left & right).values())
    return dict(left=sum(left.values()), right=sum(right.values()), common=common)


def permutation_span(left, right, width, last):
    """Longest equal multiset prefix, and unmatched rows through the last difference.

    Include every complete row up to the row covering the final changed byte,
    even if all its bytes are zero. Ignore captured lookahead. This is a layout
    hypothesis, not an indication that the remaining rows are unused.
    """
    require(type(width) is int and 1 <= width <= 64 and type(last) is int
            and 0 <= last < len(left) == len(right) <= LIMIT, 'invalid record span')
    end = (last // width + 1) * width
    require(end <= len(left) and left[last] != right[last] and left[last+1:] == right[last+1:],
            'incomplete record or incorrect final difference')
    balance = Counter()
    excess = matched = 0
    for i in range(0, end, width):
        x, y = left[i:i+width], right[i:i+width]
        # Maintain the sum of positive differences in multiplicity. Checking
        # just the set of keys would lose duplicates. A full rescan is quadratic.
        excess += balance[x] >= 0
        balance[x] += 1
        excess -= balance[y] > 0
        balance[y] -= 1
        if excess == 0:
            matched = i//width + 1
    return matched, excess


def numeric_delta(a, b):
    """Hypothetical little-endian binary32 interpretation, with no tolerance-based pass."""
    require(0 < len(a) == len(b) <= LIMIT and len(a) % 4 == 0, 'incomplete float array')
    bit_changes = nonfinite = zeros = 0
    distances = [0]*6
    absolute = relative = 0.0

    def ordered(bits):
        # A monotone integer coordinate. Both signed zeros map to zero.
        return -(bits & 0x7fffffff) if bits >> 31 else bits

    for (x, xf), (y, yf) in zip(_words(a), _words(b), strict=True):
        bit_changes += x != y
        if not math.isfinite(xf) or not math.isfinite(yf):
            nonfinite += 1
            continue
        zeros += x != y and xf == yf
        difference = abs(xf-yf)
        absolute = max(absolute, difference)
        scale = max(abs(xf), abs(yf))
        if scale:
            relative = max(relative, difference/scale)
        gap = abs(ordered(x)-ordered(y))
        distances[0 if gap == 0 else 1 if gap == 1 else 2 if gap <= 4 else
                  3 if gap <= 16 else 4 if gap <= 256 else 5] += 1
    valid = nonfinite < len(a)//4
    return dict(words=len(a)//4, wordsWithDifferentBits=bit_changes, nonfinitePairs=nonfinite,
                signedZeroChanges=zeros, maxAbsolute=absolute if valid else None,
                maxRelative=relative if valid else None,
                ulp=dict(zip(('zero', 'one', 'twoToFour', 'fiveTo16', '17To256', 'larger'),
                             distances, strict=True)))


def _words(data):
    for (bits,), (number,) in zip(struct.iter_unpack('<I', data), struct.iter_unpack('<f', data), strict=True):
        yield bits, number
