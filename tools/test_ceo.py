#!/usr/bin/env python3
"""Check of tools/ceo.py on made-up sessions: every state of the board. Run: python3 tools/test_ceo.py"""
import json, os, sys, tempfile, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
import ceo

T = Path(tempfile.mkdtemp()); now = time.time(); MMs = str(ceo.WORKSPACE)
ceo.CLAUDE, ceo.CODEX, ceo.AGY, ceo.REGISTRY, ceo.STATE = T / 'cl', T / 'cx', T / 'ag', T / 'reg', T / 'st'
for d in ('cl/sessions', 'cl/projects/p', 'cx/sessions/2026/11/25', 'reg', 'st'):
    (T / d).mkdir(parents=True)


def claude(sid, status, text, extra=None, age=0):
    (T / 'cl/sessions' / f'{sid}.json').write_text(json.dumps(dict(
        {'pid': os.getpid(), 'sessionId': sid, 'cwd': MMs, 'status': status, 'name': 'n-' + sid,
         'statusUpdatedAt': (now - age) * 1000}, **(extra or {}))))
    f = T / 'cl/projects/p' / f'{sid}.jsonl'
    f.write_text(json.dumps({'type': 'assistant', 'message': {'content': [{'type': 'text', 'text': text}]}}) + '\n'
                 + json.dumps({'type': 'assistant', 'isSidechain': True,
                               'message': {'content': [{'type': 'text', 'text': 'helper says what?'}]}}) + '\n')
    os.utime(f, (now - age, now - age))


def codex(sid, events, age=0, source='vscode'):
    f = T / 'cx/sessions/2026/11/25' / f'rollout-x-{sid}.jsonl'
    rows = [{'type': 'session_meta', 'payload': {'id': sid, 'cwd': MMs, 'originator': 'app', 'source': source}}]
    rows += [{'type': 'event_msg', 'payload': e} for e in events]
    f.write_text('\n'.join(json.dumps(r) for r in rows) + '\n'); os.utime(f, (now - age, now - age))


def agy(sid, rows, age=0):
    d = T / 'ag/brain' / sid / '.system_generated/logs'; d.mkdir(parents=True); f = d / 'transcript.jsonl'
    f.write_text('\n'.join(json.dumps(r) for r in rows) + '\n'); os.utime(f, (now - age, now - age))


def reg(sid, status, task=5):
    (T / 'reg' / f'{sid}.json').write_text(json.dumps({'session': sid, 'task': task, 'status': status, 'worktree': MMs}))


claude('c-perm', 'waiting', 'Running the build.', {'waitingFor': 'permission to run make'})
claude('c-ask', 'idle', 'Done.\n1. Merge it? Answer yes or no.')
claude('c-plain', 'idle', 'All merged and built.')
claude('c-stop', 'idle', 'I saved a note.', age=600); reg('c-stop', 'working', 7)
claude('c-busyquiet', 'busy', 'working', age=1800)
claude('c-job', 'shell', 'The test runs in the background.', age=900); reg('c-job', 'working', 6)
claude('c-jobask', 'shell', 'Watching. Which one first?', age=900)
claude('c-handed', 'idle', 'Go on in the other chat?', age=900); reg('c-handed', 'rotated', 8)
codex('x-ask', [{'type': 'task_started'}, {'type': 'task_complete', 'last_agent_message': 'Which one, A or B?'}])
codex('x-abort', [{'type': 'task_started'}, {'type': 'token_count'}, {'type': 'turn_aborted'}], age=3000)
codex('x-new', [{'type': 'thread_settings_applied'}], age=3000)
codex('x-work', [{'type': 'task_complete', 'last_agent_message': 'old?'}, {'type': 'task_started'}, {'type': 'token_count'}])
codex('x-helper', [{'type': 'task_complete', 'last_agent_message': 'helper?'}], source={'subagent': {}})
codex('x-rot', [{'type': 'task_started'}, {'type': 'token_count'}], age=1200); reg('x-rot', 'rotate', 9)
P = {'type': 'PLANNER_RESPONSE', 'status': 'DONE', 'model': 'm'}
agy('a-ask', [dict(P, content='Shall I merge?'), {'type': 'SYSTEM_MESSAGE', 'status': 'DONE'}]); reg('a-ask', 'working', 10)
agy('a-err', [dict(P, content='x', tool_calls=[1]), {'type': 'GENERIC', 'status': 'ERROR', 'error': 'quota exhausted'}], age=600)
reg('a-err', 'working', 11)
agy('a-tool', [dict(P, content='x', tool_calls=[1])]); reg('a-tool', 'working', 12)
agy('a-unbound', [dict(P, content='hi?')])

# a question stays open through notices from other sessions, and closes when the owner writes
def rows(sid, *items, age=0):
    f = T / 'cl/projects/p' / f'{sid}.jsonl'
    f.write_text('\n'.join(json.dumps({'type': t, 'message': {'content': c}}) for t, c in items) + '\n')
    os.utime(f, (now - age, now - age))


claude('c-notice', 'idle', 'x'); rows('c-notice', ('user', 'do it'), ('assistant', [{'type': 'text', 'text': 'Which colour, red or blue?'}]),
      ('user', 'Another Claude session sent a message: hello'), ('assistant', [{'type': 'text', 'text': 'Not for me. No action.'}]))
claude('c-closed', 'idle', 'x'); rows('c-closed', ('assistant', [{'type': 'text', 'text': 'Which colour, red or blue?'}]),
      ('user', 'red'), ('assistant', [{'type': 'text', 'text': 'Painted red.'}]))
claude('c-thinks', 'idle', 'x'); rows('c-thinks', ('user', 'go'), ('assistant', [{'type': 'text', 'text': 'Why does it fail? I will look.'}, {'type': 'tool_use'}]),
      ('user', [{'type': 'tool_result'}]), ('assistant', [{'type': 'text', 'text': 'Fixed and merged.'}]))
claude('c-delivered', 'idle', 'x'); f = T / 'cl/projects/p/c-delivered.jsonl'
f.write_text('\n'.join(json.dumps(r) for r in [
    {'type': 'assistant', 'message': {'content': [{'type': 'text', 'text': 'Which colour, red or blue?'}]}},
    {'type': 'user', 'isMeta': True, 'origin': {'kind': 'peer'}, 'message': {'content': 'Another Claude session sent a message: ' + ceo.DELIVERED + ' (/mad-ceo). Exact words:\nred'}},
    {'type': 'assistant', 'message': {'content': [{'type': 'text', 'text': 'Painted red.'}]}}]) + '\n')
claude('c-origin', 'idle', 'x'); f = T / 'cl/projects/p/c-origin.jsonl'
f.write_text('\n'.join(json.dumps(r) for r in [
    {'type': 'assistant', 'message': {'content': [{'type': 'text', 'text': 'Which colour, red or blue?'}]}},
    {'type': 'user', 'origin': {'kind': 'task-notification'}, 'message': {'content': 'a background job ended'}},
    {'type': 'assistant', 'message': {'content': [{'type': 'text', 'text': 'The job ended. Nothing else.'}]}}]) + '\n')
claude('c-noq', 'idle', 'Merge it. Answer yes or no.')
# found by the replay of real moments: a turn the owner stopped on a bound
# session raised STUCK?; a choice asked without a question mark was not read as waiting for the owner
codex('x-abortbound', [{'type': 'task_started'}, {'type': 'token_count'}, {'type': 'turn_aborted'}], age=600); reg('x-abortbound', 'working', 14)
codex('x-select', [{'type': 'task_started'}, {'type': 'task_complete', 'last_agent_message': 'Estimated time is 2 minutes. Select **Run FPS and motion checks** to start.'}], age=600); reg('x-select', 'working', 15)
codex('x-until', [{'type': 'task_started'}, {'type': 'task_complete', 'last_agent_message': 'I deferred disk measurement until that choice is settled. [Findings](/x.md:5)'}], age=600); reg('x-until', 'working', 16)
codex('x-ready', [{'type': 'task_started'}, {'type': 'task_complete', 'last_agent_message': 'The work is committed. Full-screen playback remains open.'}], age=600); reg('x-ready', 'working', 17)
claude('c-donebutasks', 'idle', 'Task merged.\n1. Shall I also rename it? Answer yes or no.'); reg('c-donebutasks', 'done', 13)

WANT = {'c-delivered': 'finished its turn', 'c-origin': 'waits for you', 'c-notice': 'waits for you', 'c-closed': 'finished its turn', 'c-thinks': 'finished its turn', 'c-noq': 'waits for you',
        'c-donebutasks': 'waits for you', 'c-job': 'working', 'c-jobask': 'waits for you', 'c-perm': 'waits for you', 'c-ask': 'waits for you', 'c-plain': 'finished its turn',
        'c-stop': 'stopped without a question', 'c-busyquiet': 'quiet', 'c-handed': 'finished its turn',
        'x-ask': 'waits for you', 'x-abort': 'finished its turn', 'x-abortbound': 'finished its turn', 'x-select': 'waits for you', 'x-until': 'waits for you',
        'x-ready': 'stopped without a question', 'x-new': 'finished its turn', 'x-work': 'working',
        'x-rot': 'handoff not finished', 'a-ask': 'waits for you', 'a-err': 'stopped with an error', 'a-tool': 'working'}
# Fix the boot timestamp so a recently rebooted test machine gives the same result.
ceo.system_boot_time = lambda: now - 1800
codex('x-preboot', [{'type': 'task_started'}], age=2000)
WANT['x-preboot'] = 'interrupted by restart'
got = {s['id']: s['state'] for s in ceo.sessions(12)}
wrong = [(k, v, got.get(k)) for k, v in WANT.items() if got.get(k) != v] + [(k, None, got[k]) for k in got if k not in WANT]

(T / 'st/claude-limits.json').write_text(json.dumps({'rate_limits': {
    'five_hour': {'used_percentage': 90, 'resets_at': now - 60},
    'seven_day': {'used_percentage': 88, 'resets_at': now + 9999}}, 'at': now - 4000}))
lim = {(p, l): u for p, l, u, r, a in ceo.limits()}
if lim.get(('claude', '5 hours')) is not None or lim.get(('claude', 'week')) != 88:
    wrong.append(('limits', lim))

old = {'sessions': {'a' * 20: ['working', 'x', 'codex', 5, 't'], 'c' * 20: ['waits for you', 'q', 'agy', 7, 'u']},
       'limits': {'claude week': [60, 1], 'codex week': [80, 1]}}
new = {'sessions': {'a' * 20: ['waits for you', 'y', 'codex', 5, 't'], 'c' * 20: ['waits for you', 'q', 'agy', 7, 'u'],
                    'd' * 20: ['stopped without a question', 'z', 'claude', 3, 'v']},
       'limits': {'claude week': [5, 1], 'codex week': [90, 9e9]}}
ev = ceo.events(old, new)
for word, count in (('QUESTION', 1), ('STUCK?', 1), ('LIMIT RESET', 1), ('LIMIT NEAR', 1)):
    if sum(e.startswith(word) for e in ev) != count:
        wrong.append(('events', word, ev))

# the answer command: a Claude session gets the name and the message; guarded sessions are refused
import contextlib, io
(T / 'ans.txt').write_text('B, and keep the flag red')


class Args:
    file, timeout, force = str(T / 'ans.txt'), 5, False


for ident, word in (('c-ask', 'B, and keep the flag red'), ('c-handed', 'REFUSED')):
    Args.id = ident; buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            ceo.answer(Args)
    except Exception as e:                                       # a crash here once shipped (an undefined name)
        wrong.append(('answer', ident, repr(e)))
    if word not in buf.getvalue():
        wrong.append(('answer', ident, buf.getvalue()[:200]))

# the delivered answer is recorded so the session can check it, and it no longer excludes approvals
buf = io.StringIO(); Args.id = 'c-ask'
with contextlib.redirect_stdout(buf):
    ceo.delivered(Args)
if 'B, and keep the flag red' not in buf.getvalue():
    wrong.append(('delivered', buf.getvalue()[:200]))
buf = io.StringIO(); Args.id = 'c-ask'
with contextlib.redirect_stdout(buf):
    ceo.answer(Args)
if 'NOT an approval' in buf.getvalue() or "counts as the owner's own answer" not in buf.getvalue():
    wrong.append(('answer text', buf.getvalue()[:300]))

# the program with the most unused limit
for rows, want in (([('claude', '5 hours', 40, 1, 1), ('claude', 'week', 70, 1, 1), ('codex', 'week', 55, 1, 1)], 'codex'),
                   ([('claude', 'week', 20, 1, 1), ('codex', 'week', 55, 1, 1), ('agy', 'limits', None, None, None)], 'claude'),
                   ([('claude', 'week', 90, 1, 1), ('codex', 'week', 95, 1, 1)], None),
                   ([('claude', 'limits', None, None, None), ('codex', 'limits', None, None, None)], None)):
    if ceo.choose(rows)[0] != want:
        wrong.append(('choose', rows, ceo.choose(rows)))

# start: an unknown task and a task that already has a session at work are refused (nothing is launched here)
for task, word in ((424242, 'no task'), (6, 'already has a session at work')):
    ceo.task_names = lambda: {5: 't5', 6: 't6', 7: 't7'}
    ok, text = ceo.start_session(task, 'codex')
    if ok or word not in text:
        wrong.append(('start', task, text))

# stop and move, with the launch and the hand-over replaced: no program is run
calls = []
ceo.start_session = lambda task, program, model=None, effort=None, force=False: (calls.append(('start', task, program)) or (True, 'STARTED'))
ceo.hand_over = lambda s, cmd, timeout=120: (calls.append(('message', s['id'])) or (True, 'ok'))
ceo.release = lambda s: calls.append(('release', s['id'])) or ''


class Move:
    program, model, effort, force = 'claude', None, None, False


def run(fn, a):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        fn(a)
    return out.getvalue()


codex('x-moving', [{'type': 'task_started'}, {'type': 'token_count'}]); reg('x-moving', 'working', 5)
Move.id = 'x-moving'; said = run(ceo.move, Move)
if 'MOVE WAITING' not in said or ('message', 'x-moving') not in calls or any(c[0] == 'start' for c in calls):
    wrong.append(('move busy', said[:300], calls))
if 'REFUSED' not in run(ceo.move, Move):                           # the same move ordered twice
    wrong.append(('move twice',))
if ceo.moves_due(ceo.sessions(12)) or any(c[0] == 'start' for c in calls):     # still working: nothing starts
    wrong.append(('move early', calls))
codex('x-moving', [{'type': 'task_started'}, {'type': 'task_complete', 'last_agent_message': 'Saved.'}])
if ceo.moves_due(ceo.sessions(12)):                                # turn over a moment ago, not yet marked stopped: wait
    wrong.append(('move too soon', calls))
reg('x-moving', 'blocked', 5)
ev = ceo.moves_due(ceo.sessions(12))
if len(ev) != 1 or not ev[0].startswith('MOVED') or ('start', 5, 'claude') not in calls or ceo.moves():
    wrong.append(('move done', ev, calls, ceo.moves()))
calls.clear(); Move.id = 'x-ask'                                   # bound to no task: nothing to move
if 'REFUSED' not in run(ceo.move, Move) or calls:
    wrong.append(('move unbound', calls))
calls.clear(); Move.id = 'a-ask'; said = run(ceo.move, Move)       # not busy: the new session starts at once
if not said.startswith('MOVED') or ('start', 10, 'claude') not in calls:
    wrong.append(('move idle', said[:200], calls))


class Stop:
    id, save, force = 'x-work', True, False


calls.clear(); said = run(ceo.stop, Stop)
if 'ORDER DELIVERED' not in said or calls != [('message', 'x-work')]:
    wrong.append(('stop save', said[:200], calls))
Stop.id = 'c-busyquiet'; said = run(ceo.stop, Stop)                 # a Claude session: the chat sends the order itself
if 'SendMessage' not in said or 'save your state' not in said:
    wrong.append(('stop save claude', said[:200]))

# a Codex run stopped from the coordinator chat leaves no end mark: it must not stay "working" and then "quiet"
codex('x-killed', [{'type': 'task_started'}, {'type': 'token_count'}], age=1800)
ceo.record('stop', {'id': 'x-killed', 'program': 'codex'}, True, 'stop now')
state = {s['id']: s['state'] for s in ceo.sessions(12)}.get('x-killed')
if state != 'finished its turn':
    wrong.append(('stopped from here', state))

# the owner's list of tasks. The next one starts when a session has finished, or none is at work, and a limit allows
class L:
    what, tasks, program, model, effort = 'add', [5, 7], 'auto', None, None


ceo.task_names = lambda: {5: 't5', 6: 't6', 7: 't7'}
ceo.choose = lambda rows=None: ('codex', 'chosen by limits')
calls.clear(); run(ceo.tasks, L)
L.tasks = [424242]
if 'REFUSED' not in run(ceo.tasks, L) or [x['task'] for x in ceo.tasklist()['tasks']] != [5, 7]:
    wrong.append(('list add', ceo.tasklist()))
rows = ceo.sessions(12)                                           # sessions are at work and none has finished: wait
snap = {'sessions': {s['id']: [s['state'], '', s['program'], s['task'], ''] for s in rows}, 'machine': [0.2, 0.3]}
if ceo.list_due(snap, snap, rows) or calls:
    wrong.append(('list early', calls))
before = dict(snap, sessions=dict(snap['sessions'], **{'x-work': ['working', '', 'codex', None, '']}))
after = dict(snap, sessions=dict(snap['sessions'], **{'x-work': ['waits for you', '', 'codex', None, '']}))
ev = ceo.list_due(before, after, rows)                            # one finished: the first task starts, one only
if len(ev) != 1 or not ev[0].startswith('STARTED FROM YOUR LIST: task 5') or calls != [('start', 5, 'auto')]:
    wrong.append(('list start', ev, calls))
calls.clear()
if ceo.list_due(after, after, rows) or calls:                     # nothing else finished: task 7 waits
    wrong.append(('list second too soon', calls))
ev = ceo.list_due(before, after, rows, moving={'x-work'})         # a session that ended because its task moves frees nothing
if ev or calls:
    wrong.append(('list moving', ev, calls))
ceo.choose = lambda rows=None: (None, 'every readable limit is at 85% or more')
ev1 = ceo.list_due(before, after, rows); ev2 = ceo.list_due(after, after, rows)
if len(ev1) != 1 or not ev1[0].startswith('LIST WAITING') or ev2 or calls:      # held by the limits, said once
    wrong.append(('list held', ev1, ev2, calls))
ceo.choose = lambda rows=None: ('claude', 'chosen by limits')
ev = ceo.list_due(after, after, rows)                             # the limit allows again: task 7 starts
if len(ev) != 1 or 'task 7' not in ev[0] or ceo.tasklist()['tasks']:
    wrong.append(('list after hold', ev, ceo.tasklist()))
calls.clear(); L.tasks = [6]; run(ceo.tasks, L)
none_at_work = [dict(s, state='finished its turn') for s in rows]
ev = ceo.list_due(snap, snap, none_at_work)                       # nothing at work at all: start without waiting
if len(ev) != 1 or calls != [('start', 6, 'auto')]:
    wrong.append(('list idle machine', ev, calls))

# the hours without alerts: 00:00 to 6:00 unless set otherwise; events in them are counted and told in the morning
at = lambda h, m=0: time.mktime(time.localtime()[:3] + (h, m, 0, 0, 0, -1))
if not ceo.no_alert_now(at(0, 0)) or not ceo.no_alert_now(at(5, 59)) or ceo.no_alert_now(at(6, 0)) or ceo.no_alert_now(at(23, 30)):
    wrong.append(('hours default',))
ceo.no_alert_hours = lambda: (22.0, 7.5)                           # hours that run over midnight
if not ceo.no_alert_now(at(23, 0)) or not ceo.no_alert_now(at(7, 15)) or ceo.no_alert_now(at(12, 0)):
    wrong.append(('hours over midnight',))
ceo.no_alert_now = lambda now=None: True
said = run(lambda a: ceo.report(['QUESTION: x'], snap), None)
ceo.no_alert_now = lambda now=None: False
if 'NO PHONE ALERT' not in said or len(ceo.morning()) != 1 or ceo.morning():
    wrong.append(('hours night', said[:200]))

# the route for systems without /proc (macOS, the BSDs): ps and lsof exist on Linux too, so it is checked here as well
import shutil, subprocess
VM_STAT = ('Mach Virtual Memory Statistics: (page size of 16384 bytes)\nPages free:                               10000.\n'
           'Pages active:                            400000.\nPages inactive:                           20000.\n'
           'Pages speculative:                         2000.\nPages wired down:                        100000.\n'
           '"Translation faults":                 123456789.\nPages purgeable:                           5000.\n')
if ceo.vm_stat_free(VM_STAT) != 16384 * 32000:
    wrong.append(('vm_stat', ceo.vm_stat_free(VM_STAT)))
real_ask, proc_here = ceo.ask, ceo.PROC
ceo.ask = lambda cmd, timeout=15: {'sysctl': '17179869184\n', 'vm_stat': VM_STAT}.get(cmd[0], '')
ceo.MEMINFO = str(T / 'no-such-file')                              # as on a system without /proc
used, total = ceo.memory()
if total != 16.0 or abs(used - (16.0 - 16384 * 32000 / 2 ** 30)) > 1e-9:
    wrong.append(('memory without /proc', used, total))
ceo.ask = lambda cmd, timeout=15: ''                               # neither /proc/meminfo nor sysctl: no reading, no crash
if ceo.memory() != (None, None) or 'not readable on this system' not in run(ceo.board, type('A', (), {'hours': 72})()):
    wrong.append(('memory unreadable', ceo.memory()))
ceo.MEMINFO = '/proc/meminfo'
ceo.ask = real_ask
if shutil.which('ps') and shutil.which('lsof'):
    ceo.PROC = False
    here = Path(tempfile.mkdtemp()).resolve(); held = here / 'held.lock'; held.write_text('x')
    child = subprocess.Popen([sys.executable, '-c', 'import sys,time; f=open(sys.argv[1]); print("ready",flush=True); time.sleep(60)',
                              str(held), 'shell-snapshots'], cwd=here, stdout=subprocess.PIPE, text=True,
                             env=dict({k: v for k, v in os.environ.items() if k != 'ANTHROPIC_AUTH_TOKEN'},
                                      ANTHROPIC_API_KEY='made-up-for-the-test'))
    try:
        child.stdout.readline()
        table = {pid: (ppid, name, args) for pid, ppid, name, args in ceo.ps_table()}
        if child.pid not in table or table[child.pid][0] != os.getpid() or 'held.lock' not in table[child.pid][2]:
            wrong.append(('ps_table', table.get(child.pid)))
        if os.getpid() not in ceo.running_commands():
            wrong.append(('running_commands without /proc',))
        cwd, files = ceo.open_files(child.pid)
        if cwd != str(here) or str(held) not in files:
            wrong.append(('open_files', cwd, [f for f in files if 'held' in f]))
        if 'held.lock' not in ceo.command_line(child.pid) or ceo.command_line(None) != '':
            wrong.append(('command_line without /proc', ceo.command_line(child.pid)))
        if ceo.api_keys_in(child.pid) != ['ANTHROPIC_API_KEY'] or ceo.api_keys_in(None):
            wrong.append(('api_keys_in without /proc', ceo.api_keys_in(child.pid)))
        if ceo.agy_live() != {}:
            wrong.append(('agy_live without /proc', ceo.agy_live()))
    finally:
        child.kill(); child.wait(); ceo.PROC = proc_here
if not ceo.is_agy('agy', 'agy') or not ceo.is_agy('node', 'node /usr/local/bin/agy --model x') or ceo.is_agy('node', 'node server.js agy'):
    wrong.append(('is_agy',))

print('FAILED: ' + repr(wrong) if wrong else f'ok: {len(WANT)} session states, limits, events, answer, start, stop, move, list, hours, the route without /proc')
sys.exit(1 if wrong else 0)
