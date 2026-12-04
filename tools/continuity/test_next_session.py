import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import session
import context
import next_session as nxt


class NextSessionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.code = self.root/'code'; self.code.mkdir()
        self.record = self.root/'task.md'; self.record.write_text('TASK: fixture\nCURRENT: owner answer X; rejected Y\n')
        self.snap = {'branch': 'fixture', 'head': 'abc', 'dirty': '', 'dirty_fingerprint': 'empty'}
        self.ctx = {'turn_id': 'source-turn', 'model': 'gpt-6.1-sol', 'effort': 'medium',
                    'approval_policy': 'never', 'sandbox_policy': {'type': 'read-only'}}
        self.source = self.root/'source.jsonl'; self.child = self.root/'child.jsonl'
        self.emit(self.source, 'turn_context', self.ctx)
        self.emit(self.source, 'event_msg', {'type':'task_started','turn_id':'source-turn'})
        self.emit(self.child, 'turn_context', {**self.ctx, 'turn_id':'child-turn'})
        for obj, name, value in [(session,'STATE',self.root/'state'), (session,'RECORDS',self.root),
                                (session,'task_path',lambda n:self.record),
                                (session,'snapshot',lambda p:dict(self.snap)),
                                (session,'git',lambda p,*a: '' if a[0]=='status' else '/repo/.git'),
                                (session,'in_project',lambda p:True),
                                (nxt,'app_preflight',lambda *args:None),
                                (nxt,'source_info',lambda sid:{'path':str(self.source if sid=='source' else self.child),'cwd':str(self.code),'modelProvider':'openai'})]:
            p=patch.object(obj,name,value);p.start();self.addCleanup(p.stop)

    def emit(self,path,kind,payload):
        with path.open('a') as f:f.write(json.dumps({'type':kind,'payload':payload})+'\n')

    def pressure(self, sid='source', tokens=190000):
        path = self.source if sid == 'source' else self.child
        self.emit(path, 'event_msg', {'type':'token_count', 'info': {
            'last_token_usage': {'total_tokens':tokens}, 'model_context_window':258400}})
        m = context.measure(path, 'codex')
        limits = context.thresholds(m['window'], engine='codex')
        m.update(engine='codex', phase=context.phase(m['context'], limits), limits=limits,
                 transcript=str(path), measured_at=time.time())
        session.write(session.metrics_path(sid), m)

    def prepare(self):
        return nxt.prepare(24,'source',self.code,'test only','verify X', owner_requested=True)

    def created(self):
        r=self.prepare();nxt.begin(r['request']);return nxt.confirm(r['request'],'child','local')

    def finish(self):
        self.emit(self.source,'event_msg',{'type':'task_complete','turn_id':'source-turn'})

    def test_waits_for_source_and_confirms_without_auto_restart(self):
        r=self.created()
        self.assertFalse(nxt.activate(r['request'],'child',0))
        self.assertFalse(session.session_path('child').exists())
        self.finish()
        self.assertTrue(nxt.activate(r['request'],'child',0))
        child=session.read(session.session_path('child'))
        self.assertEqual(child['auto_status'],'manual')
        self.assertEqual(child['scope'],'test only')
        self.assertEqual(session.read(session.lease_path(self.code))['session'],'child')
        self.assertTrue(nxt.activate(r['request'],'child',0))

    def test_unconfirmed_chat_cannot_start(self):
        r=self.prepare();self.finish()
        self.assertFalse(nxt.activate(r['request'],'child',0))
        self.assertFalse(session.session_path('child').exists())

    def test_activated_receipt_cannot_restart_a_stopped_child(self):
        r=self.created();self.finish();nxt.activate(r['request'],'child',0)
        child=session.read(session.session_path('child'))
        for status in ('done','blocked','cancelled','rotated'):
            session.write(session.session_path('child'),{**child,'status':status})
            with self.assertRaisesRegex(ValueError,'no longer'):nxt.activate(r['request'],'child',0)
        session.write(session.session_path('child'),child)
        session.write(session.lease_path(self.code),{'session':'other','status':'working'})
        with self.assertRaisesRegex(ValueError,'no longer'):nxt.activate(r['request'],'child',0)

    def test_numbered_title_uses_up_to_three_task_words_and_survives_creation(self):
        self.record = self.record.rename(self.root / 'pit-crew-tyre-stock.md')
        req = self.prepare()
        expected = f'Mad 24 · Pit Crew Tyre · next {req["request"][:8]}'
        self.assertEqual(nxt.output(req)['title'], expected)
        self.assertEqual(nxt.output(nxt.begin(req['request']))['title'], expected)
        self.assertEqual(nxt.output(nxt.confirm(req['request'], 'child', 'local'))['title'], expected)

    def test_duplicate_request_and_creation_attempt_are_single_use(self):
        r=self.prepare();self.assertEqual(r['request'],self.prepare()['request'])
        nxt.begin(r['request'])
        with self.assertRaises(ValueError):nxt.begin(r['request'])
        nxt.confirm(r['request'],'child','local')
        self.assertEqual(nxt.confirm(r['request'],'child','local')['child'],'child')
        with self.assertRaises(ValueError):nxt.confirm(r['request'],'other','local')

    def test_pending_cancel_does_not_create_or_activate_worker(self):
        r=self.created();self.finish();nxt.cancel(r['request'])
        with self.assertRaises(ValueError):nxt.activate(r['request'],'child',0)
        self.assertFalse(session.session_path('child').exists())
        self.assertNotEqual(self.prepare()['request'],r['request'])

    def test_interrupt_blocks_activation(self):
        r=self.created();self.emit(self.source,'event_msg',{'type':'turn_aborted','turn_id':'source-turn'})
        with self.assertRaisesRegex(ValueError,'interrupted'):nxt.activate(r['request'],'child',0)

    def test_new_source_turn_blocks_activation(self):
        r=self.created();self.finish();self.emit(self.source,'event_msg',{'type':'task_started','turn_id':'new-turn'})
        with self.assertRaisesRegex(ValueError,'another turn'):nxt.activate(r['request'],'child',0)

    def test_changed_record_or_git_blocks_activation(self):
        r=self.created();self.finish();original=self.record.read_text();self.record.write_text(original+'new owner answer')
        with self.assertRaisesRegex(ValueError,'changed'):nxt.activate(r['request'],'child',0)
        self.record.write_text(original);self.snap['head']='changed'
        with self.assertRaisesRegex(ValueError,'changed'):nxt.activate(r['request'],'child',0)

    def test_settings_mismatch_does_not_broaden_permissions(self):
        r=self.created();self.finish()
        self.emit(self.child,'turn_context',{**self.ctx,'turn_id':'child-turn','sandbox_policy':{'type':'danger-full-access'}})
        with self.assertRaisesRegex(ValueError,'settings differ'):nxt.activate(r['request'],'child',0)
        self.assertFalse(session.session_path('child').exists())

    def test_full_access_profile_label_is_equivalent_for_existing_receipts(self):
        self.ctx.update(sandbox_policy={'type':'danger-full-access'},
                        permission_profile={'type':'disabled'})
        self.emit(self.source, 'turn_context', self.ctx)
        r = self.created(); self.finish()
        self.emit(self.child, 'turn_context', {**self.ctx,
                  'active_permission_profile': {'id': ':danger-full-access'}})
        self.assertTrue(nxt.activate(r['request'], 'child', 0))
        self.assertEqual(session.read(session.lease_path(self.code))['session'], 'child')
        # Raw receipt evidence is retained.
        self.assertIsNone(session.read(nxt.request_path(r['request']))['settings']['active_permission_profile'])

    def test_source_profile_label_can_appear_after_prepare(self):
        self.ctx.update(sandbox_policy={'type':'danger-full-access'},
                        permission_profile={'type':'disabled'})
        self.emit(self.source, 'turn_context', self.ctx)
        self.emit(self.child, 'turn_context', self.ctx)
        r = self.created()
        self.emit(self.source, 'turn_context', {**self.ctx,
                  'active_permission_profile': {'id': ':danger-full-access'}})
        self.finish()
        self.assertTrue(nxt.activate(r['request'], 'child', 0))

    def test_real_setting_changes_report_the_field_and_preserve_lease(self):
        self.ctx.update(sandbox_policy={'type':'danger-full-access'},
                        permission_profile={'type':'disabled'})
        self.emit(self.source, 'turn_context', self.ctx)
        r = self.created(); self.finish()
        cases = {'model':'other-model', 'effort':'high', 'approval_policy':'on-request',
                 'approvals_reviewer':'guardian', 'sandbox_policy':{'type':'read-only'},
                 'permission_profile':{'type':'named','name':'custom'},
                 'active_permission_profile':{'id':'custom'}, 'disabled_plugin_ids':['plugin']}
        for key, value in cases.items():
            with self.subTest(key=key):
                self.emit(self.child, 'turn_context', {**self.ctx, key:value})
                with self.assertRaisesRegex(ValueError, key + ': expected .*observed'):
                    nxt.activate(r['request'], 'child', 0)
                self.assertFalse(session.session_path('child').exists())
                self.assertNotEqual(session.read(session.lease_path(self.code)).get('session'), 'child')

    def test_profile_alias_is_not_ignored_with_other_policy(self):
        r = self.created(); self.finish()
        self.emit(self.child, 'turn_context', {**self.ctx,
                  'active_permission_profile': {'id': ':danger-full-access'}})
        with self.assertRaisesRegex(ValueError, 'active_permission_profile: expected'):
            nxt.activate(r['request'], 'child', 0)

    def test_source_new_turn_during_child_rpc_blocks_activation(self):
        r=self.created();self.finish()
        def child_info(sid):
            self.emit(self.source,'event_msg',{'type':'task_started','turn_id':'new-turn'})
            return {'path':str(self.child)}
        with patch.object(nxt,'source_info',child_info):
            with self.assertRaisesRegex(ValueError,'another turn'):nxt.activate(r['request'],'child',0)
        self.assertFalse(session.session_path('child').exists())

    def test_record_change_during_child_rpc_blocks_activation(self):
        r=self.created();self.finish()
        def child_info(sid):
            self.record.write_text('CURRENT: updated owner answer')
            return {'path':str(self.child)}
        with patch.object(nxt,'source_info',child_info):
            with self.assertRaisesRegex(ValueError,'changed'):nxt.activate(r['request'],'child',0)
        self.assertFalse(session.session_path('child').exists())

    def test_other_lease_is_not_taken(self):
        r=self.created();self.finish()
        session.write(session.lease_path(self.code),{'session':'other','status':'working'})
        with self.assertRaisesRegex(ValueError,'Another worker'):nxt.activate(r['request'],'child',0)
        self.assertEqual(session.read(session.lease_path(self.code))['session'],'other')

    def test_dirty_worktree_and_running_watcher_refused(self):
        self.snap['dirty']='?? diagnostics/'
        with self.assertRaisesRegex(ValueError,'Commit'):self.prepare()
        self.snap['dirty']=''
        session.write(session.session_path('source'),{'task':24,'worktree':str(self.code),'auto_status':'armed'})
        with self.assertRaisesRegex(ValueError,'watcher'):self.prepare()

    def test_lifecycle_partial_and_incremental(self):
        a=nxt.lifecycle(self.source)
        with self.source.open('ab') as f:f.write(b'{"type":')
        b=nxt.lifecycle(self.source,a)
        self.assertEqual(a,b)
        with self.source.open('ab') as f:f.write(b'"event_msg","payload":{"type":"task_complete","turn_id":"source-turn"}}\n')
        c=nxt.lifecycle(self.source,b)
        self.assertEqual(c['event'],'task_complete')
        self.assertGreater(c['offset'],b['offset'])

    def test_child_cannot_use_another_receipt(self):
        r=self.created();self.finish()
        with self.assertRaises(ValueError):nxt.activate(r['request'],'wrong-child',0)



class AppChainTests(NextSessionTests):
    def enable(self):
        self.pressure()
        session.write(session.session_path('source'), dict(session='source', engine='codex', task=24,
            worktree=str(self.code), scope='test only', status='working', auto_status='manual'))
        session.write(session.lease_path(self.code), dict(session='source', status='working'))
        nxt.auto_control('source', 'on')
        s=session.read(session.session_path('source'))
        s.update(status='rotate', checkpoint=self.snap, record_sha=nxt.digest(self.record))
        session.write(session.session_path('source'),s)
        return s

    def test_app_chain_inherits_and_off_stops_descendants(self):
        self.enable();r=self.created();self.finish()
        self.assertIn('without asking again',nxt.successor_prompt(r))
        self.assertTrue(nxt.activate(r['request'],'child',0))
        child=session.read(session.session_path('child'))
        self.assertEqual(child['app_generation'],1)
        self.assertEqual(child['auto_status'],'app_enabled')
        nxt.auto_control('source','off')
        with self.assertRaisesRegex(ValueError,'disabled'):nxt.auto_authority(child)

    def test_off_prevents_begin_and_activation(self):
        self.enable();r=self.prepare();nxt.auto_control('source','off')
        with self.assertRaisesRegex(ValueError,'cancelled'):nxt.begin(r['request'])
        self.assertEqual(session.read(nxt.request_path(r['request']))['status'],'cancelled')

    def test_off_after_creation_prevents_activation(self):
        self.enable();r=self.created();self.finish();nxt.auto_control('source','off')
        with self.assertRaisesRegex(ValueError,'cancelled'):nxt.activate(r['request'],'child',0)
        self.assertFalse(session.session_path('child').exists())

    def test_existing_chain_has_no_generation_cap_and_expires_at_twelve_hours(self):
        s = self.enable()
        s['app_generation'] = 100
        session.write(session.session_path('source'), s)
        c = session.read(nxt.auto_path(s['app_chain']))
        now = 1000000
        c.update(started=now - 9 * 3600, max_rotations=4, max_hours=8)
        session.write(nxt.auto_path(c['chain']), c)
        with patch('next_session.time.time', return_value=now):
            nxt.auto_authority(s)
            status = nxt.auto_control('source', 'status')
            self.assertIsNone(status['max_rotations'])
            self.assertEqual(status['max_hours'], 12)
            c['started'] = now - 12 * 3600 + 1
            session.write(nxt.auto_path(c['chain']), c)
            nxt.auto_authority(s)
            c['started'] -= 1
            session.write(nxt.auto_path(c['chain']), c)
            with self.assertRaisesRegex(ValueError, 'time budget'):
                nxt.auto_authority(s)

    def test_time_budget_and_no_progress(self):
        s=self.enable()
        s['app_previous_head']=self.snap['head'];s['app_previous_record']=nxt.digest(self.record)
        session.write(session.session_path('source'),s)
        with self.assertRaisesRegex(ValueError,'no progress'):self.prepare()
        c=session.read(nxt.auto_path(s['app_chain']));c['started']=0;session.write(nxt.auto_path(c['chain']),c)
        with self.assertRaisesRegex(ValueError,'time budget'):self.prepare()

    def test_scope_and_ready_required(self):
        s=self.enable()
        with self.assertRaisesRegex(ValueError,'scope'):nxt.prepare(24,'source',self.code,'other scope','step')
        s['status']='working';session.write(session.session_path('source'),s)
        with self.assertRaisesRegex(ValueError,'ready'):self.prepare()

    def test_stopped_owner_cannot_enable(self):
        s=self.enable();s['status']='done';session.write(session.session_path('source'),s)
        with self.assertRaisesRegex(ValueError,'active'):nxt.auto_control('source','on')

    def test_interrupt_before_begin(self):
        self.enable();r=self.prepare()
        self.emit(self.source,'event_msg',{'type':'turn_aborted','turn_id':'source-turn'})
        with self.assertRaisesRegex(ValueError,'interrupted'):nxt.begin(r['request'])


    def test_enabling_refuses_pending_manual_receipt(self):
        session.write(session.session_path('source'), dict(session='source', engine='codex', task=24,
            worktree=str(self.code), scope='test only', status='working', auto_status='manual'))
        session.write(session.lease_path(self.code), dict(session='source', status='working'))
        self.prepare()
        with self.assertRaisesRegex(ValueError,'pending'):nxt.auto_control('source','on')
        self.assertNotIn('app_chain',session.read(session.session_path('source')))

    def test_failed_preflight_does_not_enable(self):
        session.write(session.session_path('source'), dict(session='source', engine='codex', task=24,
            worktree=str(self.code), scope='test only', status='working', auto_status='manual'))
        session.write(session.lease_path(self.code), dict(session='source', status='working'))
        with patch.object(nxt,'app_preflight',side_effect=ValueError('hooks missing')):
            with self.assertRaisesRegex(ValueError,'hooks missing'):nxt.auto_control('source','on')
        self.assertEqual(session.read(session.session_path('source'))['auto_status'],'manual')


    def test_two_successors_keep_chain_then_completion_stops(self):
        self.enable();r=self.created();self.finish();nxt.activate(r['request'],'child',0)
        c=session.read(session.session_path('child'))
        self.snap['head']='second-commit'
        self.record.write_text('CURRENT: second step complete')
        c.update(status='rotate', checkpoint=dict(self.snap),record_sha=nxt.digest(self.record))
        session.write(session.session_path('child'),c)
        self.pressure('child')
        self.emit(self.child,'event_msg',{'type':'task_started','turn_id':'child-turn'})
        grand=self.root/'grand.jsonl'
        self.emit(grand,'turn_context',{**self.ctx,'turn_id':'grand-turn'})
        def info(sid):
            return {'path':str(self.child if sid=='child' else grand),'cwd':str(self.code),'modelProvider':'openai'}
        with patch.object(nxt,'source_info',info):
            r2=nxt.prepare(24,'child',self.code,'test only','finish fixture')
            nxt.begin(r2['request']);nxt.confirm(r2['request'],'grand','local')
            self.emit(self.child,'event_msg',{'type':'task_complete','turn_id':'child-turn'})
            self.assertTrue(nxt.activate(r2['request'],'grand',0))
        g=session.read(session.session_path('grand'))
        self.assertEqual(g['app_chain'],c['app_chain'])
        self.assertEqual(g['app_generation'],2)
        g['status']='done';session.write(session.session_path('grand'),g)
        with self.assertRaisesRegex(ValueError,'stopped'):nxt.auto_authority(g)


    def test_owner_model_override_preserves_source_checks_and_child_model(self):
        self.enable()
        state=session.read(session.session_path('source'))
        chain=session.read(nxt.auto_path(state['app_chain']))
        chain.update(model='gpt-6.1-sol',effort='high',settings_pinned=True)
        self.emit(self.source,'turn_context',{**self.ctx,'model':'gpt-6-astra'})
        session.write(nxt.auto_path(chain['chain']),chain)
        r=self.created();self.finish()
        self.assertEqual(r['settings']['effort'],'high')
        self.assertEqual(r['source_settings']['effort'],'medium')
        self.assertEqual(r['source_settings']['model'],'gpt-6-astra')
        self.assertEqual(r['settings']['model'],'gpt-6.1-sol')
        with self.assertRaisesRegex(ValueError,'settings differ'):nxt.activate(r['request'],'child',0)
        self.emit(self.child,'turn_context',{**self.ctx,'turn_id':'child-turn','effort':'high'})
        self.assertTrue(nxt.activate(r['request'],'child',0))

    def test_child_waits_for_first_hook_measurement(self):
        self.enable();r=self.created();self.finish()
        with patch.object(nxt,'app_preflight',side_effect=nxt.HookTelemetryPending('pending')):
            self.assertFalse(nxt.activate(r['request'],'child',0))
        self.assertFalse(session.session_path('child').exists())
        self.assertTrue(nxt.activate(r['request'],'child',0))

if __name__=="__main__":unittest.main()
