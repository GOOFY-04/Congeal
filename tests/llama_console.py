"""Offline checks of the local ARM64 llama-cli runner. No release files required."""
import contextlib
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'tools'))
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
