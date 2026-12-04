"""Bounded synthetic runner checks; never invokes application tests or builds."""
import copy
import json
import os
from pathlib import Path
import sys
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import checkrun


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / 'input.txt').write_text('before')
        self.receipt = self.root / 'receipt.json'
        self.calls = []
        step = dict(id='target', argv=[sys.executable, '-c', 'print("fixture")'], purpose='verify fixture',
                    inputs=['input.txt'], environment='synthetic Python fixture', timeout_s=2)
        self.plan = dict(version=1, task='75', root=str(self.root), requirement='selected commands only',
                         acceptance='the selected fixture passes; no extra commands', recommended='focused', options=[
            dict(id='focused', title='Focused', coverage='fixture', omissions='application untested',
                 estimate=dict(seconds=[0, 2], basis='synthetic fixture estimate'), setup_estimate='none', steps=[step]),
            dict(id='none', title='No tests', coverage='inspection only', omissions='all execution untested',
                 estimate=dict(seconds=[0, 0], basis='no execution'), setup_estimate='none', steps=[]),
        ])
        checkrun.seal(self.plan)

    def approve(self, option='focused', receipt=None):
        return checkrun.approve(self.plan, option, 'Run the fixture once', 'synthetic owner answer', receipt or self.receipt)

    def executor(self, step, root, log):
        self.calls.append(step['id'])
        Path(log).write_text('synthetic pass')
        return 'passed', 0

    def test_fast_batch_validates_names_and_shares_one_deadline(self):
        subprocess.run(['git', 'init', '-q', self.root], check=True)
        state = self.root / '.mad'
        state.mkdir()
        commands = {name: ['python3', '-V'] for name in ('one', 'two', 'three')}
        checkrun.save(state / 'fast-checks.json', {'budget_seconds': 10, 'checks': commands})
        from contextlib import chdir
        with chdir(self.root), patch.object(checkrun, 'execute', return_value=('passed', 0)) as run:
            with self.assertRaises(ValueError):
                checkrun.fast_checks(['one', 'unknown'])
            run.assert_not_called()
            with patch.object(checkrun.time, 'monotonic', side_effect=[10, 11, 17, 21]):
                self.assertEqual(checkrun.fast_checks(['one', 'two', 'three']), 1)
            self.assertEqual([c.args[0]['timeout_s'] for c in run.call_args_list], [9, 3])
            receipt = checkrun.read(next(state.glob('fast-run-*/receipt.json')))
            self.assertEqual([r['status'] for r in receipt['results']], ['passed', 'passed', 'timeout'])

    def test_no_receipt_no_execution(self):
        with self.assertRaises(FileNotFoundError):
            checkrun.run(self.receipt, self.executor)
        self.assertEqual(self.calls, [])

    def test_missing_no_tests_option_rejected(self):
        self.plan['options'].pop()
        with self.assertRaisesRegex(ValueError, 'none'):
            checkrun.validate(self.plan)

    def test_empty_answer_rejected(self):
        with self.assertRaises(ValueError):
            checkrun.approve(self.plan, 'focused', '', 'fixture', self.receipt)

    def test_no_tests_never_executes(self):
        self.approve('none')
        self.assertEqual(checkrun.run(self.receipt, self.executor), 0)
        self.assertEqual(self.calls, [])
        self.assertEqual(checkrun.read(self.receipt)['status'], 'waived; not tested')

    def test_selection_and_pass_reuse(self):
        extra = copy.deepcopy(self.plan['options'][0])
        extra['id'] = 'extra'
        extra['steps'][0]['id'] = 'unselected'
        self.plan['options'].append(extra)
        self.approve()
        self.assertEqual(checkrun.run(self.receipt, self.executor), 0)
        self.assertEqual(checkrun.run(self.receipt, self.executor), 0)
        self.assertEqual(self.calls, ['target'])

    def test_failure_stops_and_cannot_retry(self):
        second = copy.deepcopy(self.plan['options'][0]['steps'][0]); second['id'] = 'second'
        self.plan['options'][0]['steps'].append(second)
        self.approve()
        def fail(step, root, log):
            self.calls.append(step['id'])
            return 'failed', 1
        self.assertEqual(checkrun.run(self.receipt, fail), 1)
        with self.assertRaisesRegex(ValueError, 'new owner selection'):
            checkrun.run(self.receipt, self.executor)
        self.assertEqual(self.calls, ['target'])
        self.assertNotIn('second', checkrun.read(self.receipt)['results'])

    def test_interruption_records_attempt(self):
        self.approve()
        def crash(*args):
            raise KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            checkrun.run(self.receipt, crash)
        with self.assertRaisesRegex(ValueError, 'previous attempt'):
            checkrun.run(self.receipt, self.executor)

    def test_changed_relevant_input_blocks(self):
        self.approve()
        (self.root / 'input.txt').write_text('after')
        with self.assertRaisesRegex(ValueError, 'changed'):
            checkrun.run(self.receipt, self.executor)
        self.assertEqual(self.calls, [])

    def test_executable_mode_change_invalidates(self):
        self.approve()
        (self.root / 'input.txt').chmod(0o700)
        with self.assertRaisesRegex(ValueError, 'changed'):
            checkrun.run(self.receipt, self.executor)

    def test_input_mutation_during_run_not_a_reusable_pass(self):
        self.approve()
        def mutate(*args):
            (self.root / 'input.txt').write_text('mutated')
            return 'passed', 0
        self.assertEqual(checkrun.run(self.receipt, mutate), 1)
        self.assertIn('not reusable', checkrun.read(self.receipt)['results']['target']['status'])

    def test_unrelated_file_does_not_invalidate(self):
        self.approve()
        (self.root / 'unrelated.md').write_text('new commit note')
        self.assertEqual(checkrun.run(self.receipt, self.executor), 0)

    def test_changed_environment_blocks(self):
        self.approve()
        with patch.dict(os.environ, {'GOFLAGS': 'different'}):
            with self.assertRaisesRegex(ValueError, 'environment'):
                checkrun.run(self.receipt, self.executor)

    def test_glob_addition_invalidates(self):
        self.plan['options'][0]['steps'][0]['inputs'] = ['*.txt']
        checkrun.seal(self.plan); self.approve()
        (self.root / 'new.txt').write_text('fixture')
        with self.assertRaisesRegex(ValueError, 'changed'):
            checkrun.run(self.receipt, self.executor)

    def test_modified_approval_plan_rejected(self):
        self.approve()
        record = checkrun.read(self.receipt)
        record['plan']['options'][0]['steps'][0]['argv'] = ['unapproved']
        checkrun.save(self.receipt, record)
        with self.assertRaisesRegex(ValueError, 'Invalid approval'):
            checkrun.run(self.receipt, self.executor)

    def test_explicit_cross_receipt_reuse(self):
        self.approve(); checkrun.run(self.receipt, self.executor)
        self.plan['options'][0]['steps'][0]['reuse'] = {'receipt': str(self.receipt), 'step': 'target'}
        second = self.root / 'second.json'; self.approve(receipt=second)
        checkrun.run(second, self.executor)
        self.assertEqual(self.calls, ['target'])

    def test_failed_evidence_cannot_be_reused(self):
        self.approve(); checkrun.run(self.receipt, lambda *a: ('failed', 1))
        self.plan['options'][0]['steps'][0]['reuse'] = {'receipt': str(self.receipt), 'step': 'target'}
        second = self.root / 'second.json'; self.approve(receipt=second)
        with self.assertRaisesRegex(ValueError, 'Reuse evidence'):
            checkrun.run(second, self.executor)

    def test_receipt_cannot_be_overwritten(self):
        self.approve()
        with self.assertRaises(FileExistsError):
            self.approve()

    def test_real_synthetic_process_result_and_timeout(self):
        step = self.plan['options'][0]['steps'][0]
        self.assertEqual(checkrun.execute(step, self.root, self.root / 'pass.log'), ('passed', 0))
        step = dict(step, argv=[sys.executable, '-c', 'import time; time.sleep(30)'], timeout_s=0.1)
        self.assertEqual(checkrun.execute(step, self.root, self.root / 'timeout.log'), ('timeout', None))

    def test_path_escape_rejected(self):
        self.plan['options'][0]['steps'][0]['inputs'] = ['../other']
        with self.assertRaises(ValueError):
            checkrun.seal(self.plan)

    def test_long_run_needs_specific_justification(self):
        self.plan['options'][0]['steps'][0]['timeout_s'] = 1000
        with self.assertRaisesRegex(ValueError, 'why_shorter'):
            checkrun.validate(self.plan)

    def test_unknown_estimate_is_allowed_with_basis(self):
        self.plan['options'][0]['estimate'] = dict(seconds=None, basis='no comparable historical measurement')
        checkrun.validate(self.plan)


if __name__ == '__main__':
    unittest.main()
