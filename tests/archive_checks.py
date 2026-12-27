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
from compare_requests import compare  # noqa: E402
from metal_archive import inspect_archive, portable_slice, vertex_modules, isolate_fragments  # noqa: E402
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

    def test_fragment_isolation(self):
        # Real cross-library archives contain one extra vertex module.
        # Build small distinct payloads and verify byte identity, not just names.
        fs = library(word=b'paint', extra=b'fragment', attrs=b'RFLT\x08\0'+bytes(8))
        vs = library(word=b'point', extra=b'vertex')
        fs = fs.replace(b'TYPE\1\0\2', b'TYPE\1\0\1')
        vs = vs.replace(b'TYPE\1\0\2', b'TYPE\1\0\0')

        def parts(raw):
            _, size, pub, _, private, _, air, _ = struct.unpack_from('<8Q', raw, 24)
            return raw[92:92+size], raw[pub:private], raw[private:air], raw[air:]

        a, pub, priv, first = parts(vs)
        b, pub2, priv2, second = parts(fs)
        b = b.replace(b'OFFT\x18\0'+bytes(24), b'OFFT\x18\0'+struct.pack('<3Q', 8, 8, len(first)))
        pos = 92+len(a+b)+4
        size = pos+32+len(first+second)
        combined = (fs[:16]+struct.pack('<9Q', size, 88, len(a+b), pos, 16, pos+16, 16, pos+32,
                                         len(first+second))+struct.pack('<I', 2)+a+b+b'ENDT'+pub+pub2+priv+priv2+
                    first+second)
        f, v = sha256(b'paint').hexdigest(), sha256(b'point').hexdigest()
        self.assertEqual(inspect_archive(combined, '3.0', True)[1], {'paint': 1, 'point': 0})
        mod = vertex_modules(vs)[v]
        self.assertEqual(mod, sha256(first).digest())
        expected = {f: {(v, mod)}}
        result = isolate_fragments(combined, {'paint': 1}, expected, '3.0', True)
        self.assertEqual(inspect_archive(result, '3.0', True)[1], {'paint': 1})
        self.assertEqual(parts(result)[1:], (pub2, priv2, second))
        self.assertNotIn(b'RFLT', result)
        self.assertNotIn(first, result)
        for table, partners in [({'foo': 1}, expected), ({'paint': 2}, expected), ({'paint': 1}, {}),
                                ({'paint': 1}, {f: {(f, mod)}}), ({'paint': 1}, {f: {(v, bytes(32))}}),
                                ({'paint': 1}, {**expected, 'other': {(v, bytes(32))}})]:
            with self.assertRaises(ValueError):
                isolate_fragments(combined, table, partners, '3.0', True)
        # Deliberately put the fragment library first in the guest request list.
        vertex = ('b'*64, 0x30000, True, None)
        fragment = ('a'*64, 0x30000, True, None)
        links = [dict(vertex=1, fragment=0, vertexSha256=v, fragmentSha256=f,
                      colors=[80], samples=1, depth=0, stencil=0)]
        plan = tool.render_plan({fragment: (), vertex: ()}, links)
        self.assertEqual(list(plan), [vertex, fragment])
        x, y = b'v'*64, b'f'*64
        stream = packet(x, b'{"point":0}', vs)+packet(y, b'{"paint":1}', combined)
        identities = [(x, '3.0', True), (y, '3.0', True)]
        self.assertEqual(tool.decode(stream, identities, plan)[1], [vs, result])
        for wrong in ('vertexSha256', 'fragmentSha256'):
            altered = tool.render_plan({fragment: (), vertex: ()}, [dict(links[0], **{wrong: '0'*64})])
            with self.assertRaises(ValueError):
                tool.decode(stream, identities, altered)
        with self.assertRaises(ValueError):
            tool.render_plan({fragment: (), ('b'*64, 0x20003, True, None): ()}, links)
        with self.assertRaises(ValueError):
            tool.render_plan({fragment: (), vertex: ()}, links+[dict(links[0], vertex=0, fragment=1)])

    def test_compare_captures(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cap = Capture(root/'in')
            cap.add(b'v', '3.0', True, [])
            cap.add(b'v', '3.0', True, ['-DN=1'])
            cap.add(b'f', '3.0', True, [])
            pair = dict(vertex=0, fragment=2, vertexSha256='a'*64, fragmentSha256='b'*64,
                        colors=[80, 70], depth=252, stencil=0, samples=1)
            cap.links = {0: pair, 1: dict(pair, vertex=1, samples=4)}
            pin = cap.finish()['sha256']
            reference, new = root/'in/requests.json', root/'in/other.json'
            original = json.loads(reference.read_bytes())
            a, b, c = original['requests']
            links = [dict(pair, vertex=2, fragment=0, samples=4), dict(pair, vertex=1, fragment=0)]

            def check(rows=(c, a, b), pairs=links, *args):
                raw = json.dumps(dict(original, requests=rows, renderPairs=pairs)).encode()
                new.write_bytes(raw)
                return compare(reference, pin, new, sha256(raw).hexdigest(), *args)

            self.assertEqual(check(), dict(same=True, requests=dict(shared=3, removed=0, added=0),
                                           renderPairs=dict(shared=2, removed=0, added=0)))
            for field, value in [('fastMath', False), ('version', '2.3'), ('definitions', ['-DN=2'])]:
                result = check([c, a, dict(b, **{field: value})])
                self.assertFalse(result['same'])
                self.assertEqual(result['requests'], dict(shared=2, removed=1, added=1))
                self.assertEqual(result['renderPairs']['shared'], 1)
            for field, value in [('vertex', 1), ('fragment', 1), ('colors', [70, 80]), ('depth', 0),
                                 ('stencil', 253), ('samples', 2), ('vertexSha256', 'c'*64),
                                 ('fragmentSha256', 'd'*64)]:
                result = check(pairs=[dict(links[0], **{field: value}), links[1]])
                self.assertFalse(result['same'])
                self.assertEqual(result['renderPairs'], dict(shared=1, removed=1, added=1))
            self.assertFalse(check(pairs=links*2)['same'])
            with self.assertRaises(ValueError):
                check(pairs=[dict(pair, vertex=3)])
            with self.assertRaises(ValueError):
                compare(reference, pin, reference, 'a'*64)
            with self.assertRaises(ValueError):
                compare(reference, pin, reference, pin, reference)
            # Only one of three variants available, even though two share source bytes.
            subset = Capture(root/'subset')
            subset.add(b'v', '3.0', True, [])
            manifest = root/'compiled/manifest.json'
            requests = read_requests(root/'subset/requests.json', subset.finish()['sha256'])
            info = tool.publish(manifest.parent, requests, iter([library()]),
                                archive_target='air64_v28-apple-macosx26.5.0')
            result = check([c, a, b], links, manifest, info['sha256'])
            self.assertEqual(result['libraries'], dict(covered=1, missing=2, unused=0))
            with self.assertRaises(ValueError):
                check([c, a, b], links, manifest, '0'*64)
            (reference.parent/(a['sha256']+'.metal')).write_bytes(b'x')
            with self.assertRaises(ValueError):
                check()

    def test_incremental_archive_build(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = b'already_cached_private_kernel'
            cap = Capture(root/'in')
            cap.add(source, '3.0', True, ['-DN=1'])
            cap.add(b'missing', '3.0', True, [])
            pin = cap.finish()['sha256']
            path = root/'in/requests.json'
            requests = read_requests(path, pin)
            a, b = requests
            target = 'air64_v28-apple-macosx26.5.0'
            seed = tool.publish(root/'seed', {a: requests[a]}, [library()], archive_target=target)
            reuse = dict(reuse=root/'seed/manifest.json', reuse_digest=seed['sha256'])
            def build(destination='out', **extra):
                return tool.build(path, pin, root/destination, None, 30, **{**reuse, **extra})
            with patch.object(tool.subprocess, 'run') as run:
                self.assertEqual(build(plan_only=True), dict(libraries=2, reused=1,
                    compileRequests=1, cachedVertexPartners=0, sourceBytes=7))
                self.assertFalse((root/'out').exists())
                for bad in (dict(offline=True), dict(reuse_digest='a'*64), dict(reuse=None)):
                    with self.assertRaises(ValueError):
                        build(**bad)
                run.assert_not_called()
                chunks, pairs = tool.arguments(requests, {b: {}})
                self.assertEqual(chunks[0], struct.pack('<I', 1))
                self.assertNotIn(source, b''.join(chunks))
                self.assertNotIn(b'"N":"1"', b''.join(chunks))
                run.return_value.returncode = 0
                run.return_value.stdout = packet(pairs[0][0], data=library(target=b'air64_v28-apple-macosx26.6.0'))
                with self.assertRaisesRegex(ValueError, 'targets differ'):
                    tool.build(path, pin, root/'out', 'metal-reference', 30, **reuse)
                self.assertFalse((root/'out').exists())
                run.return_value.stdout = packet(pairs[0][0], data=library(extra=b'new'))
                result = tool.build(path, pin, root/'out', 'metal-reference', 30, **reuse)
                self.assertEqual(run.call_args.kwargs['input'], tool.HELPER.read_bytes()+b''.join(chunks))
                self.assertEqual(load(root/'out/manifest.json', result['sha256']),
                                 {a: library(), b: library(extra=b'new')})
                run.reset_mock()
                reuse = dict(reuse=root/'out/manifest.json', reuse_digest=result['sha256'])
                completed = build('complete', offline=True)
                self.assertEqual(completed['sha256'], result['sha256'])
                self.assertEqual((completed['reused'], completed['compileRequests'], completed['sourceBytes']),
                                 (2, 0, 0))
                self.assertEqual(tool.build(path, pin, root/'silent', 'metal-reference', 30, **reuse),
                                 completed)
                run.assert_not_called()
                (root/'out/library-0000.metallib').write_bytes(b'bad')
                with self.assertRaises(ValueError):
                    build('tampered', offline=True)
                self.assertFalse((root/'tampered').exists())

    def test_incremental_vertex_dependencies(self):
        v, f = sha256(b'point').hexdigest(), sha256(b'paint').hexdigest()
        links = [dict(vertex=2, fragment=0, vertexSha256=v, fragmentSha256=f,
                      colors=[80], samples=1, depth=0, stencil=0)]
        fragment, kernel, vertex = [(letter*64, 0x30000, True, None) for letter in 'abc']
        requests = dict.fromkeys((fragment, kernel, vertex))
        plan = tool.missing_plan(requests, links, {kernel: 1, vertex: 2})
        self.assertEqual(list(plan), [vertex, fragment])
        self.assertEqual(plan[vertex], dict(retain=2))
        self.assertEqual(plan[fragment], dict(links=links))
        plan = tool.missing_plan(requests, links, {fragment: 1, vertex: 2})
        self.assertEqual(plan, {kernel: {}})
        self.assertEqual(tool.missing_plan(requests, links, requests), {})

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
