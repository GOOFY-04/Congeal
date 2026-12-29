"""Exercise the opt-in disk cache without Apple tools, shaders or a GPU.

Only temporary fixtures are created. The compiler stand-in emits a small
MTLB-shaped binary that the simulated Metal loader accepts.
"""

import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'pebble-lab/darwin'))
import msl  # noqa: E402
import metal_manifest  # noqa: E402
import metal_requests  # noqa: E402


def fixture(serial):
    return b'MTLB' + bytes(12) + struct.pack('<QQ', 32, serial)


def guest():
    return SimpleNamespace(
        msl_ceiling=None,
        msl_progress=False,
        msl_retry=False,
        msl_cache={},
        library_records={},
        compilations=[],
        metal=SimpleNamespace(library=lambda device, data, size, kind: data, checked=lambda h: h),
        obj=lambda kind, handle, *args: handle,
        abi=SimpleNamespace(put=lambda *args: None),
    )


class CacheTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        root = Path(scratch.name)
        self.cache = root / 'cache'
        self.bin = root / 'sdk' / 'bin'
        self.lib = self.bin.parent / 'lib' / 'clang' / 'release'
        self.bin.mkdir(parents=True)
        self.lib.mkdir(parents=True)
        for name in ('metal.exe', 'metallib.exe', 'support.dll'):
            (self.bin / name).write_bytes(b'1')
        (self.lib / 'metal.a').write_bytes(b'1')
        self.source = b'test-private-source-token'
        self.serial = 0
        self.calls = []
        for p in (
            patch.dict(os.environ, RM_METAL_BIN=str(self.bin), RM_METALLIB_CACHE=str(self.cache)),
            patch.object(subprocess, 'run', self.invoke),
            patch.object(subprocess, 'CREATE_NO_WINDOW', 0, create=True),
        ):
            p.start()
            self.addCleanup(p.stop)

    def invoke(self, cmd, *, cwd, **kwargs):
        self.calls.append(cmd)
        if cmd[0].name == 'metal.exe':
            self.assertTrue((Path(cwd) / 'shader.metal').exists())
        else:
            self.serial += 1
            (Path(cwd) / 'shader.metallib').write_bytes(fixture(self.serial))
        return SimpleNamespace(returncode=0)

    def build(self, vm=None, source=None, optimization=None, **options):
        vm = vm or guest()
        result = msl.compile_library(vm, 1, source or self.source, options, 0, optimization)
        record = vm.compilations[-1]
        self.assertTrue(record['accepted'])
        return result, record.get('diskCacheHit')

    def test_default_dialect_does_not_replace_an_explicit_version(self):
        source = msl.hashlib.sha256(self.source).hexdigest()
        vm = guest()
        vm.msl_default = 0x30001
        vm.manifest_cache = {(source, version, True, None): fixture(index)
                             for index, version in enumerate((0x20003, 0x30000, 0x30001))}
        self.assertEqual(self.build(vm)[0], fixture(2))
        self.assertEqual(self.build(vm, languageVersion=0x20003)[0], fixture(0))
        self.assertEqual(self.build(vm, languageVersion=0x30000)[0], fixture(1))
        with self.assertRaisesRegex(ValueError, 'no exact precompiled'):
            self.build(vm, languageVersion=0x40000)
        self.assertFalse(self.calls)
        self.assertEqual([row['requestedVersion'] for row in vm.compilations], ['3.1', '2.3', '3.0', '4.0'])

    def test_manifest_exact_source_and_options_only(self):
        source = msl.hashlib.sha256(self.source).hexdigest()
        key = (source, 0x30000, True, None)
        vm = guest()
        vm.manifest_cache = {key: fixture(19)}
        self.assertEqual(self.build(vm, languageVersion=0x30000), (fixture(19), False))
        self.assertTrue(vm.compilations[-1]['manifestHit'])
        for changes in (dict(languageVersion=0x20003), dict(fastMathEnabled=False),
                        dict(source=b'other source'), dict(optimization='-O3')):
            with self.assertRaisesRegex(ValueError, 'no exact precompiled'):
                self.build(vm, **dict({'languageVersion': 0x30000}, **changes))
        self.assertFalse(self.calls)
        self.assertFalse(self.cache.exists())

    def test_target_14_requires_version_and_guest(self):
        triple = (msl.TARGET_14 + '.0').encode()
        flags = msl.compile_flags(self.source, '3.1', True, [], target=msl.TARGET_14)
        self.assertEqual(flags[:3], ['-std=metal3.1', '-target', msl.TARGET_14])
        with self.assertRaisesRegex(ValueError, 'offline AIR target'):
            msl.compile_flags(self.source, '3.0', True, [], target=msl.TARGET_14)
        fn = struct.pack('<I', 22) + b'VERS\x08\0' + struct.pack('<4H', 2, 0, 3, 1) + b'ENDT'
        data = b'MTLB'+bytes(12)+struct.pack('<QQQI', 44+22+len(triple), 40, 22, 1)+fn+triple
        source = msl.hashlib.sha256(self.source).hexdigest()
        directory = self.bin.parent
        (directory/'test.metallib').write_bytes(data)
        row = dict(sha256=source, librarySha256=msl.hashlib.sha256(data).hexdigest(),
                   version='3.1', fastMath=True, file='test.metallib')
        file = directory/'manifest.json'
        def load(target, guest, schema=2):
            raw = json.dumps(dict(schema=schema, target=target, libraries=[row])).encode()
            file.write_bytes(raw)
            return metal_manifest.load(file, msl.hashlib.sha256(raw).hexdigest(), guest_macos=guest)
        self.assertEqual(load(msl.TARGET_14, '14.0'), {(source, 0x30001, True, None): data})
        for args in ((msl.TARGET, '14.0'), (msl.TARGET_14, '13.0'),
                     (msl.TARGET_14, '14.0', 1), ('air64-apple-macosx15.0', '14.0')):
            with self.assertRaises(ValueError):
                load(*args)

    def test_declared_empty_xcode_libraries(self):
        for version, target, os_major in [('3.0', msl.TARGET, 13), ('3.1', msl.TARGET_14, 14)]:
            data = (b'MTLB' + bytes.fromhex('0180020007000081') + bytes([os_major, 0, 0, 0])
                    + struct.pack('<9QI4s', 96, 88, 0, 96, 0, 96, 0, 96, 0, 0, b'ENDT'))
            metal_manifest.check_library(data, version, target=target, empty=True)
            with self.assertRaises(ValueError):
                metal_manifest.check_library(data, version, target=target)
            for n in range(len(data)):
                with self.assertRaises(ValueError):
                    metal_manifest.check_library(data[:n] + bytes([data[n] ^ 1]) + data[n+1:],
                                                 version, target=target, empty=True)
            with self.assertRaises(ValueError):
                metal_manifest.check_library(data[:-1], version, target=target, empty=True)
            with self.assertRaises(ValueError):
                metal_manifest.check_library(data, '2.3', target=target, empty=True)
            with self.assertRaises(ValueError):
                metal_manifest.check_library(data, version, target='wrong', empty=True)
            lib = self.bin.parent/'tensor.metallib'
            lib.write_bytes(data)
            row = dict(file=lib.name, sha256='1'*64, version=version, fastMath=True,
                       librarySha256=msl.hashlib.sha256(data).hexdigest(), empty=True)
            path = self.bin.parent/'manifest.json'

            def load(record, schema=2):
                raw = json.dumps(dict(schema=schema, target=target, libraries=[record])).encode()
                path.write_bytes(raw)
                return metal_manifest.load(path, msl.hashlib.sha256(raw).hexdigest())

            self.assertEqual(list(load(row).values()), [data])
            for value in (False, 1, None, 'yes'):
                with self.assertRaises(ValueError):
                    load(dict(row, empty=value))
            with self.assertRaises(ValueError):
                load(row, 1)
            del row['empty']
            with self.assertRaises(ValueError):
                load(row)

    def test_manifest_validation(self):
        # Tiny container, with just the function/version table and target.
        directory = self.bin.parent
        triple = (msl.TARGET+'.0').encode()
        fn = struct.pack('<I', 22) + b'VERS\x08\0' + struct.pack('<4H', 2, 0, 3, 0) + b'ENDT'
        data = (b'MTLB'+bytes(12)+struct.pack('<QQQI', 44+22+len(triple), 40, 22, 1)+fn+triple)
        (directory/'test.metallib').write_bytes(data)
        file = directory/'manifest.json'
        source = msl.hashlib.sha256(self.source).hexdigest()
        row = dict(sha256=source, librarySha256=msl.hashlib.sha256(data).hexdigest(),
                   version='3.0', fastMath=True, file='test.metallib')
        def load(rows, digest=None, schema=1):
            raw = json.dumps(dict(schema=schema, target=msl.TARGET, libraries=rows)).encode()
            file.write_bytes(raw)
            return metal_manifest.load(file, digest or msl.hashlib.sha256(raw).hexdigest())
        self.assertEqual(load([row]), {(source, 0x30000, True, None): data})
        macro = dict(row, macroSha256=msl.macro_digest(('-DSCALE=1',)))
        with self.assertRaisesRegex(ValueError, 'macro digest'):
            load([macro])
        with self.assertRaisesRegex(ValueError, 'macro digest'):
            load([dict(row, macroSha256='invalid')], schema=2)
        self.assertEqual(load([row, macro], schema=2),
                         {(source, 0x30000, True, None): data,
                          (source, 0x30000, True, None, macro['macroSha256']): data})
        with self.assertRaisesRegex(ValueError, 'manifest digest'):
            load([row], 'f'*64)
        with self.assertRaisesRegex(ValueError, 'duplicate'):
            load([row, row])
        for change in (dict(file='../test.metallib'), dict(file='a:b.metallib'),
                       dict(version='2.3'), dict(fastMath=1), dict(librarySha256='0'*64),
                       dict(sha256='invalid')):
            with self.assertRaises(ValueError):
                load([{**row, **change}])
        with self.assertRaises(ValueError):
            metal_manifest.check_library(data[:-1], '3.0')
        with self.assertRaises(ValueError):
            metal_manifest.check_library(data[:-1]+b'1', '3.0')

    def test_disabled_and_preloaded(self):
        with patch.dict(os.environ, RM_METALLIB_CACHE=''):
            vm = guest()
            self.assertEqual(self.build(vm), (fixture(1), None))
            self.assertEqual(self.build(vm), (fixture(1), None))
            self.assertEqual(self.build(), (fixture(2), None))
            self.assertFalse(self.cache.exists())
        preloaded = guest()
        key = (msl.hashlib.sha256(self.source).hexdigest(), 0x20003, True, None)
        preloaded.msl_cache[key] = fixture(42)
        self.assertEqual(self.build(preloaded), (fixture(42), False))
        self.assertFalse(self.cache.exists())

    def test_macro_identity_and_retry(self):
        vm = guest()
        table = dict(Z=10, PRIVATE_IDENTIFIER=20, DELTA=30)
        vm.objects = {10: ['NSNumber', -7], 20: ['NSString', '(1 + 3)'], 30: ['NSNumber', 2.5]}
        vm.handle = lambda ptr, kind: table
        vm.msl_retry = True
        vm.library_sources = {}
        self.assertEqual(self.build(vm, preprocessorMacros=1), (fixture(1), False))
        self.assertEqual(self.calls[0][4:7], ['-DDELTA=2.5', '-DPRIVATE_IDENTIFIER=(1 + 3)', '-DZ=-7'])
        first = vm.compilations[-1]
        self.assertEqual(first['macroCount'], 3)
        self.assertNotIn('PRIVATE_IDENTIFIER', str(first))
        table = dict(reversed(list(table.items())))
        self.assertEqual(self.build(vm, preprocessorMacros=1), (fixture(1), False))
        vm.msl_cache.clear()
        self.assertEqual(self.build(vm, preprocessorMacros=1), (fixture(1), True))
        vm.objects[10][1] = 99
        self.assertEqual(self.build(vm, preprocessorMacros=1), (fixture(2), False))
        self.assertNotEqual(first['macroSha256'], vm.compilations[-1]['macroSha256'])
        self.assertEqual(self.build(vm), (fixture(3), False))
        vm.objects.clear()
        _, retry, _ = vm.library_sources[fixture(1)]
        self.assertNotIn('preprocessorMacros', retry)
        self.assertEqual(self.build(vm, optimization='-O3', **retry), (fixture(4), False))
        self.assertIn('-DZ=-7', self.calls[-2])
        self.assertFalse(any(b'PRIVATE_IDENTIFIER' in f.read_bytes() for f in self.cache.glob('*')))

    def test_macro_bounds_and_manifest(self):
        vm = guest()
        vm.objects = {1: ['NSArray', []], 2: ['NSNumber', float('nan')]}
        vm.handle = lambda ptr, kind: table
        for table in ({'A': 99}, {'A': 1}, {'A': 2}, {'A': 'a\nb'}, {'A': 'a\0'}, {'A': 'x\\'},
                      {'-bad': 'x'}, {'1': 'x'}, {'@a': 'x'}, {'A': 'a'*513},
                      {f'key{i}': 'v' for i in range(129)}, {f'name{i}': 'a'*512 for i in range(16)}):
            with self.assertRaises(ValueError):
                self.build(vm, preprocessorMacros=1)
        table = dict(CHOICE='1')
        vm.manifest_cache = {(msl.hashlib.sha256(self.source).hexdigest(), 0x20003, True, None): fixture(9)}
        with self.assertRaisesRegex(ValueError, 'no exact precompiled'):
            self.build(vm, preprocessorMacros=1)
        self.assertTrue(vm.compilations[-1]['manifestMiss'])
        key, = vm.manifest_cache
        vm.manifest_cache[key+(msl.macro_digest(('-DCHOICE=1',)),)] = fixture(19)
        with patch.dict(os.environ, RM_METAL_BIN='unavailable'):
            self.assertEqual(self.build(vm, preprocessorMacros=1)[0], fixture(19))
        table['CHOICE'] = '2'
        with self.assertRaisesRegex(ValueError, 'no exact precompiled'):
            self.build(vm, preprocessorMacros=1)
        self.assertFalse(self.calls)
        self.assertFalse(self.cache.exists())

    def test_capture_before_ceiling_and_retry(self):
        vm = guest()
        dest = self.bin.parent/'private'
        vm.msl_capture = metal_requests.Capture(dest)
        vm.msl_ceiling = 0x20003
        definitions = ('-DCHOICE=1', '-DSCALE=(2 + 1)')
        for opt in (None, None, '-O3'):
            self.build(vm, optimization=opt, languageVersion=0x30000, macroDefinitions=definitions)
        self.build(vm, languageVersion=0x30000, fastMathEnabled=False)
        self.build(vm, languageVersion=0x20003)
        summary = vm.msl_capture.finish()
        self.assertEqual((summary['sources'], summary['bytes'], summary['requests']), (1, len(self.source), 3))
        self.assertEqual(len(list(dest.glob('*.metal'))), 1)
        index = dest/'requests.json'
        self.assertNotIn(self.source, index.read_bytes())
        requests = metal_requests.read_requests(index, summary['sha256'])
        digest = msl.hashlib.sha256(self.source).hexdigest()
        key = (digest, 0x30000, True, None, msl.macro_digest(definitions))
        self.assertEqual(set(requests), {key, (digest, 0x30000, False, None), (digest, 0x20003, True, None)})
        self.assertEqual(requests[key][0]['definitions'], list(definitions))
        self.assertEqual(requests[key][1], self.source)
        with self.assertRaisesRegex(ValueError, 'index digest'):
            metal_requests.read_requests(index, 'f'*64)
        (dest/(digest+'.metal')).write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError, 'source digest'):
            metal_requests.read_requests(index, summary['sha256'])
        with self.assertRaisesRegex(ValueError, 'new directory'):
            metal_requests.Capture(dest)

    def test_capture_limits(self):
        for opts in (('23', True, []), ('2.3', 1, []), ('3.0', False, ['-include']),
                     ('3.0', True, ['-DB=1', '-DA=0']), ('2.3', True, ['-DA=1', '-DA=2']),
                     ('3.0', False, ['-DA=x\\']), ('3.0', False, ['-DA=\n']),
                     ('3.0', False, ['@file']), ('3.0', False, ['-DA=1']*129)):
            with self.assertRaises(ValueError):
                metal_requests.validate(*opts)
        with self.assertRaisesRegex(ValueError, 'new directory'):
            metal_requests.Capture(self.bin.parent/'bad.app'/'private')
        dest = self.bin.parent/'bounded'
        cap = metal_requests.Capture(dest)
        with patch.object(metal_requests, 'MAX_BYTES', 2), patch.object(metal_requests, 'MAX_ENTRIES', 2):
            cap.add(b'ab', '3.0', True, ())
            with self.assertRaisesRegex(ValueError, 'budget'):
                cap.add(b'c', '3.0', True, ())
            cap.add(b'ab', '3.0', False, ())
            with self.assertRaisesRegex(ValueError, 'too many'):
                cap.add(b'ab', '2.3', False, ())
            digest = cap.finish()['sha256']
            self.assertEqual(len(metal_requests.read_requests(dest/'requests.json', digest)), 2)

    def test_cross_library_capture(self):
        dest = self.bin.parent/'stages'
        capture = metal_requests.Capture(dest)
        v = capture.add(b'vertex', '3.0', True, ())
        frag = capture.add(b'fragment', '3.0', False, ())
        self.assertEqual((v, frag), (0, 1))
        self.assertEqual(capture.add(b'vertex', '3.0', True, ()), v)
        vm = SimpleNamespace(function_records={1: {'captureIndex': v}, 2: {'captureIndex': frag}},
                             metal_functions={1: 'privateVertex', 2: 'privateFragment'})
        state = dict(vertexFunction=1, fragmentFunction=2, rasterSampleCount=1,
                     depthAttachmentPixelFormat=252, stencilAttachmentPixelFormat=0,
                     mrtColors=[SimpleNamespace(pixel=x) for x in (80, 0, 112, 0)])
        for _ in range(2):
            capture.link(vm, state)
            capture.link(vm, dict(state, fragmentFunction=0))
            capture.link(vm, dict(state, fragmentFunction=1))
            capture.link(vm, dict(state, fragmentFunction=3))
        digest = capture.finish()['sha256']
        path = dest/'requests.json'
        self.assertNotIn(b'private', path.read_bytes())
        requests, links = metal_requests.read_requests(path, digest, include_links=True)
        self.assertEqual(len(requests), 2)
        row, = links
        self.assertEqual(row['colors'], [80, 0, 112])
        self.assertEqual(row['vertexSha256'], msl.hashlib.sha256(b'privateVertex').hexdigest())
        doc = json.loads(path.read_bytes())
        for key, val in [('vertex', 2), ('fragment', 0), ('depth', -1), ('samples', 3),
                         ('vertex', False), ('colors', [80]*9), ('stencil', 65536),
                         ('vertexSha256', None), ('fragmentSha256', 'x'*64)]:
            wrong = json.dumps(dict(doc, renderPairs=[dict(row, **{key: val})])).encode()
            path.write_bytes(wrong)
            with self.assertRaises(ValueError):
                metal_requests.read_requests(path, msl.hashlib.sha256(wrong).hexdigest())

    def test_absolute_local_directory(self):
        for invalid in ('relative/path', r'\\server\share\cache'):
            with patch.dict(os.environ, RM_METALLIB_CACHE=invalid):
                with self.assertRaisesRegex(ValueError, 'absolute local'):
                    self.build()
        self.assertFalse(self.calls)

    def test_hits_and_keys(self):
        vm = guest()
        self.assertEqual(self.build(vm), (fixture(1), False))
        self.assertEqual(self.build(vm), (fixture(1), False))
        self.assertEqual(self.build(), (fixture(1), True))
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(
            self.calls[0][1:],
            [
                '-std=macos-metal2.3',
                '-target',
                'air64-apple-macosx13.0',
                '-ffast-math',
                '-c',
                'shader.metal',
                '-o',
                'shader.air',
            ],
        )
        limited = guest()
        limited.msl_ceiling = 0x20003
        self.assertEqual(self.build(limited, languageVersion=0x30000), (fixture(1), True))
        self.assertTrue(limited.compilations[-1]['compatibilityMode'])
        self.assertEqual(self.build(languageVersion=0x30000), (fixture(2), False))
        self.assertEqual(self.build(fastMathEnabled=0), (fixture(3), False))
        self.assertEqual(self.build(optimization='-O3 -funroll-loops'), (fixture(4), False))
        self.assertEqual(self.build(source=b'a different fixture'), (fixture(5), False))
        with patch.object(msl, 'TARGET', 'different-target'):
            self.assertEqual(self.build(vm), (fixture(6), False))
        files = list(self.cache.iterdir())
        self.assertEqual(len(files), 6)
        for path in files:
            self.assertRegex(path.name, r'^[a-f0-9]{64}\.rmmlib$')
            self.assertNotIn(self.source, path.read_bytes())
            self.assertNotIn(os.fsencode(self.bin), path.read_bytes())
        self.assertNotIn(self.source.decode(), json.dumps(vm.compilations))
        self.assertNotIn(str(self.bin), str(vm.compilations))

    def test_toolchain(self):
        vm = guest()
        self.build(vm)
        for i, path in enumerate(
            (
                self.bin / 'metal.exe',
                self.bin / 'metallib.exe',
                self.bin / 'support.dll',
                self.lib / 'metal.a',
            ),
            2,
        ):
            path.write_bytes(b'changed')
            self.assertEqual(self.build(vm), (fixture(i), False))
            self.assertEqual(self.build(), (fixture(i), True))
        dll = self.bin / 'support.dll'
        ns = dll.stat().st_mtime_ns + 10_000_000_000
        os.utime(dll, ns=(ns, ns))
        self.assertEqual(self.build(), (fixture(6), False))

    def test_corruption_and_wrong_key(self):
        self.build()
        (path,) = self.cache.iterdir()
        saved = path.read_bytes()
        for serial, bad in enumerate((saved[:-1], saved[:-1] + b'x', saved[:15], b''), 2):
            path.write_bytes(bad)
            self.assertEqual(self.build(), (fixture(serial), False))
            self.assertEqual(self.build(), (fixture(serial), True))
        self.build(source=b'another source')
        (other,) = [p for p in self.cache.iterdir() if p != path]
        path.write_bytes(other.read_bytes())
        self.assertEqual(self.build(), (fixture(7), False))
        with patch.object(msl, '_MAX_METALLIB', 31):
            self.assertEqual(self.build(), (fixture(8), False))
        self.assertEqual(self.build(), (fixture(7), True))

    def test_failed_publication_and_compilation(self):
        with patch.object(os, 'replace', side_effect=PermissionError):
            self.assertEqual(self.build(), (fixture(1), False))
        self.assertFalse(list(self.cache.iterdir()))
        vm = guest()
        failure = SimpleNamespace(returncode=1, stderr=self.source + os.fsencode(self.bin))
        with patch.object(subprocess, 'run', return_value=failure):
            self.assertEqual(msl.compile_library(vm, 1, self.source, {}, 0), 0)
        self.assertFalse(vm.compilations[-1]['accepted'])
        self.assertNotIn(self.source.decode(), str(vm.compilations))
        self.assertNotIn(str(self.bin), str(vm.compilations))
        self.assertFalse(list(self.cache.iterdir()))
        self.assertFalse(vm.msl_cache)
        self.assertEqual(self.build(), (fixture(2), False))


if __name__ == '__main__':
    unittest.main()
