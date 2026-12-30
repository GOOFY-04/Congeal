"""Offline checks of the local ARM64 llama-cli runner. No release files required."""
import contextlib
import hashlib
import io
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'tools'))
import llama_release as release  # noqa: E402
import run_llama as app  # noqa: E402


class ConsoleTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)

    def parse(self, *args):
        return app.parser().parse_args(['--out', str(self.root), *args])

    def command(self, *args):
        cmd = app.arguments(self.parse(*args))
        i = cmd.index('--')
        return cmd[:i], cmd[i+1:]

    def test_live_session_keeps_input_out_of_arguments_and_traces(self):
        host, guest = self.command('--interactive')
        self.assertEqual(host.count('--library'), 11)
        self.assertIn('--stdin-lines', host)
        self.assertIn('--guest-loopback', host)
        self.assertIn('--experimental-family', host)
        self.assertIn('GGML_METAL_SHARED_BUFFERS_ENABLE=1', host)
        for option in ('--report', '--digest-transfers', '--grid-runs', '--stdin-file'):
            self.assertNotIn(option, host)
        self.assertNotIn('--single-turn', guest)
        self.assertNotIn('-p', guest)
        self.assertEqual(guest[guest.index('-ngl')+1], '99')

    def test_metal31_chat_controls_do_not_leak_into_guest_argv(self):
        base = ['--prompt', '请写三种颜色', '--tokens', '320', '--context', '512',
                '--model', str(self.root/app.QWEN7), '--simd-matrix', '--flash-attention']
        manifest = ['--metal-manifest', 'pinned.json', '--manifest-sha256', 'a'*64, '--msl-default', '3.1']
        with patch.object(app, 'metal_options', return_value=manifest):
            for bf in (False, True):
                host, guest = self.command(*base, *manifest, *(['--bf16-kv'] if bf else []))
                self.assertEqual(host[host.index('--experimental-family')+1], '7')
                self.assertEqual(guest[guest.index('-p')+1], base[1])
                self.assertEqual(guest[guest.index('-n')+1], '320')
                self.assertEqual(guest[guest.index('-c')+1], '512')
                self.assertEqual(guest[guest.index('-fa')+1], 'on')
                self.assertEqual('GGML_METAL_BF16_DISABLE=1' in host, not bf)
                for key in ('--cache-type-k', '--cache-type-v'):
                    self.assertEqual(key in guest, bf)
                    if bf:
                        self.assertEqual(guest[guest.index(key)+1], 'bf16')
                for flag in manifest[::2]:
                    self.assertIn(flag, host)
                    self.assertNotIn(flag, guest)
                self.assertNotIn('pinned.json', guest)
                self.assertNotIn('a'*64, guest)

    def test_reject_partial_or_mismatched_metal31_options(self):
        for args in (['--flash-attention'], ['--bf16-kv'], ['--msl-default', '3.0'],
                     ['--metal-manifest', 'untrusted'], ['--manifest-sha256', 'a'*64],
                     ['--simd-matrix', '--mode', 'cpu'], ['--simd-matrix', '--mode', 'shared'],
                     ['--simd-matrix', '--bf16-kv', '--msl-default', '3.0'],
                     ['--simd-matrix', '--flash-attention', '--msl-default', '3.0'],
                     ['--tokens', '1025', '--context', '4096']):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.command('--interactive', *args)

    def test_split_qwen_mount(self):
        host, guest = self.command('--prompt', 'test', '--model', str(self.root/app.QWEN7))
        self.assertEqual([host[i+1] for i, flag in enumerate(host) if flag == '--input'],
                         [str(self.root/name) for name in (app.QWEN7, release.QWEN7_TAIL)])
        self.assertEqual(guest[guest.index('-m')+1], '/Inputs/' + app.QWEN7)
        self.assertEqual(guest[guest.index('--load-mode')+1], 'none')
        self.assertEqual(guest[guest.index('--lazy-mode')+1], 'off')
        self.assertIn('--no-repack', guest)
        self.assertEqual(host[host.index('--map-mib')+1], '6144')
        self.assertNotIn(str(self.root), ' '.join(guest))
        with self.assertRaises(ValueError):
            self.command('--interactive', '--model', str(self.root/release.QWEN7_TAIL))

    def test_missing_or_corrupt_shard(self):
        first = self.root/app.QWEN7
        second = self.root/release.QWEN7_TAIL
        first.write_bytes(b'weights')
        with patch.object(release, 'ARCHIVE', release.digest(first)), patch.dict(
                release.MODEL_SHA, {first.name: release.digest(first)}):
            for data in (None, b'wrong'):
                if data:
                    second.write_bytes(data)
                with self.assertRaisesRegex(ValueError, 'shard'):
                    release.prepare(first, first, self.root/'tmp', False)
            self.assertFalse((self.root/'tmp').exists())

    def test_larger_qwen_mount(self):
        host, guest = self.command('--interactive', '--model', str(self.root/app.QWEN15))
        self.assertTrue(any(app.QWEN15 in arg for arg in host))
        self.assertIn('-m', guest)
        self.assertIn('--no-repack', guest)
        self.assertNotIn(str(self.root), ' '.join(guest))

    def test_shared_allocation_option_is_host_only(self):
        self.assertFalse(self.parse('--interactive').local_shared)
        self.assertTrue(self.parse('--interactive', '--local-shared').local_shared)
        self.assertEqual(self.command('--interactive', '--local-shared'), self.command('--interactive'))

    def test_single_turn_mode_and_budget(self):
        prompt = 'Explain the word "planet".'
        for mode in ('cpu', 'shared', 'simd'):
            host, guest = self.command('--prompt', prompt, '--mode', mode, '--tokens', '7',
                                       '--context', '512', '--timeout', '80')
            self.assertEqual(host[host.index('--timeout')+1], '80')
            self.assertNotIn(prompt, host)
            self.assertEqual(guest[-4:], ['--single-turn', '--no-warmup', '-p', prompt])
            self.assertEqual(guest[guest.index('-ngl')+1], '0' if mode == 'cpu' else '99')
            self.assertEqual(guest[guest.index('-c')+1], '512')
            self.assertEqual(guest[guest.index('-n')+1], '7')
            self.assertEqual('--experimental-family' in host, mode == 'simd')
            self.assertEqual('GGML_METAL_SHARED_BUFFERS_ENABLE=1' in host, mode != 'cpu')

    def test_file_and_existing_report(self):
        source, output = self.root/'turns.txt', self.root/'report.json'
        args = ['--stdin-file', str(source), '--report', str(output), '--model', app.SMOL]
        for data in (b'hello', b'hello\r/exit', b'\xff\n/exit\n', b'x'*(1 << 20)+b'\n/exit'):
            source.write_bytes(data)
            with self.assertRaises(ValueError):
                self.command(*args)
        source.write_bytes(b'hello\r\n/exit\r\n')
        host, guest = self.command(*args)
        self.assertIn('/Inputs/'+app.SMOL, guest)
        self.assertIn('--stdin-file', host)
        self.assertNotIn('hello', host+guest)
        output.write_bytes(b'keep')
        with self.assertRaisesRegex(ValueError, 'new JSON'):
            self.command(*args)
        self.assertEqual(output.read_bytes(), b'keep')

    def test_ambiguous_or_invalid_requests(self):
        for args in ([], ['--prompt', 'x', '--interactive'], ['--interactive', '--stdin-file', 'x']):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                self.parse(*args)
        for opt in (['--tokens', '0'], ['--tokens', '256'], ['--context', '4097'],
                    ['--timeout', '-1'], ['--model', 'unknown.gguf']):
            with self.assertRaises(ValueError):
                self.command('--interactive', *opt)
        with self.assertRaisesRegex(ValueError, 'nonempty'):
            self.command('--prompt', '  ')

    def test_stage_reuses_only_verified_bins(self):
        opts = self.parse('--interactive')
        def fake_prepare(archive, model, folder, verify, cli):
            self.assertEqual(cli, 'llama-cli')
            if not verify:
                folder.mkdir()
                (folder/cli).write_bytes(b'guest')
            if (folder/cli).read_bytes() != b'guest':
                raise ValueError('modified executable')
        with patch.object(app, 'prepare', side_effect=fake_prepare) as mock:
            app.stage(opts)
            app.stage(opts)
            target = self.root/'bin'/'llama-cli'
            target.write_bytes(b'changed')
            with self.assertRaisesRegex(ValueError, 'modified'):
                app.stage(opts)
            self.assertEqual(target.read_bytes(), b'changed')
            self.assertEqual([c.args[3] for c in mock.call_args_list], [False, True, True])

    def test_shared_benchmark_bin_rechecks_the_selected_tool(self):
        archive = self.root/'fixture.tar.gz'
        model = self.root/'fixture.gguf'
        model.write_bytes(b'gguf')
        a, b = 'llama-perplexity', 'llama-bench'
        names = {a, b, *release.libraries(a), *release.libraries(b)}
        with tarfile.open(archive, 'w:gz') as f:
            for name in names:
                data = name.encode()
                member = tarfile.TarInfo('llama-b13743/'+name)
                member.size = len(data)
                f.addfile(member, io.BytesIO(data))
        guest = self.root/'pebble-lab/build/libc++.1.dylib'
        guest.parent.mkdir(parents=True)
        guest.write_bytes(b'dummy')
        folder = self.root/'bin'
        with patch.multiple(release, ROOT=self.root, ARCHIVE=release.digest(archive),
                            MODEL_SHA={model.name: release.digest(model)}):
            first = release.prepare(archive, model, folder, False, a, also=(b,))
            self.assertEqual(first, release.prepare(archive, model, folder, True, a))
            self.assertEqual({p.name for p in folder.iterdir()}, names)
            second = release.prepare(archive, model, folder, True, b)
            self.assertEqual(second[0], hashlib.sha256(b.encode()).hexdigest())
            self.assertEqual(first[2:], second[2:])
            (folder/b).write_bytes(b'unexpected')
            with self.assertRaisesRegex(ValueError, 'differs'):
                release.prepare(archive, model, folder, True, b)
            self.assertEqual((folder/b).read_bytes(), b'unexpected')

    def test_staging_failure_can_be_retried(self):
        def fail(archive, model, folder, verify, cli):
            folder.mkdir()
            (folder/cli).write_bytes(b'partial')
            raise ValueError('failure')
        with patch.object(app, 'prepare', side_effect=fail), self.assertRaisesRegex(ValueError, 'failure'):
            app.stage(self.parse('--interactive'))
        self.assertEqual(list(self.root.iterdir()), [])


if __name__ == '__main__':
    unittest.main()
