import contextlib
import io
import json
import os
import subprocess
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from context import measure, thresholds, phase, configured_limit
import session
import worker
import install


class ContextTests(unittest.TestCase):
    def test_managed_hook_resolves_workspace_before_shell_expansion(self):
        with tempfile.TemporaryDirectory(prefix='mad hook ') as d:
            p = Path(d) / '.claude/hooks'
            p.mkdir(parents=True)
            script = p / 'probe.sh'
            script.write_text('#!/bin/sh\nprintf "%s" "$CLAUDE_PROJECT_DIR"\n')
            script.chmod(0o700)
            command = install.managed_command('"$CLAUDE_PROJECT_DIR"/.claude/hooks/probe.sh', d)
            result = subprocess.run(['sh', '-c', command], env={**os.environ, 'CLAUDE_PROJECT_DIR': '/wrong-worktree'}, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, d)

    def test_codex_uses_last_request_not_accumulated_usage(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'trace.jsonl'
            entry = {'type': 'event_msg', 'payload': {'type': 'token_count', 'info': {
                'total_token_usage': {'total_tokens': 9000000},
                'last_token_usage': {'input_tokens': 65000, 'cached_input_tokens': 64000, 'total_tokens': 66000},
                'model_context_window': 475000}}}
            p.write_text(json.dumps(entry) + '\n')
            m = measure(p, 'codex')
            self.assertEqual(m['context'], 66000)
            self.assertEqual(m['first_context'], 66000)
            self.assertEqual(phase(m['context'], thresholds(m['window'])), 'work')

    def test_codex_start_reports_capacity_before_first_response(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'trace.jsonl'
            p.write_text(json.dumps({'type': 'event_msg', 'payload': {
                'type': 'task_started', 'model_context_window': 475000}}) + '\n')
            m = measure(p, 'codex')
            self.assertEqual(m['window'], 475000)
            self.assertEqual(phase(m['context'], thresholds(m['window'])), 'work')

    def test_partial_append_and_truncation(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'trace'
            entry = json.dumps({'type': 'assistant', 'message': {'usage': {
                'input_tokens': 10, 'cache_read_input_tokens': 40000, 'cache_creation_input_tokens': 20000, 'output_tokens': 100}}})
            p.write_text(entry[:30]); m = measure(p, 'claude')
            self.assertEqual(m['offset'], 0)
            p.write_text(entry + '\n'); m = measure(p, 'claude', m)
            self.assertEqual(m['context'], 60110)
            p.write_text('{}\n'); m = measure(p, 'claude', m)
            self.assertEqual(m['context'], 0)

    def test_capacity_and_reserve_are_model_relative(self):
        small, large = thresholds(258400), thresholds(475000)
        self.assertLess(small['drain'], large['warn'])
        self.assertLess(large['warn'], large['drain'])
        self.assertGreaterEqual(large['ceiling'] - large['drain'], 20000)
        self.assertIsNone(thresholds(None))
        self.assertEqual(phase(70000, None), 'unknown')
        explicit = thresholds(500000, compact_at=190000)
        self.assertLess(explicit['drain'], 190000)

    def test_many_small_calls_do_not_force_stop(self):
        m = {'context': 70000, 'calls': 1000}
        self.assertEqual(phase(m['context'], thresholds(475000)), 'work')

    def test_old_250k_stop_does_not_apply_to_measured_1m_window(self):
        self.assertEqual(phase(260000, thresholds(1000000)), 'work')
        self.assertEqual(phase(750000, thresholds(1000000)), 'checkpoint')
        self.assertEqual(phase(830000, thresholds(1000000)), 'handoff')

    def test_explicit_claude_environment_window_is_respected(self):
        with patch.dict(os.environ, {'CLAUDE_CODE_AUTO_COMPACT_WINDOW': '200k'}):
            n = configured_limit('claude', 'some-model', '/missing', '/missing')
        self.assertEqual(n, 200000)
        self.assertEqual(phase(180000, thresholds(1000000, n)), 'handoff')

    def test_packet_does_not_reload_superseded_current_block(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'task.md'
            p.write_text('TASK: test\nCURRENT: approved new direction\nOWNER WORDS:\nold discussion\nWORK: historical snapshot\nCURRENT: obsolete direction\n')
            with patch.object(session, 'task_path', return_value=p):
                text = session.packet(24)
            self.assertIn('approved new direction', text)
            # The old heading can be an index pointer, but never a loaded block.
            self.assertNotIn('\nCURRENT: obsolete direction\n', text)


class HandoffTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.patch = patch.object(session, 'STATE', self.root)
        self.patch.start()
        self.record = self.root / 'task.md'; self.record.write_text('CURRENT: maintain decision X\n')
        self.snap = {'branch': 'test', 'head': 'abc', 'dirty': ''}
        import hashlib, time
        self.state = {'session': 'old', 'status': 'rotate', 'worktree': str(self.root),
                      'task': 24, 'engine': 'codex', 'scope': 'test only', 'started': time.time(),
                      'max_hours': 8, 'max_rotations': 4, 'generation': 0,
                      'record': str(self.record), 'record_sha': hashlib.sha256(self.record.read_bytes()).hexdigest(),
                      'checkpoint': self.snap, 'next_action': 'verify X', 'baseline': self.snap}
        session.write(session.session_path('old'), self.state)
        session.write(session.lease_path(self.root), {'session': 'old', 'status': 'working'})

    def tearDown(self):
        self.patch.stop(); self.tmp.cleanup()

    def test_transfer_is_single_use_and_retires_old_worker(self):
        with patch.object(worker, 'snapshot', return_value=self.snap):
            child = worker.transfer(self.state, 'new')
            self.assertEqual(child['generation'], 1)
            self.assertEqual(session.read(session.lease_path(self.root))['session'], 'new')
            self.assertEqual(session.read(session.session_path('old'))['status'], 'rotated')
            with self.assertRaises(ValueError): worker.transfer(self.state, 'another')
        with patch.object(session, 'in_project', return_value=True):
            out, code = session.hook('codex', {'session_id': 'old', 'hook_event_name': 'PreToolUse'})
            self.assertEqual(code, 0)
            self.assertIn('additionalContext', out['hookSpecificOutput'])
            self.assertNotIn('decision', out)
            self.assertNotIn('permissionDecision', out['hookSpecificOutput'])

    def test_terminal_sessions_can_save_without_rearming_or_taking_lease(self):
        for engine in ('codex', 'claude'):
            for status in ('done', 'blocked', 'cancelled', 'rotate', 'rotated', 'working'):
                with self.subTest(engine=engine, status=status):
                    session.write(session.session_path('old'), {**self.state, 'status': status})
                    # Another worker owns the task, even for the stale "working" case.
                    session.write(session.lease_path(self.root), {'session': 'new', 'status': 'working'})
                    before = session.session_path('old').read_bytes()
                    lease_before = session.lease_path(self.root).read_bytes()
                    event = {'session_id': 'old', 'hook_event_name': 'PreToolUse',
                             'tool_name': 'Write', 'tool_input': {'file_path': str(self.root / 'owner-note.md')}}
                    with patch.object(session, 'in_project', return_value=True):
                        out, code = session.hook(engine, event)
                        again, repeated_code = session.hook(engine, event)
                    self.assertEqual(code, 0)
                    self.assertNotIn('decision', out)
                    self.assertNotIn('continue', out)
                    specific = out.get('hookSpecificOutput', {})
                    self.assertNotIn('permissionDecision', specific)
                    self.assertIn('latest direct owner request', specific['additionalContext'])
                    self.assertEqual((again, repeated_code), ({}, 0))
                    self.assertEqual(session.session_path('old').read_bytes(), before)
                    self.assertEqual(session.lease_path(self.root).read_bytes(), lease_before)

    def test_work_reminder_is_once_and_does_not_change_permissions_or_lifecycle(self):
        for engine in ('codex', 'claude'):
            sid = 'working-' + engine
            state = {**self.state, 'session':sid, 'status':'working'}
            session.write(session.session_path(sid), state)
            session.write(session.lease_path(self.root), {'session':sid, 'status':'working'})
            before = session.session_path(sid).read_bytes()
            lease_before = session.lease_path(self.root).read_bytes()
            with patch.object(session, 'in_project', return_value=True):
                event = {'session_id':sid, 'hook_event_name':'PreToolUse'}
                out, code = session.hook(engine, event)
                self.assertEqual(code, 0)
                self.assertEqual(set(out), {'hookSpecificOutput'})
                self.assertEqual(set(out['hookSpecificOutput']), {'hookEventName','additionalContext'})
                self.assertIn('continue that work in the same turn', out['hookSpecificOutput']['additionalContext'])
                self.assertEqual(session.hook(engine, event), ({}, 0))
                self.assertEqual(session.hook(engine, {**event,'hook_event_name':'Stop'}), ({}, 0))
                start, _ = session.hook(engine, {**event,'hook_event_name':'SessionStart'})
                self.assertLessEqual(len(start['hookSpecificOutput']['additionalContext']), 800)
            self.assertEqual(session.session_path(sid).read_bytes(), before)
            self.assertEqual(session.lease_path(self.root).read_bytes(), lease_before)

    def test_changed_git_or_record_cannot_launch_successor(self):
        with patch.object(worker, 'snapshot', return_value={**self.snap, 'head': 'changed'}):
            with self.assertRaises(ValueError): worker.validate_handoff(self.state)
        self.record.write_text('another worker changed it')
        with patch.object(worker, 'snapshot', return_value=self.snap):
            with self.assertRaises(ValueError): worker.validate_handoff(self.state)

    def test_cancelled_done_and_blocked_do_not_rotate(self):
        for status in ('cancelled', 'done', 'blocked', 'working'):
            with self.assertRaises(ValueError): worker.validate_handoff({**self.state, 'status': status})

    def test_existing_chain_has_no_generation_cap_and_expires_at_twelve_hours(self):
        now = 1000000
        s = {**self.state, 'started': now - 9 * 3600, 'generation': 100}
        with patch.object(worker, 'snapshot', return_value=self.snap), patch('worker.time.time', return_value=now):
            worker.validate_handoff(s)
            s['started'] = now - 12 * 3600 + 1
            worker.validate_handoff(s)
            s['started'] -= 1
            with self.assertRaisesRegex(ValueError, 'time budget'):
                worker.validate_handoff(s)

    def test_no_progress_prevents_restart(self):
        with patch.object(worker, 'snapshot', return_value=self.snap):
            s = {**self.state, 'previous_checkpoint': ['abc', self.state['record_sha'], 'verify X']}
            with self.assertRaises(ValueError): worker.validate_handoff(s)

    def test_precompact_engine_specific_contracts(self):
        with patch.object(session, 'in_project', return_value=True):
            c, _ = session.hook('codex', {'session_id': 'x', 'hook_event_name': 'PreCompact'})
            a, _ = session.hook('claude', {'session_id': 'x', 'hook_event_name': 'PreCompact'})
        self.assertFalse(c['continue'])
        self.assertEqual(a['decision'], 'block')

    def test_unrelated_repository_unaffected(self):
        with patch.object(session, 'in_project', return_value=False):
            self.assertEqual(session.hook('codex', {'hook_event_name': 'PreCompact'}), ({}, 0))

    def test_cancel_follows_transferred_chain_and_releases_lease(self):
        with patch.object(worker, 'snapshot', return_value=self.snap):
            worker.transfer(self.state, 'new')
        session.cancel_chain('old')
        self.assertEqual(session.read(session.session_path('new'))['status'], 'cancelled')
        self.assertEqual(session.read(session.lease_path(self.root))['status'], 'cancelled')

    def test_normal_source_exit_does_not_cancel_ready_handoff(self):
        with patch.object(session, 'in_project', return_value=True):
            session.hook('claude', {'session_id': 'old', 'hook_event_name': 'SessionEnd'})
        self.assertEqual(session.read(session.session_path('old'))['status'], 'rotate')

    def test_interrupted_source_cannot_rotate(self):
        with patch.object(session, 'in_project', return_value=True):
            session.hook('codex', {'session_id': 'old', 'hook_event_name': 'Interrupt'})
        self.assertEqual(session.read(session.session_path('old'))['status'], 'cancelled')
        with patch.object(worker, 'snapshot', return_value=self.snap):
            with self.assertRaises(ValueError): worker.transfer(self.state, 'new')

    def test_dirty_worktree_never_automatically_transfers(self):
        for dirty in ('M  staged.txt', '?? untracked-directory/'):
            s = {**self.state, 'checkpoint': {**self.snap, 'dirty': dirty}}
            with patch.object(worker, 'snapshot', return_value=s['checkpoint']):
                with self.assertRaises(ValueError): worker.validate_handoff(s)


if __name__ == '__main__':
    unittest.main()
