"""Offline checks of cross-application result aggregation."""
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import metal_apps as suite  # noqa: E402


def record():
    p = dict(architecture='arm64', device='GPU', enteredMain=True, nativeImports=True, pipelineFailures=0,
             versionFallbacks=0, activeCommandBuffers=0, acceptedLibraries=1, mslRequests=1, exitCode=0,
             presents=10, submissions=2, gpuTimedBatches=2, gpuNanoseconds=1, draws=6, dispatches=0)
    return dict(schema=1, backend='Vulkan', guestNetwork=False, processes=[p], engineSha256='11'*32,
                backendSha256='22'*32, nativeImportsSha256='33'*32, status='guest-exited', exitCode=0,
                elapsedSeconds=1.25)


class AppTests(unittest.TestCase):
    def test_cross_app_identity(self):
        doc = record()
        identity = suite.runtime(doc)
        for key in ('engineSha256', 'nativeImportsSha256', 'backendSha256'):
            self.assertNotEqual(identity, suite.runtime({**doc, key: '44'*32}))
        doc['processes'][0]['device'] = 'Different GPU'
        self.assertNotEqual(identity, suite.runtime(doc))

    def test_rejects_incomplete_or_changed_runtime(self):
        for change in (dict(guestNetwork=True), dict(backend='CPU'), dict(processes=[]), dict(stop={}),
                       dict(nativeImportsSha256='bad')):
            with self.assertRaises(ValueError):
                suite.runtime({**record(), **change})
        for change in (dict(nativeImports=False), dict(enteredMain=False), dict(architecture='x86_64'),
                       dict(pipelineFailures=1), dict(activeCommandBuffers=1), dict(acceptedLibraries=0),
                       dict(versionFallbacks=1)):
            doc = record()
            doc['processes'][0].update(change)
            with self.assertRaises(ValueError):
                suite.runtime(doc)

    def test_saves_and_tools_are_separate(self):
        opts = SimpleNamespace(out=Path('results'), font=['a', 'b'], llama=Path('models'), model=suite.QWEN15,
                               blender='b', swarm='s', afterfall=None)
        items = list(suite.stages(opts))
        self.assertEqual(sum(len(x[-1]) for x in items), 9)
        self.assertEqual(len({x[0] for x in items}), len(items))
        self.assertEqual(len(set(items[0][-1])), 4)
        opts.afterfall = 'a'
        more = list(suite.stages(opts))
        self.assertEqual(more[:-2], items)
        opts.resume_from, opts.verify_only = None, False
        pending, _ = suite.plan(opts)
        self.assertEqual(pending[-1][2][-2:], ['--restore', opts.out/'new'/'world.cgsave'])
        self.assertNotIn('--restore', pending[-2][2])

    def test_retries_keep_outputs_and_use_the_latest_world(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d)
            opts = SimpleNamespace(out=out, font=['a'], llama=Path('models'), model=suite.QWEN15,
                                   blender='b', swarm='s', afterfall='a', resume_from='swarm', verify_only=False)
            for name in ('qwen', 'orrery', 'viewport', 'swarm', 'swarm-retry1', 'exit', 'new'):
                (out/name).mkdir()
            steps, counts = suite.plan(opts)
            self.assertEqual(counts, {'swarm': 2, 'exit': 1, 'new': 1})
            self.assertEqual([verify for *_, verify in steps], [True]*3+[False]*4)
            self.assertEqual(steps[-1][2][-1], out/'new-retry1/world.cgsave')
            self.assertEqual(steps[3][-2], out/'swarm-retry2')
            for *_, dest, verify in steps:
                if not verify:
                    self.assertFalse(dest.exists())
                    dest.mkdir()
            opts.resume_from = 'continue'
            more, counts = suite.plan(opts)
            self.assertEqual(more[-1][2][-1], out/'new-retry1/world.cgsave')
            self.assertEqual(more[-1][-2], out/'continue-retry1')
            more[-1][-2].mkdir()
            opts.resume_from, opts.verify_only = None, True
            checked, again = suite.plan(opts)
            self.assertEqual(again, counts)
            self.assertEqual([s[-2] for s in more], [s[-2] for s in checked])
            self.assertTrue(all(step[-1] for step in checked))

    def test_resume_requires_a_prefix_and_unfinished_output(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d)
            args = SimpleNamespace(out=out, font=['a'], llama=Path('models'), model=suite.QWEN15,
                                   blender='b', swarm='s', afterfall=None, resume_from='new', verify_only=False)
            with self.assertRaisesRegex(ValueError, 'invalid resume'):
                suite.plan(args)
            args.resume_from = 'exit'
            with self.assertRaisesRegex(ValueError, 'missing earlier'):
                suite.plan(args)
            (out/'qwen').touch()
            with self.assertRaisesRegex(ValueError, 'unexpected stage'):
                suite.plan(args)
            (out/'summary.json').touch()
            with self.assertRaisesRegex(ValueError, 'completed'):
                suite.preflight(args)

    def test_missing_attempt_cannot_reuse_an_older_result(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d)
            args = SimpleNamespace(out=out, font=['a'], llama=Path('models'), model=suite.QWEN15,
                                   blender='b', swarm='s', afterfall=None, resume_from='orrery', verify_only=False)
            (out/'qwen').mkdir()
            (out/'qwen-retry2').mkdir()
            with self.assertRaisesRegex(ValueError, 'unexpected retry'):
                suite.plan(args)

    def test_failed_prefix_never_starts_a_guest(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d)
            opts = SimpleNamespace(out=out, font=['a'], llama=Path('models'), model=suite.QWEN15, engine='cpu',
                                   backend='gpu', gpu='device', blender='b', swarm='s', afterfall=None,
                                   resume_from='orrery', verify_only=False)
            (out/'qwen').mkdir()
            with patch.object(suite.subprocess, 'run', return_value=SimpleNamespace(returncode=1)) as run:
                with self.assertRaisesRegex(SystemExit, '--resume-from qwen'):
                    suite.collect(opts)
            run.assert_called_once()
            self.assertIn('--verify-only', run.call_args.args[0])
            self.assertFalse((out/'orrery').exists())

    def test_rejects_mixed_reports_and_zero_gpu_work(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d)
            args = SimpleNamespace(out=out, model=suite.QWEN15, verify_only=True, resume_from=None)
            steps = [('exit', 'test', [], ('a.json', 'b.json'))]
            (out/'exit').mkdir()
            (out/'exit/a.json').write_text(json.dumps(record()))
            with patch.object(suite, 'stages', return_value=steps), patch.object(
                    suite, 'run_case', return_value={'screenshotMatches': [9], 'private': 'secret'}):
                for change in ({'nativeImportsSha256': '44'*32}, {'status': 'frame-limit'}):
                    (out/'exit/b.json').write_text(json.dumps({**record(), **change}))
                    with self.assertRaises(ValueError):
                        suite.collect(args)
                changed = record()
                changed['processes'][0]['gpuTimedBatches'] = 0
                (out/'exit/b.json').write_text(json.dumps(changed))
                with self.assertRaises(ValueError):
                    suite.collect(args)
                (out/'exit/b.json').write_text(json.dumps(record()))
                summary = suite.collect(args)
                self.assertEqual(summary['workloads']['exit']['draws'], 12)
                self.assertNotIn('secret', json.dumps(summary))
                self.assertNotIn(str(out), str(summary))


if __name__ == '__main__':
    unittest.main()
