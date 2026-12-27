"""Private hypothesis checks for Feature Matching intermediates.

The slot numbers below refer to first-reference order within the pinned guest
submissions. No guest addresses, bytes or particular input values are exported.
Every check supplements the launcher's existing whole-buffer comparison.
"""
from collections import Counter
import hashlib
import math
import struct

from readback_data import permutation_span
from replay_summary import check

SIDES = ('original', 'replay')


def rows(data, count, width):
    check(0 < count <= len(data)//width, 'incomplete candidate table')
    return [data[j:j+width] for j in range(0, count*width, width)]


def counted(buf, n):
    """Confirm an independently observed count against both 4-byte output digests."""
    digest = hashlib.sha256(struct.pack('<I', n)).hexdigest()
    return (buf['bytes'] == 4 and buf['originalSha256'] == buf['replaySha256'] == digest)


def changed(buffers, saved, index, size):
    b = buffers[index]
    check(b['bytes'] == size and 'lastDifference' in b, 'unexpected scratch layout')
    return tuple(saved[b[key+'PrefixSha256']] for key in SIDES)


def coupled(feature, descriptor, n):
    """Compare the multiset of paired rows to preserve associations."""
    return Counter(zip(rows(feature, n, 24), rows(descriptor, n, 32), strict=True))


def top_candidates(coords, candidates, k, width=24):
    check(width in (20, 24) and 0 < k < len(candidates) and all(len(x) == width for x in candidates)
          and all(len(x) == 8 for x in coords), 'invalid ranked candidate shape')
    check(not (Counter(x[:8] for x in candidates) - Counter(coords)), 'unknown candidate coordinates')
    scored = [(struct.unpack_from('<f', x, 8)[0], x) for x in candidates]
    check(all(math.isfinite(x) for x, _ in scored), 'non-finite rank')
    scored.sort(key=lambda item: item[0], reverse=True)
    check(scored[k-1][0] > scored[k][0], 'tie at selection boundary')
    return Counter(row for _, row in scored[:k])


def compare(version, buffers, saved, original, replay):
    check(version in ('6.7.1', '7.1.2'), 'unsupported release')
    older = version == '6.7.1'
    x, t, count_slot, width = (3, 6, 46, 24) if older else (12, 15, 57, 20)
    xy = changed(buffers, saved, x, 23939040 if older else 47810328)
    tables = changed(buffers, saved, t, 96000 if older else 29906160)
    n, dx = permutation_span(*xy, 8, buffers[x]['lastDifference'])
    m, dt = permutation_span(*tables, width, buffers[t]['lastDifference'])
    check(counted(buffers[count_slot], n), 'coordinate count mismatch')
    right = 21 if older else 3
    right_count = int.from_bytes(original[right-1], 'little')
    check(original[right-1] == replay[right-1], 'different feature counts')
    if older:
        # No independent length for the 24-byte span. Validate its contents
        # against the counted coordinates and synchronized feature table.
        k = int.from_bytes(original[17], 'little')
        check(original[17] == replay[17] and counted(buffers[47], k), 'selected count mismatch')
        descriptors(buffers, saved, original, replay)
    else:
        check(counted(buffers[58], m), 'candidate count mismatch')
        # Infer the suffix from the intersection, then require evidence for
        # its starting offset from an independent four-byte buffer.
        source = Counter(rows(tables[0], m, width))
        k = sum((source & Counter(rows(original[right], right_count, width))).values())
        check(counted(buffers[43], right_count-k), 'suffix offset mismatch')
    check(0 < k <= right_count, 'invalid suffix size')
    for i, data in enumerate((original, replay)):
        best = top_candidates(rows(xy[i], n, 8), rows(tables[i], m, width), k, width)
        selected = rows(data[right], right_count, width)[-k:]
        check(best == Counter(selected), 'ranked prefix does not explain the right feature suffix')
    return dict(coordinates=n, coordinateExcess=dx, candidates=m, candidateExcess=dt, selected=k)


def descriptors(buffers, saved, original, replay):
    for slot, index, side in ((11, 19, 13), (31, 21, 33)):
        desc = changed(buffers, saved, slot, 128000)
        table = changed(buffers, saved, side, 96000)
        count = int.from_bytes(original[index-1], 'little')
        check(original[index-1] == replay[index-1], 'different feature counts')
        # Check up through the last differing member of either column. The
        # full buffer comparison established that later rows are unchanged.
        end = max(buffers[slot]['lastDifference']//32, buffers[side]['lastDifference']//24)+1
        check(end <= count and all(data[index].startswith(table[i]) and
              hashlib.sha256(data[index]).hexdigest() == buffers[side][SIDES[i]+'Sha256']
              for i, data in enumerate((original, replay)))
              and coupled(original[index], desc[0], end) == coupled(replay[index], desc[1], end),
              'feature to descriptor association changed')
