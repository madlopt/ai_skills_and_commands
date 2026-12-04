#!/usr/bin/env python3
"""One owner-requested fresh Codex chat: prepare, confirm app creation, activate.

This script never creates a chat or starts a model. mad-next uses the app's
create_thread tool after prepare. Activation waits for the source turn to finish.
"""
import sys
if sys.version_info < (3, 11):                                   # the system python3 of macOS can be older
    sys.exit('The mad- commands need Python 3.11 or newer; this is Python %d.%d. '
             'Install a newer one (on macOS: brew install python) and run the command with it.' % sys.version_info[:2])
import argparse
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import sys
import time
import uuid

import session
from rpc import Client

POLICY_KEYS = ('approval_policy', 'approvals_reviewer', 'sandbox_policy',
               'permission_profile', 'active_permission_profile', 'disabled_plugin_ids')


def base():
    return session.STATE / 'manual-next'


def request_path(rid):
    return base() / (session.ident(rid) + '.json')


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


@contextlib.contextmanager
def locked(worktree):
    # Same lock as automatic transfer/bind: neither can steal the worktree mid-check.
    lp = session.lease_path(worktree)
    lp.parent.mkdir(parents=True, exist_ok=True)
    with lp.with_suffix('.lock').open('w') as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield lp


def auto_path(chain):
    return base() / 'chains' / (session.ident(chain) + '.json')


class HookTelemetryPending(ValueError):
    pass


def app_preflight(sid, worktree):
    # A daemon read is useful for local persisted telemetry but is NOT proof
    # that this daemon owns the desktop chat. Require actual source hook output.
    info = source_info(sid)
    telemetry = session.read(session.metrics_path(sid))
    if (telemetry.get('transcript') != info.get('path') or
            time.time() - telemetry.get('measured_at', 0) > 300 or
            not telemetry.get('window')):
        raise HookTelemetryPending('Recent measured context-hook output is required from the source app chat')
    from worker import check_hooks
    c = Client()
    try:
        check_hooks(c, worktree)  # shared configured trust, plus app execution evidence above
    finally:
        c.close()


def agy_transcript_path(sid):
    m = session.read(session.metrics_path(sid))
    if m.get('transcript') and Path(m['transcript']).is_file():
        return Path(m['transcript'])
    app_dir = Path(os.environ.get('ANTIGRAVITY_APP_DATA_DIR', str(Path.home() / '.gemini/antigravity-cli')))
    candidate = app_dir / 'brain' / session.ident(sid) / '.system_generated/logs/transcript.jsonl'
    if candidate.is_file():
        return candidate
    raise ValueError('Antigravity source transcript is unavailable locally; use the saved manual resume prompt')


def agy_model(path):
    model = None
    try:
        with Path(path).open('rb') as f:
            for raw in f:
                try:
                    item = json.loads(raw)
                except ValueError:
                    continue
                if item.get('type') == 'PLANNER_RESPONSE' and item.get('model'):
                    model = item['model']
    except OSError:
        pass
    return model or os.environ.get('ANTIGRAVITY_MODEL') or 'pro'


def agy_source_complete(sid, ready_at):
    stopped = session.read(session.agy_stopped_path(sid))
    if stopped and stopped.get('stopped_at', 0) >= (ready_at or 0):
        return True
    if os.environ.get('ANTIGRAVITY_LS_ADDRESS') and os.environ.get('ANTIGRAVITY_CSRF_TOKEN'):
        try:
            from agy_next import call_service
            conv = call_service('GetConversation', {'conversationId': sid}, timeout=5)
            state = (conv.get('state') or {}).get('runState')
            if state == 'RUN_STATE_IDLE':
                return True
        except Exception:
            pass
    return False


def agy_auto_control(sid, mode, model=None):
    """Enable, disable, or inspect Antigravity automatic conversation recreation."""
    with session.locked_session(sid) as (s, lp):
        if not s or s.get('engine') != 'antigravity':
            raise ValueError('A bound Antigravity session is required')
        chain_id = s.get('app_chain')
        chain = session.read(auto_path(chain_id)) if chain_id else {}
        if mode == 'on':
            if s.get('status') != 'working' or session.read(lp).get('session') != sid:
                raise ValueError('Enable only the active task owner')
            pending = session.read(reservation(s['worktree']))
            receipt = session.read(request_path(pending['request'])) if pending else {}
            if receipt.get('status') in ('prepared', 'creating', 'created'):
                raise ValueError('A handoff receipt is pending; finish or cancel it before enabling')
            if not chain or not chain.get('enabled'):
                chain_id = uuid.uuid4().hex
                chain = dict(chain=chain_id, enabled=True, task=s['task'], worktree=s['worktree'],
                             scope=s['scope'], started=time.time(), max_rotations=None, max_hours=session.MAX_CHAIN_HOURS,
                             engine='antigravity')
                session.write(auto_path(chain_id), chain)
                s.update(app_chain=chain_id, app_generation=0)
            if model is not None:
                chain.update(model=model, settings_pinned=True)
                session.write(auto_path(chain_id), chain)
            elif 'model' not in chain:
                try:
                    measured_model = agy_model(agy_transcript_path(sid))
                except ValueError:
                    measured_model = os.environ.get('ANTIGRAVITY_MODEL') or 'pro'
                chain.update(model=measured_model, settings_pinned=False)
                session.write(auto_path(chain_id), chain)
            s.update(auto_status=session.AGY_AUTO, continuation_mode='agy', auto_disabled=False)
            s.pop('watcher_error', None)
            session.write(session.session_path(sid), s)
        elif mode == 'off':
            if chain:
                chain['enabled'] = False
                session.write(auto_path(chain_id), chain)
            s['auto_status'] = 'manual'
            s['continuation_mode'] = 'manual'
            s['auto_disabled'] = True
            s.pop('app_chain', None)
            pending = session.read(reservation(s['worktree']))
            receipt = session.read(request_path(pending['request'])) if pending else {}
            if receipt.get('source') == sid and receipt.get('status') in ('prepared', 'creating', 'created'):
                receipt['status'] = 'cancelled'
                session.write(request_path(receipt['request']), receipt)
            if s.get('status') == 'rotate' and not s.get('successor') and session.read(lp).get('session') == sid:
                s['status'] = 'working'
                s.pop('handoff_owner_requested', None)
                session.write(lp, {'session': sid, 'status': 'working', 'task': s['task']})
            session.write(session.session_path(sid), s)
        return dict(session=sid, engine='antigravity', mode='agy' if chain.get('enabled') else 'manual',
                    chain=chain_id, generation=s.get('app_generation', 0),
                    max_rotations=None, max_hours=session.MAX_CHAIN_HOURS if chain else None,
                    model=chain.get('model'))


def auto_control(sid, mode, model=None, effort=None):
    """Explicit owner opt-in; same worktree lock as prepare/activate/cancel."""
    if (model is None) != (effort is None):
        raise ValueError('Specify both owner-selected model and effort')
    with session.locked_session(sid) as (s, lp):
        if not s or s.get('engine') != 'codex':
            raise ValueError('A bound Codex session is required')
        chain_id = s.get('app_chain')
        chain = session.read(auto_path(chain_id)) if chain_id else {}
        if mode == 'on':
            if s.get('status') != 'working' or session.read(lp).get('session') != sid:
                raise ValueError('Enable only the active task owner')
            if s.get('auto_status') in ('armed', 'requested'):
                raise ValueError('A native watcher may be active; reconcile before enabling app continuation')
            app_preflight(sid, s['worktree'])
            pending = session.read(reservation(s['worktree']))
            receipt = session.read(request_path(pending['request'])) if pending else {}
            if receipt.get('status') in ('prepared', 'creating', 'created'):
                raise ValueError('A handoff receipt is pending; finish or cancel it before enabling')
            if not chain or not chain.get('enabled'):
                chain_id = uuid.uuid4().hex
                chain = dict(chain=chain_id, enabled=True, task=s['task'], worktree=s['worktree'],
                             scope=s['scope'], started=time.time(), max_rotations=None, max_hours=session.MAX_CHAIN_HOURS)
                session.write(auto_path(chain_id), chain)
                s.update(app_chain=chain_id, app_generation=0)
            if model is not None:
                chain.update(model=model, effort=effort, settings_pinned=True)
                session.write(auto_path(chain_id), chain)
            elif 'model' not in chain:
                measured = settings(lifecycle(source_info(sid)['path']))
                chain.update(model=measured['model'], effort=measured['effort'])
                chain['settings_pinned'] = False
                session.write(auto_path(chain_id), chain)
            s.update(auto_status='app_enabled', continuation_mode='app', auto_disabled=False)
            s.pop('watcher_error', None)
            session.write(session.session_path(sid), s)
        elif mode == 'off':
            if chain:
                chain['enabled'] = False
                session.write(auto_path(chain_id), chain)
            s['auto_status'] = 'manual'
            s['continuation_mode'] = 'manual'
            s['auto_disabled'] = True
            s.pop('app_chain', None)
            pending = session.read(reservation(s['worktree']))
            receipt = session.read(request_path(pending['request'])) if pending else {}
            if receipt.get('source') == sid and receipt.get('status') in ('prepared', 'creating', 'created'):
                receipt['status'] = 'cancelled'
                session.write(request_path(receipt['request']), receipt)
            if s.get('status') == 'rotate' and not s.get('successor') and session.read(lp).get('session') == sid:
                s['status'] = 'working'
                s.pop('handoff_owner_requested', None)
                session.write(lp, {'session': sid, 'status': 'working', 'task': s['task']})
            session.write(session.session_path(sid), s)
        return dict(session=sid, mode='app' if chain.get('enabled') else 'manual',
                    chain=chain_id, generation=s.get('app_generation', 0),
                    max_rotations=None, max_hours=session.MAX_CHAIN_HOURS if chain else None,
                    model=chain.get('model'), effort=chain.get('effort'))


def adopt_workspace_policy(sid, transcript):
    """Called by an executing trusted hook; never revives terminal workers."""
    if session.policy().get('codex_auto_handoff') is not True:
        return
    with session.locked_session(sid) as (s, lp):
        if (s.get('engine') != 'codex' or s.get('status') != 'working' or s.get('app_chain')
                or s.get('auto_disabled') or s.get('auto_status') in ('armed', 'requested')
                or session.read(lp).get('session') != sid):
            return
        trace = lifecycle(transcript)
        if trace.get('event') != 'task_started':
            return
        measured = settings(trace)
        pending = session.read(reservation(s['worktree']))
        receipt = session.read(request_path(pending['request'])) if pending else {}
        if receipt.get('status') in ('prepared', 'creating', 'created'):
            return
        chain_id = uuid.uuid4().hex
        chain = dict(chain=chain_id, enabled=True, task=s['task'], worktree=s['worktree'], scope=s['scope'],
                     started=time.time(), max_rotations=None, max_hours=session.MAX_CHAIN_HOURS,
                     model=measured['model'], effort=measured['effort'], settings_pinned=False, origin='workspace-owner-policy')
        session.write(auto_path(chain_id), chain)
        s.update(app_chain=chain_id, app_generation=0, auto_status='app_enabled', continuation_mode='app')
        session.write(session.session_path(sid), s)


def checkpoint_snapshot(value):
    if value.get('kind') == 'research':
        return {'branch': 'research', 'head': digest(value['record']), 'dirty': ''}
    return session.snapshot(value['worktree'])


def prepare_research(source, record, scope, next_action, engine=None):
    """Research owns its checkpoint directory, never the shared code lease."""
    source = session.ident(source)
    old = session.read(session.session_path(source))
    if old and old.get('kind') != 'research':
        raise ValueError('Use the numbered task handoff for this bound implementation session')
    is_agy = (engine == 'antigravity' or old.get('engine') == 'antigravity' or
              (engine is None and os.environ.get('ANTIGRAVITY_CONVERSATION_ID') == source))
    record = Path(record).resolve()
    expected = Path(old['record']) if old else session.STATE / 'research' / source / 'CURRENT.md'
    if record != expected.resolve():
        raise ValueError(f'Research handoff must use {expected}')
    text = record.read_text()
    for heading in ('## Objective', '## Decisions', '## Unfinished', '## Sources'):
        if heading not in text:
            raise ValueError(f'Research handoff needs {heading}')
    if len(text.strip()) < 300 or not scope.strip() or not next_action.strip():
        raise ValueError('Save a substantive research handoff and next action first')
    if is_agy:
        tpath = agy_transcript_path(source)
        cwd = os.getcwd()
        if not session.in_project(cwd):
            raise ValueError('Research source is outside this workspace')
        session.require_handoff_pressure(source, tpath, engine='antigravity')
        worktree = str(record.parent)
        if old.get('status') == 'rotate':
            return prepare(None, source, worktree, scope, next_action, research_record=str(record), engine='antigravity')
        with locked(worktree) as lp:
            old = session.read(session.session_path(source))
            lease = session.read(lp)
            if lease and lease.get('session') != source:
                raise ValueError('Another research worker owns this checkpoint')
            if old and (old.get('status') not in ('working', 'rotate') or old.get('scope') != scope):
                raise ValueError('Research is stopped or its authorized scope changed')
            s = old or dict(session=source, engine='antigravity', kind='research', task=None, scope=scope,
                            worktree=worktree, cwd=cwd, record=str(record), started=time.time(), status='working',
                            auto_disabled=False)
            session.write(session.session_path(source), s)
            session.write(lp, {'session': source, 'status': 'working', 'task': None})
        if session.policy().get('antigravity_auto_handoff') is True and not s.get('auto_disabled') and not s.get('app_chain'):
            agy_auto_control(source, 'on')
        with locked(worktree):
            s = session.read(session.session_path(source))
            if not s.get('app_chain'):
                raise ValueError('Automatic research continuation is disabled')
            auto_authority(s)
            s.update(status='rotate', ready_at=time.time(), checkpoint=checkpoint_snapshot(s),
                     record_sha=digest(record), next_action=next_action)
            session.write(session.session_path(source), s)
        return prepare(None, source, worktree, scope, next_action, research_record=str(record), engine='antigravity')
    info = source_info(source)
    if not session.in_project(info['cwd']):
        raise ValueError('Research source is outside this workspace')
    trace = lifecycle(info['path'])
    if trace.get('event') != 'task_started':
        raise ValueError('Prepare an automatic research handoff during its active turn')
    session.require_handoff_pressure(source, info['path'])
    worktree = str(record.parent)
    if old.get('status') == 'rotate':
        return prepare(None, source, worktree, scope, next_action, research_record=str(record))
    with locked(worktree) as lp:
        old = session.read(session.session_path(source))
        lease = session.read(lp)
        if lease and lease.get('session') != source:
            raise ValueError('Another research worker owns this checkpoint')
        if old and (old.get('status') not in ('working', 'rotate') or old.get('scope') != scope):
            raise ValueError('Research is stopped or its authorized scope changed')
        s = old or dict(session=source, engine='codex', kind='research', task=None, scope=scope,
                       worktree=worktree, cwd=info['cwd'], record=str(record), started=time.time(), status='working')
        session.write(session.session_path(source), s)
        session.write(lp, {'session': source, 'status': 'working', 'task': None})
    adopt_workspace_policy(source, info['path'])
    with locked(worktree):
        s = session.read(session.session_path(source))
        if not s.get('app_chain'):
            raise ValueError('Automatic research continuation is disabled')
        auto_authority(s)
        s.update(status='rotate', ready_at=time.time(), checkpoint=checkpoint_snapshot(s),
                 record_sha=digest(record), next_action=next_action)
        session.write(session.session_path(source), s)
    return prepare(None, source, worktree, scope, next_action, research_record=str(record))


def auto_authority(s, req=None):
    chain_id = s.get('app_chain')
    if not chain_id:
        if req and req.get('app_chain'):
            raise ValueError('App continuation authorization was removed')
        return None
    chain = session.read(auto_path(chain_id))
    if not chain.get('enabled'):
        raise ValueError('App continuation is disabled')
    if s.get('status') not in ('working', 'rotate'):
        raise ValueError('App continuation source stopped or blocked')
    if any(s.get(k) != chain.get(k) for k in ('task', 'scope', 'worktree')):
        raise ValueError('App continuation task/scope/worktree changed')
    if req and (req.get('app_chain') != chain_id or any(req.get(k) != s.get(k) for k in ('task', 'scope', 'worktree'))):
        raise ValueError('App continuation request does not match authorization')
    if time.time() - chain['started'] >= session.MAX_CHAIN_HOURS * 3600:
        raise ValueError('App continuation time budget reached')
    return chain


def source_info(sid):
    c = Client()
    try:
        t = c.call('thread/read', {'threadId': sid, 'includeTurns': False})['thread']
    finally:
        c.close()
    path = t.get('path')
    if not path or not Path(path).is_file():
        raise ValueError('Source transcript is unavailable locally; use the saved manual resume prompt')
    if t.get('modelProvider') != 'openai':
        raise ValueError('Source provider cannot be preserved by the app launcher')
    return t


def lifecycle(path, previous=None):
    """Incremental local telemetry, not transcript content passed to a model."""
    path = Path(path)
    st = path.stat()
    d = dict(previous or {})
    if d.get('inode') != st.st_ino or d.get('offset', 0) > st.st_size:
        d = {}
    d['inode'] = st.st_ino
    with path.open('rb') as f:
        f.seek(d.get('offset', 0))
        while raw := f.readline():
            if not raw.endswith(b'\n'):
                break
            d['offset'] = f.tell()
            try:
                item = json.loads(raw)
            except ValueError:
                continue
            p = item.get('payload') or {}
            if item.get('type') == 'turn_context':
                d['context'] = {k: p.get(k) for k in ('turn_id', 'cwd', 'model', 'effort', *POLICY_KEYS)}
            if item.get('type') == 'event_msg' and p.get('type') in ('task_started', 'task_complete', 'turn_aborted'):
                d['turn'] = p.get('turn_id')
                d['event'] = p['type']
    return d


def settings(info):
    d = info.get('context') or {}
    if not d.get('model') or not d.get('effort') or d.get('sandbox_policy') is None or d.get('approval_policy') is None:
        raise ValueError('Source model/effort/permissions are not measured; do not guess')
    return {k: d.get(k) for k in ('model', 'effort', *POLICY_KEYS)}


def comparable_settings(value):
    """Normalize only the redundant built-in label observed in desktop telemetry.

    Keep receipts raw, including old receipts. A missing label and the explicit
    full-access label describe the same policy only with sandboxing disabled and
    the exact full-access sandbox. Named/custom profiles remain significant.
    """
    value = dict(value)
    if (value.get('sandbox_policy') == {'type': 'danger-full-access'} and
            value.get('permission_profile') == {'type': 'disabled'} and
            value.get('active_permission_profile') in (None, {'id': ':danger-full-access'})):
        value['active_permission_profile'] = None
    return value


def settings_difference(expected, actual):
    expected, actual = comparable_settings(expected), comparable_settings(actual)
    return '; '.join(
        f'{key}: expected {json.dumps(expected.get(key), sort_keys=True)}, '
        f'observed {json.dumps(actual.get(key), sort_keys=True)}'
        for key in ('model', 'effort', *POLICY_KEYS)
        if expected.get(key) != actual.get(key))


def reservation(worktree):
    return base() / 'reservations' / (hashlib.sha256(str(Path(worktree).resolve()).encode()).hexdigest() + '.json')


def prepare(task, source, worktree, scope, next_action, research_record=None, owner_requested=False, engine=None):
    source = session.ident(source)
    worktree = str(Path(worktree).resolve())
    record = Path(research_record) if research_record else session.task_path(task)
    if not research_record:
        common = session.git(session.RECORDS, 'rev-parse', '--path-format=absolute', '--git-common-dir')
        if session.git(worktree, 'rev-parse', '--path-format=absolute', '--git-common-dir') != common:
            raise ValueError('Code worktree is not part of this project')
    bound_pre = session.read(session.session_path(source))
    is_agy = (engine == 'antigravity' or bound_pre.get('engine') == 'antigravity' or
              (engine is None and not bound_pre and os.environ.get('ANTIGRAVITY_CONVERSATION_ID') == source))
    if is_agy:
        tpath = agy_transcript_path(source)
        if not session.in_project(worktree):
            raise ValueError('Source is not a session of this project')
        thread = {'path': str(tpath), 'cwd': worktree}
        trace = {'turn': f'agy-{int(time.time())}', 'event': 'task_started'}
        selected = {'model': agy_model(tpath), 'project_id': os.environ.get('ANTIGRAVITY_PROJECT_ID', '')}
    else:
        thread = source_info(source)
        if not session.in_project(thread['cwd']):
            raise ValueError('Source is not a session of this project')
        trace = lifecycle(thread['path'])
        ctx = trace.get('context') or {}
        if not trace.get('turn') or trace.get('turn') != ctx.get('turn_id') or trace.get('event') == 'turn_aborted':
            raise ValueError('Source has no usable current/completed turn; save a new handoff first')
        selected = settings(trace)
    with locked(worktree) as lp:
        bound = session.read(session.session_path(source))
        if not bound.get('app_chain') and not owner_requested:
            raise ValueError('Manual fresh-chat preparation requires a direct owner request; pass --owner-requested only for that request')
        if bound.get('app_chain'):
            auto_authority(bound)
        previous = session.read(reservation(worktree))
        if previous:
            old = session.read(request_path(previous['request']))
            same_turn = (old.get('source') == source and old.get('status') != 'cancelled' and
                         (is_agy and old.get('record_sha') == digest(record) and old.get('checkpoint') == session.snapshot(worktree)
                          if (is_agy and not research_record) else old.get('source_turn') == trace['turn']))
            if same_turn:
                # Never downgrade a newly enabled chain through a stale manual receipt.
                if old.get('app_chain') != bound.get('app_chain'):
                    raise ValueError('Existing receipt has different authorization; reconcile it')
                return old
            if old.get('status') not in ('cancelled', 'activated', 'failed'):
                raise ValueError(f'Another next-session request is pending: {old["request"]}')
        lease = session.read(lp)
        if lease and lease.get('session') != source and lease.get('status') not in ('done', 'blocked', 'cancelled'):
            raise ValueError('Another worker owns this code worktree; reconcile before starting a successor')
        old = session.read(session.session_path(source))
        if old and (old.get('task') != task or old.get('worktree') != worktree):
            raise ValueError('Source registration does not match this task/worktree')
        if old.get('auto_status') in ('armed', 'requested'):
            raise ValueError('An automatic watcher may be active; cancel it and save before a manual launch')
        snap = checkpoint_snapshot(old) if research_record else session.snapshot(worktree)
        if snap['dirty']:
            raise ValueError('Commit your task changes first; preserve unrelated files and use a manual handoff if the worktree is shared')
        if not research_record and session.git(session.RECORDS, 'status', '--porcelain', '--', str(record)):
            raise ValueError('Commit the shared task handoff before preparing the next chat')
        if 'CURRENT' not in record.read_text()[:16000]:
            raise ValueError('Task record needs a current handoff near the top')
        chain = auto_authority(old) if old.get('app_chain') else None
        if chain:
            if old.get('status') != 'rotate':
                raise ValueError('Save ready --outcome rotate before automatic preparation')
            if not old.get('handoff_owner_requested'):
                session.require_handoff_pressure(source, thread['path'], engine='antigravity' if is_agy else 'codex')
            if any(old.get(k) != v for k, v in (('scope', scope), ('task', task), ('worktree', worktree))):
                raise ValueError('Automatic handoff cannot change scope')
            if old.get('checkpoint') != snap or old.get('record_sha') != digest(record):
                raise ValueError('Automatic handoff changed since ready')
            if old.get('app_previous_head') == snap['head'] and old.get('app_previous_record') == digest(record):
                raise ValueError('Repeated unchanged handoff; no progress')
        rid = uuid.uuid4().hex
        req = dict(request=rid, task=task, source=source, source_turn=trace['turn'], source_path=thread['path'],
                   worktree=worktree, scope=scope, next_action=next_action, checkpoint=snap, record=str(record),
                   record_sha=digest(record), settings=selected, status='prepared', created_at=time.time(),
                   source_status=old.get('status'))
        if is_agy:
            req['engine'] = 'antigravity'
        if research_record:
            req.update(kind='research', cwd=old['cwd'])
        if chain:
            req.update(app_chain=old['app_chain'], app_generation=old.get('app_generation', 0) + 1,
                       source_settings=dict(selected))
            if chain.get('settings_pinned', True):
                if is_agy:
                    req['settings'] = {**selected, 'model': chain['model']}
                else:
                    req['settings'] = {**selected, 'model': chain['model'], 'effort': chain['effort']}
        session.write(request_path(rid), req)
        session.write(reservation(worktree), {'request': rid})
        return req


def chat_title(req):
    if 'title' in req:
        return req['title']
    name = req.get('task') or 'research'
    # Keep the original title for older receipts that already attempted creation.
    if req.get('task') and req['status'] == 'prepared':
        words = Path(req['record']).stem.split('-')[:3]
        name = f'{name} · {" ".join(words).title()}'
    return f'Mad {name} · next {req["request"][:8]}'


def output(req, include_prompt=False):
    sid = req.get('child')
    is_agy = req.get('engine') == 'antigravity'
    return {k: req.get(k) for k in ('request', 'task', 'engine', 'status', 'source', 'worktree', 'child', 'host', 'error')} | {
        'model': req.get('settings', {}).get('model'), 'effort': req.get('settings', {}).get('effort'),
        'title': chat_title(req),
        'prompt': successor_prompt(req) if include_prompt else None,
        'thread_url': None if is_agy else (f'codex://threads/{sid}' if sid else None),
        'conversation_url': f'antigravity://conversations/{sid}' if (sid and is_agy) else None}


def manual_successor_prompt(req):
    tool = session.ROOT / 'tools/continuity/next_session.py'
    return (f'Continue the already authorized task {req["task"]} from its saved handoff. '
            f'This is one explicitly requested fresh session, not permission for automatic future restarts.\n'
            f'Before inspecting or editing task files, run python3 {tool} activate {req["request"]} '
            '--session YOUR_SESSION_ID --wait 30. Use your real session ID from the SessionStart hook or CODEX_THREAD_ID. '
            'Activation requires app creation to be confirmed and the source turn to finish; exit 3 means waiting, '
            'so retry without starting task work. If still waiting after five minutes, report the request ID and stop; '
            'do not bypass it or launch another chat. Any other activation failure means stop and report the reason.\n'
            f'Current shared records: {session.RECORDS}. Code worktree: {req["worktree"]}. '
            f'Expected branch: {req["checkpoint"]["branch"]}; HEAD: {req["checkpoint"]["head"]}.\n'
            f'Authorized scope: {req["scope"]}\nNext action: {req["next_action"]}\n'
            f'After activation read the project instructions (AGENTS.md) and docs/workflow/SESSION.md, then run python3 {session.ROOT}/tools/continuity/session.py packet {req["task"]}. '
            'Verify Git, settled decisions, failed attempts and test evidence. Do not load the full old transcript or ask answered questions. '
            'Resume the unfinished work in this fresh chat. A predecessor handoff/rotate note describes the old chat; '
            'it is not an instruction to create another chat now. Use only this session\'s measured context. '
            'The session is already bound in manual mode: do not bind again or arm an automatic watcher. '
            + session.ACTIVE_WORK_GUIDANCE + '\n'
            'Keep the selected model/effort and ordinary app permissions. At completion/blocked use session.py ready with the corresponding outcome. '
            'At context pressure save a committed handoff and use ready --outcome rotate; ask the owner to start the next session. '
            'Do not create a successor yourself without a new direct owner request.')


def successor_prompt(req):
    if req.get('engine') == 'antigravity':
        tool = session.ROOT / 'tools/continuity/next_session.py'
        agy_tool = session.ROOT / 'tools/continuity/agy_next.py'
        if req.get('kind') == 'research':
            return (f'Continue the authorized research: {req["scope"]}. First run python3 {tool} activate '
                    f'{req["request"]} --session "$ANTIGRAVITY_CONVERSATION_ID" --wait 30. If waiting (exit 3), repeat up to five minutes; '
                    'do not start research before activation. Report a real error instead of bypassing it. '
                    f'After activation read {req["record"]}, including decisions, rejected attempts, evidence and unfinished work. '
                    f'Next action: {req["next_action"]}. Workspace: {req["cwd"]}. '
                    'Continue the saved research here without repeating the predecessor handoff. '
                    'At handoff pressure save the same record and use prepare-research, begin, and '
                    f'python3 {agy_tool} create <request> (with BypassSandbox: true if needed), then end the turn so the successor activates. '
                    'At full scope completion or a real blocker use session.py finish-research --session "$ANTIGRAVITY_CONVERSATION_ID" '
                    '--outcome done|blocked --reason "result or blocker" and end without a successor. '
                    + session.ACTIVE_WORK_GUIDANCE)
        mode_line = ('The owner enabled bounded automatic continuation for this same task, scope and worktree.'
                     if req.get('app_chain') else
                     'This is one explicitly requested fresh session, not permission for automatic future restarts.')
        bind_line = ('Activation inherits Antigravity continuation authorization; do not bind again.'
                     if req.get('app_chain') else
                     'The session is already bound in manual mode: do not bind again.')
        handoff_line = (f'At context pressure, if authorized work remains, save a committed handoff, use ready --outcome rotate, '
                        f'then follow mad-next (prepare, begin, python3 {agy_tool} create <request>) to create and confirm '
                        'exactly one fresh Antigravity conversation and end immediately. Never compact automatically.'
                        if req.get('app_chain') else
                        'At context pressure save a committed handoff, use ready --outcome rotate, and ask the owner to start the next session.')
        return (f'Continue the already authorized task {req["task"]} from its saved handoff. {mode_line}\n'
                f'Before inspecting or editing task files, run python3 {tool} activate {req["request"]} '
                '--session "$ANTIGRAVITY_CONVERSATION_ID" --wait 30. Exit 3 means waiting for source turn completion; retry up to five minutes. '
                'Any other activation failure means stop and report the reason.\n'
                f'Current shared records: {session.RECORDS}. Code worktree: {req["worktree"]}. '
                f'Expected branch: {req["checkpoint"]["branch"]}; HEAD: {req["checkpoint"]["head"]}.\n'
                f'Authorized scope: {req["scope"]}\nNext action: {req["next_action"]}\n'
                f'After activation read the project instructions (AGENTS.md, GEMINI.md) and docs/workflow/SESSION.md, then run '
                f'python3 {session.ROOT}/tools/continuity/session.py packet {req["task"]}. '
                'Verify Git, settled decisions, failed attempts and test evidence. Resume the unfinished work in this fresh Conductor session. '
                'Delegate only bounded lookups, measurements and reviews. '
                f'{bind_line} {session.ACTIVE_WORK_GUIDANCE}\n{handoff_line}')
    if req.get('kind') == 'research':
        tool = session.ROOT / 'tools/continuity/next_session.py'
        return (f'Continue the authorized research: {req["scope"]}. First run python3 {tool} activate '
                f'{req["request"]} --session YOUR_SESSION_ID --wait 30. If waiting, repeat for up to five minutes; '
                'do not start research before activation. Report a real error instead of bypassing it. '
                f'After activation read {req["record"]}, including decisions, rejected attempts, evidence and unfinished work. '
                f'Next action: {req["next_action"]}. Workspace: {req["cwd"]}. '
                'This research has no code implementation lease. Keep its checkpoint current. '
                'Continue the saved research here; do not repeat the predecessor handoff in this fresh chat. '
                'The owner authorized early automatic handoffs, with automatic compaction blocked. '
                'At handoff pressure save the same record and use prepare-research, begin, the official create_thread '
                'with the receipt model/effort, and confirm. End after confirmation so the successor can activate. '
                'Respect cancellation, blockers, permissions and bounded chain limits. Do not create unrelated work. '
                'At full scope completion or a real blocker use session.py finish-research --session YOUR_SESSION_ID '
                '--outcome done|blocked --reason "result or blocker" and end without a successor. '
                + session.ACTIVE_WORK_GUIDANCE)
    text = manual_successor_prompt(req)
    if not req.get('app_chain'):
        return text
    text = text.replace('This is one explicitly requested fresh session, not permission for automatic future restarts.',
                        'The owner enabled bounded automatic continuation for this same task, scope and worktree.')
    text = text.replace('The session is already bound in manual mode: do not bind again or arm an automatic watcher.',
                        'Activation inherits app continuation authorization; do not bind again or start the native watcher.')
    text = text.replace('At context pressure save a committed handoff and use ready --outcome rotate; ask the owner to start the next session. '
                        'Do not create a successor yourself without a new direct owner request.',
                        'At context pressure, if authorized work remains, save a committed handoff, use ready --outcome rotate, '
                        'then follow the current mad-next skill to prepare/begin/create/confirm exactly one fresh chat in this project '
                        'using the receipt model/effort. The inherited app chain authorizes this without asking again. '
                        'End immediately after confirmation so the child can activate. '
                        'Check next_session.py auto status --session YOUR_SESSION_ID first. '
                        'Stop on cancellation, interruption, task completion, blocked questions, permission gates, runtime/quota failure, '
                        'no progress or the twelve-hour limit; never retry around a blocker.')
    return text


def begin(rid):
    req = session.read(request_path(rid))
    if not req:
        raise ValueError('Unknown request')
    with locked(req['worktree']):
        req = session.read(request_path(rid))
        if req['status'] != 'prepared':
            raise ValueError('Creation already attempted or request cancelled. Inspect the receipt/app; never retry chat creation blindly.')
        if req.get('app_chain'):
            auto_authority(session.read(session.session_path(req['source'])), req)
            if req.get('engine') != 'antigravity':
                trace = lifecycle(req['source_path'])
                if trace.get('turn') != req['source_turn'] or trace.get('event') == 'turn_aborted':
                    raise ValueError('Source changed or interrupted before creation')
                app_preflight(req['source'], req.get('cwd', req['worktree']))
        req.update(title=chat_title(req), status='creating', creation_attempt_at=time.time())
        session.write(request_path(rid), req)
        return req


def confirm(rid, child, host):
    req = session.read(request_path(rid))
    if not req:
        raise ValueError('Unknown request')
    with locked(req['worktree']):
        req = session.read(request_path(rid))
        if req.get('child'):
            if req['child'] != child or req.get('host') != host:
                raise ValueError('Request is already attached to another chat; never create a duplicate')
            return req
        if req['status'] != 'creating' or child == req['source']:
            raise ValueError('Request is not awaiting a fresh chat')
        req.update(child=session.ident(child), host=host, status='created')
        session.write(request_path(rid), req)
        return req


def activate_once(rid, child, trace=None):
    req = session.read(request_path(rid))
    if not req:
        raise ValueError('Unknown request')
    with locked(req['worktree']) as lp:
        req = session.read(request_path(rid))
        if req['status'] in ('prepared', 'creating'):
            return False, trace  # parent has not recorded create_thread's return yet
        if req.get('child') != child or req['status'] not in ('created', 'activated'):
            raise ValueError('Request does not authorize this child or was cancelled')
        if req['status'] == 'activated':
            current = session.read(session.session_path(child))
            lease = session.read(lp)
            if (current.get('status') != 'working' or current.get('manual_request') != rid or
                    current.get('auto_status') not in ('manual', 'app_enabled', session.AGY_AUTO) or lease.get('session') != child or
                    lease.get('status') != 'working'):
                raise ValueError('This child is no longer the active owner; the old receipt cannot restart it')
            return True, trace
        if time.time() - req['created_at'] > 3600:
            raise ValueError('Request expired; prepare a new owner-directed handoff')
        if req.get('engine') == 'antigravity':
            source = session.read(session.session_path(req['source']))
            if not agy_source_complete(req['source'], source.get('ready_at')):
                return False, trace
            if source.get('status') == 'cancelled' and req.get('source_status') != 'cancelled':
                raise ValueError('Source continuation was cancelled after preparation')
            if checkpoint_snapshot(req) != req['checkpoint'] or digest(req['record']) != req['record_sha']:
                raise ValueError('Git or the shared handoff changed; reconcile before activation')
            lease = session.read(lp)
            if lease and lease.get('session') != req['source'] and lease.get('status') not in ('done', 'blocked', 'cancelled'):
                raise ValueError('Another worker owns the worktree')
            if session.read(session.session_path(child)):
                raise ValueError('Child is already bound; reconcile rather than overwrite it')
            chain = auto_authority(source, req) if req.get('app_chain') else None
            state = dict(session=child, engine='antigravity', task=req['task'], worktree=req['worktree'], scope=req['scope'],
                         started=time.time(), baseline=req['checkpoint'], status='working', generation=0,
                         max_rotations=None, max_hours=session.MAX_CHAIN_HOURS, auto_status='manual', continuation_mode='manual',
                         parent=req['source'], manual_request=rid)
            if req.get('kind') == 'research':
                state.update(kind='research', record=req['record'], cwd=req['cwd'])
            if chain:
                state.update(app_chain=req['app_chain'], app_generation=req['app_generation'],
                             app_previous_head=req['checkpoint']['head'], app_previous_record=req['record_sha'],
                             auto_status=session.AGY_AUTO, continuation_mode='agy')
            else:
                state['auto_disabled'] = True
            session.write(session.session_path(child), state)
            if source:
                source.update(status='rotated', successor=child, auto_status='manual')
                session.write(session.session_path(req['source']), source)
            session.write(lp, {'session': child, 'status': 'working', 'task': req['task']})
            req.update(status='activated', activated_at=time.time())
            session.write(request_path(rid), req)
            return True, trace
        trace = lifecycle(req['source_path'], trace)
        if trace.get('turn') != req['source_turn']:
            raise ValueError('Source started another turn; reconcile instead of overlapping it')
        if trace.get('event') == 'turn_aborted':
            raise ValueError('Source was interrupted; no successor activation')
        if trace.get('event') != 'task_complete':
            return False, trace
        difference = settings_difference(req.get('source_settings', req['settings']), settings(trace))
        if difference:
            raise ValueError('Source settings changed after preparation: ' + difference)
        source = session.read(session.session_path(req['source']))
        if source.get('status') == 'cancelled' and req.get('source_status') != 'cancelled':
            raise ValueError('Source continuation was cancelled after preparation')
        if source.get('auto_status') in ('armed', 'requested'):
            raise ValueError('Source has an automatic watcher; reconcile before activation')
        if checkpoint_snapshot(req) != req['checkpoint'] or digest(req['record']) != req['record_sha']:
            raise ValueError('Git or the shared handoff changed; reconcile before activation')
        lease = session.read(lp)
        if lease and lease.get('session') != req['source'] and lease.get('status') not in ('done', 'blocked', 'cancelled'):
            raise ValueError('Another worker owns the worktree')
        # The app uses normal project permissions. Verify rather than silently
        # widening them or trying to bypass app policy during creation.
        info = source_info(child)
        current = lifecycle(info['path'])
        difference = settings_difference(req['settings'], settings(current))
        if difference:
            raise ValueError('Fresh chat settings differ from the requested settings: ' + difference +
                             '. No task work started. Reconcile the listed settings in the app.')
        if session.read(session.session_path(child)):
            raise ValueError('Child is already bound; reconcile rather than overwrite it')
        if req.get('app_chain'):
            try:
                app_preflight(child, req.get('cwd', req['worktree']))
            except HookTelemetryPending:
                return False, trace
        # Child telemetry may block on RPC. Revalidate mutable source/records
        # afterward, immediately before transfer under the worktree lease lock.
        trace = lifecycle(req['source_path'], trace)
        if trace.get('turn') != req['source_turn']:
            raise ValueError('Source started another turn; reconcile instead of overlapping it')
        if trace.get('event') != 'task_complete':
            raise ValueError('Source was interrupted or changed after completion')
        difference = settings_difference(req.get('source_settings', req['settings']), settings(trace))
        if difference:
            raise ValueError('Source settings changed after completion: ' + difference)
        source = session.read(session.session_path(req['source']))
        if ((source.get('status') == 'cancelled' and req.get('source_status') != 'cancelled') or
                source.get('auto_status') in ('armed', 'requested')):
            raise ValueError('Source continuation changed before activation')
        if checkpoint_snapshot(req) != req['checkpoint'] or digest(req['record']) != req['record_sha']:
            raise ValueError('Git or the shared handoff changed; reconcile before activation')
        chain = auto_authority(source, req) if req.get('app_chain') else None
        state = dict(session=child, engine='codex', task=req['task'], worktree=req['worktree'], scope=req['scope'],
                     started=time.time(), baseline=req['checkpoint'], status='working', generation=0,
                     max_rotations=None, max_hours=session.MAX_CHAIN_HOURS, auto_status='manual', continuation_mode='manual',
                     parent=req['source'], manual_request=rid)
        if req.get('kind') == 'research':
            state.update(kind='research', record=req['record'], cwd=req['cwd'])
        if chain:
            state.update(app_chain=req['app_chain'], app_generation=req['app_generation'],
                         app_previous_head=req['checkpoint']['head'], app_previous_record=req['record_sha'],
                         auto_status='app_enabled', continuation_mode='app')
        else:
            state['auto_disabled'] = True  # one-shot manual continuation remains manual
        session.write(session.session_path(child), state)
        if source:
            source.update(status='rotated', successor=child, auto_status='manual')
            session.write(session.session_path(req['source']), source)
        session.write(lp, {'session': child, 'status': 'working', 'task': req['task']})
        req.update(status='activated', activated_at=time.time())
        session.write(request_path(rid), req)
        return True, trace


def activate(rid, child, wait):
    deadline = time.monotonic() + wait
    trace = None
    while True:
        ok, trace = activate_once(rid, child, trace)
        if ok:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(min(2, max(0, deadline-time.monotonic())))


def cancel(rid):
    req = session.read(request_path(rid))
    if not req:
        raise ValueError('Unknown request')
    with locked(req['worktree']):
        req = session.read(request_path(rid))
        if req['status'] == 'activated':
            raise ValueError('Already active: interrupt the child in the app and use session.py cancel')
        req['status'] = 'cancelled'
        session.write(request_path(rid), req)
    return req


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest='command', required=True)
    q = sub.add_parser('auto'); q.add_argument('mode', choices=['on', 'off', 'status']); q.add_argument('--session', required=True); q.add_argument('--model'); q.add_argument('--effort')
    q = sub.add_parser('prepare'); q.add_argument('task', type=int); q.add_argument('--source', required=True)
    q.add_argument('--worktree', required=True); q.add_argument('--scope', required=True); q.add_argument('--next-action', required=True)
    q.add_argument('--owner-requested', action='store_true', help='Direct owner request for one fresh chat; required outside an automatic chain')
    q.add_argument('--engine', choices=['codex', 'antigravity'])
    q = sub.add_parser('prepare-research'); q.add_argument('--source', required=True); q.add_argument('--record', required=True)
    q.add_argument('--scope', required=True); q.add_argument('--next-action', required=True); q.add_argument('--engine', choices=['codex', 'antigravity'])
    q = sub.add_parser('begin'); q.add_argument('request')
    q = sub.add_parser('confirm'); q.add_argument('request'); q.add_argument('--child', required=True); q.add_argument('--host', required=True)
    q = sub.add_parser('activate'); q.add_argument('request'); q.add_argument('--session', default=os.environ.get('ANTIGRAVITY_CONVERSATION_ID') or os.environ.get('CODEX_THREAD_ID'))
    q.add_argument('--wait', type=float, default=0, choices=None)
    q = sub.add_parser('status'); q.add_argument('request', nargs='?')
    q = sub.add_parser('cancel'); q.add_argument('request')
    a = p.parse_args()
    if a.command == 'auto':
        if session.read(session.session_path(a.session)).get('engine') == 'antigravity':
            print(json.dumps(agy_auto_control(a.session, a.mode, a.model), indent=2))
        else:
            print(json.dumps(auto_control(a.session, a.mode, a.model, a.effort), indent=2))
    elif a.command == 'prepare':
        print(json.dumps(output(prepare(a.task, a.source, a.worktree, a.scope, a.next_action, owner_requested=a.owner_requested, engine=a.engine)), indent=2))
    elif a.command == 'prepare-research':
        print(json.dumps(output(prepare_research(a.source, a.record, a.scope, a.next_action, engine=a.engine)), indent=2))
    elif a.command == 'begin':
        print(json.dumps(output(begin(a.request), include_prompt=True), indent=2))
    elif a.command == 'confirm':
        print(json.dumps(output(confirm(a.request, a.child, a.host)), indent=2))
    elif a.command == 'activate':
        session.ident(a.session)
        if not 0 <= a.wait <= 30:
            raise ValueError('--wait must be 0..30 seconds')
        if activate(a.request, a.session, a.wait):
            print('Activated: continue this task from the saved handoff. Continuation mode: ' + session.read(session.session_path(a.session)).get('continuation_mode', 'manual'))
        else:
            print('Waiting for app creation, source completion or fresh-child context-hook telemetry; do not start task work yet.')
            return 3
    elif a.command == 'cancel':
        print(json.dumps(output(cancel(a.request)), indent=2))
    else:
        paths = [request_path(a.request)] if a.request else sorted(base().glob('*.json'))
        for path in paths:
            print(json.dumps(output(session.read(path)), indent=2))
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (ValueError, RuntimeError, OSError) as e:
        print(str(e), file=sys.stderr)
        sys.exit(1)
