"""Tests for local bundle discovery and import. No GUI, driver or third-party apps required."""
import base64
import io
import json
from pathlib import Path
import plistlib
import stat
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'tools'))
import app_launch as desk
from app_archive import extract_app
import portable_desktop as portable

ARM = struct.pack('<8I', 0xfeedfacf, 0x100000c, 0, 2, 0, 0, 0, 0)
INTEL = struct.pack('<8I', 0xfeedfacf, 0x1000007, 0, 2, 0, 0, 0, 0)


class Desktop(unittest.TestCase):
    def setUp(self):
        top = tempfile.TemporaryDirectory()
        self.addCleanup(top.cleanup)
        self.root = Path(top.name)
        self.base = 'Apps/Example.app/Contents/'
        self.binary = self.base+'MacOS/Example'
        self.plist = self.base+'Info.plist'
        self.entries = {self.binary: ARM, self.plist: plistlib.dumps(dict(CFBundleExecutable='Example'))}

    def write(self, items=None):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, 'w', zipfile.ZIP_DEFLATED) as z:
            for k, v in (items or self.entries).items():
                z.writestr(k, v)
        stream.seek(0)
        return stream

    def test_portable_inventory(self):
        for name in ('Congeal.exe', 'tools/app_launch.py', 'tools/blend_render.py', 'runtime/python/python.exe',
                     'runtime/reverse_molten.dll', 'target/guest-engine/vectors/unicorn.dll'):
            path = self.root/name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(name.encode())
        files = portable.inventory(self.root)
        record = self.root/portable.INVENTORY
        record.write_text(json.dumps(files))
        for sub in portable.WRITABLE:
            folder = self.root/sub
            folder.mkdir(parents=True, exist_ok=True)
            (folder/'user-data').write_bytes(b'local')
        portable.check_files(self.root)
        for change in ('missing', 'modified', 'extra', 'unknown path'):
            with self.subTest(change=change):
                target = self.root/'target/guest-engine/vectors/unicorn.dll'
                saved = target.read_bytes()
                extra = self.root/'other.dll'
                if change == 'missing':
                    target.unlink()
                elif change == 'modified':
                    target.write_bytes(b'drift')
                elif change == 'extra':
                    extra.write_bytes(b'new')
                else:
                    record.write_text(json.dumps({**files, '../outside': 'bad'}))
                with patch.object(portable.subprocess, 'run') as run, self.assertRaises(ValueError):
                    portable.verify(self.root)
                run.assert_not_called()
                target.write_bytes(saved)
                extra.unlink(missing_ok=True)
                record.write_text(json.dumps(files))
                portable.check_files(self.root)

    def test_actionable_stop_categories(self):
        for detail, code in [
            (dict(kind='UnresolvedImport', symbol='private'), 'UnresolvedImport'),
            (dict(kind='GuestTimeout'), 'GuestTimeout'),
            (dict(kind='NotImplementedError', operation='strings_abi._graphemes'), 'text-runtime'),
            (dict(kind='NotImplementedError', operation='private'), 'missing-api'),
            (dict(backendCategory='Unsupported'), 'metal'),
            (dict(pipelineCategory='HandleUse'), 'shader'),
            (dict(backendCategory='OUT_OF_DEVICE_MEMORY', pipelineCategory='other'), 'gpu-memory'),
            (dict(backendCategory='DeviceLost'), 'gpu-lost'),
            (dict(backendCategory='OUT_OF_HOST_MEMORY'), 'MemoryError'),
            (dict(kind='private', message='private', operation='private'), 'unknown'),
        ]:
            self.assertEqual(desk.stop_reason(dict(stop=detail)), code)
            self.assertEqual(desk.stop_reason(dict(processes=[dict(stop=detail)])), code)

    def test_portable_archive_digest(self):
        with self.assertRaisesRegex(ValueError, 'missing or invalid'):
            portable.pinned(self.root, portable.PYTHON, False)
        (self.root/portable.PYTHON).write_bytes(b'truncated')
        with self.assertRaisesRegex(ValueError, 'missing or invalid'):
            portable.pinned(self.root, portable.PYTHON, True)

    def test_icon_only_from_declared_bounded_icns_member(self):
        from PIL import Image
        icon = io.BytesIO()
        Image.new('RGBA', (128, 128), (11, 22, 33, 255)).save(icon, 'PNG')
        png = icon.getvalue()
        icns = struct.pack('>4sI4sI', b'icns', len(png)+16, b'ic07', len(png)+8)+png
        self.entries[self.base+'Resources/Example.icns'] = icns
        self.entries[self.plist] = plistlib.dumps(dict(CFBundleExecutable='Example', CFBundleIconFile='Example'))
        app = extract_app(self.write(), self.root)
        icon_path = app/'Contents/Resources/Example.icns'
        self.assertFalse(desk.identify(app)['icon'])
        thumb = base64.b64decode(desk.identify(app, icon=True)['icon'], validate=True)
        self.assertEqual(thumb, bytes([33, 22, 11, 255])*4096)
        for bad in ('../../Example', 'Example/../Example', 'C:Example', 42, [], 'Other.icns'):
            with self.subTest(bad=bad):
                self.assertFalse(desk.app_icon(dict(CFBundleIconFile=bad), {'Resources/Example.icns': icon_path}))
        for malformed in (icns[:24], icns+b'0', icns[:12]+bytes(4)+png,
                          icns[:32]+bytes.fromhex('ffffffff')+icns[36:], bytes(len(icns))):
            icon_path.write_bytes(malformed)
            self.assertFalse(desk.identify(app, icon=True)['icon'])

    def test_import_validated_once_and_cached(self):
        path = self.root/'An app & two spaces.zip'
        path.write_bytes(self.write().getvalue())
        with patch.object(desk, 'emit') as emit:
            app = desk.import_zip(path, self.root/'data')
            self.assertEqual(emit.call_args.kwargs['percent'], 100)
            emit.reset_mock()
            self.assertEqual(desk.import_zip(path, self.root/'data'), app)
            emit.assert_not_called()
        self.assertEqual(desk.identify(app)['entry'], 'MacOS/Example')
        self.assertEqual(desk.identify(app)['profile'], 'metal')
        with self.assertRaises(ValueError):
            extract_app(self.write(), app.parent)

    def test_wrong_slice_cleans_temporary_bundle(self):
        self.entries[self.binary] = INTEL
        with self.assertRaisesRegex(ValueError, 'no-arm64'):
            extract_app(self.write(), self.root, validate=desk.identify)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_malicious_paths_or_device_names(self):
        for bad in ('../side', 'a/../b', '/absolute', 'file:fork', 'CON.txt', 'x/nul', 'LPT1.',
                    'space /one', './test', 'a//b', 'a/./b', 'A|name', 'dir/PRN.ext'):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                extract_app(self.write({**self.entries, self.base+bad:b'x'}), self.root)
        # zipfile normalizes backslashes on write under Windows. Exercise
        # the raw central-directory spelling as received from another OS.
        data = self.write({**self.entries, self.base+'a+b':b'x'}).getvalue()
        with self.assertRaises(ValueError):
            extract_app(io.BytesIO(data.replace(b'a+b', b'a\\b')), self.root)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_case_alias_or_directory_collision(self):
        for name in ('MacOS/example', 'macos/Other', 'MacOS', 'MacOS/Example/nested'):
            with self.subTest(name=name), self.assertRaises(ValueError):
                extract_app(self.write({**self.entries, self.base+name:b'x'}), self.root)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_only_sibling_file_alias(self):
        link = zipfile.ZipInfo(self.base+'MacOS/alias')
        link.create_system = 3
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        for bad in (b'../Info.plist', b'Missing', b'alias', b'/x'):
            with self.assertRaises(ValueError):
                extract_app(self.write({**self.entries, link:bad}), self.root)
        app = extract_app(self.write({**self.entries, link:b'Example'}), self.root)
        alias = app/'Contents/MacOS/alias'
        self.assertFalse(alias.is_symlink())
        self.assertEqual(alias.read_bytes(), ARM)

    def test_size_limit_and_ambiguous_apps(self):
        with self.assertRaises(ValueError):
            extract_app(self.write(), self.root, budget=16)
        with self.assertRaises(ValueError):
            extract_app(self.write({**self.entries, 'App2.app/Contents/Info.plist':b'x'}), self.root)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_wrapper_not_run_and_multiple_choices(self):
        app = extract_app(self.write({**self.entries, self.binary:b'#!/bin/sh\nexit 1\n',
            self.base+'MacOS/a': ARM, self.base+'MacOS/b':ARM}), self.root)
        meta = desk.identify(app)
        self.assertEqual(meta['candidates'], ['MacOS/a', 'MacOS/b'])
        self.assertEqual(meta['entry'], '')

    def test_suggested_profiles(self):
        for i, (profile, entries) in enumerate({
                'unity-il2cpp':['Frameworks/UnityPlayer.dylib', 'Frameworks/GameAssembly.dylib'],
                'unity-mono':['Frameworks/UnityPlayer.dylib'],
                'unreal':['UE/Engine/content'], 'godot':['Resources/main.pck']}.items()):
            data = {**self.entries, **{self.base+k:b'x' for k in entries}}
            app = extract_app(self.write(data), self.root/str(i))
            self.assertEqual(desk.identify(app)['profile'], profile)

    def test_profiles_parse_no_implicit_external_mounts(self):
        app = extract_app(self.write(), self.root)
        import runner
        for profile in desk.PROFILES:
            flags = desk.launch_args(app, 'MacOS/Example', profile, windows=self.root,
                                     store=self.root, frames=3)
            opts = runner.parser().parse_args(['run', *flags[:flags.index('--')]])
            self.assertEqual(opts.program, app)
            self.assertEqual(opts.entry, 'MacOS/Example')
            self.assertEqual(opts.guest_jit, profile == 'unity-mono')
            self.assertEqual(opts.swapchain, profile not in ('headless', 'metalkit'))
            self.assertEqual(opts.mtk_window, profile == 'metalkit')
            self.assertNotIn('--input', flags)
            self.assertNotIn('--export-data', flags)

    def test_cycles_project_is_the_only_external_input(self):
        app = extract_app(self.write(), self.root)
        project = self.root/"--新 场景 'A'.blend"
        project.write_bytes(b'BLENDER-v405test')
        output = self.root/'out.png'
        for pinned in (False, True):
            with self.subTest(pinned=pinned):
                manifest = self.root/'cycles-3.1/manifest.json'
                if pinned:
                    manifest.parent.mkdir()
                    manifest.write_bytes(b'{}')
                args = desk.blend_render.arguments(app, 'MacOS/Example', project, output, self.root, 16)
                split = args.index('--')
                opts = desk.runner.parser().parse_args(['run', *args[:split]])
                self.assertEqual((opts.program, opts.entry), (app, 'MacOS/Example'))
                self.assertEqual(opts.input, [project.resolve()])
                self.assertEqual(opts.export_png, [['/tmp/render.png', str(output)]])
                self.assertEqual(opts.guest_cpus, 4)
                self.assertEqual(opts.experimental_family, 5001)
                self.assertTrue(opts.experimental_unified_metal)
                self.assertFalse(opts.swapchain or opts.guest_jit or opts.guest_loopback)
                self.assertEqual(opts.guest_macos, '14.0' if pinned else '13.0')
                self.assertEqual(opts.msl23, not pinned)
                self.assertEqual(opts.metal_manifest, manifest if pinned else None)
                self.assertEqual(opts.manifest_sha256, desk.blend_render.MSL31 if pinned else None)
                guest = args[split+1:]
                self.assertIn('--background', guest)
                self.assertLess(guest.index('--disable-autoexec'), guest.index('--python-expr'))
                self.assertEqual(guest[-3:], ['--', '/Inputs/'+project.name, '16'])
                script = guest[guest.index('--python-expr')+1]
                compile(script, '<Cycles>', 'exec')
                self.assertNotIn(project.name, script)
                self.assertIn('use_scripts=False', script)
                self.assertIn("s.cycles.device='GPU'", script)
                self.assertIn("d.use=(d.type=='METAL')", script)
                self.assertFalse(output.exists())

    def test_reject_bad_project_choices(self):
        app = extract_app(self.write(), self.root)
        for name, payload, samples in [('scene.txt', b'BLENDER-v405', 4), ('a.blend', b'', 4),
                                       ('x.blend', b'something else', 16), ('z.blend', b'BLENDER-v405', 0),
                                       ('bad.blend', b'BLENDER-v405', 17)]:
            path = self.root/name
            path.write_bytes(payload)
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, 'invalid-project'):
                desk.blend_render.arguments(app, 'MacOS/Example', path, self.root/'a.png', self.root, samples)
        with self.assertRaisesRegex(ValueError, 'invalid-project'):
            from types import SimpleNamespace
            desk.execute(SimpleNamespace(profile='blender', entry='MacOS/Example', frames=0,
                         gpu='', blend=self.root/'x.blend'), desk.identify(app))

    def test_verify_cycles_checks_gpu_and_export_integrity(self):
        import hashlib
        png = self.root/'output.png'
        png.write_bytes(b'PNG checked by runner')
        info = dict(width=960, height=640, bytes=png.stat().st_size,
                    sha256=hashlib.sha256(png.read_bytes()).hexdigest())
        p = dict(exitCode=0, pipelineFailures=0, dispatches=80, computePipelines=8, submissions=42,
                 directInvocations=100, exportedPNG=info)
        data = dict(backend='Vulkan', status='guest-exited', exitCode=0,
                    experimentalFamily='Metal3Compute', processes=[p])
        verified = desk.blend_render.verified
        self.assertTrue(verified(data, png))
        for key, n in [('dispatches', 0), ('computePipelines', 0), ('submissions', 0),
                       ('directInvocations', 0), ('pipelineFailures', 1), ('exitCode', 7)]:
            self.assertFalse(verified(dict(data, processes=[dict(p, **{key: n})]), png))
        self.assertFalse(verified(dict(data, status='cancelled'), png))
        self.assertFalse(verified(dict(data, processes=[]), png))
        self.assertFalse(verified(data, self.root/'missing.png'))
        for key, value in [('width', 1921), ('height', 0), ('bytes', 0), ('sha256', '0'*64)]:
            self.assertFalse(verified(dict(data, processes=[dict(p, exportedPNG=dict(info, **{key: value}))]), png))
        png.write_bytes(b'_'*info['bytes'])
        self.assertFalse(verified(data, png))

    def test_window_requests_are_bounded_and_profile_specific(self):
        app = extract_app(self.write(), self.root)

        def guest(profile, size=None):
            flags = desk.launch_args(app, 'MacOS/Example', profile, windows=self.root,
                                     store=self.root, resolution=size)
            return flags[flags.index('--')+1:]

        for profile in desk.PROFILES:
            if profile not in ('unreal', 'unity-mono', 'unity-il2cpp'):
                with self.assertRaisesRegex(ValueError, 'unsupported-resolution'):
                    guest(profile, '720p')
                continue
            self.assertEqual(guest(profile), guest(profile, '540p'))
            for size, width, height in [('540p', '960', '540'), ('720p', '1280', '720'),
                                        ('1080p', '1920', '1080')]:
                args = guest(profile, size)
                if profile == 'unreal':
                    self.assertEqual(args[1:3], ['-ResX='+width, '-ResY='+height])
                else:
                    self.assertEqual(args[1:5], ['-screen-width', width, '-screen-height', height])
            for bad in ('4k', '', '720p -script', '1080p\\n'):
                with self.assertRaisesRegex(ValueError, 'unsupported-resolution'):
                    guest(profile, bad)
        fixed = guest('gravitymark')
        self.assertEqual(fixed[1:7], ['-width', '1920', '-height', '1080', '-asteroids', '1000000'])

    def test_desktop_workers_keep_profile_cpu_counts(self):
        import runner
        app = extract_app(self.write(), self.root)
        for name in desk.PROFILES:
            flags = desk.launch_args(app, 'MacOS/Example', name, windows=self.root, store=self.root)
            fixed = '--guest-cpus' in flags
            for workers in (1, 2, 4):
                args = desk.scheduler_args(flags, workers, False, native=True)
                parsed = runner.parser().parse_args(['run', *args, *flags[:flags.index('--')]])
                self.assertEqual(parsed.parallel_workers, workers)
                self.assertEqual(parsed.guest_cpus, 2 if fixed else workers)
                self.assertFalse(parsed.shared_workers)
            args = desk.scheduler_args(flags, 4, True, native=True)
            parsed = runner.parser().parse_args(['run', *args, *flags[:flags.index('--')]])
            self.assertTrue(parsed.shared_workers and parsed.native_imports)
            self.assertEqual(parsed.guest_jit, name == 'unity-mono')
            self.assertEqual(parsed.parallel_workers, 4)
            self.assertEqual(parsed.guest_cpus, 2 if fixed else 4)

    def test_shared_unreal_topology(self):
        app = extract_app(self.write(), self.root)
        for profile, workers, cpus in [('unreal', 4, 4), ('unreal', 2, 2), ('unity-mono', 4, 2)]:
            flags = desk.launch_args(app, 'MacOS/Example', profile, windows=self.root, store=self.root,
                                     shared_workers=workers)
            args = desk.scheduler_args(flags, workers, True, native=True)
            parsed = desk.runner.parser().parse_args(['run', *args, *flags[:flags.index('--')]])
            self.assertEqual((parsed.guest_cpus, parsed.parallel_workers), (cpus, workers))

    def test_shared_workers_require_native_helpers_and_multiple_workers(self):
        self.assertEqual(desk.scheduler_args([], 1, False, False), [])
        for count, native in ((1, True), (4, False)):
            with self.assertRaisesRegex(ValueError, 'shared-unavailable'):
                desk.scheduler_args([], count, True, native)
        with self.assertRaisesRegex(ValueError, 'invalid-workers'):
            desk.scheduler_args([], 9, False, True)

    def test_worker_results_do_not_claim_parallelism_from_thread_count(self):
        self.assertFalse(any(desk.scheduler_stats({'guestThreads': 21}).values()))
        data = dict(maxConcurrentEngines=3, sharedSlices=11, sharedFallbacks=2, committedSlices=13,
                    jitRounds=3, jitChecks=2, jitRetirements=1, sharedBuildSeconds=.012)
        stats = desk.scheduler_stats(dict(parallel=dict(data, workers=4, skipped={}, nativeRounds=7,
                                                       mappedHeapRounds=2, overlapSeconds=.5, sparseTouches=5)))
        self.assertEqual({k: stats[k] for k in data}, data)
        self.assertNotIn('skipped', stats)
        self.assertEqual((stats['nativeRounds'], stats['mappedHeapRounds'], stats['overlapSeconds'],
                          stats['sparseTouches']), (7, 2, .5, 5))

    def test_desktop_worker_times_are_bounded_and_separate(self):
        lanes = {'largeEngineWidthNanoseconds': [900, 30, 12, 7], 'largeOverlapSeconds': 49e-9,
                 'privateWorkerCPUNanoseconds': [101, 202, 303], 'sharedBlocks': 42}
        stats = desk.scheduler_stats(dict(parallel=lanes, guestThreads=31, hostThreadNanoseconds=999))
        self.assertEqual(stats['largeOverlapSeconds'], 49e-9)
        self.assertEqual(stats['workerCPUNanoseconds'], 606)
        self.assertEqual(stats['sharedBlocks'], 42)
        self.assertEqual([stats[f'largeWidth{n}Nanoseconds'] for n in range(1, 5)], [900, 30, 12, 7])
        for bad in ([-1], [True], 'private', [1] * 5, [1, 'private']):
            stats = desk.scheduler_stats(dict(parallel=dict(largeEngineWidthNanoseconds=bad,
                                                           privateWorkerCPUNanoseconds=bad)))
            self.assertNotIn('workerCPUNanoseconds', stats)
            self.assertNotIn('largeWidth1Nanoseconds', stats)

    def test_rates_exclude_startup_and_missing_frames(self):
        import runner
        from types import SimpleNamespace
        enc = SimpleNamespace(presented=1, first_present_time=130.5, latest_present_time=130.5)
        self.assertEqual(runner.presentation_stats(enc), {})
        for data in ({}, {'frames': 30, 'elapsedSeconds': 3}, {'presents': 2, 'presentationSeconds': 2},
                     {'presents': 10, 'presentationSeconds': .05}):
            self.assertIsNone(desk.average_fps(data))
        enc.presented, enc.latest_present_time = 61, 132.5
        self.assertEqual(desk.average_fps(dict(presents=61, **runner.presentation_stats(enc))), 30)
        rate = desk.LiveRate()
        for count, now, expected in [(0, 120, None), (0, 130, None), (10, 131, None),
                                     (70, 133, 30), (70, 134, 0), (70, 134.1, None),
                                     (0, 136, None), (1, 137, None), (4, 138.5, 2)]:
            self.assertEqual(rate.sample(count, now), expected)

    def preferences(self):
        entries = {**self.entries, self.base+'Frameworks/UnityPlayer.dylib': b'test'}
        app = extract_app(self.write(entries), self.root)
        meta = desk.identify(app, preferences=True)
        self.assertNotIn('domain', desk.identify(app))
        return meta, meta['entry'], meta['profile']

    def test_preferences_schema_lock_and_commit(self):
        import guest_defaults as prefs
        meta, entry, profile = self.preferences()
        key = desk.preference_key(meta, entry, profile)
        self.assertEqual(len(key), 64)
        for field in ('path', 'version', 'domain'):
            changed = {**meta, field: meta[field]+'2'}
            self.assertNotEqual(key, desk.preference_key(changed, entry, profile))
        for bad in ('unreal', 'unity-il2cpp', 'metal'):
            with self.assertRaisesRegex(ValueError, 'preferences-profile'):
                desk.preference_key(meta, entry, bad)
        for close, n in [('guest-exited', 0), ('cancelled', 1), ('window-closed', 2)]:
            def run(args):
                with self.assertRaisesRegex(ValueError, 'preferences-busy'):
                    with desk.preference_files(self.root, key):
                        self.fail('concurrent writer')
                first = {}
                self.assertEqual(args[0], '--export-defaults')
                if n:
                    self.assertEqual(args[2], '--import-defaults')
                    data, first['importedDefaults'] = prefs.read(Path(args[3]), meta['domain'])
                    self.assertEqual(data, {'counter': n})
                else:
                    self.assertEqual(len(args), 2)
                first['exportedDefaults'] = prefs.write(Path(args[1]), meta['domain'], {'counter': n+1})
                return 0, dict(status=close, processes=[first], exitCode=0)

            self.assertEqual(desk.with_preferences(self.root, meta, entry, profile, run)[0], 0)
        with desk.preference_files(self.root, key) as (dest, _):
            self.assertEqual(prefs.read(dest, meta['domain'])[0], {'counter': 3})
            self.assertEqual(list(dest.parent.glob('*.json')), [dest])

    def test_preferences_on_failure_keep_last_good(self):
        import guest_defaults as prefs
        meta, entry, profile = self.preferences()
        key = desk.preference_key(meta, entry, profile)
        with desk.preference_files(self.root, key) as (dest, _):
            old = prefs.write(dest, meta['domain'], {'world': '地球'})
        for status, code in [('blocked', 125), ('guest-exited', 1), ('frame-limit', 0),
                             ('cancelled', 0), ('window-closed', 0), ('killed', 1)]:
            def run(args):
                out = Path(args[1])
                out.write_bytes(b'partial')
                if status == 'killed':
                    raise RuntimeError('killed')
                return code, dict(status=status, processes=[dict(importedDefaults=old)], exitCode=code)

            if status in ('cancelled', 'window-closed', 'killed'):
                with self.assertRaisesRegex((ValueError, RuntimeError), 'preferences-invalid|killed'):
                    desk.with_preferences(self.root, meta, entry, profile, run)
            else:
                self.assertEqual(desk.with_preferences(self.root, meta, entry, profile, run)[0], code)
            self.assertEqual(prefs.read(dest, meta['domain'])[1], old)
            self.assertEqual(list(dest.parent.glob('*.json')), [dest])
        alias = self.root/'linked.json'
        alias.hardlink_to(dest)
        with self.assertRaisesRegex(ValueError, 'preferences-invalid'):
            desk.with_preferences(self.root, meta, entry, profile, self.fail)
        alias.unlink()
        dest.write_bytes(b'{}')
        with self.assertRaisesRegex(ValueError, 'preferences-invalid'):
            desk.with_preferences(self.root, meta, entry, profile, self.fail)
        self.assertEqual(dest.read_bytes(), b'{}')

    def test_universal_preferences_identify_only_selected_slice(self):
        import guest_defaults as prefs
        import hashlib
        universal = struct.pack('>7I', 0xcafebabe, 1, 0x100000c, 0, 32, len(ARM), 2)
        f = self.root/'Example'
        f.write_bytes(universal + bytes(4) + ARM + bytes(16))
        info = {'CFBundleIdentifier': 'org.example.game'}
        self.assertEqual(desk.preference_domain(f, info),
                         prefs.application(hashlib.sha256(ARM).hexdigest(), info))
        self.assertNotEqual(desk.preference_domain(f, info), desk.preference_domain(f, {}))

    def test_library_quick_launch_checks_the_selected_entry_before_running(self):
        app = extract_app(self.write(), self.root)
        entry = 'MacOS/Example'
        args = ['run', str(app), '--entry', entry, '--remember-entry']
        with patch.object(desk, 'execute', return_value=0) as execute, patch.object(desk, 'emit') as emit:
            self.assertEqual(desk.main(args), 0)
            digest = execute.call_args.args[1]['entryDigest']
            self.assertEqual(len(digest), 64)
            self.assertEqual(desk.main([*args, '--expect-entry', digest]), 0)
            (app/'Contents'/entry).write_bytes(ARM + b'new build')
            self.assertEqual(desk.main([*args, '--expect-entry', digest]), 1)
            emit.assert_called_with('error', code='entry-changed')
            self.assertEqual(execute.call_count, 2)
            self.assertNotIn('entryDigest', desk.identify(app))

    def test_zip_is_never_an_execution_argument(self):
        app = self.root/'game.zip'
        app.write_bytes(self.write().getvalue())
        with patch.object(desk.runner, 'main') as runner, patch.object(desk, 'emit'):
            self.assertTrue(desk.main(['run', str(app)]))
            runner.assert_not_called()
        self.assertEqual(list(self.root.iterdir()), [app])


if __name__ == '__main__':
    unittest.main()
