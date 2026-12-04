"""Deletion-boundary integration tests, using only disposable Git repositories."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import shutil

from storage_cleanup import Cleaner, worktrees, process_references, process_references_without_proc

PROC = Path('/proc/self/stat').exists()        # Linux; macOS and the BSDs take the ps and lsof route


class CleanupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='mad-cleanup-test-')
        self.workspace = Path(self.tmp.name)
        self.repo = self.workspace / 'project'
        self.repo.mkdir()
        self.git(self.repo, 'init', '-b', 'master')
        self.git(self.repo, 'config', 'user.email', 'cleanup-test@example.invalid')
        self.git(self.repo, 'config', 'user.name', 'Cleanup Test')
        (self.repo / 'source.txt').write_text('saved source\n')
        (self.repo / '.gitignore').write_text('ignored/\n')
        (self.repo / 'docs/tasks').mkdir(parents=True)
        (self.repo / 'docs/tasks/task.md').write_text('CURRENT\nNo active worktree.\n')
        self.git(self.repo, 'add', '.')
        self.git(self.repo, 'commit', '-m', 'initial')
        os.environ['MAD_STATE'] = str(self.workspace / 'state')
        os.environ.pop('MAD_CONTINUITY_STATE', None)
        self.state = self.workspace / 'state/continuity'
        (self.state / 'leases').mkdir(parents=True)
        (self.state / 'sessions').mkdir()
        self.tree = self.workspace / 'wt-finished'
        self.git(self.repo, 'worktree', 'add', '-b', 'finished', str(self.tree))
        self.age_tree()
        self.cleaner = Cleaner(self.repo)
        self.entry = worktrees(self.repo)[str(self.tree)]
        self.proc_patch = patch('storage_cleanup.process_references', return_value=None)
        self.proc_patch.start()

    def tearDown(self):
        self.proc_patch.stop()
        self.tmp.cleanup()

    def git(self, path, *args):
        return subprocess.check_output(['git', '-C', str(path), *args], stderr=subprocess.STDOUT, text=True)

    def age_tree(self):
        old = time.time() - 3 * 86400
        for base, dirs, files in os.walk(self.tree):
            for n in dirs + files:
                os.utime(Path(base, n), (old, old), follow_symlinks=False)
        os.utime(self.tree, (old, old))

    def test_preview_preserves_worktree(self):
        report = self.cleaner.run()
        self.assertTrue(self.tree.is_dir())
        self.assertEqual(len(report['eligible']), 1)
        self.assertEqual(report['removed'], [])

    def test_other_user_cannot_bypass_process_checks(self):
        with patch('storage_cleanup.os.getuid', return_value=self.repo.stat().st_uid + 1):
            with self.assertRaisesRegex(RuntimeError, 'repository owner'):
                Cleaner(self.repo)

    def test_clean_removes_only_copy_and_can_restore(self):
        head = self.git(self.tree, 'rev-parse', 'HEAD').strip()
        report = self.cleaner.run(clean=True)
        self.assertFalse(self.tree.exists())
        self.assertNotIn(str(self.tree), worktrees(self.repo))
        self.assertEqual(self.git(self.repo, 'rev-parse', 'finished').strip(), head)
        self.assertEqual(len(report['removed']), 1)
        # Moving the preserved branch must not change the reconstructed checkout.
        (self.repo / 'source.txt').write_text('later source\n')
        self.git(self.repo, 'commit', '-am', 'later master')
        later = self.git(self.repo, 'rev-parse', 'HEAD').strip()
        self.git(self.repo, 'update-ref', 'refs/heads/finished', later)
        import shlex
        subprocess.run(shlex.split(report['removed'][0]['restore_command']), check=True, capture_output=True)
        self.assertEqual((self.tree / 'source.txt').read_text(), 'saved source\n')
        self.assertEqual(self.git(self.tree, 'rev-parse', 'HEAD').strip(), head)
        self.assertEqual(self.git(self.repo, 'rev-parse', 'finished').strip(), later)

    @unittest.skipUnless(PROC, 'the /proc route exists on Linux only')
    def test_inaccessible_live_process_blocks_removal(self):
        proc = Path('/proc') / str(os.getpid())
        with patch('storage_cleanup.Path.iterdir', side_effect=lambda: iter([proc])), \
                patch('storage_cleanup.Path.read_bytes', side_effect=PermissionError):
            self.assertEqual(process_references(self.tree), f'cannot inspect user process {proc.name}')
            self.proc_patch.stop()
            self.assertIn('cannot inspect', self.cleaner.check(self.entry)[0])
            self.proc_patch.start()

    def test_tracked_untracked_and_ignored_files_each_block_removal(self):
        (self.tree / 'source.txt').write_text('unsaved\n')
        self.assertIn('modified', self.cleaner.check(self.entry)[0])
        self.git(self.tree, 'checkout', '--', 'source.txt')
        extra = self.tree / 'untracked.txt'
        extra.write_text('unique\n')
        self.assertIn('untracked', self.cleaner.check(self.entry)[0])
        extra.unlink()
        (self.tree / 'ignored').mkdir()
        (self.tree / 'ignored/unique.png').write_bytes(b'unique art')
        self.assertIn('ignored', self.cleaner.check(self.entry)[0])
        self.cleaner.run(clean=True)
        self.assertTrue((self.tree / 'ignored/unique.png').exists())

    def test_unmerged_commits_block_removal(self):
        (self.tree / 'source.txt').write_text('branch-only\n')
        self.git(self.tree, 'commit', '-am', 'not merged')
        entry = worktrees(self.repo)[str(self.tree)]
        self.assertIsNotNone(self.cleaner.check(entry)[0])
        self.assertTrue(self.tree.exists())

    def test_recent_checkout_and_current_task_reference_block(self):
        os.utime(self.tree / 'source.txt', None)
        self.assertIn('24 hours', self.cleaner.check(self.entry)[0])
        self.age_tree()
        (self.repo / 'docs/tasks/task.md').write_text(f'CURRENT\nWorktree {self.tree}\n')
        self.assertIn('task summary', self.cleaner.check(self.entry)[0])

    def test_active_session_and_missing_records_block(self):
        session = self.state / 'sessions/active.json'
        session.write_text(json.dumps({'worktree': str(self.tree), 'status': 'working'}))
        self.assertIn('session', self.cleaner.check(self.entry)[0])
        session.unlink()
        (self.state / 'sessions').rmdir()
        self.assertIn('unavailable', self.cleaner.check(self.entry)[0])

    def test_hidden_index_edit_blocks(self):
        self.git(self.tree, 'update-index', '--assume-unchanged', 'source.txt')
        (self.tree / 'source.txt').write_text('hidden unique change\n')
        self.assertIn('index flags', self.cleaner.check(self.entry)[0])

    def test_git_lock_and_process_reference_block(self):
        self.git(self.repo, 'worktree', 'lock', str(self.tree))
        self.assertIn('locked', self.cleaner.check(self.entry)[0])
        self.git(self.repo, 'worktree', 'unlock', str(self.tree))
        with patch('storage_cleanup.process_references', return_value='used by process 123'):
            self.assertIn('process', self.cleaner.check(self.entry)[0])

    def test_change_between_scan_and_removal_is_preserved(self):
        original = self.cleaner.check
        count = 0
        def check(entry, now=None):
            nonlocal count
            if entry['worktree'] == str(self.tree):
                count += 1
                if count == 2:
                    (self.tree / 'new-work.txt').write_text('arrived after scan\n')
            return original(entry, now)
        with patch.object(self.cleaner, 'check', side_effect=check):
            report = self.cleaner.run(clean=True)
        self.assertEqual(report['removed'], [])
        self.assertTrue((self.tree / 'new-work.txt').exists())

    def test_corrupt_session_fails_closed(self):
        (self.state / 'sessions/broken.json').write_text('{broken')
        self.assertIn('check failed', self.cleaner.check(self.entry)[0])

    def test_private_worktree_ref_is_preserved(self):
        tree = self.git(self.repo, 'rev-parse', 'HEAD^{tree}').strip()
        commit = self.git(self.repo, 'commit-tree', tree, '-p', 'HEAD', '-m', 'private only').strip()
        self.git(self.tree, 'update-ref', 'refs/worktree/keep', commit)
        self.assertIn('private worktree references', self.cleaner.check(self.entry)[0])
        self.cleaner.run(clean=True)
        self.assertEqual(self.git(self.tree, 'rev-parse', 'refs/worktree/keep').strip(), commit)

    def test_unmerged_reflog_commit_is_preserved(self):
        original = self.entry['HEAD']
        (self.tree / 'source.txt').write_text('recoverable branch-only change\n')
        self.git(self.tree, 'commit', '-am', 'unique prior commit')
        self.git(self.tree, 'reset', '--hard', original)  # Disposable fixture only.
        self.age_tree()
        self.assertIsNotNone(self.cleaner.check(self.entry)[0])
        self.cleaner.run(clean=True)
        self.assertTrue(self.tree.exists())

    def test_private_operation_state_is_preserved(self):
        admin = Path(self.git(self.tree, 'rev-parse', '--absolute-git-dir').strip())
        (admin / 'rebase-merge').mkdir()
        self.assertIn('private Git operation', self.cleaner.check(self.entry)[0])

    def test_private_config_is_preserved(self):
        admin = Path(self.git(self.tree, 'rev-parse', '--absolute-git-dir').strip())
        config = admin / 'config.worktree'
        config.write_text('[custom]\n  setting = keep\n')
        self.assertIn('configuration', self.cleaner.check(self.entry)[0])
        self.assertEqual(self.cleaner.run(clean=True)['removed'], [])
        self.assertTrue(config.exists())

    def test_unmerged_orig_head_is_preserved(self):
        tree = self.git(self.repo, 'rev-parse', 'HEAD^{tree}').strip()
        commit = self.git(self.repo, 'commit-tree', tree, '-p', 'HEAD', '-m', 'recoverable original').strip()
        self.git(self.tree, 'update-ref', 'ORIG_HEAD', commit)
        self.assertIsNotNone(self.cleaner.check(self.entry)[0])
        self.assertEqual(self.cleaner.run(clean=True)['removed'], [])
        self.assertEqual(self.git(self.tree, 'rev-parse', 'ORIG_HEAD').strip(), commit)

    def test_private_index_lock_is_preserved(self):
        admin = Path(self.git(self.tree, 'rev-parse', '--absolute-git-dir').strip())
        lock = admin / 'index.lock'
        lock.write_bytes(b'unfinished prospective index')
        self.assertIn('private Git lock', self.cleaner.check(self.entry)[0])
        self.assertEqual(self.cleaner.run(clean=True)['removed'], [])
        self.assertEqual(lock.read_bytes(), b'unfinished prospective index')

    def test_alternate_index_cannot_hide_staged_content(self):
        alternate = self.workspace / 'alternate-index'
        env = {**os.environ, 'GIT_INDEX_FILE': str(alternate)}
        subprocess.run(['git', '-C', str(self.tree), 'read-tree', 'HEAD'], env=env, check=True)
        source = self.tree / 'source.txt'
        source.write_text('unique staged work\n')
        self.git(self.tree, 'add', 'source.txt')
        source.write_text('saved source\n')
        # The alternate index falsely makes status clean; the real one holds work.
        hidden = subprocess.check_output(['git', '-C', str(self.tree), 'status', '--porcelain'], env=env)
        self.assertEqual(hidden, b'')
        self.age_tree()
        with patch.dict(os.environ, {'GIT_INDEX_FILE': str(alternate)}):
            self.assertIn('modified', self.cleaner.check(self.entry)[0])
            self.assertEqual(self.cleaner.run(clean=True)['removed'], [])
        self.assertEqual(self.git(self.tree, 'show', ':source.txt'), 'unique staged work\n')

    @unittest.skipUnless(shutil.which('lsof') and shutil.which('ps'), 'needs ps and lsof')
    def test_route_without_proc_detects_cwd_open_file_and_fails_closed(self):
        # The route macOS and the BSDs take; ps and lsof exist on Linux too, so it is checked wherever they are.
        self.assertIsNone(process_references_without_proc(self.tree))
        child = subprocess.Popen(['sleep', '30'], cwd=self.tree)
        try:
            self.assertEqual(process_references_without_proc(self.tree), f'used by process {child.pid}')
        finally:
            child.terminate()
            child.wait()
        code = "import os,sys; f=open(os.environ['CLEANUP_TEST_FILE']); print('ready',flush=True); sys.stdin.read()"
        child = subprocess.Popen([sys.executable, '-c', code], cwd=self.repo,
                                 env={**os.environ, 'CLEANUP_TEST_FILE': str(self.tree / 'source.txt')},
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(child.stdout.readline().strip(), 'ready')
            self.assertEqual(process_references_without_proc(self.tree), f'used by process {child.pid}')
        finally:
            child.communicate('')
        with patch('storage_cleanup.subprocess.run', side_effect=FileNotFoundError):
            self.assertIn('cannot inspect processes', process_references_without_proc(self.tree))
        empty = subprocess.CompletedProcess([], 0, stdout='', stderr='')
        with patch('storage_cleanup.subprocess.run', return_value=empty):
            self.assertIn('cannot inspect processes', process_references_without_proc(self.tree))

    def test_actual_process_cwd_and_open_fd_are_detected(self):
        child = subprocess.Popen(['sleep', '30'], cwd=self.tree)
        try:
            self.assertEqual(process_references(self.tree), f'used by process {child.pid}')
        finally:
            child.terminate()
            child.wait()
        # The target is supplied through the environment, not argv; this tests /proc/fd.
        code = "import os,sys; f=open(os.environ['CLEANUP_TEST_FILE']); print('ready',flush=True); sys.stdin.read()"
        child = subprocess.Popen(['python3', '-c', code], cwd=self.repo,
                                 env={**os.environ, 'CLEANUP_TEST_FILE': str(self.tree / 'source.txt')},
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(child.stdout.readline().strip(), 'ready')
            self.assertEqual(process_references(self.tree), f'used by process {child.pid}')
        finally:
            child.communicate('')


if __name__ == '__main__':
    unittest.main()
