"""The launcher must offer useful diagnostics on a machine with only Python."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import plistlib
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'pebble-lab/darwin'))


def executable(*refs):
    deps = b''
    for ref in refs:
        name = ref.encode() + b'\0'
        size = (24 + len(name) + 7) & ~7
        deps += (struct.pack('<6I', 12, size, 24, 0, 0, 0) + name).ljust(size, b'\0')
    size = 72 + 24 + len(deps)
    entry = 32 + size
    return (struct.pack('<8I', 0xfeedfacf, 0x100000c, 0, 2, 2 + len(refs), size, 0, 0)
            + struct.pack('<II16sQQQQIIII', 0x19, 72, b'__TEXT', 1 << 32, 16384, 0, entry + 4, 5, 5, 0, 0)
            + struct.pack('<IIQQ', 0x80000028, 24, entry, 0) + deps + bytes.fromhex('c0035fd6'))


class Checks(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        self.app = self.root / 'Example.app'
        tree = self.app / 'Contents'
        (tree / 'Resources').mkdir(parents=True)
        (tree / 'Info.plist').write_bytes(plistlib.dumps(dict(CFBundleExecutable='Example')))
        self.program = tree / 'Resources' / 'example'
        self.program.write_bytes(executable('/System/Library/Frameworks/Metal.framework/Versions/A/Metal',
            '/usr/lib/libc++.1.dylib', '/usr/lib/swift/libswiftCore.dylib', '@rpath/private.dylib'))

    def invoke(self, *args, expected=0):
        import runner
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            status = runner.main(list(map(str, args)))
        self.assertEqual(status, expected, err.getvalue())
        self.assertNotIn(self.root.name, out.getvalue() + err.getvalue())
        return json.loads(out.getvalue()) if out.getvalue() else err.getvalue()

    def test_metal_view_budget(self):
        self.assertIn('requires a positive', self.invoke('run', '--mtk-window', '--cli', self.app, expected=125))
        self.assertIn('requires a positive', self.invoke('run', '--mtk-work-items', 0, '--cli', self.app, expected=125))
        for count in (-1, 65):
            self.assertIn('work item count', self.invoke('run', '--mtk-frames', 2, '--mtk-work-items', count,
                                                         '--cli', self.app, expected=125))
        for count in (-1, 10001):
            self.assertIn('frame count', self.invoke('run', '--mtk-frames', count, '--cli', self.app, expected=125))

    def test_capture_destination(self):
        new = self.root/'new'
        for path, args in ((self.app/'capture', []), (self.root, []), (new, ['--report', new/'log.json']),
                           (new, ['--frame', new/'frame.png'])):
            error = self.invoke('run', '--capture-msl', path, *args, '--cli', self.app, expected=125)
            self.assertRegex(error, 'new directory|outside the capture')
        self.assertFalse(new.exists())
        self.assertFalse((self.app/'capture').exists())

    def test_capture_readback_destinations_are_separate(self):
        fresh = self.root/'new'
        for request, message in (([], 'needs a JSON report'),
                                 (['--report', fresh/'log.json'], 'outside the capture'),
                                 (['--report', self.root/'out.json', '--capture-msl', fresh], 'separate'),
                                 (['--report', self.root/'out.json', '--capture-msl', fresh/'sub'], 'separate')):
            error = self.invoke('run', '--capture-readbacks', fresh, *request, '--cli', self.app, expected=125)
            self.assertIn(message, error)
        self.assertFalse(fresh.exists())

    def test_cli_inspection_uses_only_static_dependencies(self):
        with patch.dict(sys.modules, {k: None for k in ('runtime', 'unicorn', 'guest_exec', 'clocks')}):
            with patch('ctypes.CDLL', side_effect=AssertionError('unexpected DLL load')):
                data = self.invoke('inspect', '--cli', '--no-libcxx', self.app)
            self.assertEqual(data['cliEntry'], 'Resources/example')
            self.assertEqual(data['architecture'], 'arm64')
            self.assertNotIn('private.dylib', str(data))
            self.assertEqual(data['dependencies'], dict(frameworks=['Metal'], libcxx='unlinked',
                             swiftLibraries=1, unresolvedRelativeLibraries=1))

    def test_invalid_application_does_not_load_runtime(self):
        self.program.write_bytes(b'not a Mach-O')
        with patch.dict(sys.modules, {'unicorn': None}):
            self.assertIn('CLI companion', self.invoke('inspect', '--cli', self.app, expected=125))

    def test_cpu_and_gpu_failures_stay_independent(self):
        with patch.dict(sys.modules, {'unicorn': None}), patch('runner.Metal') as metal:
            dev = metal.return_value
            dev.index = 1
            dev.name.return_value = b'GPU'
            dev.pick.return_value = 42
            status = self.invoke('doctor', '--gpu', '1', expected=1)
            self.assertFalse(status['ready'])
            self.assertFalse(status['cpu']['ready'])
            self.assertEqual(status['vulkan'], dict(ready=True, index=1, name='GPU'))
            dev.pick.assert_called_once_with('1')
            dev.destroy.assert_called_once_with(42)
            dev.pick.side_effect = RuntimeError(str(self.root))
            status = self.invoke('doctor', '--engine', self.root, expected=1)
            self.assertEqual(status['vulkan']['error'], 'no-matching-device')
            self.assertEqual(status['cpu']['error'], 'engine-selection')
            dev.destroy.assert_called_once_with(42)

    def test_compute_cache_budget(self):
        for limit in (-1, 257):
            result = self.invoke('run', '--compute-cache-size', limit, '--cli', self.app, expected=125)
            self.assertIn('compute cache size', result)

    def test_missing_engine_and_backend(self):
        with patch('runner.Metal', side_effect=OSError(str(self.root))) as load:
            dll = self.root / 'test-backend.dll'
            status = self.invoke('doctor', '--engine', self.root, '--backend', dll, expected=1)
            load.assert_called_once_with(dll.resolve())
            self.assertEqual(status['vulkan']['error'], 'load-backend')
            self.assertEqual(status['cpu']['error'], 'engine-selection')
            self.assertIn('unicorn.dll', self.invoke('run', '--engine', self.root, '--cli', self.app, expected=125))

    def test_cached_helper_takes_precedence_over_compiler(self):
        from host_tools import helper_path, helper_status
        src = self.root / 'darwin'
        src.mkdir()
        source = src / 'slice_clock.c'
        source.write_bytes(b'first')
        with patch('host_tools.__file__', str(src / 'host_tools.py')), patch('shutil.which', return_value=None):
            self.assertEqual(helper_status('slice_clock'), 'source-missing')
            header = src / 'slice_pool.h'
            header.write_bytes(b'pool')
            self.assertEqual(helper_status('slice_clock'), 'gcc-missing')
            path = helper_path(source)
            path.parent.mkdir()
            path.touch()
            self.assertEqual(helper_status('slice_clock'), 'cached')
            header.write_bytes(b'changed pool')
            self.assertEqual(helper_status('slice_clock'), 'gcc-missing')
            header.write_bytes(b'pool')
            source.write_bytes(b'changed')
            self.assertEqual(helper_status('slice_clock'), 'gcc-missing')
            self.assertEqual(helper_status('guest_gate'), 'source-missing')
            gate = src / 'guest_gate.c'
            gate.write_bytes(b'gate')
            self.assertEqual(helper_status('guest_gate'), 'source-missing')
            header = src / 'guest_arena.h'
            header.write_bytes(b'arena')
            helper_path(gate).touch()
            self.assertEqual(helper_status('guest_gate'), 'cached')
            header.write_bytes(b'new arena')
            self.assertEqual(helper_status('guest_gate'), 'gcc-missing')


if __name__ == '__main__':
    unittest.main()
