"""Offline tests of the two Windows llama.cpp controls. No executable or model needed."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import llama_windows as native  # noqa: E402


class NativeControlTests(unittest.TestCase):
    adapters = ('Available devices:\r\n'
                '  Vulkan0: Integrated (16000 MiB, 12000 MiB free)\r\n'
                '  Vulkan1: Discrete (8000 MiB, 7000 MiB free)\r\n')
    gpu = ('using device Vulkan1 (Discrete) (0000:01:00.0)\n'
           'offloaded 29/29 layers to GPU\n'
           '    Vulkan1 model buffer size = 934.69 MiB\n')
    cpu = 'offloaded 0/29 layers to GPU\nCPU_Mapped model buffer size = 1059.89 MiB\n'

    def test_matrix_dialect_and_source_checks_are_independent(self):
        import hashlib
        from unittest.mock import patch
        import llama_7b as app

        def digest(value):
            return hashlib.sha256(value.encode('ascii')).hexdigest()

        base = dict(sourceFunctionSha256='a'*64, functionSha256='b'*64, gridSha256='c'*64)
        rows = [base, dict(base, sourceFunctionSha256='d'*64)]
        with (patch.dict(app.MATRIX_FUNCTIONS['3.1'], {16: digest('b'*128)}),
              patch.dict(app.MATRIX_SOURCE, {16: digest('a'*64+'d'*64)}),
              patch.dict(app.MATRIX_TRACE, {16: ('unused', digest('c'*128))})):
            app.check_trace(rows, 16, '3.1')
            for key in base:
                for value in ('e'*64, None, 'x'):
                    with self.assertRaisesRegex(ValueError, key):
                        app.check_trace([dict(base, **{key: value}), rows[1]], 16, '3.1')
            with self.assertRaisesRegex(ValueError, 'sourceFunctionSha256'):
                app.check_trace(list(reversed(rows)), 16, '3.1')
            with self.assertRaisesRegex(ValueError, 'functionSha256'):
                app.check_trace(rows, 16, '3.0')

    def test_matrix_schedule_excludes_only_versioned_function_identity(self):
        from unittest.mock import patch
        import llama_7b as app

        rows = [dict(submission=i, functionSha256='a'*64, sourceFunctionSha256='b'*64,
                     inlineSha256='c'*64, bindingSha256='d'*64, gridRuns=[[1, 3, 4, 5, 6, 7, 8, 9]])
                for i in (1, 2)]
        fingerprint = app.schedule_digest(rows)
        with patch.dict(app.MATRIX_SCHEDULE, {16: fingerprint}):
            alternate = [dict(reversed(list(row.items()))) for row in rows]
            alternate[0]['functionSha256'] = 'e'*64
            self.assertEqual(app.verify_schedule(alternate, 16), fingerprint)
            for changed in [rows[::-1], rows[:1], rows + rows[:1],
                            [dict(rows[0], gridRuns=[[1, 3, 4, 5, 6, 7, 9, 8]]), rows[1]],
                            [dict(rows[0], inlineSha256='a'*64), rows[1]],
                            [dict(rows[0], unexpected=0), rows[1]],
                            [{k: v for k, v in rows[0].items() if k != 'bindingSha256'}, rows[1]]]:
                with self.assertRaisesRegex(ValueError, 'matrix schedule'):
                    app.verify_schedule(changed, 16)

    def test_exact_device(self):
        pick = native.select_adapter
        self.assertEqual(pick(self.adapters, 'Discrete'), 'Vulkan1')
        for inventory in ('', self.adapters.replace('Discrete', 'Discrete GPU'),
                          self.adapters.replace('Integrated', 'Discrete'),
                          self.adapters.replace('Vulkan0', 'Vulkan1'),
                          self.adapters.replace('7000 MiB free)', 'unknown)')):
            with self.assertRaisesRegex(ValueError, 'one Vulkan adapter'):
                pick(inventory, 'Discrete')

    def test_layer_placement(self):
        native.placement(self.cpu, 'none', 'Discrete', 29)
        native.placement(self.gpu, 'Vulkan1', 'Discrete', 29)
        native.placement(self.gpu.replace('934.69', '0.00') + self.gpu, 'Vulkan1', 'Discrete', 29)
        for log in (self.cpu, self.gpu.replace('29/29', '28/29'),
                    self.gpu.replace('934.69', '0.00'), self.gpu.replace('934.69', '0.01'),
                    self.gpu.replace('Vulkan1', 'Vulkan0'),
                    self.gpu.replace('Discrete', 'Integrated'), self.gpu + self.cpu,
                    self.gpu + 'Vulkan0 model buffer size = 2.0 MiB',
                    self.gpu + 'VK_ERROR_DEVICE_LOST'):
            with self.assertRaises(ValueError):
                native.placement(log, 'Vulkan1', 'Discrete', 29)
        with self.assertRaises(ValueError):
            native.placement(self.cpu + 'Vulkan1 model buffer size = 2.0 MiB', 'none', 'Discrete', 29)

    def test_no_automatic_adapter_or_repacking(self):
        for adapter, count in [('none', '0'), ('Vulkan1', '99')]:
            for tool in native.TOOLS:
                cmd = native.command(Path(tool+'.exe'), Path(native.QWEN15), adapter, 'test.kld')
                for key, value in [('-dev', adapter), ('-ngl', count), ('-fa', 'off'), ('-t', '1')]:
                    self.assertEqual(cmd[cmd.index(key)+1], value)
                if tool == 'llama-perplexity':
                    self.assertIn('--no-repack', cmd)
                else:
                    self.assertEqual(cmd[cmd.index('--repack')+1], '0')

    def test_invalid_or_inconsistent_benchmark(self):
        for text in ('', '{bad json}', 'Validation Error', 'VUID-example'):
            with self.assertRaises(ValueError):
                native.bench.results(text, 'vulkan', 'Discrete', native.QWEN15, windows='Vulkan1')
        with self.assertRaises(ValueError):
            native.bench.throughput(dict(samples_ns=[1, 1, 1], samples_ts=[1, 1, 1]), 16)


if __name__ == '__main__':
    unittest.main()
