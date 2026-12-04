import argparse
import contextlib
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import context
import next_session as nxt
import session
import test_next_session as fixtures


class EarlyHandoffTests(unittest.TestCase):
    setUp = fixtures.NextSessionTests.setUp
    emit = fixtures.NextSessionTests.emit
    pressure = fixtures.NextSessionTests.pressure

    def bound(self, **extra):
        s = dict(session='source', engine='codex', task=24, worktree=str(self.code), scope='test only',
                 status='working', baseline=self.snap, auto_status='manual', **extra)
        session.write(session.session_path('source'), s)
        session.write(session.lease_path(self.code), {'session':'source', 'status':'working'})
        return s

    def test_manual_rescue_only_allows_explicit_codex_trigger(self):
        for engine, trigger in [('codex','manual'), ('codex','auto'), ('codex',None), ('claude','manual')]:
            out, code = session.hook(engine, {'session_id':'source', 'hook_event_name':'PreCompact', 'trigger':trigger})
            self.assertEqual(code, 0)
            if (engine, trigger) == ('codex', 'manual'):
                self.assertEqual(out, {})
            elif engine == 'claude':
                self.assertEqual(out['decision'], 'block')
            else:
                self.assertFalse(out['continue'])

    def test_bad_policy_file_keeps_automatic_compaction_blocked(self):
        with patch.object(session, 'ROOT', self.root):
            p=self.root/'tools/continuity/policy.json';p.parent.mkdir(parents=True);p.write_text('{bad json')
            out,_=session.hook('codex',{'session_id':'source','hook_event_name':'PreCompact','trigger':'auto'})
            self.assertFalse(out['continue'])

    def test_pending_large_tool_output_counts_before_model_response(self):
        trace = self.root/'usage.jsonl'
        self.emit(trace, 'event_msg', {'type':'token_count', 'info': {
            'last_token_usage':{'total_tokens':150000}, 'model_context_window':258400}})
        self.emit(trace, 'response_item', {'type':'function_call_output', 'output':'x'*90000})
        m = context.measure(trace, 'codex')
        self.assertGreaterEqual(m['pending_tokens'], 30000)
        self.assertEqual(context.phase(m['context']+m['pending_tokens'], context.thresholds(m['window'],engine='codex')), 'handoff')
        self.emit(trace, 'event_msg', {'type':'token_count', 'info': {'last_token_usage':{'total_tokens':180000}}})
        n = context.measure(trace, 'codex', m)
        self.assertEqual(n['pending_tokens'], 0)
        self.assertEqual(n['context'], 180000)

    def test_media_payload_is_not_mistaken_for_large_text_context(self):
        self.pressure(tokens=20000)
        content=[{'type':'image','mimeType':'image/png','data':'A'*900000},
                 {'type':'text','text':'The requested image is ready.'}]
        for output in (content,json.dumps({'content':content}),{'image_url':'data:image/png;base64,'+'A'*900000}):
            self.emit(self.source,'response_item',{'type':'function_call_output','output':output})
        measured=context.measure(self.source,'codex')
        self.assertLess(measured['pending_tokens'],500)
        self.assertEqual(context.phase(measured['context']+measured['pending_tokens'],
                         context.thresholds(measured['window'],engine='codex')),'work')

    def test_fresh_transcript_does_not_inherit_source_context(self):
        self.emit(self.source,'event_msg',{'type':'token_count','info':{'last_token_usage':{'total_tokens':240000},'model_context_window':258400}})
        old = context.measure(self.source,'codex')
        self.emit(self.child,'event_msg',{'type':'token_count','info':{'last_token_usage':{'total_tokens':20000},'model_context_window':258400}})
        fresh = context.measure(self.child,'codex',old)
        self.assertEqual(context.phase(fresh['context'],context.thresholds(fresh['window'],engine='codex')),'work')

    def test_workspace_policy_enables_only_live_owner_and_preserves_opt_out(self):
        self.bound()
        nxt.adopt_workspace_policy('source', self.source)
        state = session.read(session.session_path('source'))
        chain = state['app_chain']
        self.assertEqual(state['auto_status'], 'app_enabled')
        nxt.adopt_workspace_policy('source', self.source)
        self.assertEqual(session.read(session.session_path('source'))['app_chain'],chain)
        nxt.auto_control('source','off')
        nxt.adopt_workspace_policy('source', self.source)
        self.assertTrue(session.read(session.session_path('source'))['auto_disabled'])
        self.assertNotIn('app_chain',session.read(session.session_path('source')))
        for status in ('done','blocked','cancelled','rotated'):
            s=self.bound();s['status']=status;session.write(session.session_path('source'),s)
            nxt.adopt_workspace_policy('source',self.source)
            self.assertNotIn('app_chain',session.read(session.session_path('source')))

    def test_ready_rotate_cannot_end_without_confirmed_current_child(self):
        self.pressure()
        self.bound();nxt.adopt_workspace_policy('source',self.source)
        s=session.read(session.session_path('source'));s.update(status='rotate',ready_at=1,checkpoint=self.snap,record_sha=nxt.digest(self.record))
        session.write(session.session_path('source'),s)
        event={'session_id':'source','hook_event_name':'Stop','turn_id':'source-turn'}
        self.assertEqual(session.hook('codex',event)[0]['decision'],'block')
        r=nxt.prepare(24,'source',self.code,'test only','verify X');nxt.begin(r['request']);nxt.confirm(r['request'],'child','local')
        self.assertEqual(session.hook('codex',event),({},0))
        self.assertEqual(session.hook('codex',{**event,'turn_id':'new-turn'})[0]['decision'],'block')

    def test_unbound_research_gets_automatic_handoff_instructions(self):
        self.emit(self.source,'event_msg',{'type':'token_count','info':{'last_token_usage':{'total_tokens':190000},'model_context_window':258400}})
        event={'session_id':'source','hook_event_name':'PreToolUse','transcript_path':str(self.source)}
        first=session.hook('codex',event)[0]['hookSpecificOutput']['additionalContext']
        second=session.hook('codex',event)[0]['hookSpecificOutput']['additionalContext']
        self.assertIn('prepare-research',first)
        self.assertEqual(first,second)
        self.assertNotIn('ask',first.lower().replace('task',''))

    def research_record(self):
        self.pressure()
        p=session.STATE/'research/source/CURRENT.md';p.parent.mkdir(parents=True)
        p.write_text('CURRENT: research handoff\n## Objective\nPreserve the current owner-authorized naming research and pending question.\n'
                     '## Decisions\nOwner chose option A; rejected earlier near-copies. Keep exact source links and limits.\n'
                     '## Unfinished\nInvestigate the two remaining candidate collisions before recommending a title.\n'
                     '## Sources\nExisting evidence and source transcript stay available; no legal clearance has been claimed.\n')
        return p

    def test_research_transfer_preserves_notes_settings_and_exclusive_ownership(self):
        record=self.research_record()
        r=nxt.prepare_research('source',record,'name research','check collisions')
        self.assertEqual(r['kind'],'research')
        self.assertEqual(r['settings']['model'],self.ctx['model'])
        self.assertEqual(r['request'],nxt.prepare_research('source',record,'name research','check collisions')['request'])
        nxt.begin(r['request']);nxt.confirm(r['request'],'child','local')
        nxt.prepare_research('source',record,'name research','check collisions')
        self.assertEqual(session.hook('codex',{'session_id':'source','hook_event_name':'Stop','turn_id':'source-turn'}),({},0))
        self.assertFalse(nxt.activate(r['request'],'child',0))
        self.emit(self.source,'event_msg',{'type':'task_complete','turn_id':'source-turn'})
        self.assertTrue(nxt.activate(r['request'],'child',0))
        child=session.read(session.session_path('child'))
        self.assertEqual(child['record'],str(record))
        self.assertEqual(child['scope'],'name research')
        self.assertEqual(child['app_generation'],1)
        self.assertEqual(session.read(session.lease_path(record.parent))['session'],'child')
        self.assertFalse(session.lease_path(self.code).exists())
        with self.assertRaisesRegex(ValueError,'active turn'):
            nxt.prepare_research('source',record,'name research','check collisions')

    def test_changed_research_notes_block_activation(self):
        record=self.research_record();r=nxt.prepare_research('source',record,'research','continue')
        nxt.begin(r['request']);nxt.confirm(r['request'],'child','local')
        self.emit(self.source,'event_msg',{'type':'task_complete','turn_id':'source-turn'})
        record.write_text(record.read_text()+'New owner answer\n')
        with self.assertRaisesRegex(ValueError,'changed'):
            nxt.activate(r['request'],'child',0)

    def test_activation_rechecks_after_blocking_child_preflight(self):
        record=self.research_record();r=nxt.prepare_research('source',record,'research','continue')
        nxt.begin(r['request']);nxt.confirm(r['request'],'child','local')
        self.emit(self.source,'event_msg',{'type':'task_complete','turn_id':'source-turn'})
        def change(*args):
            self.emit(self.source,'event_msg',{'type':'task_started','turn_id':'new-owner-turn'})
        with patch.object(nxt,'app_preflight',change), self.assertRaisesRegex(ValueError,'another turn'):
            nxt.activate(r['request'],'child',0)
        self.assertFalse(session.session_path('child').exists())

    def test_launch_failure_releases_source_and_cancels_receipt(self):
        record=self.research_record();r=nxt.prepare_research('source',record,'research','continue')
        nxt.begin(r['request']);nxt.confirm(r['request'],'child','local')
        session.ready(argparse.Namespace(session='source',outcome='blocked',next_action='creation failed'))
        self.assertEqual(session.read(session.lease_path(record.parent))['status'],'blocked')
        self.emit(self.source,'event_msg',{'type':'task_complete','turn_id':'source-turn'})
        with self.assertRaisesRegex(ValueError,'cancelled'):
            nxt.activate(r['request'],'child',0)

    def test_fresh_resume_cannot_repeat_predecessor_handoff(self):
        self.bound(); nxt.adopt_workspace_policy('source', self.source)
        self.pressure(tokens=20000)
        args=argparse.Namespace(session='source',outcome='rotate',next_action='old handoff says rotate')
        with self.assertRaisesRegex(ValueError,'no current measured'):
            session.ready(args)
        self.assertEqual(session.read(session.session_path('source'))['status'],'working')
        args.owner_requested=True
        session.ready(args)
        r=nxt.prepare(24,'source',self.code,'test only','explicit owner request')
        self.assertEqual(r['status'],'prepared')

    def test_prepare_rechecks_current_chat_pressure(self):
        self.bound(); nxt.adopt_workspace_policy('source', self.source); self.pressure()
        session.ready(argparse.Namespace(session='source',outcome='rotate',next_action='remaining step'))
        self.pressure(tokens=20000)
        with self.assertRaisesRegex(ValueError,'no current measured'):
            nxt.prepare(24,'source',self.code,'test only','remaining step')

    def test_completed_unbound_research_can_stop_without_successor(self):
        self.pressure()
        event={'session_id':'source','hook_event_name':'Stop','transcript_path':str(self.source)}
        self.assertIn('finish-research',session.hook('codex',event)[0]['reason'])
        session.finish_research(argparse.Namespace(session='source',outcome='done',reason='All candidates researched'))
        self.assertEqual(session.hook('codex',event),({},0))
        self.assertFalse(session.lease_path(self.code).exists())
        self.assertFalse(nxt.reservation(session.STATE/'research/source').exists())
        session.reopen_research(argparse.Namespace(session='source',scope='Compare another candidate by owner request'))
        session.finish_research(argparse.Namespace(session='source',outcome='done',reason='Comparison complete'))
        self.assertEqual(session.hook('codex',event),({},0))

    def test_terminal_and_opted_out_research_does_not_rotate(self):
        record=self.research_record(); nxt.prepare_research('source',record,'research','continue')
        session.ready(argparse.Namespace(session='source',outcome='blocked',next_action='owner choice needed'))
        for event in ('PostToolUse','Stop'):
            self.assertEqual(session.hook('codex',{'session_id':'source','hook_event_name':event,
                             'transcript_path':str(self.source)}),({},0))
        session.reopen_research(argparse.Namespace(session='source',scope='research'))
        nxt.auto_control('source','off')
        out=session.hook('codex',{'session_id':'source','hook_event_name':'PostToolUse','transcript_path':str(self.source)})[0]
        self.assertNotIn('prepare-research',json.dumps(out))

    def test_bind_preserves_opt_out_and_manual_disables_chain(self):
        args=argparse.Namespace(session='source',task=24,engine='codex',worktree=str(self.code),scope='test only',auto=False,manual=False)
        self.bound();nxt.adopt_workspace_policy('source',self.source);nxt.auto_control('source','off')
        session.bind(args)
        self.assertTrue(session.read(session.session_path('source'))['auto_disabled'])
        nxt.auto_control('source','on');args.manual=True;session.bind(args)
        self.assertEqual(session.read(session.session_path('source'))['auto_status'],'manual')

    def test_default_adoption_defers_for_pending_manual_receipt(self):
        self.bound(); r=nxt.prepare(24,'source',self.code,'test only','continue',owner_requested=True)
        nxt.adopt_workspace_policy('source',self.source)
        self.assertNotIn('app_chain',session.read(session.session_path('source')))
        self.assertIsNone(r.get('app_chain'))

    def test_default_chain_keeps_latest_owner_selected_model(self):
        self.bound();nxt.adopt_workspace_policy('source',self.source);self.pressure()
        self.emit(self.source,'turn_context',{**self.ctx,'model':'gpt-6-astra','effort':'xhigh'})
        session.ready(argparse.Namespace(session='source',outcome='rotate',next_action='continue'))
        r=nxt.prepare(24,'source',self.code,'test only','continue')
        self.assertEqual((r['settings']['model'],r['settings']['effort']),('gpt-6-astra','xhigh'))

    def test_compaction_guard_ignores_corrupt_session_and_rejects_bad_boolean(self):
        p=session.session_path('source');p.parent.mkdir(parents=True);p.write_text('{bad json')
        event={'session_id':'source','hook_event_name':'PreCompact','trigger':'auto'}
        self.assertFalse(session.hook('codex',event)[0]['continue'])
        with patch.object(session,'policy',return_value={'codex_manual_compaction':'false'}):
            self.assertFalse(session.hook('codex',{**event,'trigger':'manual'})[0]['continue'])

    def test_compaction_guard_failure_still_blocks(self):
        event={'session_id':'source','hook_event_name':'PreCompact','trigger':'auto'}
        out=io.StringIO()
        with patch('sys.argv',['session.py','hook','--engine','codex']), patch('sys.stdin',io.StringIO(json.dumps(event))), \
                patch.object(session,'hook',side_effect=OSError('broken registry')), contextlib.redirect_stdout(out):
            session.main()
        self.assertFalse(json.loads(out.getvalue())['continue'])

    def test_opt_out_cancels_each_pending_stage_and_restores_manual_work(self):
        for status in ('prepared','creating','created'):
            with self.subTest(status=status):
                self.bound(); nxt.adopt_workspace_policy('source',self.source);self.pressure()
                session.ready(argparse.Namespace(session='source',outcome='rotate',next_action='continue'))
                r=nxt.prepare(24,'source',self.code,'test only','continue')
                if status in ('creating','created'): nxt.begin(r['request'])
                if status == 'created': nxt.confirm(r['request'],'child','local')
                nxt.auto_control('source','off')
                state=session.read(session.session_path('source'))
                self.assertEqual((state['status'],state['auto_status']),('working','manual'))
                self.assertEqual(state['continuation_mode'],'manual')
                self.assertEqual(session.read(nxt.request_path(r['request']))['status'],'cancelled')
                self.assertEqual(session.read(session.lease_path(self.code))['session'],'source')
                self.assertEqual(nxt.prepare(24,'source',self.code,'test only','direct request',owner_requested=True)['status'],'prepared')
                nxt.cancel(session.read(nxt.reservation(self.code))['request'])

    def test_missing_settings_does_not_suppress_context_warning(self):
        self.bound();self.pressure()
        self.emit(self.source,'turn_context',{'turn_id':'source-turn'})
        out=session.hook('codex',{'session_id':'source','hook_event_name':'PostToolUse','transcript_path':str(self.source)})[0]
        self.assertIn('CONTEXT HANDOFF',json.dumps(out))
        self.assertIn('not measured',json.dumps(out))
        self.assertEqual(session.read(session.metrics_path('source'))['phase'],'handoff')

    def test_corrupt_rotation_receipt_blocks_stop_and_can_record_blocker(self):
        self.bound();nxt.adopt_workspace_policy('source',self.source);self.pressure()
        session.ready(argparse.Namespace(session='source',outcome='rotate',next_action='continue'))
        session.write(nxt.reservation(self.code),{'broken':'no request'})
        event={'session_id':'source','hook_event_name':'Stop'}
        out=io.StringIO()
        with patch('sys.argv',['session.py','hook','--engine','codex']),patch('sys.stdin',io.StringIO(json.dumps(event))),contextlib.redirect_stdout(out):
            session.main()
        self.assertEqual(json.loads(out.getvalue())['decision'],'block')
        session.ready(argparse.Namespace(session='source',outcome='blocked',next_action='Receipt damaged; requires reconciliation'))
        self.assertEqual(session.hook('codex',event),({},0))

    def test_manual_successor_needs_new_direct_request_to_create_again(self):
        r=nxt.prepare(24,'source',self.code,'test only','continue',owner_requested=True)
        nxt.begin(r['request']);nxt.confirm(r['request'],'child','local')
        self.emit(self.source,'event_msg',{'type':'task_complete','turn_id':'source-turn'})
        nxt.activate(r['request'],'child',0);self.pressure('child',20000)
        self.emit(self.child,'event_msg',{'type':'task_started','turn_id':'child-turn'})
        with self.assertRaisesRegex(ValueError,'direct owner request'):
            nxt.prepare(24,'child',self.code,'test only','old handoff')
        self.assertEqual(session.read(session.session_path('child'))['status'],'working')

    def test_small_configured_threshold_still_has_early_handoff(self):
        lim=context.thresholds(258400,compact_at=10000,engine='codex')
        self.assertLess(lim['warn'],lim['drain']);self.assertLess(lim['drain'],lim['ceiling'])
        self.assertEqual(context.phase(9999,lim),'handoff')

    def test_creation_preflight_requires_trusted_stop_hook(self):
        from worker import check_hooks
        hooks=[{'command':'python tools/continuity/session.py hook','eventName':event,
                'enabled':True,'trustStatus':'trusted'} for event in ('PreCompact','PostToolUse','PreToolUse','Interrupt')]
        class Client:
            def call(self,*args): return {'data':[{'hooks':hooks}]}
        with self.assertRaisesRegex(ValueError,'not all trusted'):
            check_hooks(Client(),self.code)
        hooks.append({**hooks[0],'eventName':'Stop'})
        check_hooks(Client(),self.code)


if __name__ == '__main__':
    unittest.main()
