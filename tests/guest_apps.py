"""Synthetic arm64 bundle, Mono, CPython and shared-buffer regressions."""
import ctypes as ct
import hashlib
import struct
import sys
import unittest
from types import SimpleNamespace

import launcher
from launcher import Program, dylib, MetalABI, LEFT, RIGHT, X0, RETURN, LR
from guest_scheduler import SchedulerGuest, CODE
from image import Image
from objc_registry import ObjCRegistry
from foundation import Foundation


class ModuleTests(unittest.TestCase):
    setUp = launcher.BundleTests.setUp

    def save_domain(self):
        from itertools import count
        return SimpleNamespace(env={'HOME': '/Sandbox'}, dirs={'/', '/Sandbox', '/Sandbox/Library'},
                               files={}, readonly={}, fds={}, streams={}, inodes={}, inode_ids=count(2))

    def test_guest_save_round_trip_is_private_and_writable(self):
        import guest_save as saves
        from memory_file import file_data
        old, new = self.save_domain(), self.save_domain()
        name, domain = 'slot-π.game', '12'*32
        slot = saves.root(old) + 'studio/game/' + name
        old.files[slot] = bytearray(b'\0main progress')
        old.files[slot+'.bak'] = b'private backup'
        old.files['/tmp/'+name] = b'other instance'
        dest = self.app.parent/'world.cgsave'
        meta = saves.export(old, domain, name, dest)
        self.assertEqual(set(meta), {'bytes', 'sha256', 'snapshotSha256'})
        self.assertEqual(meta['sha256'], hashlib.sha256(old.files[slot]).hexdigest())
        self.assertEqual(meta['snapshotSha256'], hashlib.sha256(dest.read_bytes()).hexdigest())
        self.assertNotIn(b'private backup', dest.read_bytes())
        self.assertNotIn(b'other instance', dest.read_bytes())
        self.assertEqual(saves.restore(new, domain, dest), meta)
        self.assertIn(saves.root(old)+'studio/game', new.dirs)
        self.assertEqual(new.files, {slot: old.files[slot]})
        file_data(new, slot)[0] = 7
        self.assertNotEqual(new.files[slot], old.files[slot])
        self.assertEqual(bytes(saves.read(dest, domain)[1]), old.files[slot])
        with self.assertRaises(FileExistsError):
            saves.export(old, domain, name, dest)
        with self.assertRaisesRegex(ValueError, 'already exists'):
            saves.restore(new, domain, dest)
        with self.assertRaisesRegex(ValueError, 'incompatible'):
            saves.restore(self.save_domain(), '34'*32, dest)

    def test_guest_save_rejects_ambiguous_open_or_oversized_files(self):
        import guest_save as saves
        from memory_file import MemoryFile, WRONLY
        domain, name = '01'*32, 'progress.dat'
        system = self.save_domain()
        path = saves.root(system) + 'A/' + name
        output = self.app.parent/'export.cgsave'
        for files in ({}, {path: b''}, {path: bytes(saves.MAX_SIZE+1)},
                      {path: b'a', saves.root(system)+'B/'+name: b'b'},
                      {path: b'a', saves.root(system)+'B/../'+name: b'b'}):
            system.files = files
            with self.assertRaises(ValueError):
                saves.export(system, domain, name, output)
        system.files = {path: bytearray(b'mutable')}
        system.fds[7] = MemoryFile(system.files[path], WRONLY)
        with self.assertRaisesRegex(ValueError, 'writable'):
            saves.export(system, domain, name, output)
        system.fds.clear()
        system.streams[2] = (MemoryFile(system.files[path], WRONLY), True, '/tmp/renamed', 0)
        with self.assertRaisesRegex(ValueError, 'writable'):
            saves.export(system, domain, name, output)
        self.assertFalse(output.exists())

    def test_guest_save_rejects_corrupt_data_and_invalid_parents_atomically(self):
        import guest_save as saves
        path = self.app.parent/'load.cgsave'
        domain = 'bc'*32

        def encode(name, payload=b'A'):
            raw = saves.HEADER.pack(saves.MAGIC, bytes.fromhex(domain), len(name), len(payload)) + name + payload
            return raw + hashlib.sha256(raw).digest()

        good = encode(b'studio/progress')
        for raw in (b'', b'bad', good+b'x', good[:-1], good[:10]+b'0'+good[11:],
                    encode(b'x/file', b''), encode(b'file'), encode(b'/file'), encode(b'../file'),
                    encode(b'foo/./x'), encode(b'foo//x'), encode(b'foo/x\0'), encode(b'foo/x:y'),
                    encode(b'foo/..\\x'), encode(b'a/\xff'), encode(b'a/'*24+b'file'),
                    encode(b'a/'+b'x'*256), encode(b'foo/../file')):
            dst = self.save_domain()
            path.write_bytes(raw)
            before = set(dst.dirs)
            with self.assertRaises(ValueError):
                saves.restore(dst, domain, path)
            self.assertEqual(dst.files, {})
            self.assertEqual(dst.dirs, before)
        path.write_bytes(good)
        dst = self.save_domain()
        dst.readonly[saves.root(dst)+'studio'] = object()
        before = set(dst.dirs)
        with self.assertRaisesRegex(ValueError, 'parent'):
            saves.restore(dst, domain, path)
        self.assertEqual(dst.files, {})
        self.assertEqual(dst.dirs, before)

    def test_guest_save_cli_rejects_aliases_or_unsafe_paths_before_launch(self):
        import contextlib
        import io
        import runner
        from unittest.mock import patch
        base = self.app.parent
        src = base/'input.cgsave'
        dest = base/'fresh.cgsave'
        src.write_bytes(b'private')
        with patch('runner.Launcher') as launch:
            for args in (['--import-save', dest],
                         ['--import-save', src, '--export-save', 'x', src],
                         ['--export-save', '../bad', dest],
                         ['--export-save', 'slot', self.root/'bad.cgsave'],
                         ['--export-save', 'slot', base/'bad.json'],
                         ['--export-save', 'slot', dest, '--stop-after-present', '1'],
                         ['--export-save', 'slot', dest, '--mtk-frames', '1']):
                with contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(runner.main(['run', *map(str, args), str(self.app)]), 125)
            launch.assert_not_called()
        self.assertFalse(dest.exists())
        self.assertEqual(src.read_bytes(), b'private')

    @unittest.skipUnless(sys.platform == 'win32', 'Win32 input harness')
    def test_afterfall_interactive_world_arguments_are_opt_in(self):
        import pointer_apps as player
        opts = SimpleNamespace(app=self.app, engine='engine', backend='backend', test='afterfall-menu-bc',
                               app_name='afterfall', gpu='0', timeout=600, font=[], out=self.app.parent,
                               restore=None, save_world=False, import_defaults=None, prefer_main_thread=True)
        cmd = player.command(opts)
        self.assertNotIn('--import-save', cmd)
        self.assertNotIn('--export-save', cmd)
        opts.restore = self.app.parent/'earlier.cgsave'
        cmd = player.command(opts)
        self.assertEqual(cmd[cmd.index('--import-save')+1], str(opts.restore))
        self.assertNotIn('--export-save', cmd)
        opts.save_world = True
        cmd = player.command(opts)
        start = cmd.index('--export-save')
        self.assertEqual(cmd[start+1:start+3], ['save1.afsave', str(opts.out/'world.cgsave')])
        self.assertLess(start, cmd.index('--'))
        self.assertIn('--export-defaults', cmd)
        self.assertIn('--swapchain', cmd)

    @unittest.skipUnless(sys.platform == 'win32', 'Win32 input harness')
    def test_world_continuation_requires_intact_objects_and_new_save(self):
        from afterfall_save import verify_continuation
        from copy import deepcopy
        original = dict(Seed=42, ElapsedSeconds=5, Metrics=dict(Saves=1),
                        Player=dict(WorldSpawn=[2, 3], Inventory={}),
                        Structures=[dict(Id=6, DefId='house', Position=[3, 4])],
                        Nodes=[dict(Id=7, DefId='tree', Position=[1, 2])])
        current = dict(original, ElapsedSeconds=6, Metrics=dict(Saves=2))
        verify_continuation(original, current)
        for change in (lambda w: w.update(Seed=43), lambda w: w.update(ElapsedSeconds=4),
                       lambda w: w['Metrics'].update(Saves=1), lambda w: w['Player'].update(Inventory=None),
                       lambda w: w['Nodes'][0].update(Position=[3, 4]), lambda w: w['Structures'].pop(),
                       lambda w: w['Nodes'].append(w['Nodes'][0])):
            other = deepcopy(current)
            change(other)
            with self.assertRaises(ValueError):
                verify_continuation(original, other)

    def test_preference_snapshot_round_trip_is_scoped_and_private(self):
        import guest_defaults as prefs
        path = self.app.parent/'settings.json'
        brand = {'CFBundleIdentifier': 'org.example.A'}
        key = prefs.application('1'*64, brand)
        values = dict(volume=0.75, paused=False, name='Åδ', level=-9)
        counts = prefs.write(path, key, values)
        self.assertEqual(set(counts), {'keys', 'bytes', 'sha256'})
        self.assertEqual(counts['keys'], 4)
        loaded, meta = prefs.read(path, key)
        self.assertEqual(meta, counts)
        self.assertEqual(loaded, values)
        self.assertIs(loaded['paused'], False)
        self.assertIs(type(loaded['volume']), float)
        with self.assertRaises(FileExistsError):
            prefs.write(path, key, {})
        for other in (prefs.application('2'*64, brand), prefs.application('1'*64, {}),
                      prefs.application('1'*64, {'CFBundleIdentifier': 'org.example.B'})):
            with self.assertRaisesRegex(ValueError, 'incompatible application'):
                prefs.read(path, other)
        self.assertEqual(prefs.read(path, key)[0], values)

    def test_preferences_reject_invalid_or_large_files(self):
        import json
        import guest_defaults as prefs
        path = self.app.parent/'defaults.json'
        for bad in ([1], {'n': None}, {'tag': {}}, {'a': float('inf')}, {'b': float('nan')},
                    {'n': 1 << 63}, {'k': 'x\0'}, {'a'*4097: True}, {'a': 'x'*prefs.LIMIT},
                    {str(n): 1 for n in range(4097)}):
            with self.assertRaises(ValueError):
                prefs.write(path, 'key', bad)
            self.assertFalse(path.exists())
            path.write_text(json.dumps(dict(schema=1, application='key', values=bad)), encoding='utf-8')
            with self.assertRaises(ValueError):
                prefs.read(path, 'key')
            path.unlink()
        for s in ('', '{', '[]', '{"schema":1,"application":"key","values":{"x":1,"x":2}}',
                  '{"schema":true,"application":"key","values":{}}', '[' * 3000):
            path.write_text(s, encoding='utf-8')
            with self.assertRaises(ValueError):
                prefs.read(path, 'key')

    def test_preference_cli_rejects_aliases_and_partial_sessions(self):
        import contextlib
        import io
        import runner
        from unittest.mock import patch
        src = self.app.parent/'prefs.json'
        src.write_bytes(b'{}')
        dest = self.app.parent/'fresh.json'
        with patch('runner.Launcher') as launch:
            for args in (['--import-defaults', str(src), '--report', str(src)],
                         ['--export-defaults', str(src)],
                         ['--export-defaults', str(dest), '--report', str(dest)],
                         ['--export-defaults', str(dest), '--stop-after-present', '1'],
                         ['--export-defaults', str(self.root/'bad.json')],
                         ['--import-defaults', str(dest)]):
                with contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(runner.main(['run', *args, str(self.app)]), 125)
            launch.assert_not_called()
        self.assertEqual(src.read_bytes(), b'{}')
        self.assertFalse(dest.exists())

    def test_main_thread_preference_requires_a_swapchain(self):
        import contextlib
        import io
        import runner
        from unittest.mock import patch
        with patch('runner.Launcher') as launch, contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(runner.main(['run', '--prefer-main-thread', str(self.app)]), 125)
            launch.assert_not_called()
            self.assertIn('--prefer-main-thread requires --swapchain', err.getvalue())

    def test_afterfall_verifier_requires_all_typed_settings(self):
        from pointer_apps import game_settings
        flags = dict(captions=1, fps=0, invertY=1, shake=1)
        data = dict(flags, sensitivity=1.0, fov=55.0, uiScale=1.0, volume=0.8)

        def snapshot(settings):
            return {'other': 42, **{'afterfall.settings.'+k: v for k, v in settings.items()}}

        self.assertEqual(game_settings(snapshot(data)), data)
        for sample in (flags, dict(data, invertY='1'), dict(data, invertY=True),
                       dict(data, invertY=0.1), dict(data, volume=1), dict(data, fps=2)):
            with self.assertRaisesRegex(ValueError, 'invalid Afterfall'):
                game_settings(snapshot(sample))

    def test_export_only_closed_guest_png_to_new_file(self):
        from io import BytesIO
        from PIL import Image as PNG
        from runner import export_png
        buf = BytesIO()
        PNG.new('RGB', (3, 2)).save(buf, 'PNG')
        data, path, out = buf.getvalue(), '/tmp/render.png', self.app.parent/'output.png'
        system = SimpleNamespace(files={path: data}, streams={})
        for invalid in ('/Inputs/a.png', '/tmp/../a.png', '/tmp/a.jpg', '/tmp/no.png'):
            with self.assertRaises(ValueError):
                export_png(system, invalid, out)
        system.streams[1] = (None, True, path, 0)
        with self.assertRaises(ValueError):
            export_png(system, path, out)
        system.streams.clear()
        system.files[path] = b'not an image'
        with self.assertRaises(ValueError):
            export_png(system, path, out)
        self.assertFalse(out.exists())
        system.files[path] = data
        self.assertEqual(export_png(system, path, out), dict(width=3, height=2, bytes=len(data),
                                                             sha256=hashlib.sha256(data).hexdigest()))
        self.assertEqual(out.read_bytes(), data)
        with self.assertRaises(FileExistsError):
            export_png(system, path, out)

    def test_data_export_new_closed_file_only_including_renamed_writers(self):
        from runner import export_data
        from memory_file import MemoryFile, WRONLY
        data = bytearray(b'example')
        src, dest = '/tmp/a.blend', self.app.parent/'a.blend'
        system = SimpleNamespace(files={src: data}, streams={}, fds={})
        for invalid in ('/Inputs/a.blend', '/tmp/../a.blend', '/tmp/sub\\a.blend', '/tmp/a.kld',
                        '/tmp/a.blend:test', '/tmp/no.blend'):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                export_data(system, invalid, dest)
        writer = MemoryFile(data, WRONLY)
        system.fds[4] = writer
        with self.assertRaises(ValueError):
            export_data(system, src, dest)
        system.fds.clear()
        system.streams[5] = (writer, True, '/tmp/old.blend', False)
        with self.assertRaises(ValueError):
            export_data(system, src, dest)
        system.streams.clear()
        self.assertFalse(dest.exists())
        system.fds[4] = MemoryFile(data, 0)
        self.assertEqual(export_data(system, src, dest),
                         dict(bytes=len(data), sha256=hashlib.sha256(data).hexdigest()))
        self.assertEqual(dest.read_bytes(), data)
        with self.assertRaises(FileExistsError):
            export_data(system, src, dest)

    def test_reject_unsafe_or_incomplete_data_exports_before_execution(self):
        import contextlib
        import io
        import runner
        existing = self.app.parent/'exists.kld'
        existing.write_bytes(b'keep')
        for dest, extra in ((existing, []), (self.root/'bad.kld', []), (existing.with_suffix('.exe'), []),
                            (self.app.parent/'x.kld', ['--stop-after-present', '2']),
                            (self.app.parent/'x.kld', ['--mtk-frames', '1']),
                            (self.app.parent/'x.kld', ['--stop-after-png', '/tmp/t.png', 't.png'])):
            with self.subTest(dest=dest, extra=extra), contextlib.redirect_stderr(io.StringIO()) as log:
                self.assertEqual(runner.main(['run', '--export-data', '/tmp/x.kld', str(dest),
                                              *extra, str(self.app)]), 125)
                self.assertRegex(log.getvalue(), 'data export|outputs must be separate')
        self.assertEqual(existing.read_bytes(), b'keep')

    def test_png_limit_waits_for_each_closed_guest_output(self):
        from io import BytesIO
        from PIL import Image as PNG
        from runner import limit_presentations, export_pngs
        from memory_file import MemoryFile, WRONLY
        buf = BytesIO()
        PNG.new('RGB', (2, 3)).save(buf, 'PNG')
        data = bytearray(buf.getvalue())
        a, b = '/tmp/a.png', '/tmp/screens/b.png'
        outputs = [(a, self.app.parent/'first.png'), (b, self.app.parent/'last.png')]
        system = SimpleNamespace(threads=SimpleNamespace(), files={a: bytes(data)}, streams={}, fds={})
        events = []
        vm = SimpleNamespace(extension=system, uc=SimpleNamespace(emu_stop=lambda: events.append('stop')))
        handle = limit_presentations(vm, 0, lambda frame, raw: events.append(frame['presented']), outputs)
        handle(dict(presented=1), None)
        system.files[b] = data
        system.fds[7] = MemoryFile(data, WRONLY)
        handle(dict(presented=2), None)
        with self.assertRaises(ValueError):
            export_pngs(system, outputs)
        self.assertFalse(outputs[0][1].exists())
        system.fds[7] = MemoryFile(data, 0)
        system.streams[2] = (None, True, a, 0)
        handle(dict(presented=3), None)
        system.streams.clear()
        handle(dict(presented=4), None)
        self.assertEqual(events, [1, 2, 3, 4, 'stop'])
        self.assertTrue(system.threads.present_limit_reached)
        system.files[b] = b'invalid'
        with self.assertRaises(ValueError):
            export_pngs(system, outputs)
        self.assertFalse(outputs[0][1].exists())
        system.files[b] = data
        self.assertEqual(export_pngs(system, outputs), [
            dict(width=2, height=3, bytes=len(data), sha256=hashlib.sha256(data).hexdigest())]*2)
        for _, output in outputs:
            self.assertEqual(output.read_bytes(), data)

    def test_ambiguous_png_boundaries_rejected_before_launch(self):
        import contextlib
        import io
        import runner
        part = ['--stop-after-png', '/tmp/a.png', str(self.app.parent/'out.png')]
        for extra in (['--export-png', '/tmp/final.png', 'final.png'],
                      ['--stop-after-present', '2'], ['--mtk-frames', '1'],
                      ['--stop-after-png', '/tmp/b.png', part[-1]],
                      ['--stop-after-png', '/tmp/a.png', 'second.png'],
                      ['--stop-after-png', '/tmp/../../b.png', 'second.png'],
                      ['--frame', part[-1]], ['--stop-after-png', '/tmp/b.png', str(self.root/'bad.png')]):
            with self.subTest(extra=extra), contextlib.redirect_stderr(io.StringIO()) as log:
                self.assertEqual(runner.main(['run', *part, *extra, str(self.app)]), 125)
                self.assertRegex(log.getvalue(), 'PNG|outputs must be separate')

    def test_multiple_png_exports_require_unique_paths_and_guest_exit(self):
        import contextlib
        import io
        import runner
        def png(i):
            return ['--export-png', f'/tmp/scene_{i}.png', str(self.app.parent/f'out_{i}.png')]
        args = png(0) + png(1)
        parsed = runner.parser().parse_args(['run', *args, str(self.app)])
        self.assertEqual(parsed.export_png, [png(0)[1:], png(1)[1:]])
        for extra in (['--stop-after-present', '2'], ['--mtk-frames', '1'],
                      [*png(2)[:2], png(0)[-1]], [*png(1)[:2], png(2)[-1]],
                      [item for i in range(2, 33) for item in png(i)]):
            with self.subTest(extra=extra), contextlib.redirect_stderr(io.StringIO()) as log:
                self.assertEqual(runner.main(['run', *args, *extra, str(self.app)]), 125)
                self.assertIn('PNG', log.getvalue())

    def test_standard_input_limits_and_output_conflicts(self):
        import contextlib
        import io
        import runner
        source = self.app.parent/'data.json'
        for n, args, message in (((1 << 20)+1, [], 'standard input exceeds'),
                                 (2, ['--report', str(source)], 'outputs must be separate')):
            source.write_bytes(bytes(n))
            with self.subTest(n=n), contextlib.redirect_stderr(io.StringIO()) as log:
                self.assertEqual(runner.main(['run', '--stdin-file', str(source), *args, str(self.app)]), 125)
                self.assertIn(message, log.getvalue())
                self.assertEqual(source.read_bytes(), bytes(n))

    def test_opt_in_libraries_and_modules(self):
        plugin = 'Frameworks/Plugin.dylib'
        module = 'Resources/Extension.so'
        (self.root/'Frameworks').mkdir()
        (self.root/plugin).write_bytes(dylib('@rpath/Plugin.dylib'))
        raw = bytearray(dylib('unused')[:104])
        struct.pack_into('<III', raw, 12, 8, 1, 72)
        (self.root/module).write_bytes(raw)
        app = Program.open(self.app)
        main = SimpleNamespace(libs=[], rpaths=[])
        self.assertEqual(app.libraries(app.entry, main), [])
        libs = app.libraries(app.entry, main, dylibs=[plugin], modules=[module])
        self.assertEqual([x.preload for x in libs], [app.bundle+'/Contents/'+p for p in (plugin, module)])
        self.assertEqual(libs[1].sha256, hashlib.sha256(raw).hexdigest())
        with self.assertRaises(ValueError):
            Image(raw, dylib=True)
        for bad in ('../'+module, '/'+module, plugin, 'Resources/missing.so', 'Resources/../Extension.so'):
            with self.assertRaises(ValueError, msg=bad):
                app.embedded_module(bad)
        for bad in (module, '/'+plugin, '../'+plugin, 'Resources/Plugin.dylib'):
            with self.assertRaises(ValueError, msg=bad):
                app.embedded_dylib(bad)


class AppLaunchTests(unittest.TestCase):
    setUp = launcher.SelectorTests.setUp

    def test_string_components_and_guest_filename_normalization(self):
        from appkit import AppKit
        vm = self.vm
        vm.image.binds = {}
        vm.pools, vm.trace = [], []
        vm.kit = kit = AppKit(vm)
        sep = kit.nsstring('.')
        parts = kit.message(kit.nsstring('14..06.'), 'componentsSeparatedByString:', sep)
        self.assertEqual([kit.string(p) for p in vm.handle(parts, 'NSArray')], ['14', '', '06', ''])
        path = kit.message(parts, 'componentsJoinedByString:', sep)
        self.assertEqual(kit.string(path), '14..06.')
        self.assertEqual(kit.message(path, 'integerValue'), 14)
        name = kit.nsstring('e\u0301')
        normalized = kit.message(name, 'precomposedStringWithCanonicalMapping')
        self.assertEqual(kit.string(normalized), '\xe9')

    def test_guest_class_alloc_uses_full_instance_layout(self):
        from collections import Counter, deque
        vm, obj = self.vm, self.vm.objc
        obj.registered = True
        cls = obj.allocate_pair(obj.cls('NSObject'), 'LargeDelegate', 0)
        obj.register_pair(cls)
        obj.records[cls].instance_size = 192
        vm.events, vm.recent, vm.last_selectors = Counter(), deque(), deque()
        vm.extension = None
        sel = obj.sel('alloc')
        instance = vm.dispatch(False, cls, sel, *([0]*6))
        other = vm.dispatch(False, cls, sel, *([0]*6))
        self.assertGreaterEqual(other-instance, 192)
        self.assertEqual(vm.uc.mem_read(instance+8, 184), bytes(184))
        self.assertEqual(obj.class_of(instance), cls)

    def test_sample_then_stop_without_claiming_guest_exit(self):
        from runner import limit_presentations
        calls = []
        vm = SimpleNamespace(extension=SimpleNamespace(threads=SimpleNamespace()),
                             uc=SimpleNamespace(emu_stop=lambda: calls.append('stop')))
        handle = limit_presentations(vm, 2, lambda frame, raw: calls.append(raw))
        handle(dict(presented=1), None)
        self.assertEqual(calls, [None])
        handle(dict(presented=2), b'frame')
        self.assertEqual(calls, [None, b'frame', 'stop'])
        self.assertTrue(vm.extension.threads.present_limit_reached)

    def test_standard_defaults_share_only_explicit_values_with_the_snapshot(self):
        from appkit import AppKit
        vm = self.vm
        vm.image.binds, vm.pools, vm.trace = {}, [], []
        kit = vm.kit = AppKit(vm)
        vm.extension = SimpleNamespace(user_defaults={'choice': 9})
        fs = Foundation.__new__(Foundation)
        fs.vm, fs.registered_defaults, fs.defaults, fs.db = vm, {'choice': 2}, 0, None
        defaults = fs.message(vm.objc.cls('NSUserDefaults'), 'standardUserDefaults')
        key = kit.nsstring('choice')
        self.assertEqual(fs.message(defaults, 'integerForKey:', key), 9)
        fs.message(defaults, 'removeObjectForKey:', key)
        self.assertEqual(fs.message(defaults, 'integerForKey:', key), 2)
        self.assertEqual(vm.extension.user_defaults, {})
        fs.message(defaults, 'setBool:forKey:', 1, key)
        self.assertIs(vm.extension.user_defaults['choice'], True)
        self.assertEqual(fs.message(defaults, 'synchronize'), 1)

    def test_volatile_defaults_use_arm_float_and_double_registers(self):
        from appkit import AppKit
        vm = self.vm
        vm.image.binds, vm.pools, vm.trace = {}, [], []
        kit = vm.kit = AppKit(vm)
        fs = Foundation.__new__(Foundation)
        fs.vm, fs.registered_defaults, fs.defaults, fs.db = vm, {}, 0, None
        vm.cls = vm.objc.cls
        defaults = fs.message(vm.cls('NSUserDefaults'), 'standardUserDefaults')
        key = kit.nsstring('volume')
        kit._return_float(0.625)
        self.assertEqual(fs.message(defaults, 'setFloat:forKey:', key), 0)
        kit._return_doubles(0.)
        self.assertEqual(fs.message(defaults, 'doubleForKey:', key), 0)
        self.assertEqual(kit._doubles(1)[0], 0.625)
        kit._return_doubles(-32.25)
        self.assertEqual(fs.message(defaults, 'setDouble:forKey:', key), 0)
        self.assertEqual(fs.message(defaults, 'floatForKey:', key), 0)
        self.assertEqual(kit._float(), -32.25)
        self.assertEqual(fs.message(defaults, 'removeObjectForKey:', key), 0)
        fs.message(defaults, 'floatForKey:', key)
        self.assertEqual(kit._float(), 0.)

    def test_window_number_point_and_below_window(self):
        from appkit import AppKit
        vm = self.vm
        vm.image.binds, vm.pools, vm.trace, vm.metal_labels = {}, [], [], {}
        vm.abi = vm.pipeline = None
        vm.native_resource_type = type(None)
        kit = vm.kit = AppKit(vm)
        app = kit.alloc(vm.objc.cls('NSApplication'))
        cls = vm.objc.cls('NSWindow')
        a, b = kit.alloc(cls), kit.alloc(cls)
        for p in (a, b):
            vm.objects[p][1]['frame'] = (10., 20., 60., 30.)
            kit.message(p, 'orderFront:')

        def hit(x, y, below=0):
            kit._doubles = lambda n: (x, y)
            return kit._class(cls, 'NSWindow', 'windowNumberAtPoint:belowWindowWithWindowNumber:', below)
        n1, n2 = (kit.message(p, 'windowNumber') for p in (a, b))
        self.assertNotEqual(n1, n2)
        self.assertEqual(hit(10, 20), n2)
        self.assertEqual(hit(15, 33, n2), n1)
        self.assertFalse(hit(15, 33, n1))
        self.assertFalse(hit(70, 31))
        self.assertEqual(kit.message(app, 'windowWithWindowNumber:', n1), a)
        kit.message(b, 'orderOut:')
        self.assertEqual(hit(11, 22), n1)
        kit.message(a, 'close')
        self.assertFalse(hit(11, 22))

    def test_synthetic_graphics_registry_resources(self):
        from gpu_registry import iterator, advance, properties, call, BAD_ARGUMENT
        system = SimpleNamespace(vm=self.vm, iterators=set(), gpu_iterators={}, gpu_ports={})
        token = iterator(system, 'platform')
        node = advance(system, token)
        self.assertTrue(node)
        self.assertFalse(advance(system, token))
        self.assertEqual(properties(self.vm, 'platform')['device_type'], b'sgx\0')
        self.assertEqual(call(system, 'IORegistryEntryGetRegistryEntryID', 0, 0, 0, 0, 0), BAD_ARGUMENT)
        self.assertEqual(call(system, 'IORegistryEntryCreateCFProperty', 42, 0, 0, 0, 0), 0)
        self.assertFalse(advance(system, iterator(system, None)))
        with self.assertRaises(ValueError):
            advance(system, 0)

    def test_info_dictionary_boxes_numbers_and_owns_nested_plist_values(self):
        from appkit import AppKit
        from datetime import datetime
        vm = self.vm
        vm.image.binds, vm.pools, vm.trace, vm.metal_labels = {}, [], [], {}
        vm.abi = vm.pipeline = vm.foundation = None
        vm.native_resource_type = type(None)
        vm.argv = ['/Guest']
        kit = vm.kit = AppKit(vm)
        fs = Foundation.__new__(Foundation)
        fs.vm, fs.db = vm, None
        kit.bundle = kit._new('NSBundle', {})
        vm.extension = SimpleNamespace(bundle='/Guest.app', bundle_info={
            'NSHighResolutionCapable': True, 'n': kit.bundle,
            'items': ['sample', {'time': datetime(2001, 1, 1), 'data': b'bytes'}]})
        high, items, n = map(kit.nsstring, ('NSHighResolutionCapable', 'items', 'n'))
        root = fs.message(kit.bundle, 'infoDictionary')
        flag = kit.message(root, 'objectForKey:', high)
        self.assertIs(vm.handle(flag, 'NSNumber'), True)
        self.assertEqual(kit.message(flag, 'boolValue'), 1)
        self.assertEqual(vm.handle(kit.message(root, 'objectForKey:', n), 'NSNumber'), kit.bundle)
        direct = fs.message(kit.bundle, 'objectForInfoDictionaryKey:', high)
        self.assertIs(vm.handle(direct, 'NSNumber'), True)
        children = kit.message(root, 'objectForKeyedSubscript:', items)
        text, obj = vm.handle(children, 'NSArray')
        self.assertEqual(kit.string(text), 'sample')
        nested = vm.handle(obj, 'NSDictionary')
        self.assertEqual(vm.handle(nested['time'], 'NSDate'), 0.)
        self.assertEqual(vm.handle(nested['data'], 'NSData'), b'bytes')
        vm.ref(root, -1)
        for p in (children, text, obj, flag, *nested.values()):
            self.assertNotIn(p, vm.objects)
        with self.assertRaisesRegex(ValueError, 'oversized'):
            fs._plist_object(['a', 1, 2], budget=[2])

    def test_guest_menu_classes_keep_their_isa_and_release_their_items(self):
        from appkit import AppKit
        vm, obj = self.vm, self.vm.objc
        vm.image.binds, vm.pools, vm.trace, vm.metal_labels = {}, [], [], {}
        vm.abi = vm.pipeline = vm.foundation = vm.extension = None
        vm.native_resource_type = type(None)
        kit = vm.kit = AppKit(vm)
        obj.registered = True
        def subclass(base):
            cls = obj.allocate_pair(obj.cls(base), 'Guest' + base, 0)
            obj.register_pair(cls)
            p = obj.alloc_instance(cls)
            self.assertEqual(kit.message(p, 'init'), p)
            self.assertEqual(obj.class_of(p), cls)
            return p
        menu, sub, item = subclass('NSMenu'), kit.alloc(obj.cls('NSMenu')), subclass('NSMenuItem')
        kit.message(menu, 'addItem:', item)
        kit.message(item, 'setSubmenu:', sub)
        self.assertEqual(kit.message(menu, 'itemAtIndex:', 0), item)
        self.assertEqual(kit.message(item, 'submenu'), sub)
        self.assertTrue(kit.message(item, 'hasSubmenu'))
        other = kit.alloc(obj.cls('NSMenuItem'))
        kit.message(other, 'setTag:', 42)
        kit.message(other, 'setAction:', obj.sel('close'))
        label = kit.nsstring('Close')
        kit.message(other, 'setTitle:', label)
        kit.message(menu, 'insertItem:atIndex:', other, 0)
        self.assertEqual(kit.message(other, 'action'), obj.sel('close'))
        self.assertEqual(kit.message(menu, 'itemWithTitle:', label), other)
        self.assertEqual(kit.message(menu, 'itemWithTag:', 42), other)
        self.assertEqual(kit.message(menu, 'update'), 0)
        snapshot = kit.message(menu, 'itemArray')
        kit.message(menu, 'removeItem:', other)
        self.assertEqual(vm.handle(snapshot, 'NSArray'), [other, item])
        self.assertEqual(kit.message(menu, 'itemWithTag:', 42), 0)
        vm.ref(snapshot, -1)
        vm.ref(other, -1)
        vm.ref(item, -1)
        vm.ref(sub, -1)
        self.assertIn(item, vm.objects)
        vm.ref(menu, -1)
        self.assertNotIn(item, vm.objects)
        self.assertNotIn(sub, vm.objects)
        self.assertNotIn(item, kit._owners)

    def test_nsstring_characters_take_utf16_code_units(self):
        from appkit import AppKit
        vm = self.vm
        vm.image.binds, vm.pools, vm.trace = {}, [], []
        kit = vm.kit = AppKit(vm)
        cls = vm.objc.cls('NSString')
        text = 'A\x00\U0001f30f'
        buf = vm.bytes((text + 'Z').encode('utf-16le'))
        first = kit.message(kit.alloc(cls), 'initWithCharacters:length:', buf, 4)
        self.assertEqual(kit.string(first), text)
        other = kit.message(cls, 'stringWithCharacters:length:', buf, 4)
        self.assertEqual(kit.string(other), text)
        self.assertEqual(kit.string(kit.message(first, 'substringFromIndex:', 2)), text[2:])
        self.assertEqual(kit.string(kit.message(first, 'substringToIndex:', 2)), text[:2])
        with self.assertRaises(ValueError):
            kit.message(first, 'substringFromIndex:', 5)
        with self.assertRaises(UnicodeError):
            kit.message(first, 'substringToIndex:', 3)
        empty = kit.message(cls, 'stringWithCharacters:length:', 0, 0)
        self.assertEqual(kit.string(empty), '')

    def test_string_initializer_reads_darwin_stack_arguments(self):
        from appkit import AppKit
        from libsystem import LibSystem
        from unicorn.arm64_const import UC_ARM64_REG_SP as SP
        vm = self.vm
        vm.image.binds, vm.pools, vm.trace = {}, [], []
        kit = vm.kit = AppKit(vm)
        fs = Foundation.__new__(Foundation)
        fs.vm, fs.db = vm, None
        system = vm.extension = LibSystem.__new__(LibSystem)
        system.vm = vm
        system.get = fs._read
        ptr = vm.bytes(struct.pack('<QQq', kit.nsstring('GPU'), kit.nsstring('run'), -7))
        fmt = kit.nsstring('%@ %@ %d %%')
        vm.uc.reg_write(SP, ptr)
        for op, args in [('initWithFormat:', ()), ('initWithFormat:arguments:', (ptr,)),
                         ('initWithFormat:locale:arguments:', (0, ptr))]:
            string = kit.alloc(vm.objc.cls('NSString'))
            self.assertEqual(fs.message(string, op, fmt, *args), string)
            self.assertEqual(kit.string(string), 'GPU run -7 %')
        string = fs.message(vm.objc.cls('NSString'), 'stringWithFormat:', fmt)
        self.assertEqual(kit.string(string), 'GPU run -7 %')

    def test_media_time_globals_are_values(self):
        from appkit import AppKit
        vm = self.vm
        vm.image.binds = {1: '_kCMTimeZero', 2: '_kCMTimePositiveInfinity'}
        kit = AppKit(vm)
        for name, scale, flags in (('Zero', 1, 1), ('PositiveInfinity', 0, 5)):
            data = vm.uc.mem_read(kit.stubs['_kCMTime' + name], 24)
            self.assertEqual(struct.unpack('<qiIq', data), (0, scale, flags, 0))
        self.assertNotIn('_kCMTimeNegativeInfinity', kit.stubs)

    def test_viewport_layer_geometry_and_window_state(self):
        from appkit import AppKit
        vm = self.vm
        vm.image.binds, vm.pools, vm.trace, vm.metal_labels = {}, [], [], {}
        vm.abi = vm.pipeline = None
        vm.native_resource_type = type(None)
        kit = vm.kit = AppKit(vm)
        app, win, other, layer = (kit.alloc(vm.objc.cls(kind)) for kind in
                                  ('NSApplication', 'NSWindow', 'NSWindow', 'CAMetalLayer'))
        msg = kit.message
        self.assertFalse(msg(app, 'isHidden'))
        msg(app, 'hide:')
        self.assertTrue(msg(app, 'isHidden'))
        msg(app, 'unhideWithoutActivation')
        self.assertFalse(msg(app, 'isHidden'))
        self.assertFalse(msg(app, 'isActive'))
        msg(win, 'makeKeyAndOrderFront:')
        msg(other, 'orderFrontRegardless')
        msg(other, 'makeMainWindow')
        self.assertTrue(msg(other, 'isMainWindow'))
        self.assertEqual(msg(app, 'mainWindow'), other)
        self.assertEqual(msg(app, 'keyWindow'), win)
        self.assertFalse(msg(layer, 'wantsExtendedDynamicRangeContent'))
        kit._return_doubles = lambda *values: values
        kit._doubles = lambda n: (10., 20., 960., 540.)
        msg(layer, 'setFrame:')
        self.assertEqual(msg(layer, 'position'), (490., 290.))
        self.assertEqual(msg(layer, 'bounds'), (0., 0., 960., 540.))
        kit._doubles = lambda n: (0., 1.)
        msg(layer, 'setAnchorPoint:')
        self.assertEqual(msg(layer, 'frame'), (490., -250., 960., 540.))
        self.assertEqual(msg(layer, 'drawableSize'), (0., 0.))

    def test_ordered_windows_snapshot_survives_closing_and_changing_keys(self):
        from appkit import AppKit
        vm = self.vm
        vm.image.binds, vm.pools, vm.trace, vm.metal_labels = {}, [], [], {}
        vm.abi = vm.pipeline = None
        vm.native_resource_type = type(None)
        kit = vm.kit = AppKit(vm)
        app = kit.alloc(vm.objc.cls('NSApplication'))
        first, second = (kit.alloc(vm.objc.cls('NSWindow')) for _ in range(2))
        kit.message(first, 'makeKeyAndOrderFront:')
        kit.message(second, 'orderFront:')
        self.assertEqual(kit.message(app, 'keyWindow'), first)
        snapshot = kit.message(app, 'orderedWindows')
        self.assertEqual(vm.handle(snapshot, 'NSArray'), [second, first])
        kit.message(second, 'makeKeyWindow')
        self.assertEqual(kit.message(app, 'keyWindow'), second)
        kit.message(second, 'orderBack:')
        self.assertEqual(kit.window_order, [first, second])
        kit.message(first, 'close')
        vm.ref(first, -1)
        self.assertEqual(vm.handle(snapshot, 'NSArray'), [second, first])
        self.assertIn(first, vm.objects)
        vm.ref(snapshot, -1)
        self.assertNotIn(first, vm.objects)
        kit.message(second, 'orderOut:')
        self.assertEqual(vm.handle(kit.message(app, 'orderedWindows'), 'NSArray'), [])
        self.assertEqual(kit.message(app, 'keyWindow'), 0)

    def test_planar_bitmap_custom_cursor_keeps_image_and_mask(self):
        from appkit import AppKit
        from unicorn.arm64_const import UC_ARM64_REG_SP as SP
        vm = self.vm
        vm.image.binds, vm.pools, vm.trace, vm.metal_labels = {}, [], [], {}
        vm.abi = vm.pipeline = None
        vm.native_resource_type = type(None)
        kit = vm.kit = AppKit(vm)
        rep = kit.alloc(vm.objc.cls('NSBitmapImageRep'))
        init = ('initWithBitmapDataPlanes:pixelsWide:pixelsHigh:bitsPerSample:samplesPerPixel:'
                'hasAlpha:isPlanar:colorSpaceName:bytesPerRow:bitsPerPixel:')
        vm.uc.reg_write(SP, RIGHT+512)
        white = kit.nsstring('NSDeviceWhiteColorSpace')
        for row, height in ((1, 6), (3, 0), (3, 1 << 26)):
            vm.uc.mem_write(RIGHT+512, struct.pack('<4Q', 1, white, row, 1))
            with self.assertRaisesRegex(ValueError, 'invalid planar'):
                kit.message(rep, init, 0, 19, height, 1, 2, 1)
        with self.assertRaisesRegex(ValueError, 'unsupported planar'):
            kit.message(rep, init, RIGHT, 19, 6, 1, 2, 1)
        self.assertEqual(kit.message(rep, init, 0, 19, 6, 1, 2, 1), rep)
        self.assertEqual(kit.message(rep, 'bytesPerPlane'), 18)
        self.assertEqual(kit.message(rep, 'numberOfPlanes'), 2)
        pixels = kit.message(rep, 'bitmapData')
        self.assertGreaterEqual(vm.top, pixels+36)
        vm.uc.mem_write(pixels, b'\xaa'*18+b'\x55'*18)
        image = kit.alloc(vm.objc.cls('NSImage'))
        kit._return_doubles(19., 6.)
        kit.message(image, 'initWithSize:')
        kit.message(image, 'addRepresentation:', rep)
        cursor = kit.alloc(vm.objc.cls('NSCursor'))
        kit._return_doubles(4., 2.)
        kit.message(cursor, 'initWithImage:hotSpot:', image)
        for p in (rep, image):
            vm.ref(p, -1)
        kit.message(cursor, 'set')
        vm.ref(cursor, -1)
        self.assertEqual(kit.message(cursor, 'image'), image)
        kit._return_doubles(0., 0.)
        kit.message(cursor, 'hotSpot')
        self.assertEqual(kit._doubles(2), [4., 2.])
        self.assertEqual(vm.uc.mem_read(kit.message(rep, 'bitmapData')+18, 18), b'\x55'*18)
        arrow = kit.message(vm.objc.cls('NSCursor'), 'arrowCursor')
        kit.message(arrow, 'set')
        self.assertTrue(all(x not in vm.objects for x in (cursor, image, rep)))

    def test_local_monitors_run_guest_blocks_in_order_and_can_replace_or_suppress(self):
        from appkit import AppKit
        from blocks_abi import Blocks
        from cf_loop import dispatch_event
        from swift_abi import SwiftABI
        vm = self.vm
        vm.image.binds, vm.pools, vm.trace, vm.metal_labels = {}, [], [], {}
        vm.pipeline, vm.swift, vm.native_resource_type = None, {}, type(None)
        vm.abi = SimpleNamespace(immortal=set(), get=SwiftABI.get.__get__(vm), put=SwiftABI.put.__get__(vm))
        kit = vm.kit = AppKit(vm)
        cls = vm.objc.cls('NSEvent')
        blocks = vm.callbacks = Blocks(vm)
        blocks.resume, blocks.next_deallocator = RETURN, RETURN+8
        vm.uc.mem_protect(LEFT, 4096, 5)
        # First block returns its captured replacement, the other drops it.
        vm.uc.mem_write(LEFT+32, struct.pack('<4I', 0xf9401000, 0xd65f03c0, 0xd2800000, 0xd65f03c0))
        initial = vm.obj('NSEvent', dict(type=1))
        other = vm.obj('NSEvent', dict(type=2))
        vm.abi.put(RIGHT+256, 'QQ', 0, 40)
        vm.abi.put(RIGHT+128, '5Q', blocks.stack_class, 0, LEFT+32, RIGHT+256, other)
        vm.abi.put(RIGHT+192, '4Q', blocks.global_class, 0, LEFT+40, 0)
        add = 'addLocalMonitorForEventsMatchingMask:handler:'
        self.assertEqual(kit.message(cls, 'addGlobalMonitorForEventsMatchingMask:handler:', 2, RIGHT+128), 0)
        self.assertFalse(kit.event_monitors)
        skip = kit.message(cls, add, 32, RIGHT+192)
        a = kit.message(cls, add, 2, RIGHT+128)
        b = kit.message(cls, add, 4, RIGHT+192)
        heap = kit.event_monitors[a][1]
        self.assertNotEqual(heap, RIGHT+128)
        vm.uc.reg_write(LR, RETURN+16)
        self.assertIsNone(dispatch_event(vm, initial))
        self.assertEqual(vm.uc.reg_read(X0+1), initial)
        self.assertEqual(blocks.copies[heap], 2)
        self.assertEqual(kit.message(cls, 'removeMonitor:', a), 0)
        blocks.drain_deallocators()
        self.assertEqual(blocks.copies[heap], 1)
        for pc, ptr, result in ((LEFT+32, other, None), (LEFT+40, 0, 0)):
            vm.uc.emu_start(pc, RETURN, count=4)
            self.assertEqual(vm.uc.reg_read(X0), ptr)
            self.assertIs(blocks.call('lab_copy_done', 0, 0, 0, 0), result)
            blocks.drain_deallocators()
        self.assertEqual(vm.uc.reg_read(LR), RETURN+16)
        self.assertFalse(blocks.continuations or blocks.copies)
        for token in (b, skip):
            kit.message(cls, 'removeMonitor:', token)
        self.assertFalse(kit.event_monitors)
        with self.assertRaisesRegex(ValueError, 'unknown local event monitor'):
            kit.message(cls, 'removeMonitor:', b)

    def test_vulkan_pointer_masks_and_coordinates_do_not_require_readback(self):
        from appkit import AppKit
        from cf_loop import poll_event
        from collections import deque
        from coregraphics import CoreGraphics
        from drawable_preview import DrawablePreview
        vm = self.vm
        vm.image.binds, vm.pools, vm.trace, vm.metal_labels = {}, [], [], {}
        vm.abi = vm.pipeline = None
        vm.native_resource_type = type(None)
        kit = vm.kit = AppKit(vm)
        app = kit.alloc(vm.objc.cls('NSApplication'))
        guest = kit.alloc(vm.objc.cls('NSWindow'))
        kit.message(guest, 'makeKeyAndOrderFront:')
        self.assertEqual(kit.message(vm.objc.cls('NSInputManager'), 'currentInputManager'), 0)
        state = vm.handle(guest, 'NSWindow')
        state.update(frame=(15, 30, 400, 300))
        order = list(kit.window_order)
        self.assertEqual(kit.message(app, 'preventWindowOrdering'), 0)
        self.assertEqual(list(kit.window_order), order)
        kit.screen = vm.obj('NSScreen', dict(frame=(0, 0, 1024, 768)))
        cg = vm.cg = CoreGraphics(vm)
        self.assertIn('CGCursorIsVisible', cg.functions)
        for name, visible in (('CGDisplayHideCursor', 0), ('CGDisplayHideCursor', 0),
                              ('CGDisplayShowCursor', 0), ('CGDisplayShowCursor', 1),
                              ('CGDisplayShowCursor', 1)):
            self.assertEqual(cg.call(name, 1, *([0]*7)), 0)
            self.assertEqual(cg.call('CGCursorIsVisible', *([0]*8)), visible)
        preview = vm.extension.drawable_preview = DrawablePreview(vm, {}, [])
        events = deque([('mouseMoved:', 200, 100), ('mouseDown:', 220, 120),
                        ('mouseDragged:', 208, 136), ('mouseUp:', 204, 134),
                        ('scrollWheel:', 0, -2), ('keyDown:', 4, dict(characters='h')),
                        ('keyUp:', 4, 0), ('flagsChanged:', 1 << 17, 0)])
        preview.window = SimpleNamespace(guest=guest, events=events, drawable_size=(800, 600))

        def poll(mask=-1, remove=True):
            return poll_event(vm, app, mask, remove)

        def get(event):
            return vm.handle(event, 'NSEvent')

        self.assertEqual(poll(1 << 3), 0)
        self.assertEqual(get(poll(1 << 1, False))['locationInWindow'], (110., 240.))
        self.assertEqual((preview.buttons, cg.cursor, len(events)), (0, (0., 0.), 8))
        self.assertEqual(get(poll())['locationInWindow'], (100., 250.))
        self.assertEqual(cg.cursor, (115., 488.))
        down = poll()
        self.assertEqual(get(down)['type'], 1)
        self.assertEqual(kit.message(down, 'windowNumber'), kit.message(guest, 'windowNumber'))
        self.assertGreater(kit.message(down, 'windowNumber'), 0)
        self.assertEqual(kit.message(guest, 'mouseDown:', down), 0)
        kit.message(down, 'pressure')
        self.assertEqual(kit._float(), 1.)
        kit.message(down, 'tilt')
        self.assertEqual(tuple(kit._doubles(2)), (0., 0.))
        self.assertEqual(kit.message(down, 'pointingDeviceType'), 0)
        self.assertEqual(kit.message(down, 'uniqueID'), 0)
        self.assertEqual(kit._class(vm.objc.cls('NSEvent'), 'NSEvent', 'pressedMouseButtons'), 1)
        self.assertEqual(cg.call('CGEventSourceButtonState', 0, 0, *([0]*6)), 1)
        drag = get(poll())
        self.assertEqual((drag['type'], drag['deltaX'], drag['deltaY']), (6, -6., 8.))
        up = poll()
        self.assertEqual(get(up)['type'], 2)
        kit.message(up, 'pressure')
        self.assertEqual(kit._float(), 0.)
        self.assertEqual(preview.buttons, 0)
        self.assertEqual(get(poll(1 << 10))['characters'], 'h')
        self.assertEqual(cg.call('CGEventSourceKeyState', 0, 4, *([0]*6)), 1)
        wheel = poll()
        self.assertEqual(get(wheel)['deltaY'], -2)
        self.assertEqual(get(wheel)['locationInWindow'], (102., 233.))
        for selector in ('phase', 'momentumPhase', 'subtype'):
            self.assertEqual(kit.message(wheel, selector), 0)
        self.assertEqual(get(poll())['type'], 11)
        self.assertEqual(cg.call('CGEventSourceKeyState', 0, 4, *([0]*6)), 0)
        self.assertEqual(get(poll())['type'], 12)
        self.assertEqual(cg.call('CGEventSourceFlagsState', *([0]*8)), 1 << 17)
        self.assertEqual(poll(), 0)
        self.assertEqual(preview.stats['pointerEvents'], 5)
        self.assertEqual(preview.stats['keyEvents'], 2)
        self.assertEqual(preview.stats['modifierEvents'], 1)
        self.assertEqual(preview.stats['readbacks'], 0)

    def test_virtual_cursor_converts_display_to_cocoa_coordinates(self):
        from appkit import AppKit
        from coregraphics import CoreGraphics, D0
        vm = self.vm
        vm.image.binds, vm.pools, vm.trace = {}, [], []
        kit = vm.kit = AppKit(vm)
        kit.screen = vm.obj('NSScreen', dict(frame=(0, 0, 1280, 720)))
        cg = vm.cg = CoreGraphics(vm)
        for i, n in enumerate((131., 73.)):
            vm.uc.reg_write(D0+i, struct.unpack('<Q', struct.pack('<d', n))[0])
        self.assertNotEqual(cg.call('CGDisplayMoveCursorToPoint', 2, *([0]*7)), 0)
        self.assertEqual(cg.cursor, (0., 0.))
        self.assertEqual(cg.call('CGDisplayMoveCursorToPoint', 1, *([0]*7)), 0)
        self.assertEqual(cg.cursor, (131., 73.))
        kit._class(vm.objc.cls('NSEvent'), 'NSEvent', 'mouseLocation')
        self.assertEqual(tuple(kit._doubles(2)), (131., 647.))

    def test_activation_delegate_and_registered_observers_are_distinct(self):
        from appkit import AppKit
        from unittest.mock import Mock
        vm = self.vm
        vm.image.binds, vm.pools, vm.trace = {}, [], []
        kit = vm.kit = AppKit(vm)
        app = kit.alloc(vm.objc.cls('NSApplication'))
        delegate = kit.alloc(vm.objc.cls('NSWindow'))
        action = 'applicationDidBecomeActive:'
        callback = vm.objc.sel(action)
        other = vm.objc.sel('handler:')
        name = 'NSApplicationDidBecomeActiveNotification'
        vm.objc.resolve = lambda ptr, op: LEFT if ptr == delegate and op == action else 0
        vm.callbacks = Mock()
        center = dict(observers=[(delegate, callback, name, app), (app, other, name, app),
                                 (app, other, name, delegate), (app, other, 'unrelated', app)])
        kit.post_notification(center, name, app, delegate=delegate, action=action)
        notice, methods, blocks = vm.callbacks.notification.call_args.args
        self.assertEqual(methods, [(delegate, callback), (app, other)])
        self.assertEqual(blocks, [])
        self.assertEqual(vm.handle(notice, 'NSNotification'), dict(name=name, object=app, userInfo=0))
        kit.post_notification({}, name, app, delegate=delegate, action=action)
        self.assertEqual(vm.callbacks.notification.call_args.args[1], [(delegate, callback)])
        self.assertEqual(kit.post_notification({}, name, app, delegate=RIGHT, action=action), 0)
        self.assertEqual(vm.callbacks.notification.call_count, 2)

    def test_view_mouse_in_rect_uses_unflipped_top_and_left_edges(self):
        from appkit import AppKit
        from coregraphics import CoreGraphics
        vm = self.vm
        vm.image.binds, vm.pools, vm.trace = {}, [], []
        kit = vm.kit = AppKit(vm)
        view = kit.alloc(vm.objc.cls('NSView'))
        cg = CoreGraphics(vm)
        self.assertEqual(kit.message(view, 'isFlipped'), 0)
        for x, y, unflipped, flipped in ((4, 9, 1, 1), (4, 8, 0, 1), (4, 12, 1, 0),
                                        (14, 9, 0, 0), (3.9, 11, 0, 0), (13.9, 11, 1, 1)):
            kit._return_doubles(x, y, 4, 8, 10, 4)
            self.assertEqual(kit.message(view, 'mouse:inRect:'), unflipped)
            self.assertEqual(cg.call('NSMouseInRect', 0, *([0]*7)), unflipped)
            self.assertEqual(cg.call('NSMouseInRect', 1, *([0]*7)), flipped)

    def test_quartz_mouse_event_is_a_snapshot_without_cursor_side_effects(self):
        from appkit import AppKit
        from coregraphics import CoreGraphics
        vm = self.vm
        vm.image.binds, vm.pools, vm.trace = {}, [], []
        kit = vm.kit = AppKit(vm)
        kit.screen = vm.obj('NSScreen', dict(frame=(0, 0, 960, 540)))
        cg = vm.cg = CoreGraphics(vm)
        kit._return_doubles(120.5, 300.25)
        e = cg.call('CGEventCreateMouseEvent', 0, 5, 0, *([0]*5))
        self.assertTrue(e)
        self.assertEqual(cg.cursor, (0., 0.))
        cls = vm.objc.cls('NSEvent')
        ns = kit._class(cls, 'NSEvent', 'eventWithCGEvent:', e)
        self.assertEqual(kit.message(ns, 'type'), 5)
        self.assertEqual(kit.message(ns, 'window'), 0)
        kit.message(ns, 'locationInWindow')
        self.assertEqual(tuple(kit._doubles(2)), (120.5, 239.75))
        cg.call('CGEventGetLocation', e, *([0]*7))
        self.assertEqual(tuple(kit._doubles(2)), (120.5, 300.25))
        self.assertEqual(cg.call('CGEventCreateMouseEvent', 0, 10, *([0]*6)), 0)

    def test_keyboard_uses_utf16_units_and_event_timestamp_is_stable(self):
        from appkit import AppKit
        vm = self.vm
        vm.image.binds, vm.pools, vm.trace = {}, [], []
        kit = vm.kit = AppKit(vm)
        text = kit.nsstring('X\U0001f6f0')
        self.assertEqual(kit.message(text, 'length'), 3)
        self.assertEqual([kit.message(text, 'characterAtIndex:', i) for i in range(3)],
                         [ord('X'), 0xd83d, 0xdef0])
        with self.assertRaises(ValueError):
            kit.message(text, 'characterAtIndex:', 3)
        raw = kit.message(text, 'dataUsingEncoding:', 4)
        self.assertEqual(vm.handle(raw, 'NSData'), 'X\U0001f6f0'.encode('utf-8'))
        self.assertEqual(kit.message(text, 'dataUsingEncoding:', 1), 0)
        event = vm.obj('NSEvent', dict(timestamp=123.75))
        for _ in range(2):
            self.assertEqual(kit.message(event, 'timestamp'), 0)
            self.assertEqual(kit._doubles(1)[0], 123.75)

    def test_main_nib_resolves_guest_delegate_and_rejects_invalid_uid(self):
        import plistlib
        from plistlib import UID
        from main_nib import MenuArchive
        from appkit import AppKit
        vm = self.vm
        vm.image.binds, vm.pools, vm.trace = {}, [], []
        kit = vm.kit = AppKit(vm)
        vm.objc.registered = True
        cls = vm.objc.allocate_pair(vm.objc.cls('NSObject'), 'LocalDelegate', 0)
        vm.objc.register_pair(cls)
        app = kit.message(vm.objc.cls('NSApplication'), 'sharedApplication')
        objects = ['$null', {'$class': UID(2), 'NSRoot': UID(3), 'NSObjectsKeys': UID(4),
                             'NSConnections': UID(5)}, {'$classname': 'NSIBObjectData'}, {},
                   {'$class': UID(6), 'NS.objects': [UID(7)]}, {'$class': UID(6), 'NS.objects': [UID(8)]},
                   {'$classname': 'NSArray'}, {'$class': UID(9), 'NSClassName': UID(10)},
                   {'$class': UID(11), 'NSSource': UID(3), 'NSDestination': UID(7), 'NSLabel': UID(12)},
                   {'$classname': 'NSCustomObject'}, 'LocalDelegate',
                   {'$classname': 'NSNibOutletConnector'}, 'delegate']
        payload = plistlib.dumps({'$objects': objects, '$archiver': 'NSKeyedArchiver',
                                  '$top': {'IB.objectdata': UID(1)}}, fmt=plistlib.FMT_BINARY)
        archive = MenuArchive(payload)
        delegate = archive.connect(vm, app)
        self.assertEqual(vm.objc.class_of(delegate), cls)
        with self.assertRaises(ValueError):
            archive.get(UID(999))


class GuestServices(unittest.TestCase):
    invoke = launcher.ForkTests.invoke

    def setUp(self):
        launcher.ForkTests.setUp(self)
        vm = self.vm
        vm.page = 0x500000000
        vm.selectors, vm.classes = {}, {}
        vm.allocation_limit = 2 << 20
        vm.sizes = {}
        self.proc.threads.current = SimpleNamespace(errno=RIGHT+896, jit_write=False, signal_mask=0)
        self.top = 0x800000
        vm.uc.mem_map(self.top, 2 << 20, 3)
        def alloc(n):
            ptr = self.top
            self.top += (n+15) & -16
            return ptr
        def blob(data):
            ptr = alloc(len(data))
            vm.uc.mem_write(ptr, data)
            return ptr
        vm.alloc, vm.bytes = alloc, blob
        vm.image = SimpleNamespace(segments=[SimpleNamespace(address=LEFT, filesz=1024, prot=5)])

    def test_sparse_vm_activation_protection_and_reuse(self):
        from reserved_vm import SparseVM, PAGE
        from unicorn import UcError
        s, call, uc = self.proc, self.invoke, self.vm.uc
        self.assertEqual(call('mmap', 0, 4 << 30, 3, 0x1042), -1)
        s.sparse = SparseVM(s, 128 << 30)
        s.sparse.attach(uc)
        addr = call('mmap', 0, 77 << 30, 3, 0x1042)
        self.assertGreater(addr, 0)
        self.assertEqual(s.map_live, 0)
        self.assertEqual(call('mmap', 0, 77 << 30, 3, 0x1042), -1)
        self.assertEqual(call('mmap', 0, 4096, 7, 0x1042), -1)
        p = addr + (72 << 30)
        uc.mem_write(p, b'abc')
        self.assertEqual(uc.mem_read(p, 3), b'abc')
        self.assertEqual(s.map_peak, 1 << 20)
        self.assertEqual(call('mprotect', p, PAGE, 1), 0)
        with self.assertRaises(UcError):
            uc.mem_write(p, b'123')
        self.assertEqual(call('mprotect', p, PAGE, 7), -1)
        self.assertEqual(call('mprotect', p, PAGE, 3), 0)
        self.assertEqual(call('madvise', p, PAGE, 7), 0)
        self.assertEqual(s.map_live, (1 << 20)-PAGE)
        self.assertEqual(call('madvise', p, PAGE, 8), 0)
        self.assertEqual(uc.mem_read(p, 3), bytes(3))
        self.assertEqual(call('munmap', p, PAGE), 0)
        self.assertFalse(s.sparse.touch(p-1, 2, 1))
        with self.assertRaises(UcError):
            uc.mem_write(p, b'x')
        self.assertEqual(call('mmap', 0, PAGE, 3, 0x1042), p)
        self.assertEqual(call('munmap', addr, 77 << 30), 0)
        self.assertEqual((s.sparse.live, s.sparse.reserved, s.map_live), (0, 0, 0))
        self.assertEqual(call('munmap', addr, PAGE), -1)

    def test_sparse_reuse_hint_before_shared_work(self):
        from reserved_vm import SparseVM, CHUNK, PAGE
        s, call, uc = self.proc, self.invoke, self.vm.uc
        s.map_limit = CHUNK
        v = s.sparse = SparseVM(s, 256 << 20, prepare_reuse=True)
        addr = call('mmap', 0, 128 << 20, 3, 0x1042)
        self.assertEqual(call('madvise', addr, PAGE, 8), 0)
        self.assertEqual((v.live, v.reuse_maps, v.reuse_bytes), (CHUNK, 1, CHUNK))
        uc.mem_write(addr, b'live')
        self.assertEqual(call('madvise', addr, PAGE, 8), 0)
        self.assertEqual(uc.mem_read(addr, 4), b'live')
        self.assertEqual(call('madvise', addr+CHUNK, PAGE, 8), 0)
        self.assertEqual(call('madvise', addr, 128 << 20, 8), 0)
        self.assertEqual(v.reuse_skipped, 2)
        self.assertEqual(v.reuse_maps, 1)
        self.assertEqual(call('madvise', addr, CHUNK, 7), 0)
        self.assertEqual(s.map_live, 0)
        self.assertEqual(call('mprotect', addr, PAGE, 1), 0)
        self.assertEqual(call('madvise', addr, PAGE, 8), 0)
        self.assertEqual(s.map_live, 0)
        self.assertEqual(v.reuse_skipped, 3)
        self.assertEqual(call('mprotect', addr, PAGE, 3), 0)
        self.assertEqual(call('madvise', addr, PAGE, 8), 0)
        self.assertEqual(uc.mem_read(addr, 4), bytes(4))
        self.assertEqual((v.live, v.reuse_maps, v.reuse_bytes), (CHUNK, 2, 2*CHUNK))
        self.assertEqual(call('munmap', addr, 128 << 20), 0)
        self.assertEqual(call('madvise', addr, PAGE, 8), -1)
        self.assertEqual((s.map_live, v.live), (0, 0))

    def test_sparse_vm_budget_and_protected_reservation(self):
        from reserved_vm import SparseVM, PAGE
        from unicorn import UcError
        s, call, uc = self.proc, self.invoke, self.vm.uc
        s.sparse = SparseVM(s, 1 << 30)
        s.map_limit = 2 << 20
        s.single_map_limit = PAGE
        addr = call('mmap', 0, 1 << 30, 3, 0x1042)
        self.assertTrue(s.sparse.touch(addr+4, 4, 2))
        self.assertTrue(s.sparse.touch(addr+4, 4, 2))
        self.assertEqual(s.map_live, 1 << 20)
        self.assertFalse(s.sparse.touch(addr+(1 << 20), (1 << 20)+1, 1))
        self.assertEqual(s.map_live, 1 << 20)
        slot = call('mmap', 0, PAGE*4, 0, 0x1002)
        self.assertNotEqual(slot, -1)
        with self.assertRaises(UcError):
            uc.mem_read(slot, 4)
        self.assertEqual(call('mprotect', slot+PAGE, 2*PAGE, 3), -1)
        self.assertEqual(call('mprotect', slot+PAGE, PAGE, 3), 0)
        uc.mem_write(slot+PAGE, b'q')
        self.assertEqual(call('mprotect', slot, 4*PAGE, 0), 0)
        self.assertEqual(call('mprotect', slot+PAGE, PAGE, 3), 0)
        self.assertEqual(uc.mem_read(slot+PAGE, 1), b'q')
        self.assertEqual(call('munmap', slot+2*PAGE, PAGE), 0)
        self.assertEqual(call('mmap', slot, PAGE, 3, 0x1012), slot)
        self.assertEqual(call('munmap', slot, 2*PAGE), 0)
        self.assertEqual(call('munmap', slot+3*PAGE, PAGE), 0)
        self.assertFalse(s.reservations)
        self.assertEqual(call('munmap', addr, 1 << 30), 0)
        self.assertEqual(s.map_live, 0)

    def test_medium_prot_none_arena_commits_only_accessible_ranges(self):
        from unicorn import UcError
        s, call, uc = self.proc, self.invoke, self.vm.uc
        page, length = 16384, 4 << 20
        s.map_limit = length
        self.assertGreater(s.single_map_limit, length)
        base = call('mmap', 0, length, 0, 0x1002)
        self.assertNotEqual(base, -1)
        self.assertEqual((s.map_live, s.reservations), (length, {base}))
        self.assertEqual(call('mmap', 0, page, 3, 0x1002), -1)
        # Untouched pages have no RAM region, even for host-side reads.
        self.assertEqual(list(s._backing(base, base+length)), [(base, base+length, False)])
        middle = base+32*page
        self.assertEqual(call('mprotect', middle, page, 3), 0)
        self.assertEqual(uc.mem_read(middle, 8), bytes(8))
        uc.mem_write(middle, b'alive')
        self.assertEqual(call('mprotect', base, length, 0), 0)
        self.assertEqual(call('mprotect', middle-page, 3*page, 3), 0)
        self.assertEqual(uc.mem_read(middle, 5), b'alive')
        self.assertEqual(uc.mem_read(middle-page, 8), bytes(8))
        self.assertEqual(uc.mem_read(middle+page, 8), bytes(8))
        with self.assertRaises(UcError):
            uc.mem_read(middle+2*page, 1)
        self.assertEqual(call('mprotect', middle, page, 5), -1)
        self.assertEqual(call('mmap', middle, page, 3, 0x1012), middle)
        self.assertEqual(uc.mem_read(middle, 5), bytes(5))
        self.assertEqual(call('munmap', base, length), 0)
        self.assertFalse(s.reservations or s.map_live)
        with self.assertRaises(UcError):
            uc.mem_read(middle, 1)

    def test_guest_flock_lifetime_follows_last_descriptor(self):
        import io
        call = self.invoke
        for fd in (3, 4):
            self.proc.fds[fd] = f = io.BytesIO(b'test')
            f.name = 'shared'
        other = call('dup', 3)
        self.assertEqual(call('flock', 3, 2), 0)
        self.assertEqual(call('close', 3), 0)
        self.assertEqual(call('flock', 4, 1 | 4), -1)
        self.assertEqual(call('close', other), 0)
        self.assertEqual(call('flock', 4, 1 | 4), 0)
        self.assertEqual(call('flock', 4, 8 | 4), 0)
        self.assertEqual(call('flock', 4, 3), -1)
        self.assertEqual(call('close', 4), 0)
        self.assertFalse(self.proc.advisory_locks)

    def test_guest_dup_shares_cursor_and_survives_close(self):
        import io
        call = self.invoke
        stream = self.proc.fds[3] = io.BytesIO(b'one-two')
        self.proc.fd_flags[3] = 1
        other = call('dup', 3)
        self.assertEqual(other, 4)
        self.assertNotIn(other, self.proc.fd_flags)
        self.assertEqual(call('read', 3, LEFT, 4), 4)
        self.assertEqual(call('close', 3), 0)
        self.assertFalse(stream.closed)
        self.assertEqual(call('read', other, RIGHT, 3), 3)
        self.assertEqual(self.vm.uc.mem_read(RIGHT, 3), b'two')
        self.assertEqual(call('close', other), 0)
        self.assertTrue(stream.closed)
        self.assertEqual(call('dup', 3), -1)

    def test_image_section_lookup_and_checked_append(self):
        vm, call = self.vm, self.invoke
        vm.image.base = LEFT
        vm.image.sections = {('__DATA', '__slot'): (RIGHT+16, 123)}
        names = vm.bytes(b'__DATA\0__slot\0')
        self.assertEqual(call('getsectiondata', LEFT, names, names+7, RIGHT), RIGHT+16)
        self.assertEqual(self.proc.get(RIGHT), 123)
        self.assertEqual(call('getsectiondata', LEFT+1, names, names+7, RIGHT), 0)
        self.assertEqual(self.proc.get(RIGHT), 0)
        dest, src = vm.bytes(b'xx\0____'), vm.bytes(b'12345\0')
        with self.assertRaisesRegex(ValueError, 'destination'):
            call('__strncat_chk', dest, src, 3, 5)
        self.assertEqual(call('__strncat_chk', dest, src, 3, 6), dest)
        self.assertEqual(vm.uc.mem_read(dest, 7), b'xx123\0_')

    def test_guest_uuid_round_trip_and_jump_mask(self):
        vm, call = self.vm, self.invoke
        call('uuid_generate', LEFT)
        call('uuid_unparse_upper', LEFT, RIGHT)
        self.assertEqual(call('uuid_parse', RIGHT, LEFT+16), 0)
        self.assertEqual(call('uuid_compare', LEFT, LEFT+16), 0)
        self.assertEqual(call('uuid_is_null', LEFT), 0)
        call('uuid_clear', LEFT+16)
        self.assertEqual(call('uuid_is_null', LEFT+16), 1)
        for save in (0, 1):
            t = self.proc.threads.current
            t.signal_mask = 3
            self.assertEqual(call('sigsetjmp', LEFT+128, save), 0)
            t.signal_mask = 16
            self.assertEqual(call('siglongjmp', LEFT+128, 0), 1)
            self.assertEqual(t.signal_mask, 3 if save else 16)

    def test_dladdr_uses_resolved_guest_path(self):
        def image(address, install):
            obj = object.__new__(Image)
            obj.base, obj.install_name = address, install
            obj.segments = [SimpleNamespace(address=address, size=1024)]
            obj.symbols = {'_entry': address + 8}
            return obj
        main, lib = image(LEFT, ''), image(RIGHT, '@rpath/component.dylib')
        self.vm.image = SimpleNamespace(images=[main, lib])
        self.proc.executable = '/Applications/Test.app/Contents/MacOS/Test'
        self.proc.image_paths = {lib: '/Applications/Test.app/Contents/lib/component.dylib'}
        for i, obj in enumerate((main, lib)):
            self.assertEqual(self.invoke('dladdr', obj.base+16, LEFT), 1)
            path, base, symbol, exact = struct.unpack('<4Q', self.vm.uc.mem_read(LEFT, 32))
            self.assertEqual(path, self.invoke('_dyld_get_image_name', i))
            self.assertEqual(self.vm.text(path), self.proc.image_paths.get(obj, self.proc.executable))
            self.assertEqual((base, self.vm.text(symbol), exact), (obj.base, '_entry', obj.base+8))
        self.assertEqual(self.invoke('dladdr', 123, LEFT), 0)

    def test_jit_sample_counts_survive_split_holes_and_address_reuse(self):
        from slice_clock import BlockProfile
        system, call, unit = self.proc, self.invoke, 16384
        system.guest_jit = True
        image = SimpleNamespace(segments=[], base=0)
        profile = system.threads.block_profile = BlockProfile(
            image, capacity=12, jit=(system.jit_ranges, system.mapped))
        start = call('mmap', 0, 3*unit, 7, 0x1802, -1)
        mid = start+unit
        profile.storage[:4] = [mid, mid+1, mid+unit-4, start+3*unit]
        profile.state.count = 4
        self.assertEqual(call('munmap', mid, unit), 0)
        profile.storage[4:7] = [start, mid, mid+unit]
        profile.state.count = 7
        self.assertEqual(call('mmap', 0, unit, 7, 0x1802, -1), mid)
        profile.storage[7] = mid
        profile.state.count = 8
        self.assertEqual(call('munmap', mid, unit), 0)
        self.assertEqual(call('mmap', 0, unit, 3, 0x1002, -1), mid)
        profile.storage[8] = mid
        profile.state.count = 9
        mark = profile.snapshot()
        self.assertEqual((mark['unmapped'], mark['jitSamples'], mark['hotspots']), (9, 5, []))
        profile.storage[:2] = [mid, start]
        profile.state.count = 2
        self.assertEqual(profile.snapshot()['jitSamples'], 1)
        self.assertEqual(profile.snapshot()['jitSamples'], 0)
        total = profile.snapshot(final=True)
        self.assertEqual((total['samples'], total['jitSamples'], total['hotspots']), (11, 6, []))
        self.assertEqual(total, profile.snapshot(final=True))

    def test_jit_range_cache_after_partial_unmap_and_adjacent_remap(self):
        from unicorn.unicorn_py3.unicorn import uclib
        vm, system, call = self.vm, self.proc, self.invoke
        system.guest_jit = True
        unit = 16384
        mapping = call('mmap', 0, unit*3, 7, 0x1802, -1)
        self.assertEqual(call('pthread_jit_write_protect_np', 0), 0)
        self.assertEqual(call('munmap', mapping+unit, unit), 0)
        second = call('mmap', 0, unit, 7, 0x1802, -1)
        self.assertEqual(second, mapping+unit)
        self.assertEqual(system.jit_ranges, {mapping, second, second+unit})
        for flag, mode in ((1, 5), (0, 3), (1, 5)):
            self.assertEqual(call('pthread_jit_write_protect_np', flag), 0)
            table = {addr: perms for addr, end, perms in vm.uc.mem_regions()}
            self.assertTrue(all(table[p] == mode for p in system.jit_ranges))
        self.assertEqual(system.jit_batches+system.jit_fallbacks, 4)
        if hasattr(uclib, 'congeal_jit_ranges_v1'):
            self.assertEqual(system.jit_batches, 4)
        else:
            self.assertEqual(system.jit_fallbacks, 4)

    def test_vm_allocation_region_limit_and_streamed_mount(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        system, call, unit = self.proc, self.invoke, 16384
        system.single_map_limit = unit
        system.map_limit = 4*unit
        system.vm_region_limit = unit
        with self.assertRaisesRegex(ValueError, 'outside mounted file'):
            system._stream_mount(None, RIGHT, (64 << 20) + 1)
        system.vm_region_limit = 2*unit
        self.assertEqual(call('mmap', 0, 2*unit, 3, 0x1002, -1), -1)
        self.assertEqual(call('vm_allocate', 0x101, RIGHT, 3*unit, 1), 3)
        self.assertEqual(call('vm_allocate', 0x101, RIGHT, 2*unit, 1), 0)
        dest = struct.unpack('<Q', self.vm.uc.mem_read(RIGHT, 8))[0]
        self.assertEqual(system.map_live, 2*unit)
        self.assertFalse(system.large_file_maps)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp).resolve()/'weights'
            path.write_bytes(bytes(range(256))*100)
            with path.open('rb') as stream:
                with self.assertRaisesRegex(ValueError, 'outside mounted file'):
                    system._stream_mount(stream, dest, 2*unit)
                system.readonly['/Inputs/weights'] = path
                with self.assertRaisesRegex(ValueError, 'allocation'):
                    system._stream_mount(stream, dest+unit, 2*unit)
                self.assertEqual(call('mprotect', dest+unit, unit, 1), 0)
                with self.assertRaisesRegex(ValueError, 'writable'):
                    system._stream_mount(stream, dest, 2*unit)
                self.assertEqual(call('mprotect', dest+unit, unit, 3), 0)
                self.assertEqual(stream.tell(), 0)
                with patch.object(stream, 'read', wraps=stream.read) as reads:
                    self.assertEqual(system._stream_mount(stream, dest, 2*unit), 25600)
                    self.assertTrue(all(c.args[0] <= 1 << 20 for c in reads.call_args_list))
                self.assertEqual(self.vm.uc.mem_read(dest, 25600), path.read_bytes())
                self.assertEqual(system.large_read_bytes, 25600)
        self.assertEqual(call('vm_deallocate', 0x101, dest, 2*unit), 0)
        self.assertEqual(system.map_live, 0)

    def test_large_mount_is_bounded_and_stays_read_only_after_partial_unmap(self):
        # Exercise the real slow path with a small fixture.
        from pathlib import Path
        import tempfile
        system, call, unit = self.proc, self.invoke, 16384
        system.single_map_limit = unit
        system.map_limit = 3*unit
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp).resolve()/'model'
            path.write_bytes(bytes(unit) + b'a'*unit + b'b'*unit + b'c'*unit)
            with path.open('rb') as stream:
                system.fds[4] = stream
                stream.seek(33)
                self.assertEqual(call('mmap', 0, 3*unit, 1, 1, 4, unit), -1)
                system.readonly['/model'] = path
                for prot, flags, fd, offset in [(3, 1, 4, unit), (5, 2, 4, 0), (1, 1, 4, unit+1),
                                                (1, 1, 5, 0), (1, 0x1002, 4, 0), (1, 2, 4, -1)]:
                    self.assertEqual(call('mmap', 0, 3*unit, prot, flags, fd, offset), -1)
                self.assertEqual(call('mmap', 0, 3*unit+1, 1, 2, 4, 0), -1)
                self.assertEqual(system.map_live, 0)
                self.assertEqual(stream.tell(), 33)
                from unittest.mock import patch
                with patch.object(stream, 'read', return_value=b'short'):
                    self.assertEqual(call('mmap', 0, 3*unit, 1, 1, 4, unit), -1)
                    self.assertEqual(system.map_live, 0)
                    self.assertFalse(system.large_file_maps)
                    self.assertEqual(self.vm.page, 0x500000000)
                    self.assertEqual(stream.tell(), 33)
                for flags in (1, 2):
                    ptr = call('mmap', 0, 3*unit, 1, flags, 4, unit)
                    self.assertEqual(ptr, 0x500000000)
                    self.assertEqual(stream.tell(), 33)
                    self.assertEqual(self.vm.uc.mem_read(ptr, 3*unit), b'a'*unit + b'b'*unit + b'c'*unit)
                    self.assertEqual(call('mmap', 0, 1, 1, 1, 4, 0), -1)
                    self.assertEqual(call('mprotect', ptr, unit*3, 3), -1)
                    self.assertEqual(call('munmap', ptr+unit, unit), 0)
                    for side in (ptr, ptr+2*unit):
                        self.assertEqual(call('mprotect', side, unit, 2), -1)
                        self.assertEqual(call('munmap', side, unit), 0)
                    self.assertFalse(system.large_file_maps)
                    self.assertEqual(system.map_live, 0)

    def test_arm64_guest_jit_requires_opt_in_and_switches_permissions(self):
        vm, system, call = self.vm, self.proc, self.invoke
        self.assertEqual(call('mmap', 0, 49152, 7, 0x1802, -1), -1)
        self.assertEqual(call('mmap', 0, 49152, 7, 0x1002, -1), -1)
        system.guest_jit = True
        ptr = call('mmap', 0, 49152, 7, 0x1802, -1)
        self.assertEqual(ptr, 0x500000000)
        self.assertEqual(call('mprotect', ptr, 4096, 3), -1)
        def perms():
            return next(prot for start, end, prot in vm.uc.mem_regions() if start == ptr)
        for value in (17, 42):
            self.assertEqual(perms(), 5)
            self.assertEqual(call('pthread_jit_write_protect_np', 0), 0)
            self.assertEqual(perms(), 3)
            vm.uc.mem_write(ptr, struct.pack('<II', 0xd2800000 | (value << 5), 0xd65f03c0))
            self.assertEqual(call('sys_icache_invalidate', ptr, 8), 0)
            self.assertEqual(call('pthread_jit_write_protect_np', 1), 0)
            self.assertEqual(perms(), 5)
            vm.uc.reg_write(LR, RETURN)
            vm.uc.emu_start(ptr, RETURN, count=10)
            self.assertEqual(vm.uc.reg_read(X0), value)
        self.assertEqual((system.jit_maps, system.jit_flushes), (1, 2))
        self.assertEqual(call('munmap', ptr+16384, 16384), 0)
        self.assertEqual(system.jit_ranges, {ptr, ptr+32768})
        with self.assertRaisesRegex(ValueError, 'outside'):
            call('sys_icache_invalidate', ptr, 32768)
        for at in list(system.jit_ranges):
            self.assertEqual(call('munmap', at, 16384), 0)
        self.assertEqual(system.map_live, 0)
        base = call('mmap', ptr, 16384, 0, 0x1802, -1)
        self.assertEqual(call('mprotect', base, 16384, 3), 0)
        self.assertEqual(call('mprotect', base, 16384, 5), -1)
        self.assertFalse(system.jit_ranges)

    def test_loopback_ipc_and_refused_external_addresses(self):
        from local_streams import Loopback, LOCAL, ANY, sockaddr
        vm, p, call = self.vm, self.proc, self.invoke
        p.loopback = Loopback(p)
        server, client = call('socket', 2, 1, 0), call('socket', 2, 1, 6)
        self.assertEqual(call('bind', server, vm.bytes(sockaddr(ANY, 0)), 16), 0)
        p.put(RIGHT, 'I', 16)
        self.assertEqual(call('getsockname', server, LEFT, RIGHT), 0)
        port = struct.unpack('!H', vm.uc.mem_read(LEFT+2, 2))[0]
        self.assertGreaterEqual(port, 49152)
        self.assertEqual(call('listen', server, 2), 0)
        self.assertEqual(call('connect', client, LEFT, 16), -1)  # wildcard is bind-only
        public = vm.bytes(sockaddr(bytes([192, 0, 2, 1]), port))
        self.assertEqual(call('bind', client, public, 16), -1)
        self.assertEqual(call('connect', client, public, 16), -1)
        self.assertEqual(call('getaddrinfo', vm.bytes(b'test.invalid\0'), 0, 0, RIGHT), 8)
        self.assertEqual(p.get(RIGHT), 0)
        self.assertEqual(p.loopback.stats()['denied'], 4)
        self.assertEqual(call('getaddrinfo', vm.bytes(b'localhost\0'), vm.bytes(str(port).encode()+b'\0'),
                              0, RIGHT), 0)
        info = p.get(RIGHT)
        self.assertEqual(vm.uc.mem_read(p.get(info+32), 16), sockaddr(LOCAL, port))
        self.assertEqual(call('connect', client, p.get(info+32), 16), 0)
        self.assertEqual(call('freeaddrinfo', info), 0)
        self.assertNotIn(info, p.live)
        p.put(LEFT, 'iHH', server, 1, 0)
        self.assertEqual(call('poll', LEFT, 1, 0), 1)
        child = call('accept', server, 0, 0)
        self.assertGreater(child, client)
        self.assertEqual(call('poll', LEFT, 1, 0), 0)
        text = vm.bytes(b'stream')
        self.assertEqual(call('send', client, text, 6, 0), 6)
        self.assertEqual(call('recv', child, RIGHT, 4, 2), 4)
        self.assertEqual(bytes(vm.uc.mem_read(RIGHT, 4)), b'stre')
        self.assertEqual(call('read', child, RIGHT, 6), 6)
        self.assertEqual(bytes(vm.uc.mem_read(RIGHT, 6)), b'stream')
        self.assertEqual(call('shutdown', client, 1), 0)
        self.assertEqual(call('read', child, RIGHT, 1), 0)
        self.assertEqual(call('write', child, text, 3), 3)
        self.assertEqual(call('recv', client, RIGHT, 3, 0), 3)
        for fd in (client, child, server):
            self.assertEqual(call('close', fd), 0)
        self.assertEqual(p.loopback.stats(), dict(connected=1, accepted=1, bytes=9, denied=4, sockets=0))

    def test_guest_stream_sleep_resume_timeout_and_descriptor_reuse(self):
        from local_streams import Loopback
        vm, p, call = self.vm, self.proc, self.invoke
        p.loopback = Loopback(p)
        t = p.threads.current
        p.threads.pause = lambda *args: setattr(t, 'wait', args)
        p.threads.ready = []
        self.assertEqual(call('socketpair', 1, 1, 0, LEFT), 0)
        a, b = struct.unpack('<ii', vm.uc.mem_read(LEFT, 8))
        self.assertEqual(call('recv', a, RIGHT, 3, 0x80), -1)
        self.assertEqual(p.get(p.errno, 'I'), 35)
        self.assertEqual(call('recv', a, RIGHT, 3), 0)
        self.assertEqual(t.wait[0], 'stream')
        self.assertEqual(call('write', b, vm.bytes(b'xyz'), 3), 3)
        p.loopback.resume(t, 0)
        self.assertEqual(t.resume_value, 3)
        self.assertEqual(bytes(vm.uc.mem_read(RIGHT, 3)), b'xyz')
        self.assertEqual(p.threads.ready.pop(), t)
        timeout = vm.bytes(struct.pack('<qi4x', 0, 100))
        self.assertEqual(call('setsockopt', a, 0xffff, 0x1006, timeout, 16), 0)
        call('read', a, RIGHT, 1)
        self.assertGreater(p.loopback.resume(t, 0), 0)
        p.loopback.resume(t, float('inf'))
        self.assertEqual(t.resume_value, (1 << 64)-1)
        self.assertEqual(p.get(t.errno, 'I'), 35)
        self.assertEqual(p.threads.ready.pop(), t)
        call('read', a, RIGHT, 1)
        self.assertEqual(call('close', a), 0)
        self.assertEqual(call('socket', 2, 1, 0), a)
        p.loopback.resume(t, 0)
        self.assertEqual(p.get(t.errno, 'I'), 9)
        self.assertEqual(call('send', b, LEFT, 1, 0), -1)
        self.assertEqual(p.get(t.errno, 'I'), 32)
        self.assertEqual(call('recv', b, LEFT, 1, 0), 0)

    def test_standard_input_shares_offset_and_one_byte_of_pushback(self):
        vm, p, call = self.vm, self.proc, self.invoke
        p.stdin, p.stderr = LEFT+64, LEFT+128
        p.feed_stdin(b'abcdef\n')
        self.assertEqual(call('getc', p.stdin), ord('a'))
        self.assertEqual(call('ungetc', ord('z'), p.stdin), ord('z'))
        self.assertEqual(call('ungetc', ord('y'), p.stdin), -1)
        self.assertEqual(call('ftell', p.stdin), 0)
        self.assertEqual(call('fread', RIGHT, 1, 2, p.stdin), 2)
        self.assertEqual(vm.uc.mem_read(RIGHT, 2), b'zb')
        self.assertEqual(call('read', 0, RIGHT, 2), 2)
        self.assertEqual(vm.uc.mem_read(RIGHT, 2), b'cd')
        self.assertEqual(vm.syscall(3, 0, RIGHT, 2, 0), (2, 0))
        self.assertEqual(vm.uc.mem_read(RIGHT, 2), b'ef')
        self.assertEqual(call('fgetc', p.stdin), 10)
        self.assertEqual(call('fgetc', p.stdin), -1)
        self.assertEqual(call('feof', p.stdin), 1)
        self.assertEqual(call('ungetc', -1, p.stdin), -1)
        self.assertEqual(call('ungetc', 10, p.stdin), 10)
        self.assertEqual(call('feof', p.stdin), 0)
        self.assertEqual(call('rewind', p.stdin), 0)
        self.assertEqual(call('getc', p.stdin), ord('a'))

    def test_guest_console_lines_on_demand_and_shared_position(self):
        import runner
        import io
        vm, p, call = self.vm, self.proc, self.invoke
        p.stdin, p.stderr = LEFT+64, LEFT+128
        src = io.BytesIO(b'A\xc3\xa9\r\nnext\nend')
        stream = runner.LineInput(src, float('inf'))
        p.set_stdin(stream)
        self.assertEqual(call('read', 0, RIGHT, 0), 0)
        self.assertEqual(src.tell(), 0)
        self.assertEqual(call('getc', p.stdin), ord('A'))
        self.assertEqual(src.tell(), 5)
        self.assertEqual(call('ungetc', ord('x'), p.stdin), ord('x'))
        self.assertEqual(call('read', 0, RIGHT, 9), 4)
        self.assertEqual(vm.uc.mem_read(RIGHT, 4), b'x\xc3\xa9\n')
        self.assertEqual(call('ftell', p.stdin), 4)
        self.assertEqual(call('fseek', p.stdin, 0, 0), -1)
        self.assertEqual(vm.syscall(3, 0, RIGHT, 8, 0), (5, 0))
        self.assertEqual(vm.uc.mem_read(RIGHT, 5), b'next\n')
        self.assertEqual((stream.lines, src.tell()), (2, 10))
        self.assertEqual(call('fread', RIGHT, 1, 3, p.stdin), 3)
        self.assertEqual(vm.uc.mem_read(RIGHT, 3), b'end')
        self.assertEqual((stream.lines, stream.delivered), (3, 12))
        self.assertEqual(call('fgetc', p.stdin), -1)
        self.assertEqual(call('feof', p.stdin), 1)
        stream.close()
        self.assertFalse(src.closed)

    def test_darwin_locked_stream_refill_positions_and_partial_lines(self):
        vm, p, call = self.vm, self.proc, self.invoke
        cookie = p.stdin = LEFT+64
        p.stderr, vm.stdout_file = LEFT+256, LEFT+448
        p.feed_stdin(b'ab\nend')
        p.threads.current.ident = 1
        p.threads.current.wait = ()
        p.threads.threads = {1: p.threads.current, 2: SimpleNamespace(ident=2, wait=())}
        p.threads.ready = []
        with self.assertRaisesRegex(ValueError, 'invalid guest FILE'):
            call('flockfile', 0)
        self.assertEqual(call('flockfile', cookie), 0)
        self.assertEqual(call('ftrylockfile', cookie), 0)
        self.assertEqual(call('fclose', cookie), -1)
        p.threads.current = p.threads.threads[2]
        self.assertEqual(call('ftrylockfile', cookie), 1)
        with self.assertRaisesRegex(ValueError, 'not owned'):
            call('funlockfile', cookie)
        p.threads.current.wait = ('file_lock', cookie)
        p.threads.current = p.threads.threads[1]
        self.assertEqual(call('funlockfile', cookie), 0)
        self.assertEqual(p.file_locks[cookie], (1, 1))
        vm.uc.mem_write(cookie+8, b'\xff'*4)
        self.assertEqual(call('__srget', cookie), ord('a'))
        self.assertEqual(vm.uc.mem_read(cookie+8, 4), bytes(4))
        self.assertEqual(call('ungetc', ord('x'), cookie), ord('x'))
        self.assertEqual(call('fgetpos', cookie, RIGHT+64), 0)
        self.assertEqual(call('fgets', RIGHT, 1, cookie), RIGHT)
        self.assertEqual(vm.uc.mem_read(RIGHT, 1), b'\0')
        self.assertEqual(call('fgets', RIGHT, 8, cookie), RIGHT)
        self.assertEqual(vm.uc.mem_read(RIGHT, 4), b'xb\n\0')
        self.assertEqual(call('funlockfile', cookie), 0)
        p.threads.current, = p.threads.ready
        self.assertEqual(p.file_locks[cookie], (2, 1))
        self.assertEqual(call('fgets', RIGHT, 8, cookie), RIGHT)
        self.assertEqual(vm.uc.mem_read(RIGHT, 4), b'end\0')
        self.assertEqual(call('feof', cookie), 1)
        self.assertEqual(call('fgets', RIGHT, 8, cookie), 0)
        self.assertEqual(call('fsetpos', cookie, RIGHT+64), 0)
        self.assertEqual(call('feof', cookie), 0)
        self.assertEqual(call('fgetc', cookie), ord('a'))
        self.assertEqual(call('funlockfile', cookie), 0)
        self.assertFalse(p.file_locks)

    def test_console_fgets_preserves_line_boundaries_and_does_not_seek(self):
        import io
        import runner
        vm, p, call = self.vm, self.proc, self.invoke
        p.stdin, p.stderr = LEFT+64, LEFT+256
        p.set_stdin(runner.LineInput(io.BytesIO(b'abc\r\nxyz\n'), float('inf')))
        self.assertEqual(call('fgetpos', p.stdin, RIGHT+32), -1)
        for raw, size in [(b'ab\0', 3), (b'c\n\0', 8), (b'xyz\n\0', 8)]:
            self.assertEqual(call('fgets', RIGHT, size, p.stdin), RIGHT)
            self.assertEqual(vm.uc.mem_read(RIGHT, len(raw)), raw)
        self.assertEqual(call('fgets', RIGHT, 8, p.stdin), 0)

    def test_guest_fread_collects_multiple_lines(self):
        import io
        import runner
        vm, p, call = self.vm, self.proc, self.invoke
        p.stdin, p.stderr = LEFT+64, LEFT+128
        src = io.BytesIO(b'ab\r\ncd\nef')
        stream = runner.LineInput(src, float('inf'), owned=True)
        p.set_stdin(stream)
        self.assertEqual(call('fread', RIGHT, 2, 3, p.stdin), 3)
        self.assertEqual(vm.uc.mem_read(RIGHT, 6), b'ab\ncd\n')
        self.assertEqual(call('feof', p.stdin), 0)
        self.assertEqual(call('fread', RIGHT, 1, 4, p.stdin), 2)
        self.assertEqual(vm.uc.mem_read(RIGHT, 2), b'ef')
        self.assertEqual(call('feof', p.stdin), 1)
        stream.close()
        self.assertTrue(src.closed)

    def test_guest_console_idle_timeout(self):
        import os
        import runner
        import time
        read_fd, write_fd = os.pipe()
        with open(write_fd, 'wb'), open(read_fd, 'rb') as source:
            stream = runner.LineInput(source, time.monotonic()+0.05, owned=True)
            try:
                with self.assertRaisesRegex(RuntimeError, 'execution timeout'):
                    stream.read(1)
                stream.close()
                self.assertFalse(source.closed)
            finally:
                os.write(write_fd, b'\n')

    def test_guest_console_line_errors_and_limits(self):
        import runner
        import io
        for raw, message in ((b'\xff', 'UTF-8'), (b'12345', 'exceeds')):
            stream = runner.LineInput(io.BytesIO(raw), float('inf'))
            stream.limit = 4
            with self.assertRaisesRegex(ValueError, message):
                stream.read(1)
        stream = runner.LineInput(io.BytesIO(b'ab\ncd\n'), float('inf'))
        stream.limit = 5
        self.assertEqual(stream.read(3), b'ab\n')
        with self.assertRaisesRegex(ValueError, 'exceeds'):
            stream.read(3)
        stream = runner.LineInput(io.BytesIO(b'a'), 0)
        with self.assertRaisesRegex(RuntimeError, 'execution timeout'):
            stream.read(1)
        self.assertEqual(stream.source.tell(), 0)
        parser = runner.parser()
        from contextlib import redirect_stderr
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            parser.parse_args(['run', '--stdin-file', 'file', '--stdin-lines', 'app'])

    def test_guest_console_byte_and_wide_output(self):
        vm, p, call = self.vm, self.proc, self.invoke
        vm.stdout_file, vm.stdout = LEFT+64, bytearray()
        self.assertEqual(call('putc', 321, vm.stdout_file), 65)
        self.assertEqual(call('fputwc', 0x4e2d, vm.stdout_file), 0x4e2d)
        self.assertEqual(call('fputwc', 0xd800, vm.stdout_file), 0xffffffff)
        self.assertEqual(p.get(p.errno, 'I'), 92)
        self.assertEqual(vm.stdout, 'A\u4e2d'.encode())

    def test_guest_pipe_poll_close_and_eof(self):
        p, vm, call = self.proc, self.vm, self.invoke
        p.threads.threads = {1: SimpleNamespace(wait=())}
        self.assertEqual(call('pipe', LEFT), 0)
        reader, writer = struct.unpack('<ii', vm.uc.mem_read(LEFT, 8))
        def poll(fd):
            vm.uc.mem_write(LEFT, struct.pack('<iHH', fd, 5, 0xffff))
            result = call('poll', LEFT, 1, 0)
            flags = struct.unpack('<H', vm.uc.mem_read(LEFT+6, 2))[0]
            self.assertEqual(result, int(bool(flags)))
            return flags
        self.assertEqual((poll(reader), poll(writer)), (0, 4))
        self.assertEqual(call('write', writer, vm.bytes(b'abc'), 3), 3)
        self.assertEqual(poll(reader), 1)
        self.assertEqual(call('read', reader, RIGHT, 2), 2)
        self.assertEqual(bytes(vm.uc.mem_read(RIGHT, 2)), b'ab')
        self.assertEqual(call('close', writer), 0)
        self.assertEqual((poll(reader), poll(writer)), (17, 32))
        self.assertEqual(call('read', reader, RIGHT, 2), 1)
        self.assertEqual(call('read', reader, RIGHT, 2), 0)
        self.assertEqual(call('close', reader), 0)

    def test_getcwd_allocation_is_owned_by_the_guest(self):
        vm, system, call = self.vm, self.proc, self.invoke
        raw = system.cwd.encode() + bytes(1)
        for length in (0, len(raw), 1024):
            p = call('getcwd', 0, length)
            self.assertEqual(vm.uc.mem_read(p, len(raw)), raw)
            self.assertEqual(vm.sizes[p], length or len(raw))
            self.assertEqual(call('free', p), 0)
            self.assertNotIn(p, system.live)
        self.assertEqual(call('getcwd', 0, len(raw)-1), 0)
        self.assertEqual(system.get(system.errno, 'I'), 34)
        self.assertEqual(call('getcwd', LEFT, 0), 0)
        self.assertEqual(system.get(system.errno, 'I'), 22)
        self.assertEqual(call('getcwd', LEFT, len(raw)), LEFT)
        self.assertEqual(vm.uc.mem_read(LEFT, len(raw)), raw)

    def test_virtual_open_write_and_read_only_mounts(self):
        vm, system, call = self.vm, self.proc, self.invoke
        put = lambda s: vm.bytes(s.encode()+bytes(1))
        p, q = put('/tmp/pixels.bin'), put('/tmp/moved.bin')
        for path in ('worker', '/tmp/missing/file', '/tmp/../host.bin', '/Applications/other'):
            self.assertEqual(call('open', put(path), 0x601), -1)
        self.assertEqual(call('open', p, 2), -1)
        writer = call('open', p, 0x1000601)
        self.assertEqual(call('fcntl', writer, 1), 1)
        self.assertEqual(call('fcntl', writer, 3), 1)
        self.assertEqual(call('read', writer, LEFT, 1), -1)
        self.assertEqual(call('pread', writer, LEFT, 1, 0), -1)
        self.assertEqual(call('open', p, 0xa01), -1)
        self.assertEqual(system.get(system.errno, 'I'), 17)
        self.assertEqual(call('write', writer, put('abcd'), 4), 4)
        reader = call('open', p, 0)
        self.assertEqual(call('write', reader, put('f'), 1), -1)
        self.assertEqual(call('lseek', writer, 6, 0), 6)
        self.assertEqual(call('write', writer, put('xy'), 2), 2)
        self.assertEqual(call('fsync', writer), 0)
        self.assertEqual(call('fstat', reader, LEFT), 0)
        self.assertEqual(system.get(LEFT+96), 8)
        self.assertEqual(call('rename', p, q), 0)
        self.assertEqual(call('read', reader, RIGHT, 12), 8)
        self.assertEqual(bytes(vm.uc.mem_read(RIGHT, 8)), b'abcd\0\0xy')
        self.assertEqual(call('ftruncate', writer, 2), 0)
        self.assertEqual(call('lseek', writer, 16 << 20, 0), 16 << 20)
        self.assertEqual(call('write', writer, LEFT, 1), -1)
        self.assertEqual(system.get(system.errno, 'I'), 27)
        self.assertEqual(call('ftruncate', writer, (16 << 20)+1), -1)
        self.assertEqual(call('unlink', q), 0)
        self.assertEqual(call('pread', reader, RIGHT, 12, 0), 2)
        for fd in (reader, writer):
            self.assertEqual(call('close', fd), 0)
        self.assertNotIn('/tmp/pixels.bin', system.files)
        self.assertNotIn('/tmp/moved.bin', system.files)

    def test_link_preserves_inode_across_atomic_save_and_unlink(self):
        from runner import guest_writer_open
        vm, fs, call = self.vm, self.proc, self.invoke
        put = lambda s: vm.bytes(s.encode()+bytes(1))
        self.assertIn('link', fs.functions)
        src, bak, new = map(put, ('/tmp/save', '/tmp/backup', '/tmp/temp'))
        old = call('open', src, 0x202)
        self.assertEqual(call('write', old, put('abc'), 3), 3)
        self.assertEqual(call('fstat', old, LEFT), 0)
        inode = fs.get(LEFT+8)
        self.assertEqual(call('link', src, bak), 0)
        self.assertTrue(guest_writer_open(fs, '/tmp/backup'))
        self.assertEqual(call('rename', bak, src), 0)  # Two names of one file.
        self.assertEqual(call('chmod', bak, 0o600), 0)
        for name in (src, bak):
            self.assertEqual(call('stat', name, RIGHT), 0)
            self.assertEqual(fs.get(RIGHT+4, 'H'), 0o100600)
            self.assertEqual(fs.get(RIGHT+6, 'H'), 2)
            self.assertEqual(fs.get(RIGHT+8), inode)
        self.assertEqual(call('write', old, put('d'), 1), 1)
        self.assertEqual(fs.files['/tmp/backup'], b'abcd')
        current = call('open', new, 0x202)
        self.assertEqual(call('write', current, put('new'), 3), 3)
        self.assertEqual(call('rename', new, src), 0)
        self.assertEqual(fs.files['/tmp/save'], b'new')
        self.assertEqual(call('stat', src, RIGHT), 0)
        self.assertNotEqual(fs.get(RIGHT+8), inode)
        self.assertEqual(call('stat', bak, RIGHT), 0)
        self.assertEqual(fs.get(RIGHT+6, 'H'), 1)
        self.assertEqual(fs.get(RIGHT+8), inode)
        self.assertEqual(call('unlink', bak), 0)
        self.assertEqual(call('fstat', old, LEFT), 0)
        self.assertEqual(fs.get(LEFT+6, 'H'), 0)
        self.assertEqual(fs.get(LEFT+8), inode)
        self.assertEqual(call('pread', old, RIGHT, 4, 0), 4)
        self.assertEqual(bytes(vm.uc.mem_read(RIGHT, 4)), b'abcd')
        self.assertEqual(fs.hard_links, 1)
        for fd in (current, old):
            self.assertEqual(call('close', fd), 0)

    def test_link_only_in_virtual_writable_namespace(self):
        fs, call = self.proc, self.invoke
        put = lambda s: self.vm.bytes(s.encode()+bytes(1))
        fs.files.update({'/tmp/a': b'same', '/tmp/b': b'same'})
        fs.readonly['/tmp/input'] = object()
        for src, dst, error in (
                ('/tmp/a', '/tmp/b', 17), ('/tmp/a', '/tmp/a', 17),
                ('/tmp/a', '/tmp/input', 17), ('/tmp/input', '/tmp/c', 13),
                ('/tmp', '/tmp/c', 1), ('/tmp/not-found', '/tmp/c', 2),
                ('/tmp/a', '/tmp/no/parent', 2), ('/tmp/a', '/tmp/../outside', 13)):
            self.assertEqual(call('link', put(src), put(dst)), -1)
            self.assertEqual(fs.get(fs.errno, 'I'), error)
        self.assertEqual(fs.hard_links, 0)
        self.assertEqual(call('link', put('/tmp/a'), put('/tmp/c')), 0)
        self.assertIs(fs.files['/tmp/a'], fs.files['/tmp/c'])
        self.assertIsNot(fs.files['/tmp/a'], fs.files['/tmp/b'])
        self.assertEqual(call('unlink', put('/tmp/a')), 0)
        self.assertEqual(fs.files['/tmp/c'], b'same')

    def test_chmod_tracks_guest_file_lifetime_without_host_changes(self):
        vm, system, call = self.vm, self.proc, self.invoke
        import tempfile
        from pathlib import Path
        put = lambda s: vm.bytes(s.encode()+bytes(1))
        p, q = put('/tmp/first'), put('/tmp/second')
        fd = call('open', p, 0x202)
        self.assertGreaterEqual(fd, 3)
        self.assertEqual(call('chmod', p, 0o444), 0)
        self.assertEqual(call('access', p, 2), -1)
        self.assertEqual(call('access', p, 4), 0)
        self.assertEqual(call('open', p, 1), -1)
        self.assertEqual(call('write', fd, put('ok'), 2), 2)
        self.assertEqual(call('rename', p, q), 0)
        self.assertEqual(call('stat', q, RIGHT), 0)
        self.assertEqual(system.get(RIGHT+4, 'H'), 0o100444)
        self.assertEqual(call('chmod', q, 0o600), 0)
        self.assertEqual(call('fstat', fd, RIGHT), 0)
        self.assertEqual(system.get(RIGHT+4, 'H'), 0o100600)
        self.assertEqual(call('unlink', q), 0)
        self.assertEqual(call('chmod', q, 0o600), -1)
        self.assertEqual(system.get(system.errno, 'I'), 2)
        replacement = call('open', q, 0x202)
        self.assertEqual(call('fstat', replacement, RIGHT), 0)
        self.assertEqual(system.get(RIGHT+4, 'H'), 0o100644)
        self.assertEqual(call('fstat', fd, RIGHT), 0)
        self.assertEqual(system.get(RIGHT+4, 'H'), 0o100600)
        for f in (fd, replacement):
            self.assertEqual(call('close', f), 0)
        with tempfile.TemporaryDirectory() as folder:
            host = Path(folder)/'file'
            host.write_bytes(b'data')
            before = host.stat().st_mode
            system.readonly['/tmp/input'] = host
            self.assertEqual(call('chmod', put('/tmp/input'), 0), -1)
            self.assertEqual(system.get(system.errno, 'I'), 13)
            self.assertEqual(host.stat().st_mode, before)
        self.assertEqual(call('mkdir', p, 0o755), 0)
        self.assertEqual(call('chmod', p, 0o700), 0)
        self.assertEqual(call('stat', p, RIGHT), 0)
        self.assertEqual(system.get(RIGHT+4, 'H'), 0o40700)
        self.assertEqual(call('rmdir', p), 0)
        self.assertNotIn('/tmp/first', system.directory_modes)

    def test_virtual_stream_and_fd_share_data_append_and_offset(self):
        vm, system, call = self.vm, self.proc, self.invoke
        vm.stdout_file, system.stdin, system.stderr = 100, 101, 102
        put = lambda s: vm.bytes(s.encode()+bytes(1))
        p = put('/tmp/file')
        file = call('fopen', p, put('wb+'))
        self.assertEqual(call('fwrite', put('abc'), 1, 3, file), 3)
        fd = call('fileno', file)
        self.assertEqual(call('lseek', fd, 0, 1), 3)
        other = call('open', p, 9)
        self.assertEqual(call('lseek', other, 0, 0), 0)
        self.assertEqual(call('write', other, put('d'), 1), 1)
        self.assertEqual(call('fread', RIGHT, 1, 1, file), 1)
        self.assertEqual(vm.uc.mem_read(RIGHT, 1), b'd')
        self.assertEqual(call('fclose', file), 0)
        self.assertNotIn(fd, system.fds)
        stream = call('fdopen', other, put('a'))
        self.assertTrue(stream)
        self.assertEqual(call('fwrite', put('e'), 1, 1, stream), 1)
        self.assertEqual(call('fclose', stream), 0)
        self.assertEqual(system.files['/tmp/file'], b'abcde')
        self.assertNotIn(other, system.fds)

    def test_bulk_file_and_directory_attrs_paginate_rewind_and_close(self):
        vm, system, call = self.vm, self.proc, self.invoke
        system.dirs.add('/tmp/folder')
        system.files['/tmp/data'] = bytearray(b'abc')
        put = lambda s: vm.bytes(s.encode()+bytes(1))
        fd = call('open', put('/tmp'), 0)
        self.assertGreaterEqual(fd, 3)
        def bulk(capacity):
            return call('getattrlistbulk', fd, LEFT, RIGHT, capacity, 0)
        system.put(LEFT, 'HH5I', 5, 0, 1, 0, 0, 0, 0)
        self.assertEqual(bulk(128), -1)
        self.assertEqual(system.get(system.errno, 'I'), 22)
        system.put(LEFT, 'HH5I', 5, 0, 0xa0040409, 0, 0, 2, 0)
        self.assertEqual(bulk(71), -1)
        self.assertEqual(system.get(system.errno, 'I'), 34)
        self.assertEqual(bulk(72), 1)
        self.assertEqual(struct.unpack('<9I', vm.uc.mem_read(RIGHT, 36)),
                         (72, 0x80040409, 0, 0, 2, 0, 40, 5, 1))
        self.assertEqual(system.get(RIGHT+56), 3)
        self.assertEqual(vm.text(RIGHT+64), 'data')
        self.assertEqual(bulk(128), 1)
        self.assertEqual(struct.unpack('<9I', vm.uc.mem_read(RIGHT, 36)),
                         (64, 0x80040409, 0, 0, 0, 0, 32, 7, 2))
        self.assertEqual(vm.text(RIGHT+56), 'folder')
        self.assertEqual(bulk(128), 0)
        self.assertEqual(call('lseek', fd, 0, 0), 0)
        self.assertEqual(bulk(136), 2)
        self.assertEqual(vm.text(RIGHT+72+56), 'folder')
        self.assertEqual(call('close', fd), 0)
        self.assertNotIn(fd, system.bulk_cursors)
        self.assertEqual(bulk(72), -1)
        self.assertEqual(system.get(system.errno, 'I'), 9)

    def test_directory_streams_and_temp_names(self):
        vm, system, call = self.vm, self.proc, self.invoke
        put = lambda s: vm.bytes(s.encode()+bytes(1))
        self.assertEqual(call('opendir', put('missing')), 0)
        self.assertEqual(call('opendir', put('worker')), 0)
        self.assertEqual(system.get(RIGHT+896, 'I'), 20)
        handle = call('opendir', put('.'))
        self.assertTrue(handle)
        fd = call('dirfd', handle)
        self.assertEqual(call('fstat', fd, LEFT), 0)
        self.assertEqual(system.get(LEFT+4, 'H') & 0o170000, 0o40000)
        self.assertEqual(call('fstatat', fd, put('worker'), LEFT, 0), 0)
        inode = system.get(LEFT+8)
        for expected in ('.', '..', 'worker'):
            ptr = call('readdir', handle)
            self.assertEqual(vm.text(ptr+21), expected)
        self.assertEqual(system.get(ptr), inode)
        self.assertEqual(system.get(ptr+20, 'B'), 8)
        self.assertEqual(call('readdir', handle), 0)
        self.assertEqual(call('rewinddir', handle), 0)
        self.assertEqual(call('readdir_r', handle, LEFT, RIGHT), 0)
        self.assertEqual(system.get(RIGHT), LEFT)
        self.assertEqual(vm.text(LEFT+21), '.')
        self.assertEqual(call('closedir', handle), 0)
        self.assertEqual(call('closedir', handle), -1)
        self.assertEqual(call('scandir', put('.'), RIGHT, 0, 0), 3)
        array = system.get(RIGHT)
        items = struct.unpack('<3Q', vm.uc.mem_read(array, 24))
        self.assertEqual([vm.text(p+21) for p in items], ['.', '..', 'worker'])
        for p in (*items, array):
            system._free(p)
        self.assertFalse(system.dir_fds or system.live)
        self.assertEqual(call('mkdtemp', put('/Applications/X-XXXXXX')), 0)
        ptr = put('/tmp/test-XXXXXX')
        self.assertEqual(call('mkdtemp', ptr), ptr)
        self.assertIn(vm.text(ptr), system.dirs)
        self.assertEqual(call('rmdir', ptr), 0)
        self.assertNotIn(vm.text(ptr), system.dirs)
        self.assertEqual(call('readlink', put('worker'), LEFT, 256), -1)
        self.assertEqual(system.get(RIGHT+896, 'I'), 22)

    def test_character_devices_and_streaming_digest(self):
        vm, call = self.vm, self.invoke
        for path in (b'/dev/urandom', b'/dev/zero', b'/dev/null'):
            fd = call('open', vm.bytes(path+b'\0'), 0x1000000)
            self.assertGreaterEqual(fd, 3)
            self.assertEqual(call('fstat', fd, RIGHT), 0)
            self.assertEqual(self.proc.get(RIGHT+4, 'H') & 0o170000, 0o20000)
            self.assertEqual(call('read', fd, LEFT, 13), 0 if path.endswith(b'null') else 13)
            if path.endswith(b'zero'):
                self.assertEqual(bytes(vm.uc.mem_read(LEFT, 13)), bytes(13))
            self.assertEqual(call('close', fd), 0)
        for algo in ('SHA1', 'SHA256', 'MD5'):
            key = 'CC_'+algo
            self.assertEqual(call(key+'_Init', LEFT), 1)
            for chunk in (b'first', b'second'):
                self.assertEqual(call(key+'_Update', LEFT, vm.bytes(chunk), len(chunk)), 1)
            self.assertEqual(call(key+'_Final', RIGHT, LEFT), 1)
            expected = hashlib.new(algo.lower(), b'firstsecond', usedforsecurity=False).digest()
            self.assertEqual(bytes(vm.uc.mem_read(RIGHT, len(expected))), expected)
            self.assertEqual(call(key+'_Final', RIGHT, LEFT), 0)

    def test_wide_strings_and_reentrant_tokenizers(self):
        vm, call = self.vm, self.invoke
        source = 'A\U0001f30d'.encode()
        src = vm.bytes(source+b'\0')
        self.assertEqual(call('mbstowcs', LEFT, src, 32), 2)
        self.assertEqual(vm.cstring(src), source)
        self.assertEqual(call('wcscpy', RIGHT, LEFT), RIGHT)
        self.assertEqual(call('wcsncmp', LEFT, RIGHT, 2), 0)
        self.assertEqual(call('wcschr', LEFT, 0), LEFT+8)
        self.assertEqual(call('wcsrchr', LEFT, 0x1f30d), LEFT+4)
        self.assertEqual(call('wcstombs', RIGHT+100, RIGHT, 32), len(source))
        self.assertEqual(vm.cstring(RIGHT+100), source)
        string, delimiter = vm.bytes(b',a,,bc\0'), vm.bytes(b',\0')
        self.assertEqual(vm.text(call('strtok_r', string, delimiter, RIGHT)), 'a')
        self.assertEqual(vm.text(call('strtok_r', 0, delimiter, RIGHT)), 'bc')
        self.assertEqual(call('strtok_r', 0, delimiter, RIGHT), 0)
        self.assertEqual(call('div', -9, 4), 0xfffffffffffffffe)

    def test_fixed_recommit_only_in_private_data(self):
        vm, system, call = self.vm, self.proc, self.invoke
        page = 16384
        start = call('mmap', 0, page*3, 3, 0x1002, -1)
        vm.uc.mem_write(start, b'x'*(page*3))
        mid = start+page
        live = system.map_live
        system.borrowed[mid+8] = 8
        self.assertEqual(call('mmap', mid, page, 0, 0x1012, -1), -1)
        system.borrowed.clear()
        for addr, prot in ((LEFT, 3), (mid+1, 3), (mid, 7), (start+3*page, 3)):
            self.assertEqual(call('mmap', addr, page, prot, 0x1012, -1), -1)
        self.assertEqual(call('mmap', mid, page, 0, 0x1012, -1), mid)
        self.assertEqual(call('mmap', mid, page, 3, 0x1012, -1), mid)
        self.assertEqual(system.map_live, live)
        self.assertEqual(vm.uc.mem_read(mid-1, page+2), b'x'+bytes(page)+b'x')
        self.assertEqual(call('munmap', mid, page), 0)
        self.assertEqual(system.anonymous_maps, {start, start+2*page})
        self.assertEqual(call('mmap', mid, page, 3, 0x1012, -1), -1)
        system.guest_jit = True
        self.assertEqual(call('mmap', 0, page, 7, 0x1802, -1), mid)
        self.assertEqual(call('mmap', mid, page, 3, 0x1012, -1), -1)

    def test_darwin_time_pre_epoch_and_windows_cutoff(self):
        vm, call = self.vm, self.invoke
        for seconds, date in ((-1, (31, 11, 69)), (-2208988800, (1, 0, 0)), (32503680000, (1, 0, 1100))):
            self.proc.put(LEFT, 'q', seconds)
            self.assertEqual(call('gmtime_r', LEFT, RIGHT), RIGHT)
            self.assertEqual(struct.unpack('<3i', vm.uc.mem_read(RIGHT+12, 12)), date)
            self.assertEqual(call('localtime_r', LEFT, RIGHT), RIGHT)
            self.assertEqual(call('mktime', RIGHT), seconds)
        self.proc.put(LEFT, 'q', 2**63-1)
        self.assertEqual(call('gmtime_r', LEFT, RIGHT), 0)
        self.assertEqual(self.proc.get(self.proc.errno, 'I'), 84)

    def test_mktime_normalizes_date_and_returns_local_zone_in_place(self):
        self.proc.put(LEFT, '9i4xqQ', 0, 0, 12, 0, 12, 124, 0, 0, -1, 123456, 0)
        stamp = self.invoke('mktime', LEFT)
        self.assertGreater(stamp, 0)
        self.assertEqual(struct.unpack('<8i', self.vm.uc.mem_read(LEFT, 32)), (0, 0, 12, 31, 11, 124, 2, 365))
        self.assertNotEqual(self.proc.get(LEFT+48, 'Q'), 0)
        self.proc.put(RIGHT, 'q', stamp)
        self.assertEqual(self.invoke('localtime_r', RIGHT, RIGHT), RIGHT)
        self.assertEqual(self.vm.uc.mem_read(LEFT, 56), self.vm.uc.mem_read(RIGHT, 56))

    def test_combined_gc_range_excludes_holes_and_executable_pages(self):
        call, page = self.invoke, 16384
        a, b, c = [call('mmap', 0, page, 3, 0x1002, -1) for _ in range(3)]
        self.assertEqual(c, a + 2*page)
        self.vm.uc.mem_write(b, b'sentinel')
        self.assertEqual(call('mmap', a, page*3, 0, 0x1012, -1), a)
        self.assertEqual(call('mprotect', a, page*3, 3), 0)
        self.assertEqual(self.vm.uc.mem_read(b, 8), bytes(8))
        self.assertEqual(call('munmap', b, page), 0)
        self.assertEqual(call('mmap', a, page*3, 3, 0x1012, -1), -1)
        self.proc.guest_jit = True
        self.assertEqual(call('mmap', 0, page, 7, 0x1802, -1), b)
        self.assertEqual(call('mmap', a, page*3, 3, 0x1012, -1), -1)
        self.assertEqual(call('mprotect', a, page*3, 3), -1)

    def test_scan_short_hex_usage_and_cpu_count(self):
        from posix_abi import _scan_integers
        system, vm = self.proc, self.vm
        vm.uc.mem_write(RIGHT, b'x'*256)
        system.put(LEFT, '4Q', RIGHT+1, RIGHT+5, RIGHT+7, RIGHT+8)
        self.assertEqual(_scan_integers(system, b'1234-cafe-ff83', b'%8x-%4hx-%2hhx%2hhx', LEFT), 4)
        self.assertEqual(vm.uc.mem_read(RIGHT, 10), b'x'+struct.pack('<IHBB', 0x1234, 0xcafe, 255, 131)+b'x')
        self.assertEqual(self.invoke('getrusage', -1, RIGHT+1), 0)
        self.assertEqual(vm.uc.mem_read(RIGHT, 146), b'x'+bytes(144)+b'x')
        self.assertEqual(self.invoke('getrusage', 0, RIGHT+1), 0)
        self.assertLess(system.get(RIGHT+9, 'I'), 1_000_000)
        self.assertEqual(self.invoke('getrusage', 1, RIGHT+1), -1)
        vm.heap_limit = 2 << 20
        self.assertEqual(self.invoke('sysconf', 58), 1)
        system.guest_cpus = 2
        self.assertEqual(self.invoke('sysconf', 57), 2)
        system.put(LEFT, 'Q', 4)
        key = vm.bytes(b'hw.perflevel0.logicalcpu\0')
        self.assertEqual(self.invoke('sysctlbyname', key, RIGHT, LEFT), 0)
        self.assertEqual(system.get(RIGHT, 'I'), 2)

    def test_weak_references_clear_on_last_release(self):
        vm, call = self.vm, self.invoke
        vm.objc = obj = ObjCRegistry(vm)
        first, second = (obj.alloc_instance(obj.cls('NSObject')) for _ in range(2))
        self.assertEqual(call('objc_storeWeak', RIGHT, first), first)
        call('objc_copyWeak', RIGHT+8, RIGHT)
        call('objc_moveWeak', RIGHT+16, RIGHT+8)
        self.assertEqual(call('objc_loadWeakRetained', RIGHT+8), 0)
        call('objc_storeWeak', RIGHT, second)
        obj.drop_refs(first)
        self.assertEqual(self.proc.get(RIGHT+16), 0)
        self.assertEqual(self.proc.get(RIGHT), second)
        call('objc_destroyWeak', RIGHT)
        self.assertFalse(obj.weak_slots or obj.weak_targets)

    def test_dynamic_objc_classes_and_static_defaults(self):
        vm = self.vm
        obj = vm.objc = ObjCRegistry(vm)
        obj.registered = True
        base = obj.cls('NSObject')
        cls = obj.allocate_pair(base, 'ExampleWorker', 0)
        self.assertTrue(cls)
        self.assertEqual(obj.cls('ExampleWorker'), 0)
        self.assertEqual(obj.allocate_pair(base, 'ExampleWorker', 0), 0)
        sel = obj.sel('start:')
        self.assertFalse(obj.add_method(cls, sel, RIGHT, 'v@:@'))
        self.assertTrue(obj.add_method(cls, sel, LEFT, 'v@:@'))
        self.assertFalse(obj.add_method(cls, sel, LEFT+4, 'v@:@'))
        obj.register_pair(cls)
        inst = obj.alloc_instance(cls)
        self.assertEqual(obj.resolve(inst, sel), LEFT)
        sel = obj.sel('stop')
        self.assertEqual(obj.resolve(inst, sel), 0)
        self.assertTrue(obj.add_method(cls, sel, LEFT+4, 'v@:'))
        self.assertEqual(obj.resolve(inst, sel), LEFT+4)
        key = vm.alloc(8)
        vm.objects[key] = ['NSString', 'debug', 1]
        vm.image.sections = {('DATA', '__objc_dictobj'): (LEFT, 40), ('DATA', '__objc_intobj'): (RIGHT, 24)}
        self.proc.put(RIGHT, '3Q', 0, vm.bytes(b'i\0'), 1)
        self.proc.put(LEFT, '7Q', 0, 1, 1, LEFT+40, LEFT+48, key, RIGHT)
        self.proc._constant_objects()
        fs = Foundation.__new__(Foundation)
        fs.vm, fs.registered_defaults, fs.defaults = vm, {}, 0
        p = fs.message(obj.cls('NSUserDefaults'), 'standardUserDefaults')
        self.assertEqual(fs.message(p, 'registerDefaults:', LEFT), 0)
        self.assertEqual(fs.message(p, 'boolForKey:', key), 1)
        fs.message(p, 'setBool:forKey:', 0, key)
        self.assertEqual(fs.message(p, 'boolForKey:', key), 0)
        fs.message(p, 'removeObjectForKey:', key)
        self.assertEqual(fs.message(p, 'boolForKey:', key), 1)

    def test_unaligned_shared_view_preserves_neighbors_and_permissions(self):
        vm, system, call = self.vm, self.proc, self.invoke
        base = call('mmap', 0, 16384, 3, 0x1002, -1)
        ptr = base+64
        vm.uc.mem_write(ptr-1, b'[ABCD]')
        api = MetalABI.__new__(MetalABI)
        api.vm, api.page_size = vm, 1024
        api.buffers, api.placements, api.devices = {}, {}, {9: 1}
        api.shadow_buffers, api.shadow_count, api.shadow_upload, api.shadow_download = set(), 0, 0, 0
        api.buffer_bytes = 1024
        native = ct.create_string_buffer(1024)
        vm.metal = SimpleNamespace(checked=lambda p: p, destroy=lambda h: None)
        vm.ref = lambda p, delta: p
        api.lib = SimpleNamespace(rm_contents=lambda h: ct.addressof(native))
        def allocate(dev, size, options, source):
            api.buffers[9] = dict(size=1024, handle=7)
            vm.objects[9] = ['MTLBuffer', dict(length=size, storageMode=0), 1]
            return 9
        api._buffer = allocate
        self.assertEqual(api._borrow(1, ptr, 4, 0, 0), 9)
        self.assertEqual(api._contents(9), ptr)
        self.assertEqual(api._borrow(1, ptr, 4, 0, 0), 0)
        self.assertEqual(call('munmap', base, 16384), -1)
        api.sync_shadows({9}, True)
        self.assertEqual(native.raw[:4], b'ABCD')
        native[1] = b'Z'
        api.sync_shadows({8}, False)
        self.assertEqual(vm.uc.mem_read(ptr-1, 6), b'[ABCD]')
        api.sync_shadows({9}, False)
        self.assertEqual(vm.uc.mem_read(ptr-1, 6), b'[AZCD]')
        self.assertEqual((api.shadow_count, api.shadow_upload, api.shadow_download), (1, 4, 4))
        api.release_buffer(9)
        self.assertFalse(api.shadow_buffers or system.borrowed)
        self.assertEqual(call('munmap', base, 16384), 0)


class GraphicsTests(unittest.TestCase):
    def setUp(self):
        from encoder_abi import EncoderABI
        from pipeline_abi import PipelineABI
        self.vm = vm = SchedulerGuest()
        vm.objc = SimpleNamespace(owned_arrays={})
        vm.metal_labels = {}
        vm.obj = lambda kind, value=None: self.make(kind, value)
        vm.handle = lambda p, kind: vm.objects[p][1] if vm.objects[p][0] == kind else self.fail(kind)
        def ref(p, delta):
            if p:
                vm.objects[p][2] += delta
                if not vm.objects[p][2]:
                    self.pipe.release(p)
                    for child in vm.objc.owned_arrays.pop(p, ()):
                        ref(child, -1)
                    del vm.objects[p]
            return p
        vm.ref = ref
        self.counter = 1000
        self.enc = EncoderABI(vm)
        self.pipe = PipelineABI(vm)

    def make(self, kind, value):
        self.counter += 1
        self.vm.objects[self.counter] = [kind, value, 1]
        return self.counter

    def test_unobserved_color_slots_are_lazy_and_copies_remain_independent(self):
        from encoder_abi import PASS, COLOR
        m, vm = self.enc.send, self.vm
        desc = self.enc._pass(self.make(PASS, None))
        colors = m(desc, 'colorAttachments', ())
        mark = self.counter
        m(colors, 'setObject:atIndexedSubscript:', (0, 7))
        self.assertEqual(self.counter, mark)
        self.assertFalse(vm.objc.owned_arrays[colors])
        slot = m(colors, 'objectAtIndexedSubscript:', (6,))
        self.assertEqual(self.counter, mark+1)
        self.assertEqual(m(colors, 'objectAtIndexedSubscript:', (6,)), slot)
        vm.ref(slot, 1)
        tex = self.make('MTLTexture', {})
        m(slot, 'setTexture:', (tex,))
        m(colors, 'setObject:atIndexedSubscript:', (slot, 6))
        copy = m(colors, 'objectAtIndexedSubscript:', (6,))
        self.assertNotEqual(copy, slot)
        m(slot, 'setTexture:', (0,))
        self.assertEqual(vm.handle(copy, COLOR)['texture'], tex)
        self.assertEqual(vm.objects[tex][2], 2)
        vm.ref(desc, -1)
        self.assertNotIn(copy, vm.objects)
        self.assertEqual(vm.objects[tex][2], 1)
        self.assertEqual(vm.handle(slot, COLOR)['texture'], 0)
        vm.ref(slot, -1)

    def test_copied_attachments_keep_resources_until_replaced(self):
        from encoder_abi import PASS, COLOR
        m, vm = self.enc.send, self.vm
        desc, child = self.make(PASS, None), self.make(COLOR, None)
        m(desc, 'init', ())
        m(child, 'init', ())
        tex = self.make('MTLTexture', {})
        m(child, 'setTexture:', (tex,))
        colors = m(desc, 'colorAttachments', ())
        m(colors, 'setObject:atIndexedSubscript:', (child, 3))
        assigned = m(colors, 'objectAtIndexedSubscript:', (3,))
        self.assertNotEqual(assigned, child)
        m(child, 'setTexture:', (0,))
        self.assertEqual(vm.objects[tex][2], 2)
        self.assertEqual(vm.objects[assigned][1]['texture'], tex)
        m(colors, 'setObject:atIndexedSubscript:', (0, 3))
        self.assertNotIn(assigned, vm.objects)
        self.assertEqual(vm.objects[tex][2], 1)
        with self.assertRaises(ValueError):
            m(colors, 'setObject:atIndexedSubscript:', (child, 8))

    def test_parallel_render_pass_in_creation_order(self):
        from encoder_abi import PASS, CMD
        m, vm = self.enc.send, self.vm
        vm.obj = lambda kind, value=None, auto=False: self.make(kind, value)
        vm.objc.cls = lambda kind: kind
        vm.objc.alloc_instance = lambda kind: self.make(kind, None)
        dev = self.make('MTLDevice', 1)
        texture = self.make('MTLTexture', dict(usage=4, pixelFormat=80, device=dev, width=16,
                                               height=16, sampleCount=1))
        vm.metal_abi = SimpleNamespace(textures={texture: 101})
        desc = self.enc._pass(self.make(PASS, None))
        color = m(m(desc, 'colorAttachments', ()), 'objectAtIndexedSubscript:', (0,))
        m(color, 'setTexture:', (texture,))
        m(color, 'setStoreAction:', (4,))
        cmd = self.enc._command(dev)
        state = vm.handle(cmd, CMD)
        parent = m(cmd, 'parallelRenderCommandEncoderWithDescriptor:', (desc,))
        a, b = (m(parent, 'renderCommandEncoder', ()) for _ in range(2))
        self.assertEqual(m(a, 'device', ()), dev)
        self.assertEqual(m(parent, 'device', ()), dev)
        with self.assertRaisesRegex(ValueError, 'active'):
            m(cmd, 'computeCommandEncoder', ())
        with self.assertRaisesRegex(ValueError, 'parallel encoder'):
            m(b, 'setColorStoreAction:atIndex:', (0, 0))
        m(b, 'setCullMode:', (1,))
        m(b, 'endEncoding', ())
        with self.assertRaisesRegex(ValueError, 'no longer active'):
            m(b, 'endEncoding', ())
        with self.assertRaisesRegex(ValueError, 'children still active'):
            m(parent, 'endEncoding', ())
        m(a, 'setCullMode:', (2,))
        m(a, 'endEncoding', ())
        with self.assertRaisesRegex(ValueError, 'unresolved'):
            m(parent, 'endEncoding', ())
        self.assertEqual([r.op for r in state['records']], [3, 33])
        m(parent, 'setColorStoreAction:atIndex:', (1, 0))
        m(parent, 'endEncoding', ())
        self.assertEqual([r.op for r in state['records']], [3, 33, 35, 65, 35, 4])
        self.assertEqual([r.slot for r in state['records'] if r.op == 35], [2, 1])
        self.assertEqual(self.enc.max_parallel_children, 2)
        self.assertEqual(state['encoder'], 0)
        with self.assertRaisesRegex(ValueError, 'no longer active'):
            m(parent, 'renderCommandEncoder', ())
        m(color, 'setStoreAction:', (1,))
        parent = m(cmd, 'parallelRenderCommandEncoderWithDescriptor:', (desc,))
        m(parent, 'endEncoding', ())
        self.assertEqual([r.op for r in state['records']][-3:], [3, 33, 4])

    def test_deferred_store_and_pass_snapshot(self):
        from encoder_abi import PASS, COLOR
        m, vm = self.enc.send, self.vm
        vm.obj = lambda kind, value=None, auto=False: self.make(kind, value)
        vm.objc.cls = lambda kind: kind
        vm.objc.alloc_instance = lambda kind: self.make(kind, None)
        dev = self.make('MTLDevice', 1)
        def texture(samples):
            return self.make('MTLTexture', dict(usage=4, pixelFormat=80, device=dev, width=16,
                                                height=16, sampleCount=samples))
        source, dest = texture(4), texture(1)
        vm.metal_abi = SimpleNamespace(textures={source: 100, dest: 200})
        desc = self.enc._pass(self.make(PASS, None))
        colors = m(desc, 'colorAttachments', ())
        color = m(colors, 'objectAtIndexedSubscript:', (0,))
        for selector, arg in (('setTexture:', source), ('setResolveTexture:', dest), ('setStoreAction:', 4)):
            m(color, selector, (arg,))
        snapshot = m(desc, 'copy', ())
        m(color, 'setStoreAction:', (1,))
        m(color, 'setResolveTexture:', (0,))
        copied = m(m(snapshot, 'colorAttachments', ()), 'objectAtIndexedSubscript:', (0,))
        self.assertEqual(vm.handle(copied, COLOR)['storeAction'], 4)
        cmd = self.enc._command(dev)
        state = vm.objects[cmd][1]
        enc = self.enc._begin(cmd, state, snapshot)
        with self.assertRaisesRegex(ValueError, 'unresolved'):
            m(enc, 'endEncoding', ())
        with self.assertRaisesRegex(ValueError, 'invalid color'):
            m(enc, 'setColorStoreAction:atIndex:', (1, 8))
        m(enc, 'setColorStoreAction:atIndex:', (2, 0))
        m(enc, 'endEncoding', ())
        self.assertEqual([r.op for r in state['records']], [57, 3, 33, 4])
        self.assertEqual(state['records'][1].args[1], 2)
        self.assertIn(dest, state['targets'])
        self.assertEqual(vm.handle(copied, COLOR)['storeAction'], 4)

    def test_vertex_pulling_only_ignores_unreferenced_stride_on_mac_profile(self):
        from pipeline_abi import VERTEX
        vm, pipe = self.vm, self.pipe
        vm.extension = SimpleNamespace(experimental_family=0)
        vertex = self.make(VERTEX, {})
        state = dict(vertexDescriptor=vertex)
        entries = {'layouts': {0: dict(stride=28, stepFunction=1, stepRate=1)}}
        pipe._entries = lambda desc, name, kind: entries.get(name, {})
        self.assertEqual(pipe._graphics(state)[0].layouts[0][0], 28)
        vm.extension.experimental_family = 2002
        self.assertEqual(pipe._graphics(state)[0].layouts[0][0], 0)
        entries['attributes'] = {0: dict(format=30, offset=0, bufferIndex=0)}
        self.assertEqual(pipe._graphics(state)[0].layouts[0][0], 28)
        self.assertEqual(pipe.unused_layouts, 1)

    def test_vertex_copy_owns_sparse_attributes_independently(self):
        from pipeline_abi import VERTEX
        m = self.pipe.send
        for kind in (VERTEX, 'MTLStageInputOutputDescriptor'):
            for op in ('copy', 'copyWithZone:'):
                desc = self.make(kind, None)
                m(desc, 'init', ())
                items = m(desc, 'layouts', ())
                layout = m(items, 'objectAtIndexedSubscript:', (25,))
                m(layout, 'setStride:', (32,))
                attrs = m(desc, 'attributes', ())
                attr = m(attrs, 'objectAtIndexedSubscript:', (6,))
                m(attr, 'setBufferIndex:', (25,))
                clone = m(desc, op, (0,))
                array = m(clone, 'layouts', ())
                self.assertNotEqual(items, array)
                cloned = m(array, 'objectAtIndexedSubscript:', (25,))
                self.assertNotEqual(layout, cloned)
                self.assertEqual(m(cloned, 'stride', ()), 32)
                m(cloned, 'setStride:', (4,))
                self.assertEqual(m(layout, 'stride', ()), 32)
                copied = m(m(clone, 'attributes', ()), 'objectAtIndexedSubscript:', (6,))
                self.assertEqual(m(copied, 'bufferIndex', ()), 25)
                self.vm.ref(array, 1)
                self.vm.ref(clone, -1)
                self.assertNotIn(copied, self.vm.objects)
                self.assertEqual(m(cloned, 'stride', ()), 4)
                self.vm.ref(array, -1)
                self.assertNotIn(cloned, self.vm.objects)
                self.vm.ref(desc, -1)
                self.assertNotIn(attr, self.vm.objects)
                self.assertNotIn(layout, self.vm.objects)
                self.assertFalse(self.pipe._arrays)

    def test_pipeline_reset_and_vertex_descriptor(self):
        from pipeline_abi import PIPELINE
        m = self.pipe.send
        desc = self.make(PIPELINE, None)
        m(desc, 'init', ())
        colors = m(desc, 'colorAttachments', ())
        color = m(colors, 'objectAtIndexedSubscript:', (0,))
        m(color, 'setPixelFormat:', (80,))
        vertex = m(desc, 'vertexDescriptor', ())
        self.assertEqual(m(desc, 'vertexDescriptor', ()), vertex)
        m(desc, 'reset', ())
        self.assertEqual(m(color, 'pixelFormat', ()), 0)
        self.assertNotEqual(m(desc, 'vertexDescriptor', ()), vertex)

    def test_ten_bit_preview_converts_all_codes_and_alpha(self):
        words = [x | (512 << 10) | ((1023-x) << 20) | ((x % 4) << 30) for x in range(1024)]
        raw = struct.pack('<1024I', *words)
        for pixel in (90, 94):
            data = self.enc._packed_preview(raw, pixel)
            for x in range(1024):
                rgb = round(x*255/1023), 128, round((1023-x)*255/1023)
                color = rgb[::-1] if pixel == 90 else rgb
                self.assertEqual(data[4*x:4*x+4], bytes((*color, 85*(x % 4))))

    def test_fp16_preview_preserves_alpha_and_swaps_channels(self):
        raw = struct.pack('<8e', 1., .5, 0., 1., 2., -1., float('nan'), .5)
        self.assertEqual(self.enc._sdr_preview(raw), bytes((0, 188, 255, 255, 0, 0, 255, 128)))

    def test_opt_in_mac_profile_requires_backend_and_keeps_other_families_off(self):
        from unittest.mock import Mock
        vm = self.vm
        api = MetalABI.__new__(MetalABI)
        api.vm = vm
        lib = SimpleNamespace(rm_device_compute_limit=Mock(return_value=32768),
                              rm_texture_with_samples=Mock(), rm_supports_texture_sample_count=Mock(return_value=True))
        vm.metal = SimpleNamespace(lib=lib)
        vm.extension.experimental_family = 2002
        self.assertFalse(api.supports_family(1, 2002))
        lib.rm_device_mac_graphics = Mock(return_value=False)
        self.assertFalse(api.supports_family(1, 2002))
        lib.rm_device_mac_graphics.return_value = True
        self.assertTrue(api.supports_family(1, 2002))
        for other in (1001, 1004, 5001, 2003):
            self.assertFalse(api.supports_family(1, other))
        vm.extension.experimental_family = 0
        self.assertFalse(api.supports_family(1, 2002))


class MachTests(unittest.TestCase):
    def test_inline_and_pthread_access_share_slots(self):
        vm = SchedulerGuest()
        s = vm.scheduler
        vm.abi.get = lambda addr: struct.unpack('<Q', vm.uc.mem_read(addr, 8))[0]
        s.publish_tsd = True
        s.main.tsd = LEFT
        worker = s.start(CODE+256, 33)
        worker.tsd = RIGHT
        call = lambda name, a, b=0: s.call('pthread_'+name, a, b, 0, 0)
        self.assertEqual(call('key_create', LEFT+16), 0)
        key = vm.abi.get(LEFT+16)
        self.assertTrue(256 <= key < 768)
        self.assertEqual(call('setspecific', key, 77), 0)
        self.assertEqual(vm.abi.get(LEFT+key*8), 77)
        s.current = worker
        self.assertEqual(call('getspecific', key), 0)
        vm.abi.put(RIGHT+key*8, 'Q', 99)
        self.assertEqual(call('getspecific', key), 99)
        self.assertEqual(call('key_delete', key), 0)
        self.assertEqual(vm.abi.get(LEFT+key*8), 0)
        self.assertEqual(vm.abi.get(RIGHT+key*8), 0)

    def test_recursive_objc_monitor_and_waiter(self):
        vm = SchedulerGuest()
        s = vm.scheduler
        w = s.start(CODE+256, 1)
        s.ready.clear()
        def sync(op, p=LEFT):
            return s.call('objc_sync_'+op, p, 0, 0, 0)
        self.assertEqual(sync('enter', 0), 0)
        self.assertEqual(sync('enter'), 0)
        self.assertEqual(sync('enter'), 0)
        s.current = w
        self.assertEqual(sync('exit'), -1)
        sync('enter')
        self.assertTrue(w.wait)
        s.current = s.main
        self.assertEqual(sync('exit'), 0)
        self.assertTrue(w.wait)
        self.assertEqual(sync('exit'), 0)
        self.assertFalse(w.wait)
        self.assertIs(s.ready.popleft(), w)
        s.current = w
        self.assertEqual(sync('exit'), 0)
        self.assertNotIn(-LEFT, s.mutex)

    def test_suspension_snapshots_and_semaphores(self):
        vm = SchedulerGuest()
        s = vm.scheduler
        worker = s.start(CODE+256, 33)
        worker.context = vm.uc.context_save()
        worker.context.reg_write(X0, 42)
        self.assertEqual(s.call('thread_suspend', worker.ident, 0, 0, 0), 0)
        vm.uc.mem_write(RIGHT, struct.pack('<I', 68))
        self.assertEqual(s.call('thread_get_state', worker.ident, 6, LEFT, RIGHT), 0)
        self.assertEqual(vm.extension.get(LEFT), 42)
        self.assertEqual(s.call('thread_resume', worker.ident, 0, 0, 0), 0)
        self.assertEqual(s.call('thread_resume', worker.ident, 0, 0, 0), 5)
        self.assertEqual(s.call('semaphore_create', 0x101, RIGHT, 0, 1), 0)
        port = vm.extension.get(RIGHT, 'I')
        self.assertEqual(s.call('semaphore_wait', port, 0, 0, 0), 0)
        self.assertEqual(s.call('semaphore_timedwait', port, 0, 0, 0), 49)
        self.assertEqual(s.call('semaphore_signal', port, 0, 0, 0), 0)
        self.assertEqual(s.call('semaphore_destroy', 0x101, port, 0, 0), 0)
        self.assertEqual(s.call('semaphore_wait', port, 0, 0, 0), 4)


if __name__ == '__main__':
    unittest.main()
