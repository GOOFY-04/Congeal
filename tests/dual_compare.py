"""Offline negative controls for the two-host comparator. No SSH or GPU needed."""

import hashlib
import json
import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import compare_metal as dual  # noqa: E402
import compare_archive as archive  # noqa: E402
import compare_compute as compute  # noqa: E402
import compare_render as render  # noqa: E402
import deferred_readback as deferred  # noqa: E402


def fixture(version):
    return b"".join(data for _, _, data in dual.expected(version, "all"))


class RenderChecks(unittest.TestCase):
    def test_isolated_pixel_markers(self):
        old, current = render.reference(False), render.reference(True)
        self.assertEqual(len(old), 8192)
        self.assertEqual(len(current), 8192)
        self.assertEqual(old[1::2], current[1::2])
        self.assertEqual(old[::2], bytes(4096))
        self.assertEqual(current[::2], bytes([255])*4096)
        self.assertEqual(current[1::4], (bytes(32)+bytes([255])*32)*32)
        self.assertEqual(current[3::4], bytes([255])*1024+bytes(1024))

    def test_dynamic_vertex_strips(self):
        for version in (False, True):
            image = render.reference(version, strided=True)
            regular = render.reference(version)
            for i in range(4):
                region = image[i*2048:(i+1)*2048]
                self.assertEqual(region[:1536], regular[i*2048:i*2048+1536])
                self.assertEqual(region[1536:], bytes((0, 255, 255, 255))*128)
        with self.assertRaises(ValueError):
            compute.native('local', 1, strided=True)
        with self.assertRaises(ValueError):
            compute.native('local', 1, render=True, strided=True, indirect=True)

    def test_indexed_and_plain_gaps(self):
        old, current = (render.reference(mode, True) for mode in (False, True))
        left = set(range(2, 1024, 7))
        right = set(range(3, 1024, 11))
        for i in range(2048):
            x, y = i % 64, i // 64
            cleared = y*32 + x%32 in (left if x < 32 else right)
            for dialect, pixels in ((0, old), (255, current)):
                expected = (0, 255, 255, 255) if cleared else (dialect, 255*(x >= 32), dialect, 255*(y < 16))
                self.assertEqual(tuple(pixels[i*4:i*4+4]), expected)
        self.assertEqual(current[::4].count(0), len(left)+len(right))

    def test_pin_before_remote_compilation(self):
        from unittest.mock import patch
        from metal_requests import Capture
        import ast
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)/'requests'
            capture = Capture(root)
            text = (render.ROOT/'tests/dual_render.m').read_text(encoding='utf8')
            for key in ('fragmentSource', 'vertexSource'):
                body = text.split(f'static const char {key}[] =\n', 1)[1].split('";\n', 1)[0] + '"'
                capture.add(ast.literal_eval('('+body+')').encode(), '3.0', False, [])
            capture.links['pair'] = dict(vertex=1, fragment=0, vertexSha256=render.digest(b'tile'),
                fragmentSha256=render.digest(b'shade'), colors=[80], samples=1, depth=0, stencil=0)
            meta = capture.finish()
            index = root/'requests.json'
            self.assertEqual(len(render.validate_pair(index, meta)), 2)
            with self.assertRaises(ValueError):
                render.validate_pair(index, dict(meta, sha256='0'*64))
            index.write_bytes(index.read_bytes().replace(b'3.0', b'2.3'))
            with self.assertRaises(ValueError):
                render.validate_pair(index, meta)
            with patch.object(compute.subprocess, 'run') as call:
                for host in ('-V', 'untrusted host', None):
                    with self.assertRaises(ValueError):
                        compute.native(host, 1, render=True)
                call.assert_not_called()


class SavedRenderChecks(unittest.TestCase):
    @staticmethod
    def options(path, **changes):
        from types import SimpleNamespace
        opts = dict(host=None, save_reference=None, reuse_reference=path,
                    reference_sha256='1'*64, indirect=True, strided=False, gbuffer=False)
        return SimpleNamespace(**dict(opts, **changes))

    def test_reject_unpinned_and_mixed_inputs_before_running(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as d, patch.object(render, 'native') as mac, \
                patch.object(render, 'launch') as windows, patch.object(render, 'build') as compiler:
            root = Path(d)
            for args in [dict(host='some-host'), dict(save_reference=root/'out'),
                         dict(reuse_reference=None), dict(reference_sha256=None),
                         dict(reference_sha256='x'*64), dict(reference_sha256='1'*63)]:
                with self.assertRaises(ValueError):
                    render.run(self.options(root, **args))
            (root/'reference.json').write_text('{}', encoding='ascii')
            with self.assertRaises(ValueError):
                render.run(self.options(root))
            mac.assert_not_called()
            windows.assert_not_called()
            compiler.assert_not_called()

    def test_round_trip_and_reject_modified_files(self):
        from unittest.mock import patch
        from types import SimpleNamespace
        from render_reference import options, restore, save, source_hash
        with tempfile.TemporaryDirectory() as d, patch('render_reference.Image') as image, \
                patch('render_reference.load_archive') as library:
            root = Path(d).resolve()
            dest = root/'results'
            binary, pixels = b'fixture', render.reference(True, True)
            image.return_value = SimpleNamespace(raw=binary)
            libs = {'a': b'fragment', 'b': b'vertex'}
            library.return_value = libs, 'test'
            items = [dict(file=f'library-{i:04d}.metallib', librarySha256=render.digest(data))
                     for i, data in enumerate(libs.values())]
            raw = json.dumps(dict(libraries=items)).encode()
            (root/'manifest.json').write_bytes(raw)
            live = self.options(None, save_reference=dest, reference_sha256=None)
            options(live)
            source = source_hash(live)
            pin = save(live, 'Apple M3', source, binary, pixels, dict(sha256=render.digest(raw)), root)
            with self.assertRaises(ValueError):
                options(live)
            replay = self.options(dest, reference_sha256=pin)
            options(replay)
            expected = 'Apple M3', source, binary, pixels
            self.assertEqual(restore(replay), (expected, dest/'manifest.json', render.digest(raw)))
            self.assertEqual((dest/'.gitignore').read_text(encoding='ascii'), '*\n')
            for file in (dest/'RenderProbe', dest/'reference.bin', dest/'reference.json',
                         dest/'library-0000.metallib', dest/'library-0001.metallib', dest/'manifest.json'):
                content = file.read_bytes()
                file.write_bytes(content[:-1]+bytes([content[-1]^1]))
                with self.assertRaises(ValueError):
                    restore(replay)
                file.write_bytes(content)
            with self.assertRaises(ValueError):
                restore(self.options(dest, reference_sha256=pin, indirect=False))
            with self.assertRaises(ValueError):
                restore(self.options(dest, reference_sha256=pin, gbuffer=True))
            with patch('render_reference.source_hash', return_value='0'*64):
                with self.assertRaises(ValueError):
                    restore(replay)
            with patch('render_reference.Image', return_value=SimpleNamespace(raw=b'wrong')):
                with self.assertRaises(ValueError):
                    restore(replay)
            with self.assertRaises(ValueError):
                save(live, 'Apple M3', source, binary, pixels, dict(sha256=render.digest(raw)), root)

    def test_offline_paths_ignore_ambient_host_and_never_fall_back(self):
        from unittest.mock import patch
        from render_reference import source_hash
        import os
        with tempfile.TemporaryDirectory() as d, patch.dict(os.environ, CONGEAL_MAC='unused'), \
                patch.object(render, 'native') as mac, patch.object(render.saved, 'restore') as restore, \
                patch.object(render, 'launch') as launch, patch.object(render, 'validate_pair') as pair, \
                patch.object(render, 'verify_libraries'), patch.object(render, 'build') as build:
            opts = self.options(Path(d), timeout=30)
            restored = ('Apple M3', source_hash(opts), b'fixture', render.reference(True, True))
            manifest, pin = Path(d)/'manifest.json', '2'*64
            restore.return_value = restored, manifest, pin
            pair.return_value = {0: None, 1: None}
            run = dict(engineSha256='a'*64, backendSha256='b'*64, metalCapture={},
                       processes=[dict(device='test', draws=2048, batchedIndirectDraws=0,
                                       nativeImports=False, manifestHits=2, versionFallbacks=0)])
            cold, warm = (run, render.reference(False, True)), (run, restored[-1])
            def prepare(changes):
                launch.side_effect = [cold, warm]
                build.return_value = dict(dict(sha256=pin, libraries=2, compileRequests=0, reused=2), **changes)
            prepare({})
            with patch.object(render, 'ROOT', Path(d)):
                (Path(d)/'target').mkdir()
                row = render.run(opts)
                self.assertIs(row['offlineReference'], True)
                self.assertEqual(row['referenceSha256'], opts.reference_sha256)
                self.assertIsNone(build.call_args.args[3])
                self.assertEqual(build.call_args.kwargs, dict(offline=True, reuse=manifest, reuse_digest=pin))
                for changes in (dict(compileRequests=1), dict(reused=1), dict(sha256='0'*64)):
                    prepare(changes)
                    with self.assertRaises(ValueError):
                        render.run(opts)
            mac.assert_not_called()


class DeferredChecks(unittest.TestCase):
    @staticmethod
    def fixture(version, earlier=False):
        # Fill the whole target with the clear values, then fill the scissor.
        b = bytearray(55296)
        for i in range(512):
            struct.pack_into('<f', b, 12288+i*4, .5)
            struct.pack_into('<4f', b, 14336+i*80+64, .5, 0, 0, version)
        u16 = [0, 16384, 32767 if earlier else 32768, 49151, 65535]
        u10 = [0, 256, 511 if earlier else 512, 767, 1023]
        for y in range(1, 7):
            for x in range(7, 57):
                i, j = y*64+x, x%8
                red, green = u16[min(j, 4)], u10[min(j, 4)]
                hdr = (.25*j-.5, y+2, 4*j, int(version == 300))
                values = (16384, 49151, red, 65535, 1023, green, 256, 2, 191, 64, 0, 255)
                struct.pack_into('<4e', b, i*8, *hdr)
                struct.pack_into('<4H', b, 4096+i*8, *values[:4])
                struct.pack_into('<I', b, 8192+i*4, 0x900003ff+(green << 10))
                struct.pack_into('<4B', b, 10240+i*4, *values[-4:])
                struct.pack_into('<f', b, 12288+i*4, .25)
                struct.pack_into('<20f', b, 14336+i*80, *hdr, *values, .25,
                                 sum(hdr[:3]), (4*j)/(4*j+1), version)
        return b

    def test_ties_and_dependent_reads(self):
        original, other, cap = self.fixture(300), self.fixture(300, True), self.fixture(230)
        self.assertTrue(deferred.compare(original, original, cap)['byteIdentical'])
        info = deferred.compare(original, other, cap)
        self.assertFalse(info['byteIdentical'])
        self.assertEqual(list(info['attachmentDifferences'].values()), [0, 36, 36, 0, 0])
        # An inconsistent texture read is never accepted, even for a halfway code.
        i = 64+10
        other[8*i+4096+4:8*i+4096+6] = original[8*i+4096+4:8*i+4096+6]
        with self.assertRaisesRegex(ValueError, 'incorrect texture read'):
            deferred.compare(original, other, cap)

    def test_curve_bounds_and_independent_controls(self):
        b, cap = self.fixture(300), self.fixture(230)
        j = 14336 + 80*(64+11) + 72
        for delta in (-1, 1):
            nearby = b.copy()
            nearby[j] += delta
            info = deferred.compare(b, nearby, cap)
            self.assertEqual((info['curveDifferences'], info['maxCurveDistanceUlp']), (1, 1))
        for pos in (0, 4096, 8192, 10240, 12288, 14336, j-4, j, j+4, len(b)-1):
            wrong = b.copy()
            wrong[pos] ^= 4
            with self.assertRaises(ValueError, msg=str(pos)):
                deferred.compare(wrong, wrong, cap)
        for wrong in (b[:-1], b+b'x', cap):
            with self.assertRaises(ValueError):
                deferred.validate(wrong, 300)
        with self.assertRaises(ValueError):
            deferred.compare(b, b, b)

    def test_rebuild_deferred_pin(self):
        import ast
        from metal_requests import Capture
        text = (render.ROOT/'tests/dual_gbuffer.m').read_text(encoding='utf8')
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)/'capture'
            capture = Capture(root)
            for key in ('fragmentSource', 'vertexSource', 'computeSource'):
                body = text.split(f'static const char {key}[] =\n', 1)[1].split('";\n', 1)[0] + '"'
                capture.add(ast.literal_eval('('+body+')').encode(), '3.0', False, [])
            capture.links['pair'] = dict(vertex=1, fragment=0, vertexSha256=render.digest(b'cover'),
                fragmentSha256=render.digest(b'shade'), colors=[115, 110, 90, 70], samples=1, depth=252, stencil=0)
            meta = capture.finish()
            self.assertEqual(len(render.validate_pair(root/'requests.json', meta, True)), 3)
            with self.assertRaises(ValueError):
                render.validate_pair(root/'requests.json', meta)
            with self.assertRaises(ValueError):
                compute.native('local', 1, render=True, gbuffer=True)


class HighlightChecks(unittest.TestCase):
    def test_ramp_detects_wrong_transfer_function_alpha_and_language(self):
        import highlight_readback as hdr
        a, b = hdr.reference(300), hdr.reference(230)
        self.assertTrue(hdr.compare(a, a, b)['byteIdentical'])
        for offset, mask in ((0, 1), (8*hdr.PIXELS, 8), (12*hdr.PIXELS+3, 1)):
            wrong = bytearray(a)
            wrong[offset] ^= mask
            with self.assertRaises(ValueError):
                hdr.validate(wrong, 300)
        with self.assertRaises(ValueError):
            hdr.validate(a, 230)
        with self.assertRaises(ValueError):
            hdr.validate(a[:-1], 300)
        changed = bytearray(a)
        changed[12*hdr.PIXELS] = 1
        row = hdr.compare(a, changed, b)['nativeToTranslated']['explicitSRGB']
        self.assertEqual((row['brighter'], row['darker'], row['maxDelta']), (1, 0, 1))

    def test_pin_covers_all_three_pipelines_and_their_formats(self):
        import ast
        import highlight_readback as hdr
        from metal_requests import Capture
        text = (render.ROOT/'tests/dual_highlights.m').read_text(encoding='utf8')
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)/'capture'
            capture = Capture(root)
            for key in ('rampSource', 'vertexSource', 'linearSource', 'encodedSource'):
                body = text.split(f'static const char {key}[] =\n', 1)[1].split('";\n', 1)[0] + '"'
                capture.add(ast.literal_eval('('+body+')').encode(), '3.0', False, [])
            for i, name, fmt in hdr.PASSES:
                capture.links[str(i)] = dict(vertex=1, fragment=i, vertexSha256=render.digest(b'cover'),
                    fragmentSha256=render.digest(name), colors=[fmt], samples=1, depth=0, stencil=0)
            meta = capture.finish()
            self.assertEqual(meta['sha256'], hdr.PIN)
            self.assertEqual(len(render.validate_pair(root/'requests.json', meta, highlights=True)), 4)
            with self.assertRaises(ValueError):
                render.validate_pair(root/'requests.json', meta)
            with self.assertRaises(ValueError):
                compute.native('local', 1, highlights=True, gbuffer=True)


class ReadbackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.windows = fixture(230)
        cls.mac = cls.windows + fixture(300)

    def failures(self, mac, windows):
        return {c["check"]: c for c in dual.evaluate(mac, windows, "all") if c["mismatches"]}

    def test_equal_wrong_pixels(self):
        # Comparing only the two GPUs would miss the same rendering bug on both.
        x, y = 1200, 37
        i = 128 * 16 + (y * 1920 + x) * 4
        tampered = bytearray(self.windows)
        tampered[i] = 1
        other = bytearray(self.mac)
        other[i] = other[i + len(tampered)] = 1
        failures = self.failures(other, tampered)
        self.assertEqual(len(failures), 3)
        for failure in failures.values():
            self.assertEqual(failure["mismatches"], 1)
            self.assertEqual(failure["first"]["x"], x)
            self.assertEqual(failure["first"]["y"], y)

    def test_sampler_and_heap(self):
        data = bytearray(self.windows)
        data[3 * 16 + 8] ^= 1
        data[-1] ^= 1
        failures = self.failures(self.mac, data)
        self.assertEqual(len(failures), 6)
        for prefix in ("windows.230", "windows.230-mac.230", "windows.230-mac.300"):
            self.assertEqual(failures[prefix + ".nested.nearest"]["first"]["index"], 3)
            self.assertEqual(failures[prefix + ".views.heap_release"]["first"]["index"], 3)

    def test_compiler_version(self):
        failures = self.failures(self.windows * 2, self.windows)
        self.assertEqual(set(failures), {"mac.300.indirect.msl"})

    def test_archived_dialect_and_math_mode(self):
        # Two identical-looking draws can still use the wrong language.
        wrong = bytearray(self.windows)
        wrong[0] ^= 1
        native, blocks = archive.reference(self.windows + wrong, {'2.3': 230})
        self.assertEqual([r['check'] for r in native if r['mismatches']], ['metal.230.precise.nested.nearest'])
        rows = archive.evaluate(blocks, self.windows, 230, False)
        self.assertEqual([r['check'] for r in rows if r['mismatches']],
                         ['vulkan-metal.230.precise.nested.nearest'])
        rows = archive.evaluate(blocks, fixture(300), 230, True)
        self.assertEqual([r['check'] for r in rows if r['mismatches']],
                         ['vulkan.230.fast.indirect.msl', 'vulkan-metal.230.fast.indirect.msl'])
        with self.assertRaises(RuntimeError):
            archive.reference(self.windows, {'2.3': 230})

    def test_truncated_and_extra_bytes(self):
        for mac in (self.mac[:-1], self.mac + b"\0"):
            with self.assertRaises(RuntimeError):
                self.failures(mac, self.windows)
        with self.assertRaises(RuntimeError):
            dual.evaluate(self.mac, self.windows, "all", xcode=True)

    def test_manifest_and_library(self):
        source, library = b"fixture", b"MTLBfixture"
        row = dict(
            file=dual.XCODE_LIB,
            version="3.0",
            source="tests/indirect.metal",
            fastMath=True,
            sha256=hashlib.sha256(source).hexdigest(),
            librarySha256=hashlib.sha256(library).hexdigest(),
        )
        manifest = json.dumps(dict(schema=1, libraries=[row])).encode()
        digest = hashlib.sha256(manifest).hexdigest()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            (path / "manifest.json").write_bytes(manifest)
            (path / dual.XCODE_LIB).write_bytes(library)
            self.assertEqual(dual.xcode_library(path, digest, source), library)
            for sha, src in (("0" * 64, source), (digest, source + b"x")):
                with self.assertRaises(RuntimeError):
                    dual.xcode_library(path, sha, src)
            (path / dual.XCODE_LIB).write_bytes(library + b"x")
            with self.assertRaises(RuntimeError):
                dual.xcode_library(path, digest, source)


class ComputeTests(unittest.TestCase):
    def test_atomic_order_and_all_unused_bytes(self):
        for width in (32, 64):
            records = [(i, i*17+23, width + 230000) for i in range(13, 8192, width)]
            prefix = struct.pack('<I', len(records)) + b'\xcc'*252
            table = prefix + b''.join(struct.pack('<III', *t) for t in reversed(records))
            table += b'\xcc'*(compute.TABLE-len(table))
            self.assertEqual(len(compute.check_table(table, width)), len(records))
            with self.assertRaises(ValueError):
                compute.check_table(table, width, 300)
            for pos in (0, 4, 255, 256, 260, 264, len(table)-1):
                bad = bytearray(table)
                bad[pos] ^= 1
                with self.assertRaises(ValueError):
                    compute.check_table(bad, width)
            duplicate = table[:256] + table[268:280] + table[268:]
            with self.assertRaises(ValueError):
                compute.check_table(duplicate, width)

    def test_equal_wrong_compute_results(self):
        for size in (compute.SIZE, compute.SIZE-1, compute.SIZE+1):
            with self.assertRaises(ValueError):
                compute.evaluate(bytes(size), bytes(size))


if __name__ == "__main__":
    unittest.main()
