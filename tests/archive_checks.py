"""Test macOS Metal pipeline archive handling without a Mac or Vulkan."""
from hashlib import sha256
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'tools'))
import compile_archive as tool  # noqa: E402
from metal_archive import inspect_archive, portable_slice  # noqa: E402
from metal_manifest import load  # noqa: E402
from metal_requests import Capture, read_requests  # noqa: E402


def library(*, word=b'kernel', extra=b'', dialect=3, attrs=b'', target=b'air64_v28-apple-macosx26.5.0'):
    # Metadata test only. A synthetic payload is deliberately not submitted to a driver.
    ir = b'BC\xc0\xde' + b'air.compile.fast_math_enable' + extra + b'\0' + target
    module = struct.pack('<5I', 0x0b17c0de, 0, 20, len(ir), 0xffffffff)+ir
    tags = [(b'NAME', word+b'\0'), (b'TYPE', b'\2'), (b'HASH', sha256(module).digest()),
            (b'OFFT', bytes(24)), (b'VERS', struct.pack('<4H', 2, 8, dialect, 0)),
            (b'MDSZ', struct.pack('<Q', len(module)))]
    entry = b''.join(k+struct.pack('<H', len(v))+v for k, v in tags)+attrs+b'ENDT'
    size = len(entry)+4
    pos = 92+size
    return (b'MTLB'+bytes.fromhex('01800200090000811a000500') +
            struct.pack('<9Q', pos+16+len(module), 88, size, pos, 8, pos+8, 8, pos+16, len(module)) +
            struct.pack('<2I', 1, size)+entry+(b'\x08\0\0\0ENDT')*2+module)


def archive(data, cpu=0x01000017, start=32, align=4):
    return struct.pack('>7I', 0xcbfebabe, 1, cpu, 12, start, len(data), align)+bytes(4)+data


def packet(identity, table=b'{"kernel":2}', data=None):
    raw = archive(library() if data is None else data)
    return struct.pack('<II', len(table), len(raw))+identity+sha256(raw).digest()+table+raw


class ArchiveChecks(unittest.TestCase):
    def test_members(self):
        data = library()
        self.assertEqual(portable_slice(archive(data)), data)
        two = struct.pack('>12I', 0xcbfebabe, 2, 0x01000017, 12, 48, len(data), 4, 0x01000013, 0, 48, 1, 4)
        for raw in (data, archive(data)[:-1], archive(data, cpu=0x01000013), two+data,
                    archive(data, start=24), archive(data, align=30), archive(data, align=6),
                    archive(data[4:]), archive(data, start=0xffffffff), b'\xcb\xfe\xba\xbe'):
            with self.assertRaises(ValueError):
                portable_slice(raw)

    def test_fields(self):
        data = library()
        target, functions = inspect_archive(data, '3.0', True)
        self.assertEqual((target, functions), ('air64_v28-apple-macosx26.5.0', {'kernel': 2}))
        for wrong in (library(attrs=b'CNST\0\0'), library(extra=b'air.linked_constants_signature'),
                      library(extra=b'air.compile.fast_math_disable'), library(attrs=b'NAME\0\0'),
                      library(word=b'bad\0name'), library(dialect=2), library(target=b'air64-apple-macosx13.0.0'),
                      data[:32], data[:-1], data.replace(b'HASH', b'ZZZZ'), data.replace(b'VERS', b'XXXX'),
                      data.replace(b'kernel\0', b'kernelX'), data.replace(b'TYPE\x01\0\2', b'TYPE\x01\0\3'),
                      data.replace(b'BC\xc0\xde', b'BC\0\0'), data.replace(b'ENDT', b'EEEE')):
            with self.assertRaises(ValueError):
                inspect_archive(wrong, '3.0', True)
        with self.assertRaises(ValueError):
            inspect_archive(data, '3.0', False)
        for pos in (0, 6, 16, 24, 32, 40, 48, 56, 64, 72, 80, 88, 92, 100,
                    data.index(b'OFFT')+22, data.index(b'MDSZ')+6, data.index(b'HASH')+6):
            with self.assertRaises(ValueError, msg=str(pos)):
                inspect_archive(data[:pos]+b'\xff'+data[pos+1:], '3.0', True)

    def test_protocol(self):
        key = bytes(range(64))
        pairs = [(key, '3.0', True)]
        raw = packet(key)
        self.assertEqual(tool.decode(raw, pairs)[1], [library()])
        for bad in (packet(key[::-1]), packet(key, b'{"kernel":true}'), packet(key, b'{"foo":2}'),
                    packet(key, b'{"kernel":2.0}'), packet(key, b'invalid'), raw[:-8],
                    raw+b'123', raw[:104], raw[8:], raw[:-1]+b'!'):
            with self.assertRaises(ValueError):
                tool.decode(bad, pairs)
        with self.assertRaises(ValueError):
            tool.decode(raw, pairs*2)

    def test_build(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cap = Capture(root/'in')
            secret = b'prominent_test_marker'
            cap.add(secret, '3.0', True, ['-DN=(*private*)'])
            digest = cap.finish()['sha256']
            path = root/'in/requests.json'
            requests = read_requests(path, digest)
            chunks, pairs = tool.arguments(requests)
            response = packet(pairs[0][0])
            with patch.object(tool.subprocess, 'run') as run:
                run.return_value.returncode = 0
                run.return_value.stdout = response
                out = root/'compiled'
                report = tool.build(path, digest, out, 'metal-reference', 30)
                self.assertEqual(run.call_args.kwargs['input'], tool.HELPER.read_bytes()+b''.join(chunks))
                self.assertNotIn(secret.decode(), ' '.join(run.call_args.args[0]))
                self.assertNotIn('private', ' '.join(run.call_args.args[0]))
                self.assertIn('StrictHostKeyChecking=yes', run.call_args.args[0])
                file = out/'manifest.json'
                self.assertNotIn(secret, file.read_bytes())
                self.assertNotIn(b'private', file.read_bytes())
                self.assertEqual(load(file, report['sha256']), {next(iter(requests)): library()})
                with self.assertRaises(ValueError):
                    load(file, report['sha256'], allow_archive=False)
                meta = json.loads(file.read_bytes())
                for key, value in (('kind', None), ('target', 'air64-apple-macosx13.0'), ('schema', 2)):
                    modified = json.dumps(dict(meta, **{key: value})).encode()
                    file.write_bytes(modified)
                    with self.assertRaises(ValueError):
                        load(file, sha256(modified).hexdigest())
                run.reset_mock()
                for expected, host in [('f'*64, 'metal-reference'), (digest, 'bad host'), (digest, '-x'),
                                       (digest, 'foo;touch')]:
                    with self.assertRaises(ValueError):
                        tool.build(path, expected, root/'bad', host, 30)
                run.assert_not_called()
                for status in (0, 14, 255):
                    run.return_value.returncode = status
                    run.return_value.stdout = response[:-1]
                    with self.assertRaises(ValueError):
                        tool.build(path, digest, root/'bad', 'metal-reference', 30)
                    self.assertFalse((root/'bad').exists())


if __name__ == '__main__':
    unittest.main()
