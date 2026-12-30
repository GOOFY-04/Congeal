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

    def test_bf16_kv_and_decode_evidence(self):
        import llama_7b as app

        sample = ('llama_kv_cache: MTL0 KV buffer size = 14.00 MiB\n'
                  'llama_kv_cache: size = 14.00 MiB (256 cells), K (bf16): 7.00 MiB, V (bf16): 7.00 MiB\n'
                  'has bfloat = true\nloaded kernel_set_rows_f32_i64_bf16\n'
                  'loaded kernel_mul_mv_bf16_f32_4_nsg=1_ne12=28\n'
                  'loaded kernel_mul_mv_bf16_f32_4_nsg=2_ne12=28')
        app.check_bf16(sample, True, 'MTL0')
        app.check_bf16(sample.split('has bfloat')[0].replace('MTL0', 'Vulkan1'), False, 'Vulkan1')
        for key in ('MTL0', '14.00', 'K (bf16)', 'V (bf16)', 'true', 'kernel_set_rows', 'nsg=1', 'nsg=2'):
            with self.assertRaisesRegex(ValueError, 'BF16'):
                app.check_bf16(sample.replace(key, 'wrong'), True, 'MTL0')
        with self.assertRaisesRegex(ValueError, 'BF16'):
            app.check_trace([], 16, '3.0', bf16=True)
        with self.assertRaisesRegex(ValueError, 'BF16'):
            app.check_bf16(sample, False, 'Vulkan1')
        self.assertEqual(app.params(64, True)[:4], ['--cache-type-k', 'bf16', '--cache-type-v', 'bf16'])
        self.assertEqual(app.params(64), app.params(64, True)[4:])

    def test_flash_prompt_decode_cache_and_flags(self):
        import llama_7b as app

        for bf, fmt in ((True, 'bf16'), (False, 'f16')):
            header = ('llama_context: flash_attn = enabled\n'
                      'llama_kv_cache: MTL0 KV buffer size = 0.00 MiB\n'
                      'llama_kv_cache: MTL0 KV buffer size = 14.00 MiB\n'
                      f'llama_kv_cache: size = 14.00 MiB, K ({fmt}): 7.00 MiB, V ({fmt}): 7.00 MiB\n')
            kernels = sorted(app.flash_kernels(bf))
            sample = (header + 'has bfloat = true\n' + f'loaded kernel_set_rows_f32_i64_{fmt}\n'
                      + ''.join('loaded ' + k + '\n' for k in kernels))
            app.check_flash(sample, True, 'MTL0', bf)
            app.check_flash(header.replace('MTL0', 'Vulkan1'), False, 'Vulkan1', bf)
            for marker in ('enabled', 'MTL0', '0.00', f'K ({fmt})', f'V ({fmt})', 'kernel_set_rows', *kernels):
                with self.assertRaises(ValueError, msg=marker):
                    app.check_flash(sample.replace(marker, 'wrong'), True, 'MTL0', bf)
            with self.assertRaises(ValueError):
                app.check_flash(sample, True, 'MTL0', not bf)
            with self.assertRaises(ValueError):
                app.check_flash(sample + 'loaded ' + kernels[0], True, 'MTL0', bf)
            with self.assertRaises(ValueError):
                app.check_flash(header.replace('enabled', 'disabled'), False, 'MTL0', bf)
            for flash in (True, False):
                args = app.params(64, bf, flash)
                self.assertEqual(args[args.index('-fa')+1], 'on' if flash else 'off')
                self.assertEqual('--cache-type-k' in args, bf)

    def test_chinese_completion_and_stop_evidence(self):
        import hashlib
        import llama_7b as app

        digits = '零一二三四五六七八九'

        def number(n):
            if n == 100:
                return '一百'
            tens, units = divmod(n, 10)
            return ((digits[tens] if tens > 1 else '') + ('十' if tens else '')
                    + (digits[units] if units else ''))

        for cap, cells, count, last in ((128, 256, 128, 51), (320, 512, 270, 100)):
            with self.subTest(cap=cap):
                arguments = app.params(cap, False, True)
                self.assertEqual(arguments[arguments.index('-c')+1], str(cells))
                self.assertEqual(arguments[arguments.index('-n')+1], str(cap))
                self.assertEqual(arguments[arguments.index('-p')+1], app.CHINESE)
                seq = '、'.join(number(i) for i in range(1, last+1))
                if cap == count:
                    seq += '、'
                self.assertEqual(hashlib.sha256(seq.encode()).hexdigest(), app.ANSWERS[cap])
                end = ' [end of text]' if last == 100 else ''
                body = 'user\n' + app.CHINESE + '\nassistant\n' + seq
                txt = body + end + '\n\n'
                evidence = (f'generate: n_ctx = {cells}, n_predict = {cap},\n'
                            f'llama_kv_cache: size = {cells*14//256}.00 MiB ( {cells} cells, 28 layers)\n'
                            f'samplers time = 91 ms / {36+count} tokens\n'
                            'prompt eval time = 88 ms / 36 tokens\n'
                            f'common_perf_print: eval time = 43 ms / {count-1} runs '
                            '(1 ms per token, 23.00 tokens per second)\n')
                if end:
                    evidence += 'found an EOG token\n'
                self.assertEqual(app.decode_output(txt, evidence, cap), (seq, 23.0))
                for key in (f'{cells} cells', f'= {cells},', f'{count-1} runs', f'{36+count} tokens'):
                    with self.assertRaises(ValueError):
                        app.decode_output(txt, evidence.replace(key, '0'), cap)
                with self.assertRaises(ValueError):
                    app.decode_output(txt, evidence+'found an EOG token\n', cap)
                with self.assertRaises(ValueError):
                    wrong = '' if end else ' [end of text]'
                    app.decode_output(body + wrong + '\n\n', evidence, cap)
                with self.assertRaises(ValueError):
                    app.decode_output(txt.replace('数字', '字母'), evidence, cap)

    def test_extended_kv_cache(self):
        import llama_7b as app

        for bf, fmt in ((False, 'f16'), (True, 'bf16')):
            text = ('llama_kv_cache: Vulkan0 KV buffer size = 28.00 MiB\n'
                    f'llama_kv_cache: size = 28.00 MiB, K ({fmt}): 14.00 MiB, V ({fmt}): 14.00 MiB')
            app.check_cache(text, 'Vulkan0', bf, 512)
            with self.assertRaises(ValueError):
                app.check_cache(text, 'Vulkan0', bf, 256)
            for part in ('28.00', '14.00', 'Vulkan0', f'K ({fmt})', f'V ({fmt})'):
                with self.assertRaises(ValueError):
                    app.check_cache(text.replace(part, 'unexpected'), 'Vulkan0', bf, 512)

    def test_flash_trace_and_schedule_pin_cache_precision(self):
        import hashlib
        from unittest.mock import patch
        import llama_7b as app

        row = dict(gridSha256='a'*64, functionSha256='b'*64, sourceFunctionSha256='c'*64)
        pins = tuple(hashlib.sha256(s.encode('ascii')).hexdigest() for s in row.values())
        rows = [dict(row, submission=2)]
        schedule = app.schedule_digest(rows)
        with patch.dict(app.FLASH_TRACE, {(True, 16): (*pins, schedule)}):
            app.check_trace(rows, 16, '3.1', True, True)
            self.assertEqual(app.verify_schedule(rows, 16, True, True), schedule)
            for field in row:
                with self.assertRaisesRegex(ValueError, field):
                    app.check_trace([dict(rows[0], **{field: 'f'*64})], 16, '3.1', True, True)
            with self.assertRaisesRegex(ValueError, 'language'):
                app.check_trace(rows, 16, '3.0', True, True)
            with self.assertRaisesRegex(ValueError, 'trace'):
                app.check_trace(rows, 16, '3.1', False, True)
            with self.assertRaisesRegex(ValueError, 'schedule'):
                app.verify_schedule([dict(rows[0], submission=3)], 16, True, True)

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
