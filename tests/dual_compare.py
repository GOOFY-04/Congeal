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
