"""Local trusted reference bundle for repeatable ARM64 Metal render comparisons."""
import json
from pathlib import Path
import re

from capture_directory import checked_directory, new_directory
from compare_compute import digest
from image import Image, require
from metal_manifest import load_archive
from msl import local_directory


def mode(args):
    if getattr(args, 'highlights', False):
        return 'highlights'
    return 'gbuffer' if args.gbuffer else 'strided' if args.strided else 'indirect' if args.indirect else 'direct'


def library_count(args):
    return {'gbuffer': 3, 'highlights': 4}.get(mode(args), 2)


def source_hash(args):
    name = {'gbuffer': 'dual_gbuffer.m', 'highlights': 'dual_highlights.m'}.get(mode(args), 'dual_render.m')
    return digest((Path(__file__).resolve().parents[1]/'tests'/name).read_bytes())


def options(args):
    require(bool(args.reuse_reference) == bool(args.reference_sha256),
            'provide a trusted reference and its SHA-256 together')
    require(not (args.save_reference and args.reuse_reference), 'cannot save and replay together')
    if args.save_reference:
        checked_directory(args.save_reference)
    if args.reuse_reference:
        require(not args.host and re.fullmatch('[0-9a-f]{64}', args.reference_sha256),
                'offline reference requires a digest and no SSH host')


def save(args, model, source, binary, pixels, archive, libraries):
    """Retain only this self-authored fixture, its output and the exact verified libraries."""
    require(source == source_hash(args), 'changed reference source')
    pin = archive['sha256']
    libs, _ = load_archive(libraries/'manifest.json', pin)
    index = (libraries/'manifest.json').read_bytes()
    require(digest(index) == pin and len(libs) == library_count(args)
            and all(row['file'] == f'library-{i:04d}.metallib'
                    for i, row in enumerate(json.loads(index)['libraries'])), 'changed reference libraries')
    directory = new_directory(args.save_reference)
    contents = dict(schema=1, mode=mode(args), native=model, sourceSha256=source,
                    arm64Sha256=digest(binary), pixelsSha256=digest(pixels), archiveSha256=pin)
    raw = (json.dumps(contents, indent=2)+'\n').encode('ascii')
    # Write a completion marker last. No guest-derived path is opened.
    for name, data in [('RenderProbe', binary), ('reference.bin', pixels),
                       *((f'library-{i:04d}.metallib', data) for i, data in enumerate(libs.values())),
                       ('manifest.json', index), ('reference.json', raw)]:
        with (directory/name).open('xb') as f:
            f.write(data)
    return digest(raw)


def _read(root, name, limit, pin):
    file = root/name
    require(not file.is_symlink() and file.resolve(strict=True) == file and file.is_file()
            and file.stat().st_nlink == 1 and 0 < file.stat().st_size <= limit, 'invalid reference file')
    with file.open('rb') as f:
        raw = f.read(limit+1)
    require(len(raw) <= limit and digest(raw) == pin, 'invalid reference digest')
    return raw


def restore(args):
    """Validate all bytes before staging a private copy for the Windows guest."""
    root = local_directory(str(Path(args.reuse_reference).absolute()), 'reference').resolve(strict=True)
    require(root.is_dir(), 'expected a reference directory')
    raw = _read(root, 'reference.json', 2048, args.reference_sha256)
    doc = json.loads(raw)
    keys = ('arm64Sha256', 'pixelsSha256', 'archiveSha256', 'sourceSha256')
    require(type(doc) is dict and set(doc) == set(keys) | {'schema', 'mode', 'native'}
            and type(doc['schema']) is int and doc['schema'] == 1 and doc['mode'] == mode(args)
            and isinstance(doc['native'], str) and re.fullmatch(r'Apple M[0-9]+(?: (?:Max|Pro|Ultra))?', doc['native'])
            and all(type(doc[k]) is str and re.fullmatch('[0-9a-f]{64}', doc[k]) for k in keys)
            and doc['sourceSha256'] == source_hash(args), 'incompatible reference')
    binary = _read(root, 'RenderProbe', 4 << 20, doc['arm64Sha256'])
    pixels = _read(root, 'reference.bin', 65536, doc['pixelsSha256'])
    require(Image(binary).raw == binary, 'expected one ARM64 image')
    pin = doc['archiveSha256']
    manifest = _read(root, 'manifest.json', 2 << 20, pin)
    items = json.loads(manifest)['libraries']
    require(type(items) is list and len(items) == library_count(args), 'wrong reference library count')
    for i, item in enumerate(items):
        name = f'library-{i:04d}.metallib'
        require(type(item) is dict and item.get('file') == name, 'unexpected reference filename')
        _read(root, name, 4 << 20, item['librarySha256'])
    load_archive(root/'manifest.json', pin)
    return (doc['native'], doc['sourceSha256'], binary, pixels), root/'manifest.json', pin
