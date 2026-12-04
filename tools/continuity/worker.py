#!/usr/bin/env python3
"""Bounded fresh-session continuation. Never forks history or approves actions."""
import sys
if sys.version_info < (3, 11):                                   # the system python3 of macOS can be older
    sys.exit('The mad- commands need Python 3.11 or newer; this is Python %d.%d. '
             'Install a newer one (on macOS: brew install python) and run the command with it.' % sys.version_info[:2])
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid

from rpc import Client
from session import (ROOT, RECORDS, STATE, read, write, session_path, lease_path,
                     snapshot, task_path, packet, metrics_path)
from session import locked_session, MAX_CHAIN_HOURS

ACTIVE_PROCESSES = []


def claude_preflight(expected_hash=None):
    path = STATE / 'claude-settings.json'
    d = json.loads(path.read_text())
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if expected_hash and digest != expected_hash:
        raise ValueError('Managed Claude settings changed during the chain; review before restarting')
    script = str(ROOT / 'tools/continuity/session.py')
    for event in ('SessionStart', 'PreToolUse', 'PostToolUse', 'PreCompact', 'Stop', 'StopFailure', 'SessionEnd'):
        commands = [h.get('command', '') for g in d.get('hooks', {}).get(event, []) for h in g.get('hooks', [])]
        if not any(script in c and '--engine claude' in c for c in commands):
            raise ValueError(f'Managed Claude {event} continuity hook missing')
    if not Path(script).is_file():
        raise ValueError('Managed Claude hook implementation missing')
    if not d.get('permissions', {}).get('deny'):
        raise ValueError('Managed Claude deny rules missing')
    return digest


def launch_claude(s, model, env):
    """Measure this exact native session before work, then resume without compacting.

    Print mode does not promise interactive status-line telemetry. Its result's
    modelUsage.contextWindow is the measured source, not a model-name guess.
    """
    sid = s['session']
    base = ['claude', '-p', '--model', model, '--effort', s['claude_effort'], '--add-dir', str(STATE),
            '--permission-mode', s['claude_permission_mode'], '--settings', str(STATE / 'claude-settings.json')]
    warm = subprocess.run(base + ['--session-id', sid, '--output-format', 'json', '--max-turns', '1',
        'Mad continuity startup measurement only. Do not use tools or change anything. Reply only READY.'],
        cwd=s['worktree'], env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)
    result = json.loads(warm.stdout)
    if warm.returncode or result.get('is_error') or result.get('permission_denials'):
        raise ValueError('Claude startup measurement failed; no work started')
    models = result.get('modelUsage') or {}
    if len(models) != 1:
        raise ValueError('Ambiguous Claude runtime capacity')
    actual, usage = next(iter(models.items()))
    window = usage.get('contextWindow')
    if not window:
        raise ValueError('Claude did not report its context capacity')
    write(STATE / 'statusline' / (sid + '.json'), {'window': window, 'time': time.time(), 'source': 'native modelUsage.contextWindow'})
    write(STATE / 'logs' / (sid + '.startup.json'), {'session': sid, 'model': actual, 'usage': usage})
    # The measurement's SessionEnd is expected; keep the registry active for work.
    with locked_session(sid) as (latest, lp):
        if latest.get('status') not in ('working', 'measuring'):
            raise ValueError('Claude chain cancelled during startup measurement')
        latest['status'] = 'working'; write(session_path(sid), latest)
        with (STATE / 'logs' / (sid + '.claude.jsonl')).open('ab') as f:
            proc = subprocess.Popen(base + ['--resume', sid, '--verbose', '--output-format', 'stream-json', prompt(latest)],
                                    cwd=s['worktree'], env=env, stdin=subprocess.DEVNULL, stdout=f, stderr=f)
    ACTIVE_PROCESSES.append(proc)
    return proc


def log(message):
    print(time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), message, flush=True)


def validate_handoff(s):
    if s.get('status') != 'rotate':
        raise ValueError('Only an explicit rotate outcome can start a successor')
    if time.time() - s['started'] >= MAX_CHAIN_HOURS * 3600:
        raise ValueError('Continuation time budget reached')
    if snapshot(s['worktree']) != s['checkpoint']:
        raise ValueError('Git changed after the handoff; refusing overlapping work')
    if s['checkpoint']['dirty']:
        raise ValueError('Automatic handoff requires a clean worktree')
    if hashlib.sha256(Path(s['record']).read_bytes()).hexdigest() != s['record_sha']:
        raise ValueError('Task record changed after the handoff; reconcile explicitly')
    lease = read(lease_path(s['worktree']))
    if lease.get('session') != s['session']:
        raise ValueError('Worktree lease belongs to another session')
    previous = s.get('previous_checkpoint')
    current = (s['checkpoint']['head'], s['record_sha'], s['next_action'])
    if previous and tuple(previous) == current:
        raise ValueError('Repeated unchanged handoff; refusing a restart loop')
    return current


def transfer(s, new_id):
    lp = lease_path(s['worktree'])
    with lp.with_suffix('.lock').open('w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if read(session_path(s['session'])).get('status') != 'rotate':
            raise ValueError('Continuation was cancelled')
        current = validate_handoff(s)
        child = dict(s)
        for key in ('checkpoint', 'record_sha', 'ready_at', 'watcher_error', 'successor'):
            child.pop(key, None)
        child.update(session=new_id, status='working', generation=s['generation'] + 1,
                     baseline=s['checkpoint'], parent=s['session'], previous_checkpoint=list(current))
        write(session_path(new_id), child)
        s.update(status='rotated', successor=new_id)
        write(session_path(s['session']), s)
        write(lp, {'session': new_id, 'status': 'working', 'task': s['task']})
        return child


def prompt(s):
    return (f'Continue the already authorized task {s["task"]} in a fresh session. '
            f'Authorized scope: {s["scope"]}\nCode worktree: {s["worktree"]}\n'
            f'Current shared records: {RECORDS}\nNext action: {s.get("next_action", "read the current handoff")}\n'
            f'Continuation generation: {s["generation"]}. Session ID: {s["session"]}.\n'
            'Read current the project instructions (AGENTS.md or CLAUDE.md), docs/workflow/SESSION.md and the bounded task packet. '
            'Verify branch, HEAD, task decisions and previous test evidence before editing. '
            'Do not ask questions already answered in the records. Do not expand scope or delegate implementation. '
            'This session is already registered with the continuity watcher; do not bind again. '
            f'When finished or blocked, update the task and run python3 {ROOT}/tools/continuity/session.py ready '
            f'--session {s["session"]} --outcome done (or blocked) --next-action "explanation", then end. '
            'At the context handoff warning use outcome rotate only if authorized work remains. '
            'A stop/interruption from the owner cancels continuation. No automatic approval or escalation.\n\n' + packet(s['task']))


def api_keys_in(pid):
    """API credential variables set in a running process; [] when none or unreadable."""
    keys = ('ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN')
    try:
        raw = Path(f'/proc/{int(pid)}/environ').read_bytes()
    except (TypeError, ValueError):
        return []
    except OSError:
        if Path('/proc/self/stat').exists():
            return []
        # macOS and the BSDs have no /proc: `ps eww` prints the environment after the command.
        try:
            text = subprocess.run(['ps', 'eww', '-o', 'command=', '-p', str(int(pid))], capture_output=True, text=True,
                                  errors='replace', timeout=15, stdin=subprocess.DEVNULL).stdout
        except (OSError, subprocess.TimeoutExpired):
            return []
        return [k for k in keys if f' {k}=' in text]
    names = {item.split(b'=', 1)[0] for item in raw.split(b'\0') if b'=' in item}
    return [k for k in keys if k.encode() in names]


def claude_bg_next(sid, transcript=None):
    """Start the successor of an interactive Claude session.

    Called from the source's Stop hook after `ready --outcome rotate`. The child is a
    normal interactive session in the background with Remote Control, so the owner can
    read and answer it from this computer (claude attach) or remotely. Same model,
    effort and permission mode; nothing is approved for it.
    """
    from session import CLAUDE_BG, owner_prompt_after, successor_name
    s = read(session_path(sid))
    if s.get('engine') != 'claude' or s.get('auto_status') != CLAUDE_BG or s.get('managed_claude'):
        raise ValueError('Claude continuation is not enabled for this session')
    m = read(metrics_path(sid))
    if owner_prompt_after(transcript or m.get('transcript') or '', s['ready_at']):
        raise ValueError('a new owner message arrived after the handoff was saved, so this chat was redirected')
    validate_handoff(s)
    model, mode, effort = m.get('model'), s.get('claude_permission_mode'), s.get('claude_effort')
    if not model or not mode or not effort:
        raise ValueError('model, effort or permission mode of this chat is unmeasured; no guessed successor settings')
    cwd = s.get('claude_project_dir')
    if not cwd or not Path(cwd).is_dir():
        raise ValueError('the folder this chat was opened in is unknown')
    name = successor_name(s)
    env = dict(os.environ)
    # Subscription sessions only; the child is a new top-level session.
    for key in ('ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN', 'CLAUDECODE', 'CLAUDE_CODE_ENTRYPOINT'):
        env.pop(key, None)
    if os.environ.get('MAD_CLAUDE_CONFIG_DIR'):          # a second Claude account: name its config folder
        env['CLAUDE_CONFIG_DIR'] = os.environ['MAD_CLAUDE_CONFIG_DIR']
    # A background session takes its own ID (--session-id is ignored with --bg, seen
    # live), so start it first and register the ID it really got. Until
    # then the source keeps the lease; the child is told to use the ID from its hook.
    pending = dict(s, generation=s['generation'] + 1,
                   session='<the "Mad continuity session ID" from your SessionStart hook context>')
    # The Stop hook that calls this is killed at 60 s (install.py). Launch and lookup
    # share a 45 s budget so the cleanup `claude stop` below (10 s) always gets to run;
    # a killed hook would leave an unregistered child working beside the lease holder.
    deadline = time.monotonic() + 45
    try:
        run = subprocess.run(['claude', '--bg', '--remote-control', name, '-n', name,
                              '--model', model, '--effort', effort, '--permission-mode', mode, prompt(pending)],
                             cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise ValueError(f'could not start the background session: {e}')
    import re
    found = re.search(r'backgrounded · (\S+)', run.stdout)
    if run.returncode or not found:
        raise ValueError('claude --bg failed: ' + (run.stderr or run.stdout).strip()[-300:])
    bg_id, new_id = found[1], None
    try:
        row = None
        while True:
            left = deadline - time.monotonic()
            if left < 1:
                break
            listed = subprocess.run(['claude', 'agents', '--json'], cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                    capture_output=True, text=True, timeout=min(10, left))
            try:
                rows = json.loads(listed.stdout)
            except ValueError:
                rows = []
            row = next((r for r in rows if isinstance(r, dict) and r.get('id') == bg_id and r.get('sessionId')), None)
            if row:
                new_id = row['sessionId']
                break
            time.sleep(min(1, max(0, deadline - time.monotonic())))
        if not new_id:
            raise ValueError('the started session did not report its session ID within 45 s')
        # A background session inherits the environment of the daemon that runs it,
        # not this launch's, so the keys removed above may still reach it.
        leaked = api_keys_in(row.get('pid'))
        if leaked:
            raise ValueError('it runs with ' + ', '.join(leaked) + ' set (inherited from the background daemon); '
                             'subscription sessions only. Restart the daemon without them')
        child = transfer(s, new_id)
    except (OSError, subprocess.TimeoutExpired, ValueError) as e:
        # An unregistered worker must not keep running on the task.
        try:
            subprocess.run(['claude', 'stop', bg_id], cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
        except (OSError, subprocess.TimeoutExpired) as stop_error:
            raise ValueError(f'started session {bg_id} could not be registered ({e}) and stopping it failed '
                             f'({stop_error}); stop it with: claude stop {bg_id}')
        raise ValueError(f'started session {bg_id} could not be registered and was stopped: {e}')
    with locked_session(new_id) as (latest, lp):
        latest.update(claude_name=name, claude_bg_id=bg_id)
        write(session_path(new_id), latest)
        child = latest
    with (STATE / 'logs' / (sid + '.log')).open('a') as f:
        f.write(time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()) +
                f' Task {s["task"]}: {sid} -> {new_id}; Claude {model}/{effort}/{mode}; "{name}"\n')
    return child


def check_hooks(c, cwd):
    entries = c.call('hooks/list', {'cwds': [str(cwd)]})['data']
    relevant = [h for e in entries for h in e['hooks'] if 'continuity/session.py' in h.get('command', '')]
    events = {h['eventName'].lower() for h in relevant if h['enabled'] and h['trustStatus'] in ('trusted', 'managed')}
    if not {'precompact', 'posttooluse', 'pretooluse', 'stop', 'interrupt'} <= events:
        raise ValueError('Context hooks are not all trusted/active for this worktree. Review /hooks locally; automatic continuation is not armed.')


def codex_watch(sid):
    c = Client()
    try:
        s = read(session_path(sid))
        check_hooks(c, s['worktree'])
        t = c.call('thread/read', {'threadId': sid, 'includeTurns': False})['thread']
        if t['status']['type'] == 'notLoaded':
            raise ValueError('This daemon has not loaded the chat; the desktop app may own it. Use the owner-enabled app continuation path; do not resume it on this daemon.')
        meta = c.call('thread/resume', {'threadId': sid, 'excludeTurns': True})
        with locked_session(sid) as (current, lp):
            current['auto_status'] = 'armed'; write(session_path(sid), current)
        completed = t['status']['type'] == 'idle'
        while True:
            s = read(session_path(sid))
            if s.get('status') in ('done', 'blocked', 'cancelled'):
                log(f'Stopped: {s["status"]}'); return
            if time.time() - s['started'] >= MAX_CHAIN_HOURS * 3600:
                raise ValueError('Continuation time budget reached; no further successor will start')
            # Fresh sessions may have an empty rollout until their first model
            # event. Observe lifecycle notifications rather than racing disk reads.
            for event in c.events:
                if event.get('params', {}).get('threadId') == sid:
                    if event.get('method') == 'turn/started': completed = False
                    if event.get('method') == 'turn/completed': completed = True
            if any(e.get('method') == 'turn/completed' and e.get('params', {}).get('threadId') == sid and
                   e.get('params', {}).get('turn', {}).get('status') in ('interrupted', 'failed') for e in c.events):
                raise ValueError('Worker interrupted or failed; no automatic retry')
            if any(e.get('method') == 'continuity/approvalRequired' for e in c.events):
                raise ValueError('Worker needs user approval; continuation halted')
            c.events.clear()
            if s.get('status') != 'rotate' or not completed:
                try:
                    event = c.receive(2)
                    if 'id' in event and 'method' in event:
                        raise ValueError('Worker needs a client response/approval; no automatic response')
                    c.events.append(event)
                except TimeoutError:
                    pass
                continue
            validate_handoff(s)
            t = c.call('thread/read', {'threadId': sid, 'includeTurns': False})['thread']
            if t['status']['type'] != 'idle':
                time.sleep(2); continue
            turns = c.call('thread/turns/list', {'threadId': sid, 'limit': 1, 'sortDirection': 'desc'})['data']
            if not turns or turns[0]['status'] != 'completed':
                raise ValueError('Source has no completed turn; refusing successor')
            # Refresh actual selected model/effort/permissions after any user changes.
            meta = c.call('thread/resume', {'threadId': sid, 'excludeTurns': True})
            profile = (meta.get('activePermissionProfile') or {}).get('id', '')
            if profile and not profile.startswith(':'):
                raise ValueError('Custom permission profile needs a verified cloning adapter; keep this handoff manual')
            fresh = c.call('thread/start', {'cwd': s['worktree'], 'model': meta['model'],
                'modelProvider': meta['modelProvider'], 'approvalPolicy': meta['approvalPolicy'],
                'approvalsReviewer': meta['approvalsReviewer'], 'sandbox': 'read-only',
                'runtimeWorkspaceRoots': meta.get('runtimeWorkspaceRoots', []),
                'serviceTier': meta.get('serviceTier'), 'projectId': t.get('projectId'),
                'config': {'model_reasoning_effort': meta['reasoningEffort']} if meta.get('reasoningEffort') else {},
                'ephemeral': False})
            new_id = fresh['thread']['id']
            c.call('thread/name/set', {'threadId': new_id, 'name': f'Mad {s["task"]} · continuation {s["generation"] + 1}'})
            child = transfer(s, new_id)
            # No policy broadening: copy the old turn's exact sandbox and approval policy.
            with locked_session(new_id) as (latest, lp):
                if latest['status'] != 'working':
                    raise ValueError('Successor cancelled before launch')
                c.call('turn/start', {'threadId': new_id, 'input': [{'type': 'text', 'text': prompt(child)}],
                     'model': meta['model'], 'effort': meta.get('reasoningEffort'),
                     'sandboxPolicy': meta['sandbox'], 'approvalPolicy': meta['approvalPolicy'],
                     'approvalsReviewer': meta['approvalsReviewer'],
                     'disabledPluginIds': meta.get('disabledPluginIds', [])})
            log(f'Task {s["task"]}: {sid} -> {new_id}; {meta["model"]}/{meta.get("reasoningEffort")}')
            sid = new_id
            completed = False
    finally:
        c.close()


def claude_complete(path, ready_at):
    """An interactive source is eligible only after its final end_turn message.

    The PreToolUse advisory tells retired workers to reconcile ownership before
    editing; it does not prevent later owner-directed saves.
    """
    last = None
    with Path(path).open() as f:
        for line in f:
            try: d = json.loads(line)
            except ValueError: continue
            if d.get('type') in ('user', 'assistant'):
                last = d
    return bool(last and last.get('type') == 'assistant' and
                (last.get('message') or {}).get('stop_reason') == 'end_turn' and
                Path(path).stat().st_mtime >= ready_at)


def claude_watch(sid, child_process=None):
    initial = read(session_path(sid))
    if not initial.get('managed_claude'):
        raise ValueError('Interactive Claude cannot report user interrupts reliably to this watcher. Automatic rotation is disabled here; use worker.py run-claude for a managed chain, or the normal manual handoff.')
    while True:
        s = read(session_path(sid))
        if s.get('status') in ('done', 'blocked', 'cancelled'):
            return
        if time.time() - s['started'] >= MAX_CHAIN_HOURS * 3600:
            raise ValueError('Continuation time budget reached')
        if child_process and child_process.poll() is not None and child_process.returncode != 0:
            raise ValueError('Claude worker failed; no automatic retry')
        m = read(metrics_path(sid))
        if s.get('status') != 'rotate':
            if child_process and child_process.poll() is not None:
                raise ValueError('Claude ended without a rotate/done/blocked handoff; no automatic retry')
            time.sleep(3); continue
        transcript = m.get('transcript')
        if not transcript or not claude_complete(transcript, s['ready_at']):
            time.sleep(2); continue
        if child_process and child_process.poll() is None:
            time.sleep(2); continue
        validate_handoff(s)
        if not m.get('model'):
            raise ValueError('Claude model unmeasured; cannot preserve model choice')
        mode, effort = s.get('claude_permission_mode'), s.get('claude_effort')
        if not mode or not effort:
            raise ValueError('Claude permission/effort telemetry is incomplete; no guessed successor settings')
        claude_preflight(s['claude_settings_sha'])
        new_id = str(uuid.uuid4())
        child = transfer(s, new_id)
        env = dict(os.environ)
        # This project uses subscription sessions; never fall back to paid API jobs.
        for key in ('ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN', 'CLAUDECODE', 'CLAUDE_CODE_ENTRYPOINT'):
            env.pop(key, None)
        out = STATE / 'logs' / (new_id + '.claude.jsonl')
        with locked_session(new_id) as (latest, lp):
            if latest['status'] != 'working':
                raise ValueError('Successor cancelled before launch')
            latest['status'] = 'measuring'; write(session_path(new_id), latest)
        child_process = launch_claude(child, m['model'], env)
        log(f'Task {s["task"]}: {sid} -> {new_id}; Claude {m["model"]}; normal permissions')
        sid = new_id


def watch(sid, child_process=None):
    lockpath = STATE / 'watchers' / (sid + '.lock')
    lockpath.parent.mkdir(parents=True, exist_ok=True)
    with lockpath.open('w') as lock:
        try: fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError: return
        try:
            s = read(session_path(sid))
            write(STATE / 'watchers' / (sid + '.json'), {'pid': os.getpid(), 'session': sid, 'started': time.time()})
            if s['engine'] == 'codex': codex_watch(sid)
            else: claude_watch(sid, child_process)
        except KeyboardInterrupt:
            from session import cancel_chain
            cancel_chain(sid)
            if child_process and child_process.poll() is None:
                child_process.terminate()
            log('User interrupted the managed chain; no successor will start')
        except Exception as e:
            # Preserve the ready handoff. A visible error is safer than a blind retry.
            s = read(session_path(sid))
            s['watcher_error'] = f'{type(e).__name__}: {e}'
            s['auto_status'] = 'unavailable'
            write(session_path(sid), s)
            log(s['watcher_error'])
        finally:
            for proc in ACTIVE_PROCESSES:
                if proc.poll() is None:
                    try: proc.wait(timeout=10)
                    except subprocess.TimeoutExpired: proc.terminate()


def _run_claude(args):
    from session import bind
    settings_sha = claude_preflight()
    sid = str(uuid.uuid4())
    args.session = sid; args.engine = 'claude'; args.auto = False
    bind(args)
    s = read(session_path(sid))
    s.update(managed_claude=True, status='measuring', auto_status='armed', claude_permission_mode=args.permission_mode, claude_effort=args.effort,
             claude_settings_sha=settings_sha)
    write(session_path(sid), s)
    env = dict(os.environ)
    for key in ('ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN', 'CLAUDECODE', 'CLAUDE_CODE_ENTRYPOINT'):
        env.pop(key, None)
    path = STATE / 'logs' / (sid + '.claude.jsonl')
    path.parent.mkdir(parents=True, exist_ok=True)
    proc = None
    try:
        proc = launch_claude(s, args.model, env)
        print(f'Managed Claude session {sid}; log {path}. Ctrl-C stops continuation.', flush=True)
        watch(sid, proc)
    except KeyboardInterrupt:
        from session import cancel_chain
        cancel_chain(sid)
        log('User interrupted startup; chain cancelled')
    except Exception:
        from session import cancel_chain
        cancel_chain(sid)
        raise
    finally:
        if proc and proc.poll() is None:
            proc.terminate()


def run_claude(args):
    # Cover the small interval between registry creation and process startup too.
    try:
        _run_claude(args)
    except KeyboardInterrupt:
        from session import cancel_chain
        sid = getattr(args, 'session', None)
        if sid and session_path(sid).exists():
            cancel_chain(sid)
        log('User interrupted registration; chain cancelled')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    p = sub.add_parser('watch'); p.add_argument('session')
    p = sub.add_parser('run-claude'); p.add_argument('task', type=int)
    p.add_argument('--worktree', required=True); p.add_argument('--scope', required=True)
    p.add_argument('--model', required=True); p.add_argument('--effort', required=True)
    p.add_argument('--permission-mode', choices=['manual', 'plan', 'dontAsk', 'acceptEdits'], default='manual')
    args = parser.parse_args()
    if args.command == 'run-claude': run_claude(args)
    else: watch(args.session)
