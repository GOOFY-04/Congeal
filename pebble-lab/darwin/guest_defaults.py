"""Explicit, application-scoped NSUserDefaults snapshots. No host preference access."""
import hashlib
import json
import math

from bundle import _regular
from image import require

LIMIT = 1 << 20


def application(arm64_sha, bundle_info):
    # Unity releases can share a player executable. Include the bundle ID.
    payload = json.dumps([arm64_sha, bundle_info.get('CFBundleIdentifier')], separators=(',', ':'))
    return hashlib.sha256(payload.encode('ascii')).hexdigest()


def validate(values):
    require(type(values) is dict and len(values) <= 4096, 'invalid defaults domain')
    for k, v in values.items():
        require(type(k) is str and '\0' not in k and len(k.encode()) <= 4096, 'invalid preference key')
        if type(v) is str:
            require('\0' not in v and len(v.encode()) <= LIMIT, 'invalid preference string')
        else:
            require(type(v) is bool or type(v) is int and -(1 << 63) <= v < 1 << 63
                    or type(v) is float and math.isfinite(v), 'unsupported preference value')


def unique(items):
    obj = dict(items)
    require(len(obj) == len(items), 'duplicate preference key')
    return obj


def details(data, values):
    return dict(keys=len(values), bytes=len(data), sha256=hashlib.sha256(data).hexdigest())


def read(path, identity):
    require(path.is_file() and _regular(path), 'expected a regular preferences file')
    with path.open('rb') as f:
        data = f.read(LIMIT+1)
    require(0 < len(data) <= LIMIT, 'invalid preferences file size')
    try:
        payload = json.loads(data.decode('utf-8'), object_pairs_hook=unique)
    except (ValueError, RecursionError):
        raise ValueError('invalid preferences JSON') from None
    require(type(payload) is dict and set(payload) == {'schema', 'application', 'values'}
            and type(payload['schema']) is int and payload['schema'] == 1
            and payload['application'] == identity, 'incompatible application preferences')
    values = payload['values']
    validate(values)
    return values, details(data, values)


def write(path, identity, values):
    validate(values)
    payload = dict(schema=1, application=identity, values=values)
    encoder = json.JSONEncoder(ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(',', ':'))
    data = bytearray()
    for part in encoder.iterencode(payload):
        data.extend(part.encode())
        require(len(data) < LIMIT, 'preferences exceed 1 MiB')
    data.append(10)
    with path.open('xb') as f:
        f.write(data)
    return details(data, values)
