#!/usr/bin/env python3
"""Mad context monitor, bounded startup packet, and explicit handoff registry.

Runtime files belong outside Git; task Markdown remains the authoritative state.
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
import re
import subprocess
import sys
import tempfile
import time

from context import measure, thresholds, phase, configured_limit

ROOT = Path(__file__).resolve().parents[2]
RECORDS = Path(os.environ.get('MAD_RECORDS', ROOT))
# Runtime files: <project>/.mad/continuity (MAD_STATE or MAD_CONTINUITY_STATE move it). Keep .mad/ out of Git.
STATE = Path(os.environ.get('MAD_CONTINUITY_STATE') or Path(os.environ.get('MAD_STATE') or ROOT / '.mad') / 'continuity')

# The limit applies to existing chains too; persisted old limits are obsolete.
MAX_CHAIN_HOURS = 12


def policy():
    try:
        value = read(ROOT / 'tools/continuity/policy.json')
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        # Optional defaults must never turn a failed read into compaction allow.
        return {}


ACTIVE_WORK_GUIDANCE = (
    'Continuity: record owner answers; continue that work in the same turn. Task-status/why-stopped '
    'questions: answer briefly, then work, even after an erroneous blocked checkpoint. '
    'Before stopping, check all remaining work; a choice holds only dependent/constraining '
    'steps. Continue useful independent work. Present missing questions; do not duplicate '
    'pending ones. End only when done, paused, all work blocked, runtime failed, or handoff '
    'reached; state why and what remains. Respect ownership/cancellations/approvals. No new '
    'scope from standalone questions. See docs/workflow/SESSION.md, "Before ending an unfinished task".'
)


def write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix='.' + path.name)
    try:
        with os.fdopen(fd, 'w') as f:
            json.dump(value, f, indent=2); f.write('\n'); f.flush(); os.fsync(f.fileno())
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def read(path, default=None):
    try:
        return json.loads(Path(path).read_text())
    except FileNotFoundError:
        return {} if default is None else default


def ident(value):
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', value or ''):
        raise ValueError('Invalid session identifier')
    return value


def git(cwd, *args):
    return subprocess.check_output(['git', '-C', str(cwd), *args], text=True, stderr=subprocess.PIPE).strip()


def snapshot(cwd):
    dirty = git(cwd, 'status', '--porcelain=v1', '--untracked-files=normal')
    # Hash dirty file bytes without dumping protected one-line JSON diffs.
    names = subprocess.check_output(['git', '-C', str(cwd), 'ls-files', '-m', '-z']).split(b'\0')
    names += subprocess.check_output(['git', '-C', str(cwd), 'ls-files', '-o', '--directory', '--exclude-standard', '-z']).split(b'\0')
    digest = hashlib.sha256()
    for name in sorted(set(names)):
        if not name:
            continue
        p = Path(cwd) / os.fsdecode(name)
        if p.is_symlink():
            value = os.readlink(p).encode()
        elif p.is_file():
            with p.open('rb') as stream:
                value = hashlib.file_digest(stream, 'sha256').digest()
        elif p.is_dir():
            value = b'<untracked-directory; not traversed>'
        else:
            value = b'<missing>'
        digest.update(name + b'\0' + value)
    return {'branch': git(cwd, 'branch', '--show-current'), 'head': git(cwd, 'rev-parse', 'HEAD'),
            'dirty': dirty, 'dirty_fingerprint': digest.hexdigest()}


def task_path(number):
    text = (RECORDS / 'docs/tasks/README.md').read_text()
    m = re.search(r'^' + re.escape(str(number)) + r'\. `([a-z0-9-]+)`', text, re.M)
    if not m:
        raise ValueError(f'Unknown task {number}')
    return RECORDS / 'docs/tasks' / (m[1] + '.md')


def packet(number):
    p = task_path(number)
    if not p.exists():
        raise ValueError(f'Task {number} is in docs/tasks/README.md but its record does not exist yet: {p}. '
                         'Copy docs/tasks/TEMPLATE.md to that name and fill it in.')
    text = p.read_text()
    # Bound startup; keep pointers to omitted history rather than silently clipping it.
    sections = re.split(r'(?m)(?=^(?:#{1,4} |TASK:|CURRENT\b|WORK\b|OWNER WORDS\b|UNCLEAR:|DONE WHEN:))', text)
    chosen = []
    seen = set()
    for section in sections:
        match = re.match(r'^(?:#{1,4} )?(TASK|CURRENT|DONE WHEN)\b', section)
        if match and match[1] not in seen:
            chosen.append(section[:5500])
            seen.add(match[1])
    if not any('CURRENT' in s[:80] for s in chosen):
        works = [s for s in sections if re.match(r'^(?:#{1,4} )?WORK\b', s)]
        chosen.extend(works[-2:])
    body = '\n'.join(chosen)
    if len(body) > 14000:
        body = body[:7000] + '\n[additional sections omitted; inspect latest headings below]\n' + body[-7000:]
    headings = [f'{i}: {line[:180]}' for i, line in enumerate(text.splitlines(), 1)
                if re.match(r'^(?:#{1,4} |CURRENT\b|WORK\b|UNCLEAR:|DONE WHEN:)', line)]
    return (f'Task {number}; authoritative record: {p}\n'
            'Read the project instructions and docs/workflow/SESSION.md once. Verify Git in the task worktree. '
            'This is a bounded index, not a replacement for relevant owner answers. '
            'Search missing decisions and latest branch records before asking or editing.\n\n' + body +
            '\nLatest section locations (read selectively):\n' + '\n'.join(headings[-16:]))


CLAUDE_BG = 'claude_bg'  # interactive Claude chain: fresh background session with Remote Control
AGY_AUTO = 'agy_enabled'  # Antigravity chain: fresh ConversationService successor on handoff


def agy_stopped_path(sid):
    return STATE / 'agy-stopped' / (ident(sid) + '.json')


def agy_pending_path(sid):
    return STATE / 'agy-pending' / (ident(sid) + '.json')


def queue_agy_notice(sid, text):
    if not text:
        return
    p = agy_pending_path(sid)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.with_suffix('.lock').open('w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        items = read(p, default=[])
        if not isinstance(items, list):
            items = []
        if text not in items:
            items.append(text)
            write(p, items)


def pop_agy_notices(sid):
    p = agy_pending_path(sid)
    if not p.exists():
        return []
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.with_suffix('.lock').open('w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        items = read(p, default=[])
        if p.exists():
            p.unlink()
        return items if isinstance(items, list) else []


def successor_name(state):
    """Deterministic title, so the source can name the next chat before it exists."""
    return f'Mad {state["task"]} · {task_path(state["task"]).stem} · next {state.get("generation", 0) + 1}'


def claude_auto(sid, mode):
    """Owner-requested switch for one interactive Claude task session."""
    with locked_session(sid) as (s, lp):
        if s.get('engine') != 'claude' or s.get('managed_claude') or s.get('kind') == 'research':
            raise ValueError('Only an interactive Claude task session uses this switch')
        if mode == 'on':
            if s.get('status') != 'working' or read(lp).get('session') != sid:
                raise ValueError('Only the active owner of the task worktree can enable continuation')
            s['auto_status'] = CLAUDE_BG; s.pop('auto_disabled', None)
        elif mode == 'off':
            # Stops future launches only; an already started successor keeps working.
            s['auto_status'] = 'manual'; s['auto_disabled'] = True
        write(session_path(sid), s)
        return {'session': sid, 'task': s['task'], 'auto_status': s.get('auto_status', 'manual'),
                'max_hours': MAX_CHAIN_HOURS, 'max_rotations': None,
                'next_name': successor_name(s) if s.get('auto_status') == CLAUDE_BG else None}


def owner_prompt_after(transcript, since):
    """True when the owner typed something after the handoff was saved.

    A new message means the owner redirected this chat; the saved handoff no longer
    describes it, so no successor starts by itself.
    """
    import datetime
    try:
        lines = Path(transcript).open()
    except OSError:
        raise ValueError('Source transcript unavailable; cannot confirm an uninterrupted handoff')
    with lines:
        for line in lines:
            try: d = json.loads(line)
            except ValueError: continue
            if d.get('type') != 'user' or d.get('isMeta') or d.get('isSidechain'):
                continue
            content = (d.get('message') or {}).get('content')
            if isinstance(content, list):
                if any(isinstance(c, dict) and c.get('type') == 'tool_result' for c in content):
                    continue
                content = ' '.join(c.get('text', '') for c in content if isinstance(c, dict))
            text = (content or '').lstrip()
            if not text or text.startswith(('<system-reminder>', '<task-notification>', 'Stop hook feedback')):
                continue
            try:
                at = datetime.datetime.fromisoformat(d.get('timestamp', '').replace('Z', '+00:00')).timestamp()
            except ValueError:
                continue
            if at > since:
                return True
    return False


def session_path(sid):
    return STATE / 'sessions' / (ident(sid) + '.json')


def metrics_path(sid):
    return STATE / 'metrics' / (ident(sid) + '.json')


def lease_path(worktree):
    return STATE / 'leases' / (hashlib.sha256(str(Path(worktree).resolve()).encode()).hexdigest() + '.json')


@contextlib.contextmanager
def locked_session(sid):
    state = read(session_path(sid))
    if not state:
        raise ValueError('Session is not registered')
    lp = lease_path(state['worktree'])
    lp.parent.mkdir(parents=True, exist_ok=True)
    with lp.with_suffix('.lock').open('w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield read(session_path(sid)), lp


def cancel_chain(sid):
    with locked_session(sid) as (s, lp):
        seen = set()
        while s and s['session'] not in seen:
            seen.add(s['session'])
            s['status'] = 'cancelled'; write(session_path(s['session']), s)
            if not s.get('successor'):
                if read(lp).get('session') == s['session']:
                    write(lp, {'session': s['session'], 'status': 'cancelled', 'task': s['task']})
                break
            s = read(session_path(s['successor']))


def bind(args):
    if args.auto and getattr(args, 'manual', False):
        raise ValueError('Choose automatic or manual continuation, not both')
    # Each program names its own chat to the commands it runs, so --session can be left out inside that chat.
    default_sid = os.environ.get({'antigravity': 'ANTIGRAVITY_CONVERSATION_ID', 'codex': 'CODEX_THREAD_ID',
                                  'claude': 'CLAUDE_CODE_SESSION_ID'}[args.engine])
    if not (args.session or default_sid):
        raise ValueError('No session ID: pass --session ID (the program did not name this chat to the command)')
    sid = ident(args.session or default_sid)
    worktree = Path(args.worktree).resolve()
    task_path(args.task)
    if git(worktree, 'rev-parse', '--path-format=absolute', '--git-common-dir') != git(RECORDS, 'rev-parse', '--path-format=absolute', '--git-common-dir'):
        raise ValueError('Worktree is not part of this repository')
    lp = lease_path(worktree)
    lp.parent.mkdir(parents=True, exist_ok=True)
    with lp.with_suffix('.lock').open('w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        lease = read(lp)
        if lease and lease.get('session') != sid and lease.get('status') not in ('done', 'blocked', 'cancelled'):
            raise ValueError(f'Worktree is owned by continuity session {lease.get("session")}; stop it explicitly first')
        old = read(session_path(sid))
        if old and getattr(args, 'reopen', False):
            if old.get('status') not in ('done', 'blocked', 'cancelled') or old.get('successor'):
                raise ValueError('Only a terminal session without a successor can be explicitly reopened')
            write(STATE / 'reopened' / (sid + '-' + str(time.time_ns()) + '.json'), old)
            old = None
        if old and old.get('task') != args.task:
            raise ValueError('Session already bound to another task')
        if old and (old['worktree'] != str(worktree) or old['engine'] != args.engine or old['scope'] != args.scope):
            raise ValueError('Cannot change worktree, engine or scope of a bound session; reconcile explicitly')
        state = old or {'session': sid, 'engine': args.engine, 'task': args.task,
                        'worktree': str(worktree), 'scope': args.scope, 'started': time.time(),
                        'baseline': snapshot(worktree), 'status': 'working', 'generation': 0,
                        'max_rotations': None, 'max_hours': MAX_CHAIN_HOURS}
        write(session_path(sid), state)
        write(lp, {'session': sid, 'status': state['status'], 'task': args.task})
    print(f'Bound task {args.task}; session {sid}; branch {state["baseline"]["branch"]}.')
    if args.auto or (args.engine == 'codex' and policy().get('codex_auto_handoff') is True
                     and not getattr(args, 'manual', False) and not state.get('auto_disabled')
                     and state.get('auto_status') != 'app_enabled' and state['status'] == 'working'):
        start_watcher(sid)
    elif (args.engine == 'claude' and policy().get('claude_auto_handoff') is True
          and not getattr(args, 'manual', False) and not state.get('auto_disabled')
          and not state.get('auto_status') and state['status'] == 'working'):
        start_watcher(sid)
    elif (args.engine == 'antigravity' and policy().get('antigravity_auto_handoff') is True
          and not getattr(args, 'manual', False) and not state.get('auto_disabled')
          and state.get('auto_status') != AGY_AUTO and state['status'] == 'working'):
        start_watcher(sid)
    elif getattr(args, 'manual', False):
        if args.engine == 'codex':
            from next_session import auto_control
            auto_control(sid, 'off')
        elif args.engine == 'antigravity':
            from next_session import agy_auto_control
            print(json.dumps(agy_auto_control(sid, 'off')))
        else:
            print(json.dumps(claude_auto(sid, 'off')))


def start_watcher(sid):
    eng = read(session_path(sid)).get('engine')
    if eng == 'codex':
        from next_session import auto_control
        print(json.dumps(auto_control(sid, 'on')))
        print('App continuation enabled. At handoff use mad-next before ending the source turn; no native watcher is started.')
        return
    if eng == 'antigravity':
        from next_session import agy_auto_control
        print(json.dumps(agy_auto_control(sid, 'on')))
        print('Antigravity continuation enabled. At handoff save/commit, run ready --outcome rotate, and use mad-next (agy_next.py create) before ending the turn.')
        return
    if not read(session_path(sid)).get('managed_claude'):
        # No watcher process: the source's own Stop event starts the successor,
        # so an interrupted turn (which has no Stop) never rotates.
        print(json.dumps(claude_auto(sid, 'on')))
        print('Claude continuation enabled. At handoff save, run ready --outcome rotate and end the turn; '
              'one background session with Remote Control then starts on the same task.')
        return
    with locked_session(sid) as (s, lp):
        s['auto_status'] = 'requested'; write(session_path(sid), s)
    path = STATE / 'logs' / (sid + '.log')
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('ab') as f:
        subprocess.Popen([sys.executable, str(ROOT / 'tools/continuity/worker.py'), 'watch', sid],
                         stdin=subprocess.DEVNULL, stdout=f, stderr=f, start_new_session=True,
                         env={**os.environ, 'MAD_RECORDS': str(RECORDS), 'MAD_CONTINUITY_STATE': str(STATE)})
    print(f'Continuation watcher requested; status/log: {path}. It must verify host and hook readiness before arming.')


def ready(args):
    with locked_session(args.session) as (state, lp):
        _ready(args, state, lp)


def require_handoff_pressure(sid, transcript=None, engine='codex'):
    """A predecessor's saved handoff is not pressure in this fresh chat."""
    m = read(metrics_path(sid))
    if (m.get('engine') != engine or m.get('phase') not in ('handoff', 'emergency')
            or time.time() - m.get('measured_at', 0) > 300
            or (transcript is not None and m.get('transcript') != str(transcript))):
        raise ValueError('This chat has no current measured handoff pressure. Continue the saved task here; '
                         'do not repeat the predecessor handoff. --owner-requested is only for a new direct request for another chat.')


def finish_research(args):
    """Allow completed/blocked unbound research to stop without making a successor."""
    sid = ident(args.session)
    state = read(session_path(sid))
    if state:
        if state.get('kind') != 'research':
            raise ValueError('Use ready for this numbered implementation task')
        return ready(argparse.Namespace(session=sid, outcome=args.outcome, next_action=args.reason))
    from next_session import source_info, lifecycle, locked
    info = source_info(sid)
    if not in_project(info['cwd']) or lifecycle(info['path']).get('event') != 'task_started':
        raise ValueError('Finish research only from its active workspace turn')
    directory = STATE / 'research' / sid
    with locked(directory) as lp:
        if read(session_path(sid)) or read(lp):
            raise ValueError('Research ownership changed; inspect before finishing')
        write(session_path(sid), dict(session=sid, engine='codex', kind='research', task=None,
              worktree=str(directory), cwd=info['cwd'], record=str(directory / 'CURRENT.md'),
              status=args.outcome, next_action=args.reason, ready_at=time.time(),
              auto_status='manual'))
        write(lp, {'session': sid, 'status': args.outcome, 'task': None})
    print(f'{args.outcome}: research; {args.reason}. No successor requested.')


def reopen_research(args):
    """Explicit new owner authorization can reopen research, never a successor's lease."""
    from next_session import source_info, lifecycle
    info = source_info(args.session)
    if not in_project(info['cwd']) or lifecycle(info['path']).get('event') != 'task_started':
        raise ValueError('Reopen research only during its active workspace turn')
    with locked_session(args.session) as (s, lp):
        if (s.get('kind') != 'research' or s.get('status') not in ('done', 'blocked', 'cancelled')
                or s.get('successor') or read(lp).get('session') != args.session):
            raise ValueError('Only terminal research still owning its checkpoint can be explicitly reopened')
        write(STATE / 'reopened' / (args.session + '-' + str(time.time_ns()) + '.json'), s)
        s.update(status='working', scope=args.scope, cwd=info['cwd'], started=time.time(), auto_status='manual')
        s.pop('app_chain', None)
        s.pop('handoff_owner_requested', None)
        write(session_path(args.session), s)
        write(lp, {'session': args.session, 'status': 'working', 'task': None})
    print('Research reopened for the new direct owner request; continue in this chat.')


def _ready(args, state, lp):
    p = session_path(args.session)
    if not state or (state['status'] not in ('working', 'armed') and
                     not (state['status'] == 'rotate' and args.outcome == 'blocked')):
        raise ValueError('Session not active or already handed off')
    if args.outcome == 'rotate' and state.get('auto_status') in ('app_enabled', CLAUDE_BG, AGY_AUTO):
        if not getattr(args, 'owner_requested', False):
            require_handoff_pressure(state['session'], engine=state['engine'])
    if state['status'] == 'rotate' and args.outcome == 'blocked':
        from next_session import reservation, request_path
        try:
            pending = read(reservation(state['worktree']))
            if pending:
                req = read(request_path(pending['request']))
                if req.get('source') == state['session'] and req.get('status') != 'activated':
                    req['status'] = 'cancelled'
                    write(request_path(req['request']), req)
        except (OSError, ValueError, KeyError) as e:
            # The blocked source also invalidates automatic activation. Keep the
            # damaged receipt for diagnosis instead of trapping the owner here.
            state['handoff_receipt_error'] = str(e)
    from next_session import checkpoint_snapshot
    record = Path(state['record']) if state.get('kind') == 'research' else task_path(state['task'])
    terminal_research_without_record = (state.get('kind') == 'research' and args.outcome in ('done', 'blocked')
                                       and not record.exists())
    snap = ({'branch': 'research', 'head': '', 'dirty': ''} if terminal_research_without_record
            else checkpoint_snapshot(state))
    if args.outcome == 'rotate' and snap['branch'] != state['baseline']['branch']:
        raise ValueError('Branch changed; reconcile before handing off')
    if args.outcome == 'rotate' and snap['dirty']:
        raise ValueError('Automatic handoff requires a clean task worktree. Preserve unrelated edits and use a manual handoff if necessary.')
    text = '' if terminal_research_without_record else record.read_text()
    if not terminal_research_without_record and 'CURRENT' not in text[:16000]:
        raise ValueError('Task needs a current handoff near the top')
    state.update(status=args.outcome, ready_at=time.time(), checkpoint=snap,
                 record=str(record), record_sha=None if terminal_research_without_record else hashlib.sha256(record.read_bytes()).hexdigest(),
                 next_action=args.next_action, handoff_owner_requested=getattr(args, 'owner_requested', False))
    write(p, state)
    if args.outcome in ('done', 'blocked') and read(lp).get('session') == state['session']:
        write(lp, {'session': state['session'], 'status': args.outcome, 'task': state['task']})
    if args.outcome == 'rotate' and state.get('auto_status') == 'app_enabled':
        print('APP CONTINUATION: follow mad-next now to prepare/begin/create/confirm one successor, then end the turn.')
        return
    if args.outcome == 'rotate' and state.get('auto_status') == AGY_AUTO:
        print('ANTIGRAVITY CONTINUATION: follow mad-next now (next_session.py prepare/begin, agy_next.py create, confirm), then end the turn.')
        return
    if args.outcome == 'rotate' and state.get('auto_status') == CLAUDE_BG:
        print(f'rotate: task {state["task"]}; {snap["branch"]}@{snap["head"][:12]}. End this turn now. Ending it starts one '
              f'background Claude session with Remote Control named "{successor_name(state)}"; tell the owner that name '
              '(claude attach opens it on this computer). Do not start it yourself and do not continue task work here.')
        return
    print(f'{args.outcome}: task {state["task"]}; {snap["branch"]}@{snap["head"][:12]}. End this turn now.')


def in_project(cwd):
    cwd = Path(cwd).resolve()
    # A chat opened in the workspace folder itself (MAD_WORKSPACE: a folder above the project) belongs to the project.
    workspace = os.environ.get('MAD_WORKSPACE')
    if workspace and cwd == Path(workspace).resolve():
        return True
    try:
        return git(cwd, 'rev-parse', '--path-format=absolute', '--git-common-dir') == git(RECORDS, 'rev-parse', '--path-format=absolute', '--git-common-dir')
    except (subprocess.CalledProcessError, FileNotFoundError):
        return False


def agy_hook_output(event, text):
    if event in ('SessionStart', 'PreInvocation'):
        return {'injectSteps': [{'systemMessage': {'systemMessage': text}}]}
    return {}


def hook(engine, data):
    cwd = data.get('cwd') or ((data.get('workspacePaths') or [None])[0]) or os.getcwd()
    if not in_project(cwd):
        return {}, 0
    raw_sid = data.get('session_id') or data.get('conversationId') or (
        os.environ.get('ANTIGRAVITY_CONVERSATION_ID') if engine == 'antigravity' else None)
    sid = ident(raw_sid)
    event = data.get('hook_event_name') or data.get('hookEventName') or 'PostToolUse'
    stop_active = bool(data.get('stop_hook_active') or data.get('continuationActive'))
    if data.get('agent_id') or data.get('agent_type'):
        return {}, 0
    if engine == 'antigravity' and event == 'PreInvocation':
        items = pop_agy_notices(sid)
        if items:
            return agy_hook_output('PreInvocation', '\n\n'.join(items)), 0
        return {}, 0
    if event == 'PreCompact':
        if engine == 'codex' and data.get('trigger') == 'manual' and policy().get('codex_manual_compaction') is True:
            try:
                write(STATE / 'manual-compactions' / (sid + '.json'),
                      {'session': sid, 'allowed_at': time.time(), 'trigger': 'manual'})
            except OSError:
                pass
            return {}, 0
        try:
            write(STATE / 'guards' / (sid + '.json'), {'engine': engine, 'session': sid,
                  'event': event, 'trigger': data.get('trigger'), 'blocked_at': time.time()})
        except OSError:
            pass  # Audit failure must never turn a compaction refusal into allow.
        msg = 'Continuity: compaction blocked. Continue from the saved handoff in a fresh chat; do not retry normal prompts in this full chat.'
        if engine == 'codex' and policy().get('codex_manual_compaction'):
            msg += ' The owner can use /compact manually for an explicit emergency rescue.'
        if engine == 'claude':
            return {'decision': 'block', 'reason': msg}, 0
        return {'continue': False, 'stopReason': msg, 'systemMessage': msg}, 0
    state = read(session_path(sid))
    if event == 'SessionEnd' and state.get('status') in ('measuring', 'rotate', 'rotated', 'done', 'blocked'):
        return {}, 0
    if event in ('Interrupt', 'StopFailure', 'SessionEnd') and state:
        cancel_chain(sid)
        return {}, 0
    if engine == 'claude' and state and data.get('permission_mode'):
        with locked_session(sid) as (current, lp):
            current['claude_permission_mode'] = data['permission_mode']
            effort = data.get('effort')
            if isinstance(effort, dict):
                current['claude_effort'] = effort.get('level')
            # Where the owner's chat was opened; the session's cwd moves with cd.
            if os.environ.get('CLAUDE_PROJECT_DIR') and not current.get('claude_project_dir'):
                current['claude_project_dir'] = os.environ['CLAUDE_PROJECT_DIR']
            write(session_path(sid), current)
        state = read(session_path(sid))
    if (engine == 'claude' and event == 'Stop' and state.get('status') == 'rotate'
            and state.get('auto_status') == CLAUDE_BG):
        # The completed turn is the handoff point. Stop does not fire for an
        # interrupted turn, so the owner pressing Esc never launches a successor.
        from worker import claude_bg_next
        try:
            child = claude_bg_next(sid, data.get('transcript_path'))
        except Exception as e:
            msg = (f'Continuity: the next session was NOT started: {type(e).__name__}: {e}. The handoff is saved; '
                   f'resume manually with /mad-resume {state["task"]}.')
            if not data.get('stop_hook_active'):
                return {'decision': 'block', 'reason': msg + ' Tell the owner exactly this; do not retry or start a session yourself.'}, 0
            return {'systemMessage': msg}, 0
        return {'systemMessage': f'Continuity: next session started in the background with Remote Control: '
                f'"{child["claude_name"]}" (on this computer: claude attach {child.get("claude_bg_id") or child["session"][:8]}).'}, 0
    if event == 'SessionStart':
        msg = (f'Mad continuity session ID: {sid}. For authorized task work use the bounded packet and bind this ID; '
               'Read current SESSION.md. ' + ACTIVE_WORK_GUIDANCE)
        if engine == 'antigravity':
            return agy_hook_output('SessionStart', msg), 0
        return {'hookSpecificOutput': {'hookEventName': event, 'additionalContext': msg}}, 0
    # ready/rotate is only a checkpoint. A confirmed child is the handoff.
    if engine in ('codex', 'antigravity') and state.get('status') == 'rotate' and state.get('auto_status') in ('app_enabled', AGY_AUTO):
        from next_session import reservation, request_path
        pending = read(reservation(state['worktree']))
        receipt = read(request_path(pending['request'])) if pending else {}
        confirmed = (receipt.get('source') == sid and receipt.get('status') in ('created', 'activated')
                     and receipt.get('child') and receipt.get('app_chain') == state.get('app_chain')
                     and receipt.get('created_at', 0) >= state.get('ready_at', 0)
                     and (engine == 'antigravity' or not data.get('turn_id') or receipt.get('source_turn') == data['turn_id']))
        if event == 'Stop' and not confirmed and not stop_active:
            route = 'prepare-research' if state.get('kind') == 'research' else 'mad-next'
            reason = f'Handoff unfinished: use {route} to finish prepare/begin/create/confirm of one successor now. ready rotate alone is not completion. If a real blocker prevents creation, report it and use session.py ready --outcome blocked; do not retry around it.'
            if engine == 'antigravity':
                return {'decision': 'continue', 'reason': reason}, 0
            return {'decision': 'block', 'reason': reason}, 0
        if event == 'PreToolUse' and not confirmed:
            msg = 'Handoff unfinished. Finish the saved receipt and confirm the fresh chat before ending. Do not resume task implementation in this source.'
            if engine == 'antigravity':
                queue_agy_notice(sid, msg)
                return {}, 0
            return {'hookSpecificOutput': {'hookEventName': event, 'additionalContext': msg}}, 0
    if event == 'PreToolUse' and state:
        lease = read(lease_path(state['worktree']))
        if lease.get('session') != sid or state['status'] in ('rotated', 'cancelled', 'rotate', 'done', 'blocked'):
            # Registry status governs automatic launches, not the owner's later
            # instructions. A blanket deny also prevents saving and inspecting
            # status, leaving a completed/interrupted chat permanently unusable.
            key = [state['status'], lease.get('session'), lease.get('status')]
            notice = STATE / 'notices' / (sid + '.json')
            if read(notice).get('ownership') == key:
                return {}, 0
            msg = (f'Mad continuity: this session is {state["status"]}; '
                   f'worktree lease: {lease.get("session", "none")} ({lease.get("status", "unknown")}). '
                   'This is an automation status, not a tool restriction. Follow the latest direct owner request, '
                   'including saving notes/checkpoints and committing your own work. Do not resume old work automatically. '
                   'Before code edits or commits, check for another active worker; preserve its changes. '
                   'If ownership conflicts, save your notes in a separate session-specific checkpoint and reconcile '
                   'before changing shared code. Saving does not rearm or restart this continuation chain.')
            write(notice, {'ownership': key})
            # No allow/deny override: ordinary app permissions still apply.
            if engine == 'antigravity':
                queue_agy_notice(sid, msg)
                return {}, 0
            return {'hookSpecificOutput': {'hookEventName': event, 'additionalContext': msg}}, 0
        if state['status'] in ('working', 'armed') and lease.get('status') == 'working':
            notice = STATE / 'notices' / (sid + '-work-rule-v2.json')
            if not read(notice):
                write(notice, {'delivered_at': time.time()})
                if engine == 'antigravity':
                    queue_agy_notice(sid, ACTIVE_WORK_GUIDANCE)
                    return {}, 0
                return {'hookSpecificOutput': {'hookEventName': event,
                        'additionalContext': ACTIVE_WORK_GUIDANCE}}, 0
    if state and state.get('status') not in ('working', 'armed', 'measuring'):
        # A finished/blocked/handed-off chat can still save on owner request,
        # but cannot acquire fresh automatic-handoff instructions from old usage.
        if engine == 'antigravity' and event == 'Stop':
            write(agy_stopped_path(sid), {'session': sid, 'stopped_at': time.time(),
                  'termination_reason': data.get('terminationReason'), 'status': state.get('status')})
        return {}, 0
    transcript = data.get('transcript_path') or data.get('transcriptPath')
    if not transcript or not Path(transcript).exists():
        if engine == 'antigravity' and event == 'Stop':
            write(agy_stopped_path(sid), {'session': sid, 'stopped_at': time.time(),
                  'termination_reason': data.get('terminationReason'), 'status': state.get('status')})
        return {}, 0
    mp = metrics_path(sid)
    mp.parent.mkdir(parents=True, exist_ok=True)
    with mp.with_suffix('.lock').open('w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        old = read(mp)
        m = measure(transcript, engine, old)
        status = read(STATE / 'statusline' / (sid + '.json'))
        if engine == 'claude' and status.get('window'):
            m['window'] = status['window']
            m['compact_at'] = None
        if engine == 'antigravity' and not m.get('window'):
            m['window'] = policy().get('antigravity_default_window') or 1000000
        explicit = configured_limit(engine, m.get('model'), cwd, RECORDS)
        if explicit:
            m['compact_at'] = min(explicit, m.get('compact_at') or explicit)
        # Unknown is explicit; do not invent a model capacity from its name.
        growth = max(0, m.get('context', 0) - old.get('context', 0))
        m['max_growth'] = max(old.get('max_growth', 0), growth if old.get('context') else 0)
        lim = thresholds(m.get('window'), m.get('compact_at'), m['max_growth'], engine=engine)
        stage = phase(m.get('context', 0) + m.get('pending_tokens', 0), lim)
        m.update(engine=engine, transcript=str(transcript), limits=lim, phase=stage, measured_at=time.time())
        text = None
        auto_error = None
        if engine == 'codex' and state.get('status') == 'working':
            from next_session import adopt_workspace_policy
            try:
                adopt_workspace_policy(sid, transcript)
            except (ValueError, OSError) as e:
                auto_error = f'Automatic continuation unavailable: {e}. Save a manual handoff and report this blocker.'
                m['auto_error'] = str(e)
            state = read(session_path(sid))
        if event in ('PreToolUse', 'PostToolUse', 'Stop', 'SessionStart'):
            changed = stage != old.get('notified_phase')
            if stage == 'checkpoint' and changed:
                text = 'CONTEXT CHECKPOINT: refresh the task CURRENT block now, then keep working. This is not a stop request.'
            elif stage in ('handoff', 'emergency') and (engine in ('codex', 'antigravity') or changed or m.get('calls', 0) - old.get('notified_calls', 0) >= 8):
                text = ('CONTEXT HANDOFF: finish only a small safe step. Save decisions, rejected attempts, tests and next action '
                        'in task CURRENT; commit your work. If bound, run tools/continuity/session.py ready --session ' + sid +
                        ' --outcome rotate --next-action "the precise remaining step", then end the turn. '
                        'If blocked/done, use that outcome instead. Never compact or start another investigation.')
            elif stage == 'unknown' and changed:
                text = ('Context capacity is not yet measured. Keep ordinary checkpoints; do not stop based on call count. '
                        'The pre-compaction guard remains the backstop. Claude status-line telemetry supplies capacity.')
            if text and stage in ('handoff', 'emergency') and state.get('auto_status') == CLAUDE_BG and state.get('status') == 'working':
                text = text.replace('then end the turn.', 'then end the turn: that starts one fresh background Claude session with Remote Control on the same task. The owner enabled this chain; do not ask again and do not start a session yourself. Only rotate while authorized work remains and no owner choice blocks it.')
            if text and stage in ('handoff', 'emergency') and state.get('auto_status') == 'app_enabled':
                text = text.replace('then end the turn.', 'then follow mad-next to prepare/begin/create/confirm one app successor before ending the turn. The owner-enabled app chain is authorization; do not ask again. Check its status and stop if disabled or blocked.')
            if text and stage in ('handoff', 'emergency') and state.get('auto_status') == AGY_AUTO:
                text = text.replace('then end the turn.', 'then follow mad-next (next_session.py prepare/begin, agy_next.py create, confirm) to create one fresh Antigravity conversation before ending the turn. The owner-enabled chain is authorization; do not ask again.')
            if engine in ('codex', 'antigravity') and not state and (
                    (engine == 'codex' and policy().get('codex_auto_handoff') is True) or
                    (engine == 'antigravity' and policy().get('antigravity_auto_handoff') is True)
            ) and stage in ('checkpoint', 'handoff', 'emergency'):
                record = STATE / 'research' / sid / 'CURRENT.md'
                create_cmd = ('next_session.py prepare-research --source ' + sid + ' --record ' + str(record) +
                              ' --scope "same authorized objective" --next-action "remaining step"; then begin, ' +
                              ('agy_next.py create, and end.' if engine == 'antigravity' else
                               'create one fresh chat in this project with receipt model/effort, confirm, and end. Owner authorized automatic handoffs; no new confirmation needed.'))
                text = (f'CONTEXT {"CHECKPOINT" if stage == "checkpoint" else "HANDOFF"}: save decisions, rejected attempts, evidence and unfinished work now. '
                        'For implementation bind the actual numbered task. For research save ' + str(record) +
                        ' with CURRENT and headings ## Objective, ## Decisions, ## Unfinished, ## Sources. '
                        + ('Then continue.' if stage == 'checkpoint' else create_cmd))
            elif engine in ('codex', 'antigravity') and state.get('kind') == 'research' and state.get('auto_status') in ('app_enabled', AGY_AUTO) and stage in ('handoff', 'emergency'):
                create_hint = 'begin and agy_next.py create' if engine == 'antigravity' else 'begin/create/confirm one successor with receipt settings'
                text = (f'CONTEXT HANDOFF: save {state["record"]} with decisions, evidence and unfinished work. '
                        f'Run next_session.py prepare-research --source {sid} --record {state["record"]} '
                        f'--scope "{state["scope"]}" --next-action "remaining step", then {create_hint}. '
                        'End after confirmation. Do not compact automatically or ask again for handoff permission.')
            if engine in ('codex', 'antigravity') and stage in ('handoff', 'emergency') and (not state or state.get('kind') == 'research'):
                text += (' Only rotate while authorized work remains. If the entire research scope is complete or a real blocker remains, '
                         f'use session.py finish-research --session {sid} --outcome done|blocked --reason "result or blocker" '
                         'and end without creating another chat.')
            if text:
                if auto_error:
                    text += ' ' + auto_error
                m.update(notified_phase=stage, notified_calls=m.get('calls', 0))
        write(mp, m)
    if text:
        if event == 'Stop':
            auto_research = ((engine == 'codex' and policy().get('codex_auto_handoff') is True) or
                             (engine == 'antigravity' and policy().get('antigravity_auto_handoff') is True))
            if stage in ('handoff', 'emergency') and (state.get('status') in ('working', 'armed') or (not state and auto_research)) and not stop_active:
                if engine == 'antigravity':
                    return {'decision': 'continue', 'reason': text}, 0
                return {'decision': 'block', 'reason': text}, 0
            if engine == 'antigravity':
                write(agy_stopped_path(sid), {'session': sid, 'stopped_at': time.time(),
                      'termination_reason': data.get('terminationReason'), 'status': state.get('status')})
            return {}, 0
        if engine == 'antigravity':
            queue_agy_notice(sid, text)
            return {}, 0
        return {'hookSpecificOutput': {'hookEventName': event, 'additionalContext': text}}, 0
    if engine == 'antigravity' and event == 'Stop':
        write(agy_stopped_path(sid), {'session': sid, 'stopped_at': time.time(),
              'termination_reason': data.get('terminationReason'), 'status': state.get('status')})
    return {}, 0


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest='command', required=True)
    q = sub.add_parser('packet'); q.add_argument('task', type=int)
    q = sub.add_parser('bind'); q.add_argument('task', type=int); q.add_argument('--engine', choices=['claude', 'codex', 'antigravity'], required=True)
    q.add_argument('--session'); q.add_argument('--worktree', required=True); q.add_argument('--scope', required=True); q.add_argument('--auto', action='store_true')
    q.add_argument('--manual', action='store_true'); q.add_argument('--reopen', action='store_true')
    q = sub.add_parser('ready'); q.add_argument('--session', required=True); q.add_argument('--outcome', choices=['rotate', 'done', 'blocked'], required=True); q.add_argument('--next-action', required=True)
    q.add_argument('--owner-requested', action='store_true', help='Only for a new direct owner request for a fresh chat, not ordinary resume')
    q = sub.add_parser('finish-research'); q.add_argument('--session', required=True)
    q.add_argument('--outcome', choices=['done', 'blocked'], required=True); q.add_argument('--reason', required=True)
    q = sub.add_parser('reopen-research'); q.add_argument('--session', required=True); q.add_argument('--scope', required=True)
    q = sub.add_parser('status'); q.add_argument('--session')
    q = sub.add_parser('cancel'); q.add_argument('--session', required=True)
    q = sub.add_parser('claude-auto'); q.add_argument('mode', choices=['on', 'off', 'status']); q.add_argument('--session', required=True)
    q = sub.add_parser('hook'); q.add_argument('--engine', choices=['claude', 'codex', 'antigravity'], required=True)
    q = sub.add_parser('statusline')
    a = p.parse_args()
    if a.command == 'packet':
        print(packet(a.task))
    elif a.command == 'bind':
        bind(a)
    elif a.command == 'ready':
        ready(a)
    elif a.command == 'finish-research':
        finish_research(a)
    elif a.command == 'reopen-research':
        reopen_research(a)
    elif a.command == 'status':
        paths = [session_path(a.session)] if a.session else sorted((STATE / 'sessions').glob('*.json'))
        for path in paths:
            s = read(path); m = read(metrics_path(s['session']))
            print(json.dumps({k: s.get(k) for k in ['session', 'task', 'engine', 'status', 'auto_status', 'worktree', 'generation', 'successor', 'watcher_error']} | {'context': m.get('context'), 'window': m.get('window'), 'phase': m.get('phase')}))
    elif a.command == 'claude-auto':
        print(json.dumps(claude_auto(a.session, a.mode)))
    elif a.command == 'cancel':
        cancel_chain(a.session)
        print('Continuation cancelled; interrupt any active worker separately in its app.')
    elif a.command == 'statusline':
        d = json.load(sys.stdin); sid = ident(d['session_id']); w = d.get('context_window') or {}
        # The status line reports the window only; Claude sends no compaction threshold
        # (no auto_compact_limit in CLI 2.1.330), so the window-based ceiling applies.
        write(STATE / 'statusline' / (sid + '.json'), {'window': w.get('context_window_size'), 'time': time.time()})
        m = read(metrics_path(sid))
        print({'checkpoint': ' | checkpoint; continue', 'handoff': ' | handoff due', 'emergency': ' | handoff overdue'}.get(m.get('phase'), ''), end='')
    else:
        data = json.load(sys.stdin)
        try:
            out, code = hook(a.engine, data)
            if out: print(json.dumps(out))
            return code
        except Exception as e:
            # Visible diagnostic, no destructive fallback or fabricated success.
            msg = f'Mad context monitor unavailable: {type(e).__name__}: {e}'
            ev = data.get('hook_event_name') or data.get('hookEventName')
            stop_active = bool(data.get('stop_hook_active') or data.get('continuationActive'))
            if ev == 'PreCompact':
                print(json.dumps({'continue': False, 'stopReason': msg, 'decision': 'block', 'reason': msg}))
            elif ev == 'Stop' and not stop_active:
                key = 'continue' if a.engine == 'antigravity' else 'block'
                print(json.dumps({'decision': key, 'reason': msg + '. Save and report the concrete blocker; do not claim a completed handoff or retry creation blindly.'}))
            elif a.engine == 'antigravity' and ev in ('SessionStart', 'PreInvocation'):
                print(json.dumps(agy_hook_output(ev, msg)))
            elif a.engine == 'antigravity':
                print('{}')
            else:
                print(json.dumps({'systemMessage': msg}))
            return 0
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (ValueError, RuntimeError, subprocess.CalledProcessError) as e:
        print(str(e), file=sys.stderr); sys.exit(1)
