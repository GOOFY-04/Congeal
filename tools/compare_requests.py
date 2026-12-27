"""Compare two private, digest-pinned Metal captures locally, ignoring enumeration order."""
import argparse
from collections import Counter
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'pebble-lab/darwin'))
from image import require  # noqa: E402
from metal_manifest import load  # noqa: E402
from metal_requests import read_requests  # noqa: E402


def _read(index, digest):
    requests, links = read_requests(index, digest, include_links=True)
    # Resolve positions against this index *before* comparing. Keep the
    # complete options, including distinct variants of the same source.
    variants = [(row['sha256'], row['version'], row['fastMath'], tuple(row['definitions']))
                for row, _ in requests.values()]
    pairs = Counter((variants[row['vertex']], row['vertexSha256'],
                     variants[row['fragment']], row['fragmentSha256'],
                     tuple(row['colors']), row['depth'], row['stencil'], row['samples'])
                    for row in links)
    return Counter(variants), pairs, set(requests)


def _delta(before, after):
    return dict(shared=sum((before & after).values()), added=sum((after - before).values()),
                removed=sum((before - after).values()))


def compare(reference, reference_sha256, index, sha256, manifest=None, manifest_sha256=None):
    require((manifest is None) == (manifest_sha256 is None), 'expected a manifest and its digest together')
    old, old_pairs, _ = _read(reference, reference_sha256)
    new, new_pairs, keys = _read(index, sha256)
    result = dict(same=old == new and old_pairs == new_pairs, requests=_delta(old, new),
                  renderPairs=_delta(old_pairs, new_pairs))
    if manifest is not None:
        libraries = load(manifest, manifest_sha256).keys()
        result['libraries'] = dict(covered=len(keys & libraries), missing=len(keys - libraries),
                                   unused=len(libraries - keys))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('reference', type=Path, help='previous requests.json')
    parser.add_argument('index', type=Path, help='new requests.json')
    parser.add_argument('--reference-sha256', required=True, help='trusted digest of the previous index')
    parser.add_argument('--sha256', required=True, help='trusted digest of the new index')
    parser.add_argument('--manifest', type=Path, help='also check library coverage of the new requests')
    parser.add_argument('--manifest-sha256', help='trusted digest of the library manifest')
    try:
        report = compare(**vars(parser.parse_args()))
    except (OSError, ValueError, TypeError, RuntimeError) as exc:
        # Avoid printing filenames, shader text or preprocessor values.
        print('FAIL', str(exc) if type(exc) is ValueError else type(exc).__name__, file=sys.stderr)
        return 2
    print(json.dumps(report))
    return int(not report['same'] or report.get('libraries', {}).get('missing', 0) != 0)


if __name__ == '__main__':
    raise SystemExit(main())
