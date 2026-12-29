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
        self.assertEqual(more[-1][2][-2:], ['--restore', opts.out/'new'/'world.cgsave'])
        self.assertNotIn('--restore', more[-2][2])

    def test_rejects_mixed_reports_and_zero_gpu_work(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d)
            args = SimpleNamespace(out=out, model=suite.QWEN15)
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
